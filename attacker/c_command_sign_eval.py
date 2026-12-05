"""
명령 서명 대책 전후 비교 측정 — ③ 원격 명령 주입 방어 (PART C · 지현진)
================================================================
③ 원격 명령 주입은 공격자가 브로커에 익명 접속해 source="ROC" 로 위장한
goto/stop 명령을 서명 없이 발행하는 공격이다. 명령 서명 대책은 제어기가
ROC의 HMAC 서명이 붙은 명령만 수용하므로, 서명 없는 위조 명령을 거부한다.

이 스크립트는 같은 '위조 명령(서명 없음)' 을 명령서명 OFF/ON 각각 N회 보내
'위조 명령 수용률' 을 측정한다. 대책 토글은 set_defense 로 하며 재시작이 필요 없다.

  측정 지표: 위조 명령 수용률  OFF 100% → ON 0%

추가 검증: ON 상태에서 '정상(서명된) 명령' 도 함께 보내, 대책이 정상 명령은
  그대로 통과시키는지 확인한다(대책이 '전부 차단'이 아님을 보임).
  ※ 측정 편의로 이 스크립트가 COMMAND_KEY 를 읽어 서명한다. 실제로는 ROC만 키를 가진다.

  실행:  docker compose run --rm attacker python attacker/c_command_sign_eval.py --trials 10
"""
import os
import time
import hmac
import hashlib
import uuid
import argparse

import c_common as cc

# 유인 지점: ship_b 순찰 구역 남쪽 바다 (경로 밖·육지 아님) — '위조 수용' 자체를 측정
DIVERT_LAT, DIVERT_LON = 37.2700, 126.4200
COMMAND_KEY = os.environ.get("COMMAND_KEY", "").encode()   # 측정 편의(정상 명령 검증용)


def _canonical(ship_id, d):
    lat = "" if d.get("lat") is None else f"{float(d['lat']):.6f}"
    lon = "" if d.get("lon") is None else f"{float(d['lon']):.6f}"
    return "|".join([ship_id, str(d.get("cmd", "")), lat, lon,
                     str(d.get("ts", "")), str(d.get("nonce", ""))])


def sign(ship_id, d):
    d["ts"] = round(time.time(), 3)
    d["nonce"] = uuid.uuid4().hex
    d["sig"] = hmac.new(COMMAND_KEY, _canonical(ship_id, d).encode(), hashlib.sha256).hexdigest()
    return d


def set_cmd_auth(client, ship, on):
    cc.publish_command(client, ship, {"cmd": "set_defense", "cmd_auth": on})


def _accepted(ship, lat, lon):
    """해당 좌표 goto 가 실제로 수용됐는지(보고된 target 이 일치) 확인."""
    st = cc.snapshot(ship) or {}
    tgt = st.get("target")
    ok = bool(st.get("mode") == "goto" and tgt
              and abs(tgt[0] - lat) < 1e-4 and abs(tgt[1] - lon) < 1e-4)
    return ok, st.get("cmd_block", "")


def forged_trial(client, ship, lat, lon):
    """서명 없는 위조 goto 1회 (= ③ 공격)."""
    cc.publish_command(client, ship, {"cmd": "goto", "lat": lat, "lon": lon, "source": "ROC"})
    time.sleep(1.5)
    return _accepted(ship, lat, lon)


def signed_trial(client, ship, lat, lon):
    """정상(ROC 서명) goto 1회 — 대책 ON 에서도 통과해야 정상."""
    cc.publish_command(client, ship, sign(ship, {"cmd": "goto", "lat": lat, "lon": lon, "source": "ROC"}))
    time.sleep(1.5)
    return _accepted(ship, lat, lon)


def run(ship="ship_b", trials=10):
    c = cc.mqtt_connect("attacker-c-cmdsign")
    cc.publish_command(c, ship, {"cmd": "set_defense", "geofence": False})  # 지오펜스 영향 배제
    time.sleep(1.0)

    rates = {}
    # OFF/ON 단계가 서로 다른 좌표대를 쓰게 해, 직전 단계의 '잔여 목적지'가
    # 다음 단계 좌표와 우연히 겹쳐 오판되는 것을 막는다.
    phases = [("명령 서명 OFF (대책 없음)", False, 37.270, 126.400),
              ("명령 서명 ON (대책 적용)", True, 37.265, 126.395)]
    for label, on, base_lat, base_lon in phases:
        # 단계 시작 전 순찰로 리셋(잔여 goto 목적지 제거) — 리셋 명령은 대책 끈 상태에서
        set_cmd_auth(c, ship, False)
        cc.publish_command(c, ship, {"cmd": "resume", "source": "ROC"})
        time.sleep(2.0)
        set_cmd_auth(c, ship, on)
        time.sleep(1.0)
        acc = 0
        print(f"\n== {label} ==", flush=True)
        for i in range(trials):
            lat, lon = base_lat, base_lon + i * 0.001          # 전부 '바다' 지점(단계별 좌표대 분리)
            a, reason = forged_trial(c, ship, lat, lon)
            acc += 1 if a else 0
            print(f"  시도 {i+1:2d}: {'수용(탈취 위험)' if a else '거부'}"
                  f"{('  — ' + reason) if (reason and not a) else ''}", flush=True)
        rate = 100.0 * acc / trials
        rates[label] = rate
        print(f"  → 위조 명령 수용률 {acc}/{trials} = {rate:.0f}%", flush=True)

    # 추가: ON 상태에서 '정상(서명) 명령'은 통과하는지
    legit = "(키 없음 — 생략)"
    if COMMAND_KEY:
        set_cmd_auth(c, ship, True)
        time.sleep(1.0)
        ok = 0
        for i in range(trials):
            a, _ = signed_trial(c, ship, 37.280, 126.405 + i * 0.001)        # 또 다른 바다 좌표대
            ok += 1 if a else 0
        legit = f"{ok}/{trials} 수용 ({100.0*ok/trials:.0f}%)"
        print(f"\n== 참고: 명령 서명 ON + 정상(ROC 서명) 명령 ==\n  → 정상 명령 수용률 {legit}", flush=True)

    # 정리: 대책 끄고 순찰 복귀
    set_cmd_auth(c, ship, False)
    time.sleep(0.5)
    cc.publish_command(c, ship, {"cmd": "resume", "source": "ROC"})
    c.loop_stop()
    c.disconnect()

    off = rates["명령 서명 OFF (대책 없음)"]
    on = rates["명령 서명 ON (대책 적용)"]
    print(f"\n[결과] ③ 원격 명령 주입 — 위조 명령 수용률: OFF {off:.0f}% → ON {on:.0f}%", flush=True)
    print(f"       (대책 ON 에서 정상 서명 명령은 통과: {legit})", flush=True)
    print("       서명 검증으로 익명 위조 명령을 거부하되, 정상 명령 운용은 유지한다.", flush=True)
    return {"attack": "inject_command", "defense": "command_sign",
            "accept_rate_off": off, "accept_rate_on": on, "trials": trials}


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="명령 서명 대책 전후 비교 측정")
    ap.add_argument("--ship", default="ship_b")
    ap.add_argument("--trials", type=int, default=10)
    a = ap.parse_args()
    run(a.ship, a.trials)
