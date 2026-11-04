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

    # 실제 TICK초 동안 시뮬레이션 시간은 TICK*SIM_SPEED초 흐른다 (1초 단위로 적분)
    sim_seconds = TICK * SIM_SPEED
    whole = int(sim_seconds)
    for _ in range(whole):
        step(1.0)
    if sim_seconds - whole > 0:
        step(sim_seconds - whole)

    for sentence in build_sentences():
        for host, port in targets:
            try:
                sock.sendto(sentence.encode(), (host, port))
            except Exception:
                pass                            # OpenCPN이 꺼져 있어도 멈추지 않게

    tick += 1
    if tick % 2 == 0:                           # 로그는 1초에 한 번만
        print(f"[sensor] pos {lat:.5f},{lon:.5f}  hdg {heading:5.1f}  "
              f"{speed_kn:4.1f}kn  rudder {rudder:+4.0f}  rpm {rpm}", flush=True)
    time.sleep(TICK)
