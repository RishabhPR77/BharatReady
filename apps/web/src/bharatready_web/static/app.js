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
      headers: { "Content-Type": "application/json", "X-Language": document.documentElement.lang },
      body: JSON.stringify(body || {}),
    });
    const data = await answer.json();
    if (answer.ok) return data;
    show(data.error);
  } catch {
    show($("message").dataset.lost);
  } finally {
    if (button) button.disabled = false;
  }
  return null;
}

// Asks before something is deleted. Escape and Cancel both mean no.
function sure(text, action) {
  const ask = $("ask");
  $("ask-text").textContent = text;
  $("ask-yes").textContent = action;
  ask.returnValue = "no";
  ask.showModal();
  return new Promise((done) => {
    ask.addEventListener("close", () => done(ask.returnValue === "yes"), { once: true });
  });
}

for (const button of document.querySelectorAll(".peek")) {
  button.addEventListener("click", () => {
    const input = button.previousElementSibling;
    const hidden = input.type === "password";
    input.type = hidden ? "text" : "password";
    button.setAttribute("aria-label", button.dataset[hidden ? "hide" : "show"]);
    button.setAttribute("aria-pressed", String(hidden));
  });
}

// The language menu closes like a menu: with Escape or a click next to it.
const tongue = document.querySelector(".tongue");
document.addEventListener("click", (event) => {
  if (!tongue.contains(event.target)) tongue.open = false;
});
document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape" || !tongue.open) return;
  tongue.open = false;
  tongue.querySelector("summary").focus();
});

for (const button of document.querySelectorAll("[data-post]")) {
  button.addEventListener("click", async () => {
    if (button.dataset.sure && !(await sure(button.dataset.sure, button.textContent))) return;
    const body = button.dataset.body ? JSON.parse(button.dataset.body) : {};
    const done = await post(button.dataset.post, body, button);
    if (!done) return;
    const ui = document.documentElement.lang;
    const into = $(button.dataset.into);
    if (into) {
      into.textContent = done.text;
      into.hidden = false;
    } else if (done.go) location.href = done.go.replace("/en/", `/${ui}/`);
    else location.reload();
  });
}

for (const slider of document.querySelectorAll(".compare input")) {
  const pictures = slider.parentElement.querySelector(".pictures");
  slider.addEventListener("input", () => pictures.style.setProperty("--cut", slider.value + "%"));
}

// The sign on the start page: cut-off letters are repaired, one language after the other.
const sign = $("sign");
if (sign && !matchMedia("(prefers-reduced-motion: reduce)").matches) {
  const [name, text, button] = [$("sign-name"), $("sign-text"), $("sign-button")];
  const names = [...$("signs").children];
  let at = names.findIndex((one) => one.lang === name.lang);
  let broken = false;
  let timer;
  const step = () => {
    broken = !broken;
    if (broken) {
      name.lang = names[at].lang;
      name.textContent = names[at].textContent;
      at = (at + 1) % names.length;
    }
    sign.classList.toggle("broken", broken);
    text.textContent = text.dataset[broken ? "broken" : "fixed"];
    timer = setTimeout(step, broken ? 2200 : 3000);
  };
  button.hidden = false;
  button.addEventListener("click", () => {
    const stop = Boolean(timer);
    clearTimeout(timer);
    timer = null;
    button.textContent = stop ? "▶" : "❚❚";
    button.setAttribute("aria-label", button.dataset[stop ? "play" : "pause"]);
    if (!stop) step();
  });
  step();
}

const watcher = new IntersectionObserver((entries) => {
  for (const entry of entries) {
    if (!entry.isIntersecting) continue;
    entry.target.classList.add("seen");
    watcher.unobserve(entry.target);
  }
}, { threshold: 0.15 });
if ($("finds")) watcher.observe($("finds"));

for (const button of document.querySelectorAll(".copy")) {
  const text = button.textContent;
  button.addEventListener("click", async () => {
    await navigator.clipboard.writeText(button.previousElementSibling.textContent);
    button.textContent = button.dataset.copied;
    setTimeout(() => (button.textContent = text), 2000);
  });
}

const form = $("new-run");
if (form) {
  const { key } = form.elements;
  const picked = (name) => form.querySelector(`[name=${name}]:checked`);
  const models = $("models");
  const find = $("find-model");
  const chosen = $("chosen");
  const list = () => {
    const names = [...form.querySelectorAll("[name=languages]:checked")].map((box) => {
      const name = document.createElement("b");
      name.lang = box.value;
      name.textContent = box.nextElementSibling.textContent;
      return name;
    });
    chosen.replaceChildren(...(names.length ? names : [chosen.dataset.none]));
  };
  form.addEventListener("change", list);
  list();
  const forget = () => {
    models.replaceChildren();
    $("ai-model").hidden = true;
  };
  for (const box of form.querySelectorAll("[name=provider]")) {
    box.addEventListener("change", () => {
      key.value = "";
      forget();
      $("ai-key").hidden = !box.value;
      if (!box.value) return;
      $("key-page").href = box.dataset.page;
      key.focus();
    });
  }
  key.addEventListener("input", forget);
  const modelBox = (name, word, checked) => {
    const label = document.createElement("label");
    const box = document.createElement("input");
    const text = document.createElement("span");
    Object.assign(box, { type: "radio", name: "model", value: name, checked });
    text.textContent = word ? `${name} (${word})` : name;
    label.append(box, " ", text);
    return label;
  };
  const load = async () => {
    const provider = picked("provider").value;
    const found = await post("/api/models", { provider, key: key.value }, $("load-models"));
    // The visitor may have chosen another company in the meantime.
    if (!found || picked("provider").value !== provider) return;
    const word = $("ai-model").dataset.recommended;
    const good = found.models.filter((name) => found.suggested.includes(name));
    const rest = found.models.filter((name) => !found.suggested.includes(name));
    models.replaceChildren(
      ...[...good, ...rest].map((name, n) => modelBox(name, good.includes(name) && word, n === 0))
    );
    find.value = "";
    find.hidden = found.models.length <= 12;
    $("ai-model").hidden = false;
  };
  find.addEventListener("input", () => {
    const wanted = find.value.trim().toLowerCase();
    for (const label of models.children) label.hidden = !label.textContent.toLowerCase().includes(wanted);
  });
  $("load-models").addEventListener("click", load);
  key.addEventListener("paste", () => setTimeout(load));
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const provider = picked("provider").value;
    const model = picked("model")?.value;
    if (provider && !model) return load();
    const started = await post(
      "/api/runs",
      {
        url: form.elements.url.value.trim(),
        languages: [...form.querySelectorAll("[name=languages]:checked")].map((box) => box.value),
        explore: form.elements.explore.checked,
        ai: provider ? { provider, key: key.value, model } : null,
      },
      event.submitter
    );
    if (!started) return;
    key.value = "";
    location.href = `/${form.dataset.ui}/runs/${started.id}`;
  });
}

for (const page of document.querySelectorAll("form[data-api]")) {
  page.addEventListener("submit", async (event) => {
    event.preventDefault();
    const values = Object.fromEntries(new FormData(page));
    const done = await post(page.dataset.api, { ...values, ui: page.dataset.ui }, event.submitter);
    if (done) location.href = done.go;
  });
}

// The same rules as in accounts.py. The server decides, this only shows it while typing.
const rules = $("password-help");
if (rules) {
  const [password, again, match] = [$("password"), $("again"), $("match")];
  const tests = {
    length: (text) => [...text].length >= Number(rules.dataset.least),
    upper: (text) => /\p{Lu}/u.test(text),
    lower: (text) => /\p{Ll}/u.test(text),
    number: (text) => /\p{Nd}/u.test(text),
    special: (text) => /[\p{P}\p{S}]/u.test(text),
  };
  const look = () => {
    for (const rule of rules.children) {
      rule.classList.toggle("yes", tests[rule.dataset.rule](password.value));
    }
    // The browser also uses this: it colours the field and stops the form with this text.
    const good = !rules.querySelector("li:not(.yes)");
    password.setCustomValidity(good ? "" : rules.dataset.needs);
    const same = again.value === password.value;
    again.setCustomValidity(same ? "" : match.dataset.no);
    const said = again.value ? match.dataset[same ? "yes" : "no"] : "";
    if (match.textContent !== said) match.textContent = said;
    match.classList.toggle("yes", same);
    again.parentElement.classList.toggle("same", Boolean(again.value) && same);
  };
  password.addEventListener("input", look);
  again.addEventListener("input", look);
  look();
}

// Six boxes for the code. They only show what is in the one real field that lies over them,
// so that pasting, filling in from a message and screen readers work as usual.
const code = $("code");
if (code) {
  const boxes = [...code.parentElement.querySelectorAll("span")];
  const show = () => {
    const digits = code.value.replace(/\D/g, "").slice(0, boxes.length);
    if (code.value !== digits) code.value = digits;
    boxes.forEach((box, n) => {
      box.textContent = digits[n] || "";
      box.classList.toggle("next", n === Math.min(digits.length, boxes.length - 1));
    });
  };
  const toEnd = () => code.setSelectionRange(code.value.length, code.value.length);
  code.addEventListener("input", show);
  code.addEventListener("focus", toEnd);
  code.addEventListener("click", toEnd);
  show();
  code.focus();
}

// The key of a link from an email. It is behind the #, so no server log contains it.
if ($("key")) {
  $("key").value = location.hash.slice(1);
  for (const link of document.querySelectorAll(".tongues a")) link.hash = location.hash;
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
  const move = (bar) => progress.style.setProperty("--done", bar.value / bar.max);
  move(progress.querySelector("progress"));
  const look = async () => {
    try {
      const run = await (await fetch(`/api/runs/${progress.dataset.run}`)).json();
      if (run.status !== "waiting" && run.status !== "running") return location.reload();
      const bar = progress.querySelector("progress");
      bar.max = run.total || 1;
      bar.value = run.done;
      move(bar);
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
  // On some hosts the check only goes on while a request is open, so there always is one.
  const work = async () => {
    try {
      await fetch(progress.dataset.work, { method: "POST" });
    } catch {
      // The next request goes on from the last finished page.
    }
    setTimeout(work, 3000);
  };
  if (progress.dataset.work) work();
}
