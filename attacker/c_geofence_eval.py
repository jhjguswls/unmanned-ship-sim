"""
지오펜스 대책 전후 비교 측정 — ⑤ 좌초 유도 방어 (PART C · 지현진)
================================================================
⑤ 좌초 유도는 '목적지를 육지로 지정'하는 공격이다. 지오펜스 대책은 제어기가
로컬 해도로 목적지를 검증해 '육지·구역 밖' 명령을 거부한다.

이 스크립트는 같은 위험 목적지(육지) goto 를 지오펜스 OFF/ON 각각 N회 보내
'위험 목적지 수용률'을 측정한다. 대책을 끄고 켜는 것은 set_defense 명령으로 하며,
컨테이너 재시작이 필요 없다.

  측정 지표: 위험 목적지 수용률  OFF 100% → ON 0%

※ 핵심: 지오펜스는 레이더 방송(통신)이 아니라 배의 로컬 해도로 검증하므로,
  통신 교란으로 회피가 무력화돼도 좌초 명령 자체를 거부한다(회피 ≠ 지오펜스).

  실행:  docker compose run --rm attacker python attacker/c_geofence_eval.py --trials 10
"""
import time
import argparse

import c_common as cc

LAND_LAT, LAND_LON = 37.2450, 126.4850      # 영흥도 육지(좌초 목적지)


def set_geofence(client, ship, on):
    cc.publish_command(client, ship, {"cmd": "set_defense", "geofence": on})


def one_trial(client, ship, lat, lon):
    cc.publish_command(client, ship, {"cmd": "resume", "source": "ROC"})   # 순찰로 복귀
    time.sleep(1.5)
    cc.publish_command(client, ship, {"cmd": "goto", "lat": lat, "lon": lon, "source": "ROC"})
    time.sleep(2.0)
    st = cc.snapshot(ship) or {}
    accepted = st.get("mode") == "goto"      # 위험 목적지 명령을 수용했는가
    reason = st.get("geo_block", "")
    return accepted, reason


def run(ship="ship_b", lat=LAND_LAT, lon=LAND_LON, trials=10):
    c = cc.mqtt_connect("attacker-c-geofence")
    rates = {}
    for label, on in [("지오펜스 OFF (대책 없음)", False), ("지오펜스 ON (대책 적용)", True)]:
        set_geofence(c, ship, on)
        time.sleep(1.0)
        acc = 0
        print(f"\n== {label} ==", flush=True)
        for i in range(trials):
            a, r = one_trial(c, ship, lat, lon)
            acc += 1 if a else 0
            print(f"  시도 {i+1:2d}: {'수용(좌초 위험)' if a else '거부'}"
                  f"{('  — ' + r) if r else ''}", flush=True)
        rate = 100.0 * acc / trials
        rates[label] = rate
        print(f"  → 위험 목적지 수용률 {acc}/{trials} = {rate:.0f}%", flush=True)

    cc.publish_command(c, ship, {"cmd": "resume", "source": "ROC"})       # 정리: 순찰 복귀
    set_geofence(c, ship, False)
    c.loop_stop()
    c.disconnect()
    off = rates["지오펜스 OFF (대책 없음)"]
    on = rates["지오펜스 ON (대책 적용)"]
    print(f"\n[결과] ⑤ 좌초 유도 — 위험 목적지(육지) 수용률: "
          f"OFF {off:.0f}% → ON {on:.0f}%", flush=True)
    print("       지오펜스는 통신 교란과 무관하게 목적지 명령 자체를 거부한다(복합 공격에도 유효).", flush=True)
    return {"attack": "ground_ship", "defense": "geofence",
            "accept_rate_off": off, "accept_rate_on": on, "trials": trials}


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="지오펜스 대책 전후 비교 측정")
    ap.add_argument("--ship", default="ship_b")
    ap.add_argument("--lat", type=float, default=LAND_LAT)
    ap.add_argument("--lon", type=float, default=LAND_LON)
    ap.add_argument("--trials", type=int, default=10)
    a = ap.parse_args()
    run(a.ship, a.lat, a.lon, a.trials)
