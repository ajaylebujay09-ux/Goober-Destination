"""Last resort when the online route server gives too few routes: find
alternatives ourselves on the real OpenStreetMap road network (OSMnx).

To keep the download small, the graph is:
  - all drivable streets within TRIP_OSM_LOCAL_M of the start and of the end
    (so the route starts and ends at the real address), plus
  - only the main roads (motorway ... tertiary) in the box around the trip.
It is downloaded once per trip area and cached in config.TRIP_GRAPH_DIR (data/trip_graphs/).

Routes come from the same k-shortest + penalty search as the Phase 5 corridor,
and road pieces are keyed by OSM node ids, exactly like OSRM routes, so pieces
shared with the OSRM routes are recognised.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

import networkx as nx

import config
from network.osm_corridor import TAGS, bbox_for, diverse_routes, nearest_node, simple_digraph

MAIN_FILTER = ('["highway"~"motorway|motorway_link|trunk|trunk_link|primary|primary_link|'
               'secondary|secondary_link|tertiary|tertiary_link"]')


def _cache_path(origin: dict, destination: dict, folder: str | None = None) -> Path:
    key = f"{origin['lat']:.3f},{origin['lng']:.3f}-{destination['lat']:.3f},{destination['lng']:.3f}"
    return Path(folder or config.TRIP_GRAPH_DIR) / f"{hashlib.md5(key.encode()).hexdigest()[:12]}.graphml"


_MEMORY: dict = {}   # graphs already searched in this run: {cache path: road graph}


def download_graph(origin: dict, destination: dict, folder: str | None = None):
    """Local streets near both ends + main roads in between (cached on disk)."""
    import osmnx as ox
    ox.settings.cache_folder = config.OSMNX_CACHE_DIR
    path = _cache_path(origin, destination, folder)
    if path.exists():
        return ox.load_graphml(path)
    ox.settings.useful_tags_way = list(dict.fromkeys(list(ox.settings.useful_tags_way) + TAGS))
    near = config.TRIP_OSM_LOCAL_M
    parts = [
        ox.graph_from_bbox(bbox_for(origin, destination, config.TRIP_OSM_MARGIN_KM),
                           custom_filter=MAIN_FILTER, simplify=True, retain_all=True),
        ox.graph_from_point((origin["lat"], origin["lng"]), dist=near, network_type="drive"),
        ox.graph_from_point((destination["lat"], destination["lng"]), dist=near, network_type="drive"),
    ]
    G = nx.compose_all(parts)
    G = ox.add_edge_speeds(G)
    G = ox.add_edge_travel_times(G)
    path.parent.mkdir(parents=True, exist_ok=True)
    ox.save_graphml(G, path)
    return G


def find_routes(origin: dict, destination: dict, k: int, G=None, report: dict | None = None) -> list[dict]:
    """Up to k different routes on the OSM network, fastest first."""
    key = None if G is not None else _cache_path(origin, destination)
    D = _MEMORY.get(key)
    if D is None:
        G = G if G is not None else download_graph(origin, destination)
        D = simple_digraph(G)
        # only nodes connected to the main network (small streets can be cut off at the edge of the circle)
        big = max(nx.strongly_connected_components(D), key=len)
        D = D.subgraph(big).copy()
        if key is not None:
            _MEMORY.clear()            # keep one area in memory (they are big)
            _MEMORY[key] = D
    o = nearest_node(D, origin["lat"], origin["lng"])
    d = nearest_node(D, destination["lat"], destination["lng"])
    if o == d:
        return []
    return diverse_routes(D, o, d, k=k, yen_candidates=config.TRIP_OSM_YEN_CANDIDATES,
                          max_stretch=config.TRIP_RELAXED_STRETCH, report=report)
