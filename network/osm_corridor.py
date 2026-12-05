"""Phase 5: a REAL road corridor from OpenStreetMap (OSMnx).

Steps
  1. download the drivable road network around the start and end (OSMnx),
     cache it in DATA_DIR so it is only downloaded once
  2. give every road its class, lanes and capacity from its OSM tags:
       highway tag -> class (config.OSM_HIGHWAY_CLASS)
       lanes tag   -> lanes per direction (half of the total on two-way roads)
       capacity    = lanes x config.CAPACITY_PER_LANE[class]
       cycleway / bicycle=designated -> cyclist_route,  hazard=school_zone -> school_zone
  3. find 3-5 DIFFERENT alternative routes:
       a. k-shortest paths (Yen): checked in order of travel time; we keep only
          paths that are really different (same filter as the map page)
       b. penalty method: roads already used cost x1.4, find the new shortest
          path, repeat (gives different corridors quickly)
  4. turn each route into the same format as OSRM routes, so the whole app
     (map page, dashboard, prediction, charts) can use it

Run:  python -m network.osm_corridor              (default corridor)
      python -m network.osm_corridor waterloo
Writes DATA_DIR/corridor_<name>.graphml and DATA_DIR/corridor_<name>.json
"""
from __future__ import annotations

import json
import math
import sys
import time
from itertools import islice
from pathlib import Path

import networkx as nx

import config
from routing.alternatives import accept

TAGS = ["cycleway", "cycleway:left", "cycleway:right", "cycleway:both", "bicycle", "hazard"]


# ------------------------------------------------------------------ tags
def _first(v):
    return v[0] if isinstance(v, list) and v else v


def road_class(highway) -> str:
    """OSM highway tag (string or list) -> highway / arterial / collector / local."""
    tags = highway if isinstance(highway, list) else [highway]
    order = ["highway", "arterial", "collector", "local"]
    found = [config.OSM_HIGHWAY_CLASS.get(str(t), "local") for t in tags if t]
    return min(found, key=order.index) if found else "local"


def lanes_per_direction(lanes, oneway, cls: str) -> int:
    vals = lanes if isinstance(lanes, list) else [lanes]
    nums = []
    for v in vals:
        try:
            nums.append(int(float(str(v).split(";")[0])))
        except (TypeError, ValueError):
            continue
    if not nums:
        return config.DEFAULT_LANES[cls]
    total = max(nums)
    one = str(_first(oneway)).lower() in ("true", "yes", "1")
    return max(1, total if one else math.ceil(total / 2))


def is_cyclist_route(data: dict) -> bool:
    for tag in ("cycleway", "cycleway:left", "cycleway:right", "cycleway:both"):
        v = str(_first(data.get(tag)) or "").lower()
        if v and v not in ("no", "none", "nan", "separate"):
            return True
    return str(_first(data.get("bicycle")) or "").lower() == "designated"


def is_school_zone(data: dict) -> bool:
    return "school" in str(_first(data.get("hazard")) or "").lower()


def edge_info(data: dict) -> dict:
    cls = road_class(data.get("highway"))
    lanes = lanes_per_direction(data.get("lanes"), data.get("oneway"), cls)
    length = float(data.get("length", 0.0))
    tt = float(data.get("travel_time") or (length / max(float(data.get("speed_kph", 30)), 1) * 3.6))
    name = _first(data.get("name"))
    return {
        "road_class": cls, "lanes": lanes,
        "capacity_vph": float(lanes * config.CAPACITY_PER_LANE[cls]),
        "distance_m": length, "duration_s": tt,
        "speed_kmh": (length / 1000) / (tt / 3600) if tt > 0 else 0.0,
        "cyclist_route": is_cyclist_route(data), "school_zone": is_school_zone(data),
        "name": str(name) if name and str(name) != "nan" else "",
    }


# ------------------------------------------------------------------ graph
def bbox_for(origin: dict, destination: dict, margin_km: float) -> tuple:
    """(west, south, east, north) around both points plus a margin."""
    dlat = margin_km / 110.57
    dlng = margin_km / (111.32 * math.cos(math.radians((origin["lat"] + destination["lat"]) / 2)))
    return (min(origin["lng"], destination["lng"]) - dlng, min(origin["lat"], destination["lat"]) - dlat,
            max(origin["lng"], destination["lng"]) + dlng, max(origin["lat"], destination["lat"]) + dlat)


def load_graph(name: str = config.DEFAULT_CORRIDOR, data_dir: str | None = None):
    """Download (first time) or load the cached drivable network for a corridor."""
    import osmnx as ox
    data_dir = data_dir or config.DATA_DIR
    cfg = config.CORRIDORS[name]
    path = Path(data_dir) / f"corridor_{name}.graphml"
    if path.exists():
        return ox.load_graphml(path)
    ox.settings.useful_tags_way = list(dict.fromkeys(list(ox.settings.useful_tags_way) + TAGS))
    G = ox.graph_from_bbox(bbox_for(cfg["origin"], cfg["destination"], cfg["margin_km"]),
                           network_type="drive")
    G = ox.add_edge_speeds(G)
    G = ox.add_edge_travel_times(G)
    path.parent.mkdir(parents=True, exist_ok=True)
    ox.save_graphml(G, path)
    return G


def simple_digraph(G) -> nx.DiGraph:
    """Keep the fastest of parallel edges; attach our edge info."""
    D = nx.DiGraph()
    for n, d in G.nodes(data=True):
        D.add_node(n, x=float(d["x"]), y=float(d["y"]))
    for u, v, data in G.edges(data=True):
        info = edge_info(data)
        if D.has_edge(u, v) and D[u][v]["duration_s"] <= info["duration_s"]:
            continue
        geom = data.get("geometry")
        info["coords"] = ([(float(y), float(x)) for x, y in geom.coords] if geom is not None else None)
        D.add_edge(u, v, **info)
    return D


def nearest_node(D: nx.DiGraph, lat: float, lng: float):
    kx = 111.32 * math.cos(math.radians(lat))
    return min(D.nodes, key=lambda n: ((D.nodes[n]["x"] - lng) * kx) ** 2 + ((D.nodes[n]["y"] - lat) * 110.57) ** 2)


# ------------------------------------------------------------------ routes
def path_to_route(D: nx.DiGraph, path: list) -> dict:
    """Node path -> route dict in the same format as an OSRM route."""
    segs, coords, names = [], [], {}
    for u, v in zip(path, path[1:]):
        e = D[u][v]
        segs.append({"key": (u, v), "distance_m": e["distance_m"], "duration_s": e["duration_s"],
                     "speed_kmh": e["speed_kmh"], "road_class": e["road_class"],
                     "capacity_vph": e["capacity_vph"], "lanes": e["lanes"],
                     "cyclist_route": e["cyclist_route"], "school_zone": e["school_zone"],
                     "name": e["name"],
                     "u": (D.nodes[u]["y"], D.nodes[u]["x"]), "v": (D.nodes[v]["y"], D.nodes[v]["x"])})
        pts = e.get("coords") or [(D.nodes[u]["y"], D.nodes[u]["x"]), (D.nodes[v]["y"], D.nodes[v]["x"])]
        coords.extend(pts if not coords else pts[1:])
        if e["name"]:
            names[e["name"]] = names.get(e["name"], 0) + e["distance_m"]
    top = [n for n, _ in sorted(names.items(), key=lambda kv: -kv[1])[:3]]
    dist = sum(s["distance_m"] for s in segs)
    dur = sum(s["duration_s"] for s in segs)
    return {"summary": ", ".join(top), "labels": [], "distance_m": dist, "duration_s": dur,
            "free_flow_duration_s": dur, "path": [list(p) for p in coords], "segments": segs,
            "snapped": None, "nodes": list(path)}


def diverse_routes(D: nx.DiGraph, orig, dest, k: int = config.CORRIDOR_K,
                   yen_candidates: int = config.CORRIDOR_YEN_CANDIDATES,
                   penalty: float = config.CORRIDOR_PENALTY_FACTOR,
                   rounds: int = config.CORRIDOR_PENALTY_ROUNDS,
                   max_stretch: float = config.TRIP_VIA_MAX_STRETCH,
                   report: dict | None = None) -> list[dict]:
    """Up to k really different routes, fastest first (see module docstring)."""
    report = report if report is not None else {}
    report.update({"yen_checked": 0, "yen_kept": 0, "penalty_rounds": 0, "penalty_kept": 0})
    best = nx.shortest_path(D, orig, dest, weight="duration_s")
    kept = [path_to_route(D, best)]
    limit = (1 + max_stretch) * kept[0]["duration_s"]

    # a. k-shortest paths (Yen), in order of travel time
    for path in islice(nx.shortest_simple_paths(D, orig, dest, weight="duration_s"), 1, yen_candidates + 1):
        if len(kept) >= k:
            break
        report["yen_checked"] += 1
        r = path_to_route(D, path)
        if r["duration_s"] > limit:
            break                                        # paths only get slower from here
        if accept(r, kept, max_stretch=max_stretch)[0]:
            kept.append(r)
            report["yen_kept"] += 1

    # b. penalty method: make used roads more expensive, search again
    weights = {(u, v): d["duration_s"] for u, v, d in D.edges(data=True)}
    for _ in range(rounds):
        if len(kept) >= k:
            break
        report["penalty_rounds"] += 1
        for r in kept:
            for u, v in zip(r["nodes"], r["nodes"][1:]):
                weights[(u, v)] *= penalty
        path = nx.shortest_path(D, orig, dest, weight=lambda u, v, d: weights[(u, v)])
        r = path_to_route(D, path)
        if accept(r, kept, max_stretch=max_stretch)[0]:
            kept.append(r)
            report["penalty_kept"] += 1

    kept.sort(key=lambda r: r["duration_s"])
    for i, r in enumerate(kept):
        r["id"] = i
    return kept


def build_corridor(name: str = config.DEFAULT_CORRIDOR, G=None, data_dir: str | None = None,
                   k: int = config.CORRIDOR_K) -> dict:
    """Load/download the graph, find the routes, save and return the corridor."""
    data_dir = data_dir or config.DATA_DIR
    cfg = config.CORRIDORS[name]
    G = G if G is not None else load_graph(name, data_dir)
    t0 = time.time()
    D = simple_digraph(G)
    o = nearest_node(D, cfg["origin"]["lat"], cfg["origin"]["lng"])
    d = nearest_node(D, cfg["destination"]["lat"], cfg["destination"]["lng"])
    report: dict = {}
    routes = diverse_routes(D, o, d, k=k, report=report)
    corridor = {
        "name": name, "title": cfg["title"],
        "origin": cfg["origin"], "destination": cfg["destination"],
        "graph": {"nodes": D.number_of_nodes(), "edges": D.number_of_edges()},
        "search": report, "seconds": round(time.time() - t0, 1),
        "routes": routes,
    }
    path = Path(data_dir) / f"corridor_{name}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(corridor, default=list))
    return corridor


def load_corridor(name: str = config.DEFAULT_CORRIDOR, data_dir: str | None = None) -> dict:
    """Read a saved corridor (JSON). Road-piece keys come back as tuples."""
    path = Path(data_dir or config.DATA_DIR) / f"corridor_{name}.json"
    if not path.exists():
        raise FileNotFoundError(f"{path} not found: run  python -m network.osm_corridor {name}  first")
    c = json.loads(path.read_text())
    for r in c["routes"]:
        for s in r["segments"]:
            s["key"] = tuple(s["key"])
    return c


def describe(c: dict) -> str:
    lines = [f"{c['title']}: {c['graph']['nodes']} junctions, {c['graph']['edges']} road pieces, "
             f"{len(c['routes'])} routes ({c['seconds']} s)"]
    for i, r in enumerate(c["routes"]):
        mix: dict = {}
        for s in r["segments"]:
            mix[s["road_class"]] = mix.get(s["road_class"], 0) + s["distance_m"] / 1000
        cap = min(s["capacity_vph"] for s in r["segments"])
        lines.append(f"  {i + 1}. {r['summary'] or '(unnamed)'}: {r['distance_m'] / 1000:.1f} km, "
                     f"{r['duration_s'] / 60:.1f} min free-flow, narrowest {cap:.0f} cars/h, "
                     + ", ".join(f"{v:.1f} km {k}" for k, v in sorted(mix.items(), key=lambda kv: -kv[1])))
    s = c.get("search", {})
    lines.append(f"  search: k-shortest checked {s.get('yen_checked')} kept {s.get('yen_kept')}; "
                 f"penalty rounds {s.get('penalty_rounds')} kept {s.get('penalty_kept')}")
    return "\n".join(lines)


if __name__ == "__main__":
    name = sys.argv[1] if len(sys.argv) > 1 else config.DEFAULT_CORRIDOR
    if name not in config.CORRIDORS:
        sys.exit(f"Unknown corridor {name!r}; choose one of {list(config.CORRIDORS)}")
    print(f"Loading {config.CORRIDORS[name]['title']} (first time downloads from OpenStreetMap)…")
    print(describe(build_corridor(name)))
