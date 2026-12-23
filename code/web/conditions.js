"use strict";
// --- Observing conditions: how likely is a visible pass really seen? ---
// The server says whether a pass is sunlit under a dark sky (flyby/visibility.py) and how bright it is with an average
// clear atmosphere (extinction for AOD 0.1). Here in the browser come the things that change by the hour:
//   * weather, Open-Meteo forecast (16 days): low / mid / high clouds, visibility (fog, mist), precipitation, humidity
//     https://open-meteo.com/en/docs
//   * aerosols (haze, Saharan dust, smoke), Open-Meteo air quality, CAMS forecast (5 days): aerosol optical depth at 550 nm
//     https://open-meteo.com/en/docs/air-quality-api  (data: Copernicus Atmosphere Monitoring Service)
//   * sky brightness: light pollution of the site (chosen by the user), moonlight and twilight
// Result per pass: the magnitude after extinction, the faintest magnitude the eye still sees there (limiting magnitude),
// and a chance in percent that the sky is open.

const AOD_DEFAULT = 0.1;                    // as flyby/visibility.py
// Night sky brightness without Moon, mag per arcsec² (SQM), roughly Bortle 2, 4, 5, 6–7, 8–9
const SKY_CLASSES = {
  dark: { sqm: 21.7, name: "dark site" },
  rural: { sqm: 21.2, name: "rural" },
  suburban: { sqm: 20.3, name: "suburban" },
  bright: { sqm: 19.5, name: "bright suburban" },
  city: { sqm: 18.5, name: "city" },
};

/** Relative air mass at elevation h degrees (Kasten & Young 1989). */
function airmass(h) {
  h = Math.max(h, 0);
  return 1 / (Math.sin(h * Math.PI / 180) + 0.50572 * Math.pow(h + 6.07995, -1.6364));
}
/** Extinction in mag per air mass: Rayleigh (thinner air higher up) + ozone + aerosols (Green 1992, ICQ 14, 55). */
function extinctionK(altM, aod) {
  return 0.1451 * Math.exp(-Math.max(altM, 0) / 7996) + 0.016 + 1.086 * aod;
}
/** Aerosol optical depth swells in damp air (water uptake of the particles); only used when no CAMS value exists,
 *  because CAMS already gives the AOD for the real humidity. Growth exponent 0.3 after Hänel, capped at 97 %. */
const humidAod = (rh) => AOD_DEFAULT * Math.pow(1 - Math.min(rh ?? 70, 97) / 100, -0.3) / Math.pow(0.3, -0.3);

/** Sky brightness in mag/arcsec² from the Moon (altitude, phase angle in degrees), very rough: full Moon high up
 *  ≈ 18 mag/arcsec², fainter with the phase like the Moon itself (Allen: 0.026·α + 4e-9·α⁴) and when low. */
function moonSky(sky, k) {
  if (!sky || sky.moon_alt <= 0) return null;
  const a = Math.abs(sky.moon_phase);
  return 18.0 + 0.026 * a + 4e-9 * a ** 4 + k * (airmass(sky.moon_alt) - 1);
}
/** Twilight sky, from the Sun's altitude (−6° … −18°), rough linear fit: −6° ≈ 15.5, −12° ≈ 18.8, −18° ≈ 22. */
const twilightSky = (sunAlt) => (sunAlt == null || sunAlt <= -18) ? null : 15.5 + (-6 - sunAlt) * 6.5 / 12;
/** Add sky brightnesses (as light, not as magnitudes). */
function addSky(...b) {
  const f = b.filter((x) => x != null).reduce((s, x) => s + 10 ** (-0.4 * x), 0);
  return -2.5 * Math.log10(f);
}
/** Faintest star the eye sees at a sky brightness of b mag/arcsec² (Schaefer's fit as used for SQM readings). */
const limitingMag = (b) => 7.93 - 5 * Math.log10(10 ** (4.316 - b / 5) + 1);

// --- Forecast data, one request each per site and half hour ---
let wx = null;                              // {key, t[], low[], mid[], high[], vis[], rh[], rain[], code[], aodT[], aod[], dust[]}
async function loadConditions(site) {
  if (!site) { wx = null; return false; }
  const key = `${site.lat.toFixed(2)},${site.lon.toFixed(2)},${Math.floor(Date.now() / 1.8e6)}`;
  if (wx?.key === key) return false;
  const q = `latitude=${site.lat.toFixed(3)}&longitude=${site.lon.toFixed(3)}&timeformat=unixtime`;
  const [w, a] = await Promise.all([
    fetch(`https://api.open-meteo.com/v1/forecast?${q}&forecast_days=16&hourly=cloud_cover_low,cloud_cover_mid,`
      + "cloud_cover_high,visibility,relative_humidity_2m,precipitation,weather_code").then((r) => r.ok ? r.json() : null).catch(() => null),
    fetch(`https://air-quality-api.open-meteo.com/v1/air-quality?${q}&forecast_days=7&hourly=aerosol_optical_depth,dust`)
      .then((r) => r.ok ? r.json() : null).catch(() => null),
  ]);
  const h = w?.hourly, ha = a?.hourly;
  wx = {
    key, ok: !!h, t: h?.time || [], low: h?.cloud_cover_low, mid: h?.cloud_cover_mid, high: h?.cloud_cover_high,
    vis: h?.visibility, rh: h?.relative_humidity_2m, rain: h?.precipitation, code: h?.weather_code,
    aodT: ha?.time || [], aod: ha?.aerosol_optical_depth, dust: ha?.dust,
  };
  return true;
}
/** Index of the forecast hour nearest to unix time s, or -1 outside the forecast. */
function hourIdx(times, s) {
  if (!times.length || s < times[0] - 1800 || s > times[times.length - 1] + 1800) return -1;
  return Math.max(0, Math.min(times.length - 1, Math.round((s - times[0]) / 3600)));
}
const val = (arr, i) => (arr && i >= 0 && arr[i] != null) ? arr[i] : null;

/** Conditions for one visible pass. Returns null for passes that are not visible anyway, otherwise
 *  {mag, limit, faint, chance (0–1, or null beyond the forecast), why[] (what lowers the chance), parts (for the tooltip)}. */
function conditionsFor(p, skyClass, altM) {
  if (p.vis !== "visible") return null;
  const s = new Date(p.look.max.t).getTime() / 1000;
  const i = wx ? hourIdx(wx.t, s) : -1, ia = wx ? hourIdx(wx.aodT, s) : -1;
  const rh = val(wx?.rh, i);
  const camsAod = val(wx?.aod, ia);
  const aod = camsAod ?? humidAod(rh);
  const k = extinctionK(altM, aod);
  const mag = p.mag != null ? p.mag + (k - extinctionK(altM, AOD_DEFAULT)) * airmass(p.mag_el ?? p.look.max.el) : null;
  const sky = addSky(SKY_CLASSES[skyClass]?.sqm ?? 20.3, moonSky(p.sky, k), twilightSky(p.sky?.sun_alt));
  const limit = limitingMag(sky);
  const faint = mag != null && mag > limit;

  const why = [];
  const f = { clouds: null, fog: null, rain: null };     // weather parts (0–1 each)
  if (i >= 0) {
    const L = val(wx.low, i) / 100, M = val(wx.mid, i) / 100, H = val(wx.high, i) / 100;
    f.clouds = (1 - L) * (1 - 0.7 * M) * (1 - 0.3 * H);    // low clouds block fully, thin high cirrus only a little
    if (L > 0.3) why.push(`low clouds ${Math.round(L * 100)} %`);
    if (M > 0.3) why.push(`mid clouds ${Math.round(M * 100)} %`);
    if (H > 0.5) why.push(`high clouds ${Math.round(H * 100)} %`);
    const v = val(wx.vis, i), code = val(wx.code, i), rain = val(wx.rain, i);
    f.fog = 1;
    if (code === 45 || code === 48 || (v != null && v < 1000)) { f.fog = 0; why.push("fog"); }
    else if (v != null && v < 5000) { f.fog = 0.5; why.push(`mist, ${(v / 1000).toFixed(1)} km visibility`); }
    f.rain = 1;
    if (code >= 95) { f.rain = 0.05; why.push("thunderstorm"); }
    else if ((rain ?? 0) >= 0.1 || (code >= 51 && code <= 86)) { f.rain = 0.1; why.push(code >= 71 && code <= 86 ? "snow" : "rain"); }
  }
  // Three factors (0–1), multiplied to the chance:
  //   clouds: cloud cover, and rain, snow or thunderstorm falling out of them (forecast)
  //   air:    fog or mist (forecast visibility) times the haze: light the aerosols take away at the pass's
  //           elevation compared with very clean air (AOD 0.05)
  //   sky:    how far the satellite stays above the faintest magnitude your sky allows (light pollution, Moon,
  //           twilight): 1 mag or more brighter = 100 %, just at the limit = 50 %, 1 mag fainter = 0 %;
  //           objects of unknown brightness are judged by the sky alone (limit 6.5 = 100 %, 3 = 0 %)
  const el = p.mag_el ?? p.look.max.el;
  const haze = 10 ** (-0.4 * Math.max(0, k - extinctionK(altM, 0.05)) * airmass(el));
  const factors = {
    clouds: f.clouds == null ? null : f.clouds * f.rain,
    air: (f.fog ?? 1) * haze,
    sky: mag != null ? Math.min(1, Math.max(0, 0.5 + (limit - mag) / 2)) : Math.min(1, Math.max(0, (limit - 3) / 3.5)),
  };
  const chance = factors.clouds == null ? null : factors.clouds * factors.air * factors.sky;
  if (faint) why.push(`too faint for this sky (limit ${limit.toFixed(1)})`);
  if (camsAod != null && camsAod > 0.3) why.push(`hazy air, AOD ${camsAod.toFixed(2)}`);
  if (p.sky?.moon_alt > 0 && Math.abs(p.sky.moon_phase) < 90) why.push("bright Moon");
  return {
    mag, limit, faint, chance, factors, why,
    parts: { aod, cams: camsAod != null, dust: val(wx?.dust, ia), rh, k, sky },
  };
}
