"""
육상원격운항센터(ROC) 대시보드 서버
---------------------------------
- MQTT로 선박 상태(ship/<id>/status)를 구독해 최신 상태를 보관한다.
- http://localhost:8080 에서 지도 기반 관제 화면(static/index.html)을 보여준다.
- 화면은 /api/state 를 0.5초마다 불러 배 위치·항적·타각을 갱신한다.
- 여러 척이 같은 브로커에 보고하면 자동으로 모두 표시된다.
"""
import os
import json
import time
import threading

import paho.mqtt.client as mqtt
from flask import Flask, jsonify, send_from_directory

BROKER_HOST = os.environ.get("BROKER_HOST", "broker")
BROKER_PORT = int(os.environ.get("BROKER_PORT", "1883"))

latest = {}          # ship_id -> 마지막 상태
received_at = {}     # ship_id -> ROC가 마지막으로 받은 시각
lock = threading.Lock()

app = Flask(__name__, static_folder="static")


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


threading.Thread(target=mqtt_thread, daemon=True).start()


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


if __name__ == "__main__":
    print("[roc] dashboard on http://localhost:8080", flush=True)
    app.run(host="0.0.0.0", port=8080)
