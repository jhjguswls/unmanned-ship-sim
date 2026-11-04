"""
육상원격운항센터(ROC) 대시보드
- MQTT로 선박 상태를 구독해 최신 상태를 보관한다.
- http://localhost:8080 에서 선박들의 현재 위치·타각을 보여준다.
- 2차 발표에서 원격 명령(정지·경로변경) 버튼을 추가할 수 있다.
"""
import os
import json
import threading

import paho.mqtt.client as mqtt
from flask import Flask

BROKER_HOST = os.environ.get("BROKER_HOST", "broker")
BROKER_PORT = int(os.environ.get("BROKER_PORT", "1883"))

latest = {}  # ship_id -> status dict

app = Flask(__name__)


def on_message(client, userdata, msg):
    try:
        ship_id = msg.topic.split("/")[1]
        latest[ship_id] = json.loads(msg.payload.decode())
    except Exception:
        pass


def mqtt_thread():
    c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    c.on_message = on_message
    c.connect(BROKER_HOST, BROKER_PORT, 60)
    c.subscribe("ship/+/status")
    c.loop_forever()


threading.Thread(target=mqtt_thread, daemon=True).start()


@app.route("/")
def index():
    rows = ""
    for ship_id, s in latest.items():
        rows += (
            f"<tr><td>{ship_id}</td><td>{s.get('lat')}</td>"
            f"<td>{s.get('lon')}</td><td>{s.get('rudder')}&deg;</td></tr>"
        )
    if not rows:
        rows = "<tr><td colspan=4>아직 수신된 선박 없음…</td></tr>"
    return f"""<!doctype html>
<html><head><meta charset="utf-8"><title>ROC</title>
<meta http-equiv="refresh" content="1">
<style>body{{font-family:sans-serif;padding:24px}}
table{{border-collapse:collapse}}td,th{{border:1px solid #ccc;padding:6px 14px}}</style>
</head><body>
<h2>육상원격운항센터 (ROC)</h2>
<table><tr><th>선박</th><th>위도</th><th>경도</th><th>타각</th></tr>
{rows}</table>
</body></html>"""


app.run(host="0.0.0.0", port=8080)
