// McSim Lab (mc-sim): CesiumJS globe + form + pass list + live values (el/az/range).
// Cesium docs: https://cesium.com/learn/cesiumjs/ref-doc/
"use strict";

// --- Viewer: no Cesium ion account, with the offline Earth texture that ships with the Cesium package ---
const viewer = new Cesium.Viewer("cesium", {
  baseLayer: Cesium.ImageryLayer.fromProviderAsync(
    Cesium.TileMapServiceImageryProvider.fromUrl(Cesium.buildModuleUrl("Assets/Textures/NaturalEarthII"))
  ),
  baseLayerPicker: false,   // the picker would need ion services
  geocoder: false,          // place search runs through ion
  navigationHelpButton: false,
  sceneModePicker: true,    // 3D / 2D / Columbus view
  timeline: true,           // timeline at the bottom
  animation: true,          // clock with play/pause/speed at the bottom left
});
viewer.scene.globe.enableLighting = true;   // day/night from the real sun position

// --- Map layer: OpenStreetMap over the offline texture, switchable ---
// OSM tile server policy: https://operations.osmfoundation.org/policies/tiles/
// Visible attribution (required), only load tiles of the current view (no preloading),
// the browser sends Referer and User-Agent itself.
const osmLayer = viewer.imageryLayers.addImageryProvider(new Cesium.OpenStreetMapImageryProvider({
  url: "https://tile.openstreetmap.org/",
  credit: new Cesium.Credit(
    '© <a href="https://www.openstreetmap.org/copyright" target="_blank">OpenStreetMap</a> contributors', true),
}));
// Same OSM data in the German style of openstreetmap.de: place names in Latin script worldwide (German name,
// otherwise a transliteration), instead of the local script (Cyrillic, Chinese, …) of the standard tiles.
// Community server of FOSSGIS e.V., same rules as above (attribution, no preloading, no bulk downloads).
const osmLatinLayer = viewer.imageryLayers.addImageryProvider(new Cesium.UrlTemplateImageryProvider({
  url: "https://tile.openstreetmap.de/{z}/{x}/{y}.png",
  maximumLevel: 18,
  credit: new Cesium.Credit('© <a href="https://www.openstreetmap.org/copyright" target="_blank">OpenStreetMap</a> contributors, '
    + 'tiles <a href="https://www.openstreetmap.de" target="_blank">openstreetmap.de</a>', true),
}));
osmLatinLayer.show = false;
viewer.scene.globe.preloadSiblings = false;   // no neighbour tiles "just in case" (default, explicit here)
// --- Mouse like Autodesk Fusion (turntable: the Earth's axis stays upright), Cesium's own keys stay as well:
// middle drag = move (pan), Shift + middle drag = orbit around the point under the cursor, wheel = zoom to the cursor.
// Left drag (rotate), right drag (zoom) and Ctrl + left drag (tilt) work as before.
{
  const E = Cesium.CameraEventType, K = Cesium.KeyboardEventModifier, cam = viewer.scene.screenSpaceCameraController;
  cam.rotateEventTypes = [E.LEFT_DRAG, E.MIDDLE_DRAG];
  cam.tiltEventTypes = [{ eventType: E.MIDDLE_DRAG, modifier: K.SHIFT }, E.PINCH,
                        { eventType: E.LEFT_DRAG, modifier: K.CTRL }, { eventType: E.RIGHT_DRAG, modifier: K.CTRL }];
  viewer.camera.constrainedAxis = Cesium.Cartesian3.UNIT_Z;   // turntable, no rolling over the poles

  // Zoom speed: Cesium's default (factor 5, long glide) is jumpy, more so with mice that send several wheel events
  // per notch. Slider next to the home button, 0.2× to 2× of a calmer default (factor 2.5), remembered.
  // ScreenSpaceCameraController.zoomFactor is public since Cesium 1.1xx (the old internal _zoomFactor did nothing).
  cam.inertiaZoom = 0.5;
  const zs = Object.assign(document.createElement("input"), { type: "range", min: "0.2", max: "2", step: "0.1",
    id: "zoom-speed", title: "Zoom speed (mouse wheel), remembered in this browser" });
  zs.value = localStorage.getItem("zoomSpeed") || "1";
  window.mcsimZoomFactor = () => 2.5 * Number(zs.value);      // also used by the orbit view (mcc_orbit.js)
  const applyZoom = () => { cam.zoomFactor = mcsimZoomFactor(); localStorage.setItem("zoomSpeed", zs.value); };
  zs.addEventListener("input", applyZoom);
  applyZoom();
  const bar = viewer.container.querySelector(".cesium-viewer-toolbar");
  bar?.insertBefore(zs, bar.firstChild);
}

const basemapSel = document.getElementById("basemap");
basemapSel.value = localStorage.getItem("basemap") || "osm-latin";
if (!basemapSel.value) basemapSel.value = "osm-latin";        // an old stored value that no longer exists
const applyBasemap = () => {
  osmLayer.show = basemapSel.value === "osm";
  osmLatinLayer.show = basemapSel.value === "osm-latin";
  localStorage.setItem("basemap", basemapSel.value);
};
basemapSel.addEventListener("change", applyBasemap);

// Ground tracks on/off: switches only the line (path.show), so the orbit view can still hide whole entities
const tracksBox = document.getElementById("tracks");
tracksBox.checked = localStorage.getItem("groundTracks") !== "0";
function applyTracks() {
  for (let i = 0; i < viewer.dataSources.length; i++) {
    for (const e of viewer.dataSources.get(i).entities.values) {
      if (String(e.id).startsWith("track-") && e.path) e.path.show = tracksBox.checked;
    }
  }
}
tracksBox.addEventListener("change", () => {
  localStorage.setItem("groundTracks", tracksBox.checked ? "1" : "0");
  applyTracks();
});
applyBasemap();

const form = document.getElementById("form");
const statusEl = document.getElementById("status");
const tbody = document.querySelector("#passes tbody");
let station = null;      // ground station entity
let selectedSat = null;  // only set while the user has a satellite selected
let currentPlan = null;  // last answer from /api/plan
let skyPass = null;      // pass currently shown in the sky plot
let pinnedPass = null;   // pass clicked in the list: sky plot and "Where to look" show it until it is over

// --- Favorites: ☆ at a satellite (pass list, selected satellite), kept in this browser (localStorage).
// "★ Favorites" in the group list computes the passes of exactly these satellites (server: /api/plan?sats=…).
const FAV_KEY = "mcsimFavorites", FAV_MAX = 25;   // FAV_MAX as MAX_FAVS in flyby/server.py
let favs = (() => { try { return JSON.parse(localStorage.getItem(FAV_KEY)) || []; } catch { return []; } })();
const favOption = form.group.querySelector('option[value="favorites"]');
const isFav = (id) => favs.some((f) => f.id === id);

function toggleFav(id, name) {
  if (isFav(id)) favs = favs.filter((f) => f.id !== id);
  else if (favs.length >= FAV_MAX) return setStatus(`At most ${FAV_MAX} favorites`, true);
  else favs.push({ id, name });
  localStorage.setItem(FAV_KEY, JSON.stringify(favs));
  refreshFavs();
}
/** Stars (☆/★) everywhere and the count in the group list. */
function refreshFavs() {
  favOption.textContent = `★ Favorites (${favs.length})`;
  favOption.title = favs.map((f) => f.name).join(", ");
  for (const b of document.querySelectorAll("button.fav[data-id]")) {
    const on = isFav(Number(b.dataset.id));
    b.textContent = on ? "★" : "☆";
    b.classList.toggle("on", on);
    b.title = on ? "Remove from favorites" : "Add to favorites";
  }
}

// --- Form -> /api/plan -> load CZML ---
form.addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const fd = new FormData(form);
  const params = new URLSearchParams();
  for (const k of ["lat", "lon", "hours", "min_el", "max_sats"]) if (fd.get(k) !== "") params.set(k, fd.get(k));
  if (fd.get("lat") !== "" && fd.get("alt") !== "") params.set("alt", fd.get("alt"));
  if (fd.get("lat") !== "" && form.buildings.checked) {
    params.set("buildings", "1");
    if (fd.get("spot") !== "ground") params.set("spot", fd.get("spot"));
    if (["window", "balcony"].includes(fd.get("spot"))) params.set("floor", fd.get("floor") || "0");
  }
  if (fd.get("sat").trim()) params.set("sat", fd.get("sat").trim());
  else if (fd.get("group") === "favorites") {
    if (!favs.length) return setStatus("No favorites yet: click ☆ next to a satellite", true);
    params.set("sats", favs.map((f) => f.id).join(","));
  } else params.set("group", fd.get("group"));

  setStatus("");
  // A new click replaces this browser's older request (also on the server, see X-McSim-Device): only the newest counts
  planAbort?.abort();
  const abort = (planAbort = new AbortController());
  const mine = ++planSeq;
  showProgress("queue", 0, 0, "starting …");
  try {
    const data = await fetchPlan(`/api/plan?${params}`, abort.signal);
    if (mine !== planSeq) return;
    showProgress("load", 0, 0, "loading scene into Cesium …");
    await showPlan(data);
    const p = data.plan;
    setStatus(p.site ? `${p.passes.length} passes, ${p.checked} satellites checked`
      + (p.buildings != null ? ` · ${p.buildings} buildings around you (${p.buildings_source})` : "") + (p.buildings_note ? ` · ${p.buildings_note}` : "")
      + homeText(p.home)
      : "Satellite loaded");
    if (mine === planSeq) logoLoader.done();          // 100 %: short glow, the dots close into lines again
  } catch (e) {
    if (mine === planSeq && e.name !== "AbortError" && !e.superseded) setStatus(e.message, true);
    if (mine === planSeq) logoLoader.stop();
  } finally {
    if (mine === planSeq) {
      progressBox.hidden = true;
      keepViewNext = false;
    }
  }
});

/** Reads the server's NDJSON stream line by line: show progress, return the result. */
async function fetchPlan(url, signal) {
  const res = await fetch(url, { signal, headers: { "X-McSim-Device": DEVICE_ID } });
  if (!res.ok) {                                   // 400: input error as plain JSON
    const err = await res.json().catch(() => ({}));
    throw new Error(err.error || res.statusText);
  }
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buf = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += decoder.decode(value, { stream: true });
    let nl;
    while ((nl = buf.indexOf("\n")) >= 0) {        // process complete lines
      const line = buf.slice(0, nl).trim();
      buf = buf.slice(nl + 1);
      if (!line) continue;
      const msg = JSON.parse(line);
      if (msg.type === "progress") showProgress(msg.phase, msg.done, msg.total, msg.text);
      else if (msg.type === "error") throw Object.assign(new Error(msg.error), { superseded: !!msg.superseded });
      else if (msg.type === "result") return msg;
    }
  }
  throw new Error("Connection closed without a result");
}

// This browser (kept in localStorage, so all tabs of one device share it): the server lets only its newest request run
const DEVICE_ID = localStorage.getItem("mcsimDevice") || (() => {
  const id = crypto.randomUUID?.() || `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`;
  localStorage.setItem("mcsimDevice", id);
  return id;
})();
let planAbort = null, planSeq = 0;

// --- Progress display ---
const progressBox = document.getElementById("progress");
const progressBar = document.getElementById("progress-bar");
const progressText = document.getElementById("progress-text");
const PHASES = { queue: "Queue", buildings: "Buildings", tle: "Loading TLEs", passes: "Computing passes", czml: "Building orbits", load: "Display" };

// One percentage for the whole computation instead of a "busy" bar: each phase owns a share of 0–100 %
const PHASE_SPAN = { queue: [0, 0], buildings: [0, 5], tle: [5, 15], passes: [15, 90], czml: [90, 97], load: [97, 100] };
let progressPct = 0;

function showProgress(phase, done, total, text) {
  progressBox.hidden = false;
  const [a, b] = PHASE_SPAN[phase] || [progressPct, progressPct];
  const pct = total > 0 ? a + ((b - a) * done) / total : a;
  progressPct = phase === "queue" ? 0 : Math.max(progressPct, pct);   // never runs backwards within one request
  progressBar.max = 100;
  progressBar.value = progressPct;
  logoLoader.progress(progressPct);                 // the logo's orbits show it too (logo_loader.js)
  const label = PHASES[phase] || phase;
  progressText.textContent = phase === "queue" && text !== "starting …"
    ? `${label} · ${text}`
    : `${Math.round(progressPct)} % · ${label}${total > 0 ? ` ${done}/${total}` : ""}${text && total <= 0 ? ` · ${text}` : ""}`;
}

function setStatus(text, isErr = false) {
  statusEl.textContent = text;
  statusEl.className = isErr ? "err" : "";
}

// keepView: true for a recomputation that the user did not ask for as a new scene (observer placed): camera, time,
// speed and the selected satellite stay as they are. Set once by observer.js, showPlan resets it.
let keepViewNext = false;

async function showPlan({ plan, czml }) {
  const keep = keepViewNext && {
    time: viewer.clock.currentTime.clone(), animate: viewer.clock.shouldAnimate, mult: viewer.clock.multiplier,
    sel: selectedSat?.id };
  keepViewNext = false;
  currentPlan = plan;
  skyPass = null;
  pinnedPass = null;
  const ds = await Cesium.CzmlDataSource.load(czml);
  viewer.dataSources.removeAll(true);
  await viewer.dataSources.add(ds);
  viewer.clockTrackedDataSource = ds;          // take clock/timeline from the CZML "document"
  applyTracks();
  // Start at now in real time (1×): the plan begins when the server computed it, a few seconds ago
  const now = Cesium.JulianDate.now();
  const t = keep ? keep.time : now;
  if (Cesium.JulianDate.lessThan(viewer.clock.startTime, t) && Cesium.JulianDate.lessThan(t, viewer.clock.stopTime)) {
    viewer.clock.currentTime = t;
  }
  viewer.clock.shouldAnimate = keep ? keep.animate : true;
  if (keep) viewer.clock.multiplier = keep.mult;
  viewer.timeline.zoomTo(viewer.clock.startTime, viewer.clock.stopTime);

  station = ds.entities.getById("station") || null;
  updatePin();                                 // the pin gives way to the ground station
  viewer.selectedEntity = keep?.sel ? ds.entities.getById(keep.sel) : undefined;   // new scene: nothing selected
  const first = plan.passes[0] || null;
  const firstSatId = first ? first.norad_id : plan.satellites[0]?.norad_id;
  const firstSat = firstSatId ? ds.entities.getById(`sat-${firstSatId}`) : null;

  // Camera above the station; without a station above the satellite's current sub-point
  let lon = 0, lat = 0;
  if (plan.site) ({ lon, lat } = plan.site);
  else if (firstSat) {
    const c = Cesium.Cartographic.fromCartesian(firstSat.position.getValue(viewer.clock.currentTime));
    lon = Cesium.Math.toDegrees(c.longitude); lat = Cesium.Math.toDegrees(c.latitude);
  }
  if (!keep) viewer.camera.flyTo({ destination: Cesium.Cartesian3.fromDegrees(lon, lat, 14e6), duration: 1.5 });
  renderPasses(plan, ds);
  loadConditions(plan.site).then((changed) => { if (changed && currentPlan === plan) refreshEyes(); });   // conditions.js
  if (keep?.sel) tbody.querySelectorAll("tr").forEach((r) => r.classList.remove("active"));
}

// --- Pass table ---
function renderPasses(plan, ds) {
  tbody.innerHTML = "";
  document.getElementById("passes").hidden = plan.passes.length === 0;
  plan.passes.forEach((p) => {
    const tr = document.createElement("tr");
    const aos = new Date(p.aos);
    const dur = `${Math.floor(p.duration_s / 60)}:${String(p.duration_s % 60).padStart(2, "0")}`;
    const extra = p.co_orbiting ? ` (+${p.co_orbiting.length})` : "";
    tr.innerHTML = `<td><button type="button" class="fav" data-id="${p.norad_id}">☆</button>${esc(p.sat_name)}${extra}</td>
      <td>${aos.toLocaleDateString("en-GB", { day: "2-digit", month: "short" })}
          ${aos.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit", second: "2-digit" })}</td>
      <td>${dur}</td><td>${p.max_el_deg.toFixed(1)}°</td>${eyeCell(p)}`;
    tr.dataset.vis = visKey(p);
    tr._pass = p;
    tr.title = `AOS ${p.aos}  TCA ${p.tca}  LOS ${p.los} (UTC)\nAzimuth ${p.aos_az_deg}° → ${p.los_az_deg}°, max ε ${p.max_el_deg.toFixed(1)}° (ε = elevation above the horizon)`
      + (p.vis === "visible" ? `\nNaked eye: visible ${fmtTime(p.look.start.t)}–${fmtTime(p.look.end.t)}, `
         + `from ${dirName(p.look.start.az)} to ${dirName(p.look.end.az)}, highest ${p.look.max.el}° in the ${dirName(p.look.max.az)}` : "")
      + (p.co_orbiting ? `\nco-orbiting: ${p.co_orbiting.join(", ")}` : "");
    tr.addEventListener("click", () => {
      // Only select, the time stays where it is
      viewer.selectedEntity = ds.entities.getById(`sat-${p.norad_id}`);
      pinnedPass = p;                              // this pass, not just the current or next one
      tbody.querySelectorAll("tr").forEach((r) => r.classList.remove("active"));
      tr.classList.add("active");
    });
    tr.addEventListener("dblclick", () => {
      // Double-click: deliberately jump to 60 s before this pass's AOS
      viewer.clock.currentTime = Cesium.JulianDate.addSeconds(
        Cesium.JulianDate.fromIso8601(p.aos), -60, new Cesium.JulianDate());
      viewer.clock.shouldAnimate = true;
    });
    const star = tr.querySelector("button.fav");     // star: only (un)mark, no selection, no time jump
    star.addEventListener("click", (e) => { e.stopPropagation(); toggleFav(p.norad_id, p.sat_name); });
    star.addEventListener("dblclick", (e) => e.stopPropagation());
    tbody.appendChild(tr);
  });
  applyVisFilter();
  refreshFavs();
  markPast();
}

// Passes running in real time glow slightly brighter green, finished ones are grey and struck through. A long computation (100 satellites
// take minutes on the Pi) can otherwise list passes that were over before the list appeared. Checked every 5 s.
function markPast() {
  const now = Date.now();
  for (const tr of tbody.rows) {
    const p = tr._pass;
    if (!p) continue;
    const over = new Date(p.los) <= now;
    tr.classList.toggle("over", over);
    tr.classList.toggle("begun", !over && new Date(p.aos) <= now);
    tr.title = tr.title.replace(/\n\((running|over) in real time\)$/, "")
      + (over ? "\n(over in real time)" : new Date(p.aos) <= now ? "\n(running in real time)" : "");
  }
}
setInterval(markPast, 5000);

function esc(s) {
  return s.replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
}

// --- Selection: only a clicked satellite (or one picked in the pass list) counts ---
viewer.selectedEntityChanged.addEventListener((e) => {
  selectedSat = e && e.id.startsWith("sat-") ? e : null;
  if (pinnedPass && pinnedPass.norad_id !== Number(selectedSat?.id.slice(4))) pinnedPass = null;
  liveFav.dataset.id = selectedSat ? selectedSat.id.slice(4) : "";
  refreshFavs();
  showTle();
  if (!selectedSat) tbody.querySelectorAll("tr").forEach((r) => r.classList.remove("active"));
});

// --- Look angles observer -> satellite ---
const scratch = { m: new Cesium.Matrix4(), v: new Cesium.Cartesian3() };
const minEl = () => Number(form.min_el.value || 10);

/** Azimuth (from north through east), elevation, zenith angle (= 90° - elevation) and range at time t. */
function lookAngles(t) {
  const sp = selectedSat?.position?.getValue(t);
  const st = station?.position?.getValue(t);
  if (!sp || !st) return null;
  // Rotate the satellite vector into the station's local east-north-up (ENU) frame
  const enu = Cesium.Transforms.eastNorthUpToFixedFrame(st, undefined, scratch.m);
  const inv = Cesium.Matrix4.inverseTransformation(enu, enu);
  const l = Cesium.Matrix4.multiplyByPoint(inv, sp, scratch.v);
  const range = Cesium.Cartesian3.magnitude(l);
  const el = Cesium.Math.toDegrees(Math.asin(l.z / range));
  const az = (Cesium.Math.toDegrees(Math.atan2(l.x, l.y)) + 360) % 360;
  return { az, el, zen: 90 - el, range, st, sp };
}

/** Only show the line of sight while a satellite is selected and above the horizon. */
function aboveHorizon(t) {
  const a = lookAngles(t);
  return !!a && a.el >= 0;
}

// Line of sight station -> selected satellite (white dashed; orange belongs to the simulated orbit) with angle label.
// CallbackProperty: Cesium asks for the value every frame, so the line follows the timeline.
viewer.entities.add({
  id: "sightline",
  polyline: {
    show: new Cesium.CallbackProperty(aboveHorizon, false),
    positions: new Cesium.CallbackProperty((t) => {
      const a = lookAngles(t);
      return a ? [a.st, a.sp] : [];
    }, false),
    width: 2,
    arcType: Cesium.ArcType.NONE,
    material: new Cesium.PolylineDashMaterialProperty({ color: Cesium.Color.WHITE, dashLength: 12 }),
  },
  position: new Cesium.CallbackPositionProperty((t, result) => {
    const a = lookAngles(t);
    return a ? Cesium.Cartesian3.midpoint(a.st, a.sp, result || new Cesium.Cartesian3()) : undefined;
  }, false),
  label: {
    show: new Cesium.CallbackProperty(aboveHorizon, false),
    text: new Cesium.CallbackProperty((t) => {
      const a = lookAngles(t);
      return a ? `Az ${a.az.toFixed(1)}°\nZenith θ ${a.zen.toFixed(1)}° · ε ${a.el.toFixed(1)}°` : "";
    }, false),
    font: "13px sans-serif",
    fillColor: Cesium.Color.WHITE,
    outlineColor: Cesium.Color.BLACK,
    outlineWidth: 3,
    style: Cesium.LabelStyle.FILL_AND_OUTLINE,
    showBackground: true,
    backgroundColor: new Cesium.Color(0, 0, 0, 0.55),
    disableDepthTestDistance: Number.POSITIVE_INFINITY,  // label never hidden by the Earth
  },
});

// --- TLE of the selected satellite: both lines, epoch, age relative to the timeline ---
let selectedTle = null;
function showTle() {
  const id = selectedSat ? Number(selectedSat.id.slice(4)) : null;
  selectedTle = currentPlan?.satellites.find((s) => s.norad_id === id) || null;
  document.getElementById("tle-box").hidden = !selectedTle;
  if (!selectedTle) return;
  document.getElementById("tle-lines").textContent =
    `${selectedTle.name}\n${selectedTle.tle[0]}\n${selectedTle.tle[1]}`;
}
function updateTleAge(t) {
  if (!selectedTle) return;
  const ageDays = (Cesium.JulianDate.toDate(t) - new Date(selectedTle.epoch_utc)) / 86400e3;
  const ep = new Date(selectedTle.epoch_utc).toISOString().slice(0, 16).replace("T", " ");
  const el = document.getElementById("tle-epoch");
  el.textContent = `· Epoch ${ep} UTC · age ${ageDays.toFixed(1)} d`;
  el.className = Math.abs(ageDays) > 3 ? "old" : "";   // SGP4 gets less accurate every day (roughly km/day)
}

// --- Live values in the side panel, only with a selected satellite ---
const liveBox = document.getElementById("live");
const liveFav = document.getElementById("live-fav");
liveFav.addEventListener("click", () => { if (selectedSat) toggleFav(Number(selectedSat.id.slice(4)), selectedSat.name); });
refreshFavs();
viewer.clock.onTick.addEventListener((clock) => {
  const t = clock.currentTime;
  const sp = selectedSat?.position?.getValue(t);
  if (!sp) { liveBox.hidden = true; return; }
  liveBox.hidden = false;
  document.getElementById("live-sat").textContent =
    `${selectedSat.name}  ·  ${Cesium.JulianDate.toIso8601(t, 0).replace("T", " ").replace("Z", " UTC")}`;
  const carto = Cesium.Cartographic.fromCartesian(sp);
  let html = `Altitude ${(carto.height / 1000).toFixed(0)} km`;
  const a = lookAngles(t);
  if (a) {
    html = `<b title="Azimuth: compass direction, 0° = north, 90° = east">Azimuth ${a.az.toFixed(1)}°</b> · `
      + `<b title="Zenith angle θ: angle from straight up, θ = 90° − ε">Zenith θ ${a.zen.toFixed(1)}°</b>`
      + ` <span class="dim" title="Elevation ε: angle above the horizon, 0° = horizon, 90° = straight up">(ε ${a.el.toFixed(1)}°)</span><br>`
      + `Range ${(a.range / 1000).toFixed(0)} km · ${html}`
      + (a.el >= minEl() ? ` · <span class="contact">CONTACT</span>`
                         : a.el < 0 ? ` · <span class="dim">below the horizon</span>` : "");
  }
  document.getElementById("live-vals").innerHTML = html;
  updateTleAge(t);
});

// --- Sky plot: polar diagram of the pass as seen from the ground station ---
// Center = zenith, edge = horizon, north up, east right. Radius = zenith angle / 90° · R.
const SKY = { size: 260, c: 130, R: 112 };
const skyBox = document.getElementById("skyplot");
const skySvg = document.getElementById("sky-svg");
{ // Fold the sky plot to its title line by clicking the title, remembered in this browser
  const setOpen = (o) => { skyBox.classList.toggle("collapsed", !o); localStorage.setItem("skyOpen", o ? "1" : "0"); };
  setOpen(localStorage.getItem("skyOpen") !== "0");
  document.getElementById("sky-title").addEventListener("click", () => setOpen(skyBox.classList.contains("collapsed")));
}
const NS = "http://www.w3.org/2000/svg";
const isoToJd = (s) => Cesium.JulianDate.fromIso8601(s);
const fmtTime = (iso) => new Date(iso).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit", second: "2-digit" });

function skyXY(az, el) {
  const r = (Math.min(90, Math.max(0, 90 - el)) / 90) * SKY.R;
  const a = Cesium.Math.toRadians(az);
  return [SKY.c + r * Math.sin(a), SKY.c - r * Math.cos(a)];
}

/** The satellite's current pass (until 2 min after LOS), otherwise the next one. */
/** The clicked pass while it is not over yet, for this satellite. */
function pinnedFor(noradId, now) {
  if (!pinnedPass || pinnedPass.norad_id !== noradId) return null;
  if (new Date(pinnedPass.los).getTime() + 120e3 < now) { pinnedPass = null; return null; }
  return pinnedPass;
}

function pickPass(noradId, t) {
  if (!currentPlan) return null;
  const now = Cesium.JulianDate.toDate(t).getTime();
  const pin = pinnedFor(noradId, now);
  if (pin) return pin;
  return currentPlan.passes.find((p) => p.norad_id === noradId
    && new Date(p.los).getTime() + 120e3 >= now) || null;
}

/** Az/el curve of the pass, every 5 s from the same Cesium positions as the 3D view. */
function sampleTrack(p) {
  const pts = [];
  const aos = isoToJd(p.aos);
  for (let s = 0; s <= p.duration_s; s += 5) {
    const a = lookAngles(Cesium.JulianDate.addSeconds(aos, s, new Cesium.JulianDate()));
    if (a) pts.push(a);
  }
  const last = lookAngles(isoToJd(p.los));
  if (last) pts.push(last);
  return pts;
}

function svgEl(tag, attrs, text) {
  const e = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
  if (text !== undefined) e.textContent = text;
  skySvg.appendChild(e);
  return e;
}

function drawSkyplot(p) {
  skySvg.replaceChildren();
  const { c, R } = SKY;
  // Grid: horizon, el 30°, el 60°, min. elevation (dashed), axes
  for (const el of [0, 30, 60]) {
    svgEl("circle", { cx: c, cy: c, r: ((90 - el) / 90) * R, class: el ? "grid" : "horizon" });
    if (el) svgEl("text", { x: c + 3, y: c - ((90 - el) / 90) * R + 11, class: "tick" }, `${el}°`);
  }
  svgEl("circle", { cx: c, cy: c, r: ((90 - minEl()) / 90) * R, class: "minel" });
  const mask = currentPlan?.horizon_mask;
  if (mask && mask.some((m) => m > 0)) {   // nearby buildings (OSM): grey area between horizon and roof line
    const roof = mask.map((m, az) => skyXY(az + 0.5, m).join(","));
    const ground = mask.map((m, az) => skyXY(359.5 - az, 0).join(","));
    svgEl("polygon", { points: [...roof, ...ground].join(" "), class: "mask" });
  }
  svgEl("line", { x1: c, y1: c - R, x2: c, y2: c + R, class: "grid" });
  svgEl("line", { x1: c - R, y1: c, x2: c + R, y2: c, class: "grid" });
  for (const [t, x, y] of [["N", c, c - R - 5], ["E", c + R + 9, c + 4], ["S", c, c + R + 14], ["W", c - R - 9, c + 4]])
    svgEl("text", { x, y, class: "dir" }, t);
  if (skyGridBox.checked) {               // finer grid: elevation every 15°, azimuth every 30° with labels
    for (const el of [15, 45, 75]) svgEl("circle", { cx: c, cy: c, r: ((90 - el) / 90) * R, class: "grid fine" });
    for (let az = 30; az < 360; az += 30) {
      if (az % 90 === 0) continue;
      const [x, y] = skyXY(az, 0);
      svgEl("line", { x1: c, y1: c, x2: x, y2: y, class: "grid fine" });
      const [lx, ly] = skyXY(az, -7);
      svgEl("text", { x: lx, y: ly + 3, class: "tick az" }, `${az}°`);
    }
  }

  // Pass curve with AOS / TCA / LOS
  const pts = sampleTrack(p);
  if (pts.length < 2) return;
  svgEl("polyline", { points: pts.map((a) => skyXY(a.az, a.el).join(",")).join(" "), class: "track" });
  if (p.vis === "visible") {              // naked eye: the part of the pass in sunlight under a dark sky, yellow
    const vis = [], t1 = isoToJd(p.look.end.t);
    for (let t = isoToJd(p.look.start.t); Cesium.JulianDate.lessThanOrEquals(t, t1);
      t = Cesium.JulianDate.addSeconds(t, 5, new Cesium.JulianDate())) {
      const a = lookAngles(t);
      if (a) vis.push(skyXY(a.az, a.el).join(","));
    }
    if (vis.length > 1) svgEl("polyline", { points: vis.join(" "), class: "vis-part" });
  }
  const top = pts.reduce((m, a) => (a.el > m.el ? a : m), pts[0]);
  const [ax, ay] = skyXY(pts[0].az, pts[0].el);
  const [lx, ly] = skyXY(pts[pts.length - 1].az, pts[pts.length - 1].el);
  const [tx, ty] = skyXY(top.az, top.el);
  svgEl("circle", { cx: ax, cy: ay, r: 4, class: "aos" });
  // Align labels towards the center so they do not cover N/E/S/W
  const inward = (x) => (x < c ? { x: x + 7, "text-anchor": "start" } : { x: x - 7, "text-anchor": "end" });
  svgEl("text", { ...inward(ax), y: ay - 6, class: "lbl" }, `AOS ${fmtTime(p.aos)}`);
  svgEl("rect", { x: lx - 3.5, y: ly - 3.5, width: 7, height: 7, class: "los" });
  svgEl("text", { ...inward(lx), y: ly - 6, class: "lbl" }, `LOS ${fmtTime(p.los)}`);
  svgEl("circle", { cx: tx, cy: ty, r: 3, class: "tca" });
  svgEl("text", { x: tx + 6, y: ty + 4, class: "lbl tca-lbl", "text-anchor": "start" }, `max ε ${p.max_el_deg.toFixed(1)}°`);
  // Live dot, its position is set in updateSkyplot()
  svgEl("line", { id: "sky-vec", x1: c, y1: c, x2: c, y2: c, class: "vec" });   // viewing direction from the station
  svgEl("circle", { id: "sky-dot", cx: c, cy: c, r: 6, class: "dot" });

  const a = new Date(p.aos);
  const d = a.toLocaleDateString("en-GB", { day: "2-digit", month: "short" });
  const hm = a.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" });
  document.getElementById("sky-title").textContent = `${p.sat_name} · pass on ${d}, ${hm}${p === pinnedPass ? " (chosen)" : ""}`;
  document.getElementById("sky-legend").hidden = !(mask && mask.some((m) => m > 0));
}

function updateSkyplot(t) {
  if (!selectedSat || !station) { skyBox.hidden = true; skyPass = null; return; }
  const p = pickPass(Number(selectedSat.id.slice(4)), t);
  if (!p) {
    skyBox.hidden = false;
    skySvg.replaceChildren();
    document.getElementById("sky-title").textContent = `${selectedSat.name} · no pass in the time span`;
    document.getElementById("sky-now").textContent = "";
    skyPass = null;
    return;
  }
  if (p !== skyPass) { skyPass = p; drawSkyplot(p); }
  skyBox.hidden = false;
  const a = lookAngles(t);
  const dot = document.getElementById("sky-dot");
  const now = document.getElementById("sky-now");
  if (!a || a.el < 0) {               // below the horizon: no dot, only countdown/status
    if (dot) dot.style.display = "none";
    document.getElementById("sky-vec")?.style.setProperty("display", "none");
    const dt = (new Date(p.aos) - Cesium.JulianDate.toDate(t)) / 1000;
    const h = Math.floor(dt / 3600), m = Math.floor((dt % 3600) / 60), sec = Math.floor(dt % 60);
    now.textContent = dt <= 0 ? "Pass over"
      : h > 0 ? `AOS in ${h} h ${m} min` : `AOS in ${m}:${String(sec).padStart(2, "0")} min`;
    return;
  }
  const [x, y] = skyXY(a.az, a.el);
  dot.style.display = "";
  dot.setAttribute("cx", x); dot.setAttribute("cy", y);
  const vec = document.getElementById("sky-vec");
  vec.style.display = ""; vec.setAttribute("x2", x); vec.setAttribute("y2", y);
  dot.classList.toggle("contact", a.el >= minEl());
  now.textContent = `Az ${a.az.toFixed(1)}° · θ ${a.zen.toFixed(1)}° · ε ${a.el.toFixed(1)}°`;
}
viewer.clock.onTick.addEventListener((clock) => updateSkyplot(clock.currentTime));
form.min_el.addEventListener("change", () => { skyPass = null; });  // redraw the ring
const skyGridBox = document.getElementById("sky-grid");
skyGridBox.checked = localStorage.getItem("skyGrid") === "1";
skyGridBox.addEventListener("change", () => { localStorage.setItem("skyGrid", skyGridBox.checked ? "1" : ""); skyPass = null; });

// --- Naked eye: visibility per pass (computed by the server, flyby/visibility.py) and "Where to look" ---
// visible = satellite in sunlight while the Sun at the station is at least 6° below the horizon.
const visOnly = document.getElementById("vis-only");
visOnly.checked = localStorage.getItem("visOnly") === "1";
visOnly.addEventListener("change", () => { localStorage.setItem("visOnly", visOnly.checked ? "1" : ""); applyVisFilter(); });
const DIRS = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"];
const dirName = (az) => DIRS[Math.round(az / 22.5) % 16];          // 16-point compass rose
const fmtMag = (m) => `${m < 0 ? "−" : "+"}${Math.abs(m).toFixed(1)}`;

// Light pollution class, remembered in this browser; with weather, haze, Moon and twilight in conditions.js
const skyClass = document.getElementById("sky-class");
skyClass.value = localStorage.getItem("skyClass") || "suburban";
skyClass.addEventListener("change", () => { localStorage.setItem("skyClass", skyClass.value); refreshEyes(); });
const condOf = (p) => conditionsFor(p, skyClass.value, currentPlan?.site?.alt_m ?? 0);
/** Key for the filter: a visible pass that is too faint for this sky counts as not visible. */
const visKey = (p) => (p.vis === "visible" && condOf(p)?.faint) ? "faint" : (p.vis || "");
const pct = (c) => `${Math.round(c * 100)} %`;

/** Small second line of the Eye cell: the factors of the chance, and the faintest visible magnitude here. */
function factorText(c) {
  // the three factors the chance is made of (conditions.js): clouds (with rain), air (fog, haze), sky (light pollution, Moon, twilight)
  const f = c.factors;
  return [["clouds", f.clouds], ["air", f.air], ["sky", f.sky]].filter(([, v]) => v != null)
    .map(([k, v]) => `${k} ${Math.round(v * 100)}`).join(" · ") + " %";
}

/** Tooltip text for the observing conditions of a visible pass. */
function condText(c) {
  const lines = [];
  if (c.mag != null) lines.push(`Brightest magnitude ${fmtMag(c.mag)} (with the haze of the air), faintest still visible here ${fmtMag(c.limit)}`);
  else lines.push(`Faintest magnitude still visible here ${fmtMag(c.limit)} (brightness of this object unknown)`);
  lines.push(c.chance != null ? `Chance to see it: ${pct(c.chance)} = clouds ${pct(c.factors.clouds)} × air ${pct(c.factors.air)} × sky ${pct(c.factors.sky)}`
    : `Weather beyond the forecast or not loaded · air ${pct(c.factors.air)} · sky ${pct(c.factors.sky)}`);
  if (c.why.length) lines.push(`Against it: ${c.why.join(", ")}`);
  lines.push(`Air: aerosol optical depth ${c.parts.aod.toFixed(2)}${c.parts.cams ? " (CAMS forecast)" : " (assumed" + (c.parts.rh != null ? `, ${Math.round(c.parts.rh)} % humidity)` : ")")}`
    + `${c.parts.dust != null && c.parts.dust > 20 ? `, dust ${Math.round(c.parts.dust)} µg/m³` : ""}, extinction ${c.parts.k.toFixed(2)} mag per air mass`);
  lines.push(`Sky ${c.parts.sky.toFixed(1)} mag/arcsec² (light pollution, Moon, twilight)`);
  return lines.join("\n");
}

function eyeCell(p) {
  if (p.vis === "visible") {
    const c = condOf(p);
    const tip = esc(`Visible to the naked eye\n${condText(c)}`);
    if (c.faint) return `<td class="eye faint" title="${tip}">✧ faint<span class="why">${factorText(c)}</span></td>`;
    const cls = c.chance == null ? "" : c.chance < 0.2 ? " cloudy" : c.chance < 0.6 ? " fair" : "";
    // Top: brightness and chance (no "yes": the percentage says it); below, small: what the chance is made of
    const top = [c.mag != null ? fmtMag(c.mag) : null, c.chance != null ? pct(c.chance) : null].filter(Boolean).join(" · ");
    return `<td class="eye visible${cls}" title="${tip}">✦ ${top || "visible"}<span class="why">${factorText(c)}</span></td>`;
  }
  if (p.vis === "daylight") return `<td class="eye" title="Sky too bright: the Sun is less than 6° below the horizon">☀ bright sky</td>`;
  if (p.vis === "blocked") return `<td class="eye" title="Sunlit under a dark sky, but only while behind nearby buildings">houses</td>`;
  if (p.vis === "eclipsed") return `<td class="eye" title="Eclipsed: the satellite is in the Earth's shadow the whole pass (the sky is dark, but no sunlight reaches it)">● eclipsed</td>`;
  if (p.vis === "twilight") return `<td class="eye" title="Twilight: the satellite is in sunlight only while your sky is still too bright, and in the Earth's shadow once it is dark">◐ twilight</td>`;
  return "<td class=\"eye\"></td>";
}

/** Weather or sky class changed: redraw the Eye cells, the filter and "Where to look". */
function refreshEyes() {
  tbody.querySelectorAll("tr").forEach((tr) => {
    if (!tr._pass) return;
    tr.lastElementChild.outerHTML = eyeCell(tr._pass);
    tr.dataset.vis = visKey(tr._pass);
  });
  applyVisFilter();
  lookNow = undefined;                     // rebuild the box on the next clock tick
}

/** "Only visible passes": hide the other rows, count shown next to the switch. */
function applyVisFilter() {
  const rows = [...tbody.querySelectorAll("tr")];
  const n = rows.filter((r) => r.dataset.vis === "visible").length;
  rows.forEach((r) => r.classList.toggle("hidden-vis", visOnly.checked && r.dataset.vis !== "visible"));
  document.getElementById("vis-only-row").hidden = rows.length === 0;
  document.getElementById("vis-count").textContent = `(${n} of ${rows.length})`;
}

/** Pass for "Where to look": the satellite's current or next visible pass, otherwise its current or next pass. */
function lookPass(noradId, t) {
  if (!currentPlan || !station) return null;
  const now = Cesium.JulianDate.toDate(t).getTime();
  const pin = pinnedFor(noradId, now);
  if (pin) return pin;
  const open = currentPlan.passes.filter((p) => p.norad_id === noradId && p.look
    && new Date(p.vis === "visible" ? p.look.end.t : p.los).getTime() >= now);
  return open.find((p) => visKey(p) === "visible") || open[0] || null;
}

const lookBox = document.getElementById("look");
lookBox.open = localStorage.getItem("lookOpen") !== "0";          // open by default, like the user left it
lookBox.addEventListener("toggle", () => localStorage.setItem("lookOpen", lookBox.open ? "1" : "0"));
let lookNow = null;        // pass shown in "Where to look" (also used by the compass)
function countdown(s) {
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = Math.floor(s % 60);
  return h > 0 ? `${h} h ${m} min` : `${m}:${String(sec).padStart(2, "0")} min`;
}
function updateLook(t) {
  const p = selectedSat ? lookPass(Number(selectedSat.id.slice(4)), t) : null;
  lookBox.hidden = !p;
  if (p !== lookNow) {
    lookNow = p;
    if (p) {
      const d = new Date(p.look.start.t).toLocaleDateString("en-GB", { day: "2-digit", month: "short" });
      const c = condOf(p);
      document.getElementById("look-what").textContent = p.vis === "visible"
        ? `${c.faint ? "Too faint for this sky" : "Visible pass"} on ${d}${c.mag != null ? ` · brightest ${fmtMag(c.mag)} mag` : ""}`
          + `${c.chance != null && !c.faint ? ` · ${pct(c.chance)} clear` : ""}${c.why.length ? ` (${c.why.join(", ")})` : ""}`
        : p === pinnedPass
          ? `Chosen pass on ${d} is not visible: ${{ daylight: "sky too bright", eclipsed: "in the Earth's shadow", twilight: "sunlit only while the sky is too bright", blocked: "behind buildings" }[p.vis] || "not visible"}`
          : `No visible pass in the time span`;
      document.querySelector("#look-table tbody").innerHTML = p.vis !== "visible" ? "" : [
        ["Start", p.look.start], ["Highest", p.look.max], ["End", p.look.end]].map(([k, x]) =>
        `<tr><td>${k}</td><td>${fmtTime(x.t)}</td><td class="dir">${dirName(x.az)} ${x.az}°`
        + `${relDir(x.az) ? `<span class="rel">${relDir(x.az)}</span>` : ""}</td><td title="Elevation ε above the horizon (0° = horizon, 90° = straight up)">ε ${x.el}°</td></tr>`).join("");
    }
  }
  if (!p) return;
  const now = Cesium.JulianDate.toDate(t).getTime();
  const el = document.getElementById("look-count");
  if (p.vis !== "visible") {
    const why = { daylight: "sky too bright", eclipsed: "in the Earth's shadow", twilight: "sunlit only while the sky is too bright", blocked: "behind buildings" }[p.vis] || "not visible";
    const dt = (new Date(p.aos) - now) / 1000;
    el.textContent = `· next pass ${dt > 0 ? `in ${countdown(dt)}` : "now"}, but ${why}`;
    el.className = "not";
    return;
  }
  const t0 = new Date(p.look.start.t).getTime(), t1 = new Date(p.look.end.t).getTime();
  if (now < t0) {
    const rel = relDir(p.look.start.az);
    el.textContent = `· look ${dirName(p.look.start.az)}${rel ? ` (${rel})` : ""} in ${countdown((t0 - now) / 1000)}`;
    el.className = "";
  } else {
    el.textContent = `· visible now, ${countdown((t1 - now) / 1000)} left, ends ${dirName(p.look.end.az)}`;
    el.className = "now";
  }
}
viewer.clock.onTick.addEventListener((clock) => updateLook(clock.currentTime));

// --- Compass at the ground station: horizon ring, N/E/S/W and the viewing direction (az/el) to the selected
// satellite as an arrow. Helps to find the object in the sky ("naked eye"). Positions follow the station.
const compassBox = document.getElementById("compass");
const eciBox = document.getElementById("eci");
eciBox.checked = localStorage.getItem("eciAxes") !== "0";
eciBox.addEventListener("change", () => localStorage.setItem("eciAxes", eciBox.checked ? "1" : "0"));

// --- Earth-centered inertial frame (TEME, like the orbit view): X to the vernal equinox, Z to the north pole.
// The axes stand still in space, the Earth turns below them (sidereal time).
{
  const R = 1.9 * Cesium.Ellipsoid.WGS84.maximumRadius, m = new Cesium.Matrix3();
  const show = new Cesium.CallbackProperty(() => eciBox.checked, false);
  const fixed = (t, v) => {
    Cesium.Transforms.computeTemeToPseudoFixedMatrix(t, m);
    return Cesium.Matrix3.multiplyByVector(m, v, new Cesium.Cartesian3());
  };
  for (const [id, v, color, txt] of [
    ["x", new Cesium.Cartesian3(R, 0, 0), Cesium.Color.fromCssColorString("#ff6b6b"), "X ♈ vernal equinox"],
    ["y", new Cesium.Cartesian3(0, R, 0), Cesium.Color.fromCssColorString("#6bff8f"), "Y"],
    ["z", new Cesium.Cartesian3(0, 0, R), Cesium.Color.fromCssColorString("#6bb5ff"), "Z north pole"]]) {
    viewer.entities.add({ id: `eci-${id}`, name: `ECI axis ${txt}`,
      polyline: { show, width: 9, arcType: Cesium.ArcType.NONE, material: new Cesium.PolylineArrowMaterialProperty(color),
        positions: new Cesium.CallbackProperty((t) => [Cesium.Cartesian3.ZERO, fixed(t, v)], false) },
      position: new Cesium.CallbackPositionProperty((t) => fixed(t, Cesium.Cartesian3.multiplyByScalar(v, 1.08, new Cesium.Cartesian3())), false),
      label: { show, text: txt, font: "bold 13px sans-serif", fillColor: color, outlineWidth: 3,
               style: Cesium.LabelStyle.FILL_AND_OUTLINE } });
  }
}
compassBox.checked = localStorage.getItem("compass") !== "0";
compassBox.addEventListener("change", () => localStorage.setItem("compass", compassBox.checked ? "1" : "0"));
{
  // Arm length scales with the zoom: about a tenth of the camera's distance to the station (2 km to 1500 km)
  let L = 300e3;
  const local = (t, e, n, u) => {                    // point in the station's east-north-up frame → Earth-fixed
    const st = station?.position?.getValue(t);
    if (!st) return null;
    const m = Cesium.Transforms.eastNorthUpToFixedFrame(st);
    return Cesium.Matrix4.multiplyByPoint(m, new Cesium.Cartesian3(e, n, u), new Cesium.Cartesian3());
  };
  viewer.scene.preRender.addEventListener((scene, t) => {
    const st = station?.position?.getValue(t);
    if (st) L = Cesium.Math.clamp(Cesium.Cartesian3.distance(viewer.camera.positionWC, st) * 0.1, 2e3, 1.5e6);
  });
  const on = new Cesium.CallbackProperty(() => compassBox.checked && !!station, false);
  const white = Cesium.Color.WHITE.withAlpha(0.85);
  viewer.entities.add({ id: "cmp-ring", polyline: { show: on, width: 1.5, arcType: Cesium.ArcType.NONE,
    material: white.withAlpha(0.6), positions: new Cesium.CallbackProperty((t) => {
      const pts = [];
      for (let a = 0; a <= 360; a += 10) {
        const p = local(t, L * Math.sin(Cesium.Math.toRadians(a)), L * Math.cos(Cesium.Math.toRadians(a)), L / 150);
        if (p) pts.push(p);
      }
      return pts;
    }, false) } });
  for (const [txt, e, n] of [["N", 0, 1], ["E", 1, 0], ["S", 0, -1], ["W", -1, 0]]) {
    viewer.entities.add({ id: `cmp-${txt}`,
      polyline: { show: on, width: txt === "N" ? 8 : 6, arcType: Cesium.ArcType.NONE,
        material: new Cesium.PolylineArrowMaterialProperty(txt === "N" ? Cesium.Color.RED.withAlpha(0.9) : white),
        positions: new Cesium.CallbackProperty((t) => {
          const a = local(t, 0, 0, L / 150), b = local(t, e * L, n * L, L / 150);
          return a && b ? [a, b] : [];
        }, false) },
      position: new Cesium.CallbackPositionProperty((t) => local(t, e * L * 1.15, n * L * 1.15, L / 150) || undefined, false),
      label: { show: on, text: txt, font: "bold 14px sans-serif", fillColor: Cesium.Color.WHITE, outlineWidth: 3,
               style: Cesium.LabelStyle.FILL_AND_OUTLINE, disableDepthTestDistance: Number.POSITIVE_INFINITY } });
  }
  // Viewing direction: arrow from the station towards the selected satellite (unit vector from az/el), with the values
  const dir = (t, k) => {
    const a = lookAngles(t);
    if (!a) return null;
    const az = Cesium.Math.toRadians(a.az), el = Cesium.Math.toRadians(a.el);
    return local(t, k * L * Math.sin(az) * Math.cos(el), k * L * Math.cos(az) * Math.cos(el), k * L * Math.sin(el) + L / 150);
  };
  viewer.entities.add({ id: "cmp-view", name: "Viewing direction from the ground station",
    polyline: { show: new Cesium.CallbackProperty(() => compassBox.checked && !!station && !!selectedSat, false),
      width: 10, arcType: Cesium.ArcType.NONE,
      material: new Cesium.PolylineArrowMaterialProperty(Cesium.Color.fromCssColorString("#5dff7a")),
      positions: new Cesium.CallbackProperty((t) => {
        const a = local(t, 0, 0, L / 150), b = dir(t, 1.6);
        return a && b ? [a, b] : [];
      }, false) },
    position: new Cesium.CallbackPositionProperty((t) => dir(t, 1.8) || undefined, false),
    label: { show: new Cesium.CallbackProperty(() => compassBox.checked && !!station && !!selectedSat, false),
      text: new Cesium.CallbackProperty((t) => {
        const a = lookAngles(t);
        return a ? `Az ${a.az.toFixed(0)}° · ε ${a.el.toFixed(0)}°${a.el < 0 ? " (below horizon)" : ""}` : "";
      }, false), font: "12px sans-serif", fillColor: Cesium.Color.fromCssColorString("#5dff7a"), outlineWidth: 3,
      style: Cesium.LabelStyle.FILL_AND_OUTLINE, disableDepthTestDistance: Number.POSITIVE_INFINITY } });

  // Where to look (naked eye): start, highest point and end of the visible pass as dashed yellow rays
  const yellow = Cesium.Color.fromCssColorString("#ffd166");
  const lookOn = new Cesium.CallbackProperty(() => compassBox.checked && !!station && !!selectedSat
    && lookNow?.vis === "visible", false);
  const ray = (t, x, k) => {
    const az = Cesium.Math.toRadians(x.az), el = Cesium.Math.toRadians(x.el);
    return local(t, k * L * Math.sin(az) * Math.cos(el), k * L * Math.cos(az) * Math.cos(el), k * L * Math.sin(el) + L / 150);
  };
  for (const [key, txt] of [["start", "Start"], ["max", "Highest"], ["end", "End"]]) {
    viewer.entities.add({ id: `cmp-look-${key}`, name: `Where to look: ${txt}`,
      polyline: { show: lookOn, width: 2.5, arcType: Cesium.ArcType.NONE,
        material: new Cesium.PolylineDashMaterialProperty({ color: yellow, dashLength: 10 }),
        positions: new Cesium.CallbackProperty((t) => {
          const x = lookNow?.look?.[key], a = local(t, 0, 0, L / 150), b = x && ray(t, x, 1.3);
          return a && b ? [a, b] : [];
        }, false) },
      position: new Cesium.CallbackPositionProperty((t) => {
        const x = lookNow?.look?.[key];
        return (x && ray(t, x, 1.4)) || undefined;
      }, false),
      label: { show: lookOn, font: "12px sans-serif", fillColor: yellow, outlineWidth: 3,
        style: Cesium.LabelStyle.FILL_AND_OUTLINE, disableDepthTestDistance: Number.POSITIVE_INFINITY,
        text: new Cesium.CallbackProperty(() => {
          const x = lookNow?.look?.[key];
          return x ? `${txt} ${fmtTime(x.t)} · ${dirName(x.az)} ${x.el}°` : "";
        }, false) } });
  }
}

// --- Location pin: the lat/lon fields are the source, the pin on the map shows them ---
// Set it: click the pin button, then click on the map; or drag the pin onto the map; or right-click on the globe.
// Small pin as an SVG image, drawn at twice the size for sharp edges and shown at 16 × 23 px.
const pinBtn = document.getElementById("pin");
const pinLabel = pinBtn.querySelector("span");
const PIN_SVG = "<svg xmlns='http://www.w3.org/2000/svg' width='48' height='68' viewBox='0 0 24 34'>"
  + "<path d='M12 1.5A10.5 10.5 0 0 0 1.5 12c0 7.8 10.5 20.5 10.5 20.5S22.5 19.8 22.5 12A10.5 10.5 0 0 0 12 1.5z'"
  + " fill='#e61e1e' stroke='white' stroke-width='1.6'/><circle cx='12' cy='12' r='3.8' fill='white'/></svg>";
const pinEntity = viewer.entities.add({
  id: "pin", name: "Selected location", show: false,
  billboard: {
    image: `data:image/svg+xml;charset=utf-8,${encodeURIComponent(PIN_SVG)}`,
    width: 16, height: 23,
    verticalOrigin: Cesium.VerticalOrigin.BOTTOM,          // the tip of the pin sits on the location
  },
});

/** Shows the pin where the lat/lon fields point. Hidden when a field is empty or out of range, and while it stands
 *  on the computed ground station (the red point with its label marks the place then). */
function updatePin() {
  const lat = parseFloat(form.lat.value), lon = parseFloat(form.lon.value);
  const ok = Number.isFinite(lat) && Number.isFinite(lon) && Math.abs(lat) <= 90 && Math.abs(lon) <= 180;
  const site = currentPlan?.site;
  const atStation = !!site && Math.abs(site.lat - lat) < 1e-4 && Math.abs(site.lon - lon) < 1e-4;
  pinEntity.show = ok && !atStation;
  if (ok) {
    pinEntity.position = Cesium.Cartesian3.fromDegrees(lon, lat);
    pinEntity.description = `lat ${lat.toFixed(4)}°, lon ${lon.toFixed(4)}°`;
  }
}

/** Screen position (CSS pixels on the canvas) -> lat/lon fields + pin. false if the click missed the Earth. */
function setLocationAt(screenPos, height = true) {
  const cart = viewer.camera.pickEllipsoid(screenPos);   // point on the WGS84 ellipsoid under the cursor
  if (!cart) return false;
  const c = Cesium.Cartographic.fromCartesian(cart);
  form.lat.value = Cesium.Math.toDegrees(c.latitude).toFixed(4);
  form.lon.value = Cesium.Math.toDegrees(c.longitude).toFixed(4);
  if (height) lookupHeight(Cesium.Math.toDegrees(c.latitude), Cesium.Math.toDegrees(c.longitude));   // observer.js
  updatePin();
  setStatus(`Location set · press "Compute passes"`);
  return true;
}

// Click mode: the next left click on the map sets the location. The viewer's own left click (select an entity)
// is put aside for that one click, so it does not select a satellite at the same time.
const clickHandler = viewer.screenSpaceEventHandler;
let savedLeftClick = null;
function armPin(on) {
  if (on === !!savedLeftClick) return;
  if (on) {
    savedLeftClick = clickHandler.getInputAction(Cesium.ScreenSpaceEventType.LEFT_CLICK) || (() => {});
    clickHandler.setInputAction((click) => { if (setLocationAt(click.position)) armPin(false); },
      Cesium.ScreenSpaceEventType.LEFT_CLICK);
  } else {
    clickHandler.setInputAction(savedLeftClick, Cesium.ScreenSpaceEventType.LEFT_CLICK);
    savedLeftClick = null;
  }
  pinBtn.classList.toggle("armed", on);
  viewer.container.classList.toggle("pin-armed", on);
  pinLabel.textContent = on ? "Click on the map … (Esc cancels)" : "Set location on map";
}
pinBtn.addEventListener("click", () => armPin(!savedLeftClick));
document.addEventListener("keydown", (e) => { if (e.key === "Escape") armPin(false); });

// Drag and drop: drag the pin button onto the map
let pinDragging = false;
pinBtn.addEventListener("dragstart", (e) => {
  pinDragging = true;
  e.dataTransfer.setData("text/plain", "pin");
  e.dataTransfer.effectAllowed = "copy";
});
pinBtn.addEventListener("dragend", () => { pinDragging = false; });
viewer.container.addEventListener("dragover", (e) => {
  if (!pinDragging) return;
  e.preventDefault();                  // allows the drop here
  e.dataTransfer.dropEffect = "copy";
});
viewer.container.addEventListener("drop", (e) => {
  if (!pinDragging) return;
  e.preventDefault();
  const r = viewer.scene.canvas.getBoundingClientRect();
  setLocationAt(new Cesium.Cartesian2(e.clientX - r.left, e.clientY - r.top));
  armPin(false);
});

// Right-click on the globe: shortcut, sets the location directly
new Cesium.ScreenSpaceEventHandler(viewer.scene.canvas).setInputAction(
  (click) => setLocationAt(click.position), Cesium.ScreenSpaceEventType.RIGHT_CLICK);

// ✕: no location, only satellites (no passes)
document.getElementById("pin-clear").addEventListener("click", () => {
  form.lat.value = form.lon.value = "";
  armPin(false);
  updatePin();
});
form.lat.addEventListener("input", updatePin);
form.lon.addEventListener("input", updatePin);
updatePin();

// Version in the header under the logo: one source, flyby/__init__.py (__version__), served as /api/version
fetch("/api/version").then((r) => (r.ok ? r.json() : null)).then((d) => {
  if (d?.version) document.getElementById("version").textContent = "v" + d.version;
}).catch(() => {});
