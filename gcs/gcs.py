"""
육상 GCS (Ground Control Station) — localhost:8082
--------------------------------------------------
육상에서 레이더·신호로 선박 상태와 GPS 무결성을 직접 확인하는 관제 화면.
8080(ROC 지도)·8081(선박 레이더)과 달리, 이 화면의 핵심은 'GPS 무결성 교차검증'이다.

두 위치를 독립적으로 받아 비교한다.
  1) 보고 위치  : MQTT ship/<id>/status  — 배(제어기)가 '보고한' 위치. GPS 스푸핑되면 가짜.
  2) 실제 위치  : 센서의 NMEA(UDP)        — 육상 레이더/수신기가 본 '실제' 위치(ground truth).
                 센서의 OpenCPN 출력을 이 GCS로 돌려 받는다(docker-compose 참고).
                 GPS 스푸핑은 '제어기'의 NMEA 입력을 노리므로, 센서가 GCS로 보내는 실제 위치는
                 오염되지 않는다 → 두 위치의 차이(Δ)로 스푸핑을 탐지한다.

판정: Δ(보고, 실제)가 GPS_THRESHOLD_M 이내면 '정상', 넘으면 '불일치(GPS 스푸핑 의심)'.

※ 보안 메모: 이 교차검증이 ① GPS 스푸핑의 대책(레이더 교차 검증)을 '탐지' 수준에서 구현한 것이다.
"""
import os
import json
import math
import time
import socket
import threading

import paho.mqtt.client as mqtt
from flask import Flask, jsonify, send_from_directory

BROKER_HOST = os.environ.get("BROKER_HOST", "broker")
BROKER_PORT = int(os.environ.get("BROKER_PORT", "1883"))
BROKER2_HOST = os.environ.get("BROKER2_HOST", "").strip()   # [대책 ⑥ 망 분리] 보조 브로커(있으면 같이 구독)
BROKER2_PORT = int(os.environ.get("BROKER2_PORT", "1883"))
PORT = int(os.environ.get("GCS_PORT", "8082"))
GPS_THRESHOLD_M = float(os.environ.get("GPS_THRESHOLD_M", "150"))   # 이 거리 넘으면 '불일치'
STALE_SEC = float(os.environ.get("STALE_SEC", "10"))               # 보고 두절 판정(초)
# 어느 UDP 포트가 어느 배의 실제 위치(NMEA)인지. 예: "ship_a:12001,ship_b:12002"
SHIP_PORTS = os.environ.get("SHIP_PORTS", "ship_a:12001,ship_b:12002")

EARTH_R = 6371000.0

reported = {}       # ship_id -> 마지막 보고 상태(dict)
reported_at = {}    # ship_id -> 보고 수신 시각
truth = {}          # ship_id -> {lat,lon,sog,cog,heading,t}  (센서 NMEA = 실제 위치)
lock = threading.Lock()

app = Flask(__name__, static_folder="static")


def haversine_m(a, b, c, d):
    p1, p2 = math.radians(a), math.radians(c)
    dp, dl = p2 - p1, math.radians(d - b)
    x = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_R * math.asin(math.sqrt(x))


# ---------------- 보고 위치: MQTT 구독 ----------------
def on_message(client, userdata, msg):
    try:
        ship_id = msg.topic.split("/")[1]
        data = json.loads(msg.payload.decode())
    except Exception:
        return
    with lock:
        reported[ship_id] = data
        reported_at[ship_id] = time.time()


def on_connect(client, userdata, flags, reason_code, properties):
    client.subscribe("ship/+/status")
    print("[gcs] MQTT 연결 — ship/+/status 구독 (보고 위치)", flush=True)


def mqtt_thread(host=BROKER_HOST, port=BROKER_PORT, tag=""):
    c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=("gcs" if not tag else "gcs2"))
    c.on_message = on_message
    c.on_connect = on_connect
    while True:
        try:
            c.connect(host, port, 60)
            c.loop_forever()
        except Exception as e:
            print(f"[gcs] MQTT{tag} 재연결 대기: {e}", flush=True)
            time.sleep(2)


# ---------------- 실제 위치: 센서 NMEA(UDP) 수신 ----------------
def _nmea_ll(val, hemi):
    """ddmm.mmmm → 십진도."""
    if not val:
        return None
    v = float(val)
    deg = int(v // 100)
    minutes = v - deg * 100
    dd = deg + minutes / 60.0
    if hemi in ("S", "W"):
        dd = -dd
    return dd


def _checksum_ok(line):
    if "*" not in line:
        return True
    body, cs = line[1:].split("*", 1)
    calc = 0
    for ch in body:
        calc ^= ord(ch)
    try:
        return calc == int(cs[:2], 16)
    except ValueError:
        return True


def parse_nmea(line, cur):
    """GPRMC(위치·SOG·COG)·GPGGA(위치)·HEHDT(선수방위)를 cur 상태에 반영."""
    line = line.strip()
    if not line.startswith("$") or not _checksum_ok(line):
        return cur
    f = line.split("*")[0].split(",")
    typ = f[0][3:] if len(f[0]) >= 6 else f[0]
    try:
        if typ == "RMC" and len(f) >= 9 and f[2] == "A":
            cur["lat"] = _nmea_ll(f[3], f[4]); cur["lon"] = _nmea_ll(f[5], f[6])
            cur["sog"] = float(f[7]) if f[7] else cur.get("sog", 0.0)
            cur["cog"] = float(f[8]) if f[8] else cur.get("cog", 0.0)
        elif typ == "GGA" and len(f) >= 6:
            cur["lat"] = _nmea_ll(f[2], f[3]); cur["lon"] = _nmea_ll(f[4], f[5])
        elif typ == "HDT" and len(f) >= 2 and f[1]:
            cur["heading"] = float(f[1])
    except (ValueError, IndexError):
        pass
    return cur


def udp_listener(ship_id, port):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("0.0.0.0", port))
    print(f"[gcs] 실제 위치 수신 대기: {ship_id} ← UDP {port} (센서 NMEA)", flush=True)
    cur = {}
    while True:
        try:
            data, _ = s.recvfrom(2048)
        except Exception:
            continue
        for line in data.decode(errors="ignore").splitlines():
            cur = parse_nmea(line, cur)
        if "lat" in cur and cur["lat"] is not None:
            with lock:
                truth[ship_id] = {**cur, "t": time.time()}


# ---------------- 웹 API ----------------
@app.route("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


@app.route("/api/gcs")
def api_gcs():
    now = time.time()
    with lock:
        ids = set(reported) | set(truth)
        out = []
        for sid in sorted(ids):
            rep = reported.get(sid, {})
            tr = truth.get(sid)
            age = round(now - reported_at.get(sid, 0), 1) if sid in reported_at else None
            rlat, rlon = rep.get("lat"), rep.get("lon")
            item = {
                "ship_id": sid,
                "lat": rlat, "lon": rlon,              # 보고 위치(GPS)
                "heading": rep.get("heading"), "sog": rep.get("speed"),
                "rudder": rep.get("rudder"), "rpm": rep.get("rpm"),
                "mode": rep.get("mode"), "cmd_source": rep.get("cmd_source"),
                "age": age, "link": (age is not None and age <= STALE_SEC),
                "truth_lat": tr.get("lat") if tr else None,
                "truth_lon": tr.get("lon") if tr else None,
                "truth_age": round(now - tr["t"], 1) if tr else None,
            }
            # GPS 무결성 판정
            if tr is None or tr.get("lat") is None:
                item["delta_m"] = None; item["integrity"] = "no_obs"       # 레이더 관측 없음
            elif rlat is None:
                item["delta_m"] = None; item["integrity"] = "no_report"
            else:
                d = haversine_m(rlat, rlon, tr["lat"], tr["lon"])
                item["delta_m"] = round(d)
                item["integrity"] = "ok" if d <= GPS_THRESHOLD_M else "bad"
            out.append(item)
    return jsonify({"ships": out, "threshold_m": GPS_THRESHOLD_M,
                    "stale_sec": STALE_SEC, "server_time": now})


if __name__ == "__main__":
    threading.Thread(target=mqtt_thread, daemon=True).start()
    if BROKER2_HOST:
        threading.Thread(target=mqtt_thread,
                         kwargs={"host": BROKER2_HOST, "port": BROKER2_PORT, "tag": "(broker2)"},
                         daemon=True).start()
        print(f"[gcs] [대책 ⑥ 망 분리] 보조 브로커 구독: {BROKER2_HOST}:{BROKER2_PORT}", flush=True)
    for pair in SHIP_PORTS.split(","):
        pair = pair.strip()
        if not pair:
            continue
        sid, port = pair.split(":")
        threading.Thread(target=udp_listener, args=(sid.strip(), int(port)), daemon=True).start()
    print(f"[gcs] 육상 GCS http://localhost:{PORT}  (GPS 임계 {GPS_THRESHOLD_M:g}m)", flush=True)
    app.run(host="0.0.0.0", port=PORT)
