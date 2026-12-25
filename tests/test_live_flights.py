"""Unit tests for VCES VA operations plugin."""

from __future__ import annotations

import asyncio
import json
import sys
import types
import unittest
from datetime import datetime, timezone
from pathlib import Path

import jinja2
import yaml

PLUGIN_DIR = Path(__file__).resolve().parent.parent
if str(PLUGIN_DIR.parent) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR.parent))

# Provide minimal aiohttp stub when running tests outside an AstrBot environment.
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
client_mod = __import__(f"{PKG_NAME}.client", fromlist=["*"])
live_mod = __import__(f"{PKG_NAME}.features.live_flights", fromlist=["*"])


SAMPLE_ACARS_ITEM = {
    "id": "xemX3N2ewaYz1jLN",
    "flight_number": "1",
    "dpt_airport_id": "ZSPD",
    "arr_airport_id": "EDDF",
    "alt_airport_id": "EDDM",
    "distance": {"nmi": 384.78},
    "planned_distance": {"nmi": 5774.1},
    "flight_time": 63,
    "status": "ENR",
    "status_text": "Enroute",
    "ident": "MU1",
    "aircraft": {"icao": "B773", "registration": "B-7349"},
    "airline": {"icao": "CES", "iata": "MU", "name": "China Eastern Airlines"},
    "dpt_airport": {"icao": "ZSPD", "location": "Shanghai", "name": "Shanghai Pudong"},
    "arr_airport": {"icao": "EDDF", "location": "Frankfurt-am-Main", "name": "Frankfurt"},
    "position": {
        "distance": {"nmi": 385},
        "heading": 325,
        "altitude": 29999.28,
        "vs": -14.03,
        "gs": 445,
        "transponder": 1234,
    },
    "user": {"ident": "CEC00001", "name": "Derrick W"},
    "fields": {"Simulator": "Microsoft Flight Simulator 2024", "Aircraft ICAO": "B77W"},
}


class LiveFlightsTestCase(unittest.TestCase):
    def test_metadata_and_config_schema_are_valid(self) -> None:
        meta = yaml.safe_load((PLUGIN_DIR / "metadata.yaml").read_text(encoding="utf-8"))
        for key in ("name", "author", "version", "desc"):
            self.assertIsInstance(meta.get(key), str)
            self.assertTrue(meta[key].strip())

        schema = json.loads((PLUGIN_DIR / "_conf_schema.json").read_text(encoding="utf-8"))
        self.assertEqual(schema["base_url"]["default"], "https://sys.vmscesva.com")
        self.assertEqual(schema["request_timeout"]["type"], "int")
        self.assertTrue(schema["api_key"]["secret"])
        self.assertEqual(schema["t2i_endpoint"]["default"], "")

    def test_normalize_base_url_validation(self) -> None:
        self.assertEqual(
            client_mod.normalize_base_url("https://sys.vmscesva.com/"),
            "https://sys.vmscesva.com",
        )
        with self.assertRaises(ValueError):
            client_mod.normalize_base_url("ftp://sys.vmscesva.com")
        with self.assertRaises(ValueError):
            client_mod.normalize_base_url("not-a-url")

    def test_parse_sample_flight(self) -> None:
        flights = live_mod.parse_live_flights([SAMPLE_ACARS_ITEM])
        self.assertEqual(len(flights), 1)
        f = flights[0]
        self.assertEqual(f["ident"], "MU1")
        self.assertEqual(f["secondary_callsign"], "CES1")
        self.assertEqual(f["dpt_icao"], "ZSPD")
        self.assertEqual(f["arr_icao"], "EDDF")
        self.assertEqual(f["alt_icao"], "EDDM")
        self.assertEqual(f["crew"], "CEC00001 · Derrick W")
        self.assertEqual(f["aircraft"], "B773 · B-7349")
        self.assertEqual(f["altitude"], "29,999 ft")
        self.assertEqual(f["gs"], "445 kt")
        self.assertEqual(f["heading"], "325°")
        self.assertEqual(f["flight_time"], "1h 03m")
        self.assertEqual(f["distance"], "385 / 5,774 NM")
        self.assertEqual(f["progress_pct"], 7)
        self.assertEqual(f["status_label"], "巡航中")
        self.assertEqual(f["status_tone"], "airborne")
        self.assertTrue(f["is_airborne"])
        self.assertEqual(f["meta"], "MSFS 2024 · XPDR 1234")

    def test_parse_sparse_and_sorting_edge_cases(self) -> None:
        sparse_ground = {
            "flight_number": "5101",
            "airline": {"icao": "CES"},
            "dpt_airport_id": "ZSSS",
            "arr_airport_id": "ZBAA",
            "status": "BST",
            "position": None,
            "aircraft": None,
            "user": None,
            "distance": 120,
            "planned_distance": 100,
        }
        climbing_airborne = {
            "ident": "MU5102",
            "status": "ICL",
            "position": {"altitude": 12450, "vs": 2150, "gs": 310, "heading": 5, "transponder": 72},
            "user": {"name": "<script>alert(1)</script> & Co"},
        }
        flights = live_mod.parse_live_flights([sparse_ground, climbing_airborne])
        # Airborne flights must sort before ground flights.
        self.assertEqual(flights[0]["ident"], "MU5102")
        self.assertEqual(flights[0]["heading"], "005°")
        self.assertEqual(flights[0]["vs"], "↑ 2,150 fpm")
        self.assertEqual(flights[0]["meta"], "XPDR 0072")

        self.assertEqual(flights[1]["ident"], "CES5101")
        self.assertEqual(flights[1]["progress_pct"], 100)
        self.assertEqual(flights[1]["crew"], "未知机组")
        self.assertEqual(flights[1]["altitude"], "--")

    def test_template_renders_safely_with_and_without_autoescape(self) -> None:
        xss_item = dict(SAMPLE_ACARS_ITEM)
        xss_item["user"] = {"ident": "CES009", "name": "<b>Pilot & Crew</b>"}
        flights = live_mod.parse_live_flights([xss_item])
        ctx = live_mod.build_live_flights_context(
            flights,
            "https://sys.vmscesva.com/livemap",
            now_utc=datetime(2026, 12, 24, 3, 45, tzinfo=timezone.utc),
        )
        tmpl_str = live_mod.load_live_flights_template()

        for autoescape in (False, True):
            env = jinja2.Environment(autoescape=autoescape)
            html = env.from_string(tmpl_str).render(**ctx)
            self.assertIn("MU1", html)
            self.assertIn("2026-12-24 03:45 UTC", html)
            self.assertIn("11:45 BJT", html)
            self.assertNotIn("<b>Pilot", html)
            self.assertIn("&lt;b&gt;Pilot &amp; Crew&lt;/b&gt;", html)
            self.assertNotIn("&amp;amp;", html)
            self.assertIn("data:image/png;base64,", html)
            self.assertIn('content="width=800, height=100"', html)
            self.assertNotIn("VIRTUAL CHINA EASTERN GROUP", html)
            self.assertNotIn("AstrBot VA Dispatch Plugin", html)
        self.assertEqual(live_mod.RENDER_OPTIONS["viewport_width"], 800)
        self.assertEqual(live_mod.RENDER_OPTIONS["viewport_height"], 100)
        self.assertTrue(live_mod.RENDER_OPTIONS["full_page"])
        self.assertNotIn("device_scale_factor_level", live_mod.RENDER_OPTIONS)

    def test_empty_state_template_and_text_fallback(self) -> None:
        ctx = live_mod.build_live_flights_context(
            [],
            "https://sys.vmscesva.com/livemap",
            now_utc=datetime(2026, 12, 24, 3, 45, tzinfo=timezone.utc),
        )
        html = jinja2.Template(live_mod.load_live_flights_template()).render(**ctx)
        self.assertIn("当前暂无在线飞行机组", html)
        text = live_mod.format_live_flights_text(ctx)
        self.assertIn("共 0 架次", text)
        self.assertIn("当前暂无在线飞行机组", text)

    def test_main_plugin_flow_with_mocked_astrbot(self) -> None:
        # Install lightweight astrbot stubs only for this test to verify main.py wiring.
        saved = {k: sys.modules.get(k) for k in (
            "astrbot", "astrbot.api", "astrbot.api.event", "astrbot.api.star", f"{PKG_NAME}.main"
        )}
        try:
            astrbot_mod = types.ModuleType("astrbot")
            api_mod = types.ModuleType("astrbot.api")
            event_mod = types.ModuleType("astrbot.api.event")
            star_mod = types.ModuleType("astrbot.api.star")

            class _Logger:
                def warning(self, *a, **kw): pass
                def exception(self, *a, **kw): pass

            registered_commands: list[str] = []

            class _Filter:
                @staticmethod
                def command(name, *a, **kw):
                    registered_commands.append(name)
                    return lambda fn: fn

            render_calls: list[dict] = []

            class _HtmlRenderer:
                async def render_custom_template(
                    self, tmpl, data, return_url=True, options=None, endpoint=None
                ):
                    render_calls.append(
                        {"via": "custom_endpoint", "return_url": return_url, "endpoint": endpoint}
                    )
                    return "/tmp/local_t2i.jpg"

            class _Context:
                html_renderer = _HtmlRenderer()

            class _Star:
                def __init__(self, context):
                    self.context = context

                async def html_render(self, tmpl, data, return_url=True, options=None):
                    render_calls.append({"via": "html_render", "return_url": return_url})
                    return "/tmp/astrbot_rendered.jpg"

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
            self.assertIn("valive", registered_commands)
            plugin = main_mod.VcesOpsPlugin(
                context=_Context(),
                config={"base_url": "bad-url", "request_timeout": "invalid", "t2i_endpoint": "bad"},
            )
            self.assertEqual(plugin.client.base_url, client_mod.DEFAULT_BASE_URL)
            self.assertEqual(plugin.client.timeout, 15)
            self.assertEqual(plugin.t2i_endpoint, "")

            async def fake_live():
                return [SAMPLE_ACARS_ITEM]

            plugin.client.get_live_flights = fake_live

            class _Event:
                def plain_result(self, text: str):
                    return ("plain", text)

                def image_result(self, url: str):
                    return ("image", url)

            async def collect(target=plugin):
                return [item async for item in target.valive(_Event())]

            # 1) Default path uses return_url=False so local t2i works on all platforms
            res = asyncio.run(collect())
            self.assertEqual(res, [("image", "/tmp/astrbot_rendered.jpg")])
            self.assertEqual(render_calls[-1], {"via": "html_render", "return_url": False})

            # 2) Explicit local t2i_endpoint (e.g. astrbot_plugin_t2i_service)
            local_plugin = main_mod.VcesOpsPlugin(
                context=_Context(),
                config={"t2i_endpoint": "http://127.0.0.1:8999/text2img/"},
            )
            local_plugin.client.get_live_flights = fake_live
            res_local = asyncio.run(collect(local_plugin))
            self.assertEqual(res_local, [("image", "/tmp/local_t2i.jpg")])
            self.assertEqual(
                render_calls[-1],
                {
                    "via": "custom_endpoint",
                    "return_url": False,
                    "endpoint": "http://127.0.0.1:8999/text2img",
                },
            )
            asyncio.run(local_plugin.terminate())

            # 3) Image render fails -> graceful plain-text fallback
            async def broken_render(*a, **kw):
                raise RuntimeError("t2i offline")

            plugin.html_render = broken_render
            res_fb = asyncio.run(collect())
            self.assertEqual(res_fb[0][0], "plain")
            self.assertIn("MU1 (CES1)", res_fb[0][1])

            # 4) API failure -> clean error reply
            async def broken_api():
                raise client_mod.PhpVmsApiError("HTTP 503")

            plugin.client.get_live_flights = broken_api
            res_err = asyncio.run(collect())
            self.assertEqual(res_err[0][0], "plain")
            self.assertIn("HTTP 503", res_err[0][1])

            asyncio.run(plugin.terminate())
        finally:
            for k, v in saved.items():
                if v is None:
                    sys.modules.pop(k, None)
                else:
                    sys.modules[k] = v


if __name__ == "__main__":
    unittest.main()
