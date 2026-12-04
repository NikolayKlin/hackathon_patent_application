import base64
import subprocess
import unittest
from threading import Event
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from docx import Document
from openpyxl import Workbook
from openpyxl.drawing.image import Image as ExcelImage
from PIL import Image
from rdkit import Chem
from src.web import app as web


class SummaryEditorTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(web, "UPLOAD_ROOT", Path(folder)))
        self.client = web.app.test_client()

    @patch.object(web.subprocess, "run")
    def test_fixed_prompt_returns_model_stdout(self, run):
        run.return_value.stdout = "<think>scratch</think>\nThe device records temperature.\n"
        response = self.client.post("/api/test-summary")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["text"], "The device records temperature.")
        self.assertEqual(run.call_args.args[0][:7], [
            "docker", "exec", "-i", "ollama-ollama-1", "ollama", "run", "patent-assistant:step2",
        ])

    @patch.object(web.subprocess, "run")
    def test_model_errors_do_not_return_placeholder(self, run):
        run.return_value.stdout = "   "
        self.assertEqual(self.client.post("/api/test-summary").status_code, 502)
        self.assertEqual(run.call_args.kwargs["timeout"], 18000)
        run.side_effect = subprocess.TimeoutExpired("ollama", 18000)
        response = self.client.post("/api/test-summary")
        self.assertEqual(response.status_code, 504)
        self.assertIn("5 часов", response.json["error"])
        self.assertNotIn("text", response.json)

    def test_polling_does_not_restart_generation(self):
        finish = Event()
        def generate(prompt):
            self.assertTrue(finish.wait(5))
            return {"text": prompt}, 200

        with patch.object(web, "model_result", side_effect=generate) as run:
            try:
                r = self.client.post("/api/generate/summary", json={"prompt": "Example"},
                                     headers={"Prefer": "respond-async"})
                self.assertEqual(r.status_code, 202)
                url = r.json["status_url"]
                self.assertEqual(self.client.get(url).status_code, 202)
                self.assertEqual(web.app.test_client().get(url).status_code, 404)
            finally:
                finish.set()
            web.GENERATION_JOBS[url.rsplit("/", 1)[1]][1].result(timeout=5)
            self.assertEqual(self.client.get(url).json, {"text": "Example"})
            run.assert_called_once()

    @patch.object(web.subprocess, "run")
    def test_export_uses_edited_text_without_generation(self, run):
        sections = {key: "Edited sentence." for key in web.SECTION_NAMES}
        response = self.client.post("/api/download", json={"sections": sections},
                                    headers={"Accept": "application/json"})
        self.assertEqual(response.status_code, 200)
        doc = Document(BytesIO(base64.b64decode(response.json["docx"])))
        paragraphs = [p.text for p in doc.paragraphs]
        self.assertEqual(paragraphs[paragraphs.index("Summary") + 1], "Edited sentence.")
        self.assertIn("Edited sentence.", response.json["text"])
        run.assert_not_called()

    @patch.object(web.subprocess, "run")
    def test_generated_prompts_and_isolated_request(self, run):
        data = self.client.post("/api/draft", json={}).json
        self.assertEqual(set(data["prompts"]), set(web.SECTION_NAMES))
        for key, prompt in data["prompts"].items():
            self.assertEqual(self.client.get(data["prompt_files"][key]["url"]).data.decode(), prompt)
        run.return_value.stdout = "Only claims"
        response = self.client.post("/api/generate/claims", json={"prompt": "Edited claims prompt"})
        self.assertEqual(response.json, {"text": "Only claims"})
        self.assertEqual(run.call_args.kwargs["input"], "Edited claims prompt")
        run.assert_called_once()

    def test_docx_uses_preview_image_and_adjacent_tables(self):
        path = web.UPLOAD_ROOT / "input.sdf"
        with Chem.SDWriter(str(path)) as writer:
            for number, smiles in enumerate(("Cc1ccccc1", "CCc1ccccc1"), start=1):
                mol = Chem.MolFromSmiles(smiles)
                mol.SetProp("Compound_No", str(number))
                writer.write(mol)
        r = self.client.post("/api/upload/structures", data={"files": (BytesIO(path.read_bytes()), "input.sdf")})
        self.assertEqual(r.status_code, 200, r.json)
        formula = self.client.get("/api/backend/markush").json["formula"]
        expected = self.client.get(formula["image_url"]).data
        wb = Workbook()
        ws = wb.active
        ws.append(["Compound No", "Compound name", "USP1 IC50 nM", "MDA-MB-436 IC50 nM"])
        ws.append([2, "Ethylbenzene", 4, 31])
        ws.append([1, "Toluene", 9, None])
        png = BytesIO()
        Image.new("RGB", (20, 30), "blue").save(png, "PNG")
        png.seek(0)
        ws.add_image(ExcelImage(png), "E3")
        xlsx = BytesIO()
        wb.save(xlsx)
        xlsx.seek(0)
        r = self.client.post("/api/upload/activity", data={"files": (xlsx, "activities.xlsx")})
        self.assertEqual(r.status_code, 200, r.json)
        data = {"markush_selection": {"file_id": formula["file_id"], "breadth": "narrow"},
                "thresholds": {"usp1_a": "4", "usp1_b": "8", "usp1_c": "9",
                               "mda_a": "10", "mda_b": "20", "mda_c": "30"},
                "sections": {key: "Manual " + key for key in web.SECTION_NAMES}}
        r = self.client.post("/api/download", json=data, headers={"Accept": "application/json"})
        self.assertEqual(r.status_code, 200, r.json)
        doc = Document(BytesIO(base64.b64decode(r.json["docx"])))
        blocks = list(doc.iter_inner_content())
        from docx.table import Table
        pos = next(i for i, b in enumerate(blocks) if isinstance(b, Table))
        self.assertIsInstance(blocks[pos+1], Table)
        self.assertEqual(blocks[pos+2].text, "Examples")
        self.assertEqual([r.cells[1].text for r in doc.tables[0].rows[1:]], ["Ethylbenzene", "Toluene"])
        self.assertEqual([[c.text for c in r.cells] for r in doc.tables[1].rows[1:]],
                         [["2", "A", "D"], ["1", "C", "No data provided"]])
        def blob(shape):
            return doc.part.related_parts[shape._inline.graphic.graphicData.pic.blipFill.blip.embed].blob
        self.assertEqual(blob(doc.inline_shapes[0]), expected)
        self.assertEqual(len(doc.inline_shapes), 3)  # SDF fallback, then XLSX.
        self.assertEqual(Image.open(BytesIO(blob(doc.inline_shapes[2]))).size, (20, 30))
