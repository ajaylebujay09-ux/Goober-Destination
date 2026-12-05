"""A small OpenStreetMap-like street grid (OSMnx MultiDiGraph format) for tests.

      col: 0 ............................................ 12
  row 0  ===== residential grid (origin near top-left) ======
  row 2  ----- Queen Street West (secondary, bike lanes) -----
  row 4  ----- Lake Shore Boulevard (primary, 4 lanes) -------
  row 5  ##### Gardiner Expressway (motorway, ramps at cols 0 and 12)
  Columns 0, 4, 8, 12 are arterials (tertiary), others residential.
  Destination near the bottom-right.
"""
import networkx as nx

LAT0, LNG0 = 43.655, -79.466          # top-left corner
DLAT, DLNG = -0.0035, 0.0075          # ~390 m per row, ~600 m per column
ROWS, COLS = 6, 13

ROW_TAGS = {
    2: {"highway": "secondary", "lanes": "2", "speed_kph": 40.0, "name": "Queen Street West",
        "cycleway": "lane"},
    4: {"highway": "primary", "lanes": "4", "speed_kph": 50.0, "name": "Lake Shore Boulevard West"},
    5: {"highway": "motorway", "lanes": "3", "oneway": True, "speed_kph": 90.0, "name": "Gardiner Expressway"},
}


def node(r, c):
    return 1000 + r * 100 + c


def make_graph() -> nx.MultiDiGraph:
    G = nx.MultiDiGraph(crs="epsg:4326")
    for r in range(ROWS):
        for c in range(COLS):
            G.add_node(node(r, c), y=LAT0 + r * DLAT, x=LNG0 + c * DLNG)

    def add(u, v, tags):
        ux, uy, vx, vy = G.nodes[u]["x"], G.nodes[u]["y"], G.nodes[v]["x"], G.nodes[v]["y"]
        length = (((ux - vx) * 80_000) ** 2 + ((uy - vy) * 111_000) ** 2) ** 0.5
        d = {"length": length, "oneway": False, **tags}
        d["travel_time"] = length / (d["speed_kph"] / 3.6)
        G.add_edge(u, v, **d)

    for r in range(ROWS):
        tags = ROW_TAGS.get(r, {"highway": "residential", "speed_kph": 30.0, "name": f"Side Street {r}"})
        for c in range(COLS - 1):
            a, b = node(r, c), node(r, c + 1)
            add(a, b, tags)
            if r != 5:                                  # motorway is one-way eastbound
                add(b, a, tags)
    for c in range(COLS):
        art = c % 4 == 0
        tags = ({"highway": "tertiary", "lanes": "2", "speed_kph": 40.0, "name": f"Avenue {c}"} if art
                else {"highway": "residential", "speed_kph": 30.0, "name": f"Lane {c}"})
        for r in range(ROWS - 1):
            if r == 4 and c not in (0, COLS - 1):
                continue                                # motorway only reachable at the ends (ramps)
            a, b = node(r, c), node(r + 1, c)
            add(a, b, tags)
            add(b, a, tags)
    return G


ORIGIN = {"lat": LAT0 + 0 * DLAT, "lng": LNG0 + 1 * DLNG}
DESTINATION = {"lat": LAT0 + 4 * DLAT, "lng": LNG0 + 12 * DLNG}
