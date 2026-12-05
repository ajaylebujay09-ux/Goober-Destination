"""Builds a realistic fake OSRM "detailed" response for tests (no internet needed)."""

def encode(points):
    out=[]; plat=plng=0
    for lat,lng in points:
        for v,prev in ((lat,plat),(lng,plng)):
            d=int(round(v*1e5))-int(round(prev*1e5)); d=~(d<<1) if d<0 else d<<1
            while d>=0x20: out.append(chr((0x20|(d&0x1f))+63)); d>>=5
            out.append(chr(d+63))
        plat,plng=lat,lng
    return "".join(out)

def piece(nodes_speeds):
    """nodes_speeds: list of (node_id, lat, lng, speed_kmh_to_next)"""
    pts=[(a[1],a[2]) for a in nodes_speeds]
    dist=[];dur=[];spd=[]
    for (n1,la1,lo1,s),(n2,la2,lo2,_) in zip(nodes_speeds,nodes_speeds[1:]):
        d=((la2-la1)*111000)**2+((lo2-lo1)*80000)**2; d=d**0.5
        dist.append(d); spd.append(s/3.6); dur.append(d/(s/3.6))
    return pts,dist,dur,spd

def route(stretches, summary):
    """stretches: list of (start_node_id, n_pieces, (lat,lng) start, (lat,lng) end, speed)"""
    nodes=[];
    for k,(nid,n,a,b,sp) in enumerate(stretches):
        for i in range(n+ (1 if k==len(stretches)-1 else 0)):
            f=i/n; nodes.append((nid+i, a[0]+(b[0]-a[0])*f, a[1]+(b[1]-a[1])*f, sp))
    pts,dist,dur,spd=piece(nodes)
    return {"duration":sum(dur),"distance":sum(dist),"geometry":encode(pts),
            "legs":[{"summary":summary,"annotation":{"nodes":[x[0] for x in nodes],"distance":dist,"duration":dur,"speed":spd}}]}

O=(43.4675,-79.6877); D=(43.6453,-79.3806)
def response():
    # shared local start (nodes 1..), shared end (nodes 9000..), different middles
    s0=(1,4,O,(43.475,-79.675),25)      # access street
    e0=(9000,4,(43.640,-79.395),D,25)
    hwy=[s0,(100,30,(43.475,-79.675),(43.60,-79.50),95),(200,20,(43.60,-79.50),(43.640,-79.395),80),e0]
    art=[s0,(300,40,(43.475,-79.675),(43.58,-79.54),72),(400,30,(43.58,-79.54),(43.640,-79.395),62),e0]
    cut=[s0,(500,30,(43.475,-79.675),(43.56,-79.55),70),(600,25,(43.56,-79.55),(43.62,-79.45),30),(700,15,(43.62,-79.45),(43.640,-79.395),60),e0]
    return {"code":"Ok","routes":[route(hwy,"QEW, Gardiner Expressway"),route(art,"Lake Shore Boulevard West"),route(cut,"Dundas Street West, side streets")]}


def _waypoints(start_road="Cross Avenue", end_road="Front Street West", start_dist=12.0, end_dist=8.0):
    return [{"name": start_road, "location": [O[1], O[0]], "distance": start_dist},
            {"name": end_road, "location": [D[1], D[0]], "distance": end_dist}]


def response_two(**snap):
    """Like response(), but OSRM found only 2 routes (the usual case)."""
    r = response()
    r["routes"] = r["routes"][:2]
    r["waypoints"] = _waypoints(**snap)
    return r


s0 = (1, 4, O, (43.475, -79.675), 25)
e0 = (9000, 4, (43.640, -79.395), D, 25)
VIA = {
    # a genuinely different corridor, a bit slower
    "parallel": {"code": "Ok", "routes": [route([s0, (800, 35, (43.475, -79.675), (43.60, -79.60), 85),
                                                 (900, 30, (43.60, -79.60), (43.640, -79.395), 72), e0],
                                                "Dundas Street West")]},
    # far too slow
    "slow": {"code": "Ok", "routes": [route([s0, (1000, 40, (43.475, -79.675), (43.75, -79.70), 40),
                                             (1100, 40, (43.75, -79.70), (43.640, -79.395), 40), e0],
                                            "Steeles Avenue")]},
    # almost the same as route 1 (reuses its node ids)
    "same": {"code": "Ok", "routes": [route([s0, (100, 30, (43.475, -79.675), (43.60, -79.50), 95),
                                             (200, 20, (43.60, -79.50), (43.640, -79.395), 80), e0],
                                            "QEW")]},
}


def via_route(kind):
    from routing.osrm_routes import parse_osrm_response
    return parse_osrm_response(VIA[kind])
