const {test} = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

test("dashboard renders split SSE chunks as they arrive and sends no history", async () => {
    class Element {
        constructor() { this.children = []; this.value = ""; this.textContent = ""; this.disabled = false; this.classList = {toggle() {}}; }
        addEventListener(name, callback) { this[name] = callback; }
        querySelector() { return null; }
        appendChild(child) { this.children.push(child); }
        replaceChildren(...children) { this.children = children; }
        add(option) { this.children.push(option); if (!this.value) this.value = option.value; }
        focus() {}
        remove() {}
    }
    const elements = Object.fromEntries(["dashboard-chat-form", "chat-model", "chat-prompt", "chat-send", "chat-messages", "chat-status"].map((id) => [id, new Element()]));
    let controller;
    const stream = new ReadableStream({start(value) { controller = value; }});
    let payload;
    const fetch = async (url, options) => {
        if (url.endsWith("/models")) return {ok: true, json: async () => ({data: [{id: "cursor:test"}]})};
        payload = JSON.parse(options.body);
        return {ok: true, body: stream};
    };
    const document = {getElementById: (id) => elements[id], createElement: () => new Element()};
    const Option = function (label, value) { this.label = label; this.value = value; };
    vm.runInNewContext(fs.readFileSync("src/static/js/dashboard-chat.js", "utf8"), {document, fetch, Option, TextDecoder});
    await new Promise(setImmediate);
    elements["chat-prompt"].value = "Hello";
    const pending = elements["dashboard-chat-form"].submit({preventDefault() {}});
    await new Promise(setImmediate);
    const encoder = new TextEncoder();
    controller.enqueue(encoder.encode('data: {"choices":[{"delta":{"content":"Hel'));
    controller.enqueue(encoder.encode('lo"}}]}\n\n'));
    await new Promise(setImmediate);
    assert.equal(elements["chat-messages"].children[1].textContent, "Hello");
    assert.deepEqual(payload, {model: "cursor:test", messages: [{role: "user", content: "Hello"}], stream: true});
    controller.enqueue(encoder.encode('data: [DONE]\n\n'));
    await pending;
    assert.equal(elements["chat-status"].textContent, "");
});

test("dashboard displays the model service's error message", async () => {
    class Element {
        constructor() { this.value = ""; this.textContent = ""; this.children = []; this.classList = {toggle() {}}; }
        addEventListener(name, callback) { this[name] = callback; }
        querySelector() { return null; }
        appendChild(child) { this.children.push(child); }
        replaceChildren(...children) { this.children = children; }
        add(option) { this.value = option.value; }
        focus() {}
        remove() {}
    }
    const elements = Object.fromEntries(["dashboard-chat-form", "chat-model", "chat-prompt", "chat-send", "chat-messages", "chat-status"].map((id) => [id, new Element()]));
    const document = {getElementById: (id) => elements[id], createElement: () => new Element()};
    const fetch = async (url) => url.endsWith("/models")
        ? {ok: true, json: async () => ({data: [{id: "cursor:test"}]})}
        : {ok: false, status: 422, body: {}, headers: new Headers({"content-type": "application/json"}), json: async () => ({error: {message: "Tools are unavailable."}})};
    const Option = function (label, value) { this.value = value; };
    vm.runInNewContext(fs.readFileSync("src/static/js/dashboard-chat.js", "utf8"), {document, fetch, Option, TextDecoder});
    await new Promise(setImmediate);
    elements["chat-prompt"].value = "Hello";
    await elements["dashboard-chat-form"].submit({preventDefault() {}});
    assert.equal(elements["chat-status"].textContent, "Tools are unavailable.");
});
