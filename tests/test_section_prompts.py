import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from docx import Document

from src.backend.section_prompts import (
    PROMPT_FILENAMES,
    SECTION_INSTRUCTIONS,
    build_section_prompts,
    write_section_prompts,
)


def materials(prompt):
    return json.loads(prompt.split("\n\nИсходные данные раздела\n\n", 1)[1])


class SectionPromptTests(unittest.TestCase):
    def test_selected_breadth_goes_to_description_and_claims_without_images(self):
        registry = [{"record_index": 1, "patent_no": 3, "smiles": "CC", "png_path": "structure.png"}]
        for breadth, rules in (
            ("narrow", {"assignment_rule": "observed_combinations"}),
            ("wide", {"assignment_rule": "independent_at_each_site"}),
        ):
            selection = {
                "breadth": {"id": breadth},
                "formula": {"core": {}, "observed_ring_modules": [], "rules": rules,
                            "diagram_png_base64": "image-marker"},
            }
            prompts = build_section_prompts(selection=selection, registry=registry)
            for section in ("description", "claims"):
                formula = materials(prompts[section])["selected_markush"]
                self.assertEqual(formula["breadth"]["id"], breadth)
                self.assertEqual(formula["rules"], rules)
            self.assertEqual(materials(prompts["examples"])["compounds"][0]["patent_no"], 3)
            self.assertNotIn("image-marker", "".join(prompts.values()))
            self.assertNotIn("structure.png", "".join(prompts.values()))

    def test_examples_receive_note_text_table_and_both_activity_values(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            note_path = root / "synthetic.docx"
            note = Document()
            note.add_paragraph("Экспериментальный пример")
            cells = note.add_table(rows=1, cols=2).rows[0].cells
            cells[0].text = "Соединение 1"
            cells[1].text = "Аналитическая характеристика"
            note.save(note_path)
            prompts = build_section_prompts(
                registry=[{"record_index": 1, "usp1_ic50_nm": 10, "excel_usp1_ic50_nm": 11}],
                report={"discrepancies": [{"compound_no": 1}]},
                synthetic_files=[(note_path.name, note_path)],
            )
        details = materials(prompts["examples"])
        self.assertIn("Соединение 1 | Аналитическая характеристика", details["synthetic_notes"][0]["text"])
        self.assertEqual(details["compounds"][0]["ic50_nm"]["USP1"], {"sdf": 10, "activity_table": 11})
        self.assertEqual(details["activity_discrepancies"], [{"compound_no": 1}])

    def test_writes_four_utf8_files_even_with_unreadable_optional_notes(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            legacy_note = root / "old.doc"
            legacy_note.write_bytes(b"not a DOCX container")
            prompts = build_section_prompts(biology_files=[(legacy_note.name, legacy_note)])
            destination = root / "prompts"
            write_section_prompts(destination, prompts)
            self.assertEqual({path.name for path in destination.iterdir()}, set(PROMPT_FILENAMES.values()))
            for section, filename in PROMPT_FILENAMES.items():
                content = (destination / filename).read_text(encoding="utf-8")
                self.assertEqual(content, prompts[section])
                self.assertTrue(content.startswith(SECTION_INSTRUCTIONS[section]))
            self.assertIsNone(materials(prompts["summary"])["biology_notes"][0]["text"])


if __name__ == "__main__":
    unittest.main()
