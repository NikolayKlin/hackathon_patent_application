"""Match activity and structure records."""

import argparse
import json
import math
import re
import unicodedata
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from zipfile import BadZipFile

from openpyxl import load_workbook
from openpyxl.utils.cell import get_column_letter
from openpyxl.utils.exceptions import InvalidFileException
from bisect import bisect_left

if __package__:
    from .parsers import DEFAULT_PNG_DIR, SdfRecord, parse_sdf
else:
    from parsers import DEFAULT_PNG_DIR, SdfRecord, parse_sdf


_ASSAY_FIELDS = {"usp1": "usp1_ic50_nm", "mda": "mda_ic50_nm"}
_ASSAY_NAMES = {"usp1": "USP1", "mda": "MDA-MB-436"}
_HEADERS = {
    "no соединения": "compound_no",
    "номер соединения": "compound_no",
    "compound no": "compound_no",
    "compound number": "compound_no",
    "usp1 ic50 нм": "usp1_ic50_nm",
    "usp1 ic50 nm": "usp1_ic50_nm",
    "mda mb 436 ic50 нм": "mda_ic50_nm",
    "mda mb 436 ic50 nm": "mda_ic50_nm",
}
_REQUIRED_COLUMNS = set(_HEADERS.values())
_HEADERS.update(dict.fromkeys((
    "name", "compound name", "chemical name", "iupac name", "iupac", "substance name",
    "название", "наименование", "название вещества", "название соединения",
    "наименование вещества", "наименование соединения",
), "name"))
_MISSING_TEXT = {"", "-", "–", "—", "нет данных", "н/д", "n/a"}


@dataclass(frozen=True)
class ExcelActivity:
    compound_no: int
    sheet: str
    row: int
    usp1_ic50_nm: float | None
    mda_ic50_nm: float | None
    usp1_cell: str
    mda_cell: str
    name: str | None = None


def _header_name(value: object) -> str:
    if not isinstance(value, str):
        return ""
    normalized = unicodedata.normalize("NFKC", value).casefold()
    return re.sub(r"[\W_]+", " ", normalized).strip().replace("ic 50", "ic50")


def _find_columns(
    rows: Iterator[tuple[int, tuple]], sheet: str
) -> dict[str, int] | None:
    for row_number, values in rows:
        positions: dict[str, list[int]] = {}
        for index, value in enumerate(values):
            field = _HEADERS.get(_header_name(value))
            if field is not None:
                positions.setdefault(field, []).append(index)
        if _REQUIRED_COLUMNS <= positions.keys():
            if any(len(indices) > 1 for indices in positions.values()):
                raise ValueError(f"{sheet}, строка {row_number}: дублируются заголовки")
            return {field: indices[0] for field, indices in positions.items()}
    return None


def _read_number(value: object, cell: str) -> float | None:
    if value is None or (isinstance(value, str) and value.strip().casefold() in _MISSING_TEXT):
        return None
    if isinstance(value, str):
        value = value.strip().replace(",", ".")
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError(f"{cell}: ожидалось число, получено {value!r}")
    try:
        number = float(value)
    except (ValueError, OverflowError) as error:
        raise ValueError(f"{cell}: ожидалось число, получено {value!r}") from error
    if not math.isfinite(number):
        raise ValueError(f"{cell}: ожидалось конечное число")
    return number


def parse_excel(path: str | Path, *, sheet: str | None = None) -> list[ExcelActivity]:
    """Read worksheet activity measurements."""
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        if sheet is not None and sheet not in workbook.sheetnames:
            raise ValueError(f"В Excel нет листа {sheet!r}")
        worksheets = workbook.worksheets if sheet is None else [workbook[sheet]]
        for worksheet in worksheets:
            rows = enumerate(worksheet.iter_rows(values_only=True), start=1)
            columns = _find_columns(rows, worksheet.title)
            if columns is None:
                continue
            number_column = columns["compound_no"]
            usp1_column = columns["usp1_ic50_nm"]
            mda_column = columns["mda_ic50_nm"]
            number_letter = get_column_letter(number_column + 1)
            usp1_letter = get_column_letter(usp1_column + 1)
            mda_letter = get_column_letter(mda_column + 1)

            records = []
            for row_number, values in rows:
                number_cell = f"{worksheet.title}!{number_letter}{row_number}"
                usp1_cell = f"{worksheet.title}!{usp1_letter}{row_number}"
                mda_cell = f"{worksheet.title}!{mda_letter}{row_number}"
                number = _read_number(values[number_column], number_cell)
                usp1 = _read_number(values[usp1_column], usp1_cell)
                mda = _read_number(values[mda_column], mda_cell)
                if number is None and usp1 is None and mda is None:
                    continue
                if number is None or number <= 0 or not number.is_integer():
                    raise ValueError(f"{number_cell}: нужен положительный целый номер соединения")
                records.append(ExcelActivity(
                    compound_no=int(number),
                    sheet=worksheet.title,
                    row=row_number,
                    usp1_ic50_nm=usp1,
                    mda_ic50_nm=mda,
                    usp1_cell=usp1_cell,
                    mda_cell=mda_cell,
                    name=(str(values[columns["name"]]).strip()
                          if "name" in columns and values[columns["name"]] is not None else None),
                ))
            if not records:
                raise ValueError(f"{worksheet.title}: под заголовками нет соединений")
            return records
    finally:
        workbook.close()
    raise ValueError(f"{Path(path).name}: не найдены колонки номера соединения и двух IC50 в нМ")


def renumber_registry(
    registry: Sequence[SdfRecord], *, order: str = "source", assay: str = "usp1"
) -> list[SdfRecord]:
    """Renumber registry records."""
    if order == "source":
        ordered = sorted(registry, key=lambda record: record["record_index"])
    elif order == "activity":
        field = _ASSAY_FIELDS.get(assay)
        if field is None:
            raise ValueError(f"Неизвестный тест активности {assay!r}")

        def activity_key(record: SdfRecord) -> tuple:
            value = record[field]
            if value is None or value != record[f"excel_{field}"]:
                return True, 0.0, record["record_index"]
            return False, value, record["record_index"]

        ordered = sorted(registry, key=activity_key)
    else:
        raise ValueError(f"Неизвестный порядок нумерации {order!r}")
    return [dict(record, patent_no=number) for number, record in enumerate(ordered, start=1)]


def _format_ic50(value: float | None) -> str:
    if value is None:
        return "нет данных"
    return f"{value} нМ"


def match_records(
    sdf_records: Sequence[SdfRecord],
    excel_records: Sequence[ExcelActivity],
    *,
    order: str = "source",
    assay: str = "usp1",
) -> tuple[list[SdfRecord], dict]:
    """Match records by Compound_No."""
    pending_excel: dict[int, ExcelActivity] = {}
    for excel in excel_records:
        previous = pending_excel.get(excel.compound_no)
        if previous is not None:
            raise ValueError(
                f"Excel: номер {excel.compound_no} повторяется в строках {previous.row} и {excel.row}"
            )
        pending_excel[excel.compound_no] = excel

    registry: list[SdfRecord] = []
    seen: dict[int, int] = {}
    discrepancies: list[dict] = []
    by_assay = {
        name: {"matched_values": 0, "both_missing": 0, "discrepancies": 0}
        for name in _ASSAY_FIELDS
    }
    matched_compounds = 0
    for sdf in sdf_records:
        compound_no = sdf.get("compound_no")
        source_row = sdf["record_index"]
        if type(compound_no) is not int or compound_no <= 0:
            raise ValueError(f"SDF, запись {source_row}: нужен положительный целый Compound_No")
        if compound_no in seen:
            raise ValueError(
                f"SDF: Compound_No {compound_no} повторяется в записях {seen[compound_no]} и {source_row}"
            )
        seen[compound_no] = source_row

        excel = pending_excel.pop(compound_no, None)
        registry.append(
            dict(
                sdf,
                excel_sheet=excel.sheet if excel else None,
                excel_row=excel.row if excel else None,
                excel_usp1_ic50_nm=excel.usp1_ic50_nm if excel else None,
                excel_mda_ic50_nm=excel.mda_ic50_nm if excel else None,
            )
        )
        if excel is None:
            discrepancies.append({
                "kind": "missing_in_excel", "compound_no": compound_no,
                "sdf_record_index": source_row,
                "message": f"Соединение №{compound_no} есть только в SDF",
            })
            continue

        matched_compounds += 1
        for assay_name, field in _ASSAY_FIELDS.items():
            sdf_value = sdf[field]
            excel_value = getattr(excel, field)
            counts = by_assay[assay_name]
            if sdf_value == excel_value:
                counts["both_missing" if sdf_value is None else "matched_values"] += 1
                continue

            counts["discrepancies"] += 1
            discrepancies.append({
                "kind": "missing_value" if None in (sdf_value, excel_value) else "different_value",
                "compound_no": compound_no,
                "assay": assay_name,
                "sdf_value_nm": sdf_value,
                "excel_value_nm": excel_value,
                "sdf_record_index": source_row,
                "excel_cell": getattr(excel, f"{assay_name}_cell"),
                "message": (
                    f"Соединение №{compound_no}, {_ASSAY_NAMES[assay_name]} — "
                    f"SDF {_format_ic50(sdf_value)}, Excel {_format_ic50(excel_value)}"
                ),
            })

    for compound_no, excel in pending_excel.items():
        discrepancies.append({
            "kind": "missing_in_sdf", "compound_no": compound_no,
            "excel_sheet": excel.sheet, "excel_row": excel.row,
            "message": f"Соединение №{compound_no} есть только в Excel",
        })

    report = {
        "sdf_records": len(sdf_records),
        "excel_rows": len(excel_records),
        "matched_compounds": matched_compounds,
        "by_assay": by_assay,
        "discrepancy_count": len(discrepancies),
        "discrepancies": discrepancies,
    }
    return renumber_registry(registry, order=order, assay=assay), report

def categorize(ic50: float, scale: list[float]) -> str:
    """Upper bounds are inclusive."""
    if len(scale) != 3:
        raise ValueError("Пороги задаются 3 числами, задайте ровно 3 числа")
    if not (0 < scale[0] < scale[1] < scale[2]):
        raise ValueError("Пороги должны быть положительными и отсортироваными по возрастанию")

    if ic50 <= 0:
        raise ValueError("IC50 должно быть положительным")
    index = bisect_left(scale, ic50)
    return "ABCD"[index]

def main() -> None:
    cli = argparse.ArgumentParser(description="Сверить IC50 в Excel и SDF и пронумеровать соединения")
    cli.add_argument("--sdf", required=True, type=Path, help="SDF с полем Compound_No")
    cli.add_argument("--excel", required=True, type=Path, help="Таблица активностей XLSX")
    cli.add_argument("--sheet", help="Название листа Excel")
    cli.add_argument("--order", choices=("source", "activity"), default="source")
    cli.add_argument(
        "--assay", choices=tuple(_ASSAY_FIELDS), default="usp1",
        help="Тест для сортировки по активности",
    )
    cli.add_argument("--png-dir", type=Path, default=DEFAULT_PNG_DIR, help="Папка для PNG")
    cli.add_argument("--out", type=Path, help="Записать реестр и отчёт в JSON")
    args = cli.parse_args()

    try:
        if args.out is not None and args.out.resolve() in (args.sdf.resolve(), args.excel.resolve()):
            raise ValueError("Для отчёта укажите отдельный выходной файл")
        excel_records = parse_excel(args.excel, sheet=args.sheet)
        sdf_records = parse_sdf(args.sdf, args.png_dir)
        registry, report = match_records(sdf_records, excel_records, order=args.order, assay=args.assay)
        output = json.dumps({"registry": registry, "report": report}, ensure_ascii=False, indent=2)
        if args.out is None:
            print(output)
        else:
            args.out.write_text(output + "\n", encoding="utf-8")
    except (OSError, BadZipFile, InvalidFileException, RuntimeError, ValueError) as error:
        cli.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
