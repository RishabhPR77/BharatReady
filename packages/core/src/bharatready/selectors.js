// Shared by the scripts that run inside the page.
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
