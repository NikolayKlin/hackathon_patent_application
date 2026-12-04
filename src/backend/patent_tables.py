"""Build patent description tables."""

from decimal import Decimal
from io import BytesIO
from pathlib import Path

from docx.shared import Inches
from openpyxl import load_workbook
from PIL import Image

from .matcher import categorize


MISSING = "No data provided"
ASSAYS = (("usp1", "USP1"), ("mda", "MDA-MB-436"))


def embedded_structures(path, rows):
    """Match drawings by row anchor."""
    if path.suffix.lower() != ".xlsx" or not rows:
        return {}
    workbook = load_workbook(path, data_only=True)
    try:
        sheet = workbook[rows[0]["sheet"]]
        wanted = {r["row"] for r in rows}
        images = {}
        for drawing in sheet._images:
            anchor = getattr(drawing.anchor, "_from", None)
            if anchor is None or anchor.row + 1 not in wanted:
                continue
            row = anchor.row + 1
            if row in images:
                raise ValueError(f"{sheet.title}, строка {row}: несколько изображений; связь неоднозначна.")
            with Image.open(BytesIO(drawing._data())) as image:
                png = BytesIO()
                image.convert("RGBA").save(png, format="PNG")
                images[row] = png.getvalue()
        return images
    finally:
        workbook.close()


def append_tables(document, tables, thresholds, sdf_records):
    sdf_images = {r["compound_no"]: r["png_path"] for r in sdf_records if r.get("png_path")}
    scales = {k: [Decimal(v.replace(",", ".")) for v in thresholds[k]] for k, _ in ASSAYS}
    for key, assay in ASSAYS:
        a, b, c = scales[key]
        document.add_paragraph(f"{assay} IC50 (nM): 0 < A ≤ {a} < B ≤ {b} < C ≤ {c} < D.")

    structures = document.add_table(rows=0, cols=3)
    categories = document.add_table(rows=0, cols=3)
    for table, headers in ((structures, ("Compound No.", "Name", "Structure")),
                           (categories, ("Compound No.", "USP1 category", "MDA-MB-436 category"))):
        table.style = "Table Grid"
        for cell, header in zip(table.add_row().cells, headers):
            cell.text = header
    for path, rows in tables:
        images = embedded_structures(path, rows)
        for row in rows:
            number = row["compound_no"]
            id_cell, name_cell, image_cell = structures.add_row().cells
            id_cell.text = str(number)
            name_cell.text = row.get("name") or MISSING
            image = images.get(row["row"])
            if image is None and number in sdf_images:
                image = Path(sdf_images[number]).read_bytes()
            if image is None:
                image_cell.text = MISSING
            else:
                image_cell.paragraphs[0].add_run().add_picture(BytesIO(image), width=Inches(1.65))
            cells = categories.add_row().cells
            cells[0].text = str(number)
            for cell, (key, _) in zip(cells[1:], ASSAYS):
                value = row[f"{key}_ic50_nm"]
                cell.text = (MISSING if value is None else "Outside scale (≤ 0)" if value <= 0
                             else categorize(Decimal(str(value)), scales[key]))
    if not any(rows for _, rows in tables):
        for table in (structures, categories):
            cells = table.add_row().cells
            cells[0].merge(cells[-1]).text = MISSING
