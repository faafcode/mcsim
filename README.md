<p align="center">
  <img src="docs/images/mcsim-logo.png" width="360" alt="McSim logo: two green orbits forming an M around a red star, followed by cSim">
</p>

# Mission Control Simulation (McSim)

> **Alpha release v0.3.0-alpha:** McSim is in early development. Expect changes and rough edges.

McSim predicts passes of real satellites on a 3D globe and lets you fly a simulated twin of one of them through a
real mission control system.

I built it to work through satellite operations end to end: from orbit data and pass prediction to telemetry,
telecommands and manoeuvres that only work while the satellite is in contact with the ground station.

**Live demo: [mcsim.tapir-betelgeuse.ts.net](https://mcsim.tapir-betelgeuse.ts.net/)** runs on a small Raspberry Pi,
so it can be slow or offline at times. One visitor at a time is in control of the satellite, everyone else watches live.

![McSim Lab: where to look for a visible pass and the control room with the next passes](docs/images/mcsim-control-room.jpg)

## Core ideas

- **Real orbits:** live TLEs from [CelesTrak](https://celestrak.org/), computed with [Skyfield](https://rhodesmill.org/skyfield/) (SGP4).
- **Real ground segment:** telemetry and commands go through [Yamcs](https://yamcs.org/), as in real operations.
- **Physics with consequences:** every burn changes the simulated orbit, limited by the satellite's fixed propulsion.

## How it works

<details>
<summary><b>Show the architecture diagram</b></summary>
<br>

[![How McSim works: the browser talks to the web server, which computes passes from CelesTrak data and runs the control room. The control room commands through Yamcs, which exchanges CCSDS packets with the simulated satellite over UDP.](docs/images/mcsim-how-it-works.png)](docs/images/mcsim-how-it-works.svg)

</details>

| Part | What it does |
|---|---|
| `code/flyby/predict.py`, `visibility.py` | AOS, highest point and LOS; which passes can be seen with the naked eye |
| `code/flyby/sat_sim.py` | simulated satellite: power, solar arrays, eclipse, transmitter, SAFE mode, thruster |
| `code/flyby/orbit.py`, `propulsion.py` | orbit after a burn, delta-v budget, propulsion classes |
| `code/flyby/tmtc.py`, `code/yamcs/` | telemetry and command definitions, from which the Yamcs database (XTCE) and displays are generated |
| `code/flyby/mcc.py` | one operator at a time, queue, acknowledgements, clean hand-over |
| `code/web/` | user interface in plain JavaScript, without a framework |

## What you can do

**Plan passes**
- Compute passes for a CelesTrak group, a single satellite or your favorites, with sky plot and time warp.
- See which passes are visible to the naked eye, with a chance estimated from brightness, light pollution, Moon, clouds
  and haze, and where to look with direction, elevation and countdown.
- Set your location by search, on the map or from the browser. Optionally, nearby buildings block the view, also from a
  window, a balcony or the roof.

**Operate the satellite**
- Take control under a callsign, jump to the next pass and send commands. Telemetry arrives only in contact.
- Each command has its own interlocks in Yamcs, for example no burn before the thruster is ready.
- Every acknowledgement counts only for its own command, even if two run shortly after each other.
- Plan and fire a burn, then compare the simulated orbit with the catalogue orbit and see how the next passes shift.

**Understand the orbit**
- Orbit view with explained orbital elements, and axis triads for ECI, ECEF, ENU and RSW.
- Moon orbit and planet directions (JPL ephemeris DE421).

## Screenshots

Click a picture for the full size.

<table>
<tr>
<td align="center" width="33%"><a href="docs/images/mcsim-naked-eye-passes.jpg"><img src="docs/images/mcsim-naked-eye-passes.jpg" width="280" alt="Naked eye passes from the Himalayas and the orbits of the brightest satellites"></a><br><sub>Naked eye passes from the Himalayas and the orbits of the brightest satellites</sub></td>
<td align="center" width="33%"><a href="docs/images/mcsim-contact-skyplot.jpg"><img src="docs/images/mcsim-contact-skyplot.jpg" width="280" alt="Contact during a pass, frames widget and sky plot"></a><br><sub>Contact during a pass, frames widget and sky plot</sub></td>
<td align="center" width="33%"><a href="docs/images/mcsim-yamcs-parameters.jpg"><img src="docs/images/mcsim-yamcs-parameters.jpg" width="280" alt="Yamcs parameters next to McSim during a pass"></a><br><sub>Yamcs parameters next to McSim during a pass</sub></td>
</tr>
</table>

## Quick start

Needs Python 3.11+, and Podman or Docker for the control room. Tested on Linux.

```bash
git clone https://github.com/faafcode/mcsim.git
cd mcsim/code
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
./setup.sh                                   # loads CesiumJS from npm (without it, a CDN is used)

python -m flyby.server --no-mcc              # pass prediction only, without Yamcs
```

With the control room:

```bash
cd yamcs && YAMCS_SECRET="$(openssl rand -hex 32)" podman compose up --build -d && cd ..
python -m flyby.server --tc-bind 0.0.0.0     # so that commands from the Yamcs container arrive
```

Open **http://localhost:8000**.

The tests need no network and no Yamcs: `for t in tests/test_*.py; do python "$t"; done`. The planet test is skipped
until the ephemeris has been downloaded.

## Security and privacy

- **Run it on your own machine.** McSim and Yamcs have no sign-in; a callsign is only a name. Both listen on `localhost`
  by default. With `--tc-bind 0.0.0.0` the simulator also accepts command packets (UDP 10025) from your network.
  Never expose the Yamcs web interface to the internet: anyone could send commands there.
- **Your location** is kept only in the server's memory while it is needed. Other visitors see a circle of 25 km instead
  of the exact station, and it is deleted when you hand over control. The server log leaves coordinates out.
- **Control log:** callsign, satellite and times of the last take-overs are stored for 24 hours.
- **External services:** your browser loads maps from [OpenStreetMap](https://www.openstreetmap.org/) (and
  [CesiumJS](https://github.com/CesiumGS/cesium) from [jsDelivr](https://www.jsdelivr.com/) if `setup.sh` was not run),
  sends place searches to [Nominatim](https://nominatim.org/), and sends your coordinates to
  [Open-Meteo](https://open-meteo.com/) for weather and elevation. The server loads orbits from
  [CelesTrak](https://celestrak.org/). If you switch on nearby buildings, it queries
  [Overture Maps](https://overturemaps.org/) or [Overpass](https://wiki.openstreetmap.org/wiki/Overpass_API) for your
  area and keeps the result on its disk for 30 days, in a file named after the coordinates (rounded to about 100 m).

## Known limitations

Simplified physics, no user accounts, one simulated satellite at a time.

## Credits

Developed by faafcode with AI assistance from Claude (Anthropic). Built on Skyfield, CelesTrak,
[CesiumJS](https://cesium.com/platform/cesiumjs/) (Apache-2.0), Yamcs (AGPL-3.0, separate container),
[OpenStreetMap](https://www.openstreetmap.org/copyright) (map tiles, Nominatim place search, Overpass),
[Overture Maps](https://docs.overturemaps.org/attribution/) buildings (ODbL), [Open-Meteo](https://open-meteo.com/)
weather, air quality and elevation (Copernicus DEM, CAMS), the JPL planetary ephemeris
[DE421](https://ssd.jpl.nasa.gov/planets/eph_export.html) (downloaded once, 17 MB) and the VT323 font (SIL OFL 1.1).

The green control room look is heavily inspired by the retro terminals of the *Fallout* games, simply because
I love that design. McSim is an independent, unofficial project, not affiliated with or endorsed by Bethesda, ZeniMax
or any other company or organization.

## License

No license yet: all rights reserved by the author.
