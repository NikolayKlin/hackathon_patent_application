"""Build text prompts for the four sections of a patent application."""

import json
from collections.abc import Mapping, Sequence
from contextlib import suppress
from pathlib import Path
from zipfile import BadZipFile

from docx import Document
from docx.opc.exceptions import PackageNotFoundError
from docx.text.paragraph import Paragraph
from lxml.etree import XMLSyntaxError


PROMPT_FILENAMES = {
    "summary": "summary.txt",
    "description": "detailed_description.txt",
    "examples": "examples.txt",
    "claims": "claims.txt",
}

SECTION_INSTRUCTIONS = {
    "summary": (
        "Сгенерируй раздел Summary («Сущность изобретения»).\n"
        "Кратко опиши, в чём состоит изобретение и его научная новизна, "
        "какое семейство соединений предлагается и для какого применения. "
        "Укажи биологическую мишень или назначение, если они указаны в материалах."
    ),
    "description": (
        "Сгенерируй раздел Detailed Description («Подробное описание»).\n"
        "Опиши общий каркас формулы Маркуша и допустимые заместители в каждой позиции по правилам выбранной широты. "
        "Укажи диапазоны и условия, при которых заместители можно сочетать. "
        "Опиши охватываемое семейство соединений и выдели предпочтительные варианты, если они указаны в материалах. "
        "Если определение формулы отсутствует, укажи, какие сведения нужны для этого раздела."
    ),
    "examples": (
        "Сгенерируй раздел Examples («Экспериментальные примеры»).\n"
        "Сгруппируй примеры по номерам соединений в реестре. Для каждого примера укажи текстовое обозначение структуры "
        "и приведи имеющиеся сведения о синтезе и аналитических характеристиках. "
        "Опиши методы биологических исследований. Представь измеренные результаты в таблицах с номерами соединений, "
        "названиями тестов и единицами измерения. Отметь расхождения между источниками у соответствующих результатов."
    ),
    "claims": (
        "Сгенерируй раздел Claims («Формула изобретения»).\n"
        "Сформулируй пронумерованный независимый пункт на семейство соединений в пределах выбранной формулы Маркуша. "
        "Составь зависимые пункты на варианты структур и отдельные соединения, описанные в материалах. "
        "Укажи, к каким пунктам они относятся. Сформулируй пункты на применение, если оно описано в материалах. "
        "Если определение формулы отсутствует, укажи, что пункт на семейство требует уточнения."
    ),
}

_ACTIVITY_FIELDS = {
    "USP1": "usp1_ic50_nm",
    "MDA-MB-436": "mda_ic50_nm",
}


def _read_notes(files: Sequence[tuple[str, Path]]) -> list[dict]:
    notes = []
    for name, path in files:
        try:
            document = Document(path)
            blocks = []
            for block in document.iter_inner_content():
                if isinstance(block, Paragraph):
                    blocks.append(block.text.strip())
                else:
                    blocks.extend(" | ".join(cell.text.strip() for cell in row.cells) for row in block.rows)
            text = "\n".join(block for block in blocks if block)
        except (OSError, PackageNotFoundError, BadZipFile, KeyError, ValueError, XMLSyntaxError):
            notes.append({"file": name, "text": None, "issue": "Не удалось прочитать текст записки. Нужен DOCX."})
        else:
            notes.append({"file": name, "text": text or None})
    return notes


def build_section_prompts(
    *,
    selection: Mapping | None = None,
    registry: Sequence[Mapping] = (),
    report: Mapping | None = None,
    synthetic_files: Sequence[tuple[str, Path]] = (),
    biology_files: Sequence[tuple[str, Path]] = (),
    corrections: Mapping[str, str] | None = None,
) -> dict[str, str]:
    synthetic_notes = _read_notes(synthetic_files)
    biology_notes = _read_notes(biology_files)

    formula = None
    family = None
    if selection is not None:
        selected = selection["formula"]
        family = {
            "breadth": selection["breadth"],
            "core": selected["core"],
            "observed_ring_modules": selected["observed_ring_modules"],
        }
        formula = {**family, "rules": selected["rules"]}

    structures = []
    experiments = []
    for record in registry:
        structure = {
            "patent_no": record.get("patent_no", record.get("record_index")),
            "compound_no": record.get("compound_no"),
            "smiles": record.get("smiles"),
            "molecular_formula": record.get("formula"),
            "inchikey": record.get("inchikey"),
        }
        structures.append(structure)
        experiments.append({
            **structure,
            "ic50_nm": {
                assay: {"sdf": record.get(field), "activity_table": record.get(f"excel_{field}")}
                for assay, field in _ACTIVITY_FIELDS.items()
            },
        })

    materials = {
        "summary": {"family": family, "compounds": structures, "biology_notes": biology_notes},
        "description": {"selected_markush": formula, "compounds": structures},
        "examples": {
            "compounds": experiments,
            "activity_discrepancies": report["discrepancies"] if report is not None else None,
            "synthetic_notes": synthetic_notes,
            "biology_notes": biology_notes,
        },
        "claims": {"selected_markush": formula, "compounds": structures, "biology_notes": biology_notes},
    }

    prompts = {}
    for section, instruction in SECTION_INSTRUCTIONS.items():
        data = materials[section]
        if corrections:
            notes = [corrections[key] for key in ("all", section) if key in corrections]
            if notes:
                data["user_corrections"] = notes
        data_text = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False)
        prompts[section] = f"{instruction}\n\nИсходные данные раздела\n\n{data_text}\n"
    return prompts


def write_section_prompts(output_dir: Path, prompts: Mapping[str, str]) -> None:
    """Write a complete set in a new directory without replacing earlier results."""
    contents = [(name, prompts[section]) for section, name in PROMPT_FILENAMES.items()]
    output_dir.mkdir(parents=True)
    try:
        for name, content in contents:
            (output_dir / name).write_text(content, encoding="utf-8", newline="\n")
    except OSError:
        with suppress(OSError):
            for name, _ in contents:
                (output_dir / name).unlink(missing_ok=True)
            output_dir.rmdir()
        raise
