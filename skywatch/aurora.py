"""极光实时检查：高频运行，平时静默。"""
import time
from datetime import datetime, timedelta
from . import astro, sources
from .common import UTC, Clock, SourceError, load_config, load_state, parse_utc, save_state
from .notify import send

RANK = {"amber": 1, "kp": 1, "red": 2}


def decide(cfg, dark, aw, kp, cloud):
    """→ 提醒等级 None/amber/kp/red。aw、kp 为 (值, 时间) 或 SourceError；cloud 为 % 或 None"""
    A = cfg["aurora"]
    if not dark:
        return None
    if not isinstance(aw, SourceError):
        if aw[0] == "red" and A["red_always"]:
            return "red"
        if aw[0] in ("amber", "red") and not isinstance(kp, SourceError) and kp[0] >= A["amber_min_kp"] \
                and (cloud is None or cloud <= A["amber_max_cloud"]):
            return "amber"
        return None
    return "kp" if not isinstance(kp, SourceError) and kp[0] >= A["fallback_kp"] else None


def should_send(level, st, night, now, repeat_h):
    if not level:
        return False
    L = st.get("last_alert")
    if not L or L["night"] != night or RANK[level] > RANK[L["level"]]:
        return True
    return RANK[level] == RANK[L["level"]] and now - parse_utc(L["at"]) >= timedelta(hours=repeat_h)


def cloud_now(cfg, now):
    L = cfg["location"]
    try:
        s = sources.open_meteo({"home": (L["lat"], L["lon"])}, now, 2).stat("cloud_cover", now, now + timedelta(hours=1))
        return s and s[0]
    except SourceError:
        return None


def message(cfg, ck, level, aw, kp, cloud, moon, now, end):
    if level == "red":
        head, conf = "AuroraWatch UK 红色：英国各地都可能肉眼看到极光", "中。磁场扰动是实测，但极光亮度随时变化"
    elif level == "amber":
        head, conf = "AuroraWatch UK 琥珀色，且地磁活动强：牛津有机会，相机更容易拍到", "低。琥珀色主要对应苏格兰、英格兰北部和北爱"
    else:
        head, conf = "AuroraWatch 暂不可用；NOAA 实时 Kp 已达可能看见的强度", "低。Kp 是全球指数，不代表牛津实况"
    c = "云量未获取到，请直接抬头看" if cloud is None else f"当前预报云量约{cloud:.0f}%，" + \
        ("云少，能看到的机会较好" if cloud <= cfg["cloud"]["clear_max"] else "云太多，大概率被挡" if cloud >= cfg["cloud"]["blocked_min"] else "要看云隙")
    src = []
    if not isinstance(aw, SourceError): src.append(f"AuroraWatch UK（兰卡斯特大学）{ck.hm(aw[1])}更新")
    if not isinstance(kp, SourceError): src.append(f"NOAA SWPC 实时估计 Kp {kp[0]:.1f}，{ck.hm(kp[1])}更新")
    return "\n".join([head, f"时间：现在（{ck.day(now)} {ck.hm(now)}）起，今晚天黑至{ck.hm(end)}；高峰常只有几分钟到几十分钟",
                      "方位：北方低空，去没有路灯、北面开阔的地方", f"能否看到：{c}；{moon}；市区光污染影响很大",
                      f"把握：{conf}", "来源：" + "；".join(src)])


def check(cfg, sky, ck, st, now):
    """一次检查。返回 (新状态, 是否值得继续盯)。"""
    A = cfg["aurora"]
    noon = (ck.local(now) - timedelta(hours=12)).date().isoformat()
    dark = bool(sky.sun_alt([now])[0] < A["dark_sun_alt"])
    if not dark:
        print("天未黑，不检查"); return st, False
    def grab(f):
        try: return f(now, A["stale_minutes"])
        except SourceError as e: return e
    aw, kp = grab(sources.aurorawatch), grab(sources.kp_now)
    print("AuroraWatch:", aw if isinstance(aw, SourceError) else aw[0], "| Kp:", kp if isinstance(kp, SourceError) else kp[0])
    st = dict(st)
    # AuroraWatch 是主源：它失败就计数，恢复时告知
    if isinstance(aw, SourceError):
        st["fails"] = st.get("fails", 0) + 1
        if st["fails"] >= A["fail_notify_after"] and not st.get("fail_notified"):
            send("极光监测异常", [f"AuroraWatch UK 连续{st['fails']}次未获取到（{aw}）。" +
                 ("NOAA 也未获取到，极光提醒目前失效。" if isinstance(kp, SourceError) else "暂时改用 NOAA 实时 Kp，精度较低。")], 3, ["warning"])
            st["fail_notified"] = True
    else:
        if st.get("fail_notified"):
            send("极光监测已恢复", ["AuroraWatch UK 恢复正常。"], 2)
        st.pop("fails", None); st.pop("fail_notified", None)
    hot = (not isinstance(aw, SourceError) and aw[0] in ("amber", "red")) or (not isinstance(kp, SourceError) and kp[0] >= A["amber_min_kp"])
    cloud = cloud_now(cfg, now) if hot else None
    level = decide(cfg, dark, aw, kp, cloud)
    if should_send(level, st, noon, now, A["repeat_hours"]):
        g = sky.grid(now, now + timedelta(hours=18), 10)
        s = sky.sun_alt(g)
        end = next((x for x, v in zip(g, s) if v >= A["dark_sun_alt"]), g[-1])
        al, ill = sky.moon([now])
        moon = f"有月光（{ill[0]*100:.0f}%亮）" if al[0] > 0 and ill[0] > .1 else "无月光干扰"
        send("极光提醒！" if level == "red" else "极光：有机会", [message(cfg, ck, level, aw, kp, cloud, moon, now, end)],
             5 if level == "red" else 4, ["rotating_light"])
        st["last_alert"] = dict(level=level, night=noon, at=now.isoformat())
    return st, hot


def main():
    cfg = load_config()
    sky, ck, old = astro.Sky(cfg), Clock(cfg), load_state("aurora")
    st = old
    for i in range(5):                      # 活跃时每 5 分钟复查，补足 GitHub 定时的延迟
        st, hot = check(cfg, sky, ck, st, datetime.now(UTC).replace(microsecond=0))
        if st != old:
            save_state("aurora", st); old = st
        if not hot or i == 4:
            break
        time.sleep(300)


if __name__ == "__main__":
    main()
