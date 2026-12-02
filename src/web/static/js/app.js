"use strict";

const byId = (id) => document.getElementById(id);

const state = {
    stage: 1,
    busy: false,
    files: JSON.parse(byId("initial-files").textContent),
    componentIds: new Set(),
    markushNumber: null,
    firstCard: 0,
    sections: {},
    corrections: {},
    documentBlob: null
};

const sectionNames = JSON.parse(byId("section-names").textContent);
const sectionOrder = ["summary", "description", "examples", "claims"];

const nextButton = byId("next-button");
const backButton = byId("back-button");
const workspace = byId("workspace");
const sectionSelect = byId("correction-section");
const correctionText = byId("correction-text");

const stages = [...document.querySelectorAll("[data-stage]")];
const steps = [...document.querySelectorAll("[data-step]")];
const uploadBoxes = [...document.querySelectorAll(".upload-box")];
const thresholdInputs = [...document.querySelectorAll("[data-threshold]")];
const cards = [...document.querySelectorAll(".markush-card")];
const visibleCards = 3;

function setStatus(text = "") {
    byId("status").textContent = text;
}

async function checkedFetch(url, options = {}) {
    const response = await fetch(new URL(url, window.location.origin), options);

    if (!response.ok) {
        let message = `Ошибка запроса (${response.status}).`;
        try {
            const body = await response.json();
            if (body.error) message = body.error;
        } catch {
            // Сервер мог вернуть обычную страницу ошибки.
        }
        throw new Error(message);
    }

    return response;
}

function postJSON(url, data) {
    return checkedFetch(url, {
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

function makeElement(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
}

/* Этап 1. Файлы */

function renderFiles() {
    for (const box of uploadBoxes) {
        const kind = box.dataset.kind;
        const files = state.files[kind];
        const list = box.querySelector(".file-list");

        list.replaceChildren();

        if (files.length === 0) {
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

        if (files.length === 0) return;

        runAction(async () => {
            if (state.files[kind].length + files.length > 5) {
                throw new Error("В одном окне можно загрузить до 5 файлов.");
            }

            const body = new FormData();
            for (const file of files) body.append("files", file);

            setStatus("Загрузка файлов…");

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
                throw new Error(
                    `${title}. Пороги должны возрастать слева направо.`
                );
            }

            previous = number;
        }
    }
}

/* Этап 2. Карусель и компоненты */

function renderCarousel() {
    const end = state.firstCard + visibleCards;

    cards.forEach((card, index) => {
        card.hidden = index < state.firstCard || index >= end;
        card.setAttribute(
            "aria-pressed",
            String(Number(card.value) === state.markushNumber)
        );
    });

    byId("markush-prev").disabled = state.firstCard === 0;
    byId("markush-next").disabled = end === cards.length;
    byId("markush-range").textContent =
        `${state.firstCard + 1}–${end} из ${cards.length}`;
}

byId("markush-prev").addEventListener("click", () => {
    if (state.firstCard > 0) state.firstCard -= 1;
    renderCarousel();
});

byId("markush-next").addEventListener("click", () => {
    if (state.firstCard < cards.length - visibleCards) state.firstCard += 1;
    renderCarousel();
});

for (const card of cards) {
    card.addEventListener("click", () => {
        state.markushNumber = Number(card.value);
        renderCarousel();
    });
}

function renderComponents() {
    const container = byId("components-list");
    container.replaceChildren();

    if (state.files.structures.length === 0) {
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

/* Данные для предпросмотра и DOCX */

function collectData() {
    const thresholds = {};

    for (const input of thresholdInputs) {
        thresholds[input.dataset.threshold] = thresholdValue(input);
    }

    return {
        thresholds,
        component_ids: [...state.componentIds],
        markush_number: state.markushNumber,
        corrections: { ...state.corrections }
    };
}

/* Этап 3. Отдельный текст правки для каждого пункта списка */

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

/* Этап 4. Просмотр и скачивание одного и того же файла */

async function openDocument() {
    setStatus("Подготовка документа…");

    const response = await postJSON("/api/download", collectData());
    state.documentBlob = await response.blob();

    const viewer = byId("ready-preview");
    viewer.replaceChildren(makeElement("p", "viewer-message", "Открываем документ…"));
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
        throw new Error("Сначала сформируйте документ на третьем этапе.");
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

/* Сброс и переходы между этапами */

async function resetApplication() {
    await checkedFetch("/api/reset", { method: "POST" });

    for (const kind of Object.keys(state.files)) {
        state.files[kind] = [];
    }

    for (const input of thresholdInputs) input.value = "";

    state.componentIds.clear();
    state.markushNumber = null;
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
            showStage(2);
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