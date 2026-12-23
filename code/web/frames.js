// McSim Lab: coordinate frames at the bottom right ("axis triad" like in CAD programs).
//   * Base: ECI (TEME, as the ECI axes on the globe and the orbit view), always shown, red/green/blue = X/Y/Z.
//   * Optional overlays, each in one colour and remembered in this browser:
//       ECEF      Earth-fixed: turns against ECI about Z by the Earth rotation angle θ (sidereal time)
//       ENU       east-north-up at the site (the observer's horizon frame)
//       Observer  the figure's own frame: forward (its viewing direction), left, up
//       RSW       orbit frame of the selected satellite: radial, along-track, orbit normal (= LVLH with other signs)
//   * By default only the orientation: all frames share one origin, seen from the current camera direction.
//     "Position" adds the translation: origins at their true place (Earth centre, site, satellite), to scale.
//   * The view follows the main camera. Drag the triad to turn it on its own (turntable about ECI Z, like the
//     globe), mouse wheel zooms; double-click or "Camera" follows the main camera again.
//   * Below the triad each overlay is referenced to ECI with the angles that turn ECI into it.
// Uses the globals of app.js (viewer, station, selectedSat, form) and observer.js (observer).
"use strict";

{
  const C3 = Cesium.Cartesian3, M3 = Cesium.Matrix3, CM = Cesium.Math;
  const RE = Cesium.Ellipsoid.WGS84.maximumRadius;
  const box = document.getElementById("frames");
  const cv = document.getElementById("frames-cv");
  const ctx = cv.getContext("2d");
  const refEl = document.getElementById("frames-ref");
  const skyBox = document.getElementById("skyplot");
  const SIZE = 200;                                   // CSS pixels of the canvas

  const FRAMES = {
    ecef: { color: "#ffb347", labels: ["Xf", "Yf", "Zf"] },
    enu:  { color: "#4dd8ff", labels: ["E", "N", "U"] },
    obs:  { color: "#f2f2f2", labels: ["F", "L", "U"] },
    rsw:  { color: "#ff7ad9", labels: ["R", "S", "W"] },
  };
  const ECI = { colors: ["#ff6b6b", "#6bff8f", "#6bb5ff"], labels: ["X♈", "Y", "Z"] };

  // --- switches, remembered in this browser
  const opt = (id, key, def) => {
    const b = document.getElementById(id);
    const v = localStorage.getItem(key);
    b.checked = v === null ? def : v === "1";
    b.addEventListener("change", () => localStorage.setItem(key, b.checked ? "1" : "0"));
    return b;
  };
  const on = {
    ecef: opt("fr-ecef", "frEcef", false), enu: opt("fr-enu", "frEnu", false),
    obs: opt("fr-obs", "frObs", false), rsw: opt("fr-rsw", "frRsw", false),
  };
  const posBox = opt("fr-pos", "frPos", false);
  const head = document.getElementById("frames-head");
  const setOpen = (o) => { box.classList.toggle("collapsed", !o); localStorage.setItem("framesOpen", o ? "1" : "0"); };
  setOpen(localStorage.getItem("framesOpen") !== "0");
  head.addEventListener("click", () => setOpen(box.classList.contains("collapsed")));

  // Sharp lines on HiDPI screens
  const dpr = window.devicePixelRatio || 1;
  cv.width = cv.height = Math.round(SIZE * dpr);
  cv.style.width = cv.style.height = `${SIZE}px`;
  ctx.scale(dpr, dpr);

  const col = (m, i) => M3.getColumn(m, i, new C3());
  const deg = (r) => ((CM.toDegrees(r) % 360) + 360) % 360;
  const mT = new M3(), mInv = new M3();

  /** Site position (Earth-fixed, m): the ground station, otherwise the lat/lon of the form. */
  function sitePos(t) {
    const st = station?.position?.getValue(t);
    if (st) return st;
    const lat = parseFloat(form.lat.value), lon = parseFloat(form.lon.value);
    if (!Number.isFinite(lat) || !Number.isFinite(lon)) return null;
    return C3.fromDegrees(lon, lat, parseFloat(form.alt?.value) || 0);
  }

  /** All frames at time t as { axes: [3 unit vectors, Earth-fixed], origin: Earth-fixed (m), ref: text }. */
  function frames(t) {
    const out = {};
    Cesium.Transforms.computeTemeToPseudoFixedMatrix(t, mT);
    M3.transpose(mT, mInv);                           // rotation: transpose = inverse (Earth-fixed → TEME)
    const ex = col(mT, 0);
    const theta = Math.atan2(-ex.y, ex.x);            // ECI X seen from Earth-fixed: (cos θ, −sin θ, 0)
    out.eci = { axes: [ex, col(mT, 1), col(mT, 2)], origin: C3.ZERO };
    out.ecef = { axes: [C3.UNIT_X, C3.UNIT_Y, C3.UNIT_Z], origin: C3.ZERO,
      ref: `θ ${deg(theta).toFixed(1)}° about Z (Earth rotation)` };

    const site = sitePos(t);
    if (site) {
      const enu = Cesium.Transforms.eastNorthUpToFixedFrame(site);
      const E = C3.normalize(Cesium.Matrix4.multiplyByPointAsVector(enu, C3.UNIT_X, new C3()), new C3());
      const N = C3.normalize(Cesium.Matrix4.multiplyByPointAsVector(enu, C3.UNIT_Y, new C3()), new C3());
      const U = C3.normalize(Cesium.Matrix4.multiplyByPointAsVector(enu, C3.UNIT_Z, new C3()), new C3());
      const g = Cesium.Cartographic.fromCartesian(site);
      const lst = deg(theta + g.longitude);
      out.enu = { axes: [E, N, U], origin: site,
        ref: `φ ${CM.toDegrees(g.latitude).toFixed(2)}° · λ ${CM.toDegrees(g.longitude).toFixed(2)}° · LST ${lst.toFixed(1)}° (${(lst / 15).toFixed(2)} h)` };
      if (observer) {
        // Heading ψ from north, clockwise: forward = N cos ψ + E sin ψ, left = U × forward
        const h = CM.toRadians(observer.heading);
        const F = C3.add(C3.multiplyByScalar(N, Math.cos(h), new C3()), C3.multiplyByScalar(E, Math.sin(h), new C3()), new C3());
        const L = C3.cross(U, F, new C3());
        out.obs = { axes: [F, L, U], origin: site,
          ref: `ψ ${Math.round(observer.heading)}° from N (${dirName(observer.heading)}), about U of ENU` };
      }
    }

    // RSW from position and velocity in TEME (velocity by a 1 s difference of the Earth-fixed samples)
    const t2 = Cesium.JulianDate.addSeconds(t, 1, new Cesium.JulianDate());
    const p1 = selectedSat?.position?.getValue(t), p2 = selectedSat?.position?.getValue(t2);
    if (p1 && p2) {
      const m2 = Cesium.Transforms.computeTemeToPseudoFixedMatrix(t2, new M3());
      const r = M3.multiplyByVector(mInv, p1, new C3());
      const r2 = M3.multiplyByVector(M3.transpose(m2, m2), p2, new C3());
      const v = C3.subtract(r2, r, new C3());
      const R = C3.normalize(r, new C3());
      const W = C3.normalize(C3.cross(r, v, new C3()), new C3());
      const S = C3.cross(W, R, new C3());
      // ECI → RSW = Rz(Ω) · Rx(i) · Rz(u): ascending node Ω, inclination i, argument of latitude u
      const inc = Math.acos(CM.clamp(W.z, -1, 1));
      const raan = Math.atan2(W.x, -W.y);
      const u = Math.atan2(R.z, S.z);
      const toFixed = (a) => M3.multiplyByVector(mT, a, new C3());
      out.rsw = { axes: [toFixed(R), toFixed(S), toFixed(W)], origin: p1,
        ref: `Ω ${deg(raan).toFixed(1)}° · i ${CM.toDegrees(inc).toFixed(1)}° · u ${deg(u).toFixed(1)}°` };
    }
    return out;
  }

  // --- view: the main camera, or an own turntable view about ECI Z (yaw, pitch of the eye, in ECI)
  const cam = viewer.camera;
  let free = null, zoom = 1;                          // free = { yaw, pitch } (radians) while dragged on its own
  const view = { right: cam.rightWC, up: cam.upWC, dir: cam.directionWC };
  const followBtn = document.getElementById("fr-follow");
  function setFree(v) {
    free = v;
    if (!v) zoom = 1;
    followBtn.hidden = !v && zoom === 1;
    box.classList.toggle("free", !!v);
  }
  /** View vectors (Earth-fixed) for this frame: mT turns TEME into Earth-fixed. */
  function updateView() {
    if (!free) { view.right = cam.rightWC; view.up = cam.upWC; view.dir = cam.directionWC; return; }
    const cp = Math.cos(free.pitch);
    const eye = new C3(cp * Math.cos(free.yaw), cp * Math.sin(free.yaw), Math.sin(free.pitch));
    const dir = C3.negate(eye, new C3());
    const right = C3.normalize(C3.cross(dir, C3.UNIT_Z, new C3()), new C3());
    const up = C3.cross(right, dir, new C3());
    view.right = M3.multiplyByVector(mT, right, new C3());
    view.up = M3.multiplyByVector(mT, up, new C3());
    view.dir = M3.multiplyByVector(mT, dir, new C3());
  }
  /** Start the own view from the current camera direction (in ECI). */
  function freeFromCamera() {
    const d = M3.multiplyByVector(mInv, cam.directionWC, new C3());
    return { yaw: Math.atan2(-d.y, -d.x), pitch: Math.asin(CM.clamp(-d.z, -1, 1)) };
  }
  const PMAX = CM.toRadians(89);
  let drag = null;
  cv.addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    drag = { x: e.clientX, y: e.clientY };
    cv.setPointerCapture(e.pointerId);
    e.preventDefault();
  });
  cv.addEventListener("pointermove", (e) => {
    if (!drag) return;
    const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
    if (!free) { if (Math.hypot(dx, dy) < 3) return; setFree(freeFromCamera()); }
    drag = { x: e.clientX, y: e.clientY };
    free.yaw -= dx * 0.012;                            // drag right: the triad turns right, like the globe
    free.pitch = CM.clamp(free.pitch + dy * 0.012, -PMAX, PMAX);
  });
  const endDrag = () => { drag = null; };
  cv.addEventListener("pointerup", endDrag);
  cv.addEventListener("pointercancel", endDrag);
  cv.addEventListener("wheel", (e) => {
    e.preventDefault();
    // Zoom only: the view keeps following the main camera (before, a wheel step over the box detached it unnoticed)
    zoom = CM.clamp(zoom * Math.exp(-e.deltaY * 0.0015), 0.3, 6);
    followBtn.hidden = !free && zoom === 1;
  }, { passive: false });
  cv.addEventListener("dblclick", () => setFree(null));
  followBtn.addEventListener("click", () => setFree(null));

  // --- drawing: project with the view's right/up vectors (world = Earth-fixed in the 3D view)
  function project(v) {
    return { x: C3.dot(v, view.right), y: C3.dot(v, view.up), z: -C3.dot(v, view.dir) };   // z > 0: towards you
  }

  function arrow(o, v, len, color, width, label, back) {
    const p = project(v);
    const x = o.x + p.x * len, y = o.y - p.y * len;
    ctx.globalAlpha = p.z < -0.05 ? 0.45 : 1;          // axes pointing away from you are dimmer
    ctx.strokeStyle = ctx.fillStyle = color;
    ctx.lineWidth = width;
    ctx.setLineDash(back ? [4, 3] : []);
    ctx.beginPath(); ctx.moveTo(o.x, o.y); ctx.lineTo(x, y); ctx.stroke();
    ctx.setLineDash([]);
    const a = Math.atan2(y - o.y, x - o.x), hl = 4 + width;
    if (Math.hypot(x - o.x, y - o.y) > hl) {
      ctx.beginPath(); ctx.moveTo(x, y);
      ctx.lineTo(x - hl * Math.cos(a - 0.4), y - hl * Math.sin(a - 0.4));
      ctx.lineTo(x - hl * Math.cos(a + 0.4), y - hl * Math.sin(a + 0.4));
      ctx.closePath(); ctx.fill();
    }
    ctx.font = "bold 11px sans-serif";
    ctx.textAlign = "center"; ctx.textBaseline = "middle";
    ctx.lineWidth = 3; ctx.strokeStyle = "rgba(10,12,18,.9)";
    const lx = o.x + p.x * (len + 11), ly = o.y - p.y * (len + 11);
    ctx.strokeText(label, lx, ly); ctx.fillText(label, lx, ly);
    ctx.globalAlpha = 1;
  }

  function draw(t) {
    const c = SIZE / 2, Lmax = SIZE / 2 - 22;
    ctx.clearRect(0, 0, SIZE, SIZE);
    if (viewer.scene.mode !== Cesium.SceneMode.SCENE3D) {
      ctx.fillStyle = "#8994a5"; ctx.font = "12px sans-serif"; ctx.textAlign = "center";
      ctx.fillText("3D view only", c, c);
      refEl.textContent = "";
      return;
    }
    const f = frames(t);
    updateView();
    const shown = Object.keys(FRAMES).filter((k) => on[k].checked && f[k]);

    // Origins: all in the centre (orientation only), or to scale around the Earth's centre (with translation)
    let s = 0;
    const org = {};
    if (posBox.checked) {
      const far = Math.max(RE, ...shown.map((k) => C3.magnitude(f[k].origin)));
      s = (Lmax * 0.78 * zoom) / far;
      // Earth as a disc for scale
      ctx.fillStyle = "rgba(60, 110, 170, .18)"; ctx.strokeStyle = "rgba(120, 160, 210, .45)"; ctx.lineWidth = 1;
      ctx.beginPath(); ctx.arc(c, c, RE * s, 0, 2 * Math.PI); ctx.fill(); ctx.stroke();
    }
    for (const k of ["eci", ...shown]) {
      const p = project(f[k].origin);
      org[k] = { x: c + p.x * s, y: c - p.y * s, z: p.z };
    }

    // Back to front: overlays first, ECI on top; overlay axes are shorter when they stand at their own origin
    const zAxes = Math.min(zoom, 1);                  // orientation only: zooming in would push the labels out of the box
    const Lo = posBox.checked ? Lmax * 0.32 : Lmax * 0.82 * zAxes;
    for (const k of shown) {
      const fr = FRAMES[k];
      f[k].axes.forEach((a, i) => arrow(org[k], a, Lo, fr.color, 2, fr.labels[i], false));
      if (posBox.checked) {
        ctx.fillStyle = fr.color; ctx.beginPath(); ctx.arc(org[k].x, org[k].y, 2.5, 0, 2 * Math.PI); ctx.fill();
      }
    }
    const ord = [0, 1, 2].sort((a, b) => project(f.eci.axes[a]).z - project(f.eci.axes[b]).z);
    for (const i of ord) arrow(org.eci, f.eci.axes[i], posBox.checked ? Lmax * 0.55 : Lmax * zAxes, ECI.colors[i], 3, ECI.labels[i], false);

    // References to ECI, and why an overlay is missing
    const lines = [];
    for (const k of Object.keys(FRAMES)) {
      if (!on[k].checked) continue;
      const name = { ecef: "ECEF", enu: "ENU", obs: "Observer", rsw: "RSW" }[k];
      const why = { enu: "pick a location", obs: "place the observer", rsw: "select a satellite" }[k];
      lines.push(`<div><b style="color:${FRAMES[k].color}">${name}</b> ${f[k] ? f[k].ref : `<span class="dim">${why}</span>`}</div>`);
    }
    const html = lines.join("");
    if (refEl.innerHTML !== html) refEl.innerHTML = html;
  }

  viewer.scene.postRender.addEventListener((scene, t) => {
    // Next to the sky plot when that is open (both sit at the bottom right)
    const right = skyBox.hidden ? 10 : skyBox.offsetWidth + 20;
    if (box.style.right !== `${right}px`) box.style.right = `${right}px`;
    if (!box.classList.contains("collapsed")) draw(t);
  });
}
