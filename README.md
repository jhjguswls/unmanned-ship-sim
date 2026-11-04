# 무인선박 CPS 보안 시뮬레이터 (차세대인프라보안 팀플)

자율운항 무인선박의 CPS(사이버-물리 시스템) 구조를 코드로 구현하고,
보안 취약점을 분석하고 대책을 검증하기 위한 시뮬레이터입니다.
물리 장비 없이 전부 컨테이너(코드)로 동작합니다.

## 구성요소

| 컨테이너 | 역할 | 프로토콜 |
|---|---|---|
| `sensor` | GPS·AIS 센서 시뮬레이터 (NMEA 문장 생성) | NMEA 0183 / UDP |
| `controller` | 자율운항 제어기 (경로 추종·충돌회피) | NMEA 수신, Modbus·MQTT 송신 |
| `steering` | 조타·추진 (Modbus TCP 서버, 레지스터=타각·rpm) | Modbus TCP |
| `broker` | MQTT 브로커 (선박 ↔ ROC 통신) | MQTT |
| `roc` | 육상원격운항센터 대시보드 (감시·원격명령) | MQTT |
| `attacker` | 공격자 (스푸핑·명령주입 시연) | 상황별 |

## 빠른 시작

사전 준비: [Docker Desktop](https://www.docker.com/products/docker-desktop/) 설치 (팀원 전원)

```bash
git clone <우리_저장소_주소>
cd unmanned-ship-sim
docker compose up --build
```

로그에 센서 → 제어기 → 조타로 값이 흐르면 성공입니다.
종료는 `Ctrl + C`, 정리는 `docker compose down`.

## 폴더 구조

```
unmanned-ship-sim/
├── docker-compose.yml       # 전체 컨테이너 정의
├── sensor/                  # 센서 시뮬레이터
├── controller/              # 자율운항 제어기
├── steering/                # 조타 Modbus 서버
├── roc/                     # ROC 대시보드
├── attacker/                # 공격 스크립트 (3차 발표용)
└── docs/                    # 회의록·갈등로그·발표자료
```

## 역할 분담 (예시)

- 센서 / 시뮬레이터
- 제어 / Modbus
- 통신 / ROC
- 문서 / 자료조사

## 발표 로드맵

1차 도메인 분석 · 2차 정상동작 시연 · 3차 위협모델링+공격 · 4차 대책+전후비교
