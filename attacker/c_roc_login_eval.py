"""
관제 로그인 대책 전후 비교 측정 — ⑦ 관제국 침해 방어 (PART C · 지현진)
================================================================
⑦ 관제국 침해는 ROC의 HTTP /api/command 를 '인증 없이' 직접 호출해, 한 번에
여러 척을 이탈시키는 공격이다(1:N). 관제 로그인 대책은 명령 호출에 토큰 인증을
요구해, 인증 없는 호출을 401로 거부한다.

이 스크립트는 '인증 없는 goto' 를 전 선박에 보내 '이탈한 선박 수'를 측정한다.
대책 토글은 ROC의 /api/set_defense (실험 제어) 로 하며 재시작이 필요 없다.

  측정 지표: 무인증 1:N 이탈 선박 수  OFF 2척 → ON 0척

추가 검증: ON 상태에서 '인증(토큰) 있는 정상 명령' 도 보내, 대책이 정상 운용은
  그대로 통과시키는지 확인한다. ※ 측정 편의로 토큰을 읽어 쓴다(실제론 운항자만 보유).

  실행:  docker compose run --rm attacker python attacker/c_roc_login_eval.py
  (ship_a·ship_b 둘 다 켠 상태에서 — 1:N 이므로)
"""
import os
import json
import time
import argparse
import urllib.request
import urllib.error

import c_common as cc

DIVERT_LAT, DIVERT_LON = 37.270, 126.400          # 두 순찰 구역 밖 바다 (육지 아님)
ROC_TOKEN = os.environ.get("ROC_TOKEN", "")        # 측정 편의(정상 명령 검증용)


def post(path, body, token=None):
    url = cc.ROC_BASE.rstrip("/") + path
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-ROC-Token"] = token
    req = urllib.request.Request(url, data=json.dumps(body).encode(),
                                 headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=4) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, None
    except Exception as e:
        return None, str(e)


def set_roc_auth(on):
    post("/api/set_defense", {"roc_auth": on})


def reset_ships(ships, token=None):
    for sid in ships:
        post("/api/command", {"ship_id": sid, "cmd": "resume"}, token=token)


def divert_all(ships, token=None):
    """전 선박에 goto(육지 아님 바다). 반환 [(ship, http_status)]."""
    res = []
    for sid in ships:
        st, _ = post("/api/command",
                     {"ship_id": sid, "cmd": "goto", "lat": DIVERT_LAT, "lon": DIVERT_LON},
                     token=token)
        res.append((sid, st))
    return res


def diverted(ships):
    """잠시 뒤 실제로 이탈(mode=goto)한 선박 목록."""
    time.sleep(2.0)
    state = cc.get_state()
    return [sid for sid in ships if state.get(sid, {}).get("mode") == "goto"]


def run(ships=None, trials=1):
    state = cc.get_state()
    targets = ships if ships else sorted(state.keys())
    if not targets:
        print("대상 배가 없다. ship_a·ship_b 를 먼저 켜라.", flush=True)
        return {"error": "no ships"}
    n = len(targets)
    print(f"대상 선박 {n}척: {targets}", flush=True)

    counts = {}
    for label, on in [("관제 로그인 OFF (대책 없음)", False), ("관제 로그인 ON (대책 적용)", True)]:
        set_roc_auth(False)
        reset_ships(targets)                    # 순찰로 리셋(대책 끈 상태)
        time.sleep(2.0)
        set_roc_auth(on)
        time.sleep(1.0)
        print(f"\n== {label} ==", flush=True)
        res = divert_all(targets, token=None)   # 공격: 인증 없이 호출
        for sid, st in res:
            verdict = "이탈(수용)" if st == 200 else f"거부(HTTP {st})"
            print(f"  {sid}: HTTP {st} → {verdict}", flush=True)
        div = diverted(targets)
        counts[label] = len(div)
        print(f"  → 무인증 호출로 이탈한 선박 {len(div)}/{n}  {div}", flush=True)

    # 추가: 인증(토큰) 있는 정상 명령은 통과하는지
    legit = "(토큰 없음 — 생략)"
    if ROC_TOKEN:
        set_roc_auth(True)
        reset_ships(targets, token=ROC_TOKEN)
        time.sleep(2.0)
        divert_all(targets, token=ROC_TOKEN)    # 정상: 인증된 호출
        dl = diverted(targets)
        legit = f"{len(dl)}/{n} 이탈(수용)"
        print(f"\n== 참고: 관제 로그인 ON + 인증(토큰) 있는 정상 명령 ==\n  → 정상 명령 이탈 {legit}", flush=True)

    # 정리
    set_roc_auth(False)
    reset_ships(targets)
    off = counts["관제 로그인 OFF (대책 없음)"]
    on = counts["관제 로그인 ON (대책 적용)"]
    print(f"\n[결과] ⑦ 관제국 침해 — 무인증 1:N 이탈 선박: OFF {off}척 → ON {on}척", flush=True)
    print(f"       (대책 ON 에서 인증된 정상 명령은 통과: {legit})", flush=True)
    print("       관제 API 토큰 인증으로 무인증 호출을 거부하되, 정상 운용은 유지한다.", flush=True)
    return {"attack": "roc_api_abuse", "defense": "roc_login",
            "diverted_off": off, "diverted_on": on, "ships": n}


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="관제 로그인 대책 전후 비교 측정")
    ap.add_argument("--ships", nargs="*", default=None, help="대상 배 지정(비우면 ROC에 보이는 모든 배)")
    a = ap.parse_args()
    run(a.ships)
