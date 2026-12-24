// Runs inside the page. Returns every visible piece of text with its measurements.
() => {
  const SKIP = new Set(["SCRIPT", "STYLE", "NOSCRIPT", "TEMPLATE", "OPTION", "TEXTAREA"]);
  const canvas = document.createElement("canvas");
  const ctx = canvas.getContext("2d", { willReadFrequently: true });
  const graphemes = new Intl.Segmenter(document.documentElement.lang || "en", {
    granularity: "grapheme",
  });
  const round = (n) => Math.round(n * 100) / 100;

  // ---- Selectors -----------------------------------------------------------
  const unique = (sel) => {
    try { return document.querySelectorAll(sel).length === 1; } catch { return false; }
  };
  function cssPath(el) {
    const parts = [];
    for (let e = el; e && e.nodeType === 1; e = e.parentElement) {
      for (const attr of ["data-testid", "id"]) {
        const value = e.getAttribute(attr);
        if (!value) continue;
        const sel = attr === "id" ? `#${CSS.escape(value)}` : `[${attr}="${value.replace(/["\\]/g, "\\$&")}"]`;
        if (unique(sel)) return [sel, ...parts].join(" > ");
      }
      const tag = e.tagName.toLowerCase();
      if (tag === "body" || tag === "html") return [tag, ...parts].join(" > ");
      const twins = [...e.parentElement.children].filter((c) => c.tagName === e.tagName);
      parts.unshift(twins.length > 1 ? `${tag}:nth-of-type(${twins.indexOf(e) + 1})` : tag);
    }
    return parts.join(" > ");
  }

  // ---- Fonts ---------------------------------------------------------------
  const fontOf = (s) => `${s.fontStyle} ${s.fontWeight} ${s.fontSize} ${s.fontFamily}`;

  // A character with no glyph is drawn as the font's "missing" box, so it looks
  // identical to a character that no normal font has. Some fonts draw unassigned
  // and private characters differently, so compare with one of each.
  const NEVER_DRAWN = ["\u0378", "\u{10FFFD}"];
  const drawn = new Map();
  function draw(ch, family) {
    const key = family + "\u0000" + ch;
    if (drawn.has(key)) return drawn.get(key);
    canvas.width = canvas.height = 48;
    ctx.font = `24px ${family}`;
    ctx.fillText(ch, 12, 32);
    const data = ctx.getImageData(0, 0, 48, 48).data;
    let out = "", ink = 0;
    for (let i = 3; i < data.length; i += 4) {
      if (data[i] > 40) { ink++; out += (i >> 2).toString(36) + ","; }
    }
    const result = { ink, out };
    drawn.set(key, result);
    return result;
  }
  const INVISIBLE = /[\s\p{Cc}\p{Cf}\p{Variation_Selector}]/u;
  function missingChars(text, family) {
    const missing = [];
    for (const ch of new Set(text)) {
      if (ch.codePointAt(0) < 0x250 || INVISIBLE.test(ch)) continue;
      if (ch === "\uFFFD") { missing.push(ch); continue; }
      const got = draw(ch, family);
      if (got.ink > 0 && NEVER_DRAWN.some((c) => draw(c, family).out === got.out)) missing.push(ch);
    }
    return missing;
  }

  // ---- Visibility and clipping --------------------------------------------
  function hiddenOnPurpose(el) {
    for (let e = el; e && e !== document.documentElement; e = e.parentElement) {
      const s = getComputedStyle(e);
      if (s.display === "none" || s.opacity === "0") return true;
      if (s.position === "absolute" || s.position === "fixed" || s.overflow !== "visible") {
        // The usual "screen readers only" pattern: a 1px box or an inset clip.
        const r = e.getBoundingClientRect();
        if (r.width <= 2 || r.height <= 2) return true;
        if (/^inset\(50%|^rect\(0/.test(s.clipPath) || /^rect\((0|1)px/.test(s.clip)) return true;
      }
    }
    return getComputedStyle(el).visibility !== "visible";
  }

  // The visible window around the text, after every ancestor that hides overflow.
  // Scrollable ancestors end the search: overflowing there is intended.
  function clipBox(el) {
    const box = { left: -Infinity, right: Infinity, top: -Infinity, bottom: Infinity };
    let xOpen = true, yOpen = true, escaping = null;
    for (let e = el; e && e !== document.body && e !== document.documentElement; e = e.parentElement) {
      const s = getComputedStyle(e);
      const contains = !escaping || s.position !== "static" || s.transform !== "none";
      if (contains && s.display !== "inline") {
        escaping = null;
        const r = e.getBoundingClientRect();
        const hides = (v) => v === "hidden" || v === "clip";
        const scrolls = (v) => v === "auto" || v === "scroll";
        if (xOpen && hides(s.overflowX)) {
          // Not clientWidth or clientHeight: those are rounded to whole pixels.
          box.left = Math.max(box.left, r.left + parseFloat(s.borderLeftWidth));
          box.right = Math.min(box.right, r.right - parseFloat(s.borderRightWidth));
        }
        if (yOpen && hides(s.overflowY)) {
          box.top = Math.max(box.top, r.top + parseFloat(s.borderTopWidth));
          box.bottom = Math.min(box.bottom, r.bottom - parseFloat(s.borderBottomWidth));
        }
        if (scrolls(s.overflowX)) xOpen = false;
        if (scrolls(s.overflowY)) yOpen = false;
      }
      if (s.position === "fixed") break;
      if (s.position === "absolute") escaping = e;
    }
    return box;
  }

  // The nearest box a reader can actually see: it has a background or a border.
  function paintedBox(el) {
    for (let e = el; e && e !== document.body; e = e.parentElement) {
      const s = getComputedStyle(e);
      if (s.display !== "inline") {
        const bg = !/^(transparent|rgba\(\d+, \d+, \d+, 0\))$/.test(s.backgroundColor);
        const border = ["Top", "Right", "Bottom", "Left"].every(
          (side) => parseFloat(s[`border${side}Width`]) > 0 && s[`border${side}Style`] !== "none");
        if (bg || border) return e.getBoundingClientRect();
      }
      if (/auto|scroll|hidden|clip/.test(s.overflowX + s.overflowY)) return null;
      if (s.position === "absolute" || s.position === "fixed") return null;
    }
    return null;
  }

  // ---- Lines of text -------------------------------------------------------
  function linesOf(textNodes) {
    const lines = [];
    const range = document.createRange();
    for (const node of textNodes) {
      for (const { segment, index } of graphemes.segment(node.data)) {
        if (!segment.trim()) {
          if (lines.length) lines[lines.length - 1].text += " ";
          continue;
        }
        range.setStart(node, index);
        range.setEnd(node, index + segment.length);
        const r = range.getClientRects()[0];
        if (!r || r.height === 0) continue;
        const line = lines[lines.length - 1];
        if (line && Math.abs(line.top - r.top) < r.height / 2) {
          line.text += segment;
          line.left = Math.min(line.left, r.left);
          line.right = Math.max(line.right, r.right);
        } else {
          lines.push({ text: segment, left: r.left, right: r.right, top: r.top, height: r.height });
        }
      }
    }
    return lines;
  }

  // Where the letters are really painted, which can be taller than the line.
  function inkOf(line, style) {
    ctx.font = fontOf(style);
    ctx.letterSpacing = style.letterSpacing === "normal" ? "0px" : style.letterSpacing;
    let text = line.text.trim();
    if (style.textTransform === "uppercase") text = text.toUpperCase();
    const m = ctx.measureText(text);
    const natural = m.fontBoundingBoxAscent + m.fontBoundingBoxDescent;
    const scale = natural ? line.height / natural : 1;
    const baseline = line.top + m.fontBoundingBoxAscent * scale;
    return {
      top: baseline - m.actualBoundingBoxAscent * scale,
      bottom: baseline + m.actualBoundingBoxDescent * scale,
    };
  }

  // The browser rounds letter heights up, by a pixel on some systems. Before
  // calling letters clipped, draw them and look at which rows have ink.
  function exactInk(line, style) {
    ctx.font = fontOf(style);
    let text = line.text.trim();
    if (style.textTransform === "uppercase") text = text.toUpperCase();
    const m = ctx.measureText(text);
    const natural = m.fontBoundingBoxAscent + m.fontBoundingBoxDescent;
    const scale = natural ? line.height / natural : 1;
    const middle = Math.ceil(natural * 1.5);
    canvas.width = Math.min(Math.ceil(m.width) + 40, 4000);
    canvas.height = middle * 2;
    ctx.font = fontOf(style);
    ctx.letterSpacing = style.letterSpacing === "normal" ? "0px" : style.letterSpacing;
    ctx.fillText(text, 20, middle);
    const { data } = ctx.getImageData(0, 0, canvas.width, canvas.height);
    let first = null, last = null;
    for (let i = 3; i < data.length; i += 4) {
      if (data[i] <= 60) continue;
      last = Math.floor(i / 4 / canvas.width);
      first ??= last;
    }
    const baseline = Math.round(line.top + m.fontBoundingBoxAscent * scale);
    if (first === null) return { top: baseline, bottom: baseline };
    return { top: baseline - (middle - first) * scale, bottom: baseline + (last + 1 - middle) * scale };
  }

  function measure(el, textNodes, style) {
    const none = { cut_x: 0, cut_y: 0, spill: 0, ink_lost: 0 };
    const lines = linesOf(textNodes);
    if (!lines.length) return none;
    const clip = clipBox(el);
    const seen = lines.filter((l) =>
      l.right > clip.left + 1 && l.left < clip.right - 1 &&
      l.top + l.height > clip.top + 1 && l.top < clip.bottom - 1);
    // Entirely outside the window: a closed menu or a carousel slide, not a bug.
    if (!seen.length) return null;

    const left = Math.min(...lines.map((l) => l.left));
    const right = Math.max(...lines.map((l) => l.right));
    let cutX = Math.max(right - clip.right, clip.left - left, 0);
    if (style.textOverflow === "ellipsis" && style.overflowX !== "visible") {
      cutX = Math.max(cutX, el.scrollWidth - el.clientWidth);
    }

    let cutY = 0, inkLost = 0;
    if (Number.isFinite(clip.top) || Number.isFinite(clip.bottom)) {
      for (const line of lines) {
        const ink = inkOf(line, style);
        const lost = Math.max(clip.top - ink.top, ink.bottom - clip.bottom, 0);
        // Losing most of a line hides words. Losing a sliver clips letters.
        if (lost > (ink.bottom - ink.top) * 0.6) cutY = Math.max(cutY, lost);
        else if (lost > 0) {
          const exact = exactInk(line, style);
          inkLost = Math.max(
            inkLost, Math.round(clip.top) - exact.top, exact.bottom - Math.round(clip.bottom));
        }
      }
    }

    let spill = 0;
    if (cutX === 0 && cutY === 0 && inkLost === 0) {
      const box = paintedBox(el);
      if (box) {
        const top = Math.min(...lines.map((l) => inkOf(l, style).top));
        const bottom = Math.max(...lines.map((l) => inkOf(l, style).bottom));
        spill = Math.max(right - box.right, box.left - left, bottom - box.bottom, box.top - top, 0);
      }
    }
    return { cut_x: round(cutX), cut_y: round(cutY), spill: round(spill), ink_lost: round(inkLost) };
  }

  // ---- Walk the page -------------------------------------------------------
  const out = [];
  for (const el of document.querySelectorAll("body, body *")) {
    if (SKIP.has(el.tagName) || el.closest("svg")) continue;
    const textNodes = [...el.childNodes].filter((n) => n.nodeType === 3 && n.data.trim());
    const isField = el.tagName === "INPUT";
    const attrs = ["alt", "aria-label", "title"].filter((a) => el.getAttribute(a)?.trim());
    if (!textNodes.length && !isField && !attrs.length) continue;

    const r = el.getBoundingClientRect();
    const contents = getComputedStyle(el).display === "contents";
    if (!contents && (r.width === 0 || r.height === 0)) continue;
    if (hiddenOnPurpose(el)) continue;

    const style = getComputedStyle(el);
    const langRoot = el.closest("[lang]");
    const base = {
      selector: cssPath(el),
      rect: [r.x + scrollX, r.y + scrollY, r.width, r.height].map(round),
      // A site can mark text that should stay as it is with standard HTML.
      translatable: !el.closest('[translate="no"], .notranslate') &&
        (!langRoot || langRoot === document.documentElement ||
          langRoot.lang.split("-")[0] === document.documentElement.lang.split("-")[0]),
      code: !!el.closest("code, pre, kbd, samp"),
      line_height: style.lineHeight,
      font_size: style.fontSize,
    };
    const context = (el.parentElement?.textContent || "").replace(/\s+/g, " ").trim().slice(0, 200);

    if (textNodes.length) {
      const m = measure(el, textNodes, style);
      if (m) {
        const text = textNodes.map((n) => n.data).join(" ").replace(/\s+/g, " ").trim();
        out.push({ ...base, ...m, text, context, source: "text",
          missing_chars: missingChars(text, style.fontFamily) });
      }
    }
    if (isField) {
      const button = /^(submit|button|reset)$/.test(el.type);
      const shown = button ? el.value : (el.value ? "" : el.placeholder);
      if (shown?.trim() && !/^(hidden|checkbox|radio|image|file)$/.test(el.type)) {
        ctx.font = fontOf(style);
        ctx.letterSpacing = "0px";
        // clientWidth leaves out the padding of inputs in Chrome, so use the outer size.
        const room = ["paddingLeft", "paddingRight", "borderLeftWidth", "borderRightWidth"]
          .reduce((left, side) => left - parseFloat(style[side]), el.offsetWidth);
        const over = ctx.measureText(shown).width - room;
        out.push({ ...base, text: shown.trim(), context: "", source: button ? "value" : "placeholder",
          cut_x: over > 0 ? round(over) : 0, missing_chars: missingChars(shown, style.fontFamily) });
      }
    }
    for (const a of attrs) {
      out.push({ ...base, text: el.getAttribute(a).trim(), context: "", source: a });
    }
  }
  return out;
}
