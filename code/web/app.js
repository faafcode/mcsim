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
viewer.scene.globe.preloadSiblings = false;   // no neighbour tiles "just in case" (default, explicit here)
const basemapSel = document.getElementById("basemap");
const applyBasemap = () => { osmLayer.show = basemapSel.value === "osm"; };
basemapSel.addEventListener("change", applyBasemap);
applyBasemap();

const form = document.getElementById("form");
const statusEl = document.getElementById("status");
const tbody = document.querySelector("#passes tbody");
let station = null;      // ground station entity
let selectedSat = null;  // only set while the user has a satellite selected
let currentPlan = null;  // last answer from /api/plan
let skyPass = null;      // pass currently shown in the sky plot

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
  if (fd.get("sat").trim()) params.set("sat", fd.get("sat").trim());
  else if (fd.get("group") === "favorites") {
    if (!favs.length) return setStatus("No favorites yet: click ☆ next to a satellite", true);
    params.set("sats", favs.map((f) => f.id).join(","));
  } else params.set("group", fd.get("group"));

  setStatus("");
  showProgress("queue", 0, 0, "starting …");
  form.querySelector("button").disabled = true;
  try {
    const data = await fetchPlan(`/api/plan?${params}`);
    showProgress("load", 0, 0, "loading scene into Cesium …");
    await showPlan(data);
    const p = data.plan;
    setStatus(p.site ? `${p.passes.length} passes, ${p.checked} satellites checked` : "Satellite loaded");
  } catch (e) {
    setStatus(e.message, true);
  } finally {
    progressBox.hidden = true;
    form.querySelector("button").disabled = false;
  }
});

/** Reads the server's NDJSON stream line by line: show progress, return the result. */
async function fetchPlan(url) {
  const res = await fetch(url);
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
      else if (msg.type === "error") throw new Error(msg.error);
      else if (msg.type === "result") return msg;
    }
  }
  throw new Error("Connection closed without a result");
}

// --- Progress display ---
const progressBox = document.getElementById("progress");
const progressBar = document.getElementById("progress-bar");
const progressText = document.getElementById("progress-text");
const PHASES = { queue: "Queue", tle: "Loading TLEs", passes: "Computing passes", czml: "Building orbits", load: "Display" };

function showProgress(phase, done, total, text) {
  progressBox.hidden = false;
  if (total > 0) {                     // known amount: real bar
    progressBar.max = total;
    progressBar.value = done;
    progressText.textContent = `${PHASES[phase] || phase}: ${done}/${total} (${Math.round((100 * done) / total)} %)`
      + (text ? ` · ${text}` : "");
  } else {                             // unknown duration: bar without value = "busy" animation
    progressBar.removeAttribute("value");
    progressText.textContent = `${PHASES[phase] || phase}${text ? ` · ${text}` : ""}`;
  }
}

function setStatus(text, isErr = false) {
  statusEl.textContent = text;
  statusEl.className = isErr ? "err" : "";
}

async function showPlan({ plan, czml }) {
  currentPlan = plan;
  skyPass = null;
  const ds = await Cesium.CzmlDataSource.load(czml);
  viewer.dataSources.removeAll(true);
  await viewer.dataSources.add(ds);
  viewer.clockTrackedDataSource = ds;          // take clock/timeline from the CZML "document"
  // Start at now in real time (1×): the plan begins when the server computed it, a few seconds ago
  const now = Cesium.JulianDate.now();
  if (Cesium.JulianDate.lessThan(viewer.clock.startTime, now) && Cesium.JulianDate.lessThan(now, viewer.clock.stopTime)) {
    viewer.clock.currentTime = now;
  }
  viewer.clock.shouldAnimate = true;
  viewer.timeline.zoomTo(viewer.clock.startTime, viewer.clock.stopTime);

  station = ds.entities.getById("station") || null;
  updatePin();                                 // the pin gives way to the ground station
  viewer.selectedEntity = undefined;           // new scene: nothing selected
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
  viewer.camera.flyTo({ destination: Cesium.Cartesian3.fromDegrees(lon, lat, 14e6), duration: 1.5 });
  renderPasses(plan, ds);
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
      <td>${dur}</td><td>${p.max_el_deg.toFixed(1)}°</td>`;
    tr.title = `AOS ${p.aos}  TCA ${p.tca}  LOS ${p.los} (UTC)\nAzimuth ${p.aos_az_deg}° → ${p.los_az_deg}°`
      + (p.co_orbiting ? `\nco-orbiting: ${p.co_orbiting.join(", ")}` : "");
    tr.addEventListener("click", () => {
      // Only select, the time stays where it is
      viewer.selectedEntity = ds.entities.getById(`sat-${p.norad_id}`);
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
  refreshFavs();
}

function esc(s) {
  return s.replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
}

// --- Selection: only a clicked satellite (or one picked in the pass list) counts ---
viewer.selectedEntityChanged.addEventListener((e) => {
  selectedSat = e && e.id.startsWith("sat-") ? e : null;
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
      return a ? `Az ${a.az.toFixed(1)}°\nZenith ${a.zen.toFixed(1)}°` : "";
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
    html = `<b>Azimuth ${a.az.toFixed(1)}°</b> · <b>Zenith ${a.zen.toFixed(1)}°</b>`
      + ` <span class="dim">(El ${a.el.toFixed(1)}°)</span><br>`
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
const NS = "http://www.w3.org/2000/svg";
const isoToJd = (s) => Cesium.JulianDate.fromIso8601(s);
const fmtTime = (iso) => new Date(iso).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit", second: "2-digit" });

function skyXY(az, el) {
  const r = (Math.min(90, Math.max(0, 90 - el)) / 90) * SKY.R;
  const a = Cesium.Math.toRadians(az);
  return [SKY.c + r * Math.sin(a), SKY.c - r * Math.cos(a)];
}

/** The satellite's current pass (until 2 min after LOS), otherwise the next one. */
function pickPass(noradId, t) {
  if (!currentPlan) return null;
  const now = Cesium.JulianDate.toDate(t).getTime();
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
  svgEl("line", { x1: c, y1: c - R, x2: c, y2: c + R, class: "grid" });
  svgEl("line", { x1: c - R, y1: c, x2: c + R, y2: c, class: "grid" });
  for (const [t, x, y] of [["N", c, c - R - 5], ["E", c + R + 9, c + 4], ["S", c, c + R + 14], ["W", c - R - 9, c + 4]])
    svgEl("text", { x, y, class: "dir" }, t);

  // Pass curve with AOS / TCA / LOS
  const pts = sampleTrack(p);
  if (pts.length < 2) return;
  svgEl("polyline", { points: pts.map((a) => skyXY(a.az, a.el).join(",")).join(" "), class: "track" });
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
  svgEl("text", { x: tx + 6, y: ty + 4, class: "lbl tca-lbl", "text-anchor": "start" }, `max ${p.max_el_deg.toFixed(1)}°`);
  // Live dot, its position is set in updateSkyplot()
  svgEl("circle", { id: "sky-dot", cx: c, cy: c, r: 6, class: "dot" });

  const d = new Date(p.aos).toLocaleDateString("en-GB", { day: "2-digit", month: "short" });
  document.getElementById("sky-title").textContent = `${p.sat_name} · pass on ${d}`;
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
    const dt = (new Date(p.aos) - Cesium.JulianDate.toDate(t)) / 1000;
    const h = Math.floor(dt / 3600), m = Math.floor((dt % 3600) / 60), sec = Math.floor(dt % 60);
    now.textContent = dt <= 0 ? "Pass over"
      : h > 0 ? `AOS in ${h} h ${m} min` : `AOS in ${m}:${String(sec).padStart(2, "0")} min`;
    return;
  }
  const [x, y] = skyXY(a.az, a.el);
  dot.style.display = "";
  dot.setAttribute("cx", x); dot.setAttribute("cy", y);
  dot.classList.toggle("contact", a.el >= minEl());
  now.textContent = `Az ${a.az.toFixed(1)}° · Zenith ${a.zen.toFixed(1)}°`;
}
viewer.clock.onTick.addEventListener((clock) => updateSkyplot(clock.currentTime));
form.min_el.addEventListener("change", () => { skyPass = null; });  // redraw the ring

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
function setLocationAt(screenPos) {
  const cart = viewer.camera.pickEllipsoid(screenPos);   // point on the WGS84 ellipsoid under the cursor
  if (!cart) return false;
  const c = Cesium.Cartographic.fromCartesian(cart);
  form.lat.value = Cesium.Math.toDegrees(c.latitude).toFixed(4);
  form.lon.value = Cesium.Math.toDegrees(c.longitude).toFixed(4);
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

// On load, compute once with the default values
form.requestSubmit();
