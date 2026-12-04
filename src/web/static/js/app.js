"use strict";

const byId = (id) => document.getElementById(id);

const state = {
    stage: 1,
    busy: false,
    files: JSON.parse(byId("initial-files").textContent),
    formula: null,
    selection: null,
    sections: {},
    prompts: {},
    pending: {},
    draftKey: null,
    documentBlob: null
};

const sectionNames = JSON.parse(byId("section-names").textContent);
const sectionOrder = ["summary", "description", "examples", "claims"];

const nextButton = byId("next-button");
const backButton = byId("back-button");
const workspace = byId("workspace");
const breadthSelect = byId("markush-breadth");
const sectionSelect = byId("correction-section");


const stages = [...document.querySelectorAll("[data-stage]")];
const progressSteps = [...document.querySelectorAll("[data-step]")];
const uploadBoxes = [...document.querySelectorAll(".upload-box")];
const thresholdInputs = [...document.querySelectorAll("[data-threshold]")];

function setStatus(text = "") {
    byId("status").textContent = text;
}

function makeElement(tag, className, text) {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text !== undefined) element.textContent = text;
    return element;
}

async function checkedFetch(path, options = {}) {
    const url = new URL(path, window.location.origin);
    const response = await fetch(url, options);

    if (!response.ok) {
        let message = `Ошибка запроса (${response.status}).`;
        let serverError = false;

        try {
            const data = await response.json();
            if (data.error) { message = data.error; serverError = true; }
        } catch {
            // Ответ не в JSON.
        }

        throw Object.assign(new Error(message), { status: response.status, serverError });
    }

    return response;
}

function postJSON(path, data, headers = {}) {
    return checkedFetch(path, {
        method: "POST",
        headers: { "Content-Type": "application/json", ...headers },
        body: JSON.stringify(data)
    });
}

async function runAction(action) {
    if (state.busy) return;

    state.busy = true;
    nextButton.disabled = true;
    backButton.disabled = true;
    workspace.inert = true;
    setStatus();

    try {
        await action();
    } catch (error) {
        console.error(error);
        setStatus(error.message || "Не удалось выполнить действие.");
    } finally {
        state.busy = false;
        nextButton.disabled = false;
        backButton.disabled = false;
        workspace.inert = false;
    }
}

function showStage(number) {
    state.stage = number;

    for (const stage of stages) {
        stage.hidden = Number(stage.dataset.stage) !== number;
    }

    for (const step of progressSteps) {
        const index = Number(step.dataset.step);
        step.classList.toggle("is-active", index <= number);

        if (index === number) {
            step.setAttribute("aria-current", "step");
        } else {
            step.removeAttribute("aria-current");
        }
    }

    nextButton.textContent = number === 4 ? "Скачать заявку" : "Далее";
    backButton.textContent = number === 1 ? "Сбросить" : "Назад";
}

/* Этап 1. Файлы */

function renderFiles() {
    for (const box of uploadBoxes) {
        const kind = box.dataset.kind;
        const files = state.files[kind];
        const list = box.querySelector(".file-list");

        list.replaceChildren();

        if (!files.length) {
            const text = kind === "structures"
                ? "Файл пока не выбран"
                : "Файлы пока не выбраны";

            list.append(makeElement("li", "muted", text));
        }

        for (const file of files) {
            const row = makeElement("li", "file-row");
            const name = makeElement("span", "file-name", file.name);
            name.title = file.name;

            const remove = makeElement("button", "remove-file", "Удалить");
            remove.type = "button";
            remove.setAttribute("aria-label", `Удалить ${file.name}`);

            remove.addEventListener("click", () => runAction(async () => {
                const response = await checkedFetch(
                    `/api/files/${kind}/${file.id}`,
                    { method: "DELETE" }
                );

                state.files[kind] = (await response.json()).files;

                if (kind === "structures") clearFormula();

                renderFiles();
            }));

            row.append(name, remove);
            list.append(row);
        }
    }
}

for (const box of uploadBoxes) {
    const kind = box.dataset.kind;
    const limit = kind === "structures" ? 1 : 5;
    const input = box.querySelector('input[type="file"]');

    input.multiple = limit > 1;

    input.addEventListener("change", () => {
        const files = [...input.files];
        input.value = "";

        if (!files.length) return;

        runAction(async () => {
            if (state.files[kind].length + files.length > limit) {
                throw new Error(
                    kind === "structures"
                        ? "Можно загрузить только один SDF. Сначала удалите предыдущий файл."
                        : "В этом окне можно загрузить не более 5 файлов."
                );
            }

            const body = new FormData();
            for (const file of files) body.append("files", file);

            setStatus(
                kind === "structures"
                    ? "Чтение SDF и построение формулы Маркуша…"
                    : "Загрузка файлов…"
            );

            const response = await checkedFetch(`/api/upload/${kind}`, {
                method: "POST",
                body
            });

            state.files[kind] = (await response.json()).files;

            if (kind === "structures") clearFormula();

            renderFiles();
            setStatus();
        });
    });
}

/* Этап 1. Пороги */

function thresholdValue(input) {
    return input.value.trim() || input.placeholder;
}

function validateThresholds() {
    for (const group of document.querySelectorAll(".threshold-box")) {
        const inputs = group.querySelectorAll("[data-threshold]");
        const title = group.querySelector("h2").textContent.trim();
        let previous = 0;

        for (const input of inputs) {
            const text = thresholdValue(input);
            const number = Number(text.replace(",", "."));

            if (!/^[0-9]+(?:[.,][0-9]+)?$/.test(text) ||
                !Number.isFinite(number) || number <= 0) {
                throw new Error(`${title}. Введите положительные числа.`);
            }

            if (number <= previous) {
                throw new Error(`${title}. Пороги должны возрастать слева направо.`);
            }

            previous = number;
        }
    }
}

/* Выбор широты */

function setFormulaMessage(text = "") {
    const message = byId("markush-message");
    message.textContent = text;
    message.hidden = !text;
}

function clearFormula() {
    state.formula = null;
    state.selection = null;

    breadthSelect.replaceChildren();
    breadthSelect.disabled = true;
    byId("breadth-field").hidden = true;

    byId("formula-panel").hidden = true;
    byId("formula-image").removeAttribute("src");

    setFormulaMessage();
}

async function loadFormula() {
    if (state.files.structures.length > 1) {
        throw new Error("На первом этапе оставьте только один SDF-файл.");
    }

    const response = await checkedFetch("/api/backend/markush");
    const data = await response.json();
    const previous = state.selection;

    clearFormula();

    if (!data.formula) {
        const fallback = state.files.structures.length
            ? "Backend не смог построить общую формулу для этого SDF."
            : "Чтобы выбрать широту формулы, загрузите SDF на первом этапе.";

        setFormulaMessage(data.message || data.skipped?.[0]?.reason || fallback);
        return;
    }

    const raw = data.formula;
    const fileId = raw.file_id ?? raw.id;
    const breadths = raw.breadths ?? data.breadths;

    if (!fileId || !raw.image_url || !Array.isArray(breadths)) {
        throw new Error("Сервер вернул неполные данные формулы Маркуша.");
    }

    state.formula = { fileId, breadths };

    const image = byId("formula-image");
    image.src = new URL(raw.image_url, window.location.origin).href;
    image.alt = `Схема формулы Маркуша для файла ${raw.name}`;

    byId("formula-panel").hidden = false;
    byId("breadth-field").hidden = false;

    for (const breadth of breadths) {
        const option = document.createElement("option");
        option.value = breadth.id;
        option.textContent = breadth.label;
        option.disabled = !breadth.selectable;
        breadthSelect.append(option);
    }

    const available = breadths.filter(item => item.selectable);

    if (!available.length) {
        breadthSelect.selectedIndex = -1;
        setFormulaMessage(
            data.message || "Ни одна из трёх широт не покрывает все записи SDF."
        );
        return;
    }

    const restored = available.find(
        item => previous?.file_id === fileId && previous.breadth === item.id
    );

    const selected = restored || available[0];
    breadthSelect.disabled = false;
    breadthSelect.value = selected.id;
    state.selection = { file_id: fileId, breadth: selected.id };
}

breadthSelect.addEventListener("change", () => {
    if (!state.formula) return;

    const selected = state.formula.breadths.find(
        item => item.id === breadthSelect.value && item.selectable
    );

    if (selected) {
        state.selection = {
            file_id: state.formula.fileId,
            breadth: selected.id
        };
    }
});

/* Данные заявки */

function collectData() {
    const thresholds = {};

    for (const input of thresholdInputs) {
        thresholds[input.dataset.threshold] = thresholdValue(input);
    }

    return {
        thresholds,
        markush_selection: state.selection ? { ...state.selection } : null
    };
}

/* Редактор разделов */

// Черновик текущей вкладки.
const draftStorage = "patent-editor:tab:v1";
function saveDraft() {
    if (!state.draftKey) return;
    try {
        window.sessionStorage.setItem(draftStorage, JSON.stringify({
            signature: state.draftKey, prompts: state.prompts, sections: state.sections,
            pending: state.pending,
        }));
    } catch {
        // Сохраняем хотя бы ссылки.
        try {
            window.sessionStorage.setItem(draftStorage, JSON.stringify({
                signature: state.draftKey, pending: state.pending,
            }));
        } catch { /* In-memory reconnect still works. */ }
    }
}

function savedDraft() {
    try { return JSON.parse(window.sessionStorage.getItem(draftStorage)); }
    catch { return null; }
}

function renderDraft() {
    const selected = sectionSelect.value;
    const keys = selected === "all" ? sectionOrder : [selected];
    const preview = byId("draft-preview");
    preview.replaceChildren();
    for (const key of keys) {
        const block = makeElement("section", "draft-block");
        block.append(makeElement("h2", "small-heading", sectionNames[key]));
        const columns = makeElement("div", "correction-columns");
        for (const [caption, values] of [["Текст раздела", state.sections], ["Промпт раздела", state.prompts]]) {
            const label = makeElement("label", "preview-column", caption);
            const field = makeElement("textarea", "section-editor");
            field.setAttribute("aria-label", `${caption}: ${sectionNames[key]}`);
            field.value = values[key] ?? "";
            field.readOnly = Boolean(state.pending[key]);
            field.addEventListener("input", () => { values[key] = field.value; saveDraft(); });
            label.append(field);
            columns.append(label);
        }
        const button = makeElement("button", "", state.pending[key]
            ? `Продолжить ожидание ${sectionNames[key]}` : `Перегенерировать ${sectionNames[key]}`);
        button.type = "button";
        button.addEventListener("click", () => runAction(async () => {
            if (!state.pending[key] && state.sections[key] && !window.confirm(`Заменить только текст ${sectionNames[key]}?`)) return;
            await generateSection(key);
            setStatus(`${sectionNames[key]} обновлён.`);
        }));
        block.append(columns, button);
        preview.append(block);
    }
}

async function waitForJob(key) {
    const job = state.pending[key];
    let failures = 0;
    for (;;) {
        const seconds = failures ? Math.min(30, 3 * 2 ** failures) : 3;
        await new Promise(resolve => window.setTimeout(resolve, seconds * 1000));
        try {
            const response = await checkedFetch(job.url, { cache: "no-store" });
            if (response.status !== 202) return await response.json();
            failures = 0;
            const minutes = Math.floor((Date.now() - job.started) / 60000);
            setStatus(`${sectionNames[key]}: задача ещё не завершена. Ожидание: ${minutes} мин.`);
        } catch (error) {
            if (error.serverError || (error.status && ![408, 429, 500, 502, 503, 504].includes(error.status))) {
                delete state.pending[key];
                saveDraft();
                throw error;
            }
            if (++failures >= 12) {
                throw new Error("Нет связи. Нажмите «Продолжить ожидание»: новая задача не нужна.");
            }
            setStatus(`Нет связи с сервером. Повторяю проверку ${sectionNames[key]} без новой генерации…`);
        }
    }
}

async function generateSection(key) {
    setStatus(`Генерация ${sectionNames[key]}…`);
    try {
        let result;
        if (!state.pending[key]) {
            const response = await postJSON(`/api/generate/${key}`, { prompt: state.prompts[key] },
                                      { Prefer: "respond-async" });
            result = await response.json();
            if (response.status === 202) {
                state.pending[key] = { url: result.status_url, started: Date.now() };
                saveDraft();
            }
        }
        if (state.pending[key]) result = await waitForJob(key);
        state.sections[key] = result.text;
        delete state.pending[key];
        saveDraft();
    } catch (error) {
        throw new Error(`${sectionNames[key]}: ${error.message}`);
    } finally {
        renderDraft();
    }
}

async function enterEditor() {
    const data = collectData();
    const signature = JSON.stringify([state.files, data]);
    if (signature !== state.draftKey) {
        if (state.draftKey && !window.confirm("Исходные данные изменились. Создать новый черновик вместо текущего?")) return;
        const saved = savedDraft();
        const matching = saved?.signature === signature ? saved : null;
        if (matching?.prompts) state.prompts = matching.prompts;
        else {
            const response = await postJSON("/api/draft", data);
            state.prompts = (await response.json()).prompts;
        }
        state.sections = matching?.sections ?? {};
        state.pending = matching?.pending ?? {};
        state.draftKey = signature;
        saveDraft();
    }
    showStage(3);
    renderDraft();
    // Сохраняем готовые разделы.
    for (const key of sectionOrder) {
        if (state.pending[key] || !(key in state.sections)) await generateSection(key);
    }
    setStatus();
}

sectionSelect.addEventListener("change", renderDraft);

/* Экспорт DOCX */

async function openDocument() {
    const viewer = byId("ready-preview");
    state.documentBlob = null;

    showStage(4);
    setStatus();
    viewer.replaceChildren(
        makeElement("p", "viewer-message", "Формируется документ…")
    );

    try {
        const response = await checkedFetch("/api/download", {
            method: "POST",
            headers: {
                "Content-Type": "application/json",
                "Accept": "application/json"
            },
            body: JSON.stringify({
                ...collectData(),
                sections: Object.fromEntries(sectionOrder.map(key => [key, state.sections[key] ?? ""]))
            })
        });

        const { preview, docx } = await response.json();
        const bytes = Uint8Array.from(atob(docx), char => char.charCodeAt(0));

        state.documentBlob = new Blob([bytes], {
            type: "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        });

        const addContent = (element, item) => {
            element.textContent = item.text;
            for (const src of item.images) {
                const image = makeElement("img");
                image.src = src;
                image.alt = "Chemical structure";
                element.append(image);
            }
        };
        viewer.replaceChildren();
        for (const block of preview) {
            if (!block.rows) {
                const p = makeElement("p", "viewer-message");
                addContent(p, block);
                viewer.append(p);
                continue;
            }
            const table = makeElement("table");
            for (const row of block.rows) {
                const tr = table.insertRow();
                for (const cell of row) addContent(tr.insertCell(), cell);
            }
            viewer.append(table);
        }
    } catch (error) {
        viewer.replaceChildren(
            makeElement("p", "viewer-message", error.message)
        );
        throw error;
    }
}

function downloadDocument() {
    if (!state.documentBlob) {
        throw new Error("Документ ещё не сформирован.");
    }

    const url = URL.createObjectURL(state.documentBlob);
    const link = document.createElement("a");

    link.href = url;
    link.download = "patent_application.docx";
    document.body.append(link);
    link.click();
    link.remove();

    window.setTimeout(() => URL.revokeObjectURL(url), 10000);
}

/* Сброс и навигация */

async function resetApplication() {
    await checkedFetch("/api/reset", { method: "POST" });

    for (const kind of Object.keys(state.files)) {
        state.files[kind] = [];
    }

    for (const input of thresholdInputs) input.value = "";

    clearFormula();

    state.sections = {};
    state.prompts = {};
    state.draftKey = null;
    state.pending = {};
    try { window.sessionStorage.removeItem(draftStorage); } catch { /* unavailable */ }
    state.documentBlob = null;

    sectionSelect.value = "all";

    byId("draft-preview").replaceChildren();
    byId("ready-preview").replaceChildren();

    renderFiles();
    showStage(1);
    setStatus("Форма сброшена.");
}

nextButton.addEventListener("click", () => runAction(async () => {
    switch (state.stage) {
        case 1:
            validateThresholds();
            setStatus("Загрузка формулы Маркуша…");
            await loadFormula();
            showStage(2);
            setStatus();
            break;

        case 2:
            await enterEditor();
            break;

        case 3:
            if (sectionOrder.some(key => !state.sections[key]?.trim()) &&
                !window.confirm("Есть пустые разделы. Всё равно сформировать документ?")) return;
            await openDocument();
            break;

        case 4:
            downloadDocument();
            break;
    }
}));

backButton.addEventListener("click", () => runAction(async () => {
    if (state.stage === 1) {
        await resetApplication();
    } else {
        showStage(state.stage - 1);
    }
}));

renderFiles();
// Восстанавливаем параметры черновика.
try {
    const [files, data] = JSON.parse(savedDraft()?.signature ?? "null") ?? [];
    if (files && JSON.stringify(files) === JSON.stringify(state.files)) {
        for (const input of thresholdInputs) input.value = data.thresholds[input.dataset.threshold] ?? "";
        state.selection = data.markush_selection;
    }
} catch { /* Ignore stale drafts. */ }
showStage(1);
