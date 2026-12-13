// The theme writes the sidebar height that fits above the footer. The card takes it as a ceiling,
// so a short list stays short and a long one never runs over the footer.
document$.subscribe(() => {
  for (const card of document.querySelectorAll(".md-sidebar__scrollwrap")) {
    const fit = () => card.style.height && card.style.setProperty("--st-fit", card.style.height);
    new MutationObserver(fit).observe(card, { attributes: true, attributeFilter: ["style"] });
    fit();
  }
});
