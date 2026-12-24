// Runs inside the page. Lists visible controls that may open something, such as a menu.
// Links are left out, because the crawler follows them.
() => {
  /*SELECTORS*/
  const out = [];
  const query = 'button, summary, input[type="button"], [role="button"], [role="tab"], ' +
    '[role="menuitem"], [aria-expanded], [aria-haspopup], [onclick]';
  for (const el of document.querySelectorAll(query)) {
    const link = el.closest("a[href]");
    if (link && !/^(#|javascript:)/.test(link.getAttribute("href"))) continue;
    if (el.disabled || el.getAttribute("aria-disabled") === "true") continue;
    // A button inside a form submits it unless it says otherwise.
    if (el.form && el.type !== "button") continue;
    if (!el.checkVisibility({ opacityProperty: true, visibilityProperty: true })) continue;
    const r = el.getBoundingClientRect();
    if (r.width < 4 || r.height < 4) continue;
    // Icons often say what a button does only in a class name.
    const names = [el, ...el.querySelectorAll("*")].slice(0, 20).flatMap((e) =>
      [e.id, e.getAttribute("class"), e.getAttribute("href"), e.getAttribute("data-icon"),
       e.getAttribute("data-testid"), e.getAttribute("name"), e.getAttribute("onclick")]);
    const label = [el.innerText, el.value, el.getAttribute("aria-label"), el.title,
      ...[...el.querySelectorAll("title, [alt], [aria-label]")].map(
        (e) => e.getAttribute("alt") || e.getAttribute("aria-label") || e.textContent)];
    out.push({
      selector: cssPath(el),
      label: label.filter(Boolean).join(" ").replace(/\s+/g, " ").trim().slice(0, 200),
      names: names.filter(Boolean).join(" ").slice(0, 1000),
      shared: !!el.closest("header, nav, footer"),
    });
  }
  return out;
}
