"""
선박 레이더(ARPA) 항법 화면 서버
--------------------------------
- http://localhost:8081 에서 실제 선박 레이더처럼 '자선 중심' 화면을 보여준다.
- MQTT로 선박 상태(ship/+/status)를 구독해 다른 선박을 레이더 물표로 그린다.
- obstacles.json 의 섬(육지)·암초·부표·등대와 '미식별 선박'(AIS 없는 어선 등)도 함께 그린다.
    → 이 파일은 docker-compose에서 볼륨으로 연결되어 있어, 고치면 재빌드 없이 바로 반영된다.
- 화면은 /api/radar 를 0.5초마다 불러 갱신한다.
- 어느 배의 레이더로 볼지는 화면에서 고르거나 주소로 지정한다.
    http://localhost:8081/?own=ship_b

보안 메모 (3차 발표)
- 이 레이더는 '진짜 반사파'가 아니라 MQTT 보고를 믿고 물표를 그린다.
  따라서 MQTT에 가짜 상태를 보내는 '유령선' 공격을 하면 레이더 화면에도 유령선이 나타난다.
"""
import os
import json
import math
import time
import threading

import paho.mqtt.client as mqtt
from flask import Flask, jsonify, send_from_directory

BROKER_HOST = os.environ.get("BROKER_HOST", "broker")
BROKER_PORT = int(os.environ.get("BROKER_PORT", "1883"))
BROKER2_HOST = os.environ.get("BROKER2_HOST", "").strip()   # [대책 ⑥ 망 분리] 보조 브로커(있으면 같이 구독)
BROKER2_PORT = int(os.environ.get("BROKER2_PORT", "1883"))
OBSTACLES_FILE = os.environ.get("OBSTACLES_FILE", "obstacles.json")
SIM_SPEED = float(os.environ.get("SIM_SPEED", "10"))     # 센서와 같은 배속 (미식별 선박 이동에 사용)
DEFAULT_OWN = os.environ.get("DEFAULT_OWN_SHIP", "ship_a")
PORT = int(os.environ.get("RADAR_PORT", "8081"))

KN_TO_MS = 0.514444
EARTH_R = 6371000.0
T0 = time.time()

latest = {}
received_at = {}
lock = threading.Lock()

app = Flask(__name__, static_folder="static")

# [대책 ④ 유령선] 등록 선박 화이트리스트 — 미등록 id 보고 무시(레이더 유령선 차단). 비우면(기본) 모두 허용.
SHIP_WHITELIST = [x.strip() for x in os.environ.get("SHIP_WHITELIST", "").split(",") if x.strip()]
# [대책 ⑥-a 보고 위조] 작전구역 지오펜스 — 중심에서 GEOFENCE_KM 밖 위치 보고 거부(화면 밖 소거 방지). 0이면 끔.
GEOFENCE_KM = float(os.environ.get("GEOFENCE_KM", "0"))
GEOFENCE_LAT = float(os.environ.get("GEOFENCE_LAT", "37.30"))
GEOFENCE_LON = float(os.environ.get("GEOFENCE_LON", "126.38"))


def _haversine_m(a, b, c, d):
    p1, p2 = math.radians(a), math.radians(c)
    x = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(d - b) / 2) ** 2
    return 2 * EARTH_R * math.asin(math.sqrt(x))


def _in_geofence(data):
    lat, lon = data.get("lat"), data.get("lon")
    if lat is None or lon is None:
        return True
    return _haversine_m(lat, lon, GEOFENCE_LAT, GEOFENCE_LON) <= GEOFENCE_KM * 1000.0


# ---------------- MQTT 수신 ----------------
def on_message(client, userdata, msg):
    try:
        ship_id = msg.topic.split("/")[1]
        data = json.loads(msg.payload.decode())
    except Exception:
        return
    if SHIP_WHITELIST and ship_id not in SHIP_WHITELIST:
        return          # [대책 ④] 미등록 선박(유령선) 보고 차단
    if GEOFENCE_KM > 0 and not _in_geofence(data):
        return          # [대책 ⑥-a] 작전구역 밖(보고 위조) 거부
    with lock:
        latest[ship_id] = data
        received_at[ship_id] = time.time()


def on_connect(client, userdata, flags, reason_code, properties):
    client.subscribe("ship/+/status")
    print("[radar] MQTT connected, subscribed ship/+/status", flush=True)


def mqtt_thread(host=BROKER_HOST, port=BROKER_PORT, tag=""):
    c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    c.on_message = on_message
    c.on_connect = on_connect
    while True:
        try:
            c.connect(host, port, 60)
            c.loop_forever()
        except Exception as e:
            print(f"[radar] MQTT{tag} 재연결 대기: {e}", flush=True)
            time.sleep(2)


# ---------------- 암초 방송 (레이더 → 배) ----------------
# 레이더가 탐지한 암초(type=rock)를 MQTT로 각 배에 알려준다.
# 제어기는 이 방송을 받아 암초를 회피한다. 통신 교란으로 방송이 끊기면
# 배는 암초를 인지하지 못한다 (통신 중계 계층 공격과 연결되는 지점).
HAZARD_TOPIC = os.environ.get("HAZARD_TOPIC", "nav/hazards")
HAZARD_PERIOD = float(os.environ.get("HAZARD_PERIOD", "2"))   # 방송 주기(초)


def hazard_publisher():
    pub = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    while True:
        try:
            pub.connect(BROKER_HOST, BROKER_PORT, 60)
            pub.loop_start()
            print(f"[radar] 암초 방송 시작 → {HAZARD_TOPIC} ({HAZARD_PERIOD:g}s 주기)", flush=True)
            break
        except Exception:
            time.sleep(1)
    while True:
        obs = load_obstacles()
        reefs = [{"name": p.get("name"), "lat": p.get("lat"), "lon": p.get("lon"),
                  "radius_m": p.get("radius_m", 100)}
                 for p in obs.get("points", []) if p.get("type") == "rock"]
        land = [{"name": g.get("name"), "poly": g.get("poly", [])}
                for g in obs.get("land", [])]
        payload = json.dumps({"reefs": reefs, "land": land,
                              "ts": time.time(), "source": "radar"})
        try:
            pub.publish(HAZARD_TOPIC, payload, retain=True)   # 늦게 접속한 배도 즉시 받도록 retain
        except Exception as e:
            print(f"[radar] 암초 방송 실패: {e}", flush=True)
        time.sleep(HAZARD_PERIOD)


# ---------------- 장애물 파일 (수정하면 자동 반영) ----------------
_obs_cache = {"mtime": None, "data": {"land": [], "points": [], "vessels": []}}


def load_obstacles():
    try:
        mtime = os.path.getmtime(OBSTACLES_FILE)
    except OSError:
        return _obs_cache["data"]
    if mtime != _obs_cache["mtime"]:
        try:
            with open(OBSTACLES_FILE, encoding="utf-8") as f:
                data = json.load(f)
            _obs_cache["data"] = {
                "land": data.get("land", []),
                "points": data.get("points", []),
                "vessels": data.get("vessels", []),
            }
            _obs_cache["mtime"] = mtime
            print(f"[radar] 장애물 파일 로드: 육지 {len(_obs_cache['data']['land'])}, "
                  f"점 {len(_obs_cache['data']['points'])}, "
                  f"미식별 선박 {len(_obs_cache['data']['vessels'])}", flush=True)
        except Exception as e:
            print(f"[radar] obstacles.json 읽기 실패 (이전 값 유지): {e}", flush=True)
    return _obs_cache["data"]


# ---------------- 미식별 선박 (정해진 항로를 왕복·순환) ----------------
def _dist_m(a, b):
    lat0 = math.radians((a[0] + b[0]) / 2)
    dn = math.radians(b[0] - a[0]) * EARTH_R
    de = math.radians(b[1] - a[1]) * EARTH_R * math.cos(lat0)
    return math.hypot(dn, de)


def _bearing(a, b):
    lat0 = math.radians((a[0] + b[0]) / 2)
    dn = b[0] - a[0]
    de = (b[1] - a[1]) * math.cos(lat0)
    return (math.degrees(math.atan2(de, dn)) + 360) % 360


def vessel_states(vessels, now):
    out = []
    sim_t = (now - T0) * SIM_SPEED
    for v in vessels:
        track = v.get("track") or []
        if len(track) < 2:
            continue
        pts = list(track) + [track[0]]          # 마지막 점 → 첫 점으로 돌아와 순환
        segs = [_dist_m(pts[i], pts[i + 1]) for i in range(len(pts) - 1)]
        total = sum(segs)
        if total <= 0:
            continue
        speed = float(v.get("speed", 5))
        d = (speed * KN_TO_MS * sim_t + float(v.get("offset_m", 0))) % total
        for i, s in enumerate(segs):
            if d <= s or i == len(segs) - 1:
                f = d / s if s > 0 else 0
                a, b = pts[i], pts[i + 1]
                out.append({
                    "id": v.get("id", f"T{len(out) + 1}"),
                    "name": v.get("name", "미식별 선박"),
                    "lat": a[0] + (b[0] - a[0]) * f,
                    "lon": a[1] + (b[1] - a[1]) * f,
                    "heading": round(_bearing(a, b), 1),
                    "speed": speed,
                    "size": v.get("size", "small"),
                })
                break
            d -= s
    return out


# ---------------- 웹 ----------------
@app.route("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


@app.route("/api/radar")
def api_radar():
    now = time.time()
    obs = load_obstacles()
    with lock:
        ships = []
        for ship_id, s in latest.items():
            item = {k: s.get(k) for k in ("lat", "lon", "heading", "speed", "mode", "rudder", "rpm")}
            item["ship_id"] = ship_id
            item["age"] = round(now - received_at.get(ship_id, 0), 1)
            ships.append(item)
    return jsonify({
        "ships": ships,
        "vessels": vessel_states(obs["vessels"], now),
        "land": obs["land"],
        "points": obs["points"],
        "default_own": DEFAULT_OWN,
        "sim_speed": SIM_SPEED,
        "server_time": now,
    })


if __name__ == "__main__":
    threading.Thread(target=mqtt_thread, daemon=True).start()
    if BROKER2_HOST:
        threading.Thread(target=mqtt_thread,
                         kwargs={"host": BROKER2_HOST, "port": BROKER2_PORT, "tag": "(broker2)"},
                         daemon=True).start()
        print(f"[radar] [대책 ⑥ 망 분리] 보조 브로커 구독: {BROKER2_HOST}:{BROKER2_PORT}", flush=True)
    threading.Thread(target=hazard_publisher, daemon=True).start()
    load_obstacles()
    print(f"[radar] 레이더 화면 http://localhost:{PORT}", flush=True)
    app.run(host="0.0.0.0", port=PORT)
