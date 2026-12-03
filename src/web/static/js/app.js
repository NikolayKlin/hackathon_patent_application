"use strict";

const byId = (id) => document.getElementById(id);

const state = {
    stage: 1,
    busy: false,
    files: JSON.parse(byId("initial-files").textContent),

    componentIds: new Set(),
    formulas: [],
    skippedFormulas: [],
    firstCard: 0,
    selection: null,

    sections: {},
    corrections: {},
    documentBlob: null
};

const sectionNames = JSON.parse(byId("section-names").textContent);
const sectionOrder = ["summary", "description", "examples", "claims"];
const visibleCards = 3;

const nextButton = byId("next-button");
const backButton = byId("back-button");
const workspace = byId("workspace");
const sectionSelect = byId("correction-section");
const correctionText = byId("correction-text");

const stages = [...document.querySelectorAll("[data-stage]")];
const steps = [...document.querySelectorAll("[data-step]")];
const uploadBoxes = [...document.querySelectorAll(".upload-box")];
const thresholdInputs = [...document.querySelectorAll("[data-threshold]")];

function setStatus(text = "") {
    byId("status").textContent = text;
}

function makeElement(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
}

async function checkedFetch(path, options = {}) {
    // Не переносим логин/пароль из адресной строки в URL запроса.
    const url = new URL(path, window.location.origin);
    const response = await fetch(url, options);

    if (!response.ok) {
        let message = `Ошибка запроса (${response.status}).`;

        try {
            const body = await response.json();
            if (body.error) message = body.error;
        } catch {
            // Сервер или прокси мог вернуть HTML вместо JSON.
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

    for (const step of steps) {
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
            list.append(makeElement("li", "muted", "Файлы пока не выбраны"));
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
                state.componentIds.delete(file.id);

                if (state.selection?.file_id === file.id) {
                    state.selection = null;
                }

                renderFiles();
                renderComponents();
            }));

            row.append(name, remove);
            list.append(row);
        }
    }
}

for (const box of uploadBoxes) {
    const kind = box.dataset.kind;
    const input = box.querySelector('input[type="file"]');

    input.addEventListener("change", () => {
        const files = [...input.files];
        input.value = "";

        if (!files.length) return;

        runAction(async () => {
            if (state.files[kind].length + files.length > 5) {
                throw new Error("В одном окне можно загрузить до 5 файлов.");
            }

            const body = new FormData();
            for (const file of files) body.append("files", file);

            setStatus(
                kind === "structures"
                    ? "Чтение SDF и построение формул…"
                    : "Загрузка файлов…"
            );

            const response = await checkedFetch(`/api/upload/${kind}`, {
                method: "POST",
                body
            });

            state.files[kind] = (await response.json()).files;

            renderFiles();
            renderComponents();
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
        const inputs = [...group.querySelectorAll("[data-threshold]")];
        const title = group.querySelector("h2").textContent;
        let previous = 0;

        for (const input of inputs) {
            const text = thresholdValue(input);
            const number = Number(text.replace(",", "."));

            if (!/^[0-9]+(?:[.,][0-9]+)?$/.test(text) || number <= 0) {
                throw new Error(`${title}. Введите положительные числа.`);
            }

            if (number <= previous) {
                throw new Error(`${title}. Пороги должны возрастать слева направо.`);
            }

            previous = number;
        }
    }
}

/* Этап 2. Динамическая карусель */

function findSelectedFormula() {
    if (!state.selection) return null;
    return state.formulas.find(item => item.id === state.selection.file_id) || null;
}

async function loadFormulas() {
    const response = await checkedFetch("/api/backend/markush");
    const data = await response.json();

    state.formulas = data.formulas;
    state.skippedFormulas = data.skipped;

    const selected = findSelectedFormula();
    if (!selected?.breadths.some(
        entry => entry.id === state.selection?.breadth && entry.selectable
    )) {
        state.selection = null;
    }

    const lastStart = Math.max(0, state.formulas.length - visibleCards);
    state.firstCard = Math.min(state.firstCard, lastStart);

    renderCarousel();
}

function selectFormula(formula) {
    const firstAllowed = formula.breadths.find(item => item.selectable);
    if (!firstAllowed) return;

    if (state.selection?.file_id !== formula.id) {
        state.selection = {
            file_id: formula.id,
            breadth: firstAllowed.id
        };
    }

    renderCarousel();
    byId("markush-cards")
        .querySelector('[aria-pressed="true"]')
        ?.focus();
}

function renderBreadths() {
    const field = byId("markush-breadth-field");
    const select = byId("markush-breadth");
    const selected = findSelectedFormula();

    field.hidden = !selected;
    select.replaceChildren();

    if (!selected) return;

    for (const entry of selected.breadths) {
        const option = document.createElement("option");
        option.value = entry.id;
        option.textContent = `${entry.label} — ${entry.covered}/${entry.total}`;
        option.disabled = !entry.selectable;
        select.append(option);
    }

    select.value = state.selection.breadth;
}

function renderCarousel() {
    const container = byId("markush-cards");
    const range = byId("markush-range");
    const message = byId("markush-message");

    const total = state.formulas.length;
    const start = state.firstCard;
    const end = Math.min(start + visibleCards, total);

    container.replaceChildren();
    container.hidden = total === 0;

    range.textContent = total ? `${start + 1}–${end} из ${total}` : "0 формул";
    byId("markush-prev").disabled = start === 0;
    byId("markush-next").disabled = end >= total;

    for (const formula of state.formulas.slice(start, end)) {
        const selectable = formula.breadths.some(entry => entry.selectable);

        const card = makeElement("button", "markush-card");
        card.type = "button";
        card.disabled = !selectable;
        card.setAttribute(
            "aria-pressed",
            String(state.selection?.file_id === formula.id)
        );
        card.setAttribute("aria-label", `Формула Маркуша: ${formula.name}`);

        const image = document.createElement("img");
        image.className = "formula-image";
        image.src = new URL(formula.image_url, window.location.origin).href;
        image.alt = "";

        const caption = makeElement(
            "span",
            "formula-caption",
            selectable ? formula.name : `${formula.name} — неполное покрытие`
        );

        caption.title = formula.name;

        const check = makeElement("span", "checkmark", "✓");
        check.setAttribute("aria-hidden", "true");

        card.append(image, caption, check);
        card.addEventListener("click", () => selectFormula(formula));
        container.append(card);
    }

    const messages = [];

    if (!total) {
        messages.push(
            state.files.structures.length
                ? "Backend не построил ни одной общей формулы."
                : "Чтобы получить формулы, загрузите SDF на первом этапе."
        );
    }

    for (const item of state.skippedFormulas) {
        messages.push(`${item.name}: ${item.reason}`);
    }

    message.textContent = messages.join("\n");
    message.hidden = !messages.length;

    renderBreadths();
}

byId("markush-prev").addEventListener("click", () => {
    state.firstCard = Math.max(0, state.firstCard - 1);
    renderCarousel();
});

byId("markush-next").addEventListener("click", () => {
    const lastStart = Math.max(0, state.formulas.length - visibleCards);
    state.firstCard = Math.min(lastStart, state.firstCard + 1);
    renderCarousel();
});

byId("markush-breadth").addEventListener("change", (event) => {
    const selected = findSelectedFormula();
    if (!selected) return;

    const breadth = selected.breadths.find(item => item.id === event.target.value);
    if (breadth?.selectable) {
        state.selection.breadth = breadth.id;
    }
});

function renderComponents() {
    const container = byId("components-list");
    container.replaceChildren();

    if (!state.files.structures.length) {
        container.append(makeElement(
            "p", "muted", "Загрузите структуры .sdf на первом этапе."
        ));
        return;
    }

    for (const file of state.files.structures) {
        const label = makeElement("label", "component-option");
        const checkbox = document.createElement("input");
        checkbox.type = "checkbox";
        checkbox.checked = state.componentIds.has(file.id);

        checkbox.addEventListener("change", () => {
            if (checkbox.checked) {
                state.componentIds.add(file.id);
            } else {
                state.componentIds.delete(file.id);
            }
        });

        label.append(checkbox, makeElement("span", "", file.name));
        container.append(label);
    }
}

/* Данные для черновика и DOCX */

function collectData() {
    const thresholds = {};

    for (const input of thresholdInputs) {
        thresholds[input.dataset.threshold] = thresholdValue(input);
    }

    return {
        thresholds,
        component_ids: [...state.componentIds],
        markush_selection: state.selection ? { ...state.selection } : null,
        corrections: { ...state.corrections }
    };
}

/* Этап 3. Текст правок хранится отдельно для каждого раздела */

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

/* Этап 4. Показываем и скачиваем один и тот же DOCX */

async function openDocument() {
    setStatus("Подготовка документа…");

    const response = await postJSON("/api/download", collectData());
    state.documentBlob = await response.blob();

    const viewer = byId("ready-preview");

    viewer.replaceChildren(
        makeElement("p", "viewer-message", "Открываем документ…")
    );
    showStage(4);
    setStatus();

    try {
        if (typeof window.docx?.renderAsync !== "function") {
            throw new Error("Не загружена библиотека просмотра DOCX.");
        }

        const page = document.createElement("div");
        viewer.replaceChildren(page);
        await window.docx.renderAsync(state.documentBlob, page);
    } catch (error) {
        console.error(error);
        viewer.replaceChildren(makeElement(
            "p",
            "viewer-message",
            "Не удалось показать документ. Его можно скачать кнопкой слева."
        ));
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

    state.componentIds.clear();
    state.formulas = [];
    state.skippedFormulas = [];
    state.selection = null;
    state.firstCard = 0;
    state.sections = {};
    state.corrections = {};
    state.documentBlob = null;

    sectionSelect.value = "all";
    correctionText.value = "";

    byId("draft-preview").replaceChildren();
    byId("ready-preview").replaceChildren();

    renderFiles();
    renderComponents();
    renderCarousel();
    showStage(1);
    setStatus("Форма сброшена.");
}

nextButton.addEventListener("click", () => runAction(async () => {
    switch (state.stage) {
        case 1:
            validateThresholds();
            setStatus("Загрузка рассчитанных формул…");
            await loadFormulas();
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
renderComponents();
renderCarousel();
showStage(1);