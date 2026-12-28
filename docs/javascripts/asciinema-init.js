// Auto-initialize asciinema players.
//
// Any element on a page that carries a `data-asciinema-cast` attribute is
// turned into an asciinema player, so individual docs pages never need an
// inline <script>. A page only writes a single element, for example:
//
//   <div
//     data-asciinema-cast="demos/disconnected_interpreter_demo.cast"
//   ></div>
//
// Options map to asciinema-player create() options via data-* attributes:
//   data-cols, data-rows, data-theme, data-autoplay, data-loop, data-speed,
//   data-idle-time-limit, data-poster.

(function () {
  // Capture the site base once, from this script's own absolute URL. Doing it
  // at load time (when document.currentScript is available) keeps it correct
  // across instant navigations, where the script tag itself may not persist.
  var scriptSrc = (document.currentScript && document.currentScript.src) || "";
  var BASE = scriptSrc.replace(/javascripts\/asciinema-init\.js.*$/, "") || "/";

  function buildOptions(el, font) {
    var d = el.dataset;
    var opts = {
      cols: Number(d.cols) || 100,
      rows: Number(d.rows) || 30,
      theme: d.theme || "gruvbox-black",
      terminalFontFamily: font,
      // Low enough for the lines of a table to meet.
      terminalLineHeight: 1.12,
    };
    // Only forward optional settings when the author actually set them.
    if (d.loop) opts.loop = d.loop === "true";
    if (d.speed) opts.speed = Number(d.speed);
    if (d.idleTimeLimit) opts.idleTimeLimit = Number(d.idleTimeLimit);
    if (d.poster) opts.poster = d.poster;
    return opts;
  }

  // Play once half of the recording is on the screen. The player's own autoPlay starts with the
  // page, so one further down would be over before a reader gets to it.
  function playWhenVisible(el, player) {
    new IntersectionObserver(function (entries, observer) {
      if (entries[entries.length - 1].isIntersecting) {
        observer.disconnect();
        player.play();
      }
    }, { threshold: 0.5 }).observe(el);
  }

  function createPlayers() {
    if (typeof AsciinemaPlayer === "undefined") {
      return;
    }
    var font = getComputedStyle(document.body).getPropertyValue("--md-code-font-family");
    var targets = document.querySelectorAll("[data-asciinema-cast]");
    targets.forEach(function (el) {
      // Guard against double-initialization (document$ can emit more than
      // once for the same, still-mounted element).
      if (el.dataset.asciinemaReady) {
        return;
      }
      el.dataset.asciinemaReady = "true";
      // The player measures the font when it is created, so the font has to be there by then.
      document.fonts.load("1em " + font).finally(function () {
        var player = AsciinemaPlayer.create(
          BASE + el.dataset.asciinemaCast, el, buildOptions(el, font)
        );
        if (el.dataset.autoplay !== "false") playWhenVisible(el, player);
      });
    });
  }

  // Prefer Zensical's document$ observable: it emits on the initial load AND
  // after every instant navigation (navigation.instant), so players are
  // created on soft page swaps too. Fall back to DOMContentLoaded when the
  // observable is not present (instant navigation disabled or bundle absent).
  if (window.document$ && typeof window.document$.subscribe === "function") {
    window.document$.subscribe(createPlayers);
  } else if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", createPlayers);
  } else {
    createPlayers();
  }
})();
