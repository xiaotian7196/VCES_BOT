"""Live VA aircraft map feature with Esri tiles and flown ACARS tracks."""

from __future__ import annotations

import asyncio
import base64
import math
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any

from ..client import PhpVmsClient
from .live_flights import (
    BEIJING_TZ,
    TEMPLATE_DIR,
    load_logo_data_uri,
    parse_live_flights,
)

MAP_TEMPLATE_PATH = TEMPLATE_DIR / "live_map.html"
ESRI_TILE_URL = (
    "https://server.arcgisonline.com/ArcGIS/rest/services/"
    "World_Street_Map/MapServer/tile/{z}/{y}/{x}"
)

TILE_SIZE = 256
MAP_WIDTH = 766
MAP_HEIGHT = 436
DEFAULT_CENTER = (33.0, 112.0)
DEFAULT_ZOOM = 5
MAX_MERCATOR_LAT = 85.05112878
# shortcut: cap concurrent track fetches at 12 to keep /flinfo responsive, raise or paginate if VA events regularly exceed 12 simultaneous flights
MAX_CONCURRENT_TRACKS = 12
MAX_TILE_CONCURRENCY = 8


def latlon_to_world_px(lat: float, lon: float, zoom: int) -> tuple[float, float]:
    """Project WGS84 (lat, lon) to Web Mercator world pixel coordinates."""
    scale = TILE_SIZE * (2**zoom)
    clamped_lat = max(-MAX_MERCATOR_LAT, min(MAX_MERCATOR_LAT, float(lat)))
    x = (float(lon) + 180.0) / 360.0 * scale
    lat_rad = math.radians(clamped_lat)
    y = (
        (1.0 - math.log(math.tan(lat_rad) + 1.0 / math.cos(lat_rad)) / math.pi)
        / 2.0
        * scale
    )
    return x, y


def simplify_track(
    points: list[tuple[float, float]], max_points: int = 220
) -> list[tuple[float, float]]:
    """Downsample dense ACARS tracks while preserving endpoints for compact SVG."""
    if len(points) <= max_points:
        return list(points)
    step = (len(points) - 1) / (max_points - 1)
    result = [points[int(round(i * step))] for i in range(max_points - 1)]
    result.append(points[-1])
    return result


def filter_flights_by_query(
    flights: list[dict[str, Any]], query: str
) -> list[dict[str, Any]]:
    """Strictly match flights by flight number, callsign, crew ID, or aircraft registration."""
    needle = (query or "").strip().upper()
    if not needle:
        return []

    matched: list[dict[str, Any]] = []
    for f in flights:
        reg = str(f.get("aircraft_reg") or "").strip().upper()
        keys = {
            str(f.get("ident") or "").strip().upper(),
            str(f.get("secondary_callsign") or "").strip().upper(),
            str(f.get("flight_number") or "").strip().upper(),
            str(f.get("pilot_ident") or "").strip().upper(),
            reg,
        }
        if reg and "-" in reg:
            keys.add(reg.replace("-", ""))
        keys.discard("")
        if needle in keys:
            matched.append(f)
    return matched


def compute_viewport(
    points: list[tuple[float, float]],
    width: int = MAP_WIDTH,
    height: int = MAP_HEIGHT,
    min_zoom: int = 2,
    max_zoom: int = 7,
    padding: int = 56,
) -> tuple[int, float, float]:
    """Return (zoom, origin_x, origin_y) framing all (lat, lon) points inside width x height."""
    if not points:
        cx, cy = latlon_to_world_px(DEFAULT_CENTER[0], DEFAULT_CENTER[1], DEFAULT_ZOOM)
        return DEFAULT_ZOOM, cx - width / 2.0, cy - height / 2.0

    usable_w = max(64, width - padding * 2)
    usable_h = max(64, height - padding * 2)

    chosen_zoom = min_zoom
    for zoom in range(max_zoom, min_zoom - 1, -1):
        projected = [latlon_to_world_px(lat, lon, zoom) for lat, lon in points]
        xs = [p[0] for p in projected]
        ys = [p[1] for p in projected]
        if (max(xs) - min(xs)) <= usable_w and (max(ys) - min(ys)) <= usable_h:
            chosen_zoom = zoom
            break

    projected = [latlon_to_world_px(lat, lon, chosen_zoom) for lat, lon in points]
    xs = [p[0] for p in projected]
    ys = [p[1] for p in projected]
    cx = (min(xs) + max(xs)) / 2.0
    cy = (min(ys) + max(ys)) / 2.0
    return chosen_zoom, cx - width / 2.0, cy - height / 2.0


def collect_tile_specs(
    zoom: int,
    origin_x: float,
    origin_y: float,
    width: int = MAP_WIDTH,
    height: int = MAP_HEIGHT,
) -> list[dict[str, Any]]:
    """Compute Web Mercator tile coordinates and CSS offsets covering the map canvas."""
    n_tiles = 2**zoom
    min_tx = math.floor(origin_x / TILE_SIZE)
    max_tx = math.floor((origin_x + width - 1) / TILE_SIZE)
    min_ty = math.floor(origin_y / TILE_SIZE)
    max_ty = math.floor((origin_y + height - 1) / TILE_SIZE)

    specs: list[dict[str, Any]] = []
    for ty in range(min_ty, max_ty + 1):
        if ty < 0 or ty >= n_tiles:
            continue
        for tx in range(min_tx, max_tx + 1):
            wrapped_tx = tx % n_tiles
            specs.append(
                {
                    "z": zoom,
                    "x": wrapped_tx,
                    "y": ty,
                    "left": round(tx * TILE_SIZE - origin_x, 2),
                    "top": round(ty * TILE_SIZE - origin_y, 2),
                    "url": ESRI_TILE_URL.format(z=zoom, y=ty, x=wrapped_tx),
                }
            )
    return specs


def _project_local(
    lat: float, lon: float, zoom: int, origin_x: float, origin_y: float
) -> tuple[float, float]:
    wx, wy = latlon_to_world_px(lat, lon, zoom)
    return round(wx - origin_x, 1), round(wy - origin_y, 1)


def _in_canvas(x: float, y: float, margin: float = 20.0) -> bool:
    return -margin <= x <= MAP_WIDTH + margin and -margin <= y <= MAP_HEIGHT + margin


def _choose_single_flight_frame_points(
    flight: dict[str, Any], track: list[tuple[float, float]]
) -> list[tuple[float, float]]:
    """Frame flown track + current pos, including dpt/arr airports when not ultra-long-haul."""
    core_points: list[tuple[float, float]] = list(track)
    if flight.get("lat") is not None and flight.get("lon") is not None:
        core_points.append((flight["lat"], flight["lon"]))

    with_airports = list(core_points)
    for lat_k, lon_k in (("dpt_lat", "dpt_lon"), ("arr_lat", "arr_lon")):
        if flight.get(lat_k) is not None and flight.get(lon_k) is not None:
            with_airports.append((flight[lat_k], flight[lon_k]))

    if len(with_airports) > len(core_points):
        # Include both airports when they still yield a readable regional zoom (>= 4).
        zoom_all, _, _ = compute_viewport(with_airports, min_zoom=2, max_zoom=7)
        if zoom_all >= 4 or not core_points:
            return with_airports
    return core_points or with_airports


def build_live_map_context(
    flights: list[dict[str, Any]],
    tracks_by_pirep: dict[str, list[tuple[float, float]]],
    tile_images: dict[tuple[int, int, int], str],
    *,
    query: str = "",
    total_online: int | None = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Build complete Jinja2 context for templates/live_map.html."""
    ts = now_utc.astimezone(timezone.utc) if now_utc else datetime.now(timezone.utc)
    ts_bjt = ts.astimezone(BEIJING_TZ)

    focused_flight = flights[0] if len(flights) == 1 else None

    if focused_flight is not None:
        raw_track = tracks_by_pirep.get(focused_flight.get("pirep_id", ""), [])
        frame_points = _choose_single_flight_frame_points(focused_flight, raw_track)
    else:
        frame_points = []
        for f in flights:
            if f.get("lat") is not None and f.get("lon") is not None:
                frame_points.append((f["lat"], f["lon"]))
            frame_points.extend(
                simplify_track(tracks_by_pirep.get(f.get("pirep_id", ""), []), max_points=40)
            )

    zoom, origin_x, origin_y = compute_viewport(frame_points)
    tile_specs = collect_tile_specs(zoom, origin_x, origin_y)
    tiles = [
        {
            "left": spec["left"],
            "top": spec["top"],
            "src": tile_images[(spec["z"], spec["x"], spec["y"])],
        }
        for spec in tile_specs
        if (spec["z"], spec["x"], spec["y"]) in tile_images
    ]

    svg_tracks: list[str] = []
    svg_planned: list[dict[str, float]] = []
    svg_airports: list[dict[str, Any]] = []
    svg_aircraft: list[dict[str, Any]] = []

    for f in flights:
        raw_track = simplify_track(tracks_by_pirep.get(f.get("pirep_id", ""), []))
        track_pts = list(raw_track)
        if f.get("lat") is not None and f.get("lon") is not None:
            pos_pt = (f["lat"], f["lon"])
            if not track_pts or track_pts[-1] != pos_pt:
                track_pts.append(pos_pt)
            if len(track_pts) >= 2:
                projected_pts = [
                    _project_local(lat, lon, zoom, origin_x, origin_y)
                    for lat, lon in track_pts
                ]
                svg_tracks.append(
                    " ".join(f"{px:.1f},{py:.1f}" for px, py in projected_pts)
                )

            ax, ay = _project_local(f["lat"], f["lon"], zoom, origin_x, origin_y)
            label_text = f["secondary_callsign"] or f["ident"]
            align_left = ax > MAP_WIDTH - 105
            svg_aircraft.append(
                {
                    "x": ax,
                    "y": ay,
                    "heading_deg": round(float(f.get("heading_deg") or 0.0), 1),
                    "label": label_text,
                    "label_x": round(ax - 15.0 if align_left else ax + 15.0, 1),
                    "label_y": round(ay + 4.0, 1),
                    "label_anchor": "end" if align_left else "start",
                    "show_label": focused_flight is None,
                }
            )

    if focused_flight is not None:
        fx, fy = (
            _project_local(
                focused_flight["lat"], focused_flight["lon"], zoom, origin_x, origin_y
            )
            if focused_flight.get("lat") is not None and focused_flight.get("lon") is not None
            else (None, None)
        )
        for role, lat_k, lon_k, icao_k in (
            ("dpt", "dpt_lat", "dpt_lon", "dpt_icao"),
            ("arr", "arr_lat", "arr_lon", "arr_icao"),
        ):
            alat = focused_flight.get(lat_k)
            alon = focused_flight.get(lon_k)
            icao = focused_flight.get(icao_k, "")
            if alat is None or alon is None or not icao or icao == "----":
                continue
            px, py = _project_local(alat, alon, zoom, origin_x, origin_y)
            if role == "arr" and fx is not None and fy is not None:
                svg_planned.append({"x1": fx, "y1": fy, "x2": px, "y2": py})
            if _in_canvas(px, py, margin=4.0):
                svg_airports.append(
                    {
                        "x": px,
                        "y": py,
                        "icao": icao,
                        "role": role,
                        "label_x": round(px - 8.0 if px > MAP_WIDTH - 65 else px + 8.0, 1),
                        "label_y": round(py + 4.0, 1),
                        "anchor": "end" if px > MAP_WIDTH - 65 else "start",
                    }
                )

    return {
        "map_width": MAP_WIDTH,
        "map_height": MAP_HEIGHT,
        "zoom": zoom,
        "tiles": tiles,
        "tracks": svg_tracks,
        "planned_lines": svg_planned,
        "airports": svg_airports,
        "aircraft_markers": svg_aircraft,
        "focused_flight": focused_flight,
        "flights": flights,
        "shown_count": len(flights),
        "total_online": len(flights) if total_online is None else total_online,
        "query": query.strip(),
        "updated_utc": ts.strftime("%Y-%m-%d %H:%M UTC"),
        "updated_bjt": ts_bjt.strftime("%H:%M BJT"),
        "logo_src": load_logo_data_uri(),
    }


@lru_cache(maxsize=1)
def load_live_map_template() -> str:
    return MAP_TEMPLATE_PATH.read_text(encoding="utf-8")


def format_live_map_text(context: dict[str, Any]) -> str:
    """Plain-text fallback when image rendering fails."""
    flights = context["flights"]
    header = (
        f"VCES 实时航班地图（在线 {context['total_online']} 架次 | "
        f"{context['updated_utc']} / {context['updated_bjt']}）"
    )
    if not flights:
        return f"{header}\n当前暂无在线飞行机组。"
    lines = [header]
    for f in flights:
        callsign = (
            f"{f['secondary_callsign']} / {f['ident']}"
            if f["secondary_callsign"]
            else f["ident"]
        )
        pos = (
            f"{f['lat']:.2f}, {f['lon']:.2f}"
            if f.get("lat") is not None and f.get("lon") is not None
            else "--"
        )
        lines.append(
            f"- {callsign} | {f['dpt_icao']} -> {f['arr_icao']} | "
            f"{f['status_label']} | POS {pos} | ALT {f['altitude']} | "
            f"GS {f['gs']} | HDG {f['heading']} | DIST {f['distance']}"
        )
    return "\n".join(lines)


async def _fetch_tile_images(
    client: PhpVmsClient, specs: list[dict[str, Any]]
) -> dict[tuple[int, int, int], str]:
    sem = asyncio.Semaphore(MAX_TILE_CONCURRENCY)

    async def _one(spec: dict[str, Any]) -> tuple[tuple[int, int, int], str | None]:
        async with sem:
            raw = await client.fetch_bytes(spec["url"])
        if not raw:
            return (spec["z"], spec["x"], spec["y"]), None
        mime = "image/png" if raw.startswith(b"\x89PNG") else "image/jpeg"
        b64 = base64.b64encode(raw).decode("ascii")
        return (spec["z"], spec["x"], spec["y"]), f"data:{mime};base64,{b64}"

    results = await asyncio.gather(*(_one(s) for s in specs))
    return {key: data_uri for key, data_uri in results if data_uri}


async def fetch_live_map_context(
    client: PhpVmsClient, query: str = ""
) -> tuple[dict[str, Any] | None, str]:
    """Fetch live flights, tracks, and Esri map tiles for /flinfo.

    Returns ``(context, "")`` on success, or ``(None, notice_message)`` when a
    user-supplied query does not match any active flight.
    """
    raw = await client.get_live_flights()
    all_flights = parse_live_flights(raw)
    selected = filter_flights_by_query(all_flights, query)

    if query.strip() and not selected:
        if not all_flights:
            return None, "当前暂无在线飞行机组，无法定位航班。"
        online_list = "、".join(
            f["secondary_callsign"] or f["ident"] for f in all_flights[:10]
        )
        return None, f"未找到匹配「{query.strip()}」的在线航班。当前在线：{online_list}"

    track_targets = [
        f for f in selected[:MAX_CONCURRENT_TRACKS] if f.get("pirep_id")
    ]
    tracks_by_pirep: dict[str, list[tuple[float, float]]] = {}
    if track_targets:
        fetched = await asyncio.gather(
            *(client.get_pirep_track(f["pirep_id"]) for f in track_targets),
            return_exceptions=True,
        )
        for flight, track in zip(track_targets, fetched):
            if isinstance(track, list):
                tracks_by_pirep[flight["pirep_id"]] = track

    # Compute the exact tile grid needed for this viewport and fetch tiles concurrently.
    if len(selected) == 1:
        frame_points = _choose_single_flight_frame_points(
            selected[0], tracks_by_pirep.get(selected[0].get("pirep_id", ""), [])
        )
    else:
        frame_points = []
        for f in selected:
            if f.get("lat") is not None and f.get("lon") is not None:
                frame_points.append((f["lat"], f["lon"]))
            frame_points.extend(
                simplify_track(
                    tracks_by_pirep.get(f.get("pirep_id", ""), []), max_points=40
                )
            )
    zoom, origin_x, origin_y = compute_viewport(frame_points)
    tile_specs = collect_tile_specs(zoom, origin_x, origin_y)
    tile_images = await _fetch_tile_images(client, tile_specs)

    context = build_live_map_context(
        selected,
        tracks_by_pirep,
        tile_images,
        query=query,
        total_online=len(all_flights),
    )
    return context, ""
