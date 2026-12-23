"""Planet directions (flyby/sky.py). Needs data/de421.bsp; skipped without it (no download in the tests).
Usage: python tests/test_sky.py
"""
import math
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from flyby import sky  # noqa: E402
from flyby.tle import DATA_DIR  # noqa: E402

HAVE_EPH = (DATA_DIR / sky.EPHEMERIS).exists()


@unittest.skipUnless(HAVE_EPH, "data/de421.bsp missing")
class PlanetsTest(unittest.TestCase):
    def test_seven_unit_vectors(self):
        d = sky.planets(1797548400)          # 2026-12-17 23:00 UTC
        self.assertEqual([p["name"] for p in d["planets"]],
                         ["Mercury", "Venus", "Mars", "Jupiter", "Saturn", "Uranus", "Neptune"])
        for p in d["planets"]:
            self.assertAlmostEqual(math.hypot(*p["dir"]), 1, places=5)

    def test_planets_near_ecliptic(self):
        # All planets stay within ~8° of the ecliptic (obliquity 23.44°): check the ecliptic latitude
        eps = math.radians(23.4393)
        n = (0, -math.sin(eps), math.cos(eps))           # ecliptic pole in ICRF
        for p in sky.planets(1797548400)["planets"]:
            lat = math.degrees(math.asin(sum(a * b for a, b in zip(p["dir"], n))))
            self.assertLess(abs(lat), 8, p["name"])


if __name__ == "__main__":
    unittest.main()
