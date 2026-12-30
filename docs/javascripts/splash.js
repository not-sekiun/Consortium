// The home page's splash: a grid behind the words, and a demo that moves through its tabs.
//
// Everything it shows comes from index.md. There is one tab for each pane, in the same order.
// A pane with a `data-splash-cast` attribute plays that asciinema recording (asciicast v2, any
// size), and its path is relative to the docs root. The other pane is a code block split into
// pieces by two blank lines: each piece is typed out down the window, held briefly to read,
// and then deleted back up before the next piece sweeps down. index.md turns the formatter off
// around it, which would add more blank lines.

(function () {
  // As in asciinema-init.js: the site's base, which stays right across instant navigation.
  const scriptSrc = (document.currentScript && document.currentScript.src) || "";
  const BASE = scriptSrc.replace(/javascripts\/splash\.js.*$/, "") || "/";

  const FRAMES_PER_SECOND = 30;

  // 8x8 Bayer ordered dither matrix normalized to [0, 1]
  const BAYER8 = [
    0, 48, 12, 60, 3, 51, 15, 63,
    32, 16, 44, 28, 35, 19, 47, 31,
    8, 56, 4, 52, 11, 59, 7, 55,
    40, 24, 36, 20, 43, 27, 39, 23,
    2, 50, 14, 62, 1, 49, 13, 61,
    34, 18, 46, 30, 33, 17, 45, 29,
    10, 58, 6, 54, 9, 57, 5, 53,
    42, 26, 38, 22, 41, 25, 37, 21,
  ].map((v) => (v + 0.5) / 64);

  const RAMP = ["·", ":", "-", "+", "*", "0", "1"];
  const DEG = Math.PI / 180;

  // Tuned 3D Aizawa torus-sphere attractor parameters.
  const ATTRACTOR = {
    rotX: 22,
    rotY: 0,
    rotZ: -49,
    posX: 0,
    posY: 0,
    camZ: 6.0,
    scale: 1.32,
    scaleX: 0.97,
    scaleY: 0.73,
    step: 18,
    splat: 1.0,
    solidTh: 6.3,
    asciiTh: 1.7,
    dither: 2.3,
    opacity: 0.42,
    smooth: 0.48,
    tracers: 6,
    tracerSpeed: 110,
    tailLen: 1400,
    pulseSmooth: 0.6,
  };

  // Seconds of the vertical sweep: before it starts, per line when revealing down, pause on
  // each full piece so humans can read it, per line when hiding back up, and the brief gap
  // before the next piece sweeps down.
  const TYPING = {
    start: 0.25,
    revealLine: 0.065,
    hold: 3.0,
    hideLine: 0.04,
    gap: 0.2,
  };

  // Seconds that a recording stays on its last screen before the next demo.
  const CAST_END = 3;

  // Cache the integrated 3D Aizawa trajectory across instant navigations.
  let cachedAizawa = null;
  function getAizawaPoints() {
    if (cachedAizawa) return cachedAizawa;
    const a = 0.95, b = 0.7, cc = 0.6, d = 3.5, e = 0.25, f = 0.1;
    const dt = 0.01;
    const warmup = 600;
    const count = 16000;
    let x = 0.1, y = 0, z = 0;
    const deriv = (px, py, pz) => [
      (pz - b) * px - d * py,
      d * px + (pz - b) * py,
      cc + a * pz - (pz * pz * pz) / 3 - (px * px + py * py) * (1 + e * pz) + f * pz * px * px * px,
    ];
    const step = () => {
      const [k1x, k1y, k1z] = deriv(x, y, z);
      const [k2x, k2y, k2z] = deriv(x + 0.5 * dt * k1x, y + 0.5 * dt * k1y, z + 0.5 * dt * k1z);
      const [k3x, k3y, k3z] = deriv(x + 0.5 * dt * k2x, y + 0.5 * dt * k2y, z + 0.5 * dt * k2z);
      const [k4x, k4y, k4z] = deriv(x + dt * k3x, y + dt * k3y, z + dt * k3z);
      x += (dt / 6) * (k1x + 2 * k2x + 2 * k3x + k4x);
      y += (dt / 6) * (k1y + 2 * k2y + 2 * k3y + k4y);
      z += (dt / 6) * (k1z + 2 * k2z + 2 * k3z + k4z);
    };
    for (let i = 0; i < warmup; i++) step();
    const pts = new Float32Array(count * 3);
    let mx = 0, my = 0, mz = 0;
    for (let i = 0; i < count; i++) {
      step();
      pts[i * 3] = x;
      pts[i * 3 + 1] = y;
      pts[i * 3 + 2] = z;
      mx += x; my += y; mz += z;
    }
    mx /= count; my /= count; mz /= count;
    let maxR = 1e-6;
    for (let i = 0; i < count; i++) {
      pts[i * 3] -= mx;
      pts[i * 3 + 1] -= my;
      pts[i * 3 + 2] -= mz;
      const r = Math.hypot(pts[i * 3], pts[i * 3 + 1], pts[i * 3 + 2]);
      if (r > maxR) maxR = r;
    }
    for (let i = 0; i < pts.length; i++) pts[i] /= maxR;
    cachedAizawa = pts;
    return pts;
  }

  // Returns { advance, stop }, or null if 2D canvas is unavailable.
  function createAttractor(splash) {
    const canvas = splash.querySelector("canvas");
    const ctx = canvas && canvas.getContext("2d", { alpha: false });
    if (!ctx) return null;

    const pts = getAizawaPoints();
    const count = pts.length / 3;
    const projIdxBuf = new Int32Array(count);
    const projDepthBuf = new Float32Array(count);

    let w = 0;
    let h = 0;
    let dpr = 1;
    let dark = true;
    let t = 0;
    let lastDt = 1 / FRAMES_PER_SECOND;
    const pointer = { nx: 0, ny: 0 };
    const parallax = { x: 0, y: 0 };

    let smoothBuf = null;
    let smoothPulse = null;
    let densityBuf = null;
    let pulseBuf = null;
    let smoothCols = 0;
    let smoothRows = 0;
    let glyphAtlasKey = "";
    let glyphAtlas = null;
    let glyphCellPx = 0;

    function readTheme() {
      dark = document.body.getAttribute("data-md-color-scheme") === "slate";
    }

    function colors() {
      return dark
        ? {
            bg: "#050507",
            cellBright: "rgba(244, 244, 242, 0.34)",
            ascii: "rgba(244, 244, 242, 0.42)",
            faint: "rgba(244, 244, 242, 0.08)",
          }
        : {
            bg: "#f5f5f3",
            cellBright: "rgba(13, 13, 15, 0.24)",
            ascii: "rgba(13, 13, 15, 0.34)",
            faint: "rgba(13, 13, 15, 0.06)",
          };
    }

    function getGlyphAtlas(c, step) {
      const key = `${step}|${dark ? 1 : 0}|${dpr}`;
      if (glyphAtlas && glyphAtlasKey === key) return glyphAtlas;
      const nSlots = RAMP.length + 4;
      const cellPx = Math.max(8, Math.round(step * dpr));
      const off = document.createElement("canvas");
      off.width = cellPx * nSlots;
      off.height = cellPx;
      const octx = off.getContext("2d");
      octx.scale(dpr, dpr);
      octx.font = `600 ${Math.max(5, step - 1)}px "JetBrains Mono", monospace`;
      octx.textAlign = "center";
      octx.textBaseline = "middle";
      const half = step * 0.5;
      const box = Math.max(2, step - 2);

      octx.fillStyle = c.ascii;
      for (let i = 0; i < RAMP.length; i++) {
        octx.fillText(RAMP[i], i * step + half, half);
      }
      octx.fillStyle = c.faint;
      octx.fillText("·", RAMP.length * step + half, half);
      octx.fillText(":", (RAMP.length + 1) * step + half, half);
      octx.fillStyle = c.cellBright;
      octx.fillRect((RAMP.length + 2) * step + 1, 1, box, box);
      octx.fillStyle = c.ascii;
      octx.fillRect((RAMP.length + 3) * step + 1, 1, box, box);

      glyphAtlas = off;
      glyphAtlasKey = key;
      glyphCellPx = cellPx;
      return off;
    }

    function resize() {
      const rect = splash.getBoundingClientRect();
      dpr = Math.min(window.devicePixelRatio || 1, 2);
      w = Math.max(1, Math.round(rect.width));
      h = Math.max(1, Math.round(rect.height));
      canvas.width = Math.round(w * dpr);
      canvas.height = Math.round(h * dpr);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    }

    function draw() {
      const c = colors();
      ctx.fillStyle = c.bg;
      ctx.fillRect(0, 0, w, h);

      const step = ATTRACTOR.step;
      const cols = Math.ceil(w / step);
      const rows = Math.ceil(h / step);
      const nCells = cols * rows;

      if (!smoothBuf || !smoothPulse || smoothCols !== cols || smoothRows !== rows) {
        smoothBuf = new Float32Array(nCells);
        smoothPulse = new Float32Array(nCells);
        densityBuf = new Float32Array(nCells);
        pulseBuf = new Float32Array(nCells);
        smoothCols = cols;
        smoothRows = rows;
      } else {
        densityBuf.fill(0);
        pulseBuf.fill(0);
      }
      const density = densityBuf;
      const pulse = pulseBuf;

      const yaw = ATTRACTOR.rotY * DEG + t * 0.14 + parallax.x * 0.09;
      const pitch = ATTRACTOR.rotX * DEG + Math.sin(t * 0.12) * 0.22 + parallax.y * 0.07;
      const roll = ATTRACTOR.rotZ * DEG;
      const cy = Math.cos(yaw), sy = Math.sin(yaw);
      const cp = Math.cos(pitch), sp = Math.sin(pitch);
      const cr = Math.cos(roll), sr = Math.sin(roll);

      const scaleX = w * ATTRACTOR.scaleX * ATTRACTOR.scale;
      const scaleY = h * ATTRACTOR.scaleY * ATTRACTOR.scale;
      const cx = w * (0.5 + ATTRACTOR.posX + parallax.x * 0.014);
      const cyS = h * (0.5 + ATTRACTOR.posY + parallax.y * 0.012);
      const invStep = 1 / step;
      const camZ = ATTRACTOR.camZ;
      const splat = ATTRACTOR.splat;
      const sCenter = 1.35 * splat;
      const sCard = 0.55 * splat;
      const sDiag = 0.22 * splat;
      const maxCol = cols - 1;
      const maxRow = rows - 1;

      for (let i = 0, p3 = 0; i < count; i++, p3 += 3) {
        const px = pts[p3];
        const py = pts[p3 + 1];
        const pz = -pts[p3 + 2];

        const rx = px * cy - py * sy;
        const ry = px * sy + py * cy;
        const y2 = pz * cp - ry * sp;
        const z2 = pz * sp + ry * cp;
        const x3 = rx * cr - y2 * sr;
        const y3 = rx * sr + y2 * cr;

        const denom = camZ - z2 * 0.72;
        const persp = camZ / (denom > 0.45 ? denom : 0.45);
        const gx = ((cx + x3 * scaleX * persp) * invStep) | 0;
        const gy = ((cyS + y3 * scaleY * persp) * invStep) | 0;
        if (gx < 1 || gx >= maxCol || gy < 1 || gy >= maxRow) {
          projIdxBuf[i] = -1;
          continue;
        }

        const zNorm = (z2 + 1) * 0.5;
        const baseDepth = 0.45 + 0.55 * (zNorm < 0 ? 0 : zNorm > 1 ? 1 : zNorm);
        const idx = gy * cols + gx;
        projIdxBuf[i] = idx;
        projDepthBuf[i] = baseDepth;

        density[idx] += baseDepth * sCenter;
        density[idx - 1] += baseDepth * sCard;
        density[idx + 1] += baseDepth * sCard;
        density[idx - cols] += baseDepth * sCard;
        density[idx + cols] += baseDepth * sCard;
        density[idx - cols - 1] += baseDepth * sDiag;
        density[idx - cols + 1] += baseDepth * sDiag;
        density[idx + cols - 1] += baseDepth * sDiag;
        density[idx + cols + 1] += baseDepth * sDiag;
      }

      const nTracers = ATTRACTOR.tracers;
      const tailLen = ATTRACTOR.tailLen;
      const invTail = 1 / tailLen;
      for (let k = 0; k < nTracers; k++) {
        let head = Math.floor(
          (t * ATTRACTOR.tracerSpeed * (0.85 + 0.3 * (k % 3)) + (k * count) / nTracers) % count,
        );
        if (head < 0) head += count;
        for (let dist = 0; dist < tailLen; dist++) {
          let i = head - dist;
          if (i < 0) i += count;
          const idx = projIdxBuf[i];
          if (idx < 0) continue;
          const boost = (1.0 - dist * invTail) * projDepthBuf[i];
          if (boost > pulse[idx]) {
            pulse[idx] = boost;
            if (boost > 0.55) {
              const nb = boost * 0.65;
              if (nb > pulse[idx - 1]) pulse[idx - 1] = nb;
              if (nb > pulse[idx + 1]) pulse[idx + 1] = nb;
              if (nb > pulse[idx - cols]) pulse[idx - cols] = nb;
              if (nb > pulse[idx + cols]) pulse[idx + cols] = nb;
            }
          }
        }
      }

      const dtScale = Math.max(0.25, Math.min(2.5, lastDt * 24));
      const alpha = 1 - Math.pow(1 - ATTRACTOR.smooth, dtScale);
      const pAlpha = 1 - Math.pow(1 - ATTRACTOR.pulseSmooth, dtScale);
      const invAlpha = 1 - alpha;
      const invPAlpha = 1 - pAlpha;
      for (let i = 0; i < nCells; i++) {
        smoothBuf[i] = smoothBuf[i] * invAlpha + density[i] * alpha;
        smoothPulse[i] = smoothPulse[i] * invPAlpha + pulse[i] * pAlpha;
      }

      const rampLen = RAMP.length;
      const maxRamp = rampLen - 1;
      const atlas = getGlyphAtlas(c, step);
      const cpx = glyphCellPx;
      const solidTh = ATTRACTOR.solidTh;
      const asciiTh = ATTRACTOR.asciiTh;
      const ditherGain = ATTRACTOR.dither;
      const slotDot = rampLen;
      const slotColon = rampLen + 1;
      const slotBright = rampLen + 2;
      const slotAsciiBox = rampLen + 3;

      ctx.save();
      ctx.globalAlpha = ATTRACTOR.opacity;
      for (let r = 0; r < rows; r++) {
        const rowOff = r * cols;
        const py = r * step;
        const bRow = (r & 7) << 3;
        for (let col = 0; col < cols; col++) {
          const idx = rowOff + col;
          const d = smoothBuf[idx];
          const p = smoothPulse[idx];
          if (d <= 0.14 && p <= 0.05) continue;

          let slot = -1;
          if (p > 0.42 || d > solidTh) {
            slot = p > 0.55 ? slotAsciiBox : slotBright;
          } else if (d > asciiTh || p > 0.12) {
            const ri = (d * 1.4 + p * 5) | 0;
            slot = ri > maxRamp ? maxRamp : ri;
          } else if (d * ditherGain > BAYER8[bRow + (col & 7)]) {
            slot = d > 0.45 ? slotColon : slotDot;
          }
          if (slot >= 0) {
            ctx.drawImage(atlas, slot * cpx, 0, cpx, cpx, col * step, py, step, step);
          }
        }
      }
      ctx.restore();
    }

    function onMove(event) {
      const rect = splash.getBoundingClientRect();
      pointer.nx = ((event.clientX - rect.left) / Math.max(1, w) - 0.5) * 2;
      pointer.ny = ((event.clientY - rect.top) / Math.max(1, h) - 0.5) * 2;
    }
    function onLeave() {
      pointer.nx = 0;
      pointer.ny = 0;
    }
    splash.addEventListener("pointermove", onMove);
    splash.addEventListener("pointerleave", onLeave);

    readTheme();
    resize();
    // Prime smooth buffers so the very first frame (including reduced-motion) renders at full richness.
    for (let i = 0; i < 4; i++) draw();

    const resized = new ResizeObserver(() => {
      resize();
      draw();
    });
    resized.observe(splash);
    const recolored = new MutationObserver(() => {
      readTheme();
      draw();
    });
    recolored.observe(document.body, {
      attributes: true,
      attributeFilter: ["data-md-color-scheme"],
    });

    return {
      advance(seconds) {
        lastDt = seconds;
        t += seconds;
        const ease = 1 - Math.exp(-seconds * 5.5);
        parallax.x += (pointer.nx - parallax.x) * ease;
        parallax.y += (pointer.ny - parallax.y) * ease;
        draw();
      },
      stop() {
        splash.removeEventListener("pointermove", onMove);
        splash.removeEventListener("pointerleave", onLeave);
        resized.disconnect();
        recolored.disconnect();
      },
    };
  }

  // Splits a highlighted code block into pieces (separated by two blank lines) and wraps each
  // line in a span timed to type down, pause for reading, and delete back up.
  function prepareTyping(code) {
    const lines = [[]];
    const texts = document.createTreeWalker(code, NodeFilter.SHOW_TEXT);
    while (texts.nextNode()) {
      const { data, parentElement } = texts.currentNode;
      const kind = parentElement === code ? "" : parentElement.className;
      data.split("\n").forEach((text, i) => {
        if (i) lines.push([]);
        if (text) lines.at(-1).push([kind, text]);
      });
    }
    while (lines.length && !lines.at(-1).length) lines.pop();

    const pieces = [[]];
    for (let i = 0; i < lines.length; i++) {
      const parts = lines[i];
      if (!parts.length && lines[i + 1] && !lines[i + 1].length) {
        if (pieces.at(-1).length) pieces.push([]);
        while (lines[i + 1] && !lines[i + 1].length) i++;
        continue;
      }
      pieces.at(-1).push(parts);
    }
    while (pieces.length && !pieces.at(-1).length) pieces.pop();

    let at = TYPING.start;
    const pieceNodes = pieces.map((pieceLines, pieceIndex) => {
      const pieceEl = document.createElement("span");
      pieceEl.className = "splash__piece";
      const pieceStart = at;

      const lineRecords = pieceLines.map((parts) => {
        const stepIn = TYPING.revealLine;

        const line = document.createElement("span");
        line.className = "splash__line";
        line.style.setProperty("--at", `${at}s`);
        for (const [kind, part] of parts) {
          const token = document.createElement("span");
          token.className = kind;
          token.textContent = part;
          line.append(token);
        }
        line.append("\n");
        at += stepIn;
        return { line };
      });

      // Blinking cursor sits directly below the last revealed line, moving down as lines open
      // and back up as lines collapse.
      const cursor = document.createElement("span");
      cursor.className = "splash__cursor";
      cursor.setAttribute("aria-hidden", "true");
      cursor.style.setProperty("--cursor-at", `${pieceStart}s`);

      // Pause on the fully revealed piece so humans can read it.
      at += TYPING.hold;

      // Sweep lines back up from the last line to the first.
      for (let j = lineRecords.length - 1; j >= 0; j--) {
        const { line } = lineRecords[j];
        const stepOut = TYPING.hideLine;
        line.style.setProperty("--del-end", `${at + stepOut}s`);
        if (pieceIndex === pieces.length - 1 && j === 0) {
          line.dataset.splashEnd = "true";
        }
        at += stepOut;
      }
      cursor.style.setProperty("--cursor-end", `${at}s`);

      at += TYPING.gap;
      pieceEl.append(...lineRecords.map((r) => r.line), cursor);
      return pieceEl;
    });

    const fill = document.createElement("span");
    fill.className = "splash__nvim-fill";
    fill.setAttribute("aria-hidden", "true");
    for (let i = 0; i < 30; i++) {
      const tilde = document.createElement("span");
      tilde.className = "splash__nvim-tilde";
      tilde.textContent = "~";
      fill.append(tilde);
    }
    code.replaceChildren(...pieceNodes, fill);

    const codePane = code.closest(".splash__code");
    if (codePane && !codePane.querySelector(".splash__nvim-main")) {
      const main = document.createElement("div");
      main.className = "splash__nvim-main";

      const tree = document.createElement("div");
      tree.className = "splash__nvim-tree";
      tree.setAttribute("aria-hidden", "true");
      tree.innerHTML = [
        '<span class="nt-head">" Press ? for help</span>',
        '<span class="nt-dir">▾ framework/</span>',
        '<span class="nt-dir">  ▾ agents/</span>',
        '<span class="nt-file">    base_capability.py</span>',
        '<span class="nt-file">    base_generator.py</span>',
        '<span class="nt-file">    base_handler.py</span>',
        '<span class="nt-dir">  ▾ event_hooks/</span>',
        '<span class="nt-file">    base_event_hook.py</span>',
        '<span class="nt-file">    event_types.py</span>',
        '<span class="nt-dir">  ▾ listeners/</span>',
        '<span class="nt-file">    base_listener.py</span>',
        '<span class="nt-dir">  ▾ options/</span>',
        '<span class="nt-file">    single_value.py</span>',
        '<span class="nt-file">    choice_value.py</span>',
        '<span class="nt-dir">  ▾ plugins/</span>',
        '<span class="nt-file">    base_plugin.py</span>',
        '<span class="nt-dir">▾ extensions/</span>',
        '<span class="nt-dir">  ▸ listeners/</span>',
        '<span class="nt-dir">  ▸ agents/</span>',
        '<span class="nt-dir">  ▸ plugins/</span>',
        '<span class="nt-active">  extension.py</span>',
        '<span class="nt-head">~</span>',
        '<span class="nt-head">~</span>',
        '<span class="nt-head">~</span>',
        '<span class="nt-head">~</span>',
        '<span class="nt-head">~</span>',
        '<span class="nt-head">~</span>',
      ].join("\n");

      const highlight = codePane.querySelector(".highlight") || code.parentElement;
      main.append(tree, highlight);
      codePane.append(main);
    }

    if (codePane && !codePane.querySelector(".splash__nvim-foot")) {
      const foot = document.createElement("div");
      foot.className = "splash__nvim-foot";
      foot.setAttribute("aria-hidden", "true");
      foot.innerHTML =
        '<div class="splash__nvim-status">' +
        "<span>NERD_tree_1 │ consortium/extensions/extension.py [+]</span>" +
        "<span>python · utf-8 · All</span>" +
        "</div>" +
        '<div class="splash__nvim-cmd">-- INSERT --</div>';
      codePane.append(foot);
    }
  }

  // Returns { play, pause, stop }.
  function createDemo(splash, isPlaying) {
    const demo = splash.querySelector(".splash__demo");
    const track = demo.querySelector(".splash__track");
    const panes = [...track.children];
    const bar = splash.querySelector(".splash__tabs");
    const tabs = [...bar.children];
    const castOf = (pane) => pane.dataset.splashCast;
    const font = getComputedStyle(document.body).getPropertyValue("--md-code-font-family");
    let current = 0;
    let player = null;
    let ending = null; // the timer of a recording that is on its last screen

    function markTab() {
      bar.style.setProperty("--from", `${tabs[current].offsetLeft}px`);
      bar.style.setProperty("--width", `${tabs[current].offsetWidth}px`);
    }

    function playCast(pane) {
      // Its own element, as the player before it empties the one it was in when it is disposed.
      const holder = document.createElement("div");
      pane.replaceChildren(holder);
      const created = AsciinemaPlayer.create(BASE + castOf(pane), holder, {
        theme: "splash",
        controls: false,
        autoPlay: isPlaying(),
        preload: true,
        poster: "npt:600", // the finished screen, for when it is paused
        fit: "both",
        terminalLineHeight: 1.12,
        terminalFontFamily: font,
      });
      created.addEventListener("ended", () => {
        if (created === player) holdLastScreen();
      });
      player = created;
    }

    function holdLastScreen() {
      ending = setTimeout(showNext, CAST_END * 1000);
    }

    function show(index) {
      current = index;
      track.style.setProperty("--pane", index);
      markTab();
      tabs.forEach((tab, i) => {
        tab.setAttribute("aria-selected", i === index);
        tab.tabIndex = i === index ? 0 : -1;
      });
      demo.setAttribute("aria-labelledby", tabs[index].id);
      panes.forEach((pane, i) => {
        pane.inert = i !== index || Boolean(castOf(pane));
        pane.classList.remove("is-typing");
      });
      // The recording that is left stays on its screen while it slides away.
      const left = player;
      player = null;
      clearTimeout(ending);
      ending = null;
      left?.pause();
      setTimeout(() => left?.dispose(), 600);

      if (castOf(panes[index])) {
        playCast(panes[index]);
      } else if (isPlaying()) {
        panes[index].offsetWidth; // makes the browser start the typing over
        panes[index].classList.add("is-typing");
      }
    }

    function showNext() {
      show((current + 1) % panes.length);
    }

    prepareTyping(demo.querySelector(".splash__code code"));
    track.addEventListener("animationend", (event) => {
      if (event.animationName === "splash-close" && event.target.dataset.splashEnd === "true") {
        showNext();
      }
    });
    tabs.forEach((tab, i) => {
      tab.addEventListener("click", () => show(i));
      tab.addEventListener("keydown", (event) => {
        const step = { ArrowRight: 1, ArrowLeft: -1 }[event.key];
        if (!step) return;
        const to = (i + step + tabs.length) % tabs.length;
        tabs[to].focus();
        show(to);
      });
    });
    const resized = new ResizeObserver(markTab);
    resized.observe(bar);
    show(0);

    return {
      play() {
        demo.classList.remove("is-paused");
        if (ending) holdLastScreen();
        else if (castOf(panes[current])) player.play();
        else if (!panes[current].classList.contains("is-typing")) show(current);
      },
      pause() {
        demo.classList.add("is-paused");
        clearTimeout(ending);
        player?.pause();
      },
      stop() {
        resized.disconnect();
        clearTimeout(ending);
        player?.dispose();
      },
    };
  }

  let unmount = null;

  function mount() {
    unmount?.();
    unmount = null;
    const splash = document.querySelector(".splash");
    if (!splash) return;

    const button = splash.querySelector(".splash__pause");
    const allowMotion = !matchMedia("(prefers-reduced-motion: reduce)").matches;
    let demoPlaying = allowMotion;
    let visible = true;
    let last = 0;
    let frame = 0;

    const bg = createAttractor(splash);
    const demo = createDemo(splash, () => demoPlaying);

    function label() {
      button.setAttribute("aria-label", demoPlaying ? "Pause demo" : "Play demo");
      const icon = demoPlaying ? "M9 5v14M15 5v14" : "M8 5l11 7-11 7z";
      button.querySelector("path").setAttribute("d", icon);
    }
    button.addEventListener("click", () => {
      demoPlaying = !demoPlaying;
      label();
      if (demoPlaying) demo.play();
      else demo.pause();
    });
    label();

    const seen = new IntersectionObserver((entries) => {
      visible = entries.at(-1).isIntersecting;
    });
    seen.observe(splash);

    function tick(now) {
      frame = requestAnimationFrame(tick);
      if (now - last < 1000 / FRAMES_PER_SECOND - 2) return;
      const seconds = Math.min(0.1, (now - last) / 1000);
      last = now;
      if (allowMotion && visible) bg.advance(seconds);
    }
    if (bg) frame = requestAnimationFrame(tick);

    unmount = () => {
      cancelAnimationFrame(frame);
      seen.disconnect();
      demo.stop();
      bg?.stop();
    };
  }

  // Zensical's document$ emits on the first load and after every instant navigation. The player
  // measures the font when it is created, so the font has to be there by then.
  window.document$.subscribe(() => {
    const font = getComputedStyle(document.body).getPropertyValue("--md-code-font-family");
    document.fonts.load(`1em ${font}`).finally(mount);
  });
})();
