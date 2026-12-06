const slides = Array.from(document.querySelectorAll(".slide"));
const previous = document.querySelector("#previous-slide");
const next = document.querySelector("#next-slide");
const count = document.querySelector("#page-count");
const title = document.querySelector("#page-title");
const status = document.querySelector("#presentation-status");
const fullscreen = document.querySelector("#fullscreen-toggle");
const video = document.querySelector("#present-video");
const play = document.querySelector("#play-film");
const playMark = document.querySelector("#film-mark");
const playLabel = document.querySelector("#film-button-label");
const evidence = document.querySelector("#evidence");
const mobile = window.matchMedia("(max-width: 759px), (max-aspect-ratio: 1.299)");

let current = 0;
let statusTimer;

function showStatus(message) {
  clearTimeout(statusTimer);
  status.textContent = message;
  status.className = "presentation-message";
  statusTimer = window.setTimeout(() => {
    status.textContent = "";
    status.className = "visually-hidden";
  }, 5000);
}

function slideFromHash() {
  const page = Number(location.hash.slice(1));
  return Number.isInteger(page) && page >= 1 && page <= slides.length ? page - 1 : 0;
}

function showSlide(index, updateHash = true) {
  if (index < 0 || index >= slides.length) return;
  if (current !== index && slides[current].contains(video)) video.pause();
  current = index;
  slides.forEach((slide, position) => { slide.hidden = position !== index; });
  count.textContent = `${index + 1} / ${slides.length}`;
  title.textContent = slides[index].dataset.title;
  const active = document.activeElement;
  previous.disabled = index === 0;
  next.disabled = index === slides.length - 1;
  if (active === previous && previous.disabled) next.focus({ preventScroll: true });
  if (active === next && next.disabled) previous.focus({ preventScroll: true });
  if (updateHash) history.replaceState(null, "", `#${index + 1}`);
  if (mobile.matches) window.scrollTo({ top: 0, behavior: "auto" });
}

function fullscreenElement() {
  return document.fullscreenElement || document.webkitFullscreenElement;
}

function updateFullscreen() {
  const active = Boolean(fullscreenElement());
  fullscreen.firstChild.nodeValue = active ? "退出全屏 " : "全屏 ";
  fullscreen.setAttribute("aria-pressed", String(active));
}

async function toggleFullscreen() {
  const entering = !fullscreenElement();
  const target = entering ? document.documentElement : document;
  const change = entering
    ? target.requestFullscreen || target.webkitRequestFullscreen
    : target.exitFullscreen || target.webkitExitFullscreen;
  if (!change) {
    showStatus("请通过浏览器菜单进入或退出全屏。");
    return;
  }
  try {
    await change.call(target);
  } catch {
    showStatus("浏览器未能切换全屏，可通过浏览器菜单操作。");
  }
}

function updatePlayButton() {
  playMark.textContent = video.paused ? "▶" : "Ⅱ";
  playLabel.textContent = video.paused ? "播放录屏" : "暂停录屏";
}

previous.addEventListener("click", () => showSlide(current - 1));
next.addEventListener("click", () => showSlide(current + 1));
fullscreen.addEventListener("click", toggleFullscreen);
document.addEventListener("fullscreenchange", updateFullscreen);
document.addEventListener("webkitfullscreenchange", updateFullscreen);
window.addEventListener("hashchange", () => showSlide(slideFromHash(), false));

play.addEventListener("click", () => {
  if (video.paused) video.play().catch(() => showStatus("请用播放器内的播放按钮打开录屏。"));
  else video.pause();
});
for (const event of ["play", "pause", "ended"]) video.addEventListener(event, updatePlayButton);
document.querySelector("#open-evidence").addEventListener("click", () => evidence.showModal());

document.addEventListener("keydown", (event) => {
  if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey || evidence.open) return;
  if (event.target === video || event.target.isContentEditable) return;
  if (event.key === "ArrowLeft") showSlide(current - 1);
  else if (event.key === "ArrowRight") showSlide(current + 1);
  else if (event.key === "Home") showSlide(0);
  else if (event.key === "End") showSlide(slides.length - 1);
  else if (event.key.toLowerCase() === "f" && !event.repeat) toggleFullscreen();
  else return;
  event.preventDefault();
});

updateFullscreen();
showSlide(slideFromHash(), false);
