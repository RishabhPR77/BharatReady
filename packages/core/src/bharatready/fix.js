// Runs inside the page. Helpers for trying a repair and measuring its side effects.
() => {
  /*SELECTORS*/
  const LAYOUT = ["white-space", "overflow", "overflow-x", "overflow-y", "height", "max-height",
    "width", "max-width", "line-height", "text-overflow", "font", "padding", "padding-block"];

  // The site's own rule for an element, if one simple selector sets its layout.
  function ownRule(el) {
    let best = null;
    const visit = (rules) => {
      for (const rule of rules) {
        if (rule.selectorText === undefined) { if (rule.cssRules) visit(rule.cssRules); continue; }
        if (!LAYOUT.some((p) => rule.style.getPropertyValue(p))) continue;
        for (const part of rule.selectorText.split(",").map((s) => s.trim())) {
          if (/^(\.[\w-]+|#[\w-]+|\[[\w-]+="[^"]+"\])$/.test(part) && el.matches(part)) best = part;
        }
      }
    };
    for (const sheet of document.styleSheets) {
      try { visit(sheet.cssRules); } catch { /* a stylesheet from another site */ }
    }
    return best;
  }

  function targets(selector) {
    const el = document.querySelector(selector);
    if (!el) return null;
    let box = null;
    for (let e = el; e && e !== document.body && !box; e = e.parentElement) {
      const s = getComputedStyle(e);
      const painted = s.backgroundColor !== "rgba(0, 0, 0, 0)" || parseFloat(s.borderTopWidth) > 0;
      if (s.display !== "inline" && (/hidden|clip/.test(s.overflow) || painted)) box = e;
    }
    box ??= el;
    return { text: ownRule(el) || cssPath(el), box: ownRule(box) || cssPath(box),
      text_rule: ownRule(el), box_rule: ownRule(box) };
  }

  // An adopted sheet works even where a security policy forbids new style tags.
  function apply(css) {
    window.__bharatready ??= new CSSStyleSheet();
    const sheet = window.__bharatready;
    sheet.replaceSync(css);
    if (!document.adoptedStyleSheets.includes(sheet)) {
      document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
    }
  }

  // Side effects a text check cannot see: text on top of text, and sideways scrolling.
  function harm() {
    const boxes = [];
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    const range = document.createRange();
    while (walker.nextNode() && boxes.length < 600) {
      const node = walker.currentNode;
      if (!node.data.trim() || !node.parentElement.checkVisibility()) continue;
      range.selectNodeContents(node);
      for (const r of range.getClientRects()) if (r.width > 1) boxes.push([node, r]);
    }
    let overlaps = 0;
    for (let i = 0; i < boxes.length; i++) {
      for (let j = i + 1; j < boxes.length; j++) {
        const [a, r] = boxes[i], [b, q] = boxes[j];
        if (a === b) continue;
        const w = Math.min(r.right, q.right) - Math.max(r.left, q.left);
        const h = Math.min(r.bottom, q.bottom) - Math.max(r.top, q.top);
        // Line boxes of neighbours touch slightly. Real overlap covers a good part of a line.
        if (w > 3 && h > Math.min(r.height, q.height) * 0.35) overlaps++;
      }
    }
    return { overlaps, width: document.documentElement.scrollWidth };
  }
  // Shows another text in place of the current one, if the element holds nothing else.
  function reword(selector, text) {
    const el = document.querySelector(selector);
    const nodes = el ? [...el.childNodes].filter((n) => n.nodeType === 3 && n.data.trim()) : [];
    if (nodes.length !== 1 || el.children.length) return false;
    window.__bharatreadyText = [nodes[0], nodes[0].data];
    nodes[0].data = text;
    return true;
  }
  function restore() {
    const [node, text] = window.__bharatreadyText || [];
    if (node) node.data = text;
    delete window.__bharatreadyText;
  }
  return { targets, apply, harm, reword, restore };
}
