"""python -m skywatch.watchdog fail <任务名>：任务崩溃时通知，同一任务 12 小时内只通知一次。
python -m skywatch.watchdog daily：若今天的每日任务到上午 11 点还没成功，则提醒一次。"""
import os, sys
from datetime import datetime, timedelta
from .common import UTC, Clock, load_config, load_state, parse_utc, save_state
from .notify import send


def main():
    now, st = datetime.now(UTC), load_state("watchdog")
    url = os.getenv("RUN_URL", "")
    if sys.argv[1] == "fail":
        name = sys.argv[2]
        if name in st and now - parse_utc(st[name]) < timedelta(hours=12):
            print("12 小时内已通知过"); return
        send("天象播报：任务失败", [f"“{name}”运行失败，本次没有结果。\n日志：{url}"], 4, ["warning"])
        st[name] = now.isoformat()
    else:
        n = Clock(load_config()).local(now)
        today, d = n.date().isoformat(), load_state("daily")
        if n.hour < 11 or not d.get("last_check") or d["last_check"] == today or st.get("missed") == today:
            return
        send("天象播报：今天的检查没有运行", [f"上次成功：{d['last_check']}。可能是 GitHub 定时任务延迟或丢失。\n{url}"], 4, ["warning"])
        st["missed"] = today
    save_state("watchdog", st)


if __name__ == "__main__":
    main()
