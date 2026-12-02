import os
import re
import secrets
import shutil
import uuid
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from threading import RLock

from docx import Document
from docx.shared import Pt, RGBColor
from flask import Flask, jsonify, render_template, request, send_file, session

BASE_DIR = Path(__file__).resolve().parent
UPLOAD_ROOT = BASE_DIR / "uploads"
MAX_FILES = 5

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 100 * 1024 * 1024
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

def get_secret_key():
    configured_key = os.environ.get("FLASK_SECRET_KEY")
    if configured_key:
        return configured_key

    # Сохраняем ключ между запусками, чтобы Flask узнавал текущую сессию.
    folder = Path(app.instance_path)
    folder.mkdir(parents=True, exist_ok=True)
    key_path = folder / "secret.key"

    try:
        with key_path.open("xb") as file:
            file.write(secrets.token_bytes(32))
    except FileExistsError:
        pass

    return key_path.read_bytes()

app.secret_key = get_secret_key()
file_lock = RLock()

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

DOCX_MIME = (
    "application/vnd.openxmlformats-officedocument."
    "wordprocessingml.document"
)

def session_folder():
    session_id = session.get("upload_session", "")
    if not re.fullmatch(r"[0-9a-f]{32}", session_id):
        session_id = uuid.uuid4().hex
        session["upload_session"] = session_id
    return UPLOAD_ROOT / session_id

def list_files(kind):
    folder = session_folder() / kind
    if not folder.exists():
        return []

    files = []
    for path in sorted(folder.iterdir(), key=lambda p: p.stat().st_mtime_ns):
        file_id, separator, name = path.name.partition("__")
        if separator and re.fullmatch(r"[0-9a-f]{32}", file_id) and path.is_file():
            files.append({
                "id": file_id,
                "name": name,
                "size": path.stat().st_size,
            })
    return files

def all_files():
    with file_lock:
        return {kind: list_files(kind) for kind in FILE_GROUPS}

def safe_display_name(filename):
    # Оставляем кириллицу, убираем путь и недопустимые символы Windows.
    name = filename.replace("\\", "/").rsplit("/", 1)[-1]
    name = re.sub(r'[<>:"|?*\x00-\x1f]', "_", name).strip().rstrip(". ")
    if not name or len(name.encode("utf-8")) > 200:
        raise ValueError("Имя файла пустое или слишком длинное.")
    return name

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
        return jsonify(error="Выберите хотя бы один файл."), 400

    extensions = FILE_GROUPS[kind]["extensions"]
    prepared = []

    for file in incoming:
        name = safe_display_name(file.filename)
        if Path(name).suffix.lower() not in extensions:
            return jsonify(
                error=f"Для этого раздела подходят файлы {', '.join(extensions)}."
            ), 400
        prepared.append((file, name))

    with file_lock:
        if len(list_files(kind)) + len(prepared) > MAX_FILES:
            return jsonify(error="В одном окне можно загрузить до 5 файлов."), 400

        folder = session_folder() / kind
        folder.mkdir(parents=True, exist_ok=True)
        created = []

        try:
            for file, name in prepared:
                path = folder / f"{uuid.uuid4().hex}__{name}"
                created.append(path)
                file.save(path)
        except OSError:
            for path in created:
                path.unlink(missing_ok=True)
            return jsonify(error="Не удалось сохранить файлы на диск."), 500

        return jsonify(files=list_files(kind))

@app.delete("/api/files/<kind>/<file_id>")
def delete_file(kind, file_id):
    if kind not in FILE_GROUPS or not re.fullmatch(r"[0-9a-f]{32}", file_id):
        return jsonify(error="Некорректный файл."), 400

    with file_lock:
        folder = session_folder() / kind
        for path in folder.glob(f"{file_id}__*"):
            path.unlink()
            return jsonify(files=list_files(kind))

    return jsonify(error="Файл не найден."), 404

@app.post("/api/reset")
def reset():
    with file_lock:
        folder = session_folder()
        if folder.exists():
            shutil.rmtree(folder)
    return jsonify(success=True)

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

            number = Decimal(text.replace(",", "."))
            values.append(text.replace(".", ","))
            numbers.append(number)

        if not (0 < numbers[0] < numbers[1] < numbers[2]):
            raise ValueError(f"{title}. Пороги должны возрастать слева направо.")

        result[group] = values

    return result

def build_draft(data):
    if not isinstance(data, dict):
        raise ValueError("Некорректные данные заявки.")

    thresholds = read_thresholds(data)
    files = all_files()

    selected_ids = data.get("component_ids", [])
    if not isinstance(selected_ids, list):
        raise ValueError("Некорректный список компонентов.")

    components = [
        file["name"] for file in files["structures"]
        if file["id"] in selected_ids
    ]

    markush = data.get("markush_number")
    if markush is not None and (type(markush) is not int or not 1 <= markush <= 20):
        raise ValueError("Выберите одну из 20 формул Маркуша.")

    summary = [
        f"Формула Маркуша: № {markush}." if markush else "Формула Маркуша не выбрана.",
        "Выбранные структуры: " + (", ".join(components) or "нет") + ".",
    ]

    description = []
    for group, title in THRESHOLD_GROUPS.items():
        a, b, c = thresholds[group]
        description.append(f"{title} (нМ): 0 < A ≤ {a} < B ≤ {b} < C ≤ {c} < D.")

    materials = [
        file["name"]
        for group in ("activity", "synthetic", "biologist")
        for file in files[group]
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
        # Убираем управляющие символы, недопустимые внутри DOCX.
        text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]", "", text).strip()
        if text:
            notes[key] = text

    return sections, notes

@app.post("/api/draft")
def preview_draft():
    sections, _ = build_draft(request.get_json())
    return jsonify(sections=sections)

@app.post("/api/download")
def download():
    sections, notes = build_draft(request.get_json())
    document = Document()

    for style_name, size in (("Normal", 11), ("Heading 1", 16)):
        font = document.styles[style_name].font
        font.name = "Arial"
        font.size = Pt(size)
        font.color.rgb = RGBColor.from_string("111111")

    document.add_heading("Патентная заявка", level=1)

    for key, title in SECTION_NAMES.items():
        document.add_heading(title, level=1)
        for paragraph in sections[key]:
            document.add_paragraph(paragraph)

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

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", "5000")))