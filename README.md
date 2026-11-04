# 무인선박 CPS 보안 시뮬레이터 (차세대인프라보안 팀플)

자율운항 무인선박의 CPS(사이버-물리 시스템) 구조를 코드로 구현하고,
보안 취약점을 분석하고 대책을 검증하기 위한 시뮬레이터입니다.
물리 장비 없이 전부 컨테이너(코드)로 동작합니다.

## 동작 흐름 (피드백 루프)

```
 ┌──────────── sensor (선박 물리 모델 + GPS/선수방위 센서) ────────────┐
 │  타각·rpm 읽기 → 속력·방향·위치 계산 → NMEA 송출                  │
 └───▲──────────────────────────────────────────────┬─────────────────┘
     │ Modbus TCP (읽기)                             │ NMEA 0183 / UDP
 ┌───┴────────┐   Modbus TCP (쓰기)   ┌──────────────▼──────┐   MQTT   ┌──────────┐
 │  steering  │◀──────────────────────│     controller      │────────▶│ broker → │ roc (지도 대시보드)
 │ 타각·rpm   │                        │ 경유지 추종 P제어    │          └──────────┘
 └────────────┘                        └─────────────────────┘
                     NMEA 사본 → 내 PC의 OpenCPN (해도 프로그램)
```

## 구성요소

| 컨테이너 | 역할 | 프로토콜 |
|---|---|---|
| `sensor` | 선박 물리 모델 + GPS·선수방위 센서 (NMEA GGA/RMC/HDT 생성) | Modbus 읽기, NMEA 0183 / UDP |
| `controller` | 자율운항 제어기 (경유지 추종, ±35° 타각 P제어) | NMEA 수신, Modbus·MQTT 송신 |
| `steering` | 조타·추진 (Modbus TCP 서버, 레지스터 0=타각 1=rpm) | Modbus TCP |
| `broker` | MQTT 브로커 (선박 ↔ ROC 통신) | MQTT |
| `roc` | 육상원격운항센터 지도 대시보드 | MQTT, HTTP |
| `attacker` | 공격자 (스푸핑·명령주입 시연, 3차 발표) | 상황별 |

## 빠른 시작

사전 준비: [Docker Desktop](https://www.docker.com/products/docker-desktop/) 설치 (팀원 전원)

```bash
docker compose up --build
```

- 브라우저에서 **http://localhost:8080** → 실제 해도 위에서 배가 경유지 4곳을 돌며 항해
- 종료는 `Ctrl + C`, 정리는 `docker compose down`
- 코드를 고친 뒤에는 꼭 `--build`를 붙여서 다시 실행

## OpenCPN으로 보기 (선택)

OpenCPN은 실제 선박·요트에서 쓰는 무료 해도(전자해도) 프로그램입니다.
`sensor`가 NMEA 사본을 내 PC의 UDP 10110 포트로 보내고 있어서, 설정만 하면 배가 바로 뜹니다.

1. https://opencpn.org 에서 Windows용 설치
2. 실행 → 상단 **옵션(톱니바퀴) → 연결(Connections)** → **새 연결 추가**
3. **네트워크(Network)** 선택 → 프로토콜 **UDP**, 주소 `0.0.0.0`, 포트 `10110`, "입력 수신" 체크 → 확인
4. Windows 방화벽 창이 뜨면 **허용**
5. 지도에서 경기만(인천 남서쪽)으로 이동하면 배 아이콘이 움직임

> 해도가 안 보이면 OpenCPN 옵션 → 차트 → 차트 다운로더에서 한국 해역 차트를 받거나, 기본 세계지도로도 위치는 보입니다.

## 주요 설정값

| 위치 | 이름 | 의미 |
|---|---|---|
| `docker-compose.yml` | `SIM_SPEED` | 시뮬레이션 배속 (기본 10배) |
| `controller/controller.py` | `WAYPOINTS` | 순찰 경유지 좌표 |
| `controller/controller.py` | `KP`, `CRUISE_RPM` | 조타 민감도, 순항 rpm |

## 의도된 취약점 (3차 발표 공격 대상)

- NMEA: 평문 UDP, 인증 없음 → **GPS 스푸핑** (위조 위치 주입)
- Modbus: 인증 없음 → **조타 탈취** (레지스터 0에 직접 쓰기)
- MQTT: `allow_anonymous true` → **도청·보고 위조**

## 폴더 구조

```
unmanned-ship-sim/
├── docker-compose.yml       # 전체 컨테이너 정의
├── sensor/                  # 선박 물리 모델 + 센서
├── controller/              # 자율운항 제어기
├── steering/                # 조타 Modbus 서버
├── roc/                     # ROC 서버 + static/index.html(지도 화면)
├── attacker/                # 공격 스크립트 (3차 발표용)
└── docs/                    # 회의록·갈등로그·발표자료
```

## 발표 로드맵

1차 도메인 분석 · 2차 정상동작 시연 · 3차 위협모델링+공격 · 4차 대책+전후비교
