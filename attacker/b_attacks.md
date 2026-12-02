# PART B — 통신 중계 계층 공격 (손찬민)

브로커(MQTT)를 노리는 공격 모듈. 모두 shipnet 안의 attacker 컨테이너에서 실행한다.
> 스크립트를 추가/수정한 뒤에는 이미지 재빌드:  `docker compose build attacker`

| # | 모듈 | 노리는 곳 | 취약 원리 | ATT&CK (ICS) |
|---|---|---|---|---|
| ④ | `b_ghost_ship.py` | 브로커 (상태 보고) | 보고 인증 없음 → 가짜 선박 주입 | T0856 |
| ⑥ | `b_blackout.py`   | 브로커 (전 선박 보고) | 단일 장애점 + 발행 무제한 → 보고 경로 포화(DoS) | T0814 / T0826 |

## ④ 유령선 — 가짜 선박 다수 주입
레이더(8081)·관제(8080)는 `ship/<id>/status` 보고를 그대로 믿고 물표를 그린다.
가짜 선박 상태를 5척 이상 발행하면 **레이더에 유령선이 자선을 둘러싸** 관제 혼란이 생긴다.
```bash
docker compose run --rm attacker python attacker/b_ghost_ship.py
docker compose run --rm attacker python attacker/b_ghost_ship.py --count 8 --seconds 120 --radius-nm 3
```
- **STRIDE** Spoofing / **ATT&CK** T0856 / **대책(4차)** 보고 서명·화이트리스트

## ⑥ 통신 교란 — 관제 블랙아웃(A·B 두절)
여러 프로세스 × 여러 연결로 ROC 구독 경로(`ship/+/status`)를 포화시켜, 진짜 선박 보고까지
버려지게 한다 → ROC가 10초 넘게 못 받으면 A·B가 **'통신 두절'**로 사라진다.
```bash
docker compose run --rm attacker python attacker/b_blackout.py
docker compose run --rm attacker python attacker/b_blackout.py --seconds 25 --procs 12 --conns 6 --size 8192
```
- **확실한 데모**: 브로커(중계)를 잠깐 멈춰 단일 장애점을 직접 보여줄 수도 있다
  ```bash
  docker compose pause broker     # 10초 뒤 8080에서 A·B '통신 두절'
  docker compose unpause broker   # 1초 내 복구
  ```
- **STRIDE** DoS / **ATT&CK** T0814·T0826 / **대책(4차)** 브로커 이중화·레이트리밋·망 분리
