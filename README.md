# Mission Control Simulation (McSim)

> **Alpha release v0.1.0-alpha:** McSim is in alpha state, in early development. Expect changes and rough edges.

McSim predicts passes of real satellites on a 3D globe and lets you fly a simulated twin of one of them through a
real mission control system.

![McSim Lab: pass list, orbit view and control room](docs/images/mcsim-orbit-view.jpg)

## Core ideas

- **Real orbits:** live TLEs from [CelesTrak](https://celestrak.org/), computed with [Skyfield](https://rhodesmill.org/skyfield/) (SGP4).
- **Real ground segment:** telemetry and commands go through [Yamcs](https://yamcs.org/), as in real operations.
- **Physics with consequences:** every burn changes the simulated orbit, limited by the satellite's fixed propulsion.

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

Simplified physics, no authentication (run it locally only), one simulated satellite at a time.

## Credits

Developed by faafcode with AI assistance from Claude (Anthropic). Built on Skyfield, CelesTrak,
[CesiumJS](https://cesium.com/platform/cesiumjs/) (Apache-2.0), Yamcs (AGPL-3.0, separate container),
[OpenStreetMap](https://www.openstreetmap.org/copyright) and the VT323 font (SIL OFL 1.1).

The green control room look is heavily inspired by the retro terminals of the *Fallout* games, simply because
I love that design. McSim is an independent, unofficial project, not affiliated with or endorsed by Bethesda or ZeniMax.

## License

No license yet: all rights reserved by the author.
