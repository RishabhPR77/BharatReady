"use strict";
const $ = (id) => document.getElementById(id);

function show(message) {
  const box = $("message");
  box.textContent = message;
  box.hidden = false;
  clearTimeout(show.timer);
  show.timer = setTimeout(() => (box.hidden = true), 9000);
}

// Returns the answer, or null after telling the visitor what went wrong.
async function post(address, body, button) {
  if (button) button.disabled = true;
  try {
    const answer = await fetch(address, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {}),
    });
    const data = await answer.json();
    if (answer.ok) return data;
    show(data.error);
  } catch {
    show("The server did not answer. Please try again.");
  } finally {
    if (button) button.disabled = false;
  }
  return null;
}

for (const button of document.querySelectorAll("[data-post]")) {
  button.addEventListener("click", async () => {
    if (button.dataset.sure && !confirm(button.dataset.sure)) return;
    const body = button.dataset.body ? JSON.parse(button.dataset.body) : {};
    const done = await post(button.dataset.post, body, button);
    if (!done) return;
    const ui = document.documentElement.lang;
    if (done.go) location.href = done.go.replace("/en/", `/${ui}/`);
    else location.reload();
  });
}

for (const slider of document.querySelectorAll(".compare input")) {
  const pictures = slider.parentElement.querySelector(".pictures");
  slider.addEventListener("input", () => pictures.style.setProperty("--cut", slider.value + "%"));
}

const form = $("new-run");
if (form) {
  const { provider, key, model } = form.elements;
  const forget = () => {
    model.replaceChildren();
    $("ai-model").hidden = true;
  };
  provider.addEventListener("change", () => {
    key.value = "";
    forget();
    $("ai-key").hidden = !provider.value;
    if (provider.value) $("key-page").href = provider.selectedOptions[0].dataset.page;
  });
  key.addEventListener("input", forget);
  const load = async () => {
    const found = await post("/api/models", { provider: provider.value, key: key.value }, $("load-models"));
    if (!found) return;
    const word = $("ai-model").dataset.recommended;
    model.replaceChildren(
      ...found.models.map((name) => new Option(found.suggested.includes(name) ? `${name} (${word})` : name, name))
    );
    $("ai-model").hidden = false;
    model.focus();
  };
  $("load-models").addEventListener("click", load);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (provider.value && !model.value) return load();
    const started = await post(
      "/api/runs",
      {
        url: form.elements.url.value.trim(),
        languages: [...form.querySelectorAll("[name=languages]:checked")].map((box) => box.value),
        explore: form.elements.explore.checked,
        ai: provider.value ? { provider: provider.value, key: key.value, model: model.value } : null,
      },
      event.submitter
    );
    if (!started) return;
    key.value = "";
    location.href = `/${form.dataset.ui}/runs/${started.id}`;
  });
}

const site = $("confirm-site");
if (site) {
  site.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (await post("/api/sites", { host: site.elements.host.value }, event.submitter)) location.reload();
  });
}

const progress = $("progress");
if (progress) {
  const look = async () => {
    try {
      const run = await (await fetch(`/api/runs/${progress.dataset.run}`)).json();
      if (run.status !== "waiting" && run.status !== "running") return location.reload();
      const bar = progress.querySelector("progress");
      bar.max = run.total || 1;
      bar.value = run.done;
      const text = run.total
        ? progress.dataset.text.replace("{done}", run.done).replace("{total}", run.total)
        : progress.dataset[run.status === "waiting" ? "waiting" : "looking"];
      // Only when it changed, so screen readers do not repeat it.
      if ($("progress-text").textContent !== text) $("progress-text").textContent = text;
    } catch {
      // The server may be restarting. The check goes on after that, so keep looking.
    }
    setTimeout(look, 3000);
  };
  setTimeout(look, 1500);
}
