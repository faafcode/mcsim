// Control room in McSim Lab: green panel, 1 Hz polling, sign-in with callsign, sign of life ("Don't Panic!"),
// control log, next passes, clock sync, plus the simulated orbit (orange) next to the TLE orbit
// (light blue dashed, same color as the orbits of the pass list) in Cesium. Orbit view and ORBIT tab: mcc_orbit.js.
// Talks only to the mc-sim server (/api/mcc/...), never directly to Yamcs. Uses viewer, form and selectedSat from app.js.
"use strict";

const mcc = {
  view: null,
  token: sessionStorage.getItem("mccToken") || "",   // per browser tab: whoever is in control keeps it on reload
  callsign: localStorage.getItem("mccCallsign") || "", // callsign, remembered for all tabs
  title: document.title,                              // tab title, blinks during the sign-of-life check
  ctlogKey: "",        // last drawn control log (redraw only on change)
  visitorKey: "",      // last drawn visitor list
  passKey: "",         // last drawn pass list
  since: 0,            // last log line read
  timer: null,
  st: null,            // last response from /api/mcc/state
  lastNorad: null,
  orb: null,           // loaded orbit points: {version, norad, t0}
  orbLoading: false,
};
const mccWrap = document.getElementById("mcc-wrap");

// Visitor list: a random id per browser tab and the callsign remembered in this browser, no IP addresses
const MCC_VISITOR = sessionStorage.getItem("mccVisitor") || (() => {
  const id = Array.from(crypto.getRandomValues(new Uint8Array(12)), (b) => b.toString(16).padStart(2, "0")).join("");
  sessionStorage.setItem("mccVisitor", id);
  return id;
})();

async function mccApi(path, body) {
  const r = await fetch(`/api/mcc/${path}`, {
    method: body === undefined ? "GET" : "POST",
    headers: { "Content-Type": "application/json", "X-MCC-Token": mcc.token, "X-MCC-Visitor": MCC_VISITOR,
               "X-MCC-Callsign": MCC_CALLSIGN.test(mcc.callsign) ? mcc.callsign : "" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const d = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(d.error || `HTTP ${r.status}`);
  return d;
}

// Callsign from the input field: 2–12 characters A–Z, 0–9, - or _ (the server checks the same way)
const MCC_CALLSIGN = /^[A-Z0-9][A-Z0-9_-]{1,11}$/;
function mccCallsign() {
  const input = mcc.view.ctl.querySelector('[data-a="callsign"]');
  const cs = input.value.trim().toUpperCase();
  if (!MCC_CALLSIGN.test(cs)) {
    mcc.view.log("✗ Enter a callsign first (2 to 12 characters: A–Z, 0–9, - or _), then take control");
    input.focus();
    return null;
  }
  mcc.callsign = cs;
  localStorage.setItem("mccCallsign", cs);
  return cs;
}

// Command actions, errors end up in the panel log
async function mccDo(path, body = {}) {
  try {
    const d = await mccApi(path, body);
    if (d.token) { mcc.token = d.token; sessionStorage.setItem("mccToken", d.token); }
    mccPoll();
  } catch (e) {
    mcc.view.log(`✗ ${e.message}`);
  }
}

// Scenario from the current selection: selected satellite + ground station from the form.
// The simulation starts at the time of the Cesium clock (bottom left), without a jump. ⏭ Pass goes to the pass.
// Allowed is 1 day back to 7 days ahead, hence a small margin to the limits.
function mccScenario() {
  if (!selectedSat) return null;
  const lat = parseFloat(form.lat.value), lon = parseFloat(form.lon.value);
  if (!Number.isFinite(lat) || !Number.isFinite(lon)) return null;
  const now = Date.now() / 1000, t = Cesium.JulianDate.toDate(viewer.clock.currentTime).getTime() / 1000;
  return { norad: Number(selectedSat.id.slice(4)), lat, lon, min_el: Number(form.min_el.value || 10),
           time: Math.min(Math.max(t, now - 86400 + 60), now + 7 * 86400 - 60) };
}

// If exactly this satellite over this station is already in the simulator, it is not reloaded: whoever takes
// control (again) carries on with the running simulation, including burns, time and speed.
function mccSameAsLoaded(sc, sim = mcc.st?.sim) {
  const sat = sim?.satellite, sta = sim?.station;
  return !!(sc && sat && sat.norad === sc.norad && Math.abs(sta.lat - sc.lat) < 1e-4 && Math.abs(sta.lon - sc.lon) < 1e-4);
}

// Button "Command this satellite" in the overview: open the control room and load the satellite.
// If the controls are free, you take them; if someone else is in control, you join the queue with this satellite.
async function mccTake() {
  const sc = mccScenario();
  if (mccWrap.hidden) mccOpen();
  if (!sc) return mcc.view.log("✗ Enter latitude and longitude of the ground station first (form at the top)");
  mcc.view.log(`Loading ${selectedSat.name} …`);          // immediate feedback, loading can take a few seconds
  try {
    const st = await mccApi(`state?since=${mcc.since}`);
    if (st.session.role !== "operator") {
      const cs = mccCallsign();
      if (!cs) return;
      await mccDo("enter", { scenario: mccSameAsLoaded(sc, st.sim) ? null : sc, callsign: cs });
      if (st.session.occupied) mcc.view.log("Someone else is in control. You are waiting in the queue with this satellite.");
    } else if (mccSameAsLoaded(sc, st.sim)) {
      mcc.view.log(st.sim.contact ? "Already loaded and in a pass: send commands below"
                                  : "Already loaded: ⏭ Pass fast-forwards to shortly before the next pass");
    } else await mccDo("scenario", sc);
  } catch (e) {
    mcc.view.log(`✗ ${e.message}`);
  }
}

function mccBuild() {
  mccWrap.innerHTML = "<div></div>";
  mcc.view = new MccView(mccWrap.firstElementChild, {
    onCommand: (name, args) => mccDo("command", { name, args }),
    onClose: mccClose,
    onTab: (t) => { if (t === "orbit" && mcc.st?.sim?.satellite) mccOvFetch(); },
  });
  mcc.view.ctl.innerHTML = `
    <div class="line"><span class="who grow"></span>
      <button data-a="yamcs" hidden title="Yamcs web interface in its own tab (only on this computer)">Yamcs ↗</button>
      <input data-a="callsign" class="cs" maxlength="12" placeholder="Callsign" autocomplete="off" spellcheck="false"
        title="Your operator callsign, e.g. OPERATOR or OPS-1. Shown in the control log and in Yamcs with every command.">
      <button data-a="enter"></button><button data-a="leave"></button></div>
    <div class="line"><span class="sat grow"></span><button data-a="load"></button></div>
    <div class="line op"><span class="dim">Speed</span>
      ${[0, 1, 10, 60, 300].map((s) => `<button data-speed="${s}">${s ? s + "×" : "⏸"}</button>`).join("")}
      <button data-a="reset" title="Satellite and orbit back to the TLE. Time and speed stay.">Reset</button>
      <button data-a="initial" title="Ground truth: time now, speed 1×, satellite fresh from the current TLE, on-board state fresh">Initial state</button>
      <label title="No effect yet, comes in a later step"><input type="checkbox" data-a="anom"> Anomalies</label></div>
    <div class="line op"><span class="dim">Time</span>
      <button data-a="prev" title="Rewind to the previous pass (60 s before AOS). The on-board state stays.">⏮ Pass</button>
      <button data-a="aos" title="Fast-forward to 60 s before the next pass">⏭ Pass</button>
      <input type="datetime-local" data-a="when" title="Date and time in UTC, 1 day back to 7 days ahead">
      <span class="dim">UTC</span>
      <button data-a="go" title="Set the simulation time to the time entered">Go</button>
      <button data-a="now" title="Real time: time now and speed 1× (like the small clock on the Cesium clock)">Now</button></div>
    <div class="line clock"><span class="sim"></span><span class="cd"></span></div>
    <div class="line tz dim"></div>
    <div class="line view"><span class="dim">View</span>
      <label title="Cesium inertial: only this satellite's orbit as an ellipse, the Earth turns below it. Ground station, ground track and line of sight stay. Changes only your view."><input type="checkbox" data-a="orbview"> <span>Orbit view</span></label>
      <label title="Perigee, apogee, line of nodes, equatorial plane, inclination and velocity as lines with values (only in the orbit view)"><input type="checkbox" data-a="orbpar"> <span>Show orbit parameters</span></label></div>
    <details class="passes" open hidden title="These passes belong to the simulated orbit (orange in Cesium). It changes with every burn. The pass list on the left uses the TLE orbit (catalog) instead.">
      <summary><span class="h">Next passes</span><span class="hint">simulated orbit (orange) · UTC</span></summary><div class="list"></div><div class="note"></div></details>
    <details class="ctlog" hidden><summary></summary><div class="list"></div></details>
    <details class="visitors" hidden><summary></summary><div class="list"></div></details>`;
  const cs = mcc.view.ctl.querySelector('[data-a="callsign"]');
  cs.value = mcc.callsign;
  cs.addEventListener("keydown", (e) => { if (e.key === "Enter") mccEnter(); });

  // Sign-of-life check: appears above everything after 20 min without an action, until you answer or are signed out
  const dlg = document.createElement("div");
  dlg.className = "mcc-alive";
  dlg.hidden = true;
  dlg.innerHTML = `<div class="box" role="alertdialog" aria-labelledby="mcc-alive-q">
      <div class="q" id="mcc-alive-q">Sign of life?</div>
      <div class="txt"></div>
      <button type="button" class="dp" title="Confirms that you are still in control">Don't Panic!</button>
      <div class="dim">Still here. Towel at the ready.</div>
      <div class="cd"></div></div>`;
  dlg.querySelector(".dp").addEventListener("click", () => {
    dlg.hidden = true;                 // gone at once; if the server refuses, the next check shows it again
    document.title = mcc.title;
    mccDo("alive");
  });
  mcc.view.root.appendChild(dlg);
  mcc.alive = dlg;

  // Click on an upcoming pass: simulation time to 60 s before its AOS (only for the person in control)
  mcc.view.ctl.querySelector(".passes .list").addEventListener("click", (e) => {
    const row = e.target.closest(".pr[data-aos]");
    if (!row || mcc.st?.session.role !== "operator") return;
    delete mcc.view.ctl.querySelector('[data-a="when"]').dataset.dirty;
    mccDo("clock", { time: Number(row.dataset.aos) - 60 });
  });
  const when = mcc.view.ctl.querySelector('[data-a="when"]');
  when.addEventListener("input", () => { when.dataset.dirty = "1"; });       // do not overwrite the input with the clock
  when.addEventListener("keydown", (e) => { if (e.key === "Enter") mccSetTime(); });
  mcc.view.ctl.addEventListener("click", (e) => {
    const b = e.target.closest("button, input");
    if (!b) return;
    if (b.dataset.speed) return mccDo("clock", { speed: Number(b.dataset.speed) });
    if (["prev", "aos", "now", "initial"].includes(b.dataset.a)) delete when.dataset.dirty;
    switch (b.dataset.a) {
      case "enter": return mccEnter();
      case "leave": return mccDo("leave");
      case "load": {
        const sc = mccScenario();
        return sc ? mccDo("scenario", sc) : mcc.view.log("✗ Enter a location and select a satellite first");
      }
      case "aos": return mccDo("clock", { jump: "next_aos" });
      case "prev": return mccDo("clock", { jump: "prev_aos" });
      case "now": return mccDo("clock", { jump: "now" });
      case "go": return mccSetTime();
      case "yamcs": return mccYamcs();
      case "reset": return mccDo("reset");
      case "initial": return mccDo("initial");
      case "anom": return mccDo("anomalies", { on: b.checked });
      case "orbview": return mccOvSet(b.checked);
      case "orbpar": return mccOvParams(b.checked);
    }
  });
}

// Sign in with callsign: take control or join the queue (with the selected satellite, if one is selected)
function mccEnter() {
  const cs = mccCallsign();
  const sc = mccScenario();
  if (cs) return mccDo("enter", { scenario: mccSameAsLoaded(sc) ? null : sc, callsign: cs });
}

// Time field: datetime-local has no time zone, we read and write it as UTC
const mccUtcInput = (unix) => new Date(unix * 1000).toISOString().slice(0, 16);

function mccSetTime() {
  const when = mcc.view.ctl.querySelector('[data-a="when"]');
  const t = Date.parse(`${when.value}Z`) / 1000;
  if (!Number.isFinite(t)) return mcc.view.log("✗ Enter date and time first");
  delete when.dataset.dirty;
  return mccDo("clock", { time: t });
}

// Yamcs in its own tab: if it is already open, just bring it to the front, otherwise open it.
// The name "mcsim-yamcs" makes sure no second tab appears, even after reloading this page.
function mccYamcs() {
  const url = mcc.st?.yamcs_web;
  if (!url) return;
  if (mcc.yamcsWin && !mcc.yamcsWin.closed) return mcc.yamcsWin.focus();
  mcc.yamcsWin = window.open(url, "mcsim-yamcs");
}

// Movable panel: drag the header. The browser remembers the position (localStorage), a double click on the header
// resets it (top right). At least the header always stays inside the window.
function mccPlace(x, y) {
  const w = mccWrap.offsetWidth || 600;
  x = Math.min(Math.max(0, x), Math.max(0, innerWidth - w));
  y = Math.min(Math.max(0, y), Math.max(0, innerHeight - 160));
  Object.assign(mccWrap.style, { left: `${x}px`, top: `${y}px`, right: "auto" });
  mcc.view.root.style.maxHeight = `${innerHeight - y - 20}px`;
  return [x, y];
}
function mccPlaceSaved() {
  const pos = JSON.parse(localStorage.getItem("mccPos") || "null");
  if (pos) mccPlace(pos.x, pos.y);
}
function mccDraggable() {
  const head = mcc.view.root.querySelector(".mcc-head");
  head.title = "Drag to move the panel, double click to reset it";
  head.addEventListener("pointerdown", (e) => {
    if (e.button !== 0 || e.target.closest("button")) return;
    const r = mccWrap.getBoundingClientRect(), dx = e.clientX - r.left, dy = e.clientY - r.top;
    head.setPointerCapture(e.pointerId);
    head.classList.add("drag");
    const move = (ev) => mccPlace(ev.clientX - dx, ev.clientY - dy);
    const up = (ev) => {
      head.classList.remove("drag");
      head.removeEventListener("pointermove", move);
      head.removeEventListener("pointerup", up);
      const [x, y] = mccPlace(ev.clientX - dx, ev.clientY - dy);
      localStorage.setItem("mccPos", JSON.stringify({ x, y }));
    };
    head.addEventListener("pointermove", move);
    head.addEventListener("pointerup", up);
    e.preventDefault();
  });
  head.addEventListener("dblclick", (e) => {
    if (e.target.closest("button")) return;
    localStorage.removeItem("mccPos");
    mccWrap.style.left = mccWrap.style.top = mccWrap.style.right = "";
    mcc.view.root.style.maxHeight = "";
  });
  addEventListener("resize", () => { if (mccWrap.style.left) mccPlace(parseFloat(mccWrap.style.left), parseFloat(mccWrap.style.top)); });
}

function mccOpen() {
  if (!mcc.view) { mccBuild(); mccDraggable(); }
  mccWrap.hidden = false;
  mccPlaceSaved();
  document.getElementById("mcc-open").hidden = true;
  mccPoll();
  mcc.timer = setInterval(mccPoll, 1000);
}

// Close the panel: the Cesium clock keeps running with simulation time and speed. It goes back only with 1× (speed)
// or the small clock on the Cesium clock (real time), never by itself.
function mccClose() {
  clearInterval(mcc.timer);
  mccWrap.hidden = true;
  document.getElementById("mcc-open").hidden = false;
  mccHello();
  mccOvSet(false);
  mccOrbitClear();
  mccClockHint();
}

// Only one poll at a time. If an action comes in between (e.g. a new token), poll again right after.
let mccPolling = false, mccAgain = false;
async function mccPoll() {
  if (mccPolling) { mccAgain = true; return; }
  mccPolling = true;
  const tok = mcc.token;
  try {
    const st = await mccApi(`state?since=${mcc.since}`);
    if (mccWrap.hidden) return;       // panel closed in the meantime: draw nothing more (no orbits either)
    if (tok === mcc.token) {
      mcc.st = st;
      mccRender(st, performance.now());
    } else mccAgain = true;           // response still belongs to the old token
  } catch (e) {
    mcc.view.ctl.querySelector(".who").innerHTML = `<span class="err">Server not reachable</span>`;
  } finally {
    mccPolling = false;
    if (mccAgain) { mccAgain = false; mccPoll(); }
  }
}

// All times in the panel in UTC (like the Cesium clock and Yamcs), as 2026-12-15 17:00:26.
// Local time only in the line below (mccTz).
const MCC_UTC = { timeZone: "UTC" };
const mccDate = (unix) => new Date(unix * 1000).toISOString().slice(0, 19).replace("T", " ");
const mccIsoTime = (iso) => (iso ? new Date(iso).toLocaleTimeString("en-GB", { ...MCC_UTC, hour: "2-digit", minute: "2-digit" }) : "–");
const mccHms = (s) => { s = Math.max(0, Math.round(s)); return `${Math.floor(s / 3600)}:${String(Math.floor(s / 60) % 60).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`; };
// Browser local time at a given moment: zone name, abbreviation (CET/CEST) and offset to UTC
function mccTz(unix) {
  const d = new Date(unix * 1000), off = -d.getTimezoneOffset(), a = Math.abs(off);
  const abbr = new Intl.DateTimeFormat("en-GB", { timeZoneName: "short" }).formatToParts(d).find((x) => x.type === "timeZoneName")?.value || "";
  const utc = `UTC${off < 0 ? "−" : "+"}${Math.floor(a / 60)}${a % 60 ? `:${String(a % 60).padStart(2, "0")}` : ""}`;
  return { name: Intl.DateTimeFormat().resolvedOptions().timeZone || "", abbr, utc, off };
}
const mccLocalClock = (unix) => new Date(unix * 1000).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
const mccMmSs = (s) => `${Math.floor(s / 60)}:${String(Math.max(0, s) % 60).padStart(2, "0")}`;
const mccEsc = (t) => String(t ?? "").replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
// Wall-clock time (real time, not simulation time) for the control log: today only hh:mm, otherwise with date
const mccWallTime = (unix) => {
  const d = new Date(unix * 1000), hm = d.toLocaleTimeString("en-GB", { ...MCC_UTC, hour: "2-digit", minute: "2-digit" });
  return d.toISOString().slice(0, 10) === new Date().toISOString().slice(0, 10)
    ? hm : `${d.toISOString().slice(0, 10)} ${hm}`;
};
const mccSpan = (s) => (s >= 60 ? `${Math.round(s / 60)} min` : `${Math.round(s)} s`);

function mccRender(st, fetchedAt) {
  const v = mcc.view, ctl = v.ctl, s = st.session, sim = st.sim || {};
  const op = s.role === "operator";

  // Role and controls
  let who = "";
  if (op) who = `In control: ${mccEsc(s.callsign)}`;
  else if (s.role === "queued") who = `${mccEsc(s.callsign)} waiting · place ${s.queue_pos} of ${s.queue_len} · in control: ${mccEsc(s.operator)}`;
  else who = s.occupied ? `Spectator · in control: ${mccEsc(s.operator)}` : "Spectator · the controls are free";
  if (!st.yamcs) who += ` <span class="err">Yamcs offline</span>`;
  else if (st.yamcs_missing) who += ` <span class="err" title="The Yamcs bundle is older than the app: ${st.yamcs_missing} parameters are missing. Rebuild and reinstall the Yamcs bundle.">Yamcs database outdated</span>`;
  if (!st.sim_ok) who += ` <span class="err">Simulator offline</span>`;
  ctl.querySelector(".who").innerHTML = who;
  const enter = ctl.querySelector('[data-a="enter"]'), leave = ctl.querySelector('[data-a="leave"]');
  enter.hidden = op || s.role === "queued";
  enter.textContent = s.occupied ? "Join queue" : "Take control";
  ctl.querySelector('[data-a="callsign"]').hidden = enter.hidden;
  enter.title = mccScenario() ? "loads the selected satellite over your ground station" : "without a selection the current satellite stays";
  leave.hidden = !(op || s.role === "queued");
  const yb = ctl.querySelector('[data-a="yamcs"]');
  yb.hidden = !st.yamcs_web;                  // only for visitors on this computer, never public
  yb.disabled = !st.yamcs;
  leave.textContent = op ? "Hand over" : "Leave";

  // Satellite and ground station in the simulator
  const sat = sim.satellite, sta = sim.station;
  ctl.querySelector(".sat").textContent = sat
    ? `Sat ${sat.name} (${sat.norad}) · Station ${sta.lat.toFixed(2)}, ${sta.lon.toFixed(2)}`
    : "No satellite loaded: select a satellite, then take control";
  const load = ctl.querySelector('[data-a="load"]');
  const sc = mccScenario();
  load.hidden = !op || !sc || (sat && sc.norad === sat.norad && Math.abs(sc.lat - sta.lat) < 1e-4 && Math.abs(sc.lon - sta.lon) < 1e-4);
  load.textContent = sc ? `Load ${selectedSat.name}` : "";

  // Clock buttons only for the operator
  ctl.querySelectorAll(".op button, .op input").forEach((b) => { b.disabled = !op || !sat; });
  ctl.querySelectorAll("[data-speed]").forEach((b) => b.classList.toggle("on", Number(b.dataset.speed) === sim.speed));
  ctl.querySelector('[data-a="anom"]').checked = !!sim.anomalies;
  // Propulsion class: PROPULSION tab (name, details, maneuvers)
  mcc.view.setProfile(sat ? sim.profile : null);
  const when = ctl.querySelector('[data-a="when"]'), nowS = Date.now() / 1000;
  when.min = mccUtcInput(nowS - 86400);
  when.max = mccUtcInput(nowS + 7 * 86400);
  if (sat && document.activeElement !== when && !when.dataset.dirty) when.value = mccUtcInput(sim.sim_unix);

  // Clock line + contact in the header
  if (sat) {
    const u = sim.sim_unix, los = sim.next_los ? Date.parse(sim.next_los) / 1000 : null;
    const aos = sim.next_aos ? Date.parse(sim.next_aos) / 1000 : null;
    const cd = sim.contact
      ? (los ? `LOS in ${mccHms(los - u)} · ${mccIsoTime(sim.next_los)} UTC` : "continuous contact")
      : aos ? `AOS in ${mccHms(aos - u)} · ${mccIsoTime(sim.next_aos)} UTC` : "no pass within 48 h";
    const dev = sim.orbit?.dev_total;
    ctl.querySelector(".clock .sim").textContent = `Sim ${mccDate(u)} UTC · ${sim.speed}×`
      + (sim.orbit?.mnv_count ? ` · orbit ${dev < 10 ? dev.toFixed(2) : dev.toFixed(0)} km off TLE` : "");
    ctl.querySelector(".clock .cd").textContent = cd;
    ctl.querySelector(".clock .cd").classList.toggle("on", !!sim.contact);
    const z = mccTz(u);
    ctl.querySelector(".tz").textContent = `Your time zone ${z.name}: ${z.abbr} = ${z.utc}`
      + `${z.off ? ` · local time = UTC ${z.off < 0 ? "−" : "+"} ${Math.abs(z.off) / 60} h` : ""}`
      + ` · Sim ${mccLocalClock(u)} · now ${mccLocalClock(Date.now() / 1000)} ${z.abbr}`;
    const age = st.hk_time ? sim.sim_unix - st.hk_time : null;
    v.setContact(sim.contact, `· El ${sim.elevation?.toFixed(0)}°${sim.contact && age > 3 ? ` · TM ${Math.round(age)} s old` : ""}`);
    v.setTitle(`${sat.name}`);
  } else {
    ctl.querySelector(".clock .sim").textContent = "";
    ctl.querySelector(".clock .cd").textContent = "";
    ctl.querySelector(".tz").textContent = "";
    v.setContact(false, "");
  }

  // Why commands are locked
  v.setLock(!op ? "only the person in control" : !st.yamcs ? "Yamcs offline" : !sim.contact ? "no contact" : null);

  // Telemetry with alarm levels from Yamcs
  v.simTime = sat ? sim.sim_unix : null;
  v.update(sat ? st.tm : null, st.alarms);

  // New log lines
  for (const [id, t, text] of st.log) v.log(`${t} ${text}`);
  mcc.since = st.last_id;

  mccRenderAlive(op ? s : null);
  mccRenderPasses(sat ? st.passes || [] : [], op, sim);
  mccRenderControlLog(st.control_log || []);
  mccRenderVisitors(st.visitors || []);

  if (sat) { mccSyncCesium(sim, fetchedAt); mccOrbitSync(sim); }
  else mccOrbitClear();
  mccOvTick(sat ? sim : null);           // orbit view and ORBIT tab (mcc_orbit.js)
  mccClockHint();
}

// Sign-of-life check (operator only): countdown to sign-out, tab title as a hint
function mccRenderAlive(s) {
  const left = s ? s.alive_left_s : null;
  mcc.alive.hidden = left == null;
  if (left == null) { document.title = mcc.title; return; }
  mcc.alive.querySelector(".txt").textContent =
    `No action at the controls for ${mccSpan(s.alive_after_s)}. Ground station to ${s.callsign}: please respond.`;
  mcc.alive.querySelector(".cd").textContent = `Otherwise signed out in ${mccMmSs(left)}`;
  document.title = `⚠ Don't Panic! · ${mcc.title}`;
}

// Next passes of the simulated satellite (from the server, using the simulated orbit).
// After a burn the last column shows how far the AOS is off the pass of the TLE orbit.
const mccDayTime = (unix) => {
  const d = new Date(unix * 1000), p = (n) => String(n).padStart(2, "0");
  return `${p(d.getUTCMonth() + 1)}-${p(d.getUTCDate())} ${p(d.getUTCHours())}:${p(d.getUTCMinutes())}:${p(d.getUTCSeconds())}`;
};
const mccClockTime = (unix) => new Date(unix * 1000).toLocaleTimeString("en-GB", MCC_UTC);
function mccRenderPasses(list, op, sim) {
  const mnv = !!sim.orbit?.mnv_count, t = sim.sim_unix;
  // Running = AOS already past; drop past passes until the server sends the new list
  list = list.filter((p) => p.los == null || p.los > t).map((p) => ({ ...p, now: p.los == null || p.aos <= t }));
  const key = JSON.stringify([list, op, mnv]);
  if (key === mcc.passKey) return;            // only on change, so clicks and <details> are not lost
  mcc.passKey = key;
  const box = mcc.view.ctl.querySelector(".passes");
  box.hidden = !list.length;
  if (!list.length) return;
  const shift = (p) => (p.tle_shift_s == null ? "SIM only" : `${p.tle_shift_s >= 0 ? "+" : "−"}${Math.abs(Math.round(p.tle_shift_s))} s`);
  const head = `<div class="pr head"><span></span><span>AOS (UTC)</span><span>LOS</span><span>Duration</span><span>Max el</span>${mnv ? "<span>vs. TLE</span>" : ""}</div>`;
  box.querySelector(".note").textContent = mnv
    ? "Valid for the simulated orbit. vs. TLE = offset to the pass of the TLE orbit (light blue), SIM only = no TLE pass within ±15 min"
    : "Valid for the simulated orbit. Without a burn it equals the TLE orbit";
  box.querySelector(".list").innerHTML = head + list.map((p) => {
    if (p.los == null) return `<div class="pr now"><span>▶</span><span>always in view</span><span></span><span></span><span>${p.max_el.toFixed(1)}°</span></div>`;
    const jump = op && !p.now;
    return `<div class="pr${p.now ? " now" : ""}${jump ? " go" : ""}"${jump ? ` data-aos="${p.aos}" title="Jump here (60 s before AOS)"` : ""}>`
      + `<span>${p.now ? "▶" : ""}</span><span>${mccDayTime(p.aos)}</span><span>${mccClockTime(p.los)}</span>`
      + `<span>${mccMmSs(Math.round(p.duration_s))}</span><span>${p.max_el.toFixed(1)}°</span>`
      + (mnv ? `<span>${shift(p)}</span>` : "") + "</div>";
  }).join("");
}

// Visitors: everyone with McSim Lab open (callsign or "Guest N"), collapsed: only the count
const MCC_ROLE = { operator: "in control", mcc: "control room", map: "map" };
function mccRenderVisitors(list) {
  const key = JSON.stringify(list);
  if (key === mcc.visitorKey) return;        // only on change, otherwise <details> collapses while reading
  mcc.visitorKey = key;
  const box = mcc.view.ctl.querySelector(".visitors");
  box.hidden = !list.length;
  const inMcc = list.filter((v) => v.role !== "map").length;
  box.querySelector("summary").innerHTML = `<span class="h">Visitors</span> ${list.length} online · ${inMcc} in the control room`;
  box.querySelector(".list").innerHTML = list.map((v) =>
    `<div${v.me ? ' class="me"' : ""}>${mccEsc(v.name)}${v.me ? " (you)" : ""} · `
    + `${v.role === "queued" ? `queue ${v.queue_pos}` : MCC_ROLE[v.role] || mccEsc(v.role)}`
    + ` · since ${new Date(v.since * 1000).toISOString().slice(11, 16)} UTC</div>`).join("");
}

// Map page without the control room: say hello every 30 s, so the visitor list knows this tab
function mccHello() { if (mccWrap.hidden) mccApi("hello").catch(() => {}); }
mccHello();
setInterval(mccHello, 30000);
addEventListener("pagehide", () => navigator.sendBeacon("/api/mcc/bye", JSON.stringify({ visitor: MCC_VISITOR })));

// Control log: who took control last (top line), the last 5 take-overs when expanded
function mccRenderControlLog(lg) {
  const key = JSON.stringify(lg);
  if (key === mcc.ctlogKey) return;          // only on change, otherwise <details> collapses while reading
  mcc.ctlogKey = key;
  const box = mcc.view.ctl.querySelector(".ctlog"), last = lg[0];
  box.hidden = !last;
  if (!last) return;
  box.querySelector("summary").innerHTML = `<span class="h">Control log</span> last take-over: ${mccEsc(last.callsign)}`
    + ` at ${mccWallTime(last.since)} UTC${last.until == null ? " (in control)" : ""}`;
  box.querySelector(".list").innerHTML = lg.map((r) =>
    `<div>${mccEsc(mccWallTime(r.since))}–${r.until == null ? "now" : mccEsc(mccWallTime(r.until))} · ${mccEsc(r.callsign)}`
    + ` · ${mccEsc(r.sat || "–")}${r.reason ? ` · ${mccEsc(r.reason)}` : ""}</div>`).join("");
}

// ---- Two orbits in Cesium: simulated (orange, with maneuvers) and TLE (light blue dashed) ----
// The server sends 12 h of Earth-fixed orbit points from a full hour on. Reload when the orbit changes
// (burn, reset) or the simulation time runs out of the loaded window.
const MCC_ORANGE = Cesium.Color.fromCssColorString("#ff9a1f");
const MCC_TLE_BLUE = Cesium.Color.fromBytes(90, 200, 255, 230);   // = C_ORBIT in flyby/czml.py: the same orbit
const MCC_ARC = Cesium.Color.fromCssColorString("#ff4fe0");          // thrust arc (magenta): orbit segment with thruster on

// The pass list already draws the TLE orbit of every satellite (light blue, solid). For the commanded
// satellite the dashed TLE orbit of the control room takes over, otherwise two lines would lie on top of each other.
function mccHidePlanPath(norad) {
  const ds = viewer.dataSources.length ? viewer.dataSources.get(0) : null;
  const ent = ds?.entities.getById(`sat-${norad}`);
  if (!ent?.path || mcc.hidden?.ent === ent) return;
  mccShowPlanPath();
  mcc.hidden = { ent, show: ent.path.show };
  ent.path.show = false;
}
function mccShowPlanPath() {
  if (mcc.hidden) mcc.hidden.ent.path.show = mcc.hidden.show;
  mcc.hidden = null;
}
function mccOrbitSync(sim) {
  const o = sim.orbit, t = sim.sim_unix, have = mcc.orb;
  if (have) mccHidePlanPath(have.norad);      // also after a recomputed pass list (new entities)
  if (!o || mcc.orbLoading) return;
  if (have && have.version === o.version && have.norad === sim.satellite.norad
      && t - have.t0 >= 3600 && t - have.t0 <= 10 * 3600) return;
  mcc.orbLoading = true;
  const t0 = Math.floor((t - 2 * 3600) / 3600) * 3600;
  mccApi(`orbit?t0=${t0}`)
    .then((d) => { if (!mccWrap.hidden) mccOrbitDraw(d, sim); })
    .catch((e) => mcc.view.log(`✗ Orbit: ${e.message}`))
    .finally(() => { mcc.orbLoading = false; });
}

function mccOrbitClear() {
  for (const e of viewer.entities.values.filter((e) => String(e.id).startsWith("mcc-"))) viewer.entities.remove(e);
  mcc.orb = null;
  mccShowPlanPath();
}

function mccOrbitDraw(d, sim) {
  mccOrbitClear();
  mcc.orb = { version: d.version, norad: sim.satellite.norad, t0: d.t0 };
  mccHidePlanPath(sim.satellite.norad);
  const epoch = Cesium.JulianDate.fromDate(new Date(d.t0 * 1000));
  const track = (flat) => {
    const p = new Cesium.SampledPositionProperty(Cesium.ReferenceFrame.FIXED);
    p.setInterpolationOptions({ interpolationDegree: 5, interpolationAlgorithm: Cesium.LagrangePolynomialApproximation });
    const packed = [];
    for (let i = 0; i < flat.length / 3; i++) packed.push(i * d.step, flat[3 * i], flat[3 * i + 1], flat[3 * i + 2]);
    p.addSamplesPackedArray(packed, epoch);
    return p;
  };
  const half = ((sim.orbit.orb_period || 95) * 60) / 2;      // half a revolution ahead and behind
  const label = (text, color) => ({ text, font: "12px sans-serif", fillColor: color, outlineWidth: 3,
    style: Cesium.LabelStyle.FILL_AND_OUTLINE, pixelOffset: new Cesium.Cartesian2(14, 0),
    horizontalOrigin: Cesium.HorizontalOrigin.LEFT });
  viewer.entities.add({
    id: "mcc-tle", name: `${sim.satellite.name} · TLE orbit (catalog)`, position: track(d.real),
    point: { pixelSize: 6, color: MCC_TLE_BLUE },
    label: { ...label("TLE", MCC_TLE_BLUE), pixelOffset: new Cesium.Cartesian2(-12, -12),
             horizontalOrigin: Cesium.HorizontalOrigin.RIGHT },
    path: { leadTime: half, trailTime: half, width: 1.5, resolution: 60,
            material: new Cesium.PolylineDashMaterialProperty({ color: MCC_TLE_BLUE, dashLength: 10 }) },
  });
  viewer.entities.add({
    id: "mcc-sim", name: `${sim.satellite.name} · simulated orbit`, position: track(d.sim),
    point: { pixelSize: 10, color: MCC_ORANGE, outlineColor: Cesium.Color.BLACK, outlineWidth: 1 },
    label: label(`${sim.satellite.name} · SIM`, MCC_ORANGE),
    path: { leadTime: half, trailTime: half, width: 2.5, resolution: 60,
            material: new Cesium.ColorMaterialProperty(MCC_ORANGE) },
  });
  (d.arcs || []).forEach((flat, i) => viewer.entities.add({   // thrust arcs: where the thruster pushed
    id: `mcc-arc-${i}`, name: "Thrust arc (thruster on)",
    polyline: { positions: Cesium.Cartesian3.unpackArray(flat), width: 9, arcType: Cesium.ArcType.NONE,
                material: new Cesium.PolylineGlowMaterialProperty({ glowPower: 0.3, color: MCC_ARC }) },
  }));
  d.burns.forEach((b, i) => viewer.entities.add({         // burn locations (Earth-fixed, where the satellite was at ignition)
    id: `mcc-burn-${i}`, name: `Burn ${i + 1}`,
    position: new Cesium.Cartesian3(...b.pos),
    point: { pixelSize: 8, color: Cesium.Color.ORANGERED, outlineColor: Cesium.Color.WHITE, outlineWidth: 1 },
    label: { ...label(`Δv ${b.dv_act.toFixed(2)} m/s ${b.direction}`, Cesium.Color.ORANGERED),
             font: "11px sans-serif", pixelOffset: new Cesium.Cartesian2(10, 12) },
    description: `${mccDate(b.t_fire)} UTC · ${b.duration.toFixed(0)} s`
      + `${b.fire_s !== undefined && b.fire_s < b.duration - 1 ? ` (thrust ${b.fire_s.toFixed(0)} s)` : ""} · ${b.result}<br>`
      + `Δv planned ${b.dv_plan.toFixed(3)} m/s, achieved ${b.dv_act.toFixed(3)} m/s`,
  }));
  if (mccOv.on) mccOvHide();             // in the orbit view the Earth-fixed orbits stay hidden
}

// The Cesium timeline follows the simulation clock; the simulator satellite is selected in the scene
function mccSyncCesium(sim, fetchedAt) {
  const c = viewer.clock;
  c.clockRange = Cesium.ClockRange.UNBOUNDED;   // otherwise Cesium jumps to the start at the end of the plan
  const lag = ((performance.now() - fetchedAt) / 1000) * sim.speed;
  const target = Cesium.JulianDate.fromDate(new Date((sim.sim_unix + lag) * 1000));
  if (Math.abs(Cesium.JulianDate.secondsDifference(c.currentTime, target)) > Math.max(1.5, sim.speed * 0.6)) {
    c.currentTime = target;
  }
  c.multiplier = sim.speed;
  c.shouldAnimate = sim.speed > 0;

  if (mcc.lastNorad !== sim.satellite.norad) {
    mcc.lastNorad = sim.satellite.norad;
    const ds = viewer.dataSources.length ? viewer.dataSources.get(0) : null;
    const ent = ds?.entities.getById(`sat-${sim.satellite.norad}`);
    if (ent) viewer.selectedEntity = ent;
    else mcc.view.log("Note: the satellite is not in the scene, compute passes for it");
  }
}

// Tooltip on the Cesium clock: who may change the time. With the control room open and a satellite loaded, Cesium
// follows the simulator (mccSyncCesium), so changes on the clock itself last only until the next poll.
// The clock's own buttons keep their Cesium tooltips (play, pause, faster …), this one shows on the dial.
function mccClockHint() {
  const sim = mcc.st?.sim, s = mcc.st?.session;
  let hint;
  if (mccWrap.hidden || !sim?.satellite) {
    hint = "Clock of your view: play, pause and speed only change what you see. With the control room open, "
      + "the time follows the simulator, and only the person in control can change it.";
  } else if (s?.role === "operator") {
    hint = "You are in control: the time follows the simulator. Change it in the control room (speed, ⏮/⏭ Pass, Go, Now) "
      + "or with the 1× and clock buttons here. Changes on this clock are reset within a second.";
  } else {
    hint = `The time follows the simulator. Only the person in control${s?.operator ? ` (${s.operator})` : ""} can change it, `
      + "changes on this clock are reset within a second.";
  }
  viewer.animation.container.title = hint;
}
mccClockHint();

// 1× button on the Cesium clock. With the control room the simulation clock sets the pace (Cesium follows it),
// so there it sets the simulation speed to 1×; otherwise only the Cesium clock.
function mccSpeed1() {
  const sim = mcc.st?.sim;
  if (!mccWrap.hidden && sim?.satellite) {
    if (mcc.st.session.role !== "operator") return mcc.view.log("✗ 1×: only the person in control changes the simulation speed");
    return mccDo("clock", { speed: 1 });
  }
  viewer.clock.multiplier = 1;
  viewer.clock.shouldAnimate = true;
}

// Small clock on the Cesium clock (real time: now and 1×). With the control room and a loaded satellite it sets the
// simulation to real time, only for the person in control; spectators keep watching the demo, their Cesium follows the simulator.
// Without the control room it acts only on the Cesium clock, as always.
function mccRealtime() {
  const sim = mcc.st?.sim;
  if (mccWrap.hidden || !sim?.satellite) return;
  if (mcc.st.session.role !== "operator") return mcc.view.log("✗ Real time: only the person in control changes time and speed");
  delete mcc.view.ctl.querySelector('[data-a="when"]').dataset.dirty;
  return mccDo("clock", { jump: "now" });
}

document.getElementById("speed1").addEventListener("click", mccSpeed1);
viewer.animation.viewModel.playRealtimeViewModel.command.afterExecute.addEventListener(mccRealtime);
document.getElementById("mcc-open").addEventListener("click", mccOpen);
document.getElementById("mcc-take").addEventListener("click", mccTake);
