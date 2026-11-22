"""
선박 물리 모델 + 항해 센서 시뮬레이터
------------------------------------
이 컨테이너는 '바다 위의 실제 배'와 '배에 달린 센서' 역할을 함께 한다.

1) 조타 서버(steering, Modbus)에서 현재 타각과 rpm을 읽는다.
2) 그 값으로 배의 속력·선수방위·위치를 계산한다. (간단한 운동 모델)
3) 결과를 실제 선박 장비처럼 NMEA 0183 문장으로 내보낸다.
     $GPGGA  위치
     $GPRMC  위치 + 대지속력(SOG) + 대지침로(COG)
     $HEHDT  선수방위(heading)
4) 문장은 UDP로 제어기(controller)와, 설정하면 내 PC의 OpenCPN으로도 보낸다.

공격 실습 포인트
- NMEA는 평문 UDP + 인증 없음 → 위조 문장 주입(GPS 스푸핑) 가능
- Modbus도 인증 없음 → 타각 레지스터를 직접 쓰면 배가 실제로 꺾인다
"""
import os
import json
import math
import time
import socket
import datetime

from pymodbus.client import ModbusTcpClient

# ---------------- 설정 ----------------
CONTROLLER_HOST = os.environ.get("CONTROLLER_HOST", "controller")
CONTROLLER_PORT = int(os.environ.get("CONTROLLER_PORT", "10110"))
OPENCPN_HOST = os.environ.get("OPENCPN_HOST", "")          # 비워두면 OpenCPN 송출 안 함
OPENCPN_PORT = int(os.environ.get("OPENCPN_PORT", "10110"))
STEERING_HOST = os.environ.get("STEERING_HOST", "steering")
STEERING_PORT = int(os.environ.get("STEERING_PORT", "5020"))

SIM_SPEED = float(os.environ.get("SIM_SPEED", "10"))        # 시뮬레이션 배속 (10 = 10배 빠르게)
TICK = 0.5                                                  # 실제 시간 기준 갱신 주기(초)

# ---------------- 좌초(충돌) 물리 — 옵션 ----------------
# COLLISION=1 이면 배가 육지(섬) 안이나 암초 반경에 들어갈 때 실제로 멈춘다(좌초).
# 기본은 꺼짐: 다른 팀원의 기존 실험 거동을 바꾸지 않기 위해서다.
# 물리적 좌초는 '실제로 일어난 일'이므로 통신(레이더 방송)과 무관하게 로컬 파일로 판정한다.
COLLISION = os.environ.get("COLLISION", "0").lower() in ("1", "true", "on", "yes")
OBSTACLES_FILE = os.environ.get("OBSTACLES_FILE", "obstacles.json")
GROUND_MARGIN_M = float(os.environ.get("GROUND_MARGIN_M", "40"))   # 해안선 이 거리 안이면 좌초로 봄
                                                                  # (거친 폴리곤 틈으로 스쳐도 멈추게)

# 선박 특성 (소형 선박 기준의 단순화한 값)
MAX_RUDDER = 35.0        # 타의 물리적 한계 (도)
MAX_TURN_RATE = 3.0      # 최대 타각·정상속력에서의 선회율 (도/초)
REF_SPEED = 12.0         # 기준 속력 (노트)
RPM_PER_KNOT = 100.0     # rpm 1200 → 12노트
KN_TO_MS = 0.514444
EARTH_R = 6371000.0

# 초기 상태: 정박지에 정지한 채로 시작 (선박마다 docker-compose.yml에서 지정)
lat = float(os.environ.get("START_LAT", "37.3100"))
lon = float(os.environ.get("START_LON", "126.3000"))
heading = float(os.environ.get("START_HEADING", "90"))
speed_kn = 0.0
rudder = 0.0
rpm = 0
aground = False          # 좌초 상태(한번 좌초하면 멈춰서 유지)


# ---------------- 좌초 판정용 장애물 (로컬 파일, 핫리로드) ----------------
_obs = {"mtime": None, "land": [], "rocks": []}


def load_obstacles():
    try:
        mtime = os.path.getmtime(OBSTACLES_FILE)
    except OSError:
        return
    if mtime != _obs["mtime"]:
        try:
            with open(OBSTACLES_FILE, encoding="utf-8") as f:
                d = json.load(f)
            _obs["land"] = [g.get("poly", []) for g in d.get("land", [])]
            _obs["rocks"] = [(p["lat"], p["lon"], p.get("radius_m", 100))
                             for p in d.get("points", []) if p.get("type") == "rock"]
            _obs["mtime"] = mtime
        except Exception as e:
            print(f"[sensor] obstacles.json 읽기 실패: {e}", flush=True)


def _in_poly(la, lo, poly):
    inside = False
    n = len(poly)
    j = n - 1
    for i in range(n):
        yi, xi = poly[i][0], poly[i][1]
        yj, xj = poly[j][0], poly[j][1]
        if ((yi > la) != (yj > la)) and (lo < (xj - xi) * (la - yi) / (yj - yi) + xi):
            inside = not inside
        j = i
    return inside


def _nearest_edge_m(la, lo, poly):
    """자선에서 육지 경계선(변)까지 최근접 거리(m). 평면 근사."""
    mlat = 111320.0
    mlon = 111320.0 * math.cos(math.radians(la))
    best = 9e18
    n = len(poly)
    for i in range(n):
        a, b = poly[i], poly[(i + 1) % n]
        ax, ay = (a[1] - lo) * mlon, (a[0] - la) * mlat
        bx, by = (b[1] - lo) * mlon, (b[0] - la) * mlat
        dx, dy = bx - ax, by - ay
        L2 = dx * dx + dy * dy
        t = 0.0 if L2 == 0 else max(0.0, min(1.0, -(ax * dx + ay * dy) / L2))
        d = math.hypot(ax + t * dx, ay + t * dy)
        if d < best:
            best = d
    return best


def collided(la, lo):
    """현재 위치가 육지 안이거나 해안선 margin 안, 또는 암초 반경 안이면 좌초."""
    for poly in _obs["land"]:
        if _in_poly(la, lo, poly) or _nearest_edge_m(la, lo, poly) <= GROUND_MARGIN_M:
            return True
    for rlat, rlon, rad in _obs["rocks"]:
        if _haversine_m(la, lo, rlat, rlon) <= rad:
            return True
    return False


def _haversine_m(a, b, c, d):
    p1, p2 = math.radians(a), math.radians(c)
    dp = p2 - p1
    dl = math.radians(d - b)
    x = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_R * math.asin(math.sqrt(x))


# ---------------- 도우미 ----------------
def to_signed(v):
    """Modbus 레지스터는 0~65535 이므로 음수(좌현 타각)는 2의 보수로 읽는다."""
    return v - 65536 if v >= 32768 else v


def nmea(body):
    """NMEA 문장 만들기: $ + 본문 + * + 체크섬(본문 모든 글자 XOR)."""
    cs = 0
    for ch in body:
        cs ^= ord(ch)
    return f"${body}*{cs:02X}\r\n"


def fmt_lat(v):
    d = int(abs(v))
    m = (abs(v) - d) * 60
    return f"{d:02d}{m:07.4f}", ("N" if v >= 0 else "S")


def fmt_lon(v):
    d = int(abs(v))
    m = (abs(v) - d) * 60
    return f"{d:03d}{m:07.4f}", ("E" if v >= 0 else "W")


def read_actuators(client):
    """조타 서버에서 [타각, rpm] 읽기. 실패하면 None."""
    try:
        if not client.connected:
            client.connect()
        rr = client.read_holding_registers(0, count=2)
        if rr.isError():
            return None
        return to_signed(rr.registers[0]), rr.registers[1]
    except Exception:
        return None


def step(dt):
    """선박 운동 모델을 dt초(시뮬레이션 시간)만큼 진행."""
    global lat, lon, heading, speed_kn
    # 속력: 목표 속력으로 서서히 수렴 (배는 바로 가속되지 않음)
    target_speed = rpm / RPM_PER_KNOT
    speed_kn += (target_speed - speed_kn) * min(1.0, 0.05 * dt)

    # 선회: 타각이 클수록, 속력이 빠를수록 많이 돈다
    r = max(-MAX_RUDDER, min(MAX_RUDDER, rudder))           # 타는 ±35°까지만 움직임
    turn_rate = MAX_TURN_RATE * (r / MAX_RUDDER) * min(speed_kn / REF_SPEED, 1.0)
    heading = (heading + turn_rate * dt) % 360

    # 위치: 선수방위 방향으로 이동
    dist = speed_kn * KN_TO_MS * dt
    lat += math.degrees(dist * math.cos(math.radians(heading)) / EARTH_R)
    lon += math.degrees(dist * math.sin(math.radians(heading))
                        / (EARTH_R * math.cos(math.radians(lat))))


def build_sentences():
    now = datetime.datetime.now(datetime.timezone.utc)
    t = now.strftime("%H%M%S.00")
    d = now.strftime("%d%m%y")
    la, lad = fmt_lat(lat)
    lo, lod = fmt_lon(lon)
    gga = nmea(f"GPGGA,{t},{la},{lad},{lo},{lod},1,08,0.9,0.0,M,0.0,M,,")
    rmc = nmea(f"GPRMC,{t},A,{la},{lad},{lo},{lod},{speed_kn:.1f},{heading:.1f},{d},,,A")
    hdt = nmea(f"HEHDT,{heading:.1f},T")
    return [gga, rmc, hdt]


# ---------------- 메인 루프 ----------------
sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
modbus = ModbusTcpClient(STEERING_HOST, port=STEERING_PORT)

targets = [(CONTROLLER_HOST, CONTROLLER_PORT)]
if OPENCPN_HOST:
    targets.append((OPENCPN_HOST, OPENCPN_PORT))

print(f"[sensor] start  sim x{SIM_SPEED:g}  -> {targets}", flush=True)

tick = 0
while True:
    act = read_actuators(modbus)
    if act is not None:
        rudder, rpm = act                       # 읽기 실패 시 직전 값을 유지

    load_obstacles()

    # 실제 TICK초 동안 시뮬레이션 시간은 TICK*SIM_SPEED초 흐른다 (1초 단위로 적분)
    # 좌초(COLLISION) 시 충돌 지점에서 멈춘다. 한번 좌초하면 더 이상 움직이지 않는다.
    if aground:
        speed_kn = 0.0
    else:
        sim_seconds = TICK * SIM_SPEED
        substeps = [1.0] * int(sim_seconds)
        if sim_seconds - int(sim_seconds) > 0:
            substeps.append(sim_seconds - int(sim_seconds))
        for ds in substeps:
            prev_lat, prev_lon = lat, lon
            step(ds)
            if COLLISION and collided(lat, lon):
                lat, lon = prev_lat, prev_lon      # 충돌 직전 지점에서 정지
                speed_kn = 0.0
                aground = True
                print(f"[sensor] ★★ 좌초 발생! pos {lat:.5f},{lon:.5f} — 배가 장애물에 충돌해 정지",
                      flush=True)
                break

    for sentence in build_sentences():
        for host, port in targets:
            try:
                sock.sendto(sentence.encode(), (host, port))
            except Exception:
                pass                            # OpenCPN이 꺼져 있어도 멈추지 않게

    tick += 1
    if tick % 2 == 0:                           # 로그는 1초에 한 번만
        print(f"[sensor] pos {lat:.5f},{lon:.5f}  hdg {heading:5.1f}  "
              f"{speed_kn:4.1f}kn  rudder {rudder:+4.0f}  rpm {rpm}"
              f"{'  ★좌초' if aground else ''}", flush=True)
    time.sleep(TICK)
