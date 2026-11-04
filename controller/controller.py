"""
자율운항 제어기
--------------
1) 센서의 NMEA(GGA/RMC/HDT)를 UDP로 받아 현재 위치·속력·선수방위를 안다.
2) 경유지(waypoint) 목록을 순서대로 돌며, 다음 경유지 방향을 계산한다.
3) '가야 할 방향 - 지금 방향' 오차에 비례해 타각을 정한다. (P 제어, ±35°)
4) 타각과 rpm을 조타 서버(Modbus 레지스터 0, 1)에 쓴다.
5) 상태를 MQTT로 ROC에 보고한다.

레지스터 규칙
  0 = 타각(도). +는 우현(오른쪽), -는 좌현(왼쪽). 음수는 2의 보수로 저장.
  1 = 추진 rpm. 1200 ≈ 12노트.

충돌회피(COLREG)는 다음 단계에서 이 파일에 확장한다.
"""
import os
import math
import time
import socket
import threading
import json

import pynmea2
from pymodbus.client import ModbusTcpClient
import paho.mqtt.client as mqtt

NMEA_PORT = int(os.environ.get("NMEA_PORT", "10110"))
STEERING_HOST = os.environ.get("STEERING_HOST", "steering")
STEERING_PORT = int(os.environ.get("STEERING_PORT", "5020"))
BROKER_HOST = os.environ.get("BROKER_HOST", "broker")
BROKER_PORT = int(os.environ.get("BROKER_PORT", "1883"))
SHIP_ID = os.environ.get("SHIP_ID", "ship_a")

# 경유지: 경기만 해상의 사각형 순찰 경로 (위도, 경도). 마지막 다음엔 처음으로 돌아감
WAYPOINTS = [
    (37.3300, 126.3300),
    (37.3300, 126.4000),
    (37.2900, 126.4000),
    (37.2900, 126.3300),
]
ARRIVAL_RADIUS_M = 150     # 이 거리 안에 들어오면 도착으로 보고 다음 경유지로
KP = 1.0                   # 방위 오차 1도당 타각 1도
MAX_RUDDER = 35
CRUISE_RPM = 1200
TICK = 0.5

state = {"lat": None, "lon": None, "heading": None, "speed": 0.0}


# ---------------- 계산 도우미 ----------------
def haversine_m(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371000 * math.asin(math.sqrt(a))


def bearing(lat1, lon1, lat2, lon2):
    """lat1,lon1 에서 lat2,lon2 를 바라보는 방위(0=북, 90=동)."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


def angle_diff(target, current):
    """두 방위의 차이를 -180~+180으로. +면 오른쪽으로 돌아야 함."""
    return (target - current + 180) % 360 - 180


def to_unsigned(v):
    return v & 0xFFFF


# ---------------- 센서 수신 ----------------
def nmea_listener():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("0.0.0.0", NMEA_PORT))
    print(f"[controller] NMEA listening on udp/{NMEA_PORT}", flush=True)
    while True:
        data, _ = sock.recvfrom(1024)
        for line in data.decode(errors="ignore").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                msg = pynmea2.parse(line)
            except Exception:
                continue
            kind = msg.sentence_type
            if kind in ("GGA", "RMC") and msg.latitude:
                state["lat"] = msg.latitude
                state["lon"] = msg.longitude
            if kind == "RMC" and msg.spd_over_grnd is not None:
                state["speed"] = float(msg.spd_over_grnd)
            if kind == "HDT" and msg.heading is not None:
                state["heading"] = float(msg.heading)


threading.Thread(target=nmea_listener, daemon=True).start()

# ---------------- 연결 ----------------
mqttc = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
for _ in range(30):
    try:
        mqttc.connect(BROKER_HOST, BROKER_PORT, 60)
        break
    except Exception:
        time.sleep(1)
mqttc.loop_start()

modbus = ModbusTcpClient(STEERING_HOST, port=STEERING_PORT)

print("[controller] start", flush=True)

# ---------------- 제어 루프 ----------------
wp_index = 0
tick = 0
while True:
    time.sleep(TICK)
    if state["lat"] is None or state["heading"] is None:
        continue

    tgt_lat, tgt_lon = WAYPOINTS[wp_index]
    dist = haversine_m(state["lat"], state["lon"], tgt_lat, tgt_lon)
    if dist < ARRIVAL_RADIUS_M:
        wp_index = (wp_index + 1) % len(WAYPOINTS)
        print(f"[controller] 경유지 도착 → 다음 경유지 #{wp_index}", flush=True)
        tgt_lat, tgt_lon = WAYPOINTS[wp_index]
        dist = haversine_m(state["lat"], state["lon"], tgt_lat, tgt_lon)

    brg = bearing(state["lat"], state["lon"], tgt_lat, tgt_lon)
    err = angle_diff(brg, state["heading"])
    rudder = int(round(max(-MAX_RUDDER, min(MAX_RUDDER, KP * err))))

    # 조타 서버(Modbus)에 [타각, rpm] 쓰기
    try:
        if not modbus.connected:
            modbus.connect()
        modbus.write_registers(0, [to_unsigned(rudder), CRUISE_RPM])
    except Exception as e:
        print(f"[controller] modbus error: {e}", flush=True)

    # ROC에 상태 보고
    report = {
        "ship_id": SHIP_ID,
        "lat": round(state["lat"], 6),
        "lon": round(state["lon"], 6),
        "heading": round(state["heading"], 1),
        "speed": round(state["speed"], 1),
        "rudder": rudder,
        "rpm": CRUISE_RPM,
        "wp_index": wp_index,
        "bearing_to_target": round(brg, 1),
        "dist_to_target_m": int(dist),
        "waypoints": WAYPOINTS,
        "ts": time.time(),
    }
    mqttc.publish(f"ship/{SHIP_ID}/status", json.dumps(report))

    tick += 1
    if tick % 2 == 0:
        print(f"[controller] wp#{wp_index} {int(dist)}m  brg {brg:5.1f}  "
              f"hdg {state['heading']:5.1f}  err {err:+6.1f}  → rudder {rudder:+d}",
              flush=True)
