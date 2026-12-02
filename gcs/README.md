# 육상 GCS (Ground Control Station) — localhost:8082

육상에서 **레이더·신호로 선박 상태와 GPS 무결성을 직접 확인**하는 관제 화면.
8080(ROC 지도)·8081(선박 레이더)과 달리, 이 화면의 핵심은 **GPS 무결성 교차검증**이다.

## 무엇을 보여주나 (배 2척, 각 4패널)
- **자세·항법계(PFD)** — 침로, SOG, 타각
- **현재 위치·전자 지도** — 보고 위치(● 청록)와 실제 위치(○ 흰색)를 함께 표시
- **육상 레이더·교차검증** — 보고 vs 실제의 차이(Δ)와 판정(일치/불일치)
- **상태** — 현재 GPS 좌표 · GPS 무결성 · MODE · 신호 수신

## 어떻게 동작하나
| 값 | 출처 | 설명 |
|---|---|---|
| 보고 위치 | MQTT `ship/<id>/status` | 배(제어기)가 **보고한** 위치. GPS 스푸핑되면 가짜 |
| 실제 위치 | 센서 NMEA(UDP) | 육상 레이더/수신기가 본 **실제** 위치(ground truth) |

- 센서의 **OpenCPN 출력을 GCS로 돌려** 받는다(docker-compose의 `OPENCPN_HOST=gcs`).
  - `ship_a_sensor → gcs:12001`, `ship_b_sensor → gcs:12002` (SHIP_PORTS로 매핑)
- **GPS 스푸핑은 '제어기'의 NMEA 입력(10110)을 노린다.** 센서가 GCS로 보내는 실제 위치는
  오염되지 않으므로, 두 위치의 차이(Δ)로 스푸핑을 **탐지**한다.
- 판정: Δ ≤ `GPS_THRESHOLD_M`(기본 150m) → **정상**, 넘으면 → **불일치(GPS 스푸핑 의심)**.

## 실행
```bash
docker compose up -d --build          # gcs 포함 전체 실행
docker compose up -d --build ship_b   # 배 B도 감시하려면
# 브라우저: http://localhost:8082
```

## GPS 스푸핑 탐지 시연
```bash
# ① GPS 스푸핑 공격 (A 모듈) — 제어기의 NMEA 입력에 가짜 위치 주입
docker compose build attacker
docker compose run --rm attacker python attacker/a_ship_ot.py gps-spoof --ship ship_a
```
8082에서 ship_a의 **보고(●)와 실제(○) 마커가 벌어지고**, 상태가 **'불일치(GPS 스푸핑 의심)'**로 바뀐다.
= 연구의 "레이더 교차 검증" 대책을 탐지 수준에서 구현한 것.

## 참고 / 한계
- 센서의 OpenCPN 슬롯을 GCS 실제위치 피드로 쓴다. **내 PC의 OpenCPN**으로 다시 보내려면
  `docker-compose.yml`의 `ship_a_sensor`에서 `OPENCPN_HOST=host.docker.internal`, `OPENCPN_PORT=10110`으로 되돌린다
  (단, 그러면 ship_a의 GCS 실제위치 피드는 끊긴다 — 둘 중 하나).
- 실제 위치가 안 들어오면(교차검증 불가) 상태는 **'관측 없음'**으로 표시된다.
- 롤·피치는 시뮬레이터에 없어 PFD는 수평선을 평평하게 둔다.
