(function () {
  "use strict";

  const audio = document.querySelector("[data-episode-audio]");
  const playerCard = document.querySelector("[data-player]");

  function sendTrack(url) {
    const target = url || "";
    if (!target) return;
    try {
      fetch(target, { keepalive: true, headers: { Accept: "application/json" } }).catch(function () {});
    } catch (error) {
      // Playback and sharing must never depend on analytics.
    }
  }

  function trackListen(once) {
    if (!audio) return;
    if (once && audio.dataset.tracked === "1") return;
    audio.dataset.tracked = "1";
    sendTrack(audio.getAttribute("data-track"));
    sendTrack(audio.getAttribute("data-play-track"));
  }

  function formatTime(seconds) {
    if (!Number.isFinite(seconds) || seconds < 0) return "0:00";
    const whole = Math.floor(seconds);
    const mins = Math.floor(whole / 60);
    const secs = whole % 60;
    return mins + ":" + String(secs).padStart(2, "0");
  }

  if (audio && playerCard) {
    const toggle = playerCard.querySelector("[data-player-toggle]");
    const seek = playerCard.querySelector("[data-player-seek]");
    const current = playerCard.querySelector("[data-player-current]");
    const durationLabel = playerCard.querySelector("[data-player-duration]");
    const timeLabel = playerCard.querySelector("[data-player-time]");
    const speedButton = playerCard.querySelector("[data-speed]");
    const speeds = [1, 1.25, 1.5, 0.75];

    document.documentElement.classList.add("has-custom-player");
    playerCard.hidden = false;

    function refreshPlayback() {
      const playing = !audio.paused && !audio.ended;
      playerCard.classList.toggle("is-playing", playing);
      if (toggle) toggle.setAttribute("aria-label", playing ? "Pause episode" : "Play episode");
    }

    function refreshTimeline() {
      const duration = Number.isFinite(audio.duration) ? audio.duration : 0;
      if (current) current.textContent = formatTime(audio.currentTime);
      if (duration) {
        if (durationLabel) durationLabel.textContent = formatTime(duration);
        if (timeLabel) timeLabel.textContent = formatTime(audio.currentTime) + " / " + formatTime(duration);
        if (seek && document.activeElement !== seek) {
          const progress = Math.min(100, (audio.currentTime / duration) * 100);
          seek.value = String(progress);
          seek.style.setProperty("--progress", progress.toFixed(2) + "%");
        }
      } else if (timeLabel) {
        timeLabel.textContent = formatTime(audio.currentTime);
      }
    }

    if (toggle) {
      toggle.addEventListener("click", function () {
        if (audio.paused) {
          const attempt = audio.play();
          if (attempt && typeof attempt.catch === "function") attempt.catch(function () { refreshPlayback(); });
        } else {
          audio.pause();
        }
      });
    }

    if (seek) {
      seek.disabled = false;
      seek.addEventListener("input", function () {
        const duration = Number.isFinite(audio.duration) ? audio.duration : 0;
        if (!duration) return;
        const progress = (Number(seek.value) / 100) * duration;
        seek.style.setProperty("--progress", progress.toFixed(2) + "%");
        audio.currentTime = progress;
        refreshTimeline();
      });
    }

    playerCard.querySelectorAll("[data-skip]").forEach(function (button) {
      button.addEventListener("click", function () {
        const delta = Number(button.getAttribute("data-skip") || 0);
        const duration = Number.isFinite(audio.duration) ? audio.duration : 0;
        const target = audio.currentTime + delta;
        audio.currentTime = duration ? Math.min(duration, Math.max(0, target)) : Math.max(0, target);
        refreshTimeline();
      });
    });

    if (speedButton) {
      speedButton.addEventListener("click", function () {
        const currentRate = speeds.indexOf(audio.playbackRate);
        const nextRate = speeds[(currentRate + 1) % speeds.length] || 1;
        audio.playbackRate = nextRate;
        speedButton.textContent = nextRate + "×";
      });
    }

    audio.addEventListener("loadedmetadata", refreshTimeline);
    audio.addEventListener("durationchange", refreshTimeline);
    audio.addEventListener("timeupdate", refreshTimeline);
    audio.addEventListener("play", function () { trackListen(true); refreshPlayback(); });
    audio.addEventListener("pause", refreshPlayback);
    audio.addEventListener("ended", refreshPlayback);
    refreshPlayback();
    refreshTimeline();
  }

  document.querySelectorAll("[data-play-episode]").forEach(function (button) {
    button.addEventListener("click", function (event) {
      if (!audio) return;
      event.preventDefault();
      if (typeof audio.scrollIntoView === "function") {
        const reduceMotion = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
        audio.scrollIntoView({ behavior: reduceMotion ? "auto" : "smooth", block: "center" });
      }
      const attempt = audio.play();
      if (attempt && typeof attempt.catch === "function") {
        attempt.catch(function () {
          const fallback = button.getAttribute("data-fallback");
          if (fallback) window.location.href = fallback;
        });
      }
    });
  });

  const copyStatus = document.querySelector("[data-copy-status]");
  function setCopyStatus(message) {
    if (copyStatus) copyStatus.textContent = message;
  }

  function legacyCopy(value) {
    const field = document.createElement("textarea");
    field.value = value;
    field.setAttribute("readonly", "");
    field.style.position = "fixed";
    field.style.opacity = "0";
    document.body.appendChild(field);
    field.select();
    let copied = false;
    try {
      copied = document.execCommand("copy");
    } catch (error) {
      copied = false;
    }
    document.body.removeChild(field);
    return copied;
  }

  document.querySelectorAll("[data-copy-url]").forEach(function (button) {
    button.addEventListener("click", function () {
      const value = button.getAttribute("data-copy-url") || window.location.href;
      const original = button.querySelector("span");
      const originalLabel = original ? original.textContent : "";
      function success() {
        sendTrack(button.getAttribute("data-track"));
        button.classList.add("is-copied");
        if (original) original.textContent = "Copied!";
        setCopyStatus("Episode link copied to your clipboard.");
        window.setTimeout(function () {
          button.classList.remove("is-copied");
          if (original) original.textContent = originalLabel;
        }, 2200);
      }
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(value).then(success).catch(function () {
          if (legacyCopy(value)) success();
          else setCopyStatus("Copy the link from your address bar.");
        });
      } else if (legacyCopy(value)) {
        success();
      } else {
        setCopyStatus("Copy the link from your address bar.");
      }
    });
  });

  document.querySelectorAll("a[data-track]").forEach(function (link) {
    link.addEventListener("click", function () {
      sendTrack(link.getAttribute("data-track"));
    });
  });

  document.querySelectorAll("form[data-subscribe-track]").forEach(function (form) {
    form.addEventListener("submit", function () {
      sendTrack(form.getAttribute("data-subscribe-track"));
    });
  });

  const nativeShare = document.querySelector("[data-native-share]");
  if (nativeShare && navigator.share) {
    nativeShare.hidden = false;
    nativeShare.addEventListener("click", function () {
      sendTrack(nativeShare.getAttribute("data-track"));
      const url = nativeShare.getAttribute("data-share-url") || window.location.href;
      const title = nativeShare.getAttribute("data-share-title") || document.title;
      navigator.share({ title: title, text: nativeShare.getAttribute("data-share-text") || title, url: url }).catch(function () {});
    });
  }
})();
