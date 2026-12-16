<p align="center">
  <img src="docs/images/mcsim-logo.png" width="360" alt="McSim logo: two green orbits forming an M around a red star, followed by cSim">
</p>

# Mission Control Simulation (McSim)

> **Alpha release v0.1.1-alpha:** McSim is in alpha state, in early development. Expect changes and rough edges.

McSim predicts passes of real satellites on a 3D globe and lets you fly a simulated twin of one of them through a
real mission control system.

**Live demo: [mcsim.tapir-betelgeuse.ts.net](https://mcsim.tapir-betelgeuse.ts.net/)** runs on a small Raspberry Pi,
so it can be slow or offline at times. One visitor at a time is in control of the satellite, everyone else watches live.

![McSim Lab: pass list, orbit view and control room](docs/images/mcsim-orbit-view.jpg)

## Core ideas

- **Real orbits:** live TLEs from [CelesTrak](https://celestrak.org/), computed with [Skyfield](https://rhodesmill.org/skyfield/) (SGP4).
- **Real ground segment:** telemetry and commands go through [Yamcs](https://yamcs.org/), as in real operations.
- **Physics with consequences:** every burn changes the simulated orbit, limited by the satellite's fixed propulsion.

## New in v0.1.1-alpha

- **Location pin:** click the pin, then the map (or drag it onto the map) to place your ground station.
- **Real time by default:** after computing passes, the clock starts at the current time at 1×.
- **Favorites:** star satellites and compute passes for just those.
- **Visitor list:** see who else is watching, by callsign or as "Guest N", without IP addresses.
- **Orbit elements explained:** in the orbit view, a clicked element is highlighted and a dot marks the point its value refers to.
- **Clock tooltip:** the clock shows who may change the simulation time.
- **Telemetry check:** if the Yamcs database is older than the app, the control room says so instead of staying silent.
- **Fix:** CesiumJS loads correctly from the CDN when `setup.sh` was not run.

## Quick start

Needs Python 3.11+, and Podman or Docker for the control room. Tested on Linux.

```bash
git clone https://github.com/faafcode/mcsim.git
cd mcsim/code
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
./setup.sh                                   # loads CesiumJS via npm (falls back to a CDN)

python -m flyby.server --no-mcc              # pass prediction only, without Yamcs
```

With the control room:

```bash
cd yamcs && YAMCS_SECRET='your-secret' podman compose up --build -d && cd ..
python -m flyby.server --tc-bind 0.0.0.0
```

Open **http://localhost:8000**.

## Known limitations

Simplified physics, no authentication (if you run it yourself, keep it on your own machine), one simulated satellite at a time.

## Credits

Developed by faafcode with AI assistance from Claude (Anthropic). Built on Skyfield, CelesTrak,
[CesiumJS](https://cesium.com/platform/cesiumjs/) (Apache-2.0), Yamcs (AGPL-3.0, separate container),
[OpenStreetMap](https://www.openstreetmap.org/copyright) and the VT323 font (SIL OFL 1.1).

The green control room look is heavily inspired by the retro terminals of the *Fallout* games, simply because
I love that design. McSim is an independent, unofficial project, not affiliated with or endorsed by Bethesda or ZeniMax.

## License

No license yet: all rights reserved by the author.
