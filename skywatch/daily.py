"""每日任务：到期则汇报，否则静默检查。"""
import argparse, os, time
from datetime import datetime, timedelta
from . import astro, events, sources
from .common import UTC, Clock, SourceError, load_config, load_state, parse_utc, save_state
from .notify import send


def attempt(f, *a, **k):
    try:
        return f(*a, **k)
    except SourceError as e:
        return e


MARK = {"能看到": "✅", "可能": "🟡", "看不到": "❌", "未知": "❔"}


def conf_text(e):
    return e.confidence if e.confidence == events.TREND else f"把握{e.confidence}"


def block(e, ck, changed=""):
    info = "｜".join(x for x in (e.short, conf_text(e), e.tip) if x)
    return f"{MARK[e.visible]} {e.title}{changed}\n{ck.span(e.start, e.end)}\n{info}"


def details(pairs, ck):
    """逐条列出；多个观星夜合并成一组，按日期排列。"""
    st = sorted((x for x in pairs if x[0].kind == "观星夜"), key=lambda x: x[0].start)
    out, done = [], False
    for e, c in pairs:
        if e.kind != "观星夜" or len(st) == 1:
            out.append(block(e, ck, c))
        elif not done:
            done = True
            out.append("🌌 无月晴夜\n" + "\n".join(f"{MARK[x.visible]} {ck.span(x.start, x.end)}{d}｜{x.short}｜{conf_text(x)}" for x, d in st))
    return out


def footer(ctx):
    w = "" if isinstance(ctx.weather, SourceError) else "｜Open-Meteo" + ("备用源" if "开放数据" in ctx.weather.name else "")
    return f"数据更新 {ctx.clock.hm(ctx.now)}{w}"


def changed(e, old, D):
    """与上次推送相比是否明显变化；返回说明或空串。"""
    if old["visible"] != e.visible and "未知" not in (old["visible"], e.visible) and {old["visible"], e.visible} & {"看不到"}:
        return f"（{old['visible']}→{e.visible}）"
    if e.kind == "降雪":                              # 雪量差1.5厘米以上且成倍变化才算
        a, b = old.get("cm", e.extra["cm"]), e.extra["cm"]
        if abs(a - b) >= 1.5 and max(a, b) >= 2 * min(a, b):
            return f"（雪量预报{'增加' if b > a else '减少'}）"
    elif abs(old["score"] - e.score) >= D["score_change"]:
        return f"（预报{'转好' if e.score > old['score'] else '转差'}）"
    if not e.exact and abs((parse_utc(old["start"]) - e.start).total_seconds()) >= 60 * e.extra.get("shift_min", D["time_shift_minutes"]):
        return "（时段有变）"
    return ""


def remember(sent, e, now):
    sent[e.id] = dict(visible=e.visible, score=round(e.score, 1), start=e.start.isoformat(), title=e.title,
                      conf=e.confidence, end=e.end.isoformat(), at=now.isoformat())
    if "cm" in e.extra:
        sent[e.id]["cm"] = e.extra["cm"]


def vanished(sent, evs, ctx):
    """此前报过、尚未发生、现在已达不到标准的预报类事件。"""
    ids = {e.id for e in evs}
    src_ok = {"sunrise": ctx.weather, "sunset": ctx.weather, "stars": ctx.weather, "rime": ctx.weather, "fog": ctx.weather, "aurora": ctx.kp,
              "snow": ctx.weather if events.has_snow_data(ctx.weather) else None}   # 没有降雪数据时不能说“转差”
    out = []
    for k, v in sent.items():
        src = src_ok.get(k.split("-")[0])
        if k in ids or v.get("gone") or src is None or isinstance(src, SourceError):
            continue
        if ctx.now < parse_utc(v["start"]):
            out.append(k)
    return out


def gather(cfg, now):
    ck, sky = Clock(cfg), astro.Sky(cfg)
    L = cfg["location"]
    w = attempt(sources.open_meteo, events.glow_points(cfg, sky, now), now)
    kp = attempt(sources.kp_forecast, now)
    hue = attempt(sources.sunsethue, L["lat"], L["lon"])
    com = attempt(sources.comets, cfg, now)
    return events.Ctx(cfg, now, ck, sky, w, kp, hue, com)


def source_notes(ctx):
    out = [f"{n}：未获取到（{v}）" for n, v in
           (("云量/雾", ctx.weather), ("Kp 预报", ctx.kp), ("Sunsethue", ctx.hue), ("彗星亮度", ctx.comets)) if isinstance(v, SourceError)]
    if not isinstance(ctx.weather, SourceError) and not events.has_snow_data(ctx.weather):
        out.append("降雪：未获取到（备用天气源不提供）")
    if not isinstance(ctx.comets, SourceError):
        out += [f"彗星 {c['name']} 星历：未获取到（{c['err']}）" for c in ctx.comets if c.get("err")]
    return out


def outlook(ctx, shown=()):
    """详细预报期之后的天象；上文列过的不再重复。"""
    a, b = ctx.now, ctx.now + timedelta(days=ctx.cfg["schedule"]["outlook_days"])
    ck = ctx.clock
    evs = sorted((e for e in events.keep(events.exact(ctx, a, b), ctx.cfg) if e.id not in shown), key=lambda e: e.start)
    lines = [f"• {ck.span(e.start, e.end)} {e.title}" + (f"（{e.tip}）" if e.kind in ("日食", "月食", "流星雨") else "") for e in evs]
    return f"📅 {ctx.cfg['schedule']['outlook_days']}天内还有\n" + "\n".join(lines) if lines else ""


def build(ctx, state, force=False):
    """→ (模式, 标题, 块列表, 新状态)。不做任何网络操作，便于测试。"""
    cfg, ck, now = ctx.cfg, ctx.clock, ctx.now
    st = {**state, "sent": {k: v for k, v in state.get("sent", {}).items()
                            if parse_utc(v["at"]) > now - timedelta(days=cfg["dedupe"]["keep_days"])}}
    sent, today = st["sent"], ck.local(now).date()
    last = datetime.fromisoformat(state["last_report"]).date() if state.get("last_report") else None
    due = force or last is None or (today - last).days >= cfg["schedule"]["report_every_days"]
    evs = [e for e in events.collect(ctx) if e.end > now]
    new, same = [], []
    for e in evs:
        c = changed(e, sent[e.id], cfg["dedupe"]) if e.id in sent and not sent[e.id].get("gone") else ""
        (new if e.id not in sent or sent[e.id].get("gone") or c else same).append((e, c))
    gone = vanished(sent, evs, ctx)
    st["last_check"] = today.isoformat()

    if not due:
        pick = [(e, c) for e, c in new if (e.rare and e.visible != "看不到") or (c and sent[e.id].get("rare"))]
        lost = [k for k in gone if sent[k].get("rare")]
        blocks = details(pick, ck) + [f"↘️ {ck.day(parse_utc(sent[k]['start']))} {sent[k]['title']}：预报转差，不必等" for k in lost]
        if blocks:
            blocks.append(footer(ctx))
        for e, _ in pick:
            remember(sent, e, now); sent[e.id]["rare"] = True
        for k in lost:
            sent[k]["gone"] = True
        return ("extra" if blocks else "quiet"), "加报：" + (pick[0][0].title if pick else "预报变化"), blocks, st

    # 只推特别天象：没有新的可看、也没有需要更正的，就不推送；不更新 last_report，之后一出现就能及时汇报
    if cfg.get("special_only") and not force and not gone and not any(e.visible != "看不到" or c for e, c in new):
        return "quiet", "", [], st
    top = new[:cfg["schedule"]["max_items"]]
    good = [x for x in evs if x.visible != "看不到"]
    blocks = []
    if not good:
        blocks.append(f"未来{cfg['schedule']['detail_days']}天没有特别的天象" if not isinstance(ctx.weather, SourceError)
                      else "云量未获取到，无法判断朝晚霞和晴夜")
    # 看不到的精确天象压缩成一行
    hid = [(e, c) for e, c in top if e.visible == "看不到"]
    blocks += details([(e, c) for e, c in top if e.visible != "看不到"], ck)
    if hid:
        blocks.append("❌ 云太多，大概率看不到\n" + "\n".join(f"• {ck.span(e.start, e.end)} {e.title}{c}（{e.short}）" for e, c in hid))
    if same:
        blocks.append("此前已报，无明显变化\n" + "\n".join(f"• {ck.span(e.start, e.end)} {e.title}（{e.visible}，{conf_text(e)}）" for e, _ in same))
    if gone:
        blocks.append("↘️ 预报转差，不必再等\n" + "\n".join(f"• {ck.day(parse_utc(sent[k]['start']))} {sent[k]['title']}" for k in gone))
    if len(new) > len(top):
        blocks.append(f"另有{len(new) - len(top)}条评分较低，未列出")
    blocks += [x for x in (events.glow_summary(ctx), outlook(ctx, {e.id for e in evs})) if x]
    n = [x for x in source_notes(ctx) if not (x.startswith("Sunsethue") and not os.getenv("SUNSETHUE_API_KEY"))]  # 可选源没配置不算缺失
    if n:
        blocks.append("⚠️ 数据缺失\n" + "\n".join(n))
    blocks.append(footer(ctx))
    for e, _ in top:
        remember(sent, e, now)
        if e.rare: sent[e.id]["rare"] = True
    for k in gone:
        sent[k]["gone"] = True
    st["last_report"] = today.isoformat()
    return "report", f"牛津天象 {ck.day(now)}", blocks, st


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--mode", choices=["auto", "report"], default="auto")
    p.add_argument("--wait", action="store_true", help="等到汇报时刻（最多40分钟）")
    p.add_argument("--test", action="store_true", help="测试播报：强制发送，不改动状态")
    a = p.parse_args()
    cfg, state = load_config(), load_state("daily")
    ck = Clock(cfg)
    today = ck.local(datetime.now(UTC)).date().isoformat()
    if a.mode == "auto" and not a.test and state.get("last_check") == today:
        print("今天已检查过（备用触发），跳过。"); return
    if a.wait:
        n = ck.local(datetime.now(UTC))
        s = (n.replace(hour=cfg["schedule"]["report_hour_local"], minute=0, second=0, microsecond=0) - n).total_seconds()
        if 0 < s <= 2400:
            print(f"等待 {s:.0f} 秒到汇报时刻"); time.sleep(s)
    ctx = gather(cfg, datetime.now(UTC).replace(microsecond=0))
    mode, title, blocks, st = build(ctx, {} if a.test else state, force=a.test or a.mode == "report")
    for n in source_notes(ctx): print("数据源：", n)
    print("模式：", mode)
    # 核心源在静默日失败也要告知，避免“沉默=正常”的误解
    bad = sorted(k for k, v in (("云量", ctx.weather), ("Kp", ctx.kp), ("彗星", ctx.comets)) if isinstance(v, SourceError))
    if not isinstance(ctx.hue, SourceError) or os.getenv("SUNSETHUE_API_KEY"):
        bad += ["Sunsethue"] if isinstance(ctx.hue, SourceError) else []
    if mode != "report" and bad and bad != state.get("bad", []):
        send("天象播报：数据源异常", ["今天的静默检查中，以下数据未获取到：" + "、".join(bad) + "\n" + "\n".join(source_notes(ctx))], 3, ["warning"])
    st["bad"] = bad
    if blocks:
        send(("【测试】" if a.test else "") + title, blocks, 4 if mode == "extra" else 3, ["sunrise"] if mode == "report" else ["star2"])
    if not a.test:
        # 记录触发方式，便于从公开提交核对“定时任务确实在云端成功运行”
        st["last_run"] = dict(at=ctx.now.isoformat(), trigger=os.getenv("GITHUB_EVENT_NAME", "local"), mode=mode, url=os.getenv("RUN_URL", ""))
        save_state("daily", st)


if __name__ == "__main__":
    main()
