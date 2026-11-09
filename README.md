# 무인선박 CPS 보안 시뮬레이터 (차세대인프라보안 팀플)

자율운항 무인선박의 CPS(사이버-물리 시스템) 구조를 코드로 구현하고,
보안 취약점을 분석하고 대책을 검증하기 위한 시뮬레이터입니다.
물리 장비 없이 전부 컨테이너(코드)로 동작합니다.

## 동작 흐름 (선박 1척 기준)

```
 ┌──── ship_x_sensor (선박 물리모델 + GPS/선수방위 센서) ────┐
 │  타각·rpm 읽기 → 속력·방향·위치 계산 → NMEA 송출          │
 └───▲──────────────────────────────────────┬─────────────────┘
     │ Modbus TCP (읽기)                     │ NMEA 0183 / UDP
 ┌───┴──────────────┐ Modbus TCP (쓰기) ┌────▼──────────────┐  MQTT 상태 보고  ┌────────┐
 │ ship_x_steering  │◀──────────────────│ ship_x (제어기)   │────────────────▶│ broker │──▶ roc (지도 대시보드)
 │ 레지스터 0=타각  │                    │ 정박·순찰·귀항    │◀────────────────│        │◀── 운항자 명령
 │ 레지스터 1=rpm   │                    │ P제어 ±35°        │  MQTT 원격 명령  └────────┘
 └──────────────────┘                    └───────────────────┘
```

## 구성요소

| 서비스 | 역할 | 프로토콜 |
|---|---|---|
| `broker` | MQTT 브로커 (선박 ↔ ROC 통신) | MQTT |
| `roc` | 육상원격운항센터 지도 대시보드 + 원격 조종 | MQTT, HTTP |
| `radar` | 선박 레이더(ARPA) 항법 화면 — 주변 선박·섬·암초 표시 | MQTT, HTTP |
| `ship_a` / `ship_b` | 자율운항 제어기 (배 이름 = 서비스 이름) | NMEA 수신, Modbus·MQTT |
| `ship_x_sensor` | 선박 물리모델 + 센서 (NMEA GGA/RMC/HDT) | Modbus 읽기, NMEA/UDP |
| `ship_x_steering` | 조타·추진 Modbus 서버 | Modbus TCP |
| `attacker` | 공격자 (3차 발표) | 상황별 |

## 빠른 시작

사전 준비: [Docker Desktop](https://www.docker.com/products/docker-desktop/) 설치 (팀원 전원)

```bash
docker compose up --build
```

- 브라우저에서 **http://localhost:8080** (ROC 지도)
- 레이더 화면은 **http://localhost:8081** (ship_b 레이더는 `http://localhost:8081/?own=ship_b`)
- ship_a가 서측 정박지에서 **접안 대기** 상태로 접속합니다
- 종료는 `Ctrl + C`, 정리는 `docker compose --profile ship_b down --remove-orphans`
- 코드를 고친 뒤에는 꼭 `--build`를 붙여서 다시 실행

## 레이더 항법 화면 (http://localhost:8081)

실제 선박 레이더처럼 **자선을 중심**으로 회전하는 빔, 거리 링, 방위 눈금을 보여주고 주변 물표를 표시합니다.

| 표시 | 의미 |
|---|---|
| 녹색 반사파 | 섬(육지)·부표·암초·선박. 빔이 지나갈 때 칠해지고 서서히 사라짐 |
| 하늘색 ○ + 선 | 우리 선박(MQTT 보고), 선 = 6분 뒤 위치(진 벡터) |
| 노란색 ○ | 미식별 선박 (AIS 없는 어선 등, `obstacles.json`의 `vessels`) |
| 빨간 깜빡이는 △ | 충돌 위험 (CPA < 0.5NM, TCPA 0~12분) |
| 회색 ⊗ LOST | 보고가 5초 넘게 끊긴 선박 |
| 노란 점선 | EBL/VRM 측정선 (빈 곳 클릭, 우클릭으로 지우기) |

- 오른쪽 패널: 자선 선택, HEAD UP / NORTH UP 전환, 거리 범위(0.75~24NM, 키보드 `+` `-`), 물표 목록(BRG·RNG·CPA·TCPA)
- 섬 해안이나 암초가 0.3NM 안에 들어오면 **좌초 위험** 경보가 뜹니다
- 장애물은 `radar/obstacles.json`에서 고칩니다. 저장하면 재빌드 없이 바로 반영됩니다
  - `land`: 섬 다각형 `[[위도,경도], ...]` (지도를 보고 잡은 **근사 형상**)
  - `points`: 부표(`buoy`)·등대(`light`)·암초(`rock`)
  - `vessels`: 미식별 선박. `track` 경로를 `speed`(노트)로 순환
- 제어기는 이 장애물을 모르므로 **회피하지 않습니다**. 레이더는 운항자가 위험을 '보는' 화면입니다
- 레이더 물표는 MQTT 보고를 그대로 믿고 그립니다 → **유령선 공격을 하면 레이더에도 유령선이 뜹니다**

## ROC 원격 조종

| 버튼 | 명령 | 동작 |
|---|---|---|
| 출항·순찰 | `depart` | 정박지를 떠나 순찰 경로를 돎 |
| 귀항 | `return` | 정박지로 돌아와 접안 대기 (가까워지면 감속) |
| 목적지 지정 | `goto` | 버튼을 켜고 지도를 클릭한 지점으로 이동 후 정지 |
| 긴급정지 | `stop` | 추진 정지, 타 중앙 |

## 선박 B 켜고 끄기 (선착장의 배가 ROC에 접속/이탈)

`docker compose up`을 실행 중인 창은 그대로 두고, **새 명령 프롬프트 창**을 같은 폴더에서 열어 실행합니다.

```bash
# 켜기: 영흥도 북측 정박지의 ship_b가 전원을 켜고 ROC에 접속
docker compose up -d --build ship_b

# 끄기: ship_b 전원 차단 → ROC 화면에 '통신 두절' 표시
docker compose stop ship_b ship_b_sensor ship_b_steering
```

ship_b의 로그만 보고 싶으면 `docker compose logs -f ship_b`

## OpenCPN으로 보기 (선택)

OpenCPN은 실제 선박·요트에서 쓰는 무료 해도(전자해도) 프로그램입니다.
**ship_a의 선내 항법 화면** 역할로, ship_a의 센서가 NMEA 사본을 내 PC의 UDP 10110 포트로 보냅니다.

1. https://opencpn.org 에서 Windows용 설치
2. 옵션(톱니바퀴) → **Connect** → **Add new connection**
3. **Network** / **UDP** / 주소 `0.0.0.0` / 포트 `10110` / "Receive Input on this Port" 체크 → OK
4. Windows 방화벽 창이 뜨면 **허용**

## 선박별 설정 (docker-compose.yml)

| 환경변수 | 위치 | 의미 |
|---|---|---|
| `HOME_LAT`, `HOME_LON`, `HOME_NAME` | 제어기 | 정박지 위치·이름 |
| `WAYPOINTS` | 제어기 | 순찰 경로 `[[위도,경도], ...]` |
| `START_LAT`, `START_LON`, `START_HEADING` | 센서 | 시작 위치 (보통 정박지와 같게) |
| `SIM_SPEED` | 센서 | 시뮬레이션 배속 (기본 10배) |

> 정박지·경유지 좌표는 지도에서 바다로 보이는 곳을 골라 넣은 근사값입니다. 섬에 걸쳐 보이면 값을 조정하세요.
> 시뮬레이터는 육지를 인식하지 않습니다(아래 취약점 참고).

## 의도된 취약점 (3차 발표 공격 대상)

- NMEA: 평문 UDP, 인증 없음 → **GPS 스푸핑** (위조 위치 주입)
- Modbus: 인증 없음 → **조타 탈취** (레지스터 0에 직접 쓰기)
- MQTT 명령: `allow_anonymous true` → **원격 명령 주입** (ROC 행세로 배 탈취)
- MQTT 보고: 인증 없음 → **유령선** (가짜 배가 ROC 화면에 접속)
- 명령 검증 없음 → **좌초 유도** (목적지를 육지로 지정해도 그대로 따름)
- 망 분리 없음 → 모든 장비가 같은 네트워크(`shipnet`)

## 폴더 구조

```
unmanned-ship-sim/
├── docker-compose.yml       # 전체 서비스 정의 (선박 A·B, ROC)
├── sensor/                  # 선박 물리모델 + 센서
├── controller/              # 자율운항 제어기
├── steering/                # 조타 Modbus 서버
├── roc/                     # ROC 서버 + static/index.html(지도·조종 화면)
├── radar/                   # 레이더 서버 + obstacles.json(장애물) + static/index.html(레이더 화면)
├── attacker/                # 공격 스크립트 (3차 발표용)
└── docs/                    # 회의록·갈등로그·발표자료
```

## 발표 로드맵

1차 도메인 분석 · 2차 정상동작 시연 · 3차 위협모델링+공격 · 4차 대책+전후비교
