"""
육상원격운항센터(ROC) 대시보드 서버
---------------------------------
- MQTT로 선박 상태(ship/<id>/status)를 구독해 최신 상태를 보관한다.
- http://localhost:8080 에서 지도 기반 관제 화면(static/index.html)을 보여준다.
- 화면은 /api/state 를 0.5초마다 불러 배 위치·항적·타각을 갱신한다.
- 화면의 조종 패널은 /api/command 로 명령을 보내고, 서버가 MQTT(ship/<id>/command)로 발행한다.
  → 운항자가 정박지의 배를 출항·귀항시키고, 지도를 클릭해 목적지를 바꾸거나, 긴급정지시킬 수 있다.
- 배가 켜져서 MQTT로 보고를 시작하면 화면에 자동으로 나타난다. (선착장의 배가 ROC에 접속하는 것)
"""
import os
import json
import time
import threading

import paho.mqtt.client as mqtt
from flask import Flask, jsonify, request, send_from_directory

BROKER_HOST = os.environ.get("BROKER_HOST", "broker")
BROKER_PORT = int(os.environ.get("BROKER_PORT", "1883"))
OBSTACLES_PATH = os.environ.get("OBSTACLES_PATH", "/app/obstacles.json")

# 암초 등 해상 장애물 파일(레이더와 공유). 저장하면 재빌드 없이 지도에 반영(핫리로드).
_obs_cache = {"mtime": 0, "data": {"points": [], "land": []}}


def load_obstacles():
    try:
        m = os.path.getmtime(OBSTACLES_PATH)
    except OSError:
        return _obs_cache["data"]          # 파일이 없으면 빈 값 유지
    if m != _obs_cache["mtime"]:
        try:
            with open(OBSTACLES_PATH, encoding="utf-8") as f:
                raw = json.load(f)
            _obs_cache["data"] = {"points": raw.get("points", []),
                                  "land": raw.get("land", [])}
            _obs_cache["mtime"] = m
        except Exception as e:
            print(f"[roc] obstacles 읽기 실패: {e}", flush=True)
    return _obs_cache["data"]

latest = {}          # ship_id -> 마지막 상태
received_at = {}     # ship_id -> ROC가 마지막으로 받은 시각
lock = threading.Lock()

app = Flask(__name__, static_folder="static")

# 명령 발행용 MQTT 클라이언트 (구독용과 분리)
pub = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)


def on_message(client, userdata, msg):
    try:
        ship_id = msg.topic.split("/")[1]
        data = json.loads(msg.payload.decode())
    except Exception:
        return
    with lock:
        latest[ship_id] = data
        received_at[ship_id] = time.time()


def on_connect(client, userdata, flags, reason_code, properties):
    client.subscribe("ship/+/status")
    print("[roc] MQTT connected, subscribed ship/+/status", flush=True)


def mqtt_thread():
    c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    c.on_message = on_message
    c.on_connect = on_connect
    while True:
        try:
            c.connect(BROKER_HOST, BROKER_PORT, 60)
            c.loop_forever()
        except Exception as e:
            print(f"[roc] MQTT 재연결 대기: {e}", flush=True)
            time.sleep(2)


def start_publisher():
    for _ in range(30):
        try:
            pub.connect(BROKER_HOST, BROKER_PORT, 60)
            pub.loop_start()
            print("[roc] 명령 발행 클라이언트 준비 완료", flush=True)
            return
        except Exception:
            time.sleep(1)
    print("[roc] 명령 발행 클라이언트 연결 실패", flush=True)


threading.Thread(target=mqtt_thread, daemon=True).start()
start_publisher()


@app.route("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


@app.route("/api/state")
def api_state():
    now = time.time()
    with lock:
        ships = []
        for ship_id, s in latest.items():
            item = dict(s)
            item["ship_id"] = ship_id
            item["age"] = round(now - received_at.get(ship_id, 0), 1)  # 마지막 수신 후 경과(초)
            ships.append(item)
    return jsonify({"ships": ships, "server_time": now})


@app.route("/api/obstacles")
def api_obstacles():
    """암초 등 해상 장애물(지도에 표시). 레이더와 같은 obstacles.json에서 읽는다."""
    return jsonify(load_obstacles())


@app.route("/api/command", methods=["POST"])
def api_command():
    """화면 조종 패널 → MQTT 명령 발행. cmd: depart|return|goto|stop"""
    data = request.get_json(force=True, silent=True) or {}
    ship_id = data.get("ship_id", "ship_a")
    cmd = data.get("cmd")
    if cmd not in ("depart", "return", "goto", "stop", "resume"):
        return jsonify({"ok": False, "error": "unknown cmd"}), 400

    payload = {"cmd": cmd, "source": "ROC"}
    if cmd == "goto":
        try:
            payload["lat"] = float(data["lat"])
            payload["lon"] = float(data["lon"])
        except Exception:
            return jsonify({"ok": False, "error": "goto needs lat/lon"}), 400

    pub.publish(f"ship/{ship_id}/command", json.dumps(payload))
    print(f"[roc] 명령 발행 → {ship_id}: {payload}", flush=True)
    return jsonify({"ok": True, "sent": payload})


if __name__ == "__main__":
    print("[roc] dashboard on http://localhost:8080", flush=True)
    app.run(host="0.0.0.0", port=8080)
