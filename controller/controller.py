"""
자율운항 제어기
--------------
1) 센서의 NMEA(GGA/RMC/HDT)를 UDP로 받아 현재 위치·속력·선수방위를 안다.
2) 운항 모드에 따라 목표를 정한다.
     auto  : 경유지(waypoint) 목록을 순서대로 순찰
     goto  : ROC가 지정한 한 지점으로 이동 (도착하면 자동 정지)
     stop  : 긴급정지 (rpm 0, 타각 0)
3) '가야 할 방향 - 지금 방향' 오차에 비례해 타각을 정한다. (P 제어, ±35°)
4) 타각과 rpm을 조타 서버(Modbus 레지스터 0, 1)에 쓴다.
5) 상태를 MQTT로 ROC에 보고한다.
6) ROC가 보내는 원격 명령(ship/<id>/command)을 구독해 모드를 바꾼다.

레지스터 규칙
  0 = 타각(도). +는 우현(오른쪽), -는 좌현(왼쪽). 음수는 2의 보수로 저장.
  1 = 추진 rpm. 1200 ≈ 12노트.

보안 메모
  원격 명령도 MQTT(익명 허용)로 들어온다. 인증이 없으므로,
  같은 브로커에 붙을 수 있는 공격자는 ROC와 똑같은 명령을 보내 배를 탈취할 수 있다. (3차 발표)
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
ARRIVAL_RADIUS_M = 150     # 이 거리 안에 들어오면 도착으로 봄
KP = 1.0                   # 방위 오차 1도당 타각 1도
MAX_RUDDER = 35
CRUISE_RPM = 1200
TICK = 0.5

state = {"lat": None, "lon": None, "heading": None, "speed": 0.0}

# 운항 명령 상태 (ROC/공격자가 MQTT로 바꾼다)
cmd_lock = threading.Lock()
command = {"mode": "auto", "goto": None, "source": "init"}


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


# ---------------- 원격 명령 수신 ----------------
def on_command(client, userdata, msg):
    try:
        data = json.loads(msg.payload.decode())
    except Exception:
        return
    c = data.get("cmd")
    src = data.get("source", "unknown")
    with cmd_lock:
        if c == "stop":
            command["mode"] = "stop"
            command["source"] = src
        elif c == "resume":
            command["mode"] = "auto"
            command["source"] = src
        elif c == "goto" and "lat" in data and "lon" in data:
            command["mode"] = "goto"
            command["goto"] = (float(data["lat"]), float(data["lon"]))
            command["source"] = src
        else:
            return
    print(f"[controller] 원격 명령 수신 ({src}): {c} {data.get('lat','')} {data.get('lon','')}",
          flush=True)


def on_connect(client, userdata, flags, reason_code, properties):
    topic = f"ship/{SHIP_ID}/command"
    client.subscribe(topic)
    print(f"[controller] 명령 구독: {topic}", flush=True)


# ---------------- 연결 ----------------
mqttc = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
mqttc.on_connect = on_connect
mqttc.on_message = on_command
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

    with cmd_lock:
        mode = command["mode"]
        goto = command["goto"]
        source = command["source"]

    rpm = CRUISE_RPM
    tgt_lat = tgt_lon = None
    dist = 0.0

    if mode == "stop":
        # 긴급정지: 추진 끄고 타 중앙
        rudder = 0
        rpm = 0
    else:
        if mode == "goto" and goto is not None:
            tgt_lat, tgt_lon = goto
            dist = haversine_m(state["lat"], state["lon"], tgt_lat, tgt_lon)
            if dist < ARRIVAL_RADIUS_M:
                # 목적지 도착 → 자동 정지
                with cmd_lock:
                    command["mode"] = "stop"
                print(f"[controller] 목적지 도착 → 정지", flush=True)
                rudder = 0
                rpm = 0
                tgt_lat = tgt_lon = None
                mode = "stop"
        else:  # auto: 경유지 순찰
            mode = "auto"
            tgt_lat, tgt_lon = WAYPOINTS[wp_index]
            dist = haversine_m(state["lat"], state["lon"], tgt_lat, tgt_lon)
            if dist < ARRIVAL_RADIUS_M:
                wp_index = (wp_index + 1) % len(WAYPOINTS)
                print(f"[controller] 경유지 도착 → 다음 경유지 #{wp_index}", flush=True)
                tgt_lat, tgt_lon = WAYPOINTS[wp_index]
                dist = haversine_m(state["lat"], state["lon"], tgt_lat, tgt_lon)

        if tgt_lat is not None:
            brg = bearing(state["lat"], state["lon"], tgt_lat, tgt_lon)
            err = angle_diff(brg, state["heading"])
            rudder = int(round(max(-MAX_RUDDER, min(MAX_RUDDER, KP * err))))
        else:
            rudder = 0

    # 조타 서버(Modbus)에 [타각, rpm] 쓰기
    try:
        if not modbus.connected:
            modbus.connect()
        modbus.write_registers(0, [to_unsigned(rudder), rpm])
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
        "rpm": rpm,
        "mode": mode,
        "cmd_source": source,
        "wp_index": wp_index,
        "target": [tgt_lat, tgt_lon] if tgt_lat is not None else None,
        "dist_to_target_m": int(dist),
        "waypoints": WAYPOINTS,
        "ts": time.time(),
    }
    mqttc.publish(f"ship/{SHIP_ID}/status", json.dumps(report))

    tick += 1
    if tick % 2 == 0:
        print(f"[controller] mode={mode} {int(dist)}m  "
              f"hdg {state['heading']:5.1f}  → rudder {rudder:+d}  rpm {rpm}",
              flush=True)
