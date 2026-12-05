"""ESP32 sensors: readings in, road conditions out, flooded routes avoided."""
import config
from fastapi.testclient import TestClient

from sensors.hazards import condition, road_conditions, water_percent
from sensors.store import MemoryStore, RedisStore


def reading(**kw):
    base = {"device_id": "esp32-1", "temperature_c": 20.0, "humidity_pct": 50.0, "water_raw": 100,
            "received_at": 1000.0}
    base.update(kw)
    return base


def test_water_percent_and_condition():
    assert water_percent({"water_raw": 0}) == 0 and water_percent({"water_raw": 4095}) == 100
    assert water_percent({"water_pct": 55}) == 55 and water_percent({}) is None
    assert condition(reading(water_raw=100), 1001)["flood"] == "dry"
    assert condition(reading(water_raw=1000), 1001)["flood"] == "warning"
    assert condition(reading(water_raw=1900), 1001)["flood"] == "flooded"
    assert condition(reading(water_raw=1900), 1000 + config.SENSOR_STALE_S + 1)["flood"] == "unknown"
    assert condition(reading(temperature_c=0.5, humidity_pct=90), 1001)["ice_possible"]
    assert not condition(reading(temperature_c=10, humidity_pct=90), 1001)["ice_possible"]


def test_road_conditions_take_the_worst_fresh_sensor():
    assert road_conditions([reading()], 1001)["capacity_factor"] == 1.0
    wet = road_conditions([reading(water_raw=1000)], 1001)
    assert wet["level"] == "wet" and wet["capacity_factor"] == config.CAPACITY_FACTOR_WET and "wet roads" in wet["message"]
    both = road_conditions([reading(water_raw=1000), reading(device_id="b", water_raw=1900)], 1001)
    assert both["level"] == "flooding" and both["capacity_factor"] == config.CAPACITY_FACTOR_FLOODED
    icy = road_conditions([reading(temperature_c=0, humidity_pct=95)], 1001)
    assert icy["level"] == "icy" and "icy" in icy["message"]
    old = road_conditions([reading(water_raw=1900)], 1000 + config.SENSOR_STALE_S + 5)
    assert old["capacity_factor"] == 1.0 and old["fresh_sensors"] == 0


def test_memory_and_redis_store():
    m = MemoryStore()
    for i in range(5):
        m.save(reading(water_raw=i), keep=3)
    assert len(m.latest()) == 1 and [r["water_raw"] for r in m.history("esp32-1")] == [2, 3, 4]

    class FakeRedis:                     # Upstash REST: POST [command, args...] -> {"result": ...}
        def __init__(self):
            self.kv, self.sets, self.lists = {}, {}, {}

        def post(self, url, json, headers, timeout):
            cmd, *a = json
            out = None
            if cmd == "SET": self.kv[a[0]] = a[1]
            elif cmd == "GET": out = self.kv.get(a[0])
            elif cmd == "SADD": self.sets.setdefault(a[0], set()).add(a[1])
            elif cmd == "SMEMBERS": out = sorted(self.sets.get(a[0], set()))
            elif cmd == "LPUSH": self.lists.setdefault(a[0], []).insert(0, a[1])
            elif cmd == "LTRIM": self.lists[a[0]] = self.lists[a[0]][a[1]:a[2] + 1]
            elif cmd == "LRANGE": out = self.lists.get(a[0], [])

            class R:
                def raise_for_status(self): pass
                def json(self): return {"result": out}
            return R()
    r = RedisStore("https://x.upstash.io", "t", session=FakeRedis())
    for i in range(5):
        r.save(reading(water_raw=i), keep=3)
    assert r.latest()[0]["water_raw"] == 4 and [x["water_raw"] for x in r.history("esp32-1")] == [2, 3, 4]


def test_endpoints_and_device_key(monkeypatch):
    from api.app import create_app
    c = TestClient(create_app())
    assert c.get("/sensors").status_code == 200
    j = c.post("/sensors/reading", json={"device_id": "esp32-1", "temperature_c": 21.5,
                                         "humidity_pct": 55, "water_raw": 300}).json()
    assert j["ok"] and j["condition"]["flood"] == "dry"
    latest = c.get("/sensors/latest").json()
    assert latest["store"] == "memory" and latest["roads"]["level"] == "normal"
    assert "lat" not in latest["sensors"][0]
    assert c.get("/sensors/history?device_id=esp32-1").json()["readings"][0]["water_level_pct"] == 15.0
    assert c.post("/sensors/reading", json={"humidity_pct": 150}).status_code == 422
    monkeypatch.setattr(config, "DEVICE_KEY", "secret")
    assert c.post("/sensors/reading", json={"water_raw": 1}).status_code == 401
    assert c.post("/sensors/reading", json={"water_raw": 1}, headers={"X-Device-Key": "secret"}).status_code == 200


def test_flooding_slows_every_route_on_the_map(monkeypatch, tmp_path):
    import network.osm_corridor as oc
    from api.app import create_app
    from tests.fake_osm import make_graph
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    oc.build_corridor("highpark_union", G=make_graph(), data_dir=str(tmp_path))
    client = TestClient(create_app())
    body = {"origin": "x", "destination": "x", "depart": "17:00", "group_size": 100}
    before = client.post("/trip/corridor?name=highpark_union", json=body).json()
    assert before["road_conditions"]["level"] == "normal"
    client.post("/sensors/reading", json={"device_id": "esp32-1", "water_raw": 2000})
    after = client.post("/trip/corridor?name=highpark_union", json=body).json()
    rc = after["road_conditions"]
    assert rc["level"] == "flooding" and rc["capacity_factor"] == config.CAPACITY_FACTOR_FLOODED
    slower = [a > b for a, b in zip(after["plan"]["route_at_arrival_min"], before["plan"]["route_at_arrival_min"])]
    assert any(slower) and all(a >= b for a, b in zip(after["plan"]["route_at_arrival_min"],
                                                       before["plan"]["route_at_arrival_min"]))
