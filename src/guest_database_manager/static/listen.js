(function () {
  "use strict";

  const audio = document.querySelector("[data-episode-audio]");
  if (!audio) return;

  let tracked = false;
  let pendingTrack = "";

  function trackListen() {
    const url = pendingTrack || audio.getAttribute("data-track") || "";
    if (tracked || !url) return;
    tracked = true;
    pendingTrack = "";
    try {
      fetch(url, { keepalive: true, headers: { Accept: "application/json" } }).catch(function () {});
    } catch (error) {
      // Playback must never depend on analytics.
    }
  }

  audio.addEventListener("play", trackListen);

  document.querySelectorAll("[data-play-episode]").forEach(function (button) {
    button.addEventListener("click", function (event) {
      event.preventDefault();
      pendingTrack = button.getAttribute("data-track") || audio.getAttribute("data-track") || "";
      if (typeof audio.scrollIntoView === "function") {
        audio.scrollIntoView({ behavior: "smooth", block: "center" });
      }
      let attempt = null;
      try {
        attempt = audio.play();
      } catch (error) {
        attempt = null;
      }
      if (attempt && typeof attempt.catch === "function") {
        attempt.catch(function () {
          const fallback = button.getAttribute("data-fallback");
          if (fallback) window.location.href = fallback;
        });
      }
    });
  });
})();
