// McSim Lab: Moon and planets around the Earth (step 1 and 2 of the solar system idea).
//   * Moon: Cesium already draws it at its true place (scene.moon). Here: its orbit as a line and a label with the
//     distance, both to scale. Same ephemeris (Simon 1994) and frame (ICRF) as Cesium's Moon, so they match.
//   * Planets: direction markers with names. The direction is true (Skyfield + JPL DE421 on the server, /api/sky),
//     the distance is not: all markers sit on one sphere just beyond the Moon's orbit, the true distance is in the label.
//     With a site the label also says where to look (compass direction and height above the horizon).
// Uses the globals of app.js (viewer, station, dirName).
"use strict";

{
  const J = Cesium.JulianDate;
  const MOON_DAYS = 27.321661;          // sidereal month: one revolution against the stars
  const MARKER_R = 5.0e8;               // radius of the marker sphere for the planets (m), just beyond the Moon
  const COLORS = { Mercury: "#c9c2b8", Venus: "#f6e7b8", Mars: "#ff8a5c", Jupiter: "#e9c9a0",
                   Saturn: "#f2dd8e", Uranus: "#a6eef0", Neptune: "#7f9bff" };
  const unix = (t) => J.toDate(t).getTime() / 1000;

  // Far plane: the default (500 000 km) would cut off the Moon and the markers when zoomed out
  viewer.camera.frustum.far = 1e10;

  // ICRF → Earth-fixed as in Cesium's Moon.js (exact matrix once loaded, otherwise the TEME approximation)
  const m3 = new Cesium.Matrix3();
  const icrfToFixed = (t) => Cesium.Transforms.computeIcrfToFixedMatrix(t, m3)
    || Cesium.Transforms.computeTemeToPseudoFixedMatrix(t, m3);
  const moonIcrf = (t, r = new Cesium.Cartesian3()) =>
    Cesium.Simon1994PlanetaryPositions.computeMoonPositionInEarthInertialFrame(t, r);

  // --- switches (remembered in this browser, like the other layers)
  const box = (id, key) => {
    const b = document.getElementById(id);
    b.checked = localStorage.getItem(key) !== "0";
    b.addEventListener("change", () => localStorage.setItem(key, b.checked ? "1" : "0"));
    return b;
  };
  const moonBox = box("moon", "moonOrbit"), planetsBox = box("planets", "planets");

  // Behind the Earth: hide the whole marker instead of letting the globe cut its label in half
  const occluder = new Cesium.EllipsoidalOccluder(Cesium.Ellipsoid.WGS84, Cesium.Cartesian3.ZERO);
  viewer.scene.preRender.addEventListener(() => { occluder.cameraPosition = viewer.camera.positionWC; });

  // --- Moon: orbit (one sidereal month around the clock time, inertial) and label
  let orbit = null, orbitMid = null;            // inertial points, recomputed when the clock is a day away
  const orbitIcrf = (t) => {
    if (!orbit || Math.abs(J.secondsDifference(t, orbitMid)) > 86400) {
      orbitMid = J.clone(t);
      orbit = [];
      const n = 360, start = J.addDays(t, -MOON_DAYS / 2, new J());
      for (let i = 0; i <= n; i++) orbit.push(moonIcrf(J.addDays(start, (i / n) * MOON_DAYS, new J())));
    }
    return orbit;
  };
  const moonOn = new Cesium.CallbackProperty(() => moonBox.checked, false);
  viewer.entities.add({ id: "moon-orbit", name: "Moon orbit (one revolution, to scale)",
    polyline: { show: moonOn, width: 1.5, arcType: Cesium.ArcType.NONE,
      material: Cesium.Color.fromCssColorString("#c8d0dc").withAlpha(0.55),
      positions: new Cesium.CallbackProperty((t) => {
        const m = icrfToFixed(t);
        return orbitIcrf(t).map((p) => Cesium.Matrix3.multiplyByVector(m, p, new Cesium.Cartesian3()));
      }, false) } });
  const moonFixed = (t) => Cesium.Matrix3.multiplyByVector(icrfToFixed(t), moonIcrf(t), new Cesium.Cartesian3());
  const moonLabelOn = new Cesium.CallbackProperty((t) => moonBox.checked && occluder.isPointVisible(moonFixed(t)), false);
  viewer.entities.add({ id: "moon-label", name: "Moon",
    position: new Cesium.CallbackPositionProperty(moonFixed, false),
    point: { show: moonLabelOn, pixelSize: 5, color: Cesium.Color.fromCssColorString("#e6e9ee"),
             disableDepthTestDistance: Number.POSITIVE_INFINITY },
    label: { show: moonLabelOn, disableDepthTestDistance: Number.POSITIVE_INFINITY, font: "bold 13px sans-serif", fillColor: Cesium.Color.fromCssColorString("#e6e9ee"),
      outlineWidth: 3, style: Cesium.LabelStyle.FILL_AND_OUTLINE, pixelOffset: new Cesium.Cartesian2(10, 0),
      horizontalOrigin: Cesium.HorizontalOrigin.LEFT,
      text: new Cesium.CallbackProperty((t) => {
        const km = Cesium.Cartesian3.magnitude(moonIcrf(t)) / 1000;
        return `Moon · ${Math.round(km).toLocaleString("en-US").replace(/,/g, " ")} km` + skyText(t, moonIcrf(t));
      }, false) } });

  // --- Where to look from the site: ICRF direction → az/el at the ground station (Earth's center → site parallax is
  // ignored for the planets, about 1° for the Moon, so the Moon uses its true position)
  function skyText(t, icrf) {
    const st = station?.position?.getValue(t);
    if (!st) return "";
    const fixed = Cesium.Matrix3.multiplyByVector(icrfToFixed(t), icrf, new Cesium.Cartesian3());
    const near = Cesium.Cartesian3.magnitude(icrf) > 2;          // a position (m), not a unit vector
    const v = near ? Cesium.Cartesian3.subtract(fixed, st, new Cesium.Cartesian3()) : fixed;
    const enu = Cesium.Matrix4.inverseTransformation(Cesium.Transforms.eastNorthUpToFixedFrame(st), new Cesium.Matrix4());
    const l = Cesium.Matrix4.multiplyByPointAsVector(enu, v, new Cesium.Cartesian3());
    Cesium.Cartesian3.normalize(l, l);
    const el = Cesium.Math.toDegrees(Math.asin(l.z));
    const az = (Cesium.Math.toDegrees(Math.atan2(l.x, l.y)) + 360) % 360;
    return el < 0 ? " · below horizon" : ` · ${dirName(az)}, ${el.toFixed(0)}° high`;
  }

  // --- Planets: one request per clock hour (they move less than 0.1° per hour), the last answer stays meanwhile
  const sky = new Map();                 // hour (Unix s) → answer of /api/sky
  let current = null, busy = false, pauseUntil = 0;
  async function loadSky(hour) {
    busy = true;
    try {
      const r = await fetch(`/api/sky?t=${hour}`);
      const d = await r.json();
      if (!r.ok) throw new Error(d.error || r.status);
      sky.set(hour, d);
      if (sky.size > 48) sky.delete(sky.keys().next().value);
      planetsBox.parentElement.title = planetsTitle;
    } catch (e) {
      pauseUntil = Date.now() + 60e3;    // e.g. ephemeris not downloadable yet: try again in a minute
      planetsBox.parentElement.title = `Planets not available: ${e.message}`;
    } finally { busy = false; }
  }
  const planetsTitle = planetsBox.parentElement.title;
  viewer.clock.onTick.addEventListener((clock) => {
    if (!planetsBox.checked) return;
    const hour = Math.floor(unix(clock.currentTime) / 3600) * 3600;
    if (sky.has(hour)) current = sky.get(hour);
    else if (!busy && Date.now() > pauseUntil) loadSky(hour);
  });

  const markerPos = (t, name) => {
    const d = dirOf(name);
    if (!d) return undefined;
    return Cesium.Matrix3.multiplyByVector(icrfToFixed(t), Cesium.Cartesian3.multiplyByScalar(d, MARKER_R, d),
      new Cesium.Cartesian3());
  };
  const dirOf = (name) => {
    const p = current?.planets.find((q) => q.name === name);
    return p && new Cesium.Cartesian3(...p.dir);
  };
  for (const name of Object.keys(COLORS)) {
    const color = Cesium.Color.fromCssColorString(COLORS[name]);
    const on = new Cesium.CallbackProperty((t) => {
      if (!planetsBox.checked || !current) return false;
      const p = markerPos(t, name);
      return !!p && occluder.isPointVisible(p);
    }, false);
    viewer.entities.add({ id: `planet-${name}`, name: `${name} (direction from the Earth; distance not to scale)`,
      position: new Cesium.CallbackPositionProperty((t) => markerPos(t, name), false),
      point: { show: on, color, outlineColor: Cesium.Color.BLACK, outlineWidth: 1,
        disableDepthTestDistance: Number.POSITIVE_INFINITY,
        pixelSize: new Cesium.CallbackProperty(() => {
          const mag = current?.planets.find((q) => q.name === name)?.mag;
          return mag == null ? 6 : Cesium.Math.clamp(9 - mag, 4, 12);   // brighter = bigger
        }, false) },
      label: { show: on, font: "13px sans-serif", fillColor: color, outlineWidth: 3,
        disableDepthTestDistance: Number.POSITIVE_INFINITY,
        style: Cesium.LabelStyle.FILL_AND_OUTLINE, pixelOffset: new Cesium.Cartesian2(10, 0),
        horizontalOrigin: Cesium.HorizontalOrigin.LEFT,
        text: new Cesium.CallbackProperty((t) => {
          const p = current?.planets.find((q) => q.name === name);
          if (!p) return "";
          const mag = p.mag == null ? "" : ` · ${p.mag > 0 ? "+" : p.mag < 0 ? "−" : ""}${Math.abs(p.mag).toFixed(1)} mag`;
          return `${name} · ${p.au.toFixed(2)} AU${mag}` + skyText(t, new Cesium.Cartesian3(...p.dir));
        }, false) } });
  }
}
