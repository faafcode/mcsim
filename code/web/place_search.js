"use strict";
// Place search by name above latitude / longitude: OpenStreetMap Nominatim (https://nominatim.org).
// Usage policy https://operations.osmfoundation.org/policies/nominatim/: at most 1 request per second, no
// search-as-you-type (only on Enter or the button), attribution. The browser sends Referer and User-Agent itself.
// A result sets latitude, longitude and height like a click on the map, and the camera flies there.
(() => {
  const input = document.getElementById("place-q"), btn = document.getElementById("place-go");
  const list = document.getElementById("place-results");
  let last = 0;

  const show = (items) => {
    list.replaceChildren(...items);
    list.hidden = !items.length;
  };
  const note = (text) => show([Object.assign(document.createElement("li"), { className: "note", textContent: text })]);

  function choose(r) {
    const lat = Number(r.lat), lon = Number(r.lon);
    form.lat.value = lat.toFixed(4);
    form.lon.value = lon.toFixed(4);
    for (const f of [form.lat, form.lon]) f.dispatchEvent(new Event("change", { bubbles: true }));
    lookupHeight(lat, lon);                                   // observer.js: height above sea level
    updatePin();                                              // app.js
    input.value = r.display_name.split(",")[0];
    show([]);
    viewer.camera.flyTo({ destination: Cesium.Cartesian3.fromDegrees(lon, lat, 1.5e6), duration: 1.5 });
    setStatus(`Location set: ${r.display_name.split(",").slice(0, 2).join(",")} · press "Compute passes"`);
  }

  async function search() {
    const q = input.value.trim();
    if (!q) return show([]);
    const wait = last + 1100 - Date.now();                    // at most one request per second
    if (wait > 0) await new Promise((ok) => setTimeout(ok, wait));
    last = Date.now();
    note("Searching …");
    try {
      const url = "https://nominatim.openstreetmap.org/search?format=jsonv2&limit=6&accept-language=en,de&q="
        + encodeURIComponent(q);
      const res = await fetch(url);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const hits = await res.json();
      if (!hits.length) return note("Nothing found");
      if (hits.length === 1) return choose(hits[0]);
      show(hits.map((r) => {
        const li = document.createElement("li");
        const b = Object.assign(document.createElement("button"), { type: "button", textContent: r.display_name,
          title: `lat ${Number(r.lat).toFixed(4)}°, lon ${Number(r.lon).toFixed(4)}°` });
        b.addEventListener("click", () => choose(r));
        li.append(b);
        return li;
      }));
    } catch (e) {
      note(`Search not available (${e.message})`);
    }
  }

  btn.addEventListener("click", search);
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); search(); }  // not the form: Enter here searches, it does not compute
    if (e.key === "Escape") show([]);
  });
})();
