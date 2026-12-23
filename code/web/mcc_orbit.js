// Orbit view in the control room: Cesium inertial (the Earth turns below the orbit), only the orbit of the loaded
// satellite as a closed ellipse (simulated orange, TLE blue dashed). Ground station, ground track and line of sight
// stay, the other satellites are hidden. Optionally the orbit parameters as geometry with values.
// Fetches the orbital elements from /api/mcc/elements (also for the ORBIT tab). Display only, changes nothing in the simulator.
// Uses viewer (app.js), mcc, mccApi, mccWrap and the colors from mcc_app.js.
"use strict";

const mccOv = {
  on: false,           // checkbox "Orbit view"
  params: false,       // checkbox "Show orbit parameters"
  el: null,            // last response from /api/mcc/elements
  g: null,             // derived: points and directions in TEME (meters), for the callbacks below
  loading: false,
  hidden: new Map(),   // entity -> show before the orbit view (other satellites, ground tracks, contact lines)
  cam: null,           // camera before the orbit view, to restore it
  needView: false,     // set the start view as soon as the elements have arrived
  M: { t: null, m: new Cesium.Matrix3() },
  tr: new Cesium.Matrix4(),
};
const MCC_OV_GREEN = Cesium.Color.fromCssColorString("#41ff86");   // phosphor green like the panel
const MCC_OV_DIM = Cesium.Color.WHITE.withAlpha(0.55);
const MCC_OV_NODE = Cesium.Color.fromCssColorString("#c08cff");   // nodes and Ω (violet; yellow is the ground track)

// TEME -> Earth-fixed (rotation about the Earth's axis by sidereal time), computed only once per frame.
// Same rotation as flyby/orbit.py (ecef_km), so the ellipse matches the Earth-fixed orbit points.
function mccOvMatrix(time) {
  const M = mccOv.M;
  if (!M.t || !Cesium.JulianDate.equals(M.t, time)) {
    Cesium.Transforms.computeTemeToPseudoFixedMatrix(time, M.m);
    M.t = Cesium.JulianDate.clone(time, M.t);
  }
  return M.m;
}
const mccOvFix = (time, v, result) => Cesium.Matrix3.multiplyByVector(mccOvMatrix(time), v, result || new Cesium.Cartesian3());

// Fetch the elements (1 Hz, while the orbit view or the ORBIT tab is open)
async function mccOvFetch() {
  if (mccOv.loading) return;
  mccOv.loading = true;
  try {
    const d = await mccApi("elements");
    if (mccWrap.hidden) return;
    mccOv.el = d;
    mccOv.g = mccOvGeometry(d);
    mcc.view.setElements(d);
    if (mccOv.on && mccOv.needView) mccOvStartView();
  } catch (e) {
    mcc.view.setElements(null);
  } finally {
    mccOv.loading = false;
  }
}

// Points and directions for the 3D view, all in TEME and meters
function mccOvGeometry(d) {
  const C3 = Cesium.Cartesian3, D = Math.PI / 180, K = 1000;
  const ring = (flat) => { const o = []; for (let i = 0; i + 2 < flat.length; i += 3) o.push(new C3(flat[i], flat[i + 1], flat[i + 2])); return o; };
  const v3 = (a) => new C3(a[0], a[1], a[2]);
  const mul = (v, k) => C3.multiplyByScalar(v, k, new C3());
  const add = (...vs) => vs.reduce((s, v) => C3.add(s, v, s), new C3());
  const s = d.sim, P = v3(s.dir_peri), N = v3(s.dir_node), H = v3(s.dir_normal), Z = C3.UNIT_Z;
  const p = s.a * (1 - s.e ** 2), w = s.argp * D;
  const rAsc = (p / (1 + s.e * Math.cos(-w))) * K, rDsc = (p / (1 + s.e * Math.cos(Math.PI - w))) * K;
  const asc = mul(N, rAsc), dsc = mul(N, -rDsc);
  const rEq = rAsc;                                   // equator ring as large as the orbit at the node: both cross there
  const big = s.ra * K * 1.3;
  const arc = (n, f) => Array.from({ length: n + 1 }, (_, j) => f(j / n));
  const eqDir = C3.normalize(C3.cross(Z, N, new C3()), new C3());       // at the node, eastward along the equator
  const orbDir = C3.normalize(C3.cross(H, N, new C3()), new C3());      // at the node, in the direction of flight
  const ri = rAsc * 0.22, inc = s.inc * D, raan = s.raan * D, rO = rAsc * 1.22;
  return {
    u: d.sim_unix, period: s.period_min * 60, a: s.a, el: s,
    sim: ring(s.ring), tle: ring(d.tle.ring),
    peri: mul(P, s.rp * K), apo: mul(P, -s.ra * K), asc, dsc,
    nodeLine: [mul(N, -rDsc * 1.12), mul(N, rAsc * 1.12)],
    equator: arc(120, (f) => new C3(rEq * Math.cos(2 * Math.PI * f), rEq * Math.sin(2 * Math.PI * f), 0)),
    equatorLab: new C3(rEq * Math.cos(raan + Math.PI / 2), rEq * Math.sin(raan + Math.PI / 2), 0),
    aries: [new C3(0, 0, 0), new C3(big, 0, 0)],
    ariesTip: new C3(big, 0, 0),
    raanArc: arc(48, (f) => new C3(rO * Math.cos(raan * f), rO * Math.sin(raan * f), 0)),
    raanLab: new C3(rO * 1.06 * Math.cos(raan / 2), rO * 1.06 * Math.sin(raan / 2), 0),
    incArc: arc(32, (f) => add(asc, mul(eqDir, ri * Math.cos(inc * f)), mul(Z, ri * Math.sin(inc * f)))),
    incLab: add(asc, mul(eqDir, ri * 1.25 * Math.cos(inc / 2)), mul(Z, ri * 1.25 * Math.sin(inc / 2))),
    incRefs: [[asc, add(asc, mul(eqDir, ri * 1.5))], [asc, add(asc, mul(orbDir, ri * 1.5))]],
  };
}

// Position and direction of flight at time t, read from the orbit points (TEME)
function mccOvNow(time) {
  const g = mccOv.g;
  if (!g) return null;
  const n = g.sim.length - 1, dt = g.period / n;
  const u = Cesium.JulianDate.toDate(time).getTime() / 1000;
  let x = ((u - g.u) / dt) % n;
  if (x < 0) x += n;
  const i = Math.floor(x), f = x - i;
  const a = g.sim[i], b = g.sim[i + 1];
  const pos = Cesium.Cartesian3.lerp(a, b, f, new Cesium.Cartesian3());
  const dir = Cesium.Cartesian3.normalize(Cesium.Cartesian3.subtract(b, a, new Cesium.Cartesian3()), new Cesium.Cartesian3());
  return { pos, dir };
}

// Callback helpers: rotate TEME points into the Earth-fixed frame every frame
const mccOvPos = (fn) => new Cesium.CallbackPositionProperty((t, r) => { const v = fn(t); return v ? mccOvFix(t, v, r) : undefined; }, false);
const mccOvLine = (fn) => new Cesium.CallbackProperty((t) => (fn(t) || []).map((v) => mccOvFix(t, v)), false);
const mccOvText = (fn) => new Cesium.CallbackProperty(() => (mccOv.g ? fn(mccOv.g.el) : ""), false);
const mccOvLabel = (text, color = MCC_OV_GREEN, extra = {}) => ({
  text, font: "13px sans-serif", fillColor: color, outlineColor: Cesium.Color.BLACK, outlineWidth: 3,
  style: Cesium.LabelStyle.FILL_AND_OUTLINE, pixelOffset: new Cesium.Cartesian2(10, -10),
  horizontalOrigin: Cesium.HorizontalOrigin.LEFT, ...extra });

function mccOvAdd(id, props) { viewer.entities.add({ id: `ov-${id}`, ...props }); }
function mccOvRemove(prefix = "ov-") {
  for (const e of viewer.entities.values.filter((e) => String(e.id).startsWith(prefix))) viewer.entities.remove(e);
}

// The two orbit ellipses (inertial)
function mccOvBuild() {
  mccOvAdd("tle", { name: "TLE orbit (catalog), one revolution, inertial", polyline: {
    positions: mccOvLine(() => mccOv.g?.tle), width: 1.5, arcType: Cesium.ArcType.NONE,
    material: new Cesium.PolylineDashMaterialProperty({ color: MCC_TLE_BLUE, dashLength: 12 }) } });
  mccOvAdd("sim", { name: "Simulated orbit, one revolution, inertial", polyline: {
    positions: mccOvLine(() => mccOv.g?.sim), width: 2.5, arcType: Cesium.ArcType.NONE,
    material: new Cesium.ColorMaterialProperty(MCC_ORANGE) } });
}

// Orbit parameters as geometry with values (perigee/apogee, line of nodes, equator, Ω, i, velocity)
function mccOvBuildParams() {
  const G = () => mccOv.g, line = (fn, color, width = 1.5, dash = true) => ({
    positions: mccOvLine(fn), width, arcType: Cesium.ArcType.NONE,
    material: dash ? new Cesium.PolylineDashMaterialProperty({ color, dashLength: 10 }) : new Cesium.ColorMaterialProperty(color) });
  const pt = (color, size = 8) => ({ pixelSize: size, color, outlineColor: Cesium.Color.BLACK, outlineWidth: 1 });
  mccOvAdd("p-apsides", { name: "Line of apsides", polyline: line(() => G() && [G().apo, G().peri], MCC_OV_GREEN) });
  mccOvAdd("p-peri", { name: "Perigee", position: mccOvPos(() => G()?.peri), point: pt(MCC_OV_GREEN),
    label: mccOvLabel(mccOvText((e) => `Perigee ${e.h_peri.toFixed(0)} km\nv ${e.v_peri.toFixed(2)} km/s`)) });
  mccOvAdd("p-apo", { name: "Apogee", position: mccOvPos(() => G()?.apo), point: pt(MCC_OV_GREEN),
    label: mccOvLabel(mccOvText((e) => `Apogee ${e.h_apo.toFixed(0)} km\nv ${e.v_apo.toFixed(2)} km/s`)) });
  mccOvAdd("p-nodes", { name: "Line of nodes", polyline: line(() => G()?.nodeLine, MCC_OV_NODE.withAlpha(0.85)) });
  mccOvAdd("p-asc", { name: "Ascending node", position: mccOvPos(() => G()?.asc), point: pt(MCC_OV_NODE, 7),
    label: mccOvLabel("asc. node", MCC_OV_NODE) });
  mccOvAdd("p-dsc", { name: "Descending node", position: mccOvPos(() => G()?.dsc), point: pt(MCC_OV_NODE, 6),
    label: mccOvLabel("desc. node", MCC_OV_NODE) });
  mccOvAdd("p-equator", { name: "Equatorial plane", polyline: line(() => G()?.equator, MCC_OV_DIM, 1.2),
    position: mccOvPos(() => G()?.equatorLab), label: mccOvLabel("Equatorial plane", Cesium.Color.WHITE) });
  mccOvAdd("p-aries", { name: "Vernal equinox (TEME x axis)", polyline: line(() => G()?.aries, MCC_OV_DIM, 1.2),
    position: mccOvPos(() => G()?.ariesTip), label: mccOvLabel("♈ Vernal equinox", Cesium.Color.WHITE) });
  mccOvAdd("p-raan", { name: "Ω: vernal equinox to ascending node", polyline: line(() => G()?.raanArc, MCC_OV_NODE, 2, false),
    position: mccOvPos(() => G()?.raanLab), label: mccOvLabel(mccOvText((e) => `Ω ${e.raan.toFixed(1)}°`), MCC_OV_NODE) });
  mccOvAdd("p-inc", { name: "Inclination", polyline: line(() => G()?.incArc, MCC_OV_GREEN, 2, false),
    position: mccOvPos(() => G()?.incLab), label: mccOvLabel(mccOvText((e) => `i ${e.inc.toFixed(1)}°`)) });
  mccOvAdd("p-inc-eq", { name: "Equator direction at the node", polyline: line(() => G()?.incRefs[0], MCC_OV_DIM, 1.5, false) });
  mccOvAdd("p-inc-orb", { name: "Direction of flight at the node", polyline: line(() => G()?.incRefs[1], MCC_ORANGE, 1.5, false) });
  // Position vector r and velocity arrow v at the current position (moves with the timeline)
  mccOvAdd("p-r", { name: "Position vector r", polyline: line((t) => { const n = mccOvNow(t); return n && [new Cesium.Cartesian3(), n.pos]; }, MCC_OV_DIM, 1.2),
    position: mccOvPos((t) => { const n = mccOvNow(t); return n && Cesium.Cartesian3.multiplyByScalar(n.pos, 0.5, new Cesium.Cartesian3()); }),
    label: mccOvLabel(mccOvText((e) => `r ${e.r.toFixed(0)} km · h ${e.alt.toFixed(0)} km`), Cesium.Color.WHITE) });
  const tip = (t) => {
    const n = mccOvNow(t);
    return n && Cesium.Cartesian3.add(n.pos, Cesium.Cartesian3.multiplyByScalar(n.dir, mccOv.g.a * 1000 * 0.3, new Cesium.Cartesian3()), new Cesium.Cartesian3());
  };
  mccOvAdd("p-v", { name: "Velocity v", polyline: { positions: mccOvLine((t) => { const n = mccOvNow(t); return n && [n.pos, tip(t)]; }),
    width: 12, arcType: Cesium.ArcType.NONE, material: new Cesium.PolylineArrowMaterialProperty(MCC_ORANGE) },
    position: mccOvPos(tip), label: mccOvLabel(mccOvText((e) => `v ${e.v.toFixed(3)} km/s\nγ ${e.fpa.toFixed(2)}°`), MCC_ORANGE) });
}

// Hide other satellites, their ground tracks and contact lines; also the control room's Earth-fixed 12 h orbits,
// thrust arcs and burn locations (they turn with the Earth). Repeated every second, because the pass list
// and the control room orbits can be reloaded.
function mccOvHide() {
  const norad = mcc.st?.sim?.satellite?.norad;
  const keep = new Set(["station", `sat-${norad}`, `track-${norad}`, `link-${norad}`]);
  const ds = viewer.dataSources.length ? viewer.dataSources.get(0) : null;
  for (const e of ds?.entities.values || []) {
    if (keep.has(e.id)) {
      if (mccOv.hidden.has(e)) { e.show = mccOv.hidden.get(e); mccOv.hidden.delete(e); }
      continue;
    }
    if (!mccOv.hidden.has(e)) mccOv.hidden.set(e, e.show);
    e.show = false;
  }
  for (const e of viewer.entities.values) {
    const id = String(e.id);
    if (id.startsWith("mcc-arc-") || id.startsWith("mcc-burn-")) e.show = false;
    else if ((id === "mcc-tle" || id === "mcc-sim") && e.path) e.path.show = false;
  }
}
function mccOvRestore() {
  for (const [e, show] of mccOv.hidden) e.show = show;
  mccOv.hidden.clear();
  for (const e of viewer.entities.values) {
    const id = String(e.id);
    if (id.startsWith("mcc-arc-") || id.startsWith("mcc-burn-")) e.show = true;
    else if ((id === "mcc-tle" || id === "mcc-sim") && e.path) e.path.show = true;
  }
}

// Inertial camera: put it into the co-rotating TEME frame every frame (like Cesium's ICRF example). The view keeps
// its distance and direction in space, the Earth turns below it. Dragging orbits the Earth, the wheel zooms.
function mccOvCamera(scene, time) {
  if (scene.mode !== Cesium.SceneMode.SCENE3D) return;
  const tr = Cesium.Matrix4.fromRotationTranslation(mccOvMatrix(time), Cesium.Cartesian3.ZERO, mccOv.tr);
  viewer.camera.lookAtTransform(tr, Cesium.Cartesian3.clone(viewer.camera.position));
  // Zoom speed as in the normal view: with a reference frame Cesium scales a wheel step with the distance to the
  // Earth's center, without one with the height above ground. So scale by height / distance (fast near the Earth
  // otherwise). The slider next to the home button still sets the base (window.mcsimZoomFactor, app.js).
  const d = Cesium.Cartesian3.magnitude(viewer.camera.position);
  const h = d - Cesium.Ellipsoid.WGS84.maximumRadius;
  viewer.scene.screenSpaceCameraController.zoomFactor = (window.mcsimZoomFactor?.() ?? 2.5) * Math.min(1, Math.max(0.02, h / d));
}

// Start view: keep the direction the camera looks from (no jump to a fixed view), only move out far enough to see
// the whole orbit (at least 4 × apogee radius; before the elements arrive at least 30 000 km). The camera then
// looks at the Earth's center in the inertial frame.
function mccOvStartView() {
  const g = mccOv.g, t = viewer.clock.currentTime, c = viewer.camera;
  const tr = Cesium.Matrix4.fromRotationTranslation(mccOvMatrix(t), Cesium.Cartesian3.ZERO, mccOv.tr);
  const inv = Cesium.Matrix4.inverseTransformation(tr, new Cesium.Matrix4());
  const off = Cesium.Matrix4.multiplyByPoint(inv, c.positionWC, new Cesium.Cartesian3());   // camera in the inertial frame
  const min = g ? g.el.ra * 1000 * 4 : 3.0e7;
  const d = Cesium.Cartesian3.magnitude(off);
  if (g) mccOv.needView = false;
  const entering = Cesium.Matrix4.equals(c.transform, Cesium.Matrix4.IDENTITY);   // first call from mccOvSet
  if (!entering && d >= min) return;                                              // far enough out already
  Cesium.Cartesian3.multiplyByScalar(off, Math.max(d, min) / d, off);
  c.lookAtTransform(tr, off);
}

// Checkbox "Orbit view"
function mccOvSet(on) {
  on = !!on;
  if (on === mccOv.on) return;
  mccOv.on = on;
  const c = viewer.camera;
  if (on) {
    // A followed satellite (double click) moves the camera every frame itself and fights the inertial
    // camera of the orbit view: the view jumps. So stop following first (mccOvNoTrack keeps it off).
    viewer.trackedEntity = undefined;
    c.lookAtTransform(Cesium.Matrix4.IDENTITY);
    mccOv.cam = { destination: c.positionWC.clone(), orientation: { direction: c.directionWC.clone(), up: c.upWC.clone() } };
    mccOvHide();
    mccOvBuild();
    if (mccOv.params) mccOvBuildParams();
    mccOv.needView = !mccOv.g;
    mccOvStartView();
    viewer.scene.postUpdate.addEventListener(mccOvCamera);
    mccOvFetch();
  } else {
    viewer.scene.postUpdate.removeEventListener(mccOvCamera);
    c.lookAtTransform(Cesium.Matrix4.IDENTITY);
    viewer.scene.screenSpaceCameraController.zoomFactor = window.mcsimZoomFactor?.() ?? 2.5;   // normal view again
    if (mccOv.cam) c.setView(mccOv.cam);          // view as before the orbit view, time keeps running
    mccOv.cam = null;
    mccOvRemove();
    mccOvRestore();
  }
  mccOvSyncBoxes();
}

// No camera following in the orbit view (double click on a satellite would set it again)
viewer.trackedEntityChanged.addEventListener((e) => {
  if (e && mccOv.on) viewer.trackedEntity = undefined;
});

// Checkbox "Show orbit parameters" (only in the orbit view)
function mccOvParams(on) {
  mccOv.params = !!on;
  mccOvRemove("ov-p-");
  if (mccOv.on && mccOv.params) mccOvBuildParams();
  mccOvSyncBoxes();
}

function mccOvSyncBoxes() {
  const ctl = mcc.view?.ctl;
  if (!ctl) return;
  const sat = !!mcc.st?.sim?.satellite;
  const a = ctl.querySelector('[data-a="orbview"]'), b = ctl.querySelector('[data-a="orbpar"]');
  a.checked = mccOv.on; a.disabled = !sat;
  b.checked = mccOv.params; b.disabled = !sat || !mccOv.on;
}

// From mccRender (1 Hz): fetch the elements when they are needed; without a satellite everything off
function mccOvTick(sim) {
  if (!sim?.satellite) {
    if (mccOv.on) mccOvSet(false);
    mccOv.el = mccOv.g = null;
    mcc.view.setElements(null);
  } else {
    if (mccOv.on) mccOvHide();
    if (mccOv.on || mcc.view.tab === "orbit") mccOvFetch();
  }
  mccOvSyncBoxes();
}

// --- Clicked orbit element: highlight it and mark the point its value refers to ---
// Cesium's green selection box stays for satellites. For the orbit view's lines it would sit at the middle of the
// line (for the line of nodes: in the Earth's center) and say nothing. Instead: thicker line, bigger point,
// label on a dark background, and a white dot where the value comes from.
const MCC_OV_ORIGIN = {                 // entity -> point (TEME) the value refers to
  "ov-p-peri": () => mccOv.g?.peri, "ov-p-apsides": () => mccOv.g?.peri, "ov-p-apo": () => mccOv.g?.apo,
  "ov-p-nodes": () => mccOv.g?.asc, "ov-p-asc": () => mccOv.g?.asc, "ov-p-dsc": () => mccOv.g?.dsc,
  "ov-p-inc": () => mccOv.g?.asc, "ov-p-inc-eq": () => mccOv.g?.asc, "ov-p-inc-orb": () => mccOv.g?.asc,  // vertex of i
  "ov-p-raan": () => mccOv.g && Cesium.Cartesian3.ZERO,   // vertex of Ω: the Earth's center
  "ov-p-equator": () => mccOv.g && Cesium.Cartesian3.ZERO, "ov-p-aries": () => mccOv.g && Cesium.Cartesian3.ZERO,
  "ov-p-r": (t) => mccOvNow(t)?.pos, "ov-p-v": (t) => mccOvNow(t)?.pos, "ov-sim": (t) => mccOvNow(t)?.pos,
};
const mccOvHl = { e: null, undo: [] };

function mccOvSelect(e) {
  const id = e ? String(e.id) : "";
  if (id === "ov-origin") { viewer.selectedEntity = mccOvHl.e; return; }   // the dot itself is not an element
  for (const f of mccOvHl.undo) f();
  mccOvHl.undo = [];
  mccOvHl.e = null;
  viewer.entities.removeById("ov-origin");
  const ov = id.startsWith("ov-");
  viewer.selectionIndicator.container.style.display = ov ? "none" : "";
  if (!ov) return;
  mccOvHl.e = e;
  const t = viewer.clock.currentTime;
  const set = (graphics, key, value) => {          // change a property and remember the old value
    const old = graphics[key];
    graphics[key] = value;
    mccOvHl.undo.push(() => { graphics[key] = old; });
  };
  let color = MCC_OV_GREEN;
  if (e.label) {
    color = e.label.fillColor?.getValue(t) || color;
    set(e.label, "font", "bold 15px sans-serif");
    set(e.label, "showBackground", true);
    set(e.label, "backgroundColor", Cesium.Color.BLACK.withAlpha(0.75));
    set(e.label, "backgroundPadding", new Cesium.Cartesian2(8, 5));
  }
  if (e.polyline) set(e.polyline, "width", e.polyline.width.getValue(t) * 2.5);
  if (e.point) set(e.point, "pixelSize", e.point.pixelSize.getValue(t) * 1.6);
  const origin = MCC_OV_ORIGIN[id];
  if (origin) {
    viewer.entities.add({ id: "ov-origin", position: mccOvPos(origin), point: {
      pixelSize: 10, color: Cesium.Color.WHITE, outlineColor: color, outlineWidth: 3,
      disableDepthTestDistance: Number.POSITIVE_INFINITY } });   // also visible inside the Earth (center)
  }
}
viewer.selectedEntityChanged.addEventListener(mccOvSelect);
