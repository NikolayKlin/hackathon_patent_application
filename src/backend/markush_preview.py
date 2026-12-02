"""An offline preview and breadth selector for computed Markush formulas."""

import json


_PAGE = """<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Формула Маркуша</title>
<style>
  :root { color-scheme: light; font-family: system-ui, sans-serif; color: #172936; background: #edf2f5; }
  * { box-sizing: border-box; }
  [hidden] { display: none !important; }
  main { max-width: 1030px; margin: auto; padding: 32px 18px 56px; }
  h1 { margin: 0 0 6px; font-size: clamp(26px, 5vw, 36px); letter-spacing: -.025em; }
  h2 { margin: 0; font-size: 19px; }
  p { line-height: 1.5; }
  .muted { color: #4a5d6b; }
  .card { margin-top: 16px; padding: 16px 20px; border: 1px solid #d4dfe7; border-radius: 12px; background: #fff; }
  .settings { display: grid; grid-template-columns: minmax(160px, .7fr) 1.5fr; gap: 20px; align-items: start; }
  .settings label, legend { display: block; margin-bottom: 7px; font-weight: 650; font-size: 14px; }
  fieldset { margin: 0; padding: 0; border: 0; min-width: 0; }
  select, button, .button { font: inherit; border: 1px solid #b7c8d5; border-radius: 8px; padding: 8px 11px;
    background: white; color: inherit; min-height: 42px; }
  button, .button { cursor: pointer; }
  button:focus-visible, select:focus-visible, a:focus-visible, summary:focus-visible { outline: 3px solid #287792; outline-offset: 3px; }
  select { width: 100%; }
  #choices { display: flex; flex-wrap: wrap; gap: 6px; }
  #choices button[aria-pressed="true"] { background: #dbebf3; color: #133a4f; border-color: #467590; }
  #choices small { color: #425764; font-size: .79em; margin-left: .4em; }
  .head, figcaption { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: baseline; gap: 8px 16px; }
  #coverage { margin: 10px 0 0; color: #15583b; font-weight: 650; }
  #coverage[data-complete="false"] { color: #973619; }
  #description, #count { margin: 4px 0 0; }
  #download { background: #214e65; color: white; border-color: #214e65; }
  #download:disabled { background: #edf1f3; color: #526371; border-color: #cbd6df; cursor: default; }
  a { color: #214e65; }
  figure { margin: 16px 0 0; }
  figure img { display: block; width: 100%; max-height: 415px; object-fit: contain; border-radius: 9px; border: 1px solid #dbe3e9; }
  figcaption { padding: 8px 0 0; font-size: 14px; }
  summary { cursor: pointer; font-weight: 650; }
  .profile { border-top: 1px solid #dbe3e9; margin-top: 12px; padding-top: 10px; }
  code { overflow-wrap: anywhere; font-size: .86em; }
  table { width: 100%; border-collapse: collapse; font-size: 14px; margin: 7px 0; }
  td, th { text-align: left; vertical-align: top; padding: 6px 10px 6px 0; }
  th { color: #4a5d6b; }
  tbody td { border-top: 1px solid #e6edf2; }
  @media (max-width: 610px) { .settings { grid-template-columns: 1fr; gap: 14px; } .card { padding-inline: 12px; } }
</style>
</head>
<body>
<main>
  <header>
    <h1>Одна формула Маркуша на весь набор</h1>
    <div class="muted" id="source"></div>
  </header>
  <section class="card settings" aria-label="Настройки формулы">
    <div><label for="dataset">Набор данных</label><select id="dataset"></select></div>
    <fieldset><legend>Широта формулы</legend><div id="choices"></div></fieldset>
  </section>
  <section class="card">
    <div class="head">
      <h2>Общая формула <span id="title"></span></h2>
      <button type="button" id="download">Скачать выбранную формулу JSON</button>
    </div>
    <p id="coverage" role="status" aria-live="polite"></p>
    <p id="description" class="muted"></p>
    <p id="count" class="muted"></p>
    <ul id="issues" hidden></ul>
    <figure id="figure" hidden>
      <img id="diagram" alt="Схема общей формулы Маркуша">
      <figcaption class="muted">
        <span>На схеме показан каркас и обозначены изменяемые участки.</span>
        <a id="png">Скачать PNG</a>
      </figcaption>
    </figure>
  </section>
  <details class="card" id="details" hidden>
    <summary>Правила для выбранной широты</summary>
    <p class="muted">Метки [*:номер] в записях SMILES связывают ядро с ветвями.</p>
    <div id="rules"></div>
  </details>
</main>
<script type="application/json" id="payload">__PAYLOAD__</script>
<script>
"use strict";
const payload = JSON.parse(document.getElementById("payload").textContent);
const element = id => document.getElementById(id);
const datasets = payload.datasets;
const selector = element("dataset");
const choices = element("choices");
const download = element("download");
let breadth = payload.breadth;
let selection = null;

function node(tag, value) {
  const result = document.createElement(tag);
  result.textContent = value;
  return result;
}

for (const dataset of datasets) {
  const option = node("option", dataset.name);
  option.value = dataset.id;
  selector.append(option);
}
selector.value = datasets[0].id;

function showRules(definition, profiles) {
  const container = element("rules");
  container.replaceChildren();
  for (const [index, profile] of profiles.entries()) {
    const block = document.createElement("details");
    block.className = "profile";
    block.append(node("summary", `Вариант ядра ${index + 1}`), node("code", profile.scaffold));
    if (profile.combinations) {
      block.append(node("p", `Наблюдавшихся сочетаний ветвей: ${profile.combinations.length}`));
    }
    const table = document.createElement("table");
    const header = document.createElement("tr");
    const extended = definition.assignment_rule === "independent_at_each_site";
    const columns = extended ? ["Позиция", "Наблюдавшиеся ветви", "Диапазоны"] : ["Позиция", "Наблюдавшиеся ветви"];
    for (const title of columns) header.append(node("th", title));
    const head = document.createElement("thead");
    head.append(header);
    const body = document.createElement("tbody");
    for (const site of profile.sites) {
      const row = document.createElement("tr");
      const exact = document.createElement("td");
      exact.append(node("code", site.exact.join(" · ")));
      row.append(node("td", `${site.position} [*:${site.map}]`), exact);
      if (extended) {
        const formats = site.ranges.map(rule => `${rule.kind} C${rule.min_carbons}–C${rule.max_carbons}`);
        row.append(node("td", formats.join(" · ") || "Наблюдавшиеся ветви"));
      }
      body.append(row);
    }
    table.append(head, body);
    if (profile.sites.length) block.append(table);
    container.append(block);
  }
}

function show() {
  const dataset = datasets.find(item => item.id === selector.value);
  const options = dataset.options;
  const source = options.source;
  const level = options.breadths[breadth];
  const {covered, missing} = level.coverage;
  const complete = Boolean(options.formula && covered.length && !missing.length);
  selection = complete ? {
    schema_version: options.schema_version,
    source,
    breadth: {id: breadth, label: level.label, description: level.description, variant_count: level.variant_count},
    coverage: level.coverage,
    formula: {...options.formula, rules: level.rules}
  } : null;

  element("source").textContent = `${source.file} · записей ${source.record_count} · уникальных структур ${source.unique_structures}`;
  element("title").textContent = `· ${dataset.name}`;
  element("coverage").textContent = `Проверено целиком: ${covered.length} из ${source.record_count} записей SDF`;
  element("coverage").dataset.complete = String(complete);
  element("description").textContent = level.description;
  element("count").textContent = level.variant_count === null ? "" : `Уникальных структур в узкой формуле: ${level.variant_count}`;
  download.disabled = !complete;

  choices.replaceChildren();
  for (const [id, value] of Object.entries(options.breadths)) {
    const button = node("button", value.label);
    button.type = "button";
    button.setAttribute("aria-pressed", String(id === breadth));
    button.append(node("small", `${value.coverage.covered.length}/${source.record_count}`));
    button.addEventListener("click", () => {
      breadth = id;
      show();
      const active = choices.querySelector('[aria-pressed="true"]');
      active.focus();
    });
    choices.append(button);
  }

  const issues = element("issues");
  issues.replaceChildren();
  issues.hidden = !missing.length;
  for (const issue of missing) {
    const record = source.records.find(item => item.record_index === issue.record_index);
    const code = record.code && record.code !== String(issue.record_index) ? ` (${record.code})` : "";
    issues.append(node("li", `Запись ${issue.record_index}${code}. ${issue.reason}`));
  }

  element("figure").hidden = !options.formula;
  if (options.formula) {
    const png = `data:image/png;base64,${options.formula.diagram_png_base64}`;
    element("diagram").src = png;
    element("diagram").alt = `Схема формулы Маркуша для набора ${dataset.name}`;
    element("png").href = png;
    element("png").download = `${dataset.id}_formula.png`;
  }
  element("details").hidden = !level.rules.scaffolds.length;
  showRules(level.rules, level.rules.scaffolds);
}

selector.addEventListener("change", show);
download.addEventListener("click", () => {
  if (!selection) return;
  const blob = new Blob([JSON.stringify(selection, null, 2) + "\\n"], {type: "application/json"});
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = `${selector.value}_markush_${breadth}.json`;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
});
show();
</script>
</body>
</html>
"""


def render_preview(datasets: list[dict], breadth: str = "narrow") -> str:
    payload = json.dumps({"datasets": datasets, "breadth": breadth}, ensure_ascii=False)
    return _PAGE.replace("__PAYLOAD__", payload.replace("<", "\\u003c"))
