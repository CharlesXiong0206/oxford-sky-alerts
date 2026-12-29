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


def block(e, ck, now_s, changed=""):
    mark = {"能看到": "✅", "可能": "🟡", "看不到": "❌", "未知": "❔"}[e.visible]
    lines = [f"{mark} {e.title}{changed}", f"时间：{ck.span(e.start, e.end)}", f"方位：{e.where}",
             f"能否看到：{e.detail}", f"把握：{e.confidence}。{e.why}"]
    if e.note:
        lines.append(f"说明：{e.note}")
    lines.append(f"来源：{'、'.join(e.sources)}（{now_s}获取）")
    return "\n".join(lines)


def changed(e, old, D):
    """与上次推送相比是否明显变化；返回说明或空串。"""
    if old["visible"] != e.visible and "未知" not in (old["visible"], e.visible) and {old["visible"], e.visible} & {"看不到"}:
        return f"：预报变化，由“{old['visible']}”变为“{e.visible}”"
    if abs(old["score"] - e.score) >= D["score_change"]:
        return f"：预报变化，评分{old['score']:.0f}→{e.score:.0f}"
    if not e.exact and abs((parse_utc(old["start"]) - e.start).total_seconds()) >= 60 * D["time_shift_minutes"]:
        return "：预报时段有变"
    return ""


def remember(sent, e, now):
    sent[e.id] = dict(visible=e.visible, score=round(e.score, 1), start=e.start.isoformat(), title=e.title,
                      conf=e.confidence, end=e.end.isoformat(), at=now.isoformat())


def vanished(sent, evs, ctx):
    """此前报过、尚未发生、现在已达不到标准的预报类事件。"""
    ids = {e.id for e in evs}
    src_ok = {"sunrise": ctx.weather, "sunset": ctx.weather, "stars": ctx.weather, "rime": ctx.weather, "fog": ctx.weather, "aurora": ctx.kp}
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
    if not isinstance(ctx.comets, SourceError):
        out += [f"彗星 {c['name']} 星历：未获取到（{c['err']}）" for c in ctx.comets if c.get("err")]
    return out


def outlook(ctx):
    a, b = ctx.now, ctx.now + timedelta(days=ctx.cfg["schedule"]["outlook_days"])
    ck = ctx.clock
    evs = sorted(events.exact(ctx, a, b), key=lambda e: e.start)
    lines = [f"• {ck.span(e.start, e.end)} {e.title}" + (f"（{e.note}）" if e.kind in ("日食", "月食", "流星雨") else "") for e in evs]
    return f"【未来{ctx.cfg['schedule']['outlook_days']}天重要天象】\n" + ("\n".join(lines) or "没有特别的天象。") + "\n（时间为本地计算；云量要临近才知道）"


def glow_summary(ctx):
    """朝晚霞逐日评分，未达汇报门槛也列出；云量缺失时返回空串。"""
    fs, G, ck = events.glow_forecasts(ctx), ctx.cfg["glow"], ctx.clock
    if not fs:
        return ""
    days = {}
    for typ, t, _, (own, spread, _, _), h, score in fs:
        unsure = spread > G["disagree"] or (h is not None and abs(h - own) > G["disagree"])
        days.setdefault(ck.day(t), []).append(f"{'朝霞' if typ == 'sunrise' else '晚霞'} {score:.0f}{'（分歧大）' if unsure else ''}")
    hit = sum(f[5] >= G["report_score"] for f in fs)
    src = "自算+Sunsethue" if any(f[4] is not None for f in fs) else "仅自算"
    return (f"【朝晚霞评分】{f'{hit}次达标' if hit else '均未达标'}（满分100，≥{G['report_score']}详报，≥{G['fire_score']}为火烧云级别）\n"
            + "\n".join(f"• {d} {'，'.join(v)}" for d, v in days.items())
            + f"\n（{src}，经验评分；{G['firm_days']}天后仅供趋势参考）")


def build(ctx, state, force=False):
    """→ (模式, 标题, 块列表, 新状态)。不做任何网络操作，便于测试。"""
    cfg, ck, now = ctx.cfg, ctx.clock, ctx.now
    st = {**state, "sent": {k: v for k, v in state.get("sent", {}).items()
                            if parse_utc(v["at"]) > now - timedelta(days=cfg["dedupe"]["keep_days"])}}
    sent, today = st["sent"], ck.local(now).date()
    last = datetime.fromisoformat(state["last_report"]).date() if state.get("last_report") else None
    due = force or last is None or (today - last).days >= cfg["schedule"]["report_every_days"]
    evs, stamp = events.collect(ctx), f"{ck.day(now)}{ck.hm(now)}"
    new, same = [], []
    for e in evs:
        c = changed(e, sent[e.id], cfg["dedupe"]) if e.id in sent and not sent[e.id].get("gone") else ""
        (new if e.id not in sent or sent[e.id].get("gone") or c else same).append((e, c))
    gone = vanished(sent, evs, ctx)
    st["last_check"] = today.isoformat()

    if not due:
        pick = [(e, c) for e, c in new if (e.rare and e.visible != "看不到") or (c and sent[e.id].get("rare"))]
        lost = [k for k in gone if sent[k].get("rare")]
        blocks = [block(e, ck, stamp, c) for e, c in pick] + [f"↘️ {sent[k]['title']}（{ck.day(parse_utc(sent[k]['start']))}）：预报转差，不必专门等。" for k in lost]
        for e, _ in pick:
            remember(sent, e, now); sent[e.id]["rare"] = True
        for k in lost:
            sent[k]["gone"] = True
        return ("extra" if blocks else "quiet"), "加报：" + (pick[0][0].title if pick else "预报变化"), blocks, st

    top = new[:cfg["schedule"]["max_items"]]
    good = [x for x in evs if x.visible != "看不到"]
    blocks = []
    if not good:
        blocks.append(f"未来{cfg['schedule']['detail_days']}天没有值得专门看的天象。" if not isinstance(ctx.weather, SourceError)
                      else "云量未获取到，无法判断朝晚霞和晴夜；可计算的天象见下。")
    # 看不到的精确天象压缩成一行
    hid = [(e, c) for e, c in top if e.visible == "看不到"]
    blocks += [block(e, ck, stamp, c) for e, c in top if e.visible != "看不到"]
    if hid:
        blocks.append("云太多、大概率看不到：\n" + "\n".join(f"• {ck.span(e.start, e.end)} {e.title}{c}（{e.detail}）" for e, c in hid))
    if same:
        blocks.append("此前已报、无明显变化：\n" + "\n".join(f"• {ck.span(e.start, e.end)} {e.title}（{e.visible}，把握{e.confidence}）" for e, _ in same))
    if gone:
        blocks.append("预报转差、不必再等：\n" + "\n".join(f"• {ck.day(parse_utc(sent[k]['start']))} {sent[k]['title']}" for k in gone))
    if len(new) > len(top):
        blocks.append(f"另有{len(new) - len(top)}条评分较低，未列出。")
    g = glow_summary(ctx)
    if g:
        blocks.append(g)
    blocks.append(outlook(ctx))
    n = source_notes(ctx)
    if n:
        blocks.append("【数据缺失】\n" + "\n".join(n))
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
