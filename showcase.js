const video = document.querySelector("#demo-video");
const watchDemo = document.querySelector("#watch-demo");

watchDemo?.addEventListener("click", (event) => {
  if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || !video?.paused) return;
  video.play().catch(() => {
    // The native controls remain available if the browser blocks playback.
  });
});

const gallery = document.querySelector("[data-gallery]");
if (gallery) {
  const tablist = gallery.querySelector("[role=tablist]");
  const tabs = Array.from(tablist.querySelectorAll("[role=tab]"));
  const panels = tabs.map((tab) => document.getElementById(tab.getAttribute("aria-controls")));
  const mobile = window.matchMedia("(max-width: 760px)");

  function updateOrientation() {
    tablist.setAttribute("aria-orientation", mobile.matches ? "horizontal" : "vertical");
  }

  function selectTab(index, focus = false) {
    tabs.forEach((tab, tabIndex) => {
      const selected = index === tabIndex;
      tab.setAttribute("aria-selected", String(selected));
      tab.tabIndex = selected ? 0 : -1;
      panels[tabIndex].hidden = !selected;
    });
    if (focus) tabs[index].focus();
  }

  tabs.forEach((tab, index) => {
    tab.addEventListener("click", () => selectTab(index));
    tab.addEventListener("keydown", (event) => {
      const key = event.key;
      let next = index;
      if (key === "Home") next = 0;
      else if (key === "End") next = tabs.length - 1;
      else if (key === (mobile.matches ? "ArrowRight" : "ArrowDown")) next = (index + 1) % tabs.length;
      else if (key === (mobile.matches ? "ArrowLeft" : "ArrowUp")) next = (index - 1 + tabs.length) % tabs.length;
      else return;

      event.preventDefault();
      selectTab(next, true);
    });
  });

  for (const link of document.querySelectorAll("[data-show-tab]")) {
    link.addEventListener("click", (event) => {
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      const index = tabs.findIndex((tab) => tab.id === `tab-${link.dataset.showTab}`);
      if (index === -1) return;
      selectTab(index);
      requestAnimationFrame(() => tabs[index].focus({ preventScroll: true }));
    });
  }

  updateOrientation();
  mobile.addEventListener("change", updateOrientation);
}
