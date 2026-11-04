"""
자율운항 제어기
- 센서(NMEA)를 UDP로 수신해 현재 위치를 파악한다.
- 목표 지점까지의 방향을 계산해 간단한 타각(rudder) 명령을 만든다.
- 타각을 조타 서버(Modbus 레지스터)에 쓴다.
- 현재 상태를 MQTT로 ROC에 보고한다.
이 뼈대에서는 '목표 방향으로 틀기'까지만 구현한다.
충돌회피(COLREG)는 2차 발표 때 확장한다.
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

# 목표 지점 (여기로 향하도록 조타한다)
TARGET_LAT = 37.4700
TARGET_LON = 126.5600

state = {"lat": None, "lon": None, "rudder": 0}


def bearing(lat1, lon1, lat2, lon2):
    """두 지점 사이의 방위각(도)."""
    dlon = math.radians(lon2 - lon1)
    y = math.sin(dlon) * math.cos(math.radians(lat2))
    x = (math.cos(math.radians(lat1)) * math.sin(math.radians(lat2))
         - math.sin(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.cos(dlon))
    return (math.degrees(math.atan2(y, x)) + 360) % 360


def nmea_listener():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("0.0.0.0", NMEA_PORT))
    print(f"[controller] NMEA listening on {NMEA_PORT}", flush=True)
    while True:
        data, _ = sock.recvfrom(1024)
        try:
            msg = pynmea2.parse(data.decode().strip())
            if hasattr(msg, "latitude") and msg.latitude:
                state["lat"] = msg.latitude
                state["lon"] = msg.longitude
        except Exception:
            pass


threading.Thread(target=nmea_listener, daemon=True).start()

# MQTT 연결 (ROC 보고용)
mqttc = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
for _ in range(10):
    try:
        mqttc.connect(BROKER_HOST, BROKER_PORT, 60)
        break
    except Exception:
        time.sleep(2)
mqttc.loop_start()

print("[controller] start", flush=True)

while True:
    time.sleep(1)
    if state["lat"] is None:
        continue

    brg = bearing(state["lat"], state["lon"], TARGET_LAT, TARGET_LON)
    # 아주 단순한 타각 산출: 목표 방위를 그대로 타각 레지스터에 반영
    rudder = int(brg)
    state["rudder"] = rudder

    # 조타 서버(Modbus)에 타각 쓰기
    try:
        client = ModbusTcpClient(STEERING_HOST, port=STEERING_PORT)
        if client.connect():
            client.write_register(0, rudder)   # 레지스터 0 = 타각
            client.close()
    except Exception as e:
        print(f"[controller] modbus error: {e}", flush=True)

    # ROC에 상태 보고
    report = {
        "lat": round(state["lat"], 5),
        "lon": round(state["lon"], 5),
        "bearing_to_target": round(brg, 1),
        "rudder": rudder,
    }
    mqttc.publish("ship/ship_a/status", json.dumps(report))
    print(f"[controller] {report}", flush=True)
