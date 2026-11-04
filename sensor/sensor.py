"""
센서 시뮬레이터
- 가상의 GPS 위치를 1초마다 전진시키며 NMEA(GGA/RMC) 문장을 생성한다.
- 생성한 문장을 UDP로 제어기(controller)에 보낸다.
- 공격 실습에서는 이 문장을 위조해 주입하는 것이 목표가 된다.
"""
import os
import time
import socket
import datetime
import pynmea2

CONTROLLER_HOST = os.environ.get("CONTROLLER_HOST", "controller")
CONTROLLER_PORT = int(os.environ.get("CONTROLLER_PORT", "10110"))

# 인천 앞바다 근처를 출발점으로 잡는다 (위도, 경도)
lat = 37.4500
lon = 126.5000
# 1초당 이동량 (대략 동쪽으로 항해)
SPEED_LAT = 0.0002
SPEED_LON = 0.0003

sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)


def to_nmea_lat(value):
    deg = int(abs(value))
    minutes = (abs(value) - deg) * 60
    return f"{deg:02d}{minutes:07.4f}", "N" if value >= 0 else "S"


def to_nmea_lon(value):
    deg = int(abs(value))
    minutes = (abs(value) - deg) * 60
    return f"{deg:03d}{minutes:07.4f}", "E" if value >= 0 else "W"


print(f"[sensor] start -> {CONTROLLER_HOST}:{CONTROLLER_PORT}", flush=True)

while True:
    lat += SPEED_LAT
    lon += SPEED_LON
    now = datetime.datetime.utcnow()
    t = now.strftime("%H%M%S.00")

    lat_s, lat_d = to_nmea_lat(lat)
    lon_s, lon_d = to_nmea_lon(lon)

    # GGA: 위치 고정 정보
    gga = pynmea2.GGA("GP", "GGA", (
        t, lat_s, lat_d, lon_s, lon_d, "1", "08", "0.9",
        "0.0", "M", "0.0", "M", "", ""
    ))

    msg = str(gga) + "\r\n"
    sock.sendto(msg.encode(), (CONTROLLER_HOST, CONTROLLER_PORT))
    print(f"[sensor] {lat:.5f}, {lon:.5f}  {str(gga)}", flush=True)
    time.sleep(1)
