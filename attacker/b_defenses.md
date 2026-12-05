# PART B — 대책(방어) 구현 (손찬민)

공격 측정의 '대책 적용 후' 숫자를 뽑기 위한 방어. **env 토글(기본 꺼짐)** 로 추가해 기존 동작은 그대로 둔다.
오버레이 파일을 얹으면 한 번에 켜진다.

| 공격 | 대책 | 구현 위치 | 켜는 법(오버레이) |
|---|---|---|---|
| ④ 유령선 | **등록 선박 화이트리스트** (보고 인증 대체) | `roc/roc.py`, `radar/radar.py` | `docker-compose.hardened.yml` |
| ⑥ 통신 교란 | **통신 두절 시 fail-safe(안전 정지)** | `controller/controller.py` | `docker-compose.hardened.yml` |
| ⑥ 통신 교란 | **브로커 자원 제한**(연결·큐·페이로드) | `roc/mosquitto.hardened.conf` | `docker-compose.hardened.yml` |
| ⑥ 통신 교란 | **망 분리 / 브로커 이중화** | `roc·radar·gcs`(양쪽 구독) + `broker2` | `docker-compose.segmented.yml` |
| ⑥ 통신 교란(보고 위조) | **ROC·레이더 작전구역 지오펜스** | `roc/roc.py`, `radar/radar.py` | `docker-compose.hardened.yml` |

> 대책마다 '무엇을' 줄이는지가 다르다. 아래 '지표 매핑'을 보고 측정 지표와 짝지어야 전후 비교가 의미 있다.

## ④ 화이트리스트
ROC(와 레이더)가 `ship/+/status`를 받을 때 **등록되지 않은 선박 id의 보고를 버린다** → 유령선이 화면에 뜨지 않는다.
- 끔(기본): `SHIP_WHITELIST` 비움 → 모든 보고 허용(기존 동작)
- 켬: `SHIP_WHITELIST=ship_a,ship_b`
- 측정: `b_measure.py ghost` → 유령선 표시 수 **N척 → 0척**
- 실측: **6척 → 0척** (3회 모두) ✅

## ⑥ fail-safe (통신 두절 시 안전 정지)
제어기가 브로커 연결이 `FAILSAFE_SEC`초 넘게 끊기면 **추진을 끄고 타를 중앙으로**(안전 hold) 둔다.
통신이 돌아오면 자동 복귀. 상태 보고에 `failsafe: true` 로 표시.
- 끔(기본): `FAILSAFE_SEC=0` / 켬: `FAILSAFE_SEC=5`
- **줄이는 것 = '두절 중 위험 거동'(엉뚱한 항주·좌초)**. 두절 '시간'이나 '영향 선박 수'를 줄이는 게 아니다.

## ⑥ 브로커 자원 제한
`mosquitto.hardened.conf` — `max_connections`·`max_queued_messages`·`message_size_limit`로
연결 폭주·대용량 페이로드(flood) 공격을 완화.
- **줄이는 것 = flood형 공격의 두절**. 단, 기본 mosquitto는 단순 flood를 잘 견뎌서(=`b_blackout.py`가 두절을 못 일으킴) 이 대책의 전후 차이는 작게 나온다. `pause broker`로 일으킨 두절에는 효과 없음(브로커 자체가 멈추므로).

## ⑥ 망 분리 / 브로커 이중화  ← 신규
ship_b를 **별도 브로커(broker2)** 에 붙이고, 관제측(ROC·레이더·GCS)은 **두 브로커를 모두 구독**한다.
명령도 양쪽으로 발행해 어느 브로커의 배든 제어된다. (`BROKER2_HOST`가 비면 기존 단일 브로커 동작)
- 켬: `docker-compose.segmented.yml` 오버레이
- **줄이는 것 = '영향 선박 수'**. 주 브로커(broker)를 교란·정지해도 broker2의 ship_b는 계속 보인다 → **2척 → 1척**.
- 한계: 레이더 암초 방송(`nav/hazards`)은 주 브로커로만 나가, 망 분리 중 ship_b의 암초 수신은 제한(⑤와 무관, 알려진 한계).

## ⑥-a 보고 위조 — ROC·레이더 작전구역 지오펜스
공격자가 진짜 id(`ship/ship_a/status`)로 화면 밖 좌표(0,0)를 보내 배를 지도에서 소거하는 공격(⑥-a).
ROC·레이더(8080·8081)가 보고를 저장하기 전에 **보고 위치가 작전구역(중심±`GEOFENCE_KM`) 안인지** 검사해,
밖이면 **위조로 보고 거부**한다(직전 정상 위치 유지 → 배가 안 사라짐).
- 끔(기본): `GEOFENCE_KM=0` / 켬: `GEOFENCE_KM=100` (hardened 오버레이). 중심은 `GEOFENCE_LAT/LON`(기본 37.30,126.38).
- **절대 위치 검사**라 정상 선박(작전구역 내 ~10km)은 절대 안 걸리고 시뮬 배속·발행주기와 무관. (0,0)은 13,000km → 거부.
- **줄이는 것 = '사라진 배 수'**. 실측: 사라진 배 **2척 → 0척**(roc.py 검증).
- 화이트리스트·망 분리로는 못 막는 '진짜 id 위치 위조'를 막는 예방책. (GCS(8082)는 Δ로 탐지)

전후 측정:
```bash
# 전(대책 OFF)
docker compose --profile ship_b up -d --build
docker compose run --rm attacker python attacker/b_measure.py vanish --seconds 25 --runs 3   # 사라진 배 2척
# 후(대책 ON)
docker compose -f docker-compose.yml -f docker-compose.hardened.yml --profile ship_b up -d --build
docker compose -f docker-compose.yml -f docker-compose.hardened.yml run --rm attacker python attacker/b_measure.py vanish --seconds 25 --runs 3   # 0척
```

## 지표 ↔ 대책 매핑 (중요)
| ⑥ 측정 지표 | 그 지표를 줄이는 대책 |
|---|---|
| 유령선 표시 수(④) | 화이트리스트 |
| 두절 중 위험 거동 | fail-safe |
| flood로 인한 두절 | 브로커 자원 제한 |
| **영향 선박 수** | **망 분리(broker2)** |
| **화면에서 사라진 배 수(보고 위조)** | **ROC·레이더 작전구역 지오펜스(GEOFENCE_KM)** |
| **화면에서 사라진 배 수(보고 위조)** | **보고 서명/ROC 위치검증** (화이트리스트·망분리 ✗ · GCS는 탐지) |

## 측정: ④ 전후
```bash
docker compose build attacker
# 전
docker compose up -d --build
docker compose run --rm attacker python attacker/b_measure.py ghost --runs 3   # ≈6척
# 후
docker compose -f docker-compose.yml -f docker-compose.hardened.yml up -d --build
docker compose -f docker-compose.yml -f docker-compose.hardened.yml run --rm attacker python attacker/b_measure.py ghost --runs 3   # 0척
```

## 측정: ⑥ 전후 (영향 선박 수, 망 분리)
`b_blackout.py` flood는 브로커를 못 뚫으므로, **브로커 일시정지**로 두절을 확실히 일으켜 측정한다.
```bash
# [전] 단일 브로커
docker compose --profile ship_b up -d --build
#   창1:
docker compose run --rm attacker python attacker/b_measure.py jam --external --seconds 45
#   창2: (창1 시작 직후)
docker compose pause broker        # 10~15초 뒤
docker compose unpause broker
#   기대: 영향 2척(ship_a, ship_b), 두절 ≈15s

# [후] 망 분리
docker compose -f docker-compose.yml -f docker-compose.segmented.yml --profile ship_b up -d --build
#   창1:
docker compose -f docker-compose.yml -f docker-compose.segmented.yml run --rm attacker python attacker/b_measure.py jam --external --seconds 45
#   창2:
docker compose pause broker        # 10~15초 뒤
docker compose unpause broker
#   기대: 영향 1척(ship_a 만; ship_b는 broker2로 생존)
```
> fail-safe 효과까지 함께 보이려면 hardened + segmented 를 같이 얹는다:
> `-f docker-compose.yml -f docker-compose.hardened.yml -f docker-compose.segmented.yml`

## 실측 요약
- ④ 유령선: 6척 → **0척** ✅
- ⑥ 통신 교란(두절): 기준(전) **영향 2척 / 두절 ship_a 18.0s·ship_b 14.4s** (pause broker) → 망 분리(후) **영향 1척** 기대
- ⑥ 통신 교란(보고 위조·소거): **사라진 배 2척 → 0척** (MAX_JUMP_KM=5, roc.py 검증) · GCS는 Δ 불일치 탐지
