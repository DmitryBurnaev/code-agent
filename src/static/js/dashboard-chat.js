(() => {
    const form = document.getElementById("dashboard-chat-form");
    if (!form) return;
    const model = document.getElementById("chat-model");
    const prompt = document.getElementById("chat-prompt");
    const send = document.getElementById("chat-send");
    const messages = document.getElementById("chat-messages");
    const status = document.getElementById("chat-status");
    const webSearch = document.getElementById("chat-web-search");
    let history = [];

    function setStatus(message, isError = false) {
        status.textContent = message;
        status.classList.toggle("is-error", isError);
    }

    function addMessage(text, kind) {
        const empty = messages.querySelector(".dashboard-chat-empty");
        if (empty) empty.remove();
        const element = document.createElement("div");
        element.className = `dashboard-chat-message is-${kind}`;
        element.textContent = text;
        messages.appendChild(element);
        messages.scrollTop = messages.scrollHeight;
        return element;
    }

    async function loadModels() {
        try {
            const response = await fetch("/dashboard/chat/models", {cache: "no-store"});
            if (!response.ok || response.redirected) throw new Error("Could not load models. Check your session and try again.");
            const data = await response.json();
            const models = data.data.slice().sort((a, b) => a.id.localeCompare(b.id));
            model.replaceChildren();
            if (!models.length) {
                model.add(new Option("No models available", ""));
                setStatus("No models are available for your account.");
                return;
            }
            for (const item of models) model.add(new Option(item.id, item.id));
            model.disabled = false;
            send.disabled = false;
            setStatus("");
        } catch (error) {
            model.replaceChildren(new Option("Models unavailable", ""));
            setStatus(error.message || "Could not load models.", true);
        }
    }

    async function readStream(response, output) {
        const reader = response.body.getReader();
        const decoder = new TextDecoder();
        let buffer = "";
        let dataLines = [];
        let finished = false;

        function dispatch() {
            if (!dataLines.length) return;
            const data = dataLines.join("\n");
            dataLines = [];
            if (data === "[DONE]") { finished = true; return; }
            const event = JSON.parse(data);
            if (event.error) throw new Error(event.error.message || "The model returned an error.");
            const text = event.choices?.[0]?.delta?.content;
            if (typeof text === "string") {
                output.textContent += text;
                messages.scrollTop = messages.scrollHeight;
            }
        }

        try {
            while (!finished) {
                const {value, done} = await reader.read();
                buffer += decoder.decode(value, {stream: !done});
                const lines = buffer.split(/\r?\n/);
                buffer = lines.pop();
                for (const line of lines) {
                    if (line === "") dispatch();
                    else if (line.startsWith("data:")) dataLines.push(line.slice(5).replace(/^ /, ""));
                }
                if (done) {
                    if (buffer.startsWith("data:")) dataLines.push(buffer.slice(5).replace(/^ /, ""));
                    dispatch();
                    break;
                }
            }
            if (!finished) throw new Error("The stream ended before completion.");
        } finally {
            await reader.cancel();
        }
    }

    form.addEventListener("submit", async (event) => {
        event.preventDefault();
        const text = prompt.value.trim();
        if (!text || !model.value) return;
        const nextHistory = [...history, {role: "user", content: text}];
        addMessage(text, "user");
        const output = addMessage("", "assistant");
        prompt.value = "";
        send.disabled = model.disabled = prompt.disabled = true;
        setStatus("Waiting for response…");
        try {
            const response = await fetch(`/dashboard/chat/completions?web_search=${webSearch.checked}`, {
                method: "POST",
                headers: {"Content-Type": "application/json"},
                body: JSON.stringify({model: model.value, messages: nextHistory, stream: true}),
                cache: "no-store",
            });
            if (!response.ok || response.redirected || !response.body) {
                if (!response.redirected && response.headers.get("content-type")?.includes("application/json")) {
                    const details = await response.json();
                    if (typeof details.error?.message === "string") throw new Error(details.error.message);
                }
                throw new Error(`Request failed (${response.status}). Check your model and access.`);
            }
            setStatus("Streaming…");
            await readStream(response, output);
            if (!output.textContent) output.textContent = "[Empty response]";
            else history = [...nextHistory, {role: "assistant", content: output.textContent}];
            setStatus("");
        } catch (error) {
            if (!output.textContent) output.remove();
            setStatus(error.message || "The request failed.", true);
        } finally {
            send.disabled = model.disabled = prompt.disabled = false;
            prompt.focus();
        }
    });

    loadModels();
})();
