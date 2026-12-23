// McSim Lab: observer ("stick figure") for naked-eye sightings, site height and the buildings switch.
//   * Drag the figure onto the map (or click it, then click on the map): sets the location like the pin.
//   * Then move the mouse: the figure turns towards the cursor, a click fixes its viewing direction
//     (Esc keeps the old one). Clicking the figure later turns it again.
//   * Press and drag inside the view cone to turn it as well; press and drag the figure itself to move it.
//   * The view cone on the ground shows the direction, "Where to look" adds "45° left" etc. relative to it.
//   * Height of the site: looked up when a location is picked (Copernicus DEM GLO-90 via Open-Meteo), editable.
// Uses the globals of app.js (viewer, form, setLocationAt, updatePin, setStatus, lookNow …).
"use strict";

const OBS_KEY = "mcsimObserver";
let observer = (() => { try { return JSON.parse(localStorage.getItem(OBS_KEY)); } catch { return null; } })();
// observer = { heading: degrees from north, clockwise } while the figure stands at the site, otherwise null
const saveObserver = () => localStorage.setItem(OBS_KEY, JSON.stringify(observer));

const siteLatLon = () => {
  const lat = parseFloat(form.lat.value), lon = parseFloat(form.lon.value);
  return Number.isFinite(lat) && Number.isFinite(lon) && Math.abs(lat) <= 90 && Math.abs(lon) <= 180 ? { lat, lon } : null;
};

// --- Relative direction for "Where to look": angle between the figure's viewing direction and an azimuth ---
function relDir(az) {
  if (!observer || !siteLatLon()) return "";
  const d = ((az - observer.heading + 540) % 360) - 180;           // -180 … 180, negative = left
  if (Math.abs(d) <= 10) return "straight ahead";
  if (Math.abs(d) >= 170) return "behind you";
  return `${Math.round(Math.abs(d))}° ${d < 0 ? "left" : "right"}`;
}

// --- Height of the site (m above sea level) ---
// Open-Meteo Elevation API, Copernicus DEM GLO-90 (90 m grid): https://open-meteo.com/en/docs/elevation-api
// Free for non-commercial use, attribution: Copernicus programme + Open-Meteo. Only asked when a location is picked.
async function lookupHeight(lat, lon) {
  try {
    const r = await fetch(`https://api.open-meteo.com/v1/elevation?latitude=${lat.toFixed(4)}&longitude=${lon.toFixed(4)}`);
    const h = (await r.json()).elevation?.[0];
    if (!r.ok || !Number.isFinite(h)) throw new Error("no value");
    form.alt.value = Math.round(h);
    form.alt.title = "Height above sea level: Copernicus DEM GLO-90 via Open-Meteo (editable)";
  } catch {
    form.alt.title = "Height lookup failed: enter the height above sea level yourself";
  }
}
form.lat.addEventListener("change", () => { const s = siteLatLon(); if (s) lookupHeight(s.lat, s.lon); });
form.lon.addEventListener("change", () => { const s = siteLatLon(); if (s) lookupHeight(s.lat, s.lon); });

// Buildings switch (horizon mask from OpenStreetMap, computed by the server), remembered in this browser
form.buildings.checked = localStorage.getItem("buildings") === "1";
form.buildings.addEventListener("change", () => { localStorage.setItem("buildings", form.buildings.checked ? "1" : ""); showSpotRow(); });

// Where the observer stands (ground / window / balcony / roof) and the floor, remembered; only with buildings on
const spotRow = document.getElementById("spot-row");
form.spot.value = localStorage.getItem("spot") || "ground";
form.floor.value = localStorage.getItem("floor") || "0";
function showSpotRow() {
  spotRow.hidden = !form.buildings.checked;
  form.floor.disabled = !["window", "balcony"].includes(form.spot.value);
}
form.spot.addEventListener("change", () => { localStorage.setItem("spot", form.spot.value); showSpotRow(); });
form.floor.addEventListener("change", () => localStorage.setItem("floor", form.floor.value));
showSpotRow();

/** Status text for the own building, and the floor field limited to its estimated storeys. */
function homeText(h) {
  if (!h) return form.buildings.checked && form.spot.value !== "ground" ? " · no building of yours at the pin (within 4 m)" : "";
  form.floor.max = Math.max(0, h.floors - 1);
  form.floor.title = `Your building: about ${h.h} m, roughly ${h.floors} storeys (0 = ground floor … ${h.floors - 1})`;
  const where = { ground: "on the ground", window: `window, floor ${h.floor}`, balcony: `balcony, floor ${h.floor}`, roof: "on the roof" }[h.spot];
  return ` · your building ≈ ${Math.round(h.h)} m, ~${h.floors} storeys · ${where}, eye ${h.eye_m} m`
    + (h.view_az != null ? `, facing ${dirName(h.view_az)}` : "");
}

// --- The figure on the map ---
const FIG_SVG = "<svg xmlns='http://www.w3.org/2000/svg' width='40' height='72' viewBox='0 0 20 36'>"
  + "<g fill='none' stroke='#11161f' stroke-width='4.2' stroke-linecap='round' stroke-linejoin='round'>"
  + "<circle cx='10' cy='5' r='3.2'/><path d='M10 9v12M10 12l-6 6M10 12l6 6M10 21l-5 13M10 21l5 13'/></g>"
  + "<g fill='none' stroke='#ffd166' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'>"
  + "<circle cx='10' cy='5' r='3.2' fill='#ffd166'/><path d='M10 9v12M10 12l-6 6M10 12l6 6M10 21l-5 13M10 21l5 13'/></g></svg>";
const figPos = () => { const s = siteLatLon(); return s ? Cesium.Cartesian3.fromDegrees(s.lon, s.lat) : undefined; };
const figure = viewer.entities.add({
  id: "observer", name: "Observer (click to turn)",
  show: new Cesium.CallbackProperty(() => !!observer && !!siteLatLon(), false),
  position: new Cesium.CallbackPositionProperty(figPos, false),
  billboard: { image: `data:image/svg+xml;charset=utf-8,${encodeURIComponent(FIG_SVG)}`, width: 20, height: 36,
               verticalOrigin: Cesium.VerticalOrigin.BOTTOM, disableDepthTestDistance: Number.POSITIVE_INFINITY },
});

// View cone on the ground: ±30° around the viewing direction, length scales with the zoom like the compass.
// Zooming out, the cone fades and gives way to a slim arrow (viewing direction only); from CONE_CLICK_MAX on it
// no longer reacts to the mouse, so it does not get in the way of turning the globe.
const CONE_FULL = 15e3, CONE_GONE = 120e3;      // camera distance (m): cone fully shown … cone faded out
const CONE_CLICK_MAX = 40e3;                     // camera distance (m) up to which the cone can be dragged
const YELLOW = Cesium.Color.fromCssColorString("#ffd166");
let coneLen = 300e3, camDist = 0;
viewer.scene.preRender.addEventListener(() => {
  const p = figPos();
  if (!p) return;
  camDist = Cesium.Cartesian3.distance(viewer.camera.positionWC, p);
  coneLen = Cesium.Math.clamp(camDist * 0.12, 30, 1.5e6);
});
const fade = () => Cesium.Math.clamp((camDist - CONE_FULL) / (CONE_GONE - CONE_FULL), 0, 1);  // 0 = cone, 1 = arrow
const coneClickable = () => camDist <= CONE_CLICK_MAX;
const shown = () => !!observer && !!siteLatLon();
function conePoints() {
  const p = figPos();
  if (!observer || !p) return [];
  const m = Cesium.Transforms.eastNorthUpToFixedFrame(p);
  const pt = (az, r) => Cesium.Matrix4.multiplyByPoint(m, new Cesium.Cartesian3(
    r * Math.sin(Cesium.Math.toRadians(az)), r * Math.cos(Cesium.Math.toRadians(az)), coneLen / 200), new Cesium.Cartesian3());
  const pts = [pt(0, 0)];
  for (let a = -30; a <= 30; a += 5) pts.push(pt(observer.heading + a, coneLen));
  return pts;
}
const fadeColor = (alpha) => new Cesium.ColorMaterialProperty(new Cesium.CallbackProperty(
  () => YELLOW.withAlpha(alpha * (1 - fade())), false));
viewer.entities.add({ id: "observer-cone", name: "Viewing direction of the observer",
  show: new Cesium.CallbackProperty(() => shown() && fade() < 1, false),
  polygon: { hierarchy: new Cesium.CallbackProperty(() => new Cesium.PolygonHierarchy(conePoints()), false),
             perPositionHeight: true, material: fadeColor(0.22), outline: false },
  polyline: { width: 2, arcType: Cesium.ArcType.NONE, material: fadeColor(0.8),
              positions: new Cesium.CallbackProperty(() => { const c = conePoints(); return c.length ? [...c, c[0]] : []; }, false) } });
// Zoomed out: the cone shrinks to an arrow along the viewing direction (fades in while the cone fades out)
viewer.entities.add({ id: "observer-arrow", name: "Viewing direction of the observer",
  show: new Cesium.CallbackProperty(() => shown() && fade() > 0.4, false),
  polyline: { width: 7, arcType: Cesium.ArcType.NONE,
    material: new Cesium.PolylineArrowMaterialProperty(new Cesium.CallbackProperty(
      () => YELLOW.withAlpha(Cesium.Math.clamp((fade() - 0.4) / 0.6, 0, 1) * 0.9), false)),
    positions: new Cesium.CallbackProperty(() => { const c = conePoints(); return c.length ? [c[0], c[7]] : []; }, false) } });

// --- Turning: the mouse sets the heading, a click fixes it ---
const turnHandler = new Cesium.ScreenSpaceEventHandler(viewer.scene.canvas);
let turning = null;                  // { old heading, saved left click of the viewer } while turning
function headingTo(screenPos) {
  const p = figPos(), c = p && viewer.camera.pickEllipsoid(screenPos);
  if (!c) return null;
  const inv = Cesium.Matrix4.inverseTransformation(Cesium.Transforms.eastNorthUpToFixedFrame(p), new Cesium.Matrix4());
  const l = Cesium.Matrix4.multiplyByPoint(inv, c, new Cesium.Cartesian3());
  return Math.hypot(l.x, l.y) < 1 ? null : (Cesium.Math.toDegrees(Math.atan2(l.x, l.y)) + 360) % 360;
}
function refreshLook() { lookNow = null; }        // app.js redraws "Where to look" (relative directions) next tick
function startTurning() {
  if (turning || !observer) return;
  const vh = viewer.screenSpaceEventHandler;
  turning = { old: observer.heading, click: vh.getInputAction(Cesium.ScreenSpaceEventType.LEFT_CLICK) || (() => {}) };
  turnHandler.setInputAction((mv) => {
    const h = headingTo(mv.endPosition);
    if (h !== null) { observer.heading = h; refreshLook(); }
  }, Cesium.ScreenSpaceEventType.MOUSE_MOVE);
  vh.setInputAction(() => stopTurning(true), Cesium.ScreenSpaceEventType.LEFT_CLICK);
  viewer.container.classList.add("turning");
  setStatus("Move the mouse to turn the observer, click to fix the viewing direction (Esc keeps the old one)");
}
function stopTurning(keep) {
  if (!turning) return;
  if (!keep) observer.heading = turning.old;
  turnHandler.removeInputAction(Cesium.ScreenSpaceEventType.MOUSE_MOVE);
  viewer.screenSpaceEventHandler.setInputAction(turning.click, Cesium.ScreenSpaceEventType.LEFT_CLICK);
  turning = null;
  viewer.container.classList.remove("turning");
  saveObserver();
  refreshLook();
  setStatus(`Observer looks ${dirName(observer.heading)} (${Math.round(observer.heading)}°)`);
}
document.addEventListener("keydown", (e) => { if (e.key === "Escape") stopTurning(false); });

// Dragging inside the view cone: press, drag to turn, release to fix. The camera holds still meanwhile, and the
// click that ends it neither selects nor clears anything. Over the cone the cursor shows a grab hand.
const coneHandler = new Cesium.ScreenSpaceEventHandler(viewer.scene.canvas);
let coneDrag = null;                 // { saved left click of the viewer } while dragging
function inCone(screenPos) {
  const p = figPos(), c = observer && p && viewer.camera.pickEllipsoid(screenPos);
  if (!c) return false;
  const inv = Cesium.Matrix4.inverseTransformation(Cesium.Transforms.eastNorthUpToFixedFrame(p), new Cesium.Matrix4());
  const l = Cesium.Matrix4.multiplyByPoint(inv, c, new Cesium.Cartesian3());
  const az = (Cesium.Math.toDegrees(Math.atan2(l.x, l.y)) + 360) % 360;
  return Math.hypot(l.x, l.y) <= coneLen && Math.abs(((az - observer.heading + 540) % 360) - 180) <= 30;
}
const setCursor = (c) => { viewer.scene.canvas.style.cursor = c; };
// Moving the figure: press on it and drag (the location follows the mouse), release to drop it there; then height,
// buildings and passes are computed for the new place (view stays). A click without moving turns it instead.
let figDrag = null;                  // { start, moved, click } while the figure is held
const onFigure = (pos) => { const p = viewer.scene.pick(pos); return p && p.id && p.id.id === "observer"; };
function swallowClick() {
  const vh = viewer.screenSpaceEventHandler, saved = vh.getInputAction(Cesium.ScreenSpaceEventType.LEFT_CLICK) || (() => {});
  vh.setInputAction(() => {}, Cesium.ScreenSpaceEventType.LEFT_CLICK);
  return () => setTimeout(() => vh.setInputAction(saved, Cesium.ScreenSpaceEventType.LEFT_CLICK), 0);
}
coneHandler.setInputAction((down) => {
  if (turning || obsArmed || !observer) return;
  if (onFigure(down.position)) {
    figDrag = { start: Cesium.Cartesian2.clone(down.position), moved: false, restore: swallowClick() };
    viewer.scene.screenSpaceCameraController.enableInputs = false;
    return;
  }
  if (!coneClickable() || !inCone(down.position)) return;
  const vh = viewer.screenSpaceEventHandler;
  coneDrag = { click: vh.getInputAction(Cesium.ScreenSpaceEventType.LEFT_CLICK) || (() => {}) };
  vh.setInputAction(() => {}, Cesium.ScreenSpaceEventType.LEFT_CLICK);
  viewer.scene.screenSpaceCameraController.enableInputs = false;
  setCursor("grabbing");
}, Cesium.ScreenSpaceEventType.LEFT_DOWN);
coneHandler.setInputAction((mv) => {
  if (figDrag) {
    if (!figDrag.moved && Cesium.Cartesian2.distance(mv.endPosition, figDrag.start) < 4) return;
    figDrag.moved = true;
    setCursor("grabbing");
    setLocationAt(mv.endPosition, false);       // the figure stands where the fields point, so it follows
    return;
  }
  if (coneDrag) {
    const h = headingTo(mv.endPosition);
    if (h !== null) { observer.heading = h; refreshLook(); }
  } else if (!turning) setCursor(observer && (onFigure(mv.endPosition) || coneClickable() && inCone(mv.endPosition)) ? "grab" : "");
}, Cesium.ScreenSpaceEventType.MOUSE_MOVE);
coneHandler.setInputAction(async () => {
  if (figDrag) {
    const { moved, restore } = figDrag;
    figDrag = null;
    viewer.scene.screenSpaceCameraController.enableInputs = true;
    restore();
    setCursor("");
    if (!moved) return startTurning();          // plain click on the figure: turn it
    const s = siteLatLon();
    await lookupHeight(s.lat, s.lon);
    keepViewNext = true;
    form.requestSubmit();
    return;
  }
  if (!coneDrag) return;
  const saved = coneDrag.click;
  coneDrag = null;
  viewer.scene.screenSpaceCameraController.enableInputs = true;
  setTimeout(() => viewer.screenSpaceEventHandler.setInputAction(saved, Cesium.ScreenSpaceEventType.LEFT_CLICK), 0);
  setCursor("grab");
  saveObserver();
  setStatus(`Observer looks ${dirName(observer.heading)} (${Math.round(observer.heading)}°)`);
}, Cesium.ScreenSpaceEventType.LEFT_UP);

// Selecting the figure would clear the satellite selection: give it back (turning starts from the press handler)
let lastSelection;
viewer.selectedEntityChanged.addEventListener((e) => {
  if (e && e.id === "observer") viewer.selectedEntity = lastSelection;
  else lastSelection = e;
});

// --- Placing: drag the figure button onto the map, or click it and then on the map ---
const obsBtn = document.getElementById("observer-btn");
async function placeAt(screenPos) {
  if (!setLocationAt(screenPos, false)) return false;   // height: looked up below, before computing
  observer = { heading: observer?.heading ?? 0 };
  saveObserver();
  startTurning();
  const s = siteLatLon();
  await lookupHeight(s.lat, s.lon);
  keepViewNext = true;               // app.js: camera, time and selection stay where they are
  form.requestSubmit();              // passes for the new place (also while turning, it does not wait)
  return true;
}
let obsDragging = false, obsArmed = null;
obsBtn.addEventListener("dragstart", (e) => {
  obsDragging = true;
  e.dataTransfer.setData("text/plain", "observer");
  e.dataTransfer.effectAllowed = "copy";
});
obsBtn.addEventListener("dragend", () => { obsDragging = false; });
viewer.container.addEventListener("dragover", (e) => {
  if (!obsDragging) return;
  e.preventDefault();
  e.dataTransfer.dropEffect = "copy";
});
viewer.container.addEventListener("drop", (e) => {
  if (!obsDragging) return;
  e.preventDefault();
  const r = viewer.scene.canvas.getBoundingClientRect();
  placeAt(new Cesium.Cartesian2(e.clientX - r.left, e.clientY - r.top));
});
function armObserver(on) {
  const vh = viewer.screenSpaceEventHandler;
  if (on === !!obsArmed) return;
  if (on) {
    obsArmed = vh.getInputAction(Cesium.ScreenSpaceEventType.LEFT_CLICK) || (() => {});
    vh.setInputAction((click) => {
      vh.setInputAction(obsArmed, Cesium.ScreenSpaceEventType.LEFT_CLICK);
      obsArmed = null;
      obsBtn.classList.remove("armed");
      placeAt(click.position);
    }, Cesium.ScreenSpaceEventType.LEFT_CLICK);
  } else {
    vh.setInputAction(obsArmed, Cesium.ScreenSpaceEventType.LEFT_CLICK);
    obsArmed = null;
  }
  obsBtn.classList.toggle("armed", on);
}
obsBtn.addEventListener("click", () => armObserver(!obsArmed));
document.addEventListener("keydown", (e) => { if (e.key === "Escape") armObserver(false); });

// ✕ also removes the figure
document.getElementById("pin-clear").addEventListener("click", () => {
  stopTurning(true);
  observer = null;
  saveObserver();
  form.alt.value = "";
  refreshLook();
});
