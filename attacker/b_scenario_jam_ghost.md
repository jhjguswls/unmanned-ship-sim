# 시나리오 1편 — "통신 마비·위장" (통신 장악 + 유령선 은폐)

> PART B(통신 중계 계층 · MQTT 브로커) · 손찬민
> 복합 공격 체인 A → **B** → C 중 **B 단계**를 중심으로 기술한다.
> 관련 코드: `attacker/b_combo_blackout_ghost.py` (B단계 통합 실행), `b_jam_hazards.py`(①장악), `b_ghost_ship.py`(②은폐)

---

## 0. 개요
| 항목 | 내용 |
|---|---|
| 시나리오명 | 통신 마비·위장 (Comms Blackout & Deception) |
| 담당 | B · 손찬민 (통신 중계 계층) |
| 사용 공격 | ⑥ 통신 교란(장악) + ④ 유령선(은폐) |
| 목표 | 관제 상황인지(SA)를 무너뜨려 **진짜 사건을 은폐**하고, C단계 명령 주입의 발판을 만든다 |
| 체인 위치 | A(선박 OT 교란)로 흔든 뒤 → **B(통신 장악·은폐)** → C(명령 주입·좌초) |

---

## 1. 위협 모델 매핑
| 단계 | 공격 | STRIDE | MITRE ATT&CK for ICS | 악용 취약점 |
|---|---|---|---|---|
| 1. 통신 장악 | 안전정보 방송(nav/hazards) 덮어쓰기 | Spoofing · DoS | T0832 Manipulation of View · T0856 Spoof Reporting | 방송 출처 인증 없음, `allow_anonymous true` |
| 1. (옵션) 관제 부하 | ROC 구독 경로 flood | DoS | T0814 DoS · T0826 Loss of Availability | 단일 브로커(단일 장애점), 발행 레이트리밋 없음 |
| 2. 유령선 은폐 | 가짜 선박 다수 주입 | Spoofing | T0856 Spoof Reporting Message | 보고 발신자 인증 없음, 화이트리스트 없음 |

---

## 2. 표적 자산
- **MQTT 브로커(단일)** — 모든 선박·육상 통신의 중계점(단일 장애점).
- **`nav/hazards`** — 레이더가 배에 보내는 암초·육지 방송(안전정보). 출처 인증 없음.
- **`ship/+/status`** — 선박 상태 보고 토픽. ROC·레이더·GCS가 그대로 신뢰해 물표로 그림.
- **관제측 소비자** — ROC(8080)·레이더(8081)·GCS(8082).

## 3. 공격 전제(악용되는 설계 결함)
1. 브로커 `allow_anonymous true` — 자격증명 없이 누구나 발행·구독.
2. 토픽 수준 접근통제(ACL) 없음 — 공격자가 선박/레이더 토픽에 자유롭게 발행.
3. 보고·방송에 **무결성/출처 서명 없음** — 진짜/가짜 구분 불가.
4. 통신이 **단일 브로커**에 집중 — 한 곳 장악이 전체로 번짐.

---

## 4. 시나리오 서사

**[평시]**
ship_a·ship_b가 정상 보고. 레이더는 2초마다 `nav/hazards`로 암초·육지를 방송하고,
배는 이를 받아 자동 회피한다. ROC·레이더·GCS는 실제 2척만 깔끔하게 표시한다.

**[1단계 · 통신 장악]**
공격자(attacker 컨테이너)가 `nav/hazards`에 **가짜 "이상 없음"(암초·육지 빈 목록)** 방송을
레이더보다 훨씬 빠른 주기(0.03s)로 retain 주입한다. 정상 방송이 가짜로 덮여,
배는 장애물을 **못 보는 상태(블라인드)**가 된다.
(옵션) 동시에 ROC 구독 경로에 flood를 걸어 관제 화면에 부하를 준다.

**[2단계 · 유령선 은폐]**
공격자가 자선(ship_a) 주위에 **유령선 6척 이상**을 `ship/<id>/status`로 주입한다.
유령선은 그럴듯한 이름·침로·속력으로 '살아있는 것처럼' 움직이며 자선을 따라다닌다.
→ 레이더·ROC 화면이 가짜 물표로 가득 차고, 관제사는 **진짜 배와 가짜를 구분하지 못한다**.
**은폐 지수** = 유령선 / (유령선 + 실제) 가 1.0에 근접 → 진짜 상황이 가짜 사이에 파묻힌다.

**[핸드오프 → C단계]**
이 블라인드·혼란 상태에서 C가 **원격 명령 주입(③)** 또는 **좌초 유도(⑤)**를 수행한다.
관제사는 유령선 소동에 시선이 뺏기고 안전정보도 가짜라, **실제 조작을 알아채지 못한다**.

**[결과]**
단독 공격이면 눈에 띌 조작이, 통신 장악·은폐 아래에서는 **탐지·대응이 지연**된다.
자율운항 안전기능(회피)도 통신에 의존하므로 1단계에서 함께 무력화된다.

---

## 5. 재현 절차
```bash
docker compose build attacker
docker compose --profile ship_b up -d --build         # 배 2척 가동

# B단계 통합 실행 (1단계 장악 → 3초 뒤 2단계 은폐, 은폐지수 실시간 출력)
docker compose run --rm attacker python attacker/b_combo_blackout_ghost.py --ghosts 8 --seconds 60

# 관제 화면 부하까지: flood 동시 가동
docker compose run --rm attacker python attacker/b_combo_blackout_ghost.py --ghosts 8 --seconds 60 --flood

# 대조군: 통신 장악 없이 은폐만 (장애물은 보이지만 유령선 혼란은 발생)
docker compose run --rm attacker python attacker/b_combo_blackout_ghost.py --no-jam
```
관찰: `http://localhost:8081`(레이더)·`http://localhost:8080`(ROC)에서 유령선이 자선을 둘러싸는지,
`http://localhost:8082`(GCS)에서 실제/보고 교차검증이 어떻게 흔들리는지 확인.

---

## 6. 관측·피해 지표
| 지표 | 의미 | 평시 | 공격 중 |
|---|---|---|---|
| 유령선 표시 수 | ROC/레이더의 미등록 물표 수 | 0 | 6~8척 |
| 은폐 지수 | 가짜 물표 비율 g/(g+real) | 0.00 | 0.75~0.80 |
| 안전정보 상태 | nav/hazards 암초·육지 수 | 정상 | 0(블라인드) |
| 상황인지(SA) | 관제사의 진짜 식별 가능성 | 정상 | 붕괴 |

## 7. 탐지 포인트(방어팀 관점)
- 보고에 `cmd_source:"ghost"` 표식 / **등록 목록에 없는 선박 id**가 다수 등장.
- `ship/+/status` **발행 레이트 급증**(정상 선박 수를 크게 초과).
- `nav/hazards`의 **source 가 정상 레이더가 아님**(`attacker-jam`), 방송 주기 비정상.
- 동일 시간대 ROC/레이더/GCS 물표 수 급증 + 안전정보 급감의 **동시 발생**.

## 8. 대책 및 전후
| 대책 | 효과 | 전 → 후 |
|---|---|---|
| **화이트리스트**(`SHIP_WHITELIST`) | 미등록 유령선 보고 차단 → 은폐 무력화 | 유령선 6~8척 → **0척** |
| **방송 인증 / 전용 채널** | 정상 레이더 방송만 신뢰 → 장악 차단 | 블라인드 → 정상 안전정보 |
| **망 분리(broker2)** | 한 브로커 장악이 전 선박으로 안 번짐 | 영향 2척 → **1척** |

빠른 확인: `docker compose run --rm attacker python attacker/b_combo_blackout_ghost.py --defense-check`
→ 화이트리스트 ON이면 "미등록 0척 → 은폐 무력화"로 출력된다.
대책 ON 전체 비교:
```bash
docker compose -f docker-compose.yml -f docker-compose.hardened.yml -f docker-compose.segmented.yml \
  --profile ship_b up -d --build
docker compose ... run --rm attacker python attacker/b_combo_blackout_ghost.py --ghosts 8 --seconds 60
#   기대: 유령선 0척 · 은폐지수 0.00 → 위장 실패
```

## 9. 복합 체인에서의 B단계 위치
```
 A: 선박 OT 교란            B: 통신 장악·은폐 (본 문서)          C: 관제·명령
 ───────────────        ─────────────────────────────        ──────────────
 ① GPS 스푸핑      →     ⑥ nav/hazards 장악(블라인드)    →     ③ 원격 명령 주입
 ② 조타 탈취             + ④ 유령선 은폐(SA 붕괴)                ⑤ 좌초 유도
                         "진짜 사건을 가짜로 덮어 C의 조작을 숨김"
```
B는 **공격의 '은폐막'** 을 제공한다: A가 만든 이상을 가리고, C의 조작을 탐지되지 않게 한다.

## 10. 결론
통신 계층의 **무결성·가용성**이 없으면, 선박 측 안전기능과 관제 측 감시가 **동시에** 무너진다.
방어는 단일 지점이 아니라 **보고·방송 인증 + 접근통제 + 망 분리**의 심층방어로 가야 한다.
