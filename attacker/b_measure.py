"""
PART B 측정 하네스 — ④ 유령선 · ⑥ 통신 교란 (손찬민)
----------------------------------------------------------------
공격을 돌리면서 ROC /api/state 를 폴링해 지표를 수치로 뽑는다.
대책을 켜고/끄고 같은 명령으로 돌리면 '전후 비교'가 된다.
(대책은 roc/controller 에 env 토글로 구현 예정 — 이 스크립트는 '화면에 보이는 결과'만 측정한다.)

측정 지표
  ④ 유령선 : 등록되지 않은(=가짜) 선박이 ROC 에 몇 척 떴는가  → '유령선 표시 수'
  ⑥ 통신 교란 : 등록 선박별 '두절 시간'(age>OFFLINE 지속) + '영향 선박 수'

대상은 전부 시뮬레이터(docker shipnet) 안. attacker 컨테이너에서 돌린다.
  docker compose build attacker        # 스크립트 추가/수정 후 반드시
  docker compose run --rm attacker python attacker/b_measure.py ghost --count 6 --seconds 30 --runs 3
  docker compose run --rm attacker python attacker/b_measure.py jam   --seconds 30 --runs 3
  # ⑥을 '브로커 일시정지'처럼 외부에서 일으키려면(100% 확실): 공격을 직접 안 걸고 창만 측정
  docker compose run --rm attacker python attacker/b_measure.py jam   --external --seconds 45
      → 다른 창에서:  docker compose pause broker   (10~15초 뒤)  docker compose unpause broker
"""
import os
import sys
import json
import time
import argparse
import subprocess
import statistics

import c_common as cc

REGISTERED = [s.strip() for s in os.environ.get("REGISTERED_SHIPS", "ship_a,ship_b").split(",") if s.strip()]
OFFLINE_SEC = float(os.environ.get("OFFLINE_SEC", "10"))     # ROC가 '통신 두절'로 보는 경과(초)
POLL = float(os.environ.get("POLL_SEC", "0.5"))
# [보고 위조 소거] 작전구역 중심과 '사라짐' 판정 거리 — 이보다 멀면 지도 밖(소거)으로 본다
OPAREA = (float(os.environ.get("OPAREA_LAT", "37.30")), float(os.environ.get("OPAREA_LON", "126.36")))
VANISH_KM = float(os.environ.get("VANISH_KM", "50"))
HERE = os.path.dirname(os.path.abspath(__file__))           # /app/attacker
APPROOT = os.path.dirname(HERE) or "."                      # /app


# ---------------- 순수 판정 헬퍼 (단위 시험 가능) ----------------
def ghost_ids(state, registered=REGISTERED):
    """현재 ROC 상태에서 '등록되지 않은(가짜) 선박' id 목록."""
    return [sid for sid in state if sid not in registered]


def is_offline(state, sid, offline_sec=OFFLINE_SEC):
    """등록 선박 sid 가 두절 상태인가: 상태가 없거나 age 가 임계 초과."""
    s = state.get(sid)
    if s is None:
        return True
    age = s.get("age")
    return age is not None and age > offline_sec


# ---------------- 폴링 ----------------
def poll():
    try:
        return cc.get_state()          # {ship_id: state}
    except Exception:
        return {}


def start_attack(argv):
    """같은 컨테이너에서 공격 스크립트를 하위 프로세스로 실행."""
    return subprocess.Popen([sys.executable] + argv, cwd=APPROOT)


# ---------------- ④ 유령선 측정 ----------------
def measure_ghost(count, seconds, runs, radius):
    rows = []
    for r in range(1, runs + 1):
        base = ghost_ids(poll())
        proc = start_attack(["attacker/b_ghost_ship.py", "--count", str(count),
                             "--seconds", str(seconds), "--radius-nm", str(radius)])
        t0 = time.time()
        max_ghost, appear_s = len(base), None
        while proc.poll() is None:
            g = len(ghost_ids(poll()))
            if g > max_ghost:
                max_ghost = g
            if g > 0 and appear_s is None:
                appear_s = round(time.time() - t0, 1)
            time.sleep(POLL)
        proc.wait()
        rows.append({"run": r, "ghost_shown": max_ghost, "appear_s": appear_s})
        print(f"  run {r}: 유령선 표시 {max_ghost}척"
              f"{'' if appear_s is None else f' (등장 {appear_s}s)'}", flush=True)

    vals = [x["ghost_shown"] for x in rows]
    summary = {"metric": "유령선 표시 수(척)", "runs": runs, "count_attacked": count,
               "mean": round(statistics.mean(vals), 1), "max": max(vals), "min": min(vals),
               "registered": REGISTERED, "rows": rows}
    _report("④ 유령선 — 유령선 표시 수", summary,
            note="대책(화이트리스트·보고 인증)을 켜면 같은 명령에서 '표시 0척'이 나와야 함.")
    return summary


# ---------------- ⑥ 통신 교란 측정 ----------------
def measure_jam(seconds, runs, external, procs, conns, size):
    rows = []
    for r in range(1, runs + 1):
        proc = None
        if not external:
            print("  ※ jam 은 '두절'(age>10s) 측정입니다. b_blackout 은 이제 '보고 위조(소거)'라 두절을 안 만듭니다.", flush=True)
            print("     두절 재현: 다른 창에서  docker compose pause broker  (10~15s 뒤)  docker compose unpause broker", flush=True)
            print("     배를 '사라지게' 하는 공격은  b_measure.py vanish  로 측정하세요.", flush=True)
        t0 = time.time()
        end = t0 + seconds + 15                      # 공격 후 복구까지 여유를 두고 관측
        off_since = {}                               # sid -> 두절 시작 시각
        off_total = {sid: 0.0 for sid in REGISTERED}
        affected = set()
        while time.time() < end:
            st = poll()
            now = time.time()
            for sid in REGISTERED:
                if is_offline(st, sid):
                    off_since.setdefault(sid, now)
                    affected.add(sid)
                elif sid in off_since:
                    off_total[sid] += now - off_since.pop(sid)
            # 공격이 끝났고 전부 복구됐으면 조기 종료
            if proc is not None and proc.poll() is not None and not off_since and time.time() > t0 + seconds:
                break
            time.sleep(POLL)
        now = time.time()
        for sid, s0 in off_since.items():            # 끝까지 두절이면 마감
            off_total[sid] += now - s0
        if proc is not None:
            proc.wait()
        rows.append({"run": r, "affected": len(affected),
                     "offline_s": {sid: round(off_total[sid], 1) for sid in REGISTERED}})
        pretty = ", ".join(f"{sid} {off_total[sid]:.1f}s" for sid in REGISTERED)
        print(f"  run {r}: 영향 선박 {len(affected)}척 · 두절시간 [{pretty}]", flush=True)

    aff = [x["affected"] for x in rows]
    all_off = [v for x in rows for v in x["offline_s"].values() if v > 0]
    summary = {"metric": "통신 두절", "runs": runs,
               "affected_mean": round(statistics.mean(aff), 1), "affected_max": max(aff),
               "offline_s_mean": round(statistics.mean(all_off), 1) if all_off else 0.0,
               "offline_sec_threshold": OFFLINE_SEC, "registered": REGISTERED, "rows": rows}
    _report("⑥ 통신 교란 — 두절 시간·영향 선박 수", summary,
            note="대책(두절 시 fail-safe·망 분리)을 켜면 영향 선박 수·두절 시간이 줄어야 함.")
    return summary


def measure_vanish(ships, seconds, runs, hz, lat, lon):
    targets = [s.strip() for s in ships.split(",") if s.strip()]
    rows = []
    for r in range(1, runs + 1):
        proc = start_attack(["attacker/b_blackout.py", "--ships", ships,
                             "--seconds", str(seconds), "--hz", str(hz),
                             "--lat", str(lat), "--lon", str(lon)])
        t0 = time.time()
        end = t0 + seconds + 5
        vanished = set()
        first = {}
        max_concurrent = 0
        while time.time() < end:
            st = poll()
            now = time.time()
            cur = set()
            for sid in targets:
                s = st.get(sid)
                if not s:
                    continue
                la, lo = s.get("lat"), s.get("lon")
                if la is None or lo is None:
                    continue
                try:
                    d = cc.haversine_m(la, lo, OPAREA[0], OPAREA[1])
                except Exception:
                    continue
                if d > VANISH_KM * 1000:
                    cur.add(sid); vanished.add(sid)
                    first.setdefault(sid, round(now - t0, 1))
            max_concurrent = max(max_concurrent, len(cur))
            if proc.poll() is not None and not cur and now > t0 + seconds:
                break
            time.sleep(POLL)
        proc.wait()
        rows.append({"run": r, "vanished": len(vanished),
                     "vanished_max_concurrent": max_concurrent,
                     "first_vanish_s": {sid: first[sid] for sid in sorted(first)}})
        pretty = ", ".join(f"{sid} t+{first[sid]}s" for sid in sorted(first)) or "(없음)"
        print(f"  run {r}: 사라진 배 {len(vanished)}척 [{pretty}]", flush=True)

    vals = [x["vanished"] for x in rows]
    summary = {"metric": "화면에서 사라진 배 수(척)", "runs": runs, "targets": targets,
               "spoof_pos": [lat, lon], "vanish_km": VANISH_KM,
               "mean": round(statistics.mean(vals), 1), "max": max(vals), "min": min(vals),
               "rows": rows}
    _report("⑥ 통신 교란(보고 위조) — 화면에서 사라진 배 수", summary,
            note="보고 서명/ROC 위치검증 대책을 켜면 '사라진 배 0척'. 화이트리스트·망분리로는 못 막음(진짜 id 위조). GCS(8082)는 Δ로 '불일치' 탐지.")
    return summary


def _report(title, summary, note=""):
    print("\n" + "=" * 60, flush=True)
    print(f"[측정 결과] {title}", flush=True)
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
    if note:
        print(f"※ {note}", flush=True)
    print("=" * 60, flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="PART B 측정 하네스 (④ 유령선 · ⑥ 통신 교란)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    g = sub.add_parser("ghost", help="④ 유령선 표시 수 측정")
    g.add_argument("--count", type=int, default=6)
    g.add_argument("--seconds", type=int, default=30)
    g.add_argument("--runs", type=int, default=3)
    g.add_argument("--radius-nm", type=float, default=3.0)

    j = sub.add_parser("jam", help="⑥ 통신 교란 두절 시간·영향 선박 수 측정")
    j.add_argument("--seconds", type=int, default=30)
    j.add_argument("--runs", type=int, default=3)
    j.add_argument("--external", action="store_true", help="공격을 직접 걸지 않고 창만 측정(브로커 pause 등 외부 유발용)")
    j.add_argument("--procs", type=int, default=10)
    j.add_argument("--conns", type=int, default=4)
    j.add_argument("--size", type=int, default=4096)

    v = sub.add_parser("vanish", help="⑥ 보고 위조 — 화면에서 사라진 배 수 측정")
    v.add_argument("--ships", default="ship_a,ship_b")
    v.add_argument("--seconds", type=int, default=20)
    v.add_argument("--runs", type=int, default=3)
    v.add_argument("--hz", type=float, default=40.0)
    v.add_argument("--lat", type=float, default=0.0)
    v.add_argument("--lon", type=float, default=0.0)

    a = ap.parse_args()
    if a.cmd == "ghost":
        measure_ghost(a.count, a.seconds, a.runs, a.radius_nm)
    elif a.cmd == "jam":
        measure_jam(a.seconds, a.runs, a.external, a.procs, a.conns, a.size)
    elif a.cmd == "vanish":
        measure_vanish(a.ships, a.seconds, a.runs, a.hz, a.lat, a.lon)
