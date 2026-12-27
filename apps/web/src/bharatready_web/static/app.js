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
async function post(address, body, button, fail = show) {
  if (button) button.disabled = true;
  try {
    const answer = await fetch(address, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Language": document.documentElement.lang },
      body: JSON.stringify(body || {}),
    });
    const data = await answer.json();
    if (answer.ok) return data;
    fail(data.error);
  } catch {
    fail($("message").dataset.lost);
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

// The demos on the start page. Every step first puts its window into the right state, so that
// a visitor can jump to any station. A newer jump or a pause ends the older one.
function demo(root, build) {
  const still = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const all = (what) => [...root.querySelectorAll(what)];
  const one = (what) => root.querySelector(what);
  const hand = one(".hand");
  const button = root.closest(".band").querySelector(".play");
  const stations = all(".stations button");
  let turn = 0;
  let at = 0;
  let playing = !still;
  let visible = false;

  const wait = async (time, mine) => {
    if (!still) await new Promise((done) => setTimeout(done, time));
    if (mine !== turn) throw turn;
  };
  // Letter by letter as people see letters: a Hindi vowel sign stays with its consonant.
  const letters = (text) =>
    Intl.Segmenter ? [...new Intl.Segmenter().segment(text)].map((part) => part.segment) : [...text];
  const type = async (into, text, time, mine) => {
    const what = "value" in into ? "value" : "textContent";
    into[what] = still ? text : "";
    if (still) return;
    into.classList.add("typing");
    for (const letter of letters(text)) {
      into[what] += letter;
      into.scrollLeft = into.scrollWidth;
      await wait(time, mine);
    }
    into.classList.remove("typing");
  };
  const press = async (target, mine) => {
    hand.classList.add("press");
    target.classList.add("hit");
    await wait(260, mine);
    hand.classList.remove("press");
    await wait(260, mine);
    target.classList.remove("hit");
  };
  const { start, steps } = build({ still, all, one, hand, wait, type, press });
  const go = async (n) => {
    const mine = ++turn;
    for (const old of all(".hit, .press, .typing")) old.classList.remove("hit", "press", "drag", "typing");
    at = n;
    stations.forEach((station, m) => {
      if (m === n) station.setAttribute("aria-current", "step");
      else station.removeAttribute("aria-current");
      station.classList.toggle("past", m < n);
      all(".said p")[m].classList.toggle("now", m === n);
    });
    root.style.setProperty("--at", n);
    try {
      await steps[n](mine);
    } catch (reason) {
      if (typeof reason === "number") return;
      throw reason;
    }
    if (!still) go((n + 1) % steps.length);
  };
  const run = () => {
    const on = playing && visible && !still;
    if (on === root.classList.contains("moving")) return;
    root.classList.toggle("moving", on);
    if (on) go(at);
    else turn++;
  };
  const play = (on) => {
    playing = on;
    button.textContent = on ? "❚❚" : "▶";
    button.setAttribute("aria-label", button.dataset[on ? "pause" : "play"]);
    run();
  };
  stations.forEach((station, n) => {
    station.addEventListener("click", () => {
      go(n);
      play(true);
    });
  });
  button.hidden = still;
  button.addEventListener("click", () => play(!playing));
  new IntersectionObserver(([entry]) => {
    visible = entry.isIntersecting;
    run();
  }, { threshold: 0.2 }).observe(one(".window"));
  play(playing);
  if (still) go(0);
  else start();
}

// How it works: the real pages of this website.
if ($("tour")) demo($("tour"), ({ still, all, one, hand, wait, type, press }) => {
  const [frame, view, url, ride] = [one(".window"), one(".view"), $("url"), $("tour-ride")];
  const scenes = all(".scene");
  const [desk, form, , results] = scenes;
  const first = $("hi-clipped");
  const slider = first.querySelector(".compare input");
  const boxes = all("[name=languages]");
  const picks = all(".pick input").slice(0, 2);
  const [plan, copy] = [$("plan"), one("#plan .copy")];
  const [copyText, start] = [copy.textContent, form.querySelector("button.go")];
  // Scrolls the page in the window like a visitor, and returns where the target then is.
  const reach = (target, x = 0.5, y = 0.6) => {
    const scene = target.closest(".scene");
    const [page, box] = [scene.getBoundingClientRect(), target.getBoundingClientRect()];
    const top = box.top - page.top;
    const most = Math.max(0, scene.offsetHeight - view.clientHeight);
    const up = Math.min(most, Math.max(0, top + box.height / 2 - view.clientHeight / 2));
    view.scrollTo({ top: up, behavior: still ? "instant" : "smooth" });
    return [box.left - page.left + box.width * x, view.offsetTop + top - up + box.height * y];
  };
  const move = async (target, mine, x, y) => {
    const [left, top] = reach(target, x, y);
    hand.style.translate = `${left}px ${top}px`;
    await wait(950, mine);
  };
  const click = async (target, mine) => {
    await move(target, mine);
    await press(target, mine);
  };
  // For what stays in place while the page scrolls.
  const clickFixed = async (target, mine) => {
    const [box, edge] = [target.getBoundingClientRect(), frame.getBoundingClientRect()];
    const left = box.left - edge.left - frame.clientLeft + box.width / 2;
    hand.style.translate = `${left}px ${box.top - edge.top - frame.clientTop + box.height * 0.6}px`;
    await wait(950, mine);
    await press(target, mine);
  };
  const tick = (box, on) => {
    box.checked = on;
    box.dispatchEvent(new Event("change", { bubbles: true }));
  };
  const show = (n) => {
    plan.scrollTop = 0;
    plan.open = false;
    copy.textContent = copyText;
    tick($("pick-all"), false);
    scenes.forEach((scene, m) => scene.classList.toggle("now", m === n));
    view.scrollTo({ top: 0, behavior: "instant" });
    $("tour-path").textContent = scenes[n].dataset.path;
  };
  // Hindi is ticked from the start, as in the app.
  const languages = (codes) => {
    for (const box of boxes) if (box.checked !== codes.includes(box.value)) tick(box, !box.checked);
  };
  const travel = (done) => {
    const text = one(".progress-text");
    const bar = one("progress");
    bar.value = done;
    ride.style.setProperty("--done", done / bar.max);
    text.textContent = text.dataset.text.replace("{done}", done).replace("{total}", bar.max);
  };
  const compare = (value) => {
    slider.value = value;
    slider.dispatchEvent(new Event("input"));
  };
  const steps = [
    async (mine) => {
      show(0);
      await wait(700, mine);
      await click(desk.querySelector(".button, .go"), mine);
    },
    async (mine) => {
      show(1);
      languages(["hi"]);
      if (!still) {
        url.value = "";
        await click(url.parentElement, mine);
      }
      await type(url, frame.dataset.address, 55, mine);
      await wait(700, mine);
    },
    async (mine) => {
      show(1);
      url.value = frame.dataset.address;
      const wanted = frame.dataset.languages.split(" ");
      languages(still ? wanted : ["hi"]);
      for (const box of boxes) {
        if (box.checked || !wanted.includes(box.value)) continue;
        await click(box.parentElement, mine);
        tick(box, true);
      }
      await click(start, mine);
    },
    async (mine) => {
      show(2);
      const total = one("progress").max;
      hand.style.translate = `${view.clientWidth * 0.8}px ${view.clientHeight * 0.8}px`;
      for (let done = 0; done < total; done += 2) {
        travel(done);
        await wait(190, mine);
      }
      travel(total);
      await wait(700, mine);
    },
    async (mine) => {
      show(3);
      await move(results.querySelector(".figure"), mine);
      await wait(1900, mine);
      await click(results.querySelector('.cell[href="#hi-clipped"]'), mine);
    },
    async (mine) => {
      show(3);
      reach(first);
      compare(still ? 50 : 100);
      await wait(600, mine);
      await move(slider, mine, 0.97);
      hand.classList.add("press", "drag");
      for (let value = 100; value >= 0 && !still; value -= 2) {
        compare(value);
        hand.style.translate = `${reach(slider, 0.02 + value * 0.0095)[0]}px ${reach(slider)[1]}px`;
        await wait(45, mine);
      }
      hand.classList.remove("press", "drag");
      await wait(1500, mine);
      await move(first.querySelector(".repair"), mine, 0.2);
      await wait(1500, mine);
    },
    async (mine) => {
      show(3);
      for (const box of picks) {
        await click(box.parentElement, mine);
        tick(box, true);
        await wait(400, mine);
      }
      await clickFixed($("pick-go"), mine);
      $("pick-go").click(); // Writes the prompt, as in a real report.
      if (still) return;
      await wait(2200, mine);
      const below = copy.getBoundingClientRect().bottom - plan.getBoundingClientRect().bottom;
      plan.scrollBy({ top: below + 24, behavior: "smooth" });
      await wait(700, mine);
      await clickFixed(copy, mine);
      copy.textContent = copy.dataset.copied;
      await wait(1900, mine);
    },
  ];
  return { start: () => show(0), steps };
});

// The guide: one way at a time. The address says which, so that it can be shared.
if ($("ways")) {
  const ways = [...$("ways").children];
  const doors = [...document.querySelectorAll(".doors a")];
  const open = () => {
    const wanted = Math.max(0, ways.findIndex((way) => `#${way.id}` === location.hash));
    ways.forEach((way, n) => (way.hidden = n !== wanted));
    doors.forEach((door, n) => {
      if (n === wanted) door.setAttribute("aria-current", "true");
      else door.removeAttribute("aria-current");
    });
    for (const link of document.querySelectorAll(".tongues a")) link.hash = location.hash;
    if (location.hash) doors[0].parentElement.scrollIntoView();
  };
  addEventListener("hashchange", open);
  open();
}

// Claude repairs a page: a conversation next to the page it is about.
if ($("talk")) demo($("talk"), ({ still, all, one, hand, wait, type, press }) => {
  const [shop, shell, write, score] = [one(".shop"), one(".shell"), one(".write"), one(".score")];
  const [line, wish] = [shell.querySelector("span"), write.querySelector("span")];
  const [first, second] = all(".tool");
  const [asked, found, done] = all(".says");
  const points = (value) => {
    score.hidden = !value;
    score.querySelector("span").textContent = value;
    score.classList.toggle("full", value === 100);
  };
  // The state after the first n parts of the conversation.
  const parts = [asked, first, found, second, done];
  const show = (n) => {
    shell.hidden = n > 0;
    write.hidden = n === 0;
    wish.textContent = "";
    parts.forEach((part, m) => (part.hidden = m >= n - 1));
    for (const tool of [first, second]) tool.classList.remove("busy");
    shop.classList.remove("look");
    shop.classList.toggle("broken", n < 4);
    shop.classList.toggle("found", n === 3);
    shop.classList.toggle("good", n === 6);
    points(n < 3 ? 0 : n < 6 ? 87 : 100);
    hand.style.opacity = n === 1 ? "" : "0"; // It only sends the message.
  };
  const check = async (tool, mine) => {
    tool.hidden = false;
    if (still) return;
    tool.classList.add("busy");
    shop.classList.add("look");
    await wait(2200, mine);
    tool.classList.remove("busy");
    shop.classList.remove("look");
  };
  const steps = [
    async (mine) => {
      show(0);
      const ready = shell.querySelector("b");
      ready.hidden = !still;
      await wait(500, mine);
      await type(line, line.dataset.text, 45, mine);
      await wait(400, mine);
      ready.hidden = false;
      await wait(1600, mine);
    },
    async (mine) => {
      show(1);
      await wait(500, mine);
      await type(wish, wish.dataset.text, 45, mine);
      const send = write.querySelector("i");
      const [box, frame] = [send.getBoundingClientRect(), one(".window").getBoundingClientRect()];
      hand.style.translate = `${box.left - frame.left + box.width / 2}px ${box.top - frame.top + box.height / 2}px`;
      await wait(900, mine);
      await press(send, mine);
      show(2);
      await wait(900, mine);
    },
    async (mine) => {
      show(2);
      await check(first, mine);
      show(3);
      await wait(2600, mine);
    },
    async (mine) => {
      show(3);
      found.hidden = false;
      await wait(2400, mine);
      show(4);
      await wait(2200, mine);
    },
    async (mine) => {
      show(4);
      await check(second, mine);
      show(6);
      await wait(4200, mine);
    },
  ];
  return { start: () => show(0), steps };
});

const watcher = new IntersectionObserver((entries) => {
  for (const entry of entries) {
    if (!entry.isIntersecting) continue;
    entry.target.classList.add("seen");
    watcher.unobserve(entry.target);
  }
}, { threshold: 0.15 });
if ($("finds")) watcher.observe($("finds"));

// Choosing problems in a report, to get one prompt for an AI assistant.
if ($("choose")) {
  const cards = [...document.querySelectorAll("#choose [data-task]")];
  const box = (card) => card.querySelector(".pick input");
  const all = $("pick-all");
  const bar = document.querySelector(".picker");
  const status = bar.querySelector("[role=status]");
  const chosen = () => cards.filter((card) => box(card).checked);
  const count = () => {
    const n = chosen().length;
    for (const card of cards) card.classList.toggle("picked", box(card).checked);
    status.textContent = status.dataset.text.replace("{count}", n);
    all.checked = n === cards.length;
    all.indeterminate = n > 0 && n < cards.length;
    $("pick-go").disabled = !n;
  };
  for (const hidden of document.querySelectorAll(".pick, .pick-note, .picker")) hidden.hidden = false;
  for (const card of cards) box(card).addEventListener("change", count);
  all.addEventListener("change", () => {
    for (const card of cards) box(card).checked = all.checked;
    count();
  });
  $("pick-go").addEventListener("click", () => {
    const tasks = chosen().map((card, n) => `Problem ${n + 1}: ${card.dataset.task}`);
    const css = new Set(chosen().map((card) => card.dataset.css).filter(Boolean));
    $("plan-prompt").textContent = [$("choose").dataset.opening, ...tasks].join("\n\n");
    $("plan-css").textContent = [...css].join("\n\n");
    $("plan-own").hidden = !css.size;
    // In the demo it opens inside the window of the demo.
    if ($("tour")) $("plan").open = true;
    else $("plan").showModal();
    $("plan-prompt").scrollTop = 0;
  });
  // A browser may keep the ticks when the page is loaded again.
  count();
}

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
  // From the top of the dashboard down to the form, with the address already in it.
  const fill = (url, languages) => {
    form.elements.url.value = url;
    if (languages) {
      for (const box of form.querySelectorAll("[name=languages]")) box.checked = languages.includes(box.value);
      list();
    }
    $("check").scrollIntoView();
    form.querySelector(languages ? "button.go" : "[name=languages]").focus({ preventScroll: true });
  };
  $("quick")?.addEventListener("submit", (event) => {
    event.preventDefault();
    fill($("quick-url").value.trim());
  });
  for (const button of document.querySelectorAll(".again")) {
    button.addEventListener("click", () => fill(button.dataset.url, button.dataset.languages.split(" ")));
  }
  // Whether the AI company accepted the key, said right below it.
  const state = $("key-state");
  const tell = (text, kind = "") => {
    state.textContent = text;
    state.className = `match ${kind}`;
    key.closest(".field").classList.toggle("same", kind === "yes");
  };
  let asked = "";
  const forget = () => {
    asked = "";
    tell("");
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
    const typed = key.value.trim();
    if (!typed) return key.focus();
    const now = `${provider} ${typed}`;
    if (asked === now) return;
    asked = now;
    tell(state.dataset.checking, "busy");
    // The visitor may choose another company or key in the meantime.
    const found = await post("/api/models", { provider, key: typed }, $("load-models"), (text) => {
      if (asked === now) tell(text);
    });
    if (asked !== now) return;
    if (!found) return (asked = "");
    tell(state.dataset.works, "yes");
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
  key.addEventListener("change", () => key.value.trim() && load());
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const provider = picked("provider").value;
    const model = picked("model")?.value;
    if (provider && !model) {
      key.closest("fieldset").scrollIntoView({ block: "center" });
      return load();
    }
    const started = await post(
      "/api/runs",
      {
        url: form.elements.url.value.trim(),
        languages: [...form.querySelectorAll("[name=languages]:checked")].map((box) => box.value),
        explore: form.elements.explore.checked,
        ai: provider ? { provider, key: key.value.trim(), model } : null,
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

const maker = $("new-token");
if (maker) {
  maker.addEventListener("submit", async (event) => {
    event.preventDefault();
    const made = await post("/api/tokens", { host: maker.elements.host.value }, event.submitter);
    if (!made) return;
    maker.reset();
    $("token").querySelector("pre").textContent = made.command;
    $("token").hidden = false;
    $("token").querySelector(".copy").focus();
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
