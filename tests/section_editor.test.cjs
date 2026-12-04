// Editor regression tests.
const { test } = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const path = require("node:path");

test("editing all sections and regenerating one preserves the other texts and prompts", async () => {
    class Element {
        constructor() { this.children = []; this.events = {}; this.value = ""; }
        append(...children) { this.children.push(...children); }
        replaceChildren(...children) { this.children = children; }
        setAttribute() {}
        addEventListener(event, fn) { this.events[event] = fn; }
    }
    const ids = {};
    const document = {
        getElementById: id => ids[id] ??= new Element(),
        createElement: () => new Element(),
        querySelectorAll: () => [],
    };
    const keys = ["summary", "description", "examples", "claims"];
    const prompts = Object.fromEntries(keys.map(k => [k, `original ${k}`]));
    document.getElementById("initial-files").textContent = "{}";
    document.getElementById("section-names").textContent = JSON.stringify(prompts);
    document.getElementById("correction-section").value = "all";
    const calls = [];
    const context = vm.createContext({
        document, URL, console,
        window: { location: { origin: "http://test.local" }, confirm: () => true },
        fetch: async (url, options) => {
            const body = JSON.parse(options.body);
            calls.push([url.pathname, body]);
            return { ok: true, json: async () => url.pathname === "/api/draft"
                ? { prompts } : { text: `reply: ${body.prompt}` } };
        },
    });
    vm.runInContext(fs.readFileSync(path.join(__dirname, "../src/web/static/js/app.js"), "utf8"), context);
    await vm.runInContext("enterEditor()", context);
    assert.deepEqual(calls.map(([url]) => url), ["/api/draft", ...keys.map(k => `/api/generate/${k}`)]);
    const blocks = () => ids["draft-preview"].children;
    const field = (idx, col) => blocks()[idx].children[1].children[col].children[0];
    const edit = (element, value) => { element.value = value; element.events.input(); };
    edit(field(0, 0), "hand-edited summary");
    edit(field(3, 1), "edited claims prompt");
    await blocks()[3].children[2].events.click();
    assert.deepEqual(calls[5], ["/api/generate/claims", { prompt: "edited claims prompt" }]);
    assert.equal(calls.length, 6);
    assert.equal(field(3, 0).value, "reply: edited claims prompt");
    for (const i of [1, 2]) assert.equal(field(i, 0).value, `reply: original ${keys[i]}`);
    ids["correction-section"].value = "summary";
    ids["correction-section"].events.change();
    assert.equal(field(0, 0).value, "hand-edited summary");
    assert.equal(field(0, 1).value, "original summary");
    await vm.runInContext("enterEditor()", context);
    assert.equal(calls.length, 6); // Unchanged inputs reuse draft.

    // Retry without duplicate generation.
    const storage = new Map();
    context.window.sessionStorage = {
        getItem: key => storage.get(key), setItem: (key, value) => storage.set(key, value),
    };
    context.window.setTimeout = fn => fn();
    let polls = 0, starts = 0, snapshot;
    context.fetch = async (url, options) => {
        if (options.method === "POST") {
            starts++;
            return { ok: true, status: 202, json: async () => ({status_url: "/test/job"}) };
        }
        assert.equal(url.pathname, "/test/job");
        if (++polls === 1) {
            snapshot = storage.get("patent-editor:tab:v1");
            throw new TypeError("Failed to fetch");
        }
        return { ok: true, status: 200, json: async () => ({text: "Recovered"}) };
    };
    await vm.runInContext("generateSection('summary')", context);
    assert.equal(starts, 1);
    assert.equal(field(0, 0).value, "Recovered");
    // Reload before receiving result.
    storage.set("patent-editor:tab:v1", snapshot);
    vm.runInContext("state.draftKey = null; state.pending = {}; state.sections = {}", context);
    await vm.runInContext("enterEditor()", context);
    assert.equal(starts, 1);
    assert.equal(polls, 3);
    assert.equal(field(0, 0).value, "Recovered");
});
