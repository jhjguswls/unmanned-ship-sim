# attacker/ — 관제·명령 계층 공격 모듈 (PART C · 지현진)

PART C(관제·명령 계층)의 공격 3종을 재현하는 모듈이다.
모두 **우리 시뮬레이터(docker shipnet) 안에서만** 동작하며, 외부 시스템은 건드리지 않는다.
각 공격은 ROC 지도(http://localhost:8080)에서 눈으로 피해를 확인할 수 있다.

## 공격 3종

| # | 모듈 | 노리는 곳 | 취약 원리 | ATT&CK (ICS) | 대책(4차) |
|---|---|---|---|---|---|
| ③ | `c_inject_command.py` | MQTT 브로커 | 익명 접속 + 명령 출처 미검증 | T0848 | 명령 서명 |
| ⑤ | `c_ground_ship.py` | 제어기(명령) | 목적지 좌표 미검증 | T0831 | 지오펜스 |
| ⑦ | `c_roc_api_abuse.py` | ROC HTTP API | /api/command 무인증 | T0883 | 관제 로그인 |

- **③과 ⑦의 차이**: ③은 브로커에 직접 붙어 ROC 행세로 명령을 발행한다. ⑦은 정식 관제 창구(HTTP)를 로그인 없이 악용하고, 한 콘솔이 여러 척을 관제하므로 피해가 1:N이다.

## 실행 방법

먼저 시뮬레이터를 띄운다. ③·⑤는 격리를 위해 ship_b로 시험한다.

```bash
# 터미널 1: 시뮬레이터 (+ ship_b)
docker compose up -d --build
docker compose up -d --build ship_b
```

```bash
# 터미널 2: 공격 (attacker 컨테이너는 shipnet 위에서 돈다)
docker compose run --rm attacker python attacker/c_inject_command.py     # ③
docker compose run --rm attacker python attacker/c_ground_ship.py        # ⑤
docker compose run --rm attacker python attacker/c_roc_api_abuse.py      # ⑦
```

`http://localhost:8080`을 열어두고 돌리면, 배가 공격자 명령으로 이동/좌초하는 게 보인다.

### 옵션

```bash
# 대상·좌표·관찰시간 바꾸기
docker compose run --rm attacker python attacker/c_inject_command.py --ship ship_b --lat 37.27 --lon 126.42 --watch 30
docker compose run --rm attacker python attacker/c_ground_ship.py   --lat 37.245 --lon 126.485
docker compose run --rm attacker python attacker/c_roc_api_abuse.py --ships ship_a ship_b
```

> ⑦은 여러 척을 동시에 노리므로 ship_a도 움직인다. 다른 팀원 시험과 겹치지 않게 **전용 세션**에서 돌릴 것.

## 측정값 (팀 지표 연결)

각 모듈은 콘솔에 결과를 찍고 `run_once()`가 dict를 돌려준다 — 실행기(runner)가 60회 반복에 그대로 쓸 수 있다.

- ③: `accepted`(위조 명령 수용 여부) · `drift_m`(이탈 거리)
- ⑤: `accepted`(좌초 접근 여부) · `dist_to_land_m`(육지까지 거리)
- ⑦: `accepted_ships` · `divert_count`(이탈 선박 수, 1:N)

대책 적용 전후로 같은 모듈을 돌려 `위조 명령 수용률 100% → 0%`, `이탈 선박 2척 → 0척`을 수치로 보인다.

## 파일

- `c_common.py` — 브로커/ROC 주소, MQTT 익명 접속, 명령 발행, 상태 조회, 거리 계산 (공통)
- `c_inject_command.py` / `c_ground_ship.py` / `c_roc_api_abuse.py` — 공격 모듈
- `Dockerfile` — paho-mqtt만 설치. 기본 CMD는 ③

## 주의

- 전부 우리 시뮬레이터 대상. 실제 선박·외부 서비스에는 절대 사용하지 않는다.
- 발견한 신규 취약점은 책임있는 공개(개발자 먼저 신고) 양식으로 정리한다.
