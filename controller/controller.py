"""
자율운항 제어기
--------------
1) 센서의 NMEA(GGA/RMC/HDT)를 UDP로 받아 현재 위치·속력·선수방위를 안다.
2) 운항 모드에 따라 목표를 정한다.
     docked : 정박지에서 접안 대기 (시작 상태, rpm 0)
     auto   : 경유지(waypoint) 목록을 순서대로 순찰  ← ROC의 「출항」 명령
     goto   : ROC가 지정한 한 지점으로 이동 (도착하면 자동 정지)
     return : 정박지로 귀항 (도착하면 다시 접안 대기)
     stop   : 긴급정지 (rpm 0, 타각 0)
3) '가야 할 방향 - 지금 방향' 오차에 비례해 타각을 정한다. (P 제어, ±35°)
   목적지·정박지에 가까워지면 속력을 줄인다.
4) 타각과 rpm을 조타 서버(Modbus 레지스터 0, 1)에 쓴다.
5) 상태를 MQTT로 ROC에 보고한다. (ship/<id>/status)
6) ROC가 보내는 원격 명령(ship/<id>/command)을 구독해 모드를 바꾼다.

선박마다 다른 값(ID, 정박지, 순찰 경로)은 docker-compose.yml의 환경변수로 넣는다.

레지스터 규칙
  0 = 타각(도). +는 우현(오른쪽), -는 좌현(왼쪽). 음수는 2의 보수로 저장.
  1 = 추진 rpm. 1200 ≈ 12노트.

보안 메모
  원격 명령도 MQTT(익명 허용)로 들어온다. 인증이 없으므로,
  같은 브로커에 붙을 수 있는 공격자는 ROC와 똑같은 명령을 보내 배를 탈취할 수 있다.
  또한 목적지가 육지인지 등을 전혀 검사하지 않는다(명령 검증 부재). (3차 발표)
"""
import os
import math
import time
import socket
import threading
import json
import hmac
import hashlib

import pynmea2
from pymodbus.client import ModbusTcpClient
import paho.mqtt.client as mqtt

NMEA_PORT = int(os.environ.get("NMEA_PORT", "10110"))
STEERING_HOST = os.environ.get("STEERING_HOST", "steering")
STEERING_PORT = int(os.environ.get("STEERING_PORT", "5020"))
BROKER_HOST = os.environ.get("BROKER_HOST", "broker")
BROKER_PORT = int(os.environ.get("BROKER_PORT", "1883"))
SHIP_ID = os.environ.get("SHIP_ID", "ship_a")

# 정박지(선착장) 위치
HOME = (float(os.environ.get("HOME_LAT", "37.3100")),
        float(os.environ.get("HOME_LON", "126.3000")))
HOME_NAME = os.environ.get("HOME_NAME", "정박지")

# 순찰 경로 (위도, 경도). 환경변수 WAYPOINTS에 JSON으로 넣을 수 있다.
DEFAULT_WAYPOINTS = [
    (37.3300, 126.3300),
    (37.3300, 126.4000),
    (37.2900, 126.4000),
    (37.2900, 126.3300),
]
try:
    WAYPOINTS = [tuple(p) for p in json.loads(os.environ["WAYPOINTS"])]
except Exception:
    WAYPOINTS = DEFAULT_WAYPOINTS

ARRIVAL_RADIUS_M = 150     # 이 거리 안에 들어오면 도착으로 봄
SLOWDOWN_M = 800           # 목적지·정박지까지 이 거리부터 감속
MIN_APPROACH_RPM = 300     # 접근 중 최저 rpm (약 3노트)
KP = 1.0                   # 방위 오차 1도당 타각 1도
MAX_RUDDER = 35
CRUISE_RPM = 1200
TICK = 0.5

# ---------------- 암초 회피 설정 ----------------
# 레이더가 MQTT(nav/hazards)로 방송하는 암초를 받아 자동 회피한다.
# REEF_AVOIDANCE=0 이면 회피를 끈다(수민 형 실험 등 기존 거동 유지용 스위치).
# 통신이 끊겨(통신 교란) HAZARD_TIMEOUT 동안 방송을 못 받으면 '암초 미인지'가 되어
# 회피하지 못한다 → 통신 중계 계층 공격과 연결되는 지점.
REEF_AVOIDANCE = os.environ.get("REEF_AVOIDANCE", "0").lower() in ("1", "true", "on", "yes")
HAZARD_TOPIC = os.environ.get("HAZARD_TOPIC", "nav/hazards")
DETECT_RANGE_M = float(os.environ.get("DETECT_RANGE_M", "900"))   # 이 거리 안의 장애물만 본다
SAFE_CLEAR_M = float(os.environ.get("SAFE_CLEAR_M", "250"))       # 암초에서 유지할 최소 이격
LAND_CLEAR_M = float(os.environ.get("LAND_CLEAR_M", "350"))       # 육지(해안)에서 유지할 최소 이격
HAZARD_TIMEOUT = float(os.environ.get("HAZARD_TIMEOUT", "6"))     # 이 시간 넘게 방송 없으면 미인지

state = {"lat": None, "lon": None, "heading": None, "speed": 0.0}

# 운항 명령 상태 (ROC/공격자가 MQTT로 바꾼다)
cmd_lock = threading.Lock()
command = {"mode": os.environ.get("START_MODE", "docked"), "goto": None, "source": "init"}

# 레이더가 방송한 장애물 (nav/hazards 구독): 암초 + 육지
hazard_lock = threading.Lock()
hazard = {"reefs": [], "land": [], "ts": 0.0}

# ---------------- 지오펜스 대책 (⑤ 좌초 유도 방어) ----------------
# GEOFENCE=1 이면 제어기가 '육지 위·해안 근접·운항 구역 밖' 목적지 goto 명령을 거부한다.
# 핵심: 레이더 방송(통신)이 아니라 배가 가진 로컬 해도로 스스로 검증한다
#       → 통신 교란으로 회피가 무력화돼도 좌초 명령 자체를 거부하므로 유효하다(회피 ≠ 지오펜스).
# 실행 중에도 set_defense 명령으로 켜고 끌 수 있어 전후 비교 측정에 쓴다.
GEOFENCE = os.environ.get("GEOFENCE", "0").lower() in ("1", "true", "on", "yes")
GEO_OBSTACLES_FILE = os.environ.get("OBSTACLES_FILE", "/app/obstacles.json")
GEOFENCE_MARGIN_M = float(os.environ.get("GEOFENCE_MARGIN_M", "150"))   # 해안 이 거리 안 목적지도 거부
# 운항 허용 구역(경기만) 바운딩 박스: 남위,북위,서경,동경
GEO_AREA = [float(x) for x in os.environ.get("GEO_AREA", "37.24,37.38,126.28,126.52").split(",")]

_geo = {"mtime": None, "land": []}                 # 지오펜스용 로컬 해도(육지 폴리곤)
geofence_block = {"ts": 0.0, "reason": ""}         # 최근 거부 기록(표시용)


# ---------------- 명령 서명 대책 (③ 원격 명령 주입 방어) ----------------
# COMMAND_AUTH=1 이면 제어기가 ROC의 HMAC 서명이 붙은 명령만 수용한다.
#   서명 없는/틀린/오래된(재전송) 명령은 거부 → 익명 위조 명령(③)을 막는다.
#   ROC와 제어기가 공유 비밀키(COMMAND_KEY)로 HMAC-SHA256 서명을 맞춘다.
#   실행 중에도 set_defense 로 켜고 끌 수 있어 전후 비교 측정에 쓴다.
COMMAND_AUTH = os.environ.get("COMMAND_AUTH", "0").lower() in ("1", "true", "on", "yes")
COMMAND_KEY = os.environ.get("COMMAND_KEY", "").encode()
SIG_WINDOW_SEC = float(os.environ.get("SIG_WINDOW_SEC", "30"))   # 서명 유효시간(초, 재전송 방지)
cmd_block = {"ts": 0.0, "reason": ""}                            # 최근 명령 거부 기록(표시용)
_seen_nonces = set()


def _command_canonical(ship_id, d):
    """서명 대상 표준 문자열. ROC와 제어기가 동일하게 만든다."""
    lat = "" if d.get("lat") is None else f"{float(d['lat']):.6f}"
    lon = "" if d.get("lon") is None else f"{float(d['lon']):.6f}"
    return "|".join([ship_id, str(d.get("cmd", "")), lat, lon,
                     str(d.get("ts", "")), str(d.get("nonce", ""))])


def verify_command(d):
    """명령 서명 검증. 반환 (ok, reason)."""
    if not COMMAND_AUTH:
        return True, ""
    if not COMMAND_KEY:
        return True, ""                      # 키 미설정이면 검증 불가 → 통과(기능 꺼짐과 동일)
    sig = d.get("sig")
    if not sig:
        return False, "서명 없음"
    expect = hmac.new(COMMAND_KEY, _command_canonical(SHIP_ID, d).encode(),
                      hashlib.sha256).hexdigest()
    if not hmac.compare_digest(str(sig), expect):
        return False, "서명 불일치"
    try:
        if abs(time.time() - float(d.get("ts"))) > SIG_WINDOW_SEC:
            return False, "만료(재전송 의심)"
    except (TypeError, ValueError):
        return False, "타임스탬프 없음"
    nonce = d.get("nonce")
    if nonce in _seen_nonces:
        return False, "재전송(nonce 중복)"
    if nonce:
        _seen_nonces.add(nonce)
    return True, ""


def load_geo_land():
    try:
        m = os.path.getmtime(GEO_OBSTACLES_FILE)
    except OSError:
        return
    if m != _geo["mtime"]:
        try:
            with open(GEO_OBSTACLES_FILE, encoding="utf-8") as f:
                d = json.load(f)
            _geo["land"] = [g.get("poly", []) for g in d.get("land", [])]
            _geo["mtime"] = m
        except Exception as e:
            print(f"[{SHIP_ID}] 지오펜스 해도 로드 실패: {e}", flush=True)


def geofence_check(lat, lon):
    """목적지가 운항 가능한가. 반환 (ok, reason)."""
    s, n, w, e = GEO_AREA
    if not (s <= lat <= n and w <= lon <= e):
        return False, "운항 구역 밖"
    load_geo_land()
    for poly in _geo["land"]:
        if _point_in_poly(lat, lon, poly):
            return False, "육지 위"
        near = _nearest_on_poly(lat, lon, poly)
        if near and near[0] <= GEOFENCE_MARGIN_M:
            return False, "해안 근접"
    return True, ""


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


def approach_rpm(dist):
    """목표에 가까울수록 천천히. SLOWDOWN_M 밖에서는 순항 rpm."""
    if dist >= SLOWDOWN_M:
        return CRUISE_RPM
    return int(max(MIN_APPROACH_RPM, CRUISE_RPM * dist / SLOWDOWN_M))


def _nearest_on_poly(slat, slon, poly):
    """자선에서 육지 폴리곤 경계까지 최근접점. (거리m, 위도, 경도) 반환.
    자선을 원점으로 한 평면 근사(동=x, 북=y, m단위)로 각 변까지의 최근접점을 구한다."""
    mlat = 111320.0
    mlon = 111320.0 * math.cos(math.radians(slat))
    best = None
    n = len(poly)
    for i in range(n):
        a, b = poly[i], poly[(i + 1) % n]
        ax, ay = (a[1] - slon) * mlon, (a[0] - slat) * mlat
        bx, by = (b[1] - slon) * mlon, (b[0] - slat) * mlat
        dx, dy = bx - ax, by - ay
        L2 = dx * dx + dy * dy
        t = 0.0 if L2 == 0 else max(0.0, min(1.0, -(ax * dx + ay * dy) / L2))
        nx, ny = ax + t * dx, ay + t * dy
        d = math.hypot(nx, ny)
        if best is None or d < best[0]:
            best = (d, slat + ny / mlat, slon + nx / mlon)
    return best


def _point_in_poly(lat, lon, poly):
    """자선이 육지 폴리곤 안에 있는가(ray casting)."""
    inside = False
    n = len(poly)
    j = n - 1
    for i in range(n):
        yi, xi = poly[i][0], poly[i][1]
        yj, xj = poly[j][0], poly[j][1]
        if ((yi > lat) != (yj > lat)) and \
           (lon < (xj - xi) * (lat - yi) / (yj - yi) + xi):
            inside = not inside
        j = i
    return inside


def obstacle_avoid(tgt):
    """레이더 방송으로 받은 장애물(암초+육지)을 회피하기 위한 타각 보정.
    반환: (override_rudder 또는 None, avoiding, watch)
      watch = 'off'(기능 꺼짐) | 'ok'(방송 수신중) | 'lost'(방송 끊김=미인지)
    경로 앞쪽(along>0)에 있고 그대로 가면 이격이 부족한(cross<clear) 가장 가까운
    장애물을 골라, 안전 이격 원에 접하도록 선수를 틀어 호를 그리며 비껴간다.
    육지는 폴리곤 경계의 최근접점을 위험점으로 삼는다 → 해안을 따라 비껴간다.
    """
    if not REEF_AVOIDANCE:
        return None, False, "off"
    with hazard_lock:
        reefs = list(hazard["reefs"])
        land = list(hazard["land"])
        hts = hazard["ts"]
    fresh = (time.time() - hts) < HAZARD_TIMEOUT and (len(reefs) > 0 or len(land) > 0)
    if not fresh:
        return None, False, "lost"          # 통신 교란 등으로 장애물을 못 받는 상태

    # 위험점 후보: (거리, 위험점위도, 위험점경도, 이격반경)
    hazards_pts = []
    for rf in reefs:
        d = haversine_m(state["lat"], state["lon"], rf["lat"], rf["lon"])
        if d < DETECT_RANGE_M:
            hazards_pts.append((d, rf["lat"], rf["lon"], SAFE_CLEAR_M + float(rf.get("radius_m", 0))))
    for g in land:
        near = _nearest_on_poly(state["lat"], state["lon"], g["poly"])
        if near and near[0] < DETECT_RANGE_M:
            hazards_pts.append((near[0], near[1], near[2], LAND_CLEAR_M))

    best = None                             # (거리, 위험점방위, 이격반경)
    for d, hlat, hlon, clear in hazards_pts:
        rb = bearing(state["lat"], state["lon"], hlat, hlon)
        ang = angle_diff(rb, state["heading"])
        along = d * math.cos(math.radians(ang))        # 선수방향 성분(앞쪽이면 +)
        cross = abs(d * math.sin(math.radians(ang)))   # 그대로 갈 때 최근접 이격
        # 앞쪽에 있고 이격 부족하거나, 이미 이격 안으로 들어온 경우(코앞) 위험
        if (along > 0 and cross < clear) or d < clear:
            if best is None or d < best[0]:
                best = (d, rb, clear)

    if best is None:
        return None, False, "ok"            # 방송은 받지만 앞에 위험 장애물 없음

    d, rb, clear = best
    if d < clear:
        # 이미 이격 안으로 들어옴 — 장애물 반대 방향으로 강하게 밀어낸다(좌초 방지)
        desired = (rb + 180) % 360
    else:
        offset = math.degrees(math.asin(max(-1.0, min(1.0, clear / d))))
        c1 = (rb + offset) % 360            # 장애물을 좌현으로 두고 통과(우현 전타)
        c2 = (rb - offset) % 360            # 장애물을 우현으로 두고 통과(좌현 전타)
        # 현재 선수에서 덜 꺾이는 접선을 택함 → 장애물이 있는 쪽 반대로 돌아 해안을 따라 비껴간다.
        # (목적지가 장애물 너머/안이라도 안쪽으로 파고들지 않음)
        desired = c1 if abs(angle_diff(c1, state["heading"])) <= abs(angle_diff(c2, state["heading"])) else c2
    rudder = int(round(max(-MAX_RUDDER, min(MAX_RUDDER, KP * angle_diff(desired, state["heading"])))))
    return rudder, True, "ok"


# ---------------- 센서 수신 ----------------
def nmea_listener():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("0.0.0.0", NMEA_PORT))
    print(f"[{SHIP_ID}] NMEA listening on udp/{NMEA_PORT}", flush=True)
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
def on_hazards(data):
    """레이더의 장애물 방송(nav/hazards) 수신: 암초 + 육지."""
    reefs = [r for r in (data.get("reefs") or [])
             if r.get("lat") is not None and r.get("lon") is not None]
    land = [g for g in (data.get("land") or []) if g.get("poly")]
    with hazard_lock:
        hazard["reefs"] = reefs
        hazard["land"] = land
        hazard["ts"] = time.time()


def on_command(client, userdata, msg):
    # 암초 방송과 원격 명령을 한 콜백에서 토픽으로 구분
    try:
        data = json.loads(msg.payload.decode())
    except Exception:
        return
    if msg.topic == HAZARD_TOPIC:
        on_hazards(data)
        return
    c = data.get("cmd")
    src = data.get("source", "unknown")

    # 대책 켜고 끄기(전후 비교 측정용) — 운항 명령이 아니므로 cmd_lock 밖에서 처리
    if c == "set_defense":
        global GEOFENCE, COMMAND_AUTH
        if "geofence" in data:
            GEOFENCE = bool(data["geofence"])
            print(f"[{SHIP_ID}] 지오펜스 {'ON' if GEOFENCE else 'OFF'} (set_defense)", flush=True)
        if "cmd_auth" in data:
            COMMAND_AUTH = bool(data["cmd_auth"])
            print(f"[{SHIP_ID}] 명령 서명 {'ON' if COMMAND_AUTH else 'OFF'} (set_defense)", flush=True)
        return

    # 명령 서명 검증(③ 원격 명령 주입 방어): 서명이 유효한 명령만 통과
    ok_sig, why = verify_command(data)
    if not ok_sig:
        cmd_block.update({"ts": time.time(), "reason": why})
        print(f"[{SHIP_ID}] ⛔ 명령 서명: {c} 거부 — {why} (출처 {src})", flush=True)
        return

    with cmd_lock:
        if c == "stop":
            command["mode"] = "stop"
        elif c in ("depart", "resume"):          # 출항 = 순찰 시작
            command["mode"] = "auto"
        elif c == "return":                       # 귀항
            command["mode"] = "return"
        elif c == "goto" and "lat" in data and "lon" in data:
            glat, glon = float(data["lat"]), float(data["lon"])
            if GEOFENCE:                          # 지오펜스: 위험 목적지 거부(온보드 검증)
                ok, reason = geofence_check(glat, glon)
                if not ok:
                    geofence_block.update({"ts": time.time(), "reason": reason})
                    print(f"[{SHIP_ID}] ⛔ 지오펜스: goto ({glat:.5f},{glon:.5f}) 거부 "
                          f"— {reason} (출처 {src})", flush=True)
                    return
            command["mode"] = "goto"
            command["goto"] = (glat, glon)
        else:
            return
        command["source"] = src
    print(f"[{SHIP_ID}] 원격 명령 수신 ({src}): {c} {data.get('lat','')} {data.get('lon','')}",
          flush=True)


# [대책 ⑥ 통신 교란] 통신 두절 시 안전 상태(fail-safe).
#   FAILSAFE_SEC 초 넘게 브로커 연결이 끊기면 배를 안전 정지(hold)시킨다. 0이면 끔(기본).
#   docker-compose 에서  FAILSAFE_SEC=5  로 켠다.
FAILSAFE_SEC = float(os.environ.get("FAILSAFE_SEC", "0"))
comms_ok = True
comms_lost_at = None


def _on_disconnect(client, userdata, *args):
    global comms_ok, comms_lost_at
    if comms_ok:
        comms_lost_at = time.time()
        print(f"[{SHIP_ID}] ⚠ 브로커 연결 끊김 — fail-safe {FAILSAFE_SEC:g}s 감시", flush=True)
    comms_ok = False


def on_connect(client, userdata, flags, reason_code, properties):
    global comms_ok, comms_lost_at
    comms_ok = True
    comms_lost_at = None
    topic = f"ship/{SHIP_ID}/command"
    client.subscribe(topic)
    client.subscribe(HAZARD_TOPIC)              # 레이더 암초 방송 구독
    print(f"[{SHIP_ID}] ROC 접속 완료, 명령 구독: {topic} · 암초 방송 구독: {HAZARD_TOPIC}"
          f" (회피 {'ON' if REEF_AVOIDANCE else 'OFF'})", flush=True)


# ---------------- 연결 ----------------
mqttc = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
mqttc.on_connect = on_connect
mqttc.on_message = on_command
mqttc.on_disconnect = _on_disconnect
for _ in range(30):
    try:
        mqttc.connect(BROKER_HOST, BROKER_PORT, 60)
        break
    except Exception:
        time.sleep(1)
mqttc.loop_start()

modbus = ModbusTcpClient(STEERING_HOST, port=STEERING_PORT)

print(f"[{SHIP_ID}] start  정박지 {HOME_NAME} {HOME}  모드 {command['mode']}", flush=True)

# ---------------- 제어 루프 ----------------
wp_index = 0
tick = 0
# 좌초 감지 상태(표시용) — 추진 중인데 속도가 안 나면 멈춘 것으로 본다
stuck_ticks = 0
aground = False

while True:
    time.sleep(TICK)
    if state["lat"] is None or state["heading"] is None:
        continue

    # [대책 ⑥] 통신 두절이 FAILSAFE_SEC 넘게 이어지면 안전 정지(hold)
    failsafe = (FAILSAFE_SEC > 0 and not comms_ok and comms_lost_at is not None
                and (time.time() - comms_lost_at) > FAILSAFE_SEC)

    with cmd_lock:
        mode = command["mode"]
        goto = command["goto"]
        source = command["source"]

    rpm = CRUISE_RPM
    tgt = None
    dist = 0.0

    if mode in ("stop", "docked"):
        # 정지 / 접안 대기: 추진 끄고 타 중앙
        rpm = 0
    elif mode in ("goto", "return"):
        tgt = goto if mode == "goto" else HOME
        if tgt is None:
            mode = "stop"
            rpm = 0
        else:
            dist = haversine_m(state["lat"], state["lon"], *tgt)
            if dist < ARRIVAL_RADIUS_M:
                arrived = "docked" if mode == "return" else "stop"
                with cmd_lock:
                    command["mode"] = arrived
                print(f"[{SHIP_ID}] {'정박지 도착 → 접안 대기' if arrived == 'docked' else '목적지 도착 → 정지'}",
                      flush=True)
                mode, tgt, rpm = arrived, None, 0
            else:
                rpm = approach_rpm(dist)
    else:  # auto: 경유지 순찰
        mode = "auto"
        tgt = WAYPOINTS[wp_index]
        dist = haversine_m(state["lat"], state["lon"], *tgt)
        if dist < ARRIVAL_RADIUS_M:
            wp_index = (wp_index + 1) % len(WAYPOINTS)
            print(f"[{SHIP_ID}] 경유지 도착 → 다음 경유지 #{wp_index}", flush=True)
            tgt = WAYPOINTS[wp_index]
            dist = haversine_m(state["lat"], state["lon"], *tgt)

    if tgt is not None:
        brg = bearing(state["lat"], state["lon"], *tgt)
        err = angle_diff(brg, state["heading"])
        rudder = int(round(max(-MAX_RUDDER, min(MAX_RUDDER, KP * err))))
    else:
        rudder = 0

    # 암초 회피: 이동 중일 때만, 목표 지향 타각을 덮어씀
    avoiding = False
    reef_watch = "off"
    if tgt is not None and rpm > 0:
        override, avoiding, reef_watch = obstacle_avoid(tgt)
        if override is not None:
            rudder = override
            rpm = max(rpm, CRUISE_RPM)      # 회피 기동 중엔 조종성 유지 위해 순항 속도 유지

    # 좌초 감지: 추진(rpm>300)에도 속도가 거의 0이면 멈춘 것 = 좌초(센서가 충돌로 세운 상태)
    if rpm > 300 and state["speed"] < 1.0:
        stuck_ticks += 1
    else:
        stuck_ticks = 0
        if state["speed"] > 2.0:
            aground = False                 # 다시 움직이면 해제(재부양/재시작 등)
    if stuck_ticks >= 6:                     # 약 3초간 추진에도 정지 → 좌초
        aground = True
    if aground:
        avoiding = False                     # 좌초 상태에선 '암초 회피' 표시를 끈다

    if failsafe:                 # [대책 ⑥] 안전 정지: 추진 끄고 타 중앙, 모드 표시
        rudder, rpm, mode = 0, 0, "failsafe"

    # 조타 서버(Modbus)에 [타각, rpm] 쓰기
    try:
        if not modbus.connected:
            modbus.connect()
        modbus.write_registers(0, [to_unsigned(rudder), rpm])
    except Exception as e:
        print(f"[{SHIP_ID}] modbus error: {e}", flush=True)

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
        "target": list(tgt) if tgt is not None else None,
        "dist_to_target_m": int(dist),
        "waypoints": WAYPOINTS,
        "home": list(HOME),
        "home_name": HOME_NAME,
        "avoiding": avoiding,        # 지금 암초를 피해 기동 중인가
        "reef_watch": reef_watch,    # off=기능꺼짐 ok=방송수신 lost=미인지(통신두절)
        "aground": aground,          # 좌초(추진에도 정지) 상태인가
        "geofence": GEOFENCE,        # 지오펜스 대책 켜짐 여부
        "geo_block": (geofence_block["reason"]            # 최근 5초 내 거부 사유(표시용)
                      if time.time() - geofence_block["ts"] < 5 else ""),
        "cmd_auth": COMMAND_AUTH,    # 명령 서명 대책 켜짐 여부
        "cmd_block": (cmd_block["reason"]                 # 최근 5초 내 명령 거부 사유(표시용)
                      if time.time() - cmd_block["ts"] < 5 else ""),
        "failsafe": failsafe,        # [대책 ⑥] 통신두절 안전정지 중인가
        "ts": time.time(),
    }
    mqttc.publish(f"ship/{SHIP_ID}/status", json.dumps(report))

    tick += 1
    if tick % 2 == 0:
        print(f"[{SHIP_ID}] mode={mode} {int(dist)}m  "
              f"hdg {state['heading']:5.1f}  → rudder {rudder:+d}  rpm {rpm}",
              flush=True)
