# PART B — 통신 중계 계층 공격 (손찬민)

브로커(MQTT)를 노리는 공격 모듈. 모두 shipnet 안의 attacker 컨테이너에서 실행한다.
> 스크립트를 추가/수정한 뒤에는 이미지 재빌드:  `docker compose build attacker`

| # | 모듈 | 노리는 곳 | 취약 원리 | ATT&CK (ICS) |
|---|---|---|---|---|
| ④ | `b_ghost_ship.py` | 브로커 (상태 보고) | 보고 인증 없음 → 가짜 선박 주입 | T0856 |
| ⑥ | `b_blackout.py`   | 브로커 (진짜 선박 보고) | 보고 인증 없음 → 진짜 id로 위치 위조 → 지도에서 소거 | T0856 / T0832 |

## ④ 유령선 — 가짜 선박 다수 주입
레이더(8081)·관제(8080)는 `ship/<id>/status` 보고를 그대로 믿고 물표를 그린다.
가짜 선박 상태를 5척 이상 발행하면 **레이더에 유령선이 자선을 둘러싸** 관제 혼란이 생긴다.
```bash
docker compose run --rm attacker python attacker/b_ghost_ship.py
docker compose run --rm attacker python attacker/b_ghost_ship.py --count 8 --seconds 120 --radius-nm 3
```
- **STRIDE** Spoofing / **ATT&CK** T0856 / **대책(4차)** 보고 서명·화이트리스트

## ⑥ 통신 교란 — 보고 위조로 관제 화면에서 소거(A·B 사라짐)
진짜 선박 id(`ship/ship_a/status`·`ship/ship_b/status`)에 **화면 밖 좌표(0,0)를 40Hz로 덮어쓴다**.
ROC는 보고를 인증 없이 믿어 마지막 위치가 공격자 값이 되고, 두 배가 **지도에서 밀려나 사라진다**.
멈추면 진짜 보고로 1초 내 복귀. (화이트리스트·망 분리로는 못 막음 — 진짜 id라서. GCS가 Δ로 탐지)
```bash
docker compose run --rm attacker python attacker/b_blackout.py
docker compose run --rm attacker python attacker/b_blackout.py --seconds 25 --hz 40
docker compose run --rm attacker python attacker/b_blackout.py --ships ship_a   # 한 척만
```
- **가용성 변형(두절)**: 브로커(중계)를 잠깐 멈추면 단일 장애점으로 A·B가 '통신 두절'로 사라진다
  ```bash
  docker compose pause broker     # 10초 뒤 8080에서 A·B '통신 두절'
  docker compose unpause broker   # 1초 내 복구
  ```
- **STRIDE** Spoofing / **ATT&CK** T0856·T0832 / **대책(4차)** 보고 서명·ROC 위치검증(GCS 탐지)

---

## 측정 — `b_measure.py` (④·⑥ 지표, 대책 전후 비교)

ROC `/api/state`를 폴링해 지표를 수치로 뽑는다. **대책을 켜고/끄고 같은 명령으로** 돌리면 전후 비교.

```bash
docker compose build attacker        # 스크립트 추가/수정 후 필수

# ④ 유령선 표시 수 (가짜 선박이 ROC에 몇 척 떴나) — 3회 반복 평균
docker compose run --rm attacker python attacker/b_measure.py ghost --count 6 --seconds 30 --runs 3

# ⑥-a 보고 위조(소거) — 화면에서 사라진 배 수  ← b_blackout 으로 공격+측정
docker compose run --rm attacker python attacker/b_measure.py vanish --seconds 25 --runs 3

# ⑥-b 두절(가용성) — 영향 선박 수·두절 시간: 브로커 일시정지로 유발(권장), 창만 측정
docker compose run --rm attacker python attacker/b_measure.py jam --external --seconds 45
#   → 다른 창에서:  docker compose pause broker   (10~15초 뒤)  docker compose unpause broker
```

- **지표**
  - ④ `유령선 표시 수(척)` — 등록(`REGISTERED_SHIPS`, 기본 ship_a,ship_b) 외 선박 수. 대책 켜면 **0척**이 목표.
  - ⑥-a `사라진 배 수(척)` — 보고 위조로 작전구역 밖(기본 50km)으로 밀려난 배. 대책(보고 서명/ROC 위치검증) 켜면 **0척** 목표.
  - ⑥-b `영향 선박 수`·`두절 시간(s)` — age>10s 지속(두절). 망 분리 켜면 **2→1척**.
- 결과는 JSON 요약으로 출력된다(보고서에 그대로 붙일 수 있음).
- **대책**(④ 화이트리스트·⑥ fail-safe/망분리)은 roc/controller에 env 토글로 구현 예정 — 이 측정기는 '화면에 보이는 결과'만 재므로, 대책을 켠 상태로 같은 명령을 다시 돌리면 전후 숫자가 나온다.
---

## 복합 체인 · 시나리오 (B단계)

A → **B(통신 장악·은폐)** → C 로 이어지는 합동 공격에서 B가 맡는 단계.

- **시나리오 문서**: `b_scenario_jam_ghost.md` — "통신 마비·위장" 1편 (서사·위협모델·탐지·대책 전후)
- **통합 실행**: `b_combo_blackout_ghost.py` — 1단계 통신 장악(⑥ `nav/hazards` 덮어쓰기, 옵션 flood) → 2단계 유령선 은폐(④), **은폐 지수** 실시간 출력

```bash
docker compose --profile ship_b up -d --build
docker compose run --rm attacker python attacker/b_combo_blackout_ghost.py --ghosts 8 --seconds 60
docker compose run --rm attacker python attacker/b_combo_blackout_ghost.py --no-jam        # 대조군(은폐만)
docker compose run --rm attacker python attacker/b_combo_blackout_ghost.py --defense-check # 화이트리스트 여부 점검
```

- **은폐 지수** = 유령선 / (유령선 + 실제). 1.0에 가까울수록 진짜가 가짜에 파묻힘.
- 대책(화이트리스트) ON이면 유령선 0척 → 은폐 실패. 전체 대책 비교는 `b_defenses.md` 참고.
### 통합 시나리오 1편 — 유령 함대·실선 소거

두 B공격을 동시에: **⑥ 실선 소거(보고 위조) + ④ 유령 함대(유령선)** → "진짜는 지우고 가짜로 채운다".

- **시나리오 문서**: `b_scenario_erase_fake.md`
- **통합 실행·측정**: `b_combo_vanish_ghost.py` — 사라진 진짜 배·유령선·**기만도** 실시간 출력

```bash
docker compose --profile ship_b up -d --build
docker compose run --rm attacker python attacker/b_combo_vanish_ghost.py --ghosts 8 --seconds 60
# 대책 ON(전후): hardened 오버레이 얹고 동일 실행 → 진짜 2척만, 기만도 0.00
```
- 전/후: 기만도 **1.00 → 0.00** (지오펜스+화이트리스트, ROC·레이더 양쪽).
