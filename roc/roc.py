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
import math
import threading
import hmac
import hashlib
import uuid

import paho.mqtt.client as mqtt
from flask import Flask, jsonify, request, send_from_directory

BROKER_HOST = os.environ.get("BROKER_HOST", "broker")
BROKER_PORT = int(os.environ.get("BROKER_PORT", "1883"))
OBSTACLES_PATH = os.environ.get("OBSTACLES_PATH", "/app/obstacles.json")

# [대책 ④ 유령선] 등록 선박 화이트리스트. 설정하면 등록되지 않은 id의 보고를 무시(유령선 차단).
#   docker-compose 에서  SHIP_WHITELIST=ship_a,ship_b  로 켠다. 비우면(기본) 모두 허용 = 기존 동작.
SHIP_WHITELIST = [x.strip() for x in os.environ.get("SHIP_WHITELIST", "").split(",") if x.strip()]

# [대책 ⑥ 망 분리] 보조 브로커(broker2). 설정하면 주/보조 브로커를 모두 구독·발행한다.
#   docker-compose.segmented.yml 에서  BROKER2_HOST=broker2  로 켜다. 비우면(기본) 단일 브로커 = 기존 동작.
#   효과: 주 브로커가 교란·정지돼도 broker2에 붙은 선박은 ROC에서 계속 보인다 → 영향 선박 수↓
BROKER2_HOST = os.environ.get("BROKER2_HOST", "").strip()
BROKER2_PORT = int(os.environ.get("BROKER2_PORT", "1883"))

# [대책 ⑥-a 보고 위조] ROC 작전구역 지오펜스: 보고 위치가 작전구역 중심에서 GEOFENCE_KM 밖이면
#   '화면 밖'으로 보내는 위치 위조로 보고 거부한다(직전 정상 위치 유지 → 배가 안 사라짐).
#   0 이하면 끔(기본)=기존 동작. docker-compose.hardened.yml 에서 GEOFENCE_KM=100 으로 켠다.
#   절대 위치 검사라 정상 선박(작전구역 내)은 절대 안 걸리고, 시뮬 배속·발행주기와 무관하다.
#   화이트리스트/망분리로는 못 막는 '진짜 id 위치 위조'를 막는 대책.
GEOFENCE_KM = float(os.environ.get("GEOFENCE_KM", "0"))
GEOFENCE_LAT = float(os.environ.get("GEOFENCE_LAT", "37.30"))
GEOFENCE_LON = float(os.environ.get("GEOFENCE_LON", "126.38"))

# [대책 ③ 원격 명령 주입] 명령 서명: ROC가 내리는 모든 명령에 HMAC-SHA256 서명을 붙인다.
#   제어기는 COMMAND_KEY 가 맞는 서명만 수용(COMMAND_AUTH=1) → 익명 위조 명령을 거부.
#   docker-compose 에서 ROC·제어기에 같은 COMMAND_KEY 를 준다. 키 없으면 서명 생략(기존 동작).
COMMAND_KEY = os.environ.get("COMMAND_KEY", "").encode()

# [대책 ⑦ 관제국 침해] 관제 로그인: /api/command 호출에 토큰 인증을 요구한다.
#   ROC_AUTH=1 이면 유효한 X-ROC-Token 헤더가 없는 명령 호출을 401로 거부한다(1:N 무인증 호출 차단).
#   정상 운항자 대시보드에는 ROC가 토큰을 심어주므로 그대로 동작한다.
#   실행 중 토글은 /api/set_defense (실험 제어용, 전후 비교 측정) 로 한다.
ROC_AUTH = os.environ.get("ROC_AUTH", "0").lower() in ("1", "true", "on", "yes")
ROC_TOKEN = os.environ.get("ROC_TOKEN", "")


def _command_canonical(ship_id, d):
    """서명 대상 표준 문자열 — 제어기 verify_command 와 반드시 동일해야 한다."""
    lat = "" if d.get("lat") is None else f"{float(d['lat']):.6f}"
    lon = "" if d.get("lon") is None else f"{float(d['lon']):.6f}"
    return "|".join([ship_id, str(d.get("cmd", "")), lat, lon,
                     str(d.get("ts", "")), str(d.get("nonce", ""))])


def sign_payload(ship_id, payload):
    """payload 에 ts·nonce·sig 를 채워 서명한다(키 있을 때만)."""
    if not COMMAND_KEY:
        return payload
    payload["ts"] = round(time.time(), 3)
    payload["nonce"] = uuid.uuid4().hex
    payload["sig"] = hmac.new(COMMAND_KEY, _command_canonical(ship_id, payload).encode(),
                              hashlib.sha256).hexdigest()
    return payload


def _haversine_m(a, b, c, d):
    p1, p2 = math.radians(a), math.radians(c)
    x = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(d - b) / 2) ** 2
    return 2 * 6371000.0 * math.asin(math.sqrt(x))


def _accept_report(ship_id, data):
    """보고 위치가 작전구역(중심±GEOFENCE_KM) 안이면 승인, 밖이면 위조로 거부."""
    lat, lon = data.get("lat"), data.get("lon")
    if lat is None or lon is None:
        return True                      # 위치 없는 보고는 검사 대상 아님
    return _haversine_m(lat, lon, GEOFENCE_LAT, GEOFENCE_LON) <= GEOFENCE_KM * 1000.0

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
# [대책 ⑥ 망 분리] 보조 브로커용 발행 클라이언트(있을 때만). 명령을 양쪽 브로커로 보내 어느 쪽 배든 제어.
pub2 = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2) if BROKER2_HOST else None


def on_message(client, userdata, msg):
    try:
        ship_id = msg.topic.split("/")[1]
        data = json.loads(msg.payload.decode())
    except Exception:
        return
    if SHIP_WHITELIST and ship_id not in SHIP_WHITELIST:
        return          # [대책 ④] 등록되지 않은 선박(유령선) 보고 차단
    if GEOFENCE_KM > 0 and not _accept_report(ship_id, data):
        return          # [대책 ⑥-a] 작전구역 밖(보고 위조) 거부
    with lock:
        latest[ship_id] = data
        received_at[ship_id] = time.time()


def on_connect(client, userdata, flags, reason_code, properties):
    client.subscribe("ship/+/status")
    print("[roc] MQTT connected, subscribed ship/+/status", flush=True)


def mqtt_thread(host=BROKER_HOST, port=BROKER_PORT, tag=""):
    c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    c.on_message = on_message
    c.on_connect = on_connect
    while True:
        try:
            c.connect(host, port, 60)
            c.loop_forever()
        except Exception as e:
            print(f"[roc] MQTT{tag} 재연결 대기: {e}", flush=True)
            time.sleep(2)


def _connect_pub(client, host, port, label):
    for _ in range(30):
        try:
            client.connect(host, port, 60)
            client.loop_start()
            print(f"[roc] 명령 발행 클라이언트 준비 완료{label}", flush=True)
            return
        except Exception:
            time.sleep(1)
    print(f"[roc] 명령 발행 클라이언트 연결 실패{label}", flush=True)


def start_publisher():
    _connect_pub(pub, BROKER_HOST, BROKER_PORT, "")
    if pub2 is not None:
        _connect_pub(pub2, BROKER2_HOST, BROKER2_PORT, "(broker2)")


threading.Thread(target=mqtt_thread, daemon=True).start()
if BROKER2_HOST:
    threading.Thread(target=mqtt_thread,
                     kwargs={"host": BROKER2_HOST, "port": BROKER2_PORT, "tag": "(broker2)"},
                     daemon=True).start()
    print(f"[roc] [대책 ⑥ 망 분리] 보조 브로커 구독: {BROKER2_HOST}:{BROKER2_PORT}", flush=True)
start_publisher()


@app.route("/")
def index():
    # 관제 로그인: 로그인된 운항자 대시보드에 토큰을 심어 명령 헤더에 실어 보내게 한다
    with open(os.path.join(app.static_folder, "index.html"), encoding="utf-8") as f:
        html = f.read()
    return html.replace("__ROC_TOKEN__", ROC_TOKEN)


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


@app.route("/api/set_defense", methods=["POST"])
def api_set_defense():
    """실험 제어(인증 없음): 관제 로그인 대책 ON/OFF 토글 — 전후 비교 측정용."""
    global ROC_AUTH
    data = request.get_json(force=True, silent=True) or {}
    if "roc_auth" in data:
        ROC_AUTH = bool(data["roc_auth"])
        print(f"[roc] 관제 로그인 {'ON' if ROC_AUTH else 'OFF'} (set_defense)", flush=True)
    return jsonify({"ok": True, "roc_auth": ROC_AUTH})


@app.route("/api/command", methods=["POST"])
def api_command():
    """화면 조종 패널 → MQTT 명령 발행. cmd: depart|return|goto|stop"""
    data = request.get_json(force=True, silent=True) or {}

    # [대책 ⑦] 관제 로그인: 인증(토큰) 없는 명령 호출 거부 → 무인증 1:N 이탈 차단
    if ROC_AUTH:
        if not ROC_TOKEN or request.headers.get("X-ROC-Token", "") != ROC_TOKEN:
            print(f"[roc] ⛔ 관제 로그인: 인증 없는 명령 거부 (ship {data.get('ship_id')})", flush=True)
            return jsonify({"ok": False, "error": "unauthorized"}), 401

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

    sign_payload(ship_id, payload)          # [대책 ③] 명령 서명(키 있을 때)
    msg = json.dumps(payload)
    pub.publish(f"ship/{ship_id}/command", msg)
    if pub2 is not None:                       # [대책 ⑥ 망 분리] 양쪽 브로커로 발행
        pub2.publish(f"ship/{ship_id}/command", msg)
    print(f"[roc] 명령 발행 → {ship_id}: {payload}", flush=True)
    return jsonify({"ok": True, "sent": payload})


if __name__ == "__main__":
    print("[roc] dashboard on http://localhost:8080", flush=True)
    app.run(host="0.0.0.0", port=8080)
