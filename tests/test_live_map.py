"""Unit tests for the /flinfo live aircraft map feature."""

from __future__ import annotations

import asyncio
import sys
import types
import unittest
from datetime import datetime, timezone
from pathlib import Path

import jinja2

PLUGIN_DIR = Path(__file__).resolve().parent.parent
if str(PLUGIN_DIR.parent) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR.parent))

if "aiohttp" not in sys.modules:
    aiohttp_stub = types.ModuleType("aiohttp")

    class _ClientError(Exception):
        pass

    class _ClientTimeout:
        def __init__(self, total: int = 15) -> None:
            self.total = total

    class _ClientSession:
        closed = False

        def __init__(self, **kwargs) -> None:
            self.kwargs = kwargs

        async def close(self) -> None:
            self.closed = True

    aiohttp_stub.ClientError = _ClientError
    aiohttp_stub.ClientTimeout = _ClientTimeout
    aiohttp_stub.ClientSession = _ClientSession
    sys.modules["aiohttp"] = aiohttp_stub

PKG_NAME = PLUGIN_DIR.name
live_mod = __import__(f"{PKG_NAME}.features.live_flights", fromlist=["*"])
map_mod = __import__(f"{PKG_NAME}.features.live_map", fromlist=["*"])


SAMPLE_FLIGHT_CSH = {
    "id": "k85k89orZq2lRGRZ",
    "flight_number": "8102",
    "dpt_airport_id": "ZBAD",
    "arr_airport_id": "ZSAM",
    "distance": {"nmi": 370},
    "planned_distance": {"nmi": 902.23},
    "flight_time": 61,
    "status": "ENR",
    "ident": "FM8102",
    "aircraft": {"icao": "B738", "registration": "B-5432"},
    "airline": {"icao": "CSH", "iata": "FM", "name": "Shanghai Airlines"},
    "dpt_airport": {
        "icao": "ZBAD",
        "name": "Beijing Daxing International Airport",
        "location": "Beijing",
        "lat": 39.5098,
        "lon": 116.4105,
    },
    "arr_airport": {
        "icao": "ZSAM",
        "name": "Xiamen Gaoqi International Airport",
        "location": "Xiamen",
        "lat": 24.5440,
        "lon": 118.1277,
    },
    "position": {
        "lat": 33.64497,
        "lon": 117.22061,
        "distance": {"nmi": 370},
        "heading": 194,
        "altitude": 31108.96,
        "gs": 463,
    },
    "user": {"ident": "CSH0012", "name": "Pilot <A&B>"},
}

SAMPLE_FLIGHT_CK = {
    "id": "ej8r1Pp5BGwYpQvZ",
    "flight_number": "2345",
    "dpt_airport_id": "ZSAM",
    "arr_airport_id": "ZSQD",
    "distance": {"nmi": 90},
    "planned_distance": {"nmi": 760},
    "flight_time": 20,
    "status": "ICL",
    "ident": "CK2345",
    "aircraft": {"icao": "B77L", "registration": "B-2076"},
    "airline": {"icao": "CKK", "iata": "CK", "name": "China Cargo Airlines"},
    "dpt_airport": {"icao": "ZSAM", "name": "Xiamen Gaoqi", "lat": 24.544, "lon": 118.128},
    "arr_airport": {"icao": "ZSQD", "name": "Qingdao Jiaodong", "lat": 36.366, "lon": 120.095},
    "position": {
        "lat": 24.60959,
        "lon": 118.53825,
        "distance": {"nmi": 90},
        "heading": 91,
        "altitude": 14500,
        "gs": 320,
    },
    "user": {"ident": "CES0088", "name": "Cargo Crew"},
}


class LiveMapTestCase(unittest.TestCase):
    def test_mercator_and_tile_grid_math(self) -> None:
        # Null Island (0, 0) sits exactly in the center of the Web Mercator world.
        wx, wy = map_mod.latlon_to_world_px(0.0, 0.0, zoom=2)
        self.assertAlmostEqual(wx, 512.0, places=3)
        self.assertAlmostEqual(wy, 512.0, places=3)

        zoom, ox, oy = map_mod.compute_viewport([(39.51, 116.41), (24.54, 118.13)])
        self.assertGreaterEqual(zoom, 4)
        self.assertLessEqual(zoom, 7)

        specs = map_mod.collect_tile_specs(zoom, ox, oy)
        self.assertGreaterEqual(len(specs), 4)
        for s in specs:
            self.assertIn(f"/{s['z']}/{s['y']}/{s['x']}", s["url"])
            self.assertGreaterEqual(s["y"], 0)
            self.assertLess(s["y"], 2**zoom)

    def test_simplify_track_preserves_endpoints(self) -> None:
        dense = [(30.0 + i * 0.01, 115.0 + i * 0.01) for i in range(1000)]
        out = map_mod.simplify_track(dense, max_points=50)
        self.assertEqual(len(out), 50)
        self.assertEqual(out[0], dense[0])
        self.assertEqual(out[-1], dense[-1])

    def test_filter_flights_matches_iata_and_icao_callsign(self) -> None:
        flights = live_mod.parse_live_flights([SAMPLE_FLIGHT_CSH, SAMPLE_FLIGHT_CK])
        # Exact matches on ICAO callsign, IATA callsign, flight number, crew ID, and registration.
        self.assertEqual(len(map_mod.filter_flights_by_query(flights, "CSH8102")), 1)
        self.assertEqual(len(map_mod.filter_flights_by_query(flights, "fm8102")), 1)
        self.assertEqual(len(map_mod.filter_flights_by_query(flights, "8102")), 1)
        self.assertEqual(len(map_mod.filter_flights_by_query(flights, "CSH0012")), 1)
        self.assertEqual(len(map_mod.filter_flights_by_query(flights, "B-2076")), 1)
        self.assertEqual(len(map_mod.filter_flights_by_query(flights, "b2076")), 1)
        # Fuzzy substrings, airport codes, and empty queries must NOT match.
        self.assertEqual(len(map_mod.filter_flights_by_query(flights, "CSH")), 0)
        self.assertEqual(len(map_mod.filter_flights_by_query(flights, "FM81")), 0)
        self.assertEqual(len(map_mod.filter_flights_by_query(flights, "ZBAD")), 0)
        self.assertEqual(len(map_mod.filter_flights_by_query(flights, "")), 0)
        self.assertEqual(len(map_mod.filter_flights_by_query(flights, "NOPE999")), 0)

    def test_template_renders_focused_multi_and_empty_safely(self) -> None:
        flights = live_mod.parse_live_flights([SAMPLE_FLIGHT_CSH, SAMPLE_FLIGHT_CK])
        tracks = {
            "k85k89orZq2lRGRZ": [(39.5095, 116.4151), (36.5, 116.8), (33.645, 117.221)],
            "ej8r1Pp5BGwYpQvZ": [(24.544, 118.128), (24.610, 118.538)],
        }
        tmpl_str = map_mod.load_live_map_template()
        ts = datetime(2026, 12, 25, 14, 20, tzinfo=timezone.utc)

        # 1) Focused single flight (also checks HTML escaping in pilot name)
        csh_flight = map_mod.filter_flights_by_query(flights, "CSH8102")[0]
        ctx_one = map_mod.build_live_map_context(
            [csh_flight], tracks, {}, query="CSH8102", total_online=2, now_utc=ts
        )
        for autoescape in (False, True):
            html = jinja2.Environment(autoescape=autoescape).from_string(tmpl_str).render(**ctx_one)
            self.assertIn("CSH8102", html)
            self.assertIn("Beijing Daxing International Airport (ZBAD)", html)
            self.assertIn("rotate(194.0)", html)
            self.assertIn('stroke="#d7001c"', html)
            self.assertIn("Pilot &lt;A&amp;B&gt;", html)
            self.assertNotIn("&amp;amp;", html)

        # 2) Multi-flight overview
        ctx_all = map_mod.build_live_map_context(flights, tracks, {}, now_utc=ts)
        html_all = jinja2.Template(tmpl_str).render(**ctx_all)
        self.assertIn("CSH8102", html_all)
        self.assertIn("CKK2345", html_all)
        self.assertIn("/flinfo", html_all)

        # 3) Empty state
        ctx_empty = map_mod.build_live_map_context([], {}, {}, now_utc=ts)
        html_empty = jinja2.Template(tmpl_str).render(**ctx_empty)
        self.assertIn("当前暂无在线飞行机组", html_empty)
        self.assertIn("当前暂无在线飞行机组", map_mod.format_live_map_text(ctx_empty))

    def test_flinfo_command_wiring_and_unmatched_query(self) -> None:
        saved = {
            k: sys.modules.get(k)
            for k in (
                "astrbot",
                "astrbot.api",
                "astrbot.api.event",
                "astrbot.api.star",
                f"{PKG_NAME}.main",
            )
        }
        try:
            astrbot_mod = types.ModuleType("astrbot")
            api_mod = types.ModuleType("astrbot.api")
            event_mod = types.ModuleType("astrbot.api.event")
            star_mod = types.ModuleType("astrbot.api.star")

            registered: list[str] = []

            class _Logger:
                def info(self, *a, **kw): pass
                def warning(self, *a, **kw): pass
                def exception(self, *a, **kw): pass

            class _Filter:
                @staticmethod
                def command(name, *a, **kw):
                    registered.append(name)
                    return lambda fn: fn

            class _Star:
                def __init__(self, context):
                    self.context = context

                async def html_render(self, tmpl, data, return_url=True, options=None):
                    return "/tmp/flinfo.jpg"

            api_mod.AstrBotConfig = dict
            api_mod.logger = _Logger()
            event_mod.AstrMessageEvent = object
            event_mod.filter = _Filter
            star_mod.Context = object
            star_mod.Star = _Star

            sys.modules["astrbot"] = astrbot_mod
            sys.modules["astrbot.api"] = api_mod
            sys.modules["astrbot.api.event"] = event_mod
            sys.modules["astrbot.api.star"] = star_mod
            sys.modules.pop(f"{PKG_NAME}.main", None)

            main_mod = __import__(f"{PKG_NAME}.main", fromlist=["VcesOpsPlugin"])
            self.assertIn("flinfo", registered)
            plugin = main_mod.VcesOpsPlugin(context=object(), config={})
            map_mod._TILE_CACHE.clear()

            async def fake_live():
                return [SAMPLE_FLIGHT_CSH]

            async def fake_track(_pid):
                return [(39.51, 116.41), (33.64, 117.22)]

            tile_fetch_count = 0

            async def fake_bytes(_url, timeout=4):
                nonlocal tile_fetch_count
                tile_fetch_count += 1
                from PIL import Image
                import io as _io

                buf = _io.BytesIO()
                Image.new("RGB", (256, 256), (200, 220, 240)).save(buf, format="JPEG")
                return buf.getvalue()

            plugin.client.get_live_flights = fake_live
            plugin.client.get_pirep_track = fake_track
            plugin.client.fetch_bytes = fake_bytes

            class _Event:
                def plain_result(self, text: str):
                    return ("plain", text)

                def image_result(self, path: str):
                    return ("image", path)

            async def run_cmd(q: str = ""):
                return [item async for item in plugin.flinfo(_Event(), query=q)]

            res_empty = asyncio.run(run_cmd(""))
            self.assertEqual(res_empty, [("plain", "请输入航班号")])

            res_blank = asyncio.run(run_cmd("   "))
            self.assertEqual(res_blank, [("plain", "请输入航班号")])

            res_ok = asyncio.run(run_cmd("CSH8102"))
            self.assertEqual(res_ok, [("image", "/tmp/flinfo.jpg")])
            first_fetches = tile_fetch_count
            self.assertGreater(first_fetches, 0)

            # Second call over same viewport must hit the in-memory LRU tile cache (0 new tile fetches).
            res_cached = asyncio.run(run_cmd("CSH8102"))
            self.assertEqual(res_cached, [("image", "/tmp/flinfo.jpg")])
            self.assertEqual(tile_fetch_count, first_fetches)

            res_miss = asyncio.run(run_cmd("NONEXISTENT"))
            self.assertEqual(res_miss[0][0], "plain")
            self.assertIn("CSH8102", res_miss[0][1])

            asyncio.run(plugin.terminate())
        finally:
            for k, v in saved.items():
                if v is None:
                    sys.modules.pop(k, None)
                else:
                    sys.modules[k] = v


if __name__ == "__main__":
    unittest.main()
