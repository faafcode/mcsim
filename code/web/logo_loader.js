"use strict";
// McSim Lab: the logo is the progress display while passes are computed.
//   1. The pixel UFO flies along its orbit and disappears behind the planet.
//   2. Both orbits break up into fine, glowing beams that run along the orbit lines (the two orbits in opposite
//      directions), faster and faster up to 100 %.
//   3. At 100 % the logo glows up briefly and the beams close into lines again. The UFO stays away (until the page
//      is loaded again); logoLoader.ufoReturn() brings it back out from behind the planet to its place (kept for a
//      later idea of when it should come back).
// The logo SVG (same file as before) is put inline once so that its parts can move. Used by app.js:
// logoLoader.progress(percent), logoLoader.done() (with the glow), logoLoader.stop() (error: without the glow).
const logoLoader = (() => {
  const img = document.querySelector("#panel h1 .logo");
  // Geometry of the logo (inside its scaled group): left orbit, planet, UFO at rest
  const ORBIT = { cx: 76, cy: 104, rx: 30, ry: 66, rot: (-14 * Math.PI) / 180 };
  const PLANET = { x: 100, y: 80, r: 17 };
  const UFO_SCALE = 0.825;
  const PERIOD = 17, BEAM = 4.5;       // beams: 4.5 long, every 17 units (fine lines with wide gaps)
  const FLY_MS = 750, SPLIT_MS = 450, CLOSE_MS = 450;
  const MIN_RUN_MS = 900;   // beams show at least this long, even when the result comes at once (fast server, buffered stream)
  let svg = null, orbits = [], ufo = null, planet = null, ufoFront = null;
  let state = "idle", pct = 0, offset = 0, t0 = 0, tLast = 0, raf = 0;
  let th0 = 0, thHide = 0, rotOff = 0, ufoAway = false, pendingDone = false;

  const pos = (t) => {
    const x = ORBIT.rx * Math.cos(t), y = ORBIT.ry * Math.sin(t), c = Math.cos(ORBIT.rot), s = Math.sin(ORBIT.rot);
    return [ORBIT.cx + x * c - y * s, ORBIT.cy + x * s + y * c];
  };
  const tangent = (t) => {
    const [x1, y1] = pos(t - 1e-3), [x2, y2] = pos(t + 1e-3);
    return (Math.atan2(y2 - y1, x2 - x1) * 180) / Math.PI;
  };
  const behind = (t) => Math.hypot(pos(t)[0] - PLANET.x, pos(t)[1] - PLANET.y) < PLANET.r;

  fetch(img.src).then((r) => r.text()).then((text) => {
    const doc = new DOMParser().parseFromString(text, "image/svg+xml");
    const root = doc.documentElement;
    if (root.nodeName !== "svg") return;
    root.removeAttribute("width");
    root.removeAttribute("height");
    root.setAttribute("class", img.className);
    root.setAttribute("role", "img");
    root.setAttribute("aria-label", img.alt);
    root.querySelector("filter")?.setAttribute("id", "logo-glow-f");               // unique id in the page
    root.querySelectorAll('[filter="url(#wg)"]').forEach((g) => g.setAttribute("filter", "url(#logo-glow-f)"));
    img.replaceWith(document.importNode(root, true));
    svg = document.querySelector("#panel h1 svg.logo");
    orbits = [...svg.querySelectorAll('g[stroke="#41ff86"] ellipse')];
    planet = svg.querySelector("image");
    ufo = svg.querySelector('g[shape-rendering="crispEdges"]');
    if (ufo) {
      ufoFront = ufo.nextSibling;                 // its place in front of the planet
      const m = /translate\(([-\d.]+) ([-\d.]+)\) rotate\(([-\d.]+)\)/.exec(ufo.getAttribute("transform") || "");
      const [ux, uy, ur] = m ? m.slice(1).map(Number) : [49.2, 49, 30.3];
      // Where on the orbit the UFO rests, and which way round is the shorter way behind the planet
      let best = [1e9, 0];
      for (let t = 0; t < 2 * Math.PI; t += 0.005) {
        const d = Math.hypot(pos(t)[0] - ux, pos(t)[1] - uy);
        if (d < best[0]) best = [d, t];
      }
      th0 = best[1];
      const find = (dir) => { for (let k = 1; k < 1300; k++) if (behind(th0 + dir * k * 0.005)) return th0 + dir * k * 0.005; return null; };
      const a = find(1), b = find(-1);
      thHide = a !== null && (b === null || a - th0 <= th0 - b) ? a + 0.25 : (b ?? th0) - 0.25;   // a bit further in
      rotOff = ur - tangent(th0);
    }
    if (state !== "idle") loop();
  }).catch(() => {});                  // stays the plain picture

  function placeUfo(t, hidden) {
    if (!ufo) return;
    const [x, y] = pos(t);
    ufo.setAttribute("transform", `translate(${x.toFixed(2)} ${y.toFixed(2)}) rotate(${(tangent(t) + rotOff).toFixed(1)}) scale(${UFO_SCALE})`);
    // behind the planet: put it before the planet in the drawing order (and let it fade there)
    if (hidden && ufo.nextSibling !== planet) planet.before(ufo);
    if (!hidden && ufo.nextSibling !== ufoFront) ufoFront ? ufoFront.before(ufo) : ufo.parentNode.append(ufo);
  }
  const ease = (k) => (k < 0.5 ? 2 * k * k : 1 - Math.pow(-2 * k + 2, 2) / 2);

  function setBeams(k) {               // k = 0: solid line, 1: fine beams
    svg?.classList.toggle("beams", k > 0);
    for (const [i, e] of orbits.entries()) {
      if (k <= 0) {
        for (const a of ["stroke-dasharray", "stroke-dashoffset", "stroke-width", "stroke-linecap"]) e.removeAttribute(a);
        continue;
      }
      const gap = (PERIOD - BEAM) * k;
      e.setAttribute("stroke-linecap", "round");
      e.setAttribute("stroke-width", (2.8 - 1.5 * k).toFixed(2));                // thinner beams
      e.setAttribute("stroke-dasharray", `${(PERIOD - gap).toFixed(2)} ${gap.toFixed(2)}`);
      e.setAttribute("stroke-dashoffset", (i ? -offset : offset).toFixed(2));      // opposite directions
    }
  }

  function frame(now) {
    raf = 0;
    const dt = Math.min(0.1, (now - (tLast || now)) / 1000);
    tLast = now;
    const age = now - t0;
    offset = (offset - (14 + 160 * Math.pow(pct / 100, 1.6)) * dt) % 1e6;         // units per second, faster to 100 %
    if (state === "fly") {             // 1. UFO along the orbit behind the planet
      const k = Math.min(1, age / FLY_MS);
      const t = th0 + (thHide - th0) * ease(k);
      placeUfo(t, behind(t));
      if (ufo) ufo.style.opacity = k > 0.85 ? String(1 - (k - 0.85) / 0.15) : "";
      if (k >= 1) { state = "run"; t0 = now; ufoAway = true; if (ufo) ufo.style.visibility = "hidden"; }
    } else if (state === "run") {      // 2. beams
      setBeams(Math.min(1, age / SPLIT_MS));
      if (pendingDone && age >= SPLIT_MS + MIN_RUN_MS) startClose(now);   // done() came early: play the rest first
    } else if (state === "close") {    // 3a. glow, beams close
      const k = Math.min(1, age / CLOSE_MS);
      setBeams(1 - k);
      if (k >= 1) return finish();
    } else if (state === "back") {     // 3b. UFO comes back out
      const k = Math.min(1, age / FLY_MS);
      const t = thHide + (th0 - thHide) * ease(k);
      placeUfo(t, behind(t));
      if (ufo) ufo.style.opacity = k < 0.15 ? String(k / 0.15) : "";
      if (k >= 1) { ufoAway = false; return finish(); }
    }
    raf = requestAnimationFrame(frame);
  }
  function startClose(now) {
    pendingDone = false;
    state = "close";
    t0 = now;
    svg?.classList.remove("glow");
    void svg?.getBoundingClientRect();                                         // restart the glow animation
    svg?.classList.add("glow");
  }
  function loop() { if (!raf && svg) raf = requestAnimationFrame(frame); }
  function finish() {
    state = "idle";
    setBeams(0);
    if (!ufoAway) { placeUfo(th0, false); if (ufo) ufo.style.opacity = ""; }
    if (raf) cancelAnimationFrame(raf), (raf = 0);
  }

  return {
    progress(p) {
      pct = Math.max(0, Math.min(100, p));
      if (pct < 100) pendingDone = false;                                        // a new request
      if (state === "idle" || state === "back") { state = ufo && !ufoAway ? "fly" : "run"; t0 = performance.now(); tLast = 0; }
      else if (state === "close") { state = "run"; t0 = performance.now() - SPLIT_MS; }   // a new request right away
      loop();
    },
    done() {
      if (state === "idle" || state === "close" || state === "back") return;
      pct = 100;
      // The UFO flight and the beams always play to the end, the glow follows (also when the result comes at once)
      if (state === "run" && performance.now() - t0 >= SPLIT_MS + MIN_RUN_MS) startClose(performance.now());
      else pendingDone = true;
      loop();
    },
    /** Draft for later: the UFO comes back out from behind the planet and flies to its place. */
    ufoReturn() {
      if (!ufo || !ufoAway || state !== "idle") return;
      ufo.style.visibility = "";
      ufo.style.opacity = "0";
      state = "back";
      t0 = performance.now();
      tLast = 0;
      loop();
    },
    stop() {
      pendingDone = false;
      if (state === "idle" || state === "close" || state === "back") return;
      state = "close";
      t0 = performance.now();
      loop();
    },
  };
})();
