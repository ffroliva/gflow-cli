// The theme writes the sidebar height that fits above the footer. The card takes it as a ceiling,
// so a short list stays short and a long one never runs over the footer.
document$.subscribe(() => {
  // the theme's search dialog ships without an accessible name
  document.querySelector(".md-search")?.setAttribute("aria-label", "Search");
  // the theme adds both after this event: a wide table must scroll by keyboard, and each code
  // block's toolbar needs its own name
  setTimeout(() => {
    for (const table of document.querySelectorAll(".md-typeset__scrollwrap")) table.tabIndex = 0;
    document.querySelectorAll(".md-code__nav").forEach((bar, i) => bar.setAttribute("aria-label", `Code block ${i + 1}`));
  }, 0);
  for (const card of document.querySelectorAll(".md-sidebar__scrollwrap")) {
    const fit = () => card.style.height
      ? card.style.setProperty("--st-fit", card.style.height)
      : card.style.removeProperty("--st-fit");
    new MutationObserver(fit).observe(card, { attributes: true, attributeFilter: ["style"] });
    fit();
  }
});

// Diagrams are drawn in a closed shadow root with the theme's own stylesheet, so the site's look
// (heavy outlines, rounded boxes) is added to mermaid's settings at the moment the theme loads it.
const DIAGRAM_LOOK = ".node rect,.node polygon,.node circle,.node path,rect.actor,.note,.labelBox{stroke-width:2.5px!important}"
  + ".node rect,rect.actor,.note{rx:8px;ry:8px}.flowchart-link,.messageLine0,.messageLine1,.actor-line{stroke-width:2px!important}"
  + ".actor-line{stroke:var(--md-mermaid-edge-color)!important}foreignObject div{white-space:break-spaces!important}"
  + ".messageText,.noteText,.noteText tspan,text.actor tspan,.loopText,.loopText tspan,.labelText{font-size:13px!important}"
  // sequence diagrams: words in the text colour, arrowheads and note outlines in the line colour
  + ".messageText,.noteText,.noteText tspan{fill:var(--md-mermaid-label-fg-color)!important}.note{stroke:var(--md-mermaid-node-fg-color)!important}"
  + "marker path{fill:var(--md-mermaid-edge-color)!important;stroke:var(--md-mermaid-edge-color)!important}";
let mermaidLibrary;
Object.defineProperty(window, "mermaid", { configurable: true, get: () => mermaidLibrary, set: (library) => {
  const initialize = library.initialize.bind(library);
  library.initialize = (config) => initialize({ ...config, themeCSS: `${config.themeCSS || ""}${DIAGRAM_LOOK}`,
    // narrow layout: a flowchart is shrunk to fit its column, so width costs text size
    flowchart: { ...config.flowchart, wrappingWidth: 110, nodeSpacing: 12, padding: 6 },
    sequence: { ...config.sequence, useMaxWidth: false, wrap: true, width: 190, actorMargin: 60,
      actorFontSize: "13px", messageFontSize: "13px", noteFontSize: "13px" } });
  mermaidLibrary = library;
} });
