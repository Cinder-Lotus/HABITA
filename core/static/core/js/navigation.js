// Collapsible main menu for narrow screens. On wide screens the menu is
// always visible through CSS, so this only toggles the small-screen state.
(function () {
  "use strict";

  var toggle = document.querySelector("[data-nav-toggle]");
  if (!toggle) {
    return;
  }

  var panel = document.getElementById(toggle.getAttribute("aria-controls"));
  if (!panel) {
    return;
  }

  function setOpen(open) {
    toggle.setAttribute("aria-expanded", open ? "true" : "false");
    panel.classList.toggle("hidden", !open);
  }

  toggle.addEventListener("click", function () {
    setOpen(toggle.getAttribute("aria-expanded") !== "true");
  });

  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && toggle.getAttribute("aria-expanded") === "true") {
      setOpen(false);
      toggle.focus();
    }
  });
})();
