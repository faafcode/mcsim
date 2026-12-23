"use strict";
// Location at the start: where the visitor is, if the browser may say so (navigator.geolocation asks for permission and
// works only over HTTPS or on localhost). Refused, not available or too slow: Munich, as in the form fields.
// The place goes into the form like a pin. The server needs it to compute passes and keeps it only in memory for minutes; other
// visitors never get it (control room: only a circle, see flyby/mcc.py). A location that is already set is never replaced.
// Then this file starts the first computation. Uses form, updatePin, setStatus (app.js) and lookupHeight (observer.js).
addEventListener("DOMContentLoaded", async () => {            // after all scripts, so the fields have their final values
  const untouched = () => form.lat.value === form.lat.defaultValue && form.lon.value === form.lon.defaultValue;
  const locate = (timeout) => new Promise((done) => navigator.geolocation.getCurrentPosition(
    (p) => done(p.coords), () => done(null), { timeout, maximumAge: 600000 }));
  const use = (c) => {
    if (!c || !untouched()) return false;                      // set by hand in the meantime: that counts
    form.lat.value = c.latitude.toFixed(4);
    form.lon.value = c.longitude.toFixed(4);
    lookupHeight(c.latitude, c.longitude);
    updatePin();
    return true;
  };
  let state = "denied";
  if (untouched() && isSecureContext && navigator.geolocation) {
    state = await navigator.permissions?.query({ name: "geolocation" }).then((s) => s.state, () => "prompt") ?? "prompt";
  }
  if (state === "granted") use(await locate(5000));             // allowed before: compute only once, for the right place
  form.requestSubmit();
  // Not decided yet: Munich is on screen while the browser asks; a yes computes again for the visitor's place
  if (state === "prompt" && use(await locate(60000))) form.requestSubmit();
});
