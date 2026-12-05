"""Real City of Toronto midblock counts -> corridor background traffic.

The real files are big downloads, so the tests write small CSVs in the same
shape (two common column-name styles) for the fake street grid.
"""
import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

import config
import network.osm_corridor as oc
from network.trip_network import background_vph, build_trip_network, depart_timestamp, route_level_view
from prediction import toronto_counts as tc
from prediction.calibration import _model
from tests.fake_osm import make_graph

TRUE = dict(base=0.30, am=0.35, am_h=8.0, am_w=1.0, pm=0.45, pm_h=17.25, pm_w=1.3)   # v/c


def _true_vc(h):
    return _model(np.asarray(h, float), TRUE["base"], TRUE["am"], TRUE["am_h"], TRUE["am_w"],
                  TRUE["pm"], TRUE["pm_h"], TRUE["pm_w"])


@pytest.fixture()
def corridor(tmp_path):
    return oc.build_corridor("highpark_union", G=make_graph(), data_dir=str(tmp_path)), str(tmp_path)


def _main_piece(c):
    """A non-access main-road piece of route 1 (middle of the route)."""
    segs = c["routes"][0]["segments"]
    mains = [s for s in segs if s.get("road_class") in ("arterial", "highway") and s.get("name")]
    return mains[len(mains) // 2]


def _write(tmp_path, c, style="a"):
    seg = _main_piece(c)
    lat = (seg["u"][0] + seg["v"][0]) / 2 + 0.0002          # ~20 m off the centre line
    lng = (seg["u"][1] + seg["v"][1]) / 2
    loc = seg["name"].upper().replace("STREET", "ST").replace("BOULEVARD", "BLVD").replace("WEST", "W") + \
        " btwn SOMEWHERE & ELSEWHERE"
    bearing = tc.bearing(seg["u"], seg["v"])
    with_dir = "Eastbound" if 45 <= bearing < 135 else "Westbound" if 225 <= bearing < 315 else \
        "Northbound" if bearing < 45 or bearing >= 315 else "Southbound"
    against = {"Eastbound": "Westbound", "Westbound": "Eastbound",
               "Northbound": "Southbound", "Southbound": "Northbound"}[with_dir]
    summary = pd.DataFrame({
        "count_id": [111, 222], "location_name": [loc, "FAR AWAY RD btwn A & B"],
        "latitude": [lat, 43.80], "longitude": [lng, -79.20],
        "count_date": ["2023-05-09", "2023-05-09"]})
    rows = []
    cap = seg["capacity_vph"]
    for day in ("2023-05-09", "2023-05-10", "2023-05-13"):          # Tue, Wed, Sat
        for q in range(96):
            h = q / 4
            weekend = pd.Timestamp(day).dayofweek >= 5
            vph = cap * (0.15 if weekend else _true_vc(h))
            for d, share in ((with_dir, 1.0), (against, 0.3)):
                rows.append((111, day, d, h, vph * share / 4))
            rows.append((222, day, with_dir, h, 999))
    raw = pd.DataFrame(rows, columns=["id", "day", "dir", "h", "vol"])
    if style == "a":   # time-of-day column + separate date column
        raw = pd.DataFrame({"count_id": raw.id, "count_date": raw.day, "direction": raw.dir,
                            "time_start": [f"{int(h):02d}:{int(round(h % 1 * 60)):02d}:00" for h in raw.h],
                            "volume_15min": raw.vol.round(1)})
    else:              # one timestamp column, other names
        summary = summary.rename(columns={"count_id": "count_info_id", "location_name": "location",
                                          "latitude": "lat", "longitude": "lng"})
        ts = pd.to_datetime(raw.day) + pd.to_timedelta(raw.h, unit="h")
        raw = pd.DataFrame({"count_info_id": raw.id, "dir": raw.dir,
                            "datetime_bin": ts.dt.strftime("%Y-%m-%d %H:%M:%S"), "volume": raw.vol.round(1)})
    sp, rp = tmp_path / "svc_summary_data.csv", tmp_path / "svc_raw_data_volume_2020_2024.csv"
    summary.to_csv(sp, index=False)
    raw.to_csv(rp, index=False)
    return str(sp), str(rp), seg


def test_helpers():
    assert tc.name_matches("LAKE SHORE BLVD W btwn X & Y", "Lake Shore Boulevard West")
    assert tc.name_matches("QUEEN ST W e/o DUFFERIN", "Queen Street West")
    assert not tc.name_matches("KING ST W btwn X & Y", "Queen Street West")
    assert round(tc.bearing((43.0, -79.0), (43.0, -78.9))) == 90
    assert tc.same_direction("Eastbound", 90 - 17) is True
    assert tc.same_direction("WB", 73) is False
    assert tc.same_direction("both", 73) is None
    assert tc.guess(["Count_ID", "Volume_15min"], "volume") == "Volume_15min"


@pytest.mark.parametrize("style", ["a", "b"])
def test_counts_attach_and_recover_shape(corridor, tmp_path, style):
    c, data_dir = corridor
    sp, rp, seg = _write(tmp_path, c, style)
    out = tc.attach_to_corridor("highpark_union", sp, [rp], data_dir=data_dir)
    obs = out["routes"][0]["observed"]
    assert obs and obs["counts"][0]["count_id"] == 111 and obs["counts"][0]["name_match"]
    assert out["observed_source"]["matched_counts"] >= 1          # far-away count 222 is ignored
    f = obs["fit_vc"]
    assert abs(f["am_peak_hour"] - TRUE["am_h"]) < 0.3 and abs(f["pm_peak_hour"] - TRUE["pm_h"]) < 0.3
    hours = np.arange(6, 21, 0.5)
    assert np.abs(tc.observed_vc(obs, hours) - _true_vc(hours)).max() < 0.05   # right direction only, weekdays
    assert "REAL" not in tc.report(out) and "count(s)" in tc.report(out)

    # saved -> reloaded corridor drives background traffic and the forecaster's demand
    c2 = oc.load_corridor("highpark_union", data_dir)
    net = build_trip_network(c2["routes"])
    k = next(i for i, o in enumerate(net.observed or []) if o is not None)
    bg = background_vph(net, depart_timestamp("weekday", "17:15"), at_arrival=False)
    assert bg[k] == pytest.approx(net.capacity[k] * _true_vc([17.25])[0], rel=0.08)
    _, _, demand = route_level_view(net)
    assert abs(demand["routes"]["1"]["pm_peak_hour"] - TRUE["pm_h"]) < 0.3


def test_no_match_gives_clear_error(corridor, tmp_path):
    c, data_dir = corridor
    pd.DataFrame({"count_id": [1], "location_name": ["NOWHERE"], "latitude": [44.5], "longitude": [-80.0],
                  "count_date": ["2023-01-03"]}).to_csv(tmp_path / "s.csv", index=False)
    pd.DataFrame({"count_id": [1], "time_start": ["2023-01-03 08:00"], "volume_15min": [5]}).to_csv(
        tmp_path / "r.csv", index=False)
    with pytest.raises(ValueError, match="No count locations"):
        tc.attach_to_corridor("highpark_union", str(tmp_path / "s.csv"), [str(tmp_path / "r.csv")],
                              data_dir=data_dir)


def test_cli_inspect_and_run(corridor, tmp_path, capsys, monkeypatch):
    c, data_dir = corridor
    monkeypatch.setattr(config, "DATA_DIR", data_dir)
    sp, rp, _ = _write(tmp_path, c)
    tc.main(["--inspect", sp, rp])
    assert "my guesses" in capsys.readouterr().out
    tc.main([sp, rp])
    assert "real counts on 1 of" in capsys.readouterr().out


def test_corridor_endpoint_says_real(corridor, tmp_path, monkeypatch):
    c, data_dir = corridor
    monkeypatch.setattr(config, "DATA_DIR", data_dir)
    sp, rp, _ = _write(tmp_path, c)
    tc.attach_to_corridor("highpark_union", sp, [rp], data_dir=data_dir)
    from api.app import create_app
    j = TestClient(create_app()).post("/trip/corridor?name=highpark_union",
                                      json={"origin": "x", "destination": "x", "depart": "17:00"}).json()
    assert 1 in j["corridor"]["observed_routes"] and "REAL" in j["note"]
