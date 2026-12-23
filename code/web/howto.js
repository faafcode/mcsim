"use strict";
// "How to": tab at the top centre (tucked away, slides out on hover) opens the help on a green CRT terminal.
// Closes with ✕, Esc or a click beside the screen. Own design, in the style of the panel header.
(() => {
  const tab = document.getElementById("howto-tab");
  const box = document.getElementById("howto");
  const show = (on) => {
    box.hidden = !on;
    tab.setAttribute("aria-expanded", String(on));
    if (on) document.getElementById("howto-close").focus();
  };
  tab.addEventListener("click", () => show(box.hidden));
  document.getElementById("howto-close").addEventListener("click", () => show(false));
  box.addEventListener("click", (e) => { if (e.target === box) show(false); });
  // Headings open a longer description of that part (legend and options)
  box.querySelectorAll(".crt-sec").forEach((h) => h.addEventListener("click", () => {
    const more = document.getElementById(h.getAttribute("aria-controls"));
    more.hidden = !more.hidden;
    h.setAttribute("aria-expanded", String(!more.hidden));
    h.querySelector(".crt-more-hint").textContent = more.hidden ? "[more]" : "[less]";
  }));
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !box.hidden) show(false); });
})();
