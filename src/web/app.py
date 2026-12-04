import base64
import csv
import json
import os
import re
import secrets
import shutil
import sys
import uuid
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import RLock
from time import monotonic
from zipfile import BadZipFile

from docx import Document
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor
from docx.table import Table
from flask import Flask, jsonify, render_template, request, send_file, session, url_for
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.utils.exceptions import InvalidFileException

BASE_DIR = Path(__file__).resolve().parent
SRC_DIR = BASE_DIR.parent

if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from backend import markush, markush_preview, matcher, parsers, patent_tables, section_prompts

app = Flask(__name__)
app.config.update(
    MAX_CONTENT_LENGTH=100 * 1024 * 1024,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_HTTPONLY=True,
)

UPLOAD_ROOT = BASE_DIR / "uploads"
FILE_LOCK = RLock()
GENERATION_TIMEOUT = 5 * 60 * 60  # seconds per Ollama call
GENERATION_POOL = ThreadPoolExecutor(max_workers=4)
GENERATION_LOCK = RLock()
GENERATION_JOBS = {}
ID_PATTERN = re.compile(r"[0-9a-f]{32}")

DOCX_MIME = (
    "application/vnd.openxmlformats-officedocument."
    "wordprocessingml.document"
)

FILE_GROUPS = {
    "structures": {
        "title": "Загрузка структур .sdf",
        "extensions": [".sdf"],
        "limit": 1,
    },
    "activity": {
        "title": "Загрузка таблиц активности .xlsx / .csv",
        "extensions": [".xlsx", ".csv"],
        "limit": 5,
    },
    "synthetic": {
        "title": "Загрузка записок синтетика .doc / .docx",
        "extensions": [".doc", ".docx"],
        "limit": 5,
    },
    "biologist": {
        "title": "Загрузка записок биолога .doc / .docx",
        "extensions": [".doc", ".docx"],
        "limit": 5,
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
    configured = os.environ.get("FLASK_SECRET_KEY")
    if configured:
        return configured

    directory = Path(app.instance_path)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "secret.key"

    try:
        with path.open("xb") as file:
            file.write(secrets.token_bytes(32))
    except FileExistsError:
        pass

    return path.read_bytes()

app.secret_key = get_secret_key()

# Файлы текущей сессии

def session_folder():
    session_id = session.get("upload_session")

    if not isinstance(session_id, str) or not ID_PATTERN.fullmatch(session_id):
        session_id = uuid.uuid4().hex
        session["upload_session"] = session_id

    return UPLOAD_ROOT / session_id

def cache_folder():
    # Совместимость со старым кэшем.
    return session_folder() / "_backend_v2"

def list_files(kind):
    directory = session_folder() / kind
    if not directory.is_dir():
        return []

    result = []
    for path in sorted(directory.iterdir(), key=lambda p: p.stat().st_mtime_ns):
        file_id, separator, name = path.name.partition("__")
        if separator and ID_PATTERN.fullmatch(file_id) and path.is_file():
            result.append({
                "id": file_id,
                "name": name,
                "size": path.stat().st_size,
            })

    return result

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

def limit_error(kind):
    if kind == "structures":
        return "Можно загрузить только один SDF. Чтобы заменить его, удалите предыдущий файл."
    return "В этом окне можно загрузить не более 5 файлов."

# Чтение SDF и таблиц

def read_activity_table(path, work_dir):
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
                        cell.data_type = "s"
                        cells.append(cell)
                    sheet.append(cells)

                workbook.save(excel_path)
            finally:
                workbook.close()

            return matcher.parse_excel(excel_path)

def process_backend_file(kind, path):
    if kind not in {"structures", "activity"}:
        return None

    file_id, original_name = path.name.split("__", 1)
    directory = cache_folder() / file_id
    result_path = directory / ("activity-v2.json" if kind == "activity" else "result.json")

    if result_path.is_file():
        return json.loads(result_path.read_text(encoding="utf-8"))

    directory.mkdir(parents=True, exist_ok=True)

    try:
        if kind == "structures":
            records = parsers.parse_sdf(path, png_dir=directory / "png")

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

    except (ValueError, RuntimeError, BadZipFile, InvalidFileException, csv.Error) as error:
        shutil.rmtree(directory, ignore_errors=True)
        raise ValueError(f"{original_name}: {error}") from error

def processed_files(kind):
    with FILE_LOCK:
        return [
            process_backend_file(kind, source_path(kind, item))
            for item in list_files(kind)
        ]

def current_structure():
    """Return the current SDF."""
    with FILE_LOCK:
        items = list_files("structures")

        if len(items) > 1:
            raise ValueError(
                "В этой сессии остались несколько SDF. "
                "На первом этапе удалите лишние файлы и оставьте один."
            )

        if not items:
            return None

        return process_backend_file("structures", source_path("structures", items[0]))

def structure_by_id(file_id):
    source = current_structure()

    if source is None or source["id"] != file_id:
        raise ValueError("SDF был удалён или заменён. Вернитесь на первый этап.")

    return source

def formula_state():
    source = current_structure()

    if source is None:
        return {
            "formula": None,
            "message": "Чтобы выбрать широту формулы, загрузите SDF на первом этапе.",
        }

    options = source["options"]

    if options["formula"] is None:
        missing = options["breadths"]["narrow"]["coverage"]["missing"]
        reason = missing[0]["reason"] if missing else "Общий каркас не найден."
        return {
            "formula": None,
            "message": f"Для файла «{source['name']}» схема не построена. {reason}",
        }

    breadths = []
    for key in ("narrow", "medium", "wide"):
        entry = options["breadths"][key]
        coverage = entry["coverage"]
        breadths.append({
            "id": key,
            "label": entry["label"],
            "selectable": bool(coverage["covered"]) and not coverage["missing"],
        })

    return {
        "formula": {
            "file_id": source["id"],
            "name": source["name"],
            "image_url": f"/api/backend/markush/{source['id']}/image",
            "breadths": breadths,
        },
        "message": (
            ""
            if any(item["selectable"] for item in breadths)
            else "Схема построена, но ни одна широта не покрывает все записи SDF."
        ),
    }

def build_registry(source):
    tables = processed_files("activity")
    sdf_records = source["records"] if source else []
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

    if source and tables:
        registry, report = matcher.match_records(sdf_records, excel_records)
    else:
        registry, report = sdf_records, None

    return registry, report, len(tables), len(excel_records)

# Страница и загрузки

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

@app.post("/api/test-summary")
def generate_test_summary():
    prompt = (
        "Write one sentence in English for the abstract of a patent application. "
        "Return only the sentence. Use only this fact: the device records temperature."
    )

    return generate_text(prompt)

@app.post("/api/generate/<section>")
def generate_section(section):
    if section not in SECTION_NAMES:
        return jsonify(error="Неизвестный раздел."), 404
    data = request.get_json()
    prompt = data.get("prompt") if isinstance(data, dict) else None
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("Промпт раздела пуст.")
    if request.headers.get("Prefer") == "respond-async":
        owner = session_folder().name
        with GENERATION_LOCK:
            for key, (_, future, started) in list(GENERATION_JOBS.items()):
                if future.done() and monotonic() - started > GENERATION_TIMEOUT + 3600:
                    del GENERATION_JOBS[key]
            if sum(not future.done() for _, future, _ in GENERATION_JOBS.values()) >= 4:
                return jsonify(error="Модель занята. Попробуйте позже."), 429
            job = uuid.uuid4().hex
            GENERATION_JOBS[job] = (owner, GENERATION_POOL.submit(model_result, prompt), monotonic())
        return jsonify(status_url=url_for("generation_status", job=job)), 202
    return generate_text(prompt)


@app.get("/api/generation-status/<job>")
def generation_status(job):
    with GENERATION_LOCK:
        record = GENERATION_JOBS.get(job)
    if not record or record[0] != session_folder().name:
        return jsonify(error="Задача не найдена. Запустите генерацию раздела ещё раз."), 404
    if not record[1].done():
        return jsonify(status="running"), 202
    payload, status = record[1].result()
    return jsonify(payload), status


def generate_text(prompt):
    payload, status = model_result(prompt)
    return jsonify(payload), status


def model_result(prompt):
    try:
        result = subprocess.run(
            [
                "docker", "exec", "-i", "ollama-ollama-1",
                "ollama", "run", "patent-assistant:step2", "--think=false", "--hidethinking",
            ],
            input=prompt,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=GENERATION_TIMEOUT,
            check=True,
        )
    except subprocess.TimeoutExpired:
        return {"error": "Модель не успела ответить за 5 часов."}, 504
    except (OSError, subprocess.CalledProcessError):
        app.logger.exception("Не удалось вызвать Ollama")
        return {"error": "Не удалось вызвать Ollama. Проверьте контейнер и модель."}, 502

    answer = re.sub(r"<think>.*?(?:</think>|$)", "", result.stdout, flags=re.S)
    text = clean_document_text(answer).strip()
    if not text:
        return {"error": "Модель вернула пустой ответ."}, 502

    return {"text": text}, 200

@app.post("/api/upload/<kind>")
def upload(kind):
    if kind not in FILE_GROUPS:
        return jsonify(error="Неизвестный раздел загрузки."), 404

    incoming = [file for file in request.files.getlist("files") if file.filename]
    if not incoming:
        raise ValueError("Выберите файл для загрузки.")

    group = FILE_GROUPS[kind]
    prepared = []

    for file in incoming:
        name = safe_display_name(file.filename)

        if Path(name).suffix.lower() not in group["extensions"]:
            allowed = ", ".join(group["extensions"])
            raise ValueError(f"Для этого раздела подходят файлы: {allowed}.")

        prepared.append((file, name))

    with FILE_LOCK:
        if len(list_files(kind)) + len(prepared) > group["limit"]:
            raise ValueError(limit_error(kind))

        directory = session_folder() / kind
        directory.mkdir(parents=True, exist_ok=True)
        created = []

        try:
            for file, name in prepared:
                file_id = uuid.uuid4().hex
                path = directory / f"{file_id}__{name}"
                created.append((file_id, path))

                file.save(path)
                process_backend_file(kind, path)

        except Exception:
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
        directory = session_folder()
        if directory.exists():
            shutil.rmtree(directory)

    return jsonify(success=True)

# Единственная формула и три широты

@app.get("/api/backend/markush")
def get_formula():
    return jsonify(formula_state())

@app.get("/api/backend/markush/<file_id>/image")
def get_formula_image(file_id):
    source = structure_by_id(file_id)
    formula = source["options"]["formula"]

    if formula is None:
        return jsonify(error="Для этого SDF нет схемы."), 404

    png = base64.b64decode(formula["diagram_png_base64"])
    return send_file(BytesIO(png), mimetype="image/png", max_age=0)

@app.get("/api/backend/markush/preview")
def get_formula_preview():
    source = current_structure()
    if source is None:
        return "Сначала загрузите SDF-файл.", 404

    datasets = [{
        "id": source["id"],
        "name": source["name"],
        "options": source["options"],
    }]

    html = markush_preview.render_preview(datasets, breadth="narrow")
    return app.response_class(html, mimetype="text/html")

@app.get("/api/backend/markush/<file_id>/<breadth>")
def get_formula_definition(file_id, breadth):
    source = structure_by_id(file_id)
    return jsonify(markush.select_markush(source["options"], breadth))

# Черновик заявки

def read_thresholds(data):
    raw = data.get("thresholds", {})
    if not isinstance(raw, dict):
        raise ValueError("Некорректные пороговые значения.")

    result = {}

    for group, title in THRESHOLD_GROUPS.items():
        numbers = []
        values = []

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

def read_selection(data, source):
    choice = data.get("markush_selection")

    if choice is None:
        if source and source["options"]["formula"] is not None:
            available = any(
                entry["coverage"]["covered"] and not entry["coverage"]["missing"]
                for entry in source["options"]["breadths"].values()
            )
            if available:
                raise ValueError("На втором этапе выберите широту формулы Маркуша.")
        return None

    if not isinstance(choice, dict):
        raise ValueError("Некорректный выбор широты.")

    if source is None or choice.get("file_id") != source["id"]:
        raise ValueError("SDF изменился. Вернитесь к выбору широты.")

    breadth = choice.get("breadth")
    if not isinstance(breadth, str) or breadth not in markush.BREADTHS:
        raise ValueError("Неизвестная широта формулы Маркуша.")

    return markush.select_markush(source["options"], breadth)

@app.post("/api/draft")
def preview_draft():
    data = request.get_json()
    if not isinstance(data, dict):
        raise ValueError("Некорректные данные заявки.")
    batch_id = uuid.uuid4().hex
    with FILE_LOCK:
        read_thresholds(data)
        source = current_structure()
        selection = read_selection(data, source)
        registry, report, _, _ = build_registry(source)
        # Keep unmatched activity records.
        registered = {row.get("compound_no") for row in registry}
        registry = list(registry)
        for table in processed_files("activity"):
            for row in table["rows"]:
                if row["compound_no"] not in registered:
                    registry.append({"compound_no": row["compound_no"],
                                     "excel_usp1_ic50_nm": row["usp1_ic50_nm"],
                                     "excel_mda_ic50_nm": row["mda_ic50_nm"]})
        files = all_files()
        prompts = section_prompts.build_section_prompts(
            selection=selection, registry=registry, report=report,
            synthetic_files=[(f["name"], source_path("synthetic", f)) for f in files["synthetic"]],
            biology_files=[(f["name"], source_path("biologist", f)) for f in files["biologist"]],
        )
        section_prompts.write_section_prompts(cache_folder() / "prompts" / batch_id, prompts)
    return jsonify(prompts=prompts, prompt_files={
        key: {"name": name, "url": url_for("download_section_prompt", batch_id=batch_id, section=key)}
        for key, name in section_prompts.PROMPT_FILENAMES.items()
    })

@app.get("/api/prompts/<batch_id>/<section>")
def download_section_prompt(batch_id, section):
    filename = section_prompts.PROMPT_FILENAMES.get(section)
    if filename is None or not ID_PATTERN.fullmatch(batch_id):
        return jsonify(error="Промпт не найден."), 404

    with FILE_LOCK:
        path = cache_folder() / "prompts" / batch_id / filename
        if not path.is_file():
            return jsonify(error="Промпт не найден."), 404
        output = BytesIO(path.read_bytes())
    return send_file(output, mimetype="text/plain", as_attachment=True, download_name=filename, max_age=0)

@app.post("/api/download")
def download():
    data = request.get_json()
    if not isinstance(data, dict):
        raise ValueError("Некорректные данные заявки.")
    sections = data.get("sections")
    if not isinstance(sections, dict) or sections.keys() != SECTION_NAMES.keys() or not all(
        isinstance(text, str) for text in sections.values()
    ):
        raise ValueError("Передайте тексты всех четырёх разделов.")
    thresholds = read_thresholds(data)
    source = current_structure()
    read_selection(data, source)
    document = Document()

    for style_name, size in (("Normal", 16.5), ("Heading 1", 24)):
        font = document.styles[style_name].font
        font.name = "Segoe UI"
        font.size = Pt(size)
        font.color.rgb = RGBColor.from_string("111111")

    document.add_heading("Patent Application", level=0)

    for key, title in SECTION_NAMES.items():
        document.add_heading(title, level=1)

        for paragraph in sections[key].splitlines():
            document.add_paragraph(clean_document_text(paragraph))

        if key == "summary" and source and source["options"]["formula"]:
            # Reuse preview bytes.
            png = base64.b64decode(source["options"]["formula"]["diagram_png_base64"])
            document.add_picture(BytesIO(png), width=Inches(5.8))

        if key == "description":
            tables = [(source_path("activity", t), t["rows"]) for t in processed_files("activity")]
            patent_tables.append_tables(document, tables, thresholds, source["records"] if source else [])

    output = BytesIO()
    document.save(output)

    if request.accept_mimetypes.best == "application/json":
        return jsonify(
            preview=document_preview(document),
            text="\n\n".join(
                title + "\n" + sections[key] for key, title in SECTION_NAMES.items()
            ),
            docx=base64.b64encode(output.getvalue()).decode("ascii"),
        )

    output.seek(0)

    return send_file(
        output,
        mimetype=DOCX_MIME,
        as_attachment=True,
        download_name="patent_application.docx",
        max_age=0,
    )

def document_preview(document):
    """Preview DOCX blocks in order."""
    def pictures(paragraph):
        images = []
        for blip in paragraph._p.xpath(".//a:blip"):
            part = paragraph.part.related_parts[blip.get(qn("r:embed"))]
            images.append("data:image/png;base64," + base64.b64encode(part.blob).decode("ascii"))
        return images

    blocks = []
    for block in document.iter_inner_content():
        if isinstance(block, Table):
            blocks.append({"rows": [[
                {"text": cell.text, "images": [img for p in cell.paragraphs for img in pictures(p)]}
                for cell in row.cells
            ] for row in block.rows]})
        else:
            blocks.append({"text": block.text, "images": pictures(block)})
    return blocks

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
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "5000")))
