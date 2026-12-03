"use strict";

const byId = (id) => document.getElementById(id);

const state = {
    stage: 1,
    busy: false,
    files: JSON.parse(byId("initial-files").textContent),
    formula: null,
    selection: null,
    sections: {},
    corrections: {},
    documentBlob: null
};

const sectionNames = JSON.parse(byId("section-names").textContent);
const sectionOrder = ["summary", "description", "examples", "claims"];

const nextButton = byId("next-button");
const backButton = byId("back-button");
const workspace = byId("workspace");
const breadthSelect = byId("markush-breadth");
const sectionSelect = byId("correction-section");
const correctionText = byId("correction-text");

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

        try {
            const data = await response.json();
            if (data.error) message = data.error;
        } catch {
            // Прокси или Flask может вернуть HTML-страницу ошибки.
        }

        throw new Error(message);
    }

    return response;
}

function postJSON(path, data) {
    return checkedFetch(path, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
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

/* Этап 2. Одна формула и выбор широты */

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

/* Общие данные для черновика и DOCX */

function collectData() {
    const thresholds = {};

    for (const input of thresholdInputs) {
        thresholds[input.dataset.threshold] = thresholdValue(input);
    }

    return {
        thresholds,
        markush_selection: state.selection ? { ...state.selection } : null,
        corrections: { ...state.corrections }
    };
}

/* Этап 3. Просмотр раздела и правки */

function renderDraft() {
    const selected = sectionSelect.value;
    const keys = selected === "all" ? sectionOrder : [selected];
    const preview = byId("draft-preview");

    preview.replaceChildren();

    for (const key of keys) {
        const block = makeElement("section", "draft-block");
        block.append(makeElement("h3", "", sectionNames[key]));

        for (const paragraph of state.sections[key] || []) {
            block.append(makeElement("p", "", paragraph));
        }

        preview.append(block);
    }

    correctionText.value = state.corrections[selected] || "";
}

sectionSelect.addEventListener("change", renderDraft);

correctionText.addEventListener("input", () => {
    state.corrections[sectionSelect.value] = correctionText.value;
});

/* Этап 4. Просмотр и скачивание DOCX */

async function openDocument() {
    const viewer = byId("ready-preview");
    state.documentBlob = null;

    showStage(4);
    setStatus();
    viewer.replaceChildren(
        makeElement("p", "viewer-message", "Модель готовит ответ…")
    );

    try {
        const response = await checkedFetch("/api/download", {
            method: "POST",
            headers: {
                "Content-Type": "application/json",
                "Accept": "application/json"
            },
            body: JSON.stringify(collectData())
        });

        const { text, docx } = await response.json();
        const bytes = Uint8Array.from(atob(docx), char => char.charCodeAt(0));

        state.documentBlob = new Blob([bytes], {
            type: "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        });

        const paragraph = makeElement("p", "viewer-message", text);
        paragraph.style.whiteSpace = "pre-wrap";
        viewer.replaceChildren(paragraph);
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
    state.corrections = {};
    state.documentBlob = null;

    sectionSelect.value = "all";
    correctionText.value = "";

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

        case 2: {
            const response = await postJSON("/api/draft", collectData());
            state.sections = (await response.json()).sections;
            renderDraft();
            showStage(3);
            break;
        }

        case 3:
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
showStage(1);