"""Live VA flight crew feature backed by phpVMS v7 /api/acars."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any

from ..client import PhpVmsClient

BEIJING_TZ = timezone(timedelta(hours=8))
TEMPLATE_DIR = Path(__file__).resolve().parent.parent / "templates"
TEMPLATE_PATH = TEMPLATE_DIR / "live_flights.html"
LOGO_PATH = TEMPLATE_DIR / "logo.png"
# Match AstrBot's 800px default width and use small viewport_height + full_page=True to avoid
# trailing whitespace. Omit device_scale_factor_level so local astrbot_plugin_t2i_service can
# apply its own configured device_scale_factor (default 2.0x) and output format settings.
RENDER_OPTIONS: dict[str, Any] = {
    "type": "jpeg",
    "quality": 95,
    "full_page": True,
    "viewport_width": 800,
    "viewport_height": 100,
}

# Status definitions mirrored from https://sys.vmscesva.com/livemap.
# Tuple format: (chinese_label, badge_tone, is_airborne)
STATUS_META: dict[str, tuple[str, str, bool]] = {
    "INI": ("初始化", "ground", False),
    "SCH": ("已计划", "ground", False),
    "BST": ("登机中", "ground", False),
    "RDT": ("准备开车", "ground", False),
    "PBT": ("推出/拖行", "ground", False),
    "OFB": ("撤轮挡", "ground", False),
    "DIR": ("等待除冰", "ground", False),
    "DIC": ("除冰中", "ground", False),
    "GRT": ("地面滑回", "alert", False),
    "TXI": ("滑行中", "ground", False),
    "TOF": ("起飞", "airborne", True),
    "ICL": ("初始爬升", "airborne", True),
    "TKO": ("巡航中", "airborne", True),
    "ENR": ("巡航中", "airborne", True),
    "DV": ("备降", "alert", True),
    "TEN": ("进近中", "approach", True),
    "APR": ("进近中", "approach", True),
    "FIN": ("五边进近", "approach", True),
    "LDG": ("着陆中", "approach", True),
    "LAN": ("已着陆", "approach", False),
    "ONB": ("已到位", "approach", False),
    "ARR": ("已到位", "approach", False),
    "DX": ("已取消", "alert", False),
    "EMG": ("紧急下降", "alert", True),
    "PSD": ("已暂停", "ground", False),
}


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _to_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _extract_nmi(value: Any) -> float | None:
    if isinstance(value, dict):
        return _to_float(value.get("nmi"))
    return _to_float(value)


def _format_duration(minutes: Any) -> str:
    mins = _to_float(minutes)
    if mins is None or mins < 0:
        return "--"
    total = int(round(mins))
    hours, rem = divmod(total, 60)
    return f"{hours}h {rem:02d}m"


def _shorten_sim(raw: Any) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    lower = text.lower()
    if "2024" in lower:
        return "MSFS 2024"
    if "microsoft flight simulator" in lower or "msfs" in lower:
        return "MSFS 2020"
    if "x-plane 12" in lower:
        return "X-Plane 12"
    if "x-plane 11" in lower:
        return "X-Plane 11"
    if "prepar3d" in lower or "p3d" in lower:
        return "P3D"
    return text[:22]


def _format_vs(vs_val: Any) -> str:
    vs = _to_float(vs_val)
    if vs is None or abs(vs) < 100:
        return ""
    arrow = "↑" if vs > 0 else "↓"
    return f"{arrow} {round(abs(vs)):,} fpm"


def parse_live_flights(raw_items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Normalize raw phpVMS v7 /api/acars records into display-ready dicts."""
    flights: list[dict[str, Any]] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue

        airline = _as_dict(item.get("airline"))
        aircraft = _as_dict(item.get("aircraft"))
        dpt = _as_dict(item.get("dpt_airport"))
        arr = _as_dict(item.get("arr_airport"))
        pos = _as_dict(item.get("position"))
        user = _as_dict(item.get("user"))
        fields = _as_dict(item.get("fields"))

        airline_icao = str(airline.get("icao") or "").strip().upper()
        airline_iata = str(airline.get("iata") or "").strip().upper()
        flight_number = str(item.get("flight_number") or "").strip()
        icao_callsign = (
            f"{airline_icao}{flight_number}" if airline_icao and flight_number else ""
        )
        ident = str(item.get("ident") or "").strip().upper()
        if not ident:
            ident = (
                icao_callsign
                or (f"{airline_iata}{flight_number}" if airline_iata and flight_number else "")
                or "N/A"
            )
        secondary_callsign = (
            icao_callsign if (icao_callsign and icao_callsign != ident) else ""
        )

        status_code = str(item.get("status") or pos.get("status") or "").strip().upper()
        default_status_text = str(item.get("status_text") or status_code or "未知").strip()
        status_label, status_tone, is_airborne = STATUS_META.get(
            status_code, (default_status_text, "ground", False)
        )

        dpt_icao = str(dpt.get("icao") or item.get("dpt_airport_id") or "----").strip().upper()
        arr_icao = str(arr.get("icao") or item.get("arr_airport_id") or "----").strip().upper()
        alt_icao = str(item.get("alt_airport_id") or "").strip().upper()

        dpt_name = str(dpt.get("location") or dpt.get("name") or "").strip()
        arr_name = str(arr.get("location") or arr.get("name") or "").strip()
        dpt_full_name = str(dpt.get("name") or dpt_name or dpt_icao).strip()
        arr_full_name = str(arr.get("name") or arr_name or arr_icao).strip()

        flown_nmi = _extract_nmi(pos.get("distance"))
        if flown_nmi is None:
            flown_nmi = _extract_nmi(item.get("distance"))
        planned_nmi = _extract_nmi(item.get("planned_distance"))

        if planned_nmi is not None and planned_nmi > 0 and flown_nmi is not None:
            progress_pct = max(0, min(100, int(round(flown_nmi / planned_nmi * 100))))
            distance_text = f"{round(flown_nmi):,} / {round(planned_nmi):,} NM"
        elif flown_nmi is not None:
            progress_pct = 0
            distance_text = f"{round(flown_nmi):,} NM"
        elif planned_nmi is not None and planned_nmi > 0:
            progress_pct = 0
            distance_text = f"0 / {round(planned_nmi):,} NM"
        else:
            progress_pct = 0
            distance_text = "--"

        alt_val = _to_float(pos.get("altitude"))
        if alt_val is None:
            alt_val = _to_float(pos.get("altitude_msl"))
        altitude_text = f"{round(alt_val):,} ft" if alt_val is not None else "--"

        gs_val = _to_float(pos.get("gs"))
        gs_text = f"{round(gs_val)} kt" if gs_val is not None else "--"

        hdg_val = _to_float(pos.get("heading"))
        heading_text = f"{round(hdg_val) % 360:03d}°" if hdg_val is not None else "--"

        pilot_ident = str(user.get("ident") or "").strip()
        pilot_name = str(user.get("name") or user.get("name_private") or "").strip()
        if pilot_ident and pilot_name:
            crew_text = f"{pilot_ident} · {pilot_name}"
        else:
            crew_text = pilot_ident or pilot_name or "未知机组"
        crew_primary = pilot_name or pilot_ident or "未知机组"
        crew_sub = pilot_ident if (pilot_name and pilot_ident) else ""

        aircraft_icao = str(
            aircraft.get("icao") or fields.get("Aircraft ICAO") or ""
        ).strip().upper()
        aircraft_reg = str(
            aircraft.get("registration") or aircraft.get("name") or ""
        ).strip().upper()
        if aircraft_icao and aircraft_reg:
            aircraft_text = f"{aircraft_icao} · {aircraft_reg}"
        else:
            aircraft_text = aircraft_reg or aircraft_icao or "--"

        xpdr_raw = pos.get("transponder")
        xpdr_text = ""
        if xpdr_raw is not None and str(xpdr_raw).strip():
            xpdr_digits = str(xpdr_raw).strip()
            xpdr_text = xpdr_digits.zfill(4) if xpdr_digits.isdigit() else xpdr_digits

        sim_text = _shorten_sim(fields.get("Simulator"))
        xpdr_label = f"XPDR {xpdr_text}" if xpdr_text else ""
        meta_parts = [p for p in (sim_text, xpdr_label) if p]
        meta_primary = sim_text or xpdr_label or "--"
        meta_sub = xpdr_label if (sim_text and xpdr_label) else ""

        flights.append(
            {
                "pirep_id": str(item.get("id") or "").strip(),
                "flight_number": flight_number.upper(),
                "ident": ident,
                "secondary_callsign": secondary_callsign,
                "airline_name": str(airline.get("name") or "").strip(),
                "dpt_icao": dpt_icao,
                "dpt_name": dpt_name,
                "dpt_full_name": dpt_full_name,
                "dpt_lat": _to_float(dpt.get("lat")),
                "dpt_lon": _to_float(dpt.get("lon")),
                "arr_icao": arr_icao,
                "arr_name": arr_name,
                "arr_full_name": arr_full_name,
                "arr_lat": _to_float(arr.get("lat")),
                "arr_lon": _to_float(arr.get("lon")),
                "alt_icao": alt_icao,
                "pilot_ident": pilot_ident,
                "crew": crew_text,
                "crew_primary": crew_primary,
                "crew_sub": crew_sub,
                "aircraft": aircraft_text,
                "aircraft_reg": aircraft_reg,
                "altitude": altitude_text,
                "vs": _format_vs(pos.get("vs")),
                "gs": gs_text,
                "heading": heading_text,
                "heading_deg": (hdg_val % 360.0) if hdg_val is not None else 0.0,
                "lat": _to_float(pos.get("lat")),
                "lon": _to_float(pos.get("lon")),
                "flight_time": _format_duration(item.get("flight_time")),
                "distance": distance_text,
                "progress_pct": progress_pct,
                "status_code": status_code or "--",
                "status_label": status_label,
                "status_tone": status_tone,
                "is_airborne": is_airborne,
                "meta": " · ".join(meta_parts) if meta_parts else "--",
                "meta_primary": meta_primary,
                "meta_sub": meta_sub,
            }
        )

    flights.sort(key=lambda f: (not f["is_airborne"], f["ident"]))
    return flights


def build_live_flights_context(
    flights: list[dict[str, Any]],
    livemap_url: str,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Assemble the Jinja2 template context for the live flights board."""
    ts = now_utc.astimezone(timezone.utc) if now_utc else datetime.now(timezone.utc)
    ts_bjt = ts.astimezone(BEIJING_TZ)

    airborne_count = sum(1 for f in flights if f["is_airborne"])
    ground_count = len(flights) - airborne_count
    airports = {
        code
        for f in flights
        for code in (f["dpt_icao"], f["arr_icao"])
        if code and code != "----"
    }

    return {
        "flights": flights,
        "total_count": len(flights),
        "airborne_count": airborne_count,
        "ground_count": ground_count,
        "airport_count": len(airports),
        "updated_utc": ts.strftime("%Y-%m-%d %H:%M UTC"),
        "updated_bjt": ts_bjt.strftime("%H:%M BJT"),
        "livemap_url": livemap_url,
        "logo_src": load_logo_data_uri(),
    }


@lru_cache(maxsize=1)
def load_live_flights_template() -> str:
    return TEMPLATE_PATH.read_text(encoding="utf-8")


@lru_cache(maxsize=1)
def load_logo_data_uri() -> str:
    encoded = base64.b64encode(LOGO_PATH.read_bytes()).decode("ascii")
    return f"data:image/png;base64,{encoded}"


def format_live_flights_text(context: dict[str, Any]) -> str:
    """Plain-text dispatch summary used as fallback when image rendering fails."""
    header = (
        f"VCES 实时飞行机组态势（共 {context['total_count']} 架次 | "
        f"{context['updated_utc']} / {context['updated_bjt']}）"
    )
    flights = context["flights"]
    if not flights:
        return f"{header}\n当前暂无在线飞行机组。\n数据源: {context['livemap_url']}"

    lines = [header]
    for f in flights:
        callsign = (
            f"{f['ident']} ({f['secondary_callsign']})"
            if f["secondary_callsign"]
            else f["ident"]
        )
        lines.append(
            f"- {callsign} | {f['dpt_icao']} -> {f['arr_icao']} | "
            f"{f['status_label']}({f['status_code']}) | {f['crew']} | "
            f"{f['aircraft']} | ALT {f['altitude']} | GS {f['gs']} | "
            f"DIST {f['distance']} ({f['progress_pct']}%)"
        )
    lines.append(f"数据源: {context['livemap_url']}")
    return "\n".join(lines)


async def fetch_live_flights_context(client: PhpVmsClient) -> dict[str, Any]:
    """Fetch live VA flights from phpVMS and return Jinja2 render context."""
    raw = await client.get_live_flights()
    flights = parse_live_flights(raw)
    return build_live_flights_context(flights, client.livemap_url)
