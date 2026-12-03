import base64
import csv
import json
import os
import re
import secrets
import shutil
import sys
import uuid
from dataclasses import asdict
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import RLock
from zipfile import BadZipFile

from docx import Document
from docx.shared import Inches, Pt, RGBColor
from flask import Flask, jsonify, render_template, request, send_file, session
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.utils.exceptions import InvalidFileException

# src/web/app.py → src
BASE_DIR = Path(__file__).resolve().parent
SRC_DIR = BASE_DIR.parent

if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from backend import markush, markush_preview, matcher, parsers

app = Flask(__name__)
app.config.update(
    MAX_CONTENT_LENGTH=100 * 1024 * 1024,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_HTTPONLY=True,
)

UPLOAD_ROOT = BASE_DIR / "uploads"
MAX_FILES = 5
FILE_LOCK = RLock()
ID_PATTERN = re.compile(r"[0-9a-f]{32}")

DOCX_MIME = (
    "application/vnd.openxmlformats-officedocument."
    "wordprocessingml.document"
)

FILE_GROUPS = {
    "structures": {
        "title": "Загрузка структур .sdf",
        "extensions": [".sdf"],
    },
    "activity": {
        "title": "Загрузка таблиц активности .xlsx / .csv",
        "extensions": [".xlsx", ".csv"],
    },
    "synthetic": {
        "title": "Загрузка записок синтетика .doc / .docx",
        "extensions": [".doc", ".docx"],
    },
    "biologist": {
        "title": "Загрузка записок биолога .doc / .docx",
        "extensions": [".doc", ".docx"],
    },
}

THRESHOLD_GROUPS = {
    "usp1": "Пороги категорий по IC50 для фермента USP1",
    "mda": "Пороги категорий по IC50 для клеток линии MDA-MB-436",
}

THRESHOLD_DEFAULTS = ("50", "500", "5000")

SECTION_NAMES = {
    "summary": "Summary",
    "description": "Detailed description",
    "examples": "Examples",
    "claims": "Claims",
}

CORRECTION_NAMES = {"all": "Вся заявка", **SECTION_NAMES}

def get_secret_key():
    configured_key = os.environ.get("FLASK_SECRET_KEY")
    if configured_key:
        return configured_key

    folder = Path(app.instance_path)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "secret.key"

    try:
        with path.open("xb") as file:
            file.write(secrets.token_bytes(32))
    except FileExistsError:
        pass

    return path.read_bytes()

app.secret_key = get_secret_key()

# ----------------------------------------------------------------------
# Сессия, файлы и кэш
# ----------------------------------------------------------------------

def session_folder():
    session_id = session.get("upload_session")
    if not isinstance(session_id, str) or not ID_PATTERN.fullmatch(session_id):
        session_id = uuid.uuid4().hex
        session["upload_session"] = session_id
    return UPLOAD_ROOT / session_id

def cache_folder():
    return session_folder() / "_backend_v2"

def list_files(kind):
    folder = session_folder() / kind
    if not folder.is_dir():
        return []

    items = []
    for path in sorted(folder.iterdir(), key=lambda p: p.stat().st_mtime_ns):
        file_id, separator, name = path.name.partition("__")
        if separator and ID_PATTERN.fullmatch(file_id) and path.is_file():
            items.append({
                "id": file_id,
                "name": name,
                "size": path.stat().st_size,
            })

    return items

def all_files():
    with FILE_LOCK:
        return {kind: list_files(kind) for kind in FILE_GROUPS}

def safe_display_name(filename):
    name = filename.replace("\\", "/").rsplit("/", 1)[-1]
    name = re.sub(r'[<>:"|?*\x00-\x1f]', "_", name).strip().rstrip(". ")

    if not name or len(name.encode("utf-8")) > 200:
        raise ValueError("Имя файла пустое или слишком длинное.")

    return name

def source_path(kind, item):
    return session_folder() / kind / f"{item['id']}__{item['name']}"

# ----------------------------------------------------------------------
# Вызов существующего backend
# ----------------------------------------------------------------------

def read_activity_table(path, work_dir):
    """XLSX читается непосредственно matcher.py; CSV — через временный XLSX."""
    if path.suffix.lower() == ".xlsx":
        return matcher.parse_excel(path)

    if path.suffix.lower() != ".csv":
        raise ValueError("Ожидался файл XLSX или CSV.")

    with path.open("r", encoding="utf-8-sig", newline="") as source:
        sample = source.read(8192)
        if not sample.strip():
            raise ValueError("CSV-файл пуст.")

        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=";,\t")
        except csv.Error as error:
            raise ValueError(
                "Не удалось определить разделитель CSV. "
                "Используйте запятую, точку с запятой или табуляцию."
            ) from error

        source.seek(0)

        with TemporaryDirectory(dir=work_dir) as temporary:
            excel_path = Path(temporary) / "activity.xlsx"
            workbook = Workbook(write_only=True)
            sheet = workbook.create_sheet("CSV")

            try:
                for row in csv.reader(source, dialect):
                    cells = []
                    for value in row:
                        cell = WriteOnlyCell(sheet, value=value)
                        # Содержимое CSV читаем как данные, не как формулы Excel.
                        cell.data_type = "s"
                        cells.append(cell)
                    sheet.append(cells)

                workbook.save(excel_path)
            finally:
                workbook.close()

            return matcher.parse_excel(excel_path)

def process_backend_file(kind, path):
    """
    structures → parsers.parse_sdf() и markush.build_options()
    activity   → matcher.parse_excel() или адаптер CSV
    Word       → только хранение, т.к. в данном backend нет Word-парсера
    """
    if kind not in {"structures", "activity"}:
        return None

    file_id, original_name = path.name.split("__", 1)
    directory = cache_folder() / file_id
    result_path = directory / "result.json"

    if result_path.is_file():
        return json.loads(result_path.read_text(encoding="utf-8"))

    directory.mkdir(parents=True, exist_ok=True)

    try:
        if kind == "structures":
            records = parsers.parse_sdf(path, png_dir=directory / "png")

            # Внутри build_options вызываются markush_split, markush_verify
            # и, если схема построена, markush_draw.
            options = markush.build_options(path)
            options["source"]["file"] = original_name

            result = {
                "id": file_id,
                "name": original_name,
                "records": records,
                "options": options,
            }
        else:
            rows = read_activity_table(path, directory)
            result = {
                "id": file_id,
                "name": original_name,
                "rows": [asdict(row) for row in rows],
            }

        temporary = directory / "result.tmp"
        temporary.write_text(
            json.dumps(result, ensure_ascii=False, allow_nan=False),
            encoding="utf-8",
        )
        temporary.replace(result_path)
        return result

    except (
        ValueError,
        RuntimeError,
        BadZipFile,
        InvalidFileException,
        csv.Error,
    ) as error:
        shutil.rmtree(directory, ignore_errors=True)
        raise ValueError(f"{original_name}: {error}") from error

def processed_files(kind):
    with FILE_LOCK:
        return [
            process_backend_file(kind, source_path(kind, item))
            for item in list_files(kind)
        ]

def find_structure(file_id):
    if not isinstance(file_id, str) or not ID_PATTERN.fullmatch(file_id):
        raise ValueError("Некорректный идентификатор SDF.")

    with FILE_LOCK:
        for item in list_files("structures"):
            if item["id"] == file_id:
                return process_backend_file("structures", source_path("structures", item))

    raise ValueError("Исходный SDF не найден. Возможно, файл был удалён.")

def build_formula_list():
    """
    Одна карточка на каждую реально построенную схему.
    Источники с formula=None возвращаются отдельно, не увеличивая N.
    """
    formulas = []
    skipped = []

    for source in processed_files("structures"):
        options = source["options"]
        total = options["source"]["record_count"]

        if options["formula"] is None:
            issues = options["breadths"]["narrow"]["coverage"]["missing"]
            skipped.append({
                "name": source["name"],
                "reason": (
                    issues[0]["reason"]
                    if issues
                    else "Общая формула не построена."
                ),
            })
            continue

        breadths = []
        for key, entry in options["breadths"].items():
            coverage = entry["coverage"]
            covered_count = len(coverage["covered"])

            breadths.append({
                "id": key,
                "label": entry["label"],
                "description": entry["description"],
                "covered": covered_count,
                "total": total,
                "selectable": covered_count > 0 and not coverage["missing"],
            })

        formulas.append({
            "id": source["id"],
            "name": source["name"],
            "record_count": total,
            "image_url": f"/api/backend/markush/{source['id']}/image",
            "breadths": breadths,
        })

    return {"formulas": formulas, "skipped": skipped}

def read_markush_selection(data):
    """
    Браузер передаёт не номер карточки, а:
    {"file_id": "...", "breadth": "narrow" | "medium" | "wide"}.
    """
    choice = data.get("markush_selection")
    if choice is None:
        return None

    if not isinstance(choice, dict):
        raise ValueError("Некорректный выбор формулы Маркуша.")

    breadth = choice.get("breadth")
    if not isinstance(breadth, str) or breadth not in markush.BREADTHS:
        raise ValueError("Неизвестная широта формулы Маркуша.")

    source = find_structure(choice.get("file_id"))

    # Окончательная проверка выполняется backend, а не браузером.
    return markush.select_markush(source["options"], breadth)

def build_backend_registry():
    sources = processed_files("structures")
    tables = processed_files("activity")

    sdf_records = []
    for source in sources:
        for record in source["records"]:
            sdf_records.append({
                **record,
                "source_file_id": source["id"],
                "source_sdf": source["name"],
            })

    excel_records = []
    for table in tables:
        for row in table["rows"]:
            excel_records.append(matcher.ExcelActivity(
                **{
                    **row,
                    "sheet": f"{table['name']} / {row['sheet']}",
                    "usp1_cell": f"{table['name']} / {row['usp1_cell']}",
                    "mda_cell": f"{table['name']} / {row['mda_cell']}",
                }
            ))

    if sources and tables:
        registry, report = matcher.match_records(sdf_records, excel_records)
    else:
        registry = sdf_records
        report = None

    return {
        "registry": registry,
        "report": report,
        "structure_count": len(sources),
        "table_count": len(tables),
        "activity_rows": len(excel_records),
    }

# ----------------------------------------------------------------------
# Загрузка, удаление и сброс
# ----------------------------------------------------------------------

@app.get("/")
def index():
    return render_template(
        "index.html",
        file_groups=FILE_GROUPS,
        files=all_files(),
        threshold_groups=THRESHOLD_GROUPS,
        defaults=THRESHOLD_DEFAULTS,
        section_names=SECTION_NAMES,
    )

@app.get("/api/files")
def get_files():
    return jsonify(files=all_files())

@app.post("/api/upload/<kind>")
def upload(kind):
    if kind not in FILE_GROUPS:
        return jsonify(error="Неизвестный раздел загрузки."), 404

    incoming = [f for f in request.files.getlist("files") if f.filename]
    if not incoming:
        raise ValueError("Выберите хотя бы один файл.")

    allowed = FILE_GROUPS[kind]["extensions"]
    prepared = []

    for file in incoming:
        name = safe_display_name(file.filename)
        if Path(name).suffix.lower() not in allowed:
            raise ValueError(
                f"Для этого раздела подходят файлы: {', '.join(allowed)}."
            )
        prepared.append((file, name))

    with FILE_LOCK:
        if len(list_files(kind)) + len(prepared) > MAX_FILES:
            raise ValueError("В одном окне можно загрузить до 5 файлов.")

        folder = session_folder() / kind
        folder.mkdir(parents=True, exist_ok=True)
        created = []

        try:
            for file, name in prepared:
                file_id = uuid.uuid4().hex
                path = folder / f"{file_id}__{name}"
                created.append((file_id, path))
                file.save(path)
                process_backend_file(kind, path)

        except Exception:
            # Если один файл не прочитан, откатываем только эту загрузку.
            for file_id, path in created:
                path.unlink(missing_ok=True)
                shutil.rmtree(cache_folder() / file_id, ignore_errors=True)
            raise

        return jsonify(files=list_files(kind))

@app.delete("/api/files/<kind>/<file_id>")
def delete_file(kind, file_id):
    if kind not in FILE_GROUPS or not ID_PATTERN.fullmatch(file_id):
        return jsonify(error="Некорректный файл."), 400

    with FILE_LOCK:
        for item in list_files(kind):
            if item["id"] == file_id:
                source_path(kind, item).unlink(missing_ok=True)
                shutil.rmtree(cache_folder() / file_id, ignore_errors=True)
                return jsonify(files=list_files(kind))

    return jsonify(error="Файл не найден."), 404

@app.post("/api/reset")
def reset():
    with FILE_LOCK:
        folder = session_folder()
        if folder.exists():
            shutil.rmtree(folder)
    return jsonify(success=True)

# ----------------------------------------------------------------------
# Формулы Маркуша
# ----------------------------------------------------------------------

@app.get("/api/backend/markush")
def get_formulas():
    return jsonify(build_formula_list())

@app.get("/api/backend/markush/<file_id>/image")
def get_formula_image(file_id):
    source = find_structure(file_id)
    formula = source["options"]["formula"]

    if formula is None:
        return jsonify(error="Для этого SDF нет схемы."), 404

    image = BytesIO(base64.b64decode(formula["diagram_png_base64"]))
    return send_file(image, mimetype="image/png", max_age=0)

@app.get("/api/backend/markush/preview")
def get_formula_preview():
    datasets = [
        {
            "id": source["id"],
            "name": source["name"],
            "options": source["options"],
        }
        for source in processed_files("structures")
    ]

    if not datasets:
        return "Сначала загрузите SDF-файл.", 404

    html = markush_preview.render_preview(datasets, breadth="narrow")
    return app.response_class(html, mimetype="text/html")

@app.get("/api/backend/markush/<file_id>/<breadth>")
def get_formula_definition(file_id, breadth):
    source = find_structure(file_id)
    return jsonify(markush.select_markush(source["options"], breadth))

# ----------------------------------------------------------------------
# Черновик и DOCX
# ----------------------------------------------------------------------

def read_thresholds(data):
    raw = data.get("thresholds", {})
    if not isinstance(raw, dict):
        raise ValueError("Некорректные пороговые значения.")

    result = {}

    for group, title in THRESHOLD_GROUPS.items():
        values = []
        numbers = []

        for letter, default in zip("abc", THRESHOLD_DEFAULTS):
            text = str(raw.get(f"{group}_{letter}", "")).strip() or default

            if len(text) > 40 or not re.fullmatch(r"[0-9]+(?:[.,][0-9]+)?", text):
                raise ValueError(f"{title}. Введите положительные числа.")

            numbers.append(Decimal(text.replace(",", ".")))
            values.append(text.replace(".", ","))

        if not 0 < numbers[0] < numbers[1] < numbers[2]:
            raise ValueError(f"{title}. Пороги должны возрастать слева направо.")

        result[group] = values

    return result

def clean_document_text(text):
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]", "", text)

def build_draft(data):
    if not isinstance(data, dict):
        raise ValueError("Некорректные данные заявки.")

    thresholds = read_thresholds(data)
    files = all_files()
    selection = read_markush_selection(data)
    analysis = build_backend_registry()

    selected_ids = data.get("component_ids", [])
    if not isinstance(selected_ids, list):
        raise ValueError("Некорректный список компонентов.")

    components = [
        item["name"]
        for item in files["structures"]
        if item["id"] in selected_ids
    ]

    summary = []
    if selection:
        summary.append(
            f"Формула Маркуша: {selection['source']['file']}. "
            f"Широта: {selection['breadth']['label']}."
        )
        summary.append(
            f"Покрыто записей: {len(selection['coverage']['covered'])} "
            f"из {selection['source']['record_count']}."
        )
    else:
        summary.append("Формула Маркуша не выбрана.")

    summary.append("Выбранные файлы структур: " + (", ".join(components) or "нет") + ".")

    if analysis["structure_count"]:
        summary.append(
            f"Файлов SDF: {analysis['structure_count']}. "
            f"Прочитано записей соединений: {len(analysis['registry'])}."
        )

    description = []
    for group, title in THRESHOLD_GROUPS.items():
        a, b, c = thresholds[group]
        description.append(f"{title} (нМ): 0 < A ≤ {a} < B ≤ {b} < C ≤ {c} < D.")

    if analysis["table_count"]:
        description.append(
            f"Таблиц активности: {analysis['table_count']}. "
            f"Строк соединений: {analysis['activity_rows']}."
        )

    report = analysis["report"]
    if report is not None:
        description.append(
            f"Сопоставлено по Compound_No: {report['matched_compounds']}. "
            f"Расхождений: {report['discrepancy_count']}."
        )
        for issue in report["discrepancies"]:
            message = issue["message"]
            if issue.get("excel_cell"):
                message += f" Источник: {issue['excel_cell']}."
            description.append(message)
    elif analysis["structure_count"] or analysis["table_count"]:
        description.append("Для сверки необходимы и SDF, и таблица активности.")

    materials = [
        item["name"]
        for group in ("activity", "synthetic", "biologist")
        for item in files[group]
    ]

    sections = {
        "summary": summary,
        "description": description,
        "examples": materials or ["Материалы для примеров пока не загружены."],
        "claims": ["Текст формулы изобретения пока не заполнен."],
    }

    raw_notes = data.get("corrections", {})
    if not isinstance(raw_notes, dict):
        raise ValueError("Некорректный формат правок.")

    notes = {}
    for key in CORRECTION_NAMES:
        text = raw_notes.get(key, "")
        if not isinstance(text, str):
            raise ValueError("Правка должна содержать текст.")

        text = clean_document_text(text).strip()
        if text:
            notes[key] = text

    return sections, notes, selection

@app.post("/api/draft")
def preview_draft():
    sections, _, _ = build_draft(request.get_json())
    return jsonify(sections=sections)

@app.post("/api/download")
def download():
    sections, notes, selection = build_draft(request.get_json())
    document = Document()

    for style_name, size in (("Normal", 16.5), ("Heading 1", 24)):
        font = document.styles[style_name].font
        font.name = "Segoe UI"
        font.size = Pt(size)
        font.color.rgb = RGBColor.from_string("111111")

    document.add_heading("Патентная заявка", level=1)

    for key, title in SECTION_NAMES.items():
        document.add_heading(title, level=1)

        for paragraph in sections[key]:
            document.add_paragraph(clean_document_text(paragraph))

        if key == "summary" and selection:
            png = base64.b64decode(selection["formula"]["diagram_png_base64"])
            document.add_picture(BytesIO(png), width=Inches(5.8))

    if notes:
        document.add_heading("Правки", level=1)
        for key, text in notes.items():
            paragraph = document.add_paragraph()
            paragraph.add_run(CORRECTION_NAMES[key]).bold = True
            document.add_paragraph(text)

    output = BytesIO()
    document.save(output)
    output.seek(0)

    return send_file(
        output,
        mimetype=DOCX_MIME,
        as_attachment=True,
        download_name="patent_application.docx",
        max_age=0,
    )

@app.errorhandler(ValueError)
def invalid_value(error):
    return jsonify(error=str(error)), 400

@app.errorhandler(413)
def upload_too_large(_error):
    return jsonify(error="За один раз можно отправить до 100 МБ."), 413

@app.errorhandler(500)
def internal_error(_error):
    return jsonify(
        error="Не удалось обработать запрос. Подробности — в терминале Flask."
    ), 500

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", "5000")))