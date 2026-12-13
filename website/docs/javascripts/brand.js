// The theme writes the sidebar height that fits above the footer. The card takes it as a ceiling,
// so a short list stays short and a long one never runs over the footer.
document$.subscribe(() => {
  // the theme's search dialog ships without an accessible name
  document.querySelector(".md-search")?.setAttribute("aria-label", "Search");
  for (const card of document.querySelectorAll(".md-sidebar__scrollwrap")) {
    const fit = () => card.style.height
      ? card.style.setProperty("--st-fit", card.style.height)
      : card.style.removeProperty("--st-fit");
    new MutationObserver(fit).observe(card, { attributes: true, attributeFilter: ["style"] });
    fit();
  }
});
