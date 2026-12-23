// Control room view: tabs OVERVIEW (SVG sketch, subsystem tiles, commands), PROPULSION (propulsion class with
// details, status, maneuver commands) and ORBIT (2D sketch of the orbital plane, elements simulated | TLE), log below.
// Display only: receives telemetry via update(tm) and reports commands via onCommand(name, args).
// TM field and command names match the YAMCS MDB (yamcs/mdb_build.py).
"use strict";

class MccView {
  // Placement of the sketch in the viewBox (0 0 400 318): center, rotation, scale
  static CX = 200; static CY = 160; static ROT = -28; static SCALE = 1.0;

  // Subsystem → title, its commands
  static SUBSYS = {
    eps:      { title: "EPS · Battery" },
    solar:    { title: "Solar arrays", cmds: [["DEPLOY_PANELS", "Deploy"], ["STOW_PANELS", "Stow"]] },
    thruster: { title: "Thruster",     tab: "prop" },     // click opens the PROPULSION tab
    orbit:    { title: "Orbit · flight dynamics" },
    comms:    { title: "Communications", cmds: [["PING", "Ping"], ["SET_TX", "TX on", { state: "ON" }], ["SET_TX", "TX off", { state: "OFF" }]] },
    obc:      { title: "On-board computer", cmds: [["SET_MODE", "Nominal", { mode: "NOMINAL" }], ["SET_MODE", "Safe", { mode: "SAFE" }], ["REBOOT_OBC", "Reboot", null, true]] },
  };

  // Why the thruster cannot fire right now (prop_ready_reason from telemetry), in words
  static READY_TXT = { NO_THRUSTER: "no thruster", REBOOT: "reboot in progress", SAFE_MODE: "SAFE mode",
    BUSY: "maneuver running or scheduled", NO_PROPELLANT: "tank empty", LOW_POWER: "battery too low",
    PREP_COLD: "not prepared yet (too cold)" };

  // Type of the propulsion class (propulsion.Profile.kind), in words
  static KIND_TXT = { none: "no propulsion", cold_gas: "cold gas", monoprop: "monopropellant",
    electric: "electric", biprop: "bipropellant" };

  constructor(root, { onCommand = () => {}, onClose = null, onTab = () => {} } = {}) {
    this.root = root;
    this.onCommand = onCommand;
    this.onTab = onTab;           // tab changed (ORBIT needs orbital elements from the server)
    this.lock = "no contact";     // why commands are locked (null = free)
    this.tm = null;               // last telemetry, for the locks of single commands
    this.profile = null;          // propulsion profile (flyby/propulsion.py) from the simulator status
    this.sel = "solar";           // selected subsystem in the OVERVIEW tab
    this.tab = "main";            // main = OVERVIEW, prop = PROPULSION, orbit = ORBIT
    this.simTime = null;          // simulation time (Unix s), for the default time tag
    // Inputs in the maneuver form, kept when redrawing
    this.mnv = { dir: "PROGRADE", dur: 30, when: "" };
    root.classList.add("mcc");
    root.innerHTML = `
      <div class="mcc-head"><span class="title">▌Control room</span><span class="right"><span class="contact off">○ No contact</span>${
        onClose ? `<button class="win" data-win="min" title="Collapse">_</button><button class="win" data-win="close" title="Close">×</button>` : ""}</span></div>
      <div class="mcc-ctl"></div>
      <div class="mcc-tabs" role="tablist">
        <button type="button" role="tab" data-tab="main" class="on">Overview</button>
        <button type="button" role="tab" data-tab="prop">Propulsion <b class="st"></b></button>
        <button type="button" role="tab" data-tab="orbit">Orbit</button>
        <button type="button" class="tabs-min" data-a="tabs-min" title="Collapse the tabs (Overview, Propulsion, Orbit)" aria-expanded="true">▾</button></div>
      <div class="mcc-pane" data-pane="main">
        <div class="mcc-main">
          <svg class="mcc-sat" viewBox="0 0 400 318" aria-label="Satellite sketch">${this.#svg()}</svg>
          <div class="mcc-tiles">${Object.keys(MccView.SUBSYS).map(k =>
            `<div class="mcc-tile" data-part="${k}"><div class="t"><span>${MccView.SUBSYS[k].title}</span><b></b></div><div class="body"></div></div>`).join("")}
          </div>
        </div>
        <div class="mcc-cmd" data-for="main"><div class="head"></div><div class="row"></div></div>
      </div>
      <div class="mcc-pane" data-pane="prop" hidden>
        <details class="mcc-pdrop"><summary class="pname" title="Details of the propulsion class">–</summary><div class="pinfo"></div></details>
        <div class="mcc-pstat"></div>
        <div class="mcc-cmd" data-for="prop"><div class="head">Commands · maneuver</div><div class="row"></div></div>
      </div>
      <div class="mcc-pane" data-pane="orbit" hidden>
        <div class="mcc-ohead"></div>
        <svg class="mcc-osk" viewBox="0 0 600 260" aria-label="Orbit sketch: view perpendicular to the orbital plane"></svg>
        <div class="mcc-otab"></div>
        <div class="mcc-onote">SIM = orbit in the simulator with all burns (orange in Cesium) · TLE = catalog orbit (blue).
          Osculating: the Kepler ellipse that passes exactly through the current position with the current velocity.</div>
      </div>
      <div class="mcc-logbox"><div class="head">Log <span class="dim">· real time UTC</span></div><div class="mcc-log"></div></div>`;
    this.$ = s => root.querySelector(s);
    if (onClose && localStorage.getItem("mccMini") === "1") this.minimize(true);
    if (localStorage.getItem("mccTabsMini") === "1") this.minimizeTabs(true);
    root.addEventListener("click", e => {
      const w = e.target.closest("[data-win]");
      if (w) return w.dataset.win === "close" ? onClose() : this.minimize(!root.classList.contains("mini"));
      if (e.target.closest('[data-a="tabs-min"]')) return this.minimizeTabs(!root.classList.contains("tabs-mini"));
      const tb = e.target.closest("[data-tab]");
      if (tb) {
        if (root.classList.contains("tabs-mini")) this.minimizeTabs(false);   // a tab click opens the half again
        return this.setTab(tb.dataset.tab);
      }
      const p = e.target.closest("[data-part]");
      if (p) this.select(p.dataset.part);
    });
    this.ctl = this.$(".mcc-ctl");
    this.select(this.sel);
  }

  // Point from the satellite frame (x = body axis) to viewBox coordinates
  static #view(x, y) {
    const a = MccView.ROT * Math.PI / 180, c = Math.cos(a), s = Math.sin(a), k = MccView.SCALE;
    return [MccView.CX + k * (x * c - y * s), MccView.CY + k * (x * s + y * c)];
  }

  #svg() {
    // One solar array: 3 panels with a 3×3 cell grid, origin at the end of the mast
    const panels = [0, 1, 2].map(i => {
      const y0 = -36, h = 34, g = [];
      for (const fx of [-20 + 40 / 3, -20 + 80 / 3]) g.push(`M${fx} ${y0}V${y0 + h}`);
      for (const fy of [y0 + h / 3, y0 + 2 * h / 3]) g.push(`M-20 ${fy}H20`);
      return `<g class="pnl" data-i="${i}"><rect x="-20" y="${y0}" width="40" height="${h}"/><path class="grid" d="${g.join("")}"/></g>`;
    }).join("");
    const wing = (dir) => `<g transform="translate(0 ${-24 * dir}) scale(1 ${dir})">
        <path d="M0 0V-14M-6 -14H6"/><g transform="translate(0 -14)">${panels}</g></g>`;

    // Callouts: [part, anchor point on the satellite, text position, alignment]
    const callouts = [
      ["solar",    [-20, -56], [8, 26],    "start"],
      ["comms",    [-96, -18], [8, 292],   "start"],
      ["eps",      [8, -16],   [250, 26],  "start"],
      ["thruster", [88, 8],    [392, 150], "end"],
      ["obc",      [30, 22],   [392, 222], "end"],
    ].map(([part, a, [tx, ty], anchor]) => {
      const [ax, ay] = MccView.#view(...a);
      const lx = anchor === "start" ? tx + 2 : tx - 2;
      return `<g data-part="${part}">
        <path class="lead" d="M${ax.toFixed(1)} ${ay.toFixed(1)}L${lx} ${ty + 4}"/><circle class="lead-dot" cx="${ax.toFixed(1)}" cy="${ay.toFixed(1)}" r="2.2"/>
        <text x="${tx}" y="${ty}" text-anchor="${anchor}">${part === "thruster" ? "Thruster" : part === "comms" ? "Antenna" : part === "obc" ? "OBC" : part === "eps" ? "Battery" : "Solar array"}</text>
        <text class="dim" data-val="${part}" x="${tx}" y="${ty + 16}" text-anchor="${anchor}"></text></g>`;
    }).join("");

    const { CX, CY, ROT, SCALE } = MccView;
    return `
      <g class="sat" transform="translate(${CX} ${CY}) rotate(${ROT}) scale(${SCALE})">
        <g class="part" data-part="solar">${wing(-1)}${wing(1)}</g>
        <g class="part" data-part="comms">
          <path d="M-73 0H-84"/>
          <path d="M-84 -30Q-66 0 -84 30"/>
          <ellipse cx="-84" cy="0" rx="7" ry="30"/>
          <path d="M-84 -30L-106 0L-84 30M-84 0H-106"/>
          <circle cx="-106" cy="0" r="3"/>
          <g class="waves"><path class="wave" d="M-114 -8A10 10 0 0 0 -114 8"/><path class="wave" d="M-121 -14A18 18 0 0 0 -121 14"/><path class="wave" d="M-128 -20A26 26 0 0 0 -128 20"/></g>
        </g>
        <g class="part body" data-part="obc">
          <rect x="-68" y="-13" width="18" height="26"/><ellipse cx="-68" cy="0" rx="5" ry="13"/>
          <rect x="-50" y="-24" width="100" height="48"/>
          <path d="M-50 -24A9 24 0 0 0 -50 24M-15 -24A9 24 0 0 1 -15 24M20 -24A9 24 0 0 1 20 24" fill="none"/>
          <ellipse cx="50" cy="0" rx="9" ry="24"/>
          <rect x="50" y="-17" width="18" height="34"/><ellipse cx="68" cy="0" rx="6" ry="17"/>
        </g>
        <g class="part" data-part="eps"><rect x="-6" y="-19" width="28" height="11" rx="1"/><path class="grid" d="M1 -19V-8M8 -19V-8M15 -19V-8"/></g>
        <g class="part" data-part="thruster">
          <path class="flame" d="M88 -10Q110 -6 126 0Q110 6 88 10Z" style="transform-origin: 88px 0"/>
          <rect x="72" y="-4" width="4" height="8"/><path d="M76 -6L88 -12V12L76 6Z"/>
        </g>
      </g>${callouts}`;
  }

  select(part) {
    if (MccView.SUBSYS[part]?.tab) return this.setTab(MccView.SUBSYS[part].tab);
    this.sel = part;
    this.root.querySelectorAll("[data-part]").forEach(el =>
      el.classList.toggle("sel", el.dataset.part === part && (el.classList.contains("part") || el.classList.contains("mcc-tile"))));
    this.#renderCmds();
  }

  // Switch tabs: main = OVERVIEW, prop = PROPULSION, orbit = ORBIT
  setTab(t) {
    const old = this.tab;
    this.tab = ["prop", "orbit"].includes(t) ? t : "main";
    this.root.querySelectorAll("[data-tab]").forEach((b) => {
      b.classList.toggle("on", b.dataset.tab === this.tab);
      b.setAttribute("aria-selected", b.dataset.tab === this.tab);
    });
    this.root.querySelectorAll("[data-pane]").forEach((el) => { el.hidden = el.dataset.pane !== this.tab; });
    if (old !== this.tab) this.onTab(this.tab);
  }

  // ORBIT tab. d = answer of /api/mcc/elements (flyby/sat_sim.py, orbit_elements): osculating elements of the
  // simulated and the TLE orbit at simulation time (TEME, km, km/s, degrees) plus one revolution of points each. null = empty.
  setElements(d) {
    const head = this.$(".mcc-ohead"), svg = this.$(".mcc-osk"), tab = this.$(".mcc-otab");
    if (!d?.sim) {
      head.innerHTML = `<span class="h">Orbital elements</span><span class="hint">no satellite loaded</span>`;
      svg.innerHTML = ""; tab.innerHTML = ""; return;
    }
    const utc = new Date(d.sim_unix * 1000).toISOString().slice(11, 19);
    head.innerHTML = `<span class="h">Orbital elements</span><span class="hint">osculating · TEME · sim ${utc} UTC${
      d.maneuvered ? "" : " · no burn yet: SIM = TLE"}</span>`;
    svg.innerHTML = MccView.#sketch(d);
    // Rows: symbol, name, unit, format, explanation (tooltip)
    const f = (k, n) => (e) => e[k].toFixed(n), two = (k1, k2, n) => (e) => `${e[k1].toFixed(n)} · ${e[k2].toFixed(n)}`;
    const rows = [
      ["a", "Semi-major axis", "km", f("a", 1), "half the length of the orbit ellipse"],
      ["e", "Eccentricity", "", f("e", 5), "0 = circle, just below 1 = very elongated"],
      ["i", "Inclination", "°", f("inc", 3), "tilt of the orbital plane against the equator"],
      ["Ω", "RAAN", "°", f("raan", 3), "right ascension of the ascending node: from the vernal equinox to where the orbit crosses the equator going north"],
      ["ω", "Arg. of perigee", "°", f("argp", 2), "from the ascending node to the perigee, in the direction of flight"],
      ["ν", "True anomaly", "°", f("nu", 2), "from the perigee to the satellite, in the direction of flight"],
      ["h", "Altitude now", "km", f("alt", 1), "above the WGS84 ellipsoid"],
      ["hP·hA", "Perigee · apogee", "km", two("h_peri", "h_apo", 1), "lowest and highest point, above the equatorial radius 6378 km"],
      ["r", "Distance to center", "km", f("r", 1), "length of the position vector"],
      ["v", "Orbital velocity", "km/s", f("v", 3), "relative to space (not relative to the ground)"],
      ["vC", "Circular velocity at r", "km/s", f("v_circ", 3), "√(μ/r): the speed of a circular orbit at this altitude"],
      ["vP·vA", "At perigee · apogee", "km/s", two("v_peri", "v_apo", 3), "vis-viva equation"],
      ["γ", "Flight path angle", "°", f("fpa", 3), "angle against the local horizontal, + = climbing"],
      ["T", "Period", "min", f("period_min", 2), "2π·√(a³/μ)"],
      ["n", "Revolutions per day", "", f("rev_day", 4), ""],
      ["ε", "Specific orbital energy", "MJ/kg", f("energy", 3), "−μ/(2a), per kg of mass"],
    ];
    const E = MccView.#esc;
    tab.innerHTML = `<div class="hd"></div><div class="hd">Quantity</div><div class="hd num">SIM</div><div class="hd num">TLE</div><div class="hd"></div>`
      + rows.map(([sym, name, unit, fmt, tip]) => {
        const a = fmt(d.sim), b = fmt(d.tle), diff = a !== b ? " d" : "";
        return `<div class="s" title="${E(tip)}">${E(sym)}</div><div class="n" title="${E(tip)}">${E(name)}</div>`
          + `<div class="num${diff}">${a}</div><div class="num t">${b}</div><div class="u">${E(unit)}</div>`;
      }).join("");
  }

  // View perpendicular to the simulated orbital plane, to scale: x towards perigee, y 90° further in the direction of flight.
  // Both orbits are their revolution points (TEME) projected onto this plane, Earth at the focus.
  static #sketch(d) {
    const s = d.sim, RE = 6378.135, W = 600, H = 260, D = Math.PI / 180;
    const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
    const cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
    const P = s.dir_peri, Q = cross(s.dir_normal, s.dir_peri);
    const proj = (ring) => {
      const o = [];
      for (let i = 0; i + 2 < ring.length; i += 3) {
        const v = [ring[i] / 1e3, ring[i + 1] / 1e3, ring[i + 2] / 1e3];
        o.push([dot(v, P), dot(v, Q)]);
      }
      return o;
    };
    const rs = proj(s.ring), rt = proj(d.tle.ring);
    let x0 = -RE, x1 = RE, y0 = -RE, y1 = RE;
    for (const [x, y] of rs.concat(rt)) { x0 = Math.min(x0, x); x1 = Math.max(x1, x); y0 = Math.min(y0, y); y1 = Math.max(y1, y); }
    const k = Math.min((W - 220) / (x1 - x0), (H - 64) / (y1 - y0));
    const cx = W / 2 - (k * (x0 + x1)) / 2, cy = H / 2 + (k * (y0 + y1)) / 2;
    const X = (x) => (cx + k * x).toFixed(1), Y = (y) => (cy - k * y).toFixed(1);
    const pts = (a) => a.map(([x, y]) => `${X(x)},${Y(y)}`).join(" ");
    const pol = (r, deg) => [r * Math.cos(deg * D), r * Math.sin(deg * D)];
    // Label next to a point, outside (side = -1: inside, towards the Earth)
    const lab = ([x, y], text, cls = "", side = 1) => {
      const n = Math.hypot(x, y) || 1, ux = (side * x) / n, uy = (side * y) / n;
      const anchor = ux > 0.3 ? "start" : ux < -0.3 ? "end" : "middle";
      return `<text class="${cls}" x="${(cx + k * x + ux * 12).toFixed(1)}" y="${(cy - k * y - uy * 12 + 5).toFixed(1)}" text-anchor="${anchor}">${text}</text>`;
    };
    const p = s.a * (1 - s.e ** 2), w = s.argp;
    const peri = [s.rp, 0], apo = [-s.ra, 0];
    const asc = pol(p / (1 + s.e * Math.cos(-w * D)), -w), dsc = pol(p / (1 + s.e * Math.cos((180 - w) * D)), 180 - w);
    const sat = pol(s.r, s.nu);
    const vd = [-Math.sin(s.nu * D), s.e + Math.cos(s.nu * D)], vn = Math.hypot(...vd);
    const tip = [sat[0] + (vd[0] / vn) * 50 / k, sat[1] + (vd[1] / vn) * 50 / k];
    const seg = (a, b, cls) => `<line class="${cls}" x1="${X(a[0])}" y1="${Y(a[1])}" x2="${X(b[0])}" y2="${Y(b[1])}"/>`;
    const mk = (a, r = 4) => `<circle class="mk" cx="${X(a[0])}" cy="${Y(a[1])}" r="${r}"/>`;
    return `<defs><marker id="mcc-arr" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto">
        <path d="M0,0 L10,5 L0,10 z"/></marker></defs>
      <circle class="earth" cx="${X(0)}" cy="${Y(0)}" r="${(k * RE).toFixed(1)}"/>
      <text class="dim" x="${X(0)}" y="${Y(0)}" dy="5" text-anchor="middle">Earth</text>
      ${seg(apo, peri, "aux")}${seg(dsc, asc, "aux")}${seg([0, 0], sat, "aux")}
      <polyline class="tle" points="${pts(rt)}"/><polyline class="sim" points="${pts(rs)}"/>
      ${mk(peri)}${mk(apo)}${mk(asc, 3)}${mk(dsc, 3)}${mk(sat, 6)}
      <line class="vel" x1="${X(sat[0])}" y1="${Y(sat[1])}" x2="${X(tip[0])}" y2="${Y(tip[1])}"/>
      ${lab(peri, `P ${s.h_peri.toFixed(0)} km`)}${lab(apo, `A ${s.h_apo.toFixed(0)} km`)}
      ${lab(asc, "AN", "dim")}${lab(dsc, "DN", "dim")}${lab(sat, `SAT ${s.v.toFixed(2)} km/s`, "", -1)}
      <text class="dim" x="6" y="16">View perpendicular to the orbital plane</text>
      <text class="dim" x="6" y="${H - 6}">━ SIM  ╌ TLE · to scale</text>
      <text class="dim" x="${W - 6}" y="${H - 6}" text-anchor="end">AN/DN = ascending/descending node</text>`;
  }

  setContact(on, text) {
    const c = this.$(".mcc-head .contact");
    c.textContent = on ? `● Contact ${text || ""}` : `○ No contact ${text || ""}`;
    c.classList.toggle("off", !on);
  }

  // Lock commands (reason as text) or free them (null)
  setLock(reason) {
    if (reason === this.lock) return;
    this.lock = reason;
    this.#renderCmds();
  }

  // Propulsion profile: labels, burn duration limit and preparation in the maneuver form depend on it
  setProfile(p) {
    if ((p?.key || null) === (this.profile?.key || null)) return;
    this.profile = p || null;
    if (p) {
      this.mnv.dur = p.max_burn_s > 3600 ? 3600 : 30;
      this.mnv.touched = false;
    }
    this.#renderProfile();
    this.#renderCmds();
  }

  static #esc(t) { return String(t ?? "").replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`); }

  // Head of the PROPULSION tab: name of the propulsion class in large type, the dropdown shows the class values
  #renderProfile() {
    const p = this.profile, sum = this.$(".mcc-pdrop .pname"), info = this.$(".mcc-pdrop .pinfo");
    if (!p) { sum.textContent = "No satellite loaded"; info.innerHTML = ""; return; }
    sum.textContent = p.label;
    const n = (v, d = 0) => Number(v).toLocaleString("en-GB", { maximumFractionDigits: d });
    const kg = (v) => (v >= 1000 ? `${n(v / 1000, 2)} t` : `${n(v, v < 10 ? 2 : 1)} kg`);
    const dur = (s) => (s >= 3600 ? `${n(s / 3600, 1)} h` : s >= 120 ? `${n(s / 60, 0)} min` : `${s} s`);
    const rows = [["Class", `${p.key} · ${MccView.KIND_TXT[p.kind] || p.kind}`], ["Assigned by", p.why]];
    if (p.has_thruster) rows.push(
      ["Thrust", `${n(p.thrust_n, p.thrust_n < 1 ? 3 : 0)} N · Isp ${n(p.isp_s)} s · acceleration ${n(p.accel_mm_s2, 3)} mm/s²`],
      ["Mass", `${kg(p.dry_kg)} dry + ${kg(p.prop_kg)} propellant = ${kg(p.dry_kg + p.prop_kg)}`],
      ["Total Δv", `${n(p.dv_total)} m/s (rocket equation)`],
      ["Preparation", p.prep ? `${p.prep.name} from ${n(p.prep.min_c)} °C, heater ${n(p.prep.power_w)} W.`
        + ` Scheduled burn: the on-board sequence heats ${n(p.prep.lead_s / 60)} min before` : "not needed, ready at once"],
      ["Burn", `up to ${dur(p.max_burn_s)} per command · slew to burn attitude ${n(p.slew_s)} s · ${n(p.fire_w)} W · from ${n(p.min_soc)} % battery`]);
    if (p.sun_only) rows.push(["Power", "Thrust only in sunlight, the burn pauses in Earth's shadow"]);
    rows.push(["Bus", `Battery ${n(p.bus.battery_wh)} Wh · solar ${n(p.bus.solar_wings_w + p.bus.solar_body_w)} W · load ${n(p.bus.load_nominal_w)} W`],
              ["Note", p.note]);
    const E = MccView.#esc;
    info.innerHTML = rows.map(([k, v]) => `<div class="k">${E(k)}</div><div class="v">${E(v)}</div>`).join("")
      + `<div class="est">Estimate by propulsion class: typical values, not operator data</div>`;
  }

  // Ground lock of a single command: the same rules as the Yamcs locks (transmission constraints)
  // in yamcs/mdb_build.py. Without telemetry Yamcs decides alone.
  #why(name) {
    if (this.lock) return this.lock;
    const tm = this.tm;
    if (!tm || tm.prop_ready === undefined) return null;
    const r = tm.prop_ready_reason, txt = (k) => k === "PREP_COLD" && this.profile?.prep
      ? `${this.profile.prep.name} too cold (${Number(tm.prep_temp).toFixed(0)} / ${Number(tm.prep_min).toFixed(0)} °C)`
      : MccView.READY_TXT[k] || k;
    switch (name) {
      case "THRUSTER_FIRE": return tm.prop_ready === "READY" ? null : txt(r);
      case "BURN_SCHEDULE": return ["NONE", "LOW_POWER", "PREP_COLD"].includes(r) ? null : txt(r);
      case "BURN_CANCEL": return ["ARMED", "SLEW", "FIRING"].includes(tm.burn_state) ? null : "no maneuver scheduled";
      case "PROP_PREPARE": return r === "NO_THRUSTER" ? txt(r) : tm.prep_min > 0 ? null : "not needed with this propulsion";
      case "DEPLOY_PANELS": return tm.panel_state === "DEPLOYED" ? "already deployed" : null;
      case "STOW_PANELS": return tm.panel_state === "STOWED" ? "already stowed" : null;
    }
    return null;
  }

  // Apply the locks to the buttons (without redrawing: inputs and the "Sure?" state stay)
  #applyLocks() {
    this.root.querySelectorAll(".mcc-cmd").forEach((box) => {
      const why = new Map();
      box.querySelectorAll("[data-cmd]").forEach((b) => {
        const w = this.#why(b.dataset.cmd);
        b.disabled = !!w;
        b.title = w ? `locked: ${w}` : b.dataset.tip || "";
        if (w && !this.lock) why.set(`${b.dataset.label}: ${w}`, true);
      });
      const el = box.querySelector(".why");
      if (el) el.textContent = why.size ? `locked · ${[...why.keys()].join(" · ")}` : "";
    });
  }

  // Minimize to the header line (only the window with a close button); the browser remembers it
  // Collapse only the lower half (tab contents), the top with clock, passes and controls stays; remembered
  minimizeTabs(on) {
    this.root.classList.toggle("tabs-mini", on);
    const b = this.root.querySelector('[data-a="tabs-min"]');
    b.textContent = on ? "▸" : "▾";
    b.title = on ? "Open the tabs again" : "Collapse the tabs (Overview, Propulsion, Orbit)";
    b.setAttribute("aria-expanded", String(!on));
    localStorage.setItem("mccTabsMini", on ? "1" : "");
  }

  minimize(on) {
    this.root.classList.toggle("mini", on);
    const b = this.$(".mcc-head [data-win=min]");
    if (b) { b.textContent = on ? "▢" : "_"; b.title = on ? "Expand" : "Minimize"; }
    localStorage.setItem("mccMini", on ? "1" : "");
  }
  setTitle(t) { this.$(".mcc-head .title").textContent = `▌Control room · ${t}`; }

  clearLog() { this.$(".mcc-log").textContent = ""; }

  log(line) {
    const d = document.createElement("div");
    d.textContent = line;
    const box = this.$(".mcc-log");
    box.prepend(d);
    while (box.children.length > 6) box.lastChild.remove();
  }

  // Button with "arm & fire": critical commands need a second click within 3 s
  #button(label, critical, send, cmd = null, tip = "") {
    const b = Object.assign(document.createElement("button"), { textContent: label, disabled: !!this.lock });
    if (cmd) Object.assign(b.dataset, { cmd, label, tip });
    if (tip) b.title = tip;
    b.addEventListener("click", () => {
      if (critical && !b.classList.contains("armed")) {
        b.classList.add("armed"); b.textContent = "Sure? " + label;
        setTimeout(() => { b.classList.remove("armed"); b.textContent = label; }, 3000);
        return;
      }
      b.classList.remove("armed"); b.textContent = label;
      send();
    });
    return b;
  }

  // Time field (datetime-local) in UTC: like the clock line, the Cesium clock and Yamcs
  static #utcInput(unix) { return new Date(unix * 1000).toISOString().slice(0, 16); }

  // Thruster: preparation (heater) on its own line; below it fire now with direction and duration,
  // or schedule with a time tag, cancel
  #renderManeuver(row) {
    const f = this.mnv, p = this.profile;
    if (p && !p.has_thruster) {
      row.innerHTML = `<span class="lock">No propulsion (${p.label}): this satellite cannot maneuver</span>`;
      return;
    }
    const maxDur = p?.max_burn_s || 600, prep = p?.prep;
    const lead = (prep ? prep.lead_s : 0) + (p?.slew_s || 60);
    // Default: preparation + slew + 4 min margin after the simulation time, until the user enters something
    if (!f.touched && this.simTime) f.when = MccView.#utcInput(Math.ceil((this.simTime + lead + 240) / 60) * 60);
    const dirs = [["PROGRADE", "prograde"], ["RETROGRADE", "retrograde"], ["NORMAL", "normal +"],
                  ["ANTINORMAL", "anti-normal −"], ["RADIAL_OUT", "radial out"], ["RADIAL_IN", "radial in"]];
    const durTip = `Burn duration in s (1–${maxDur})${p?.sun_only ? ". Electric: thrust only in sunlight, the burn pauses in Earth's shadow" : ""}`;
    row.innerHTML = `
      ${prep ? `<span class="lbl" title="PROP_PREPARE: heat the ${prep.name} to at least ${prep.min_c} °C">${prep.name}</span>
      <span class="slot" data-s="heat"></span>` : `<span class="lbl dim">ready at once</span>`}
      <span class="break"></span>
      <span class="slot" data-s="fire"></span>
      <select data-f="dir" title="Thrust direction relative to the orbit">${dirs.map(([v, t]) =>
        `<option value="${v}"${v === f.dir ? " selected" : ""}>${t}</option>`).join("")}</select>
      <input type="number" data-f="dur" min="1" max="${maxDur}" value="${f.dur}" title="${durTip}">s
      <input type="datetime-local" data-f="when" value="${f.when}" title="Burn time in UTC.${prep ? ` The on-board sequence heats by itself ${Math.round(prep.lead_s / 60)} min before.` : ""}">
      <span class="slot" data-s="plan"></span><span class="slot" data-s="cancel"></span>`;
    row.querySelectorAll("[data-f]").forEach((el) => {
      el.disabled = !!this.lock;
      el.addEventListener("input", () => { f[el.dataset.f] = el.value; if (el.dataset.f === "when") f.touched = true; });
    });
    const dur = () => Math.max(1, Math.min(maxDur, Math.round(Number(f.dur) || 1)));
    const slot = (k, b) => row.querySelector(`[data-s="${k}"]`)?.replaceWith(b);
    if (prep) {
      const heat = document.createElement("span");
      heat.append(this.#button("On", false, () => this.onCommand("PROP_PREPARE", { state: "ON" }), "PROP_PREPARE", "Heater on"),
                  this.#button("Off", false, () => this.onCommand("PROP_PREPARE", { state: "OFF" }), "PROP_PREPARE", "Heater off"));
      slot("heat", heat);
    }
    slot("fire", this.#button("Fire", true, () => this.onCommand("THRUSTER_FIRE", { duration_s: dur(), direction: f.dir }),
      "THRUSTER_FIRE", "Now: slew to burn attitude, fire, slew back"));
    slot("plan", this.#button("Schedule", true, () => {
      const t = Date.parse(`${f.when}Z`) / 1000;          // input is UTC
      if (!Number.isFinite(t)) return this.log("✗ Enter the burn time first");
      this.onCommand("BURN_SCHEDULE", { exec_time: Math.round(t), duration_s: dur(), direction: f.dir });
    }, "BURN_SCHEDULE", "With a time tag: runs on board, also without contact"));
    const cancel = this.#button("Cancel", false, () => this.onCommand("BURN_CANCEL", {}), "BURN_CANCEL");
    cancel.classList.add("end");                          // right-aligned, after the lock hint
    slot("cancel", cancel);
  }

  // Redraw the command rows of both tabs: OVERVIEW for the selected subsystem, PROPULSION for maneuvers
  #renderCmds() {
    const s = MccView.SUBSYS[this.sel], box = this.$('.mcc-cmd[data-for="main"]');
    box.querySelector(".head").textContent = `Commands · ${s.title}`;
    const row = box.querySelector(".row");
    row.innerHTML = "";
    if (!s.cmds) row.innerHTML = `<span class="lock">No commands – telemetry only (ground segment)</span>`;
    else for (const [name, label, arg, critical] of s.cmds) {
      // Critical commands need a second click (like "arm & fire" in real control rooms)
      row.append(this.#button(label, critical, () => this.onCommand(name, arg || {}), name));
    }
    const prow = this.$('.mcc-cmd[data-for="prop"] .row');
    prow.innerHTML = "";
    this.#renderManeuver(prow);
    for (const r of [row, prow]) {
      if (!r.querySelector("[data-cmd]")) continue;
      r.insertAdjacentHTML("beforeend", this.lock ? `<span class="lock">locked: ${this.lock}</span>` : `<span class="lock why"></span>`);
    }
    this.#applyLocks();
  }

  // Value with limit marking. If the alarm level comes from Yamcs it wins, otherwise the thresholds from the MDB.
  static #lim(level, v, txt, warn, crit) {
    const lv = level === undefined ? (v <= crit ? "CRITICAL" : v <= warn ? "WARNING" : null) : level;
    if (!lv) return txt;
    return `<span class="${lv === "WARNING" || lv === "WATCH" ? "warn" : "crit"}">${txt}</span>`;
  }
  static #bar(pct) { return `<div class="mcc-bar"><i style="width:${Math.max(0, Math.min(100, pct))}%"></i></div>`; }
  static #hms(s) { s |= 0; return [s / 3600 | 0, (s / 60 | 0) % 60, s % 60].map(n => String(n).padStart(2, "0")).join(":"); }

  // No telemetry yet (no pass since loading, transmitter off …): clear the tiles
  #noTm() {
    this.root.classList.add("no-tm");
    this.root.querySelectorAll('.mcc-tile:not([data-part="orbit"])').forEach(t => {
      t.querySelector(".t b").textContent = "–";
      t.querySelector(".body").innerHTML = `<div class="v">no telemetry</div>`;
    });
    this.root.querySelectorAll("[data-val]").forEach(v => { v.textContent = "–"; });
    this.$('[data-tab="prop"] .st').textContent = "";
    this.$(".mcc-pstat").innerHTML = `<div class="v">no telemetry (on-board values only arrive during a pass with the transmitter on)</div>`;
  }

  // Orbit tile: flight dynamics on the ground (GS packet), also arrives without contact
  #orbitTile(tm, L) {
    const t = this.root.querySelector('.mcc-tile[data-part="orbit"]');
    if (!tm || tm.dev_total === undefined) {
      t.querySelector(".t b").textContent = "–";
      t.querySelector(".body").innerHTML = `<div class="v">no data</div>`;
      return;
    }
    const f = (v, d) => Number(v).toFixed(d), sg = (v, d) => (v >= 0 ? "+" : "") + f(v, d);
    const same = tm.mnv_count === 0;
    t.querySelector(".t b").innerHTML = same ? "= TLE" : `${f(tm.dev_total, tm.dev_total < 10 ? 2 : 0)} km`;
    t.querySelector(".body").innerHTML = same
      ? `<div class="v">Simulated = TLE orbit (no burn) · ${f(tm.orb_apogee, 0)}/${f(tm.orb_perigee, 0)} km</div>`
      : `<div class="v">Along ${sg(tm.dev_along, 1)} · radial ${sg(tm.dev_radial, 2)} · cross ${sg(tm.dev_cross, 2)} km</div>`
        + `<div class="v">Apo/Peri ${f(tm.orb_apogee, 1)}/${L("orb_perigee", tm.orb_perigee, f(tm.orb_perigee, 1), 250, 180)}`
        + ` km (TLE ${f(tm.tle_apogee, 1)}/${f(tm.tle_perigee, 1)}) · ${tm.mnv_count} burns</div>`;
  }

  update(tm, alarms = null) {
    this.tm = tm && tm.battery_soc !== undefined ? tm : null;
    this.#applyLocks();
    const L0 = (name, v, txt, warn, crit) => MccView.#lim(alarms ? (alarms[name] || null) : undefined, v, txt, warn, crit);
    this.#orbitTile(tm, L0);
    if (!tm || tm.battery_soc === undefined) return this.#noTm();
    this.root.classList.remove("no-tm");
    const B = MccView.#bar, f = (v, d = 1) => Number(v).toFixed(d);
    // alarms = alarm levels from Yamcs ({name: "WARNING"|...}); without them (preview) the view computes its own
    const L = (name, v, txt, warn, crit) => MccView.#lim(alarms ? (alarms[name] || null) : undefined, v, txt, warn, crit);
    const tile = (k, head, body) => {
      const t = this.root.querySelector(`.mcc-tile[data-part="${k}"]`);
      t.querySelector(".t b").innerHTML = head;
      t.querySelector(".body").innerHTML = body;
    };
    const val = (k, txt) => { this.root.querySelector(`[data-val="${k}"]`).innerHTML = txt; };

    tile("eps", L("battery_soc", tm.battery_soc, `${f(tm.battery_soc, 0)} %`, 30, 15),
      B(tm.battery_soc) + `<div class="v">${f(tm.battery_voltage, 2)} V · +${f(tm.solar_power)} / −${f(tm.load_power)} W</div>`);
    tile("solar", tm.panel_state, `<div class="v">${f(tm.panel_angle, 0)}° · ${tm.sunlit === "SUNLIT" ? "sun" : "shadow"}</div>`);
    const mm = (s) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`;
    const p = this.profile, prep = p?.prep, paused = tm.thruster_state === "PAUSED";
    const ready = tm.prop_ready === "READY" ? "ready to fire" : `not ready: ${MccView.READY_TXT[tm.prop_ready_reason] || tm.prop_ready_reason}`;
    const phase = { IDLE: ready, ARMED: `scheduled · burn in ${mm(tm.burn_countdown)}`, SLEW: `slewing · burn in ${mm(tm.burn_countdown)}`,
                    FIRING: paused ? "PAUSED in Earth's shadow (electric)" : "FIRING", RETURN: "slewing back" }[tm.burn_state] || tm.burn_state;
    const last = tm.last_burn_result === "NONE" ? "" : ` · last: ${L("last_burn_result", 0, tm.last_burn_result, -1, -1)}`
      + ` ${f(tm.burn_dv_act, 2)}/${f(tm.burn_dv_plan, 2)} m/s`;
    const kg = (v) => (v < 10 ? `${f(v * 1000, 0)} g` : `${f(v, v < 100 ? 1 : 0)} kg`);
    const prepTxt = tm.prop_profile === "NONE" ? "no thruster"
      : !(tm.prep_min > 0) ? "no preparation needed"
      : `${prep?.name || "Preparation"} ${f(tm.prep_temp, 0)} °C (from ${f(tm.prep_min, 0)})${tm.prep_state === "ON" ? " · heater on" : ""}`;
    const head = tm.burn_state === "IDLE" ? (tm.prop_ready === "READY" ? "READY" : tm.thruster_state) : paused ? "PAUSED" : tm.burn_state;
    const fuel = `${kg(tm.prop_mass)} (${L("propellant", tm.propellant, f(tm.propellant, 0) + " %", 10, 3)}) · Δv left ${f(tm.dv_remaining, 1)} m/s`;
    tile("thruster", head, B(tm.propellant) + `<div class="v">${fuel}</div><div class="v">${phase} · <u>Propulsion tab ▸</u></div>`);
    // PROPULSION tab: status in large type, below it propellant, preparation, maneuver
    this.$('[data-tab="prop"] .st').textContent = `· ${head}`;
    this.$(".mcc-pstat").innerHTML = `<div class="big">${head === "READY" ? "Ready to fire" : phase}</div>`
      + B(tm.propellant)
      + `<div class="v"><span class="k">Propellant</span> ${fuel} · used ${f(tm.delta_v, 2)} m/s so far</div>`
      + `<div class="v"><span class="k">Preparation</span> ${prepTxt}</div>`
      + `<div class="v"><span class="k">Maneuver</span> ${tm.burn_direction} ${f(tm.burn_duration, 0)} s · attitude ${tm.att_mode}${last}</div>`;
    tile("comms", `TX ${tm.tx_state}`, `<div class="v">TM ${tm.tm_count ?? "–"} · TC ${tm.tc_count} · ${tm.last_tc}: ${tm.last_tc_result}</div>`);
    tile("obc", tm.obc_mode === "SAFE" ? `<span class="warn">SAFE</span>` : tm.obc_mode,
      `<div class="v">Up ${MccView.#hms(tm.uptime_s)} · Boot ${tm.boot_count} · Err ${tm.error_count}</div>`);

    val("solar", `${tm.panel_state} ${f(tm.solar_power)} W`);
    val("eps", L("battery_soc", tm.battery_soc, `${f(tm.battery_soc, 0)} %`, 30, 15));
    val("thruster", `${tm.burn_state === "IDLE" ? tm.thruster_state : tm.burn_state} · Δv ${f(tm.dv_remaining, 0)} m/s`);
    val("comms", `TX ${tm.tx_state}`);
    val("obc", tm.obc_mode);

    // Sketch: arrays by panel_angle (0° = stowed, 90° = deployed), flame, radio waves, safe mode
    const d = Math.max(0, Math.min(1, tm.panel_angle / 90));
    this.root.querySelectorAll(".pnl").forEach(p => p.setAttribute("transform", `translate(0 ${-p.dataset.i * 36 * d})`));
    const sat = this.root.querySelector(".sat");
    sat.classList.toggle("firing", tm.thruster_state === "FIRING");
    sat.classList.toggle("tx", tm.tx_state === "ON");
    sat.classList.toggle("safe", tm.obc_mode === "SAFE");
  }
}
window.MccView = MccView;
