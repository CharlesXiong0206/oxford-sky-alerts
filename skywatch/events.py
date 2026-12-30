"""把天文计算与预报变成 Event 列表。"""
from datetime import datetime, time as dtime, timedelta
import numpy as np
from . import astro, sources
from .common import UTC, Event, SourceError, compass

TREND = "趋势参考"


class Ctx:
    """一次运行的全部输入。weather/kp/hue/comets 为数据，或为 SourceError。"""
    def __init__(self, cfg, now, clock, sky, weather, kp, hue, comets):
        self.cfg, self.now, self.clock, self.sky = cfg, now, clock, sky
        self.weather, self.kp, self.hue, self.comets = weather, kp, hue, comets
        self.end = now + timedelta(days=cfg["schedule"]["detail_days"])

    def lead(self, d):
        return (d - self.now).total_seconds() / 86400


def glow_points(cfg, sky, now):
    L = cfg["location"]
    pts = {"home": (L["lat"], L["lon"])}
    for typ, _, az in sky.sunrise_sunset(now, now + timedelta(days=1)):
        for km in (80, 160, 280):
            pts[f"{typ}{km}"] = sources.offset(L["lat"], L["lon"], az, km)
    return pts


def cloud(ctx, a, b):
    """→ (可见性, 说明, 把握, 云量中位数|None)"""
    c = ctx.cfg["cloud"]
    if isinstance(ctx.weather, SourceError):
        return "未知", "云量未获取到", "低", None
    s = ctx.weather.stat("cloud_cover", a, b)
    if not s:
        return "未知", "云量未获取到（超出预报范围）", "低", None
    med, spread, n = s
    vis = "能看到" if med <= c["clear_max"] else "看不到" if med >= c["blocked_min"] else "可能"
    lead = ctx.lead(a)
    conf = "高" if lead <= 1.5 and spread <= c["spread_high_conf"] and n >= 2 else \
           "中" if lead <= 3 and spread <= c["spread_mid_conf"] and n >= 2 else "低"
    txt = {"能看到": "云少，大概率能看到", "可能": "有云，要看云隙", "看不到": "云太多，大概率看不到"}[vis]
    if spread > c["spread_mid_conf"]:                # 模式分歧大时不下定论
        vis, txt = "可能", "各模式分歧大，尚难判断"
    return vis, f"{txt}（预报云量约{med:.0f}%，{n}个模式相差{spread:.0f}个百分点）", conf, med


def cloud_short(ctx, a, b):
    """推送用的一句话云量。"""
    s = None if isinstance(ctx.weather, SourceError) else ctx.weather.stat("cloud_cover", a, b)
    if not s:
        return "云量未获取到"
    return f"云量{s[0]:.0f}%" + ("，模式分歧大" if s[1] > ctx.cfg["cloud"]["spread_mid_conf"] else "")


VF = {"能看到": 1.0, "可能": 0.65, "未知": 0.6, "看不到": 0.25}


def sky_event(ctx, id, kind, title, a, b, where, base, why, *, note="", src=astro.SRC, rare=None, light="", tip=""):
    """可精确计算的天象 + 云量判断。"""
    vis, det, conf, _ = cloud(ctx, a, b)
    score = base * VF[vis]
    s = [src] + ([ctx.weather.name] if vis != "未知" else [])
    return Event(id, kind, title, a, b, where, vis, det + (f"；{light}" if light else ""), conf,
                 f"{why}；不确定的是云量", s, score, score >= ctx.cfg["rare_score"] if rare is None else rare and vis != "看不到",
                 True, note, cloud_short(ctx, a, b), tip)


# ---------- 精确天象 ----------
def exact(ctx, a, b):
    sky, cfg, out, ck = ctx.sky, ctx.cfg, [], ctx.clock
    for s in sky.showers(a, b):
        r = s["rate"]
        moon = f"月光干扰（月面{s['illum']*100:.0f}%亮，在地平线上）" if s["moon_alt"] > 0 and s["illum"] > .1 else "无明显月光干扰"
        e = sky_event(ctx, f"meteor-{s['id']}-{s['peak_time'].year}", "流星雨", s["name"], s["start"], s["end"],
                      f"辐射点在{compass(s['az'])}方、高{s['alt']:.0f}°；看头顶附近的开阔暗空即可",
                      min(95, 35 + r * 1.5), "极大时刻按 IMO 太阳黄经推算，实际可有数小时偏差",
                      src=f"IMO 流星雨参数 + {astro.SRC}", rare=r >= cfg["meteors"]["rare_rate"],
                      light=f"{moon}；市区光污染会明显减少数量，最好去郊外",
                      note=f"理论极大 {ck.day(s['peak_time'])} {ck.hm(s['peak_time'])}，ZHR≈{s['zhr']}；"
                           f"牛津近郊粗估每小时最多约{max(1, round(r))}颗",
                      tip=f"每小时最多约{max(1, round(r))}颗，极大 {ck.day(s['peak_time'])} {ck.hm(s['peak_time'])}"
                          + ("，有月光干扰" if s["moon_alt"] > 0 and s["illum"] > .1 else ""))
        e.extra["rate"] = r
        out.append(e)
    for x in sky.lunar_eclipses(a, b):
        if not x["visible"]:
            continue
        base = [25, 75, 98][x["k"]]
        out.append(sky_event(ctx, f"lunar-{x['mid']:%Y%m%d}", "月食", x["kind"], x["start"], x["end"],
                             f"{compass(x['az'])}方，牛津可见时段内最高{x['alt']:.0f}°", base, "时刻可精确计算", rare=x["k"] > 0,
                             light="光污染影响不大",
                             note=("半影月食只有轻微变暗，肉眼不易察觉。" if x["k"] == 0 else "") +
                                  (f"食甚 {ck.day(x['mid'])} {ck.hm(x['mid'])}" + ("（此时月亮在地平线下）" if x["mid_alt"] < 0 else "")),
                             tip=f"{compass(x['az'])}方，食甚 {ck.hm(x['mid'])}" + ("（月亮在地平线下）" if x["mid_alt"] < 0 else "") +
                                 ("，变暗轻微、肉眼不易察觉" if x["k"] == 0 else "")))
    for x in sky.solar_eclipses(a, b):
        out.append(sky_event(ctx, f"solar-{x['best']:%Y%m%d}", "日食", "日全食" if x["mag"] >= 1 and x["obsc"] >= 1 else "日偏食",
                             x["start"], x["end"], f"{compass(x['az'])}方，食甚时高{x['alt']:.0f}°", min(99, 60 + 45 * x["obsc"]),
                             "时刻可精确计算", rare=True, light="不受光污染影响",
                             note=f"食甚 {ck.hm(x['best'])}，太阳约{x['obsc']*100:.0f}%面积被遮。⚠️ 全程必须佩戴合格的日食眼镜"
                                  "（ISO 12312-2）；普通墨镜无效，也不要用未加滤光膜的相机、望远镜直视",
                             tip=f"{compass(x['az'])}方，食甚 {ck.hm(x['best'])}，遮挡约{x['obsc']*100:.0f}%\n⚠️ 全程必须戴合格的日食眼镜"
                                 "（ISO 12312-2）；墨镜无效，也不要用未加滤光膜的相机、望远镜直视"))
    for x in sky.supermoons(a, b):
        out.append(sky_event(ctx, f"supermoon-{x['full']:%Y%m%d}", "月相", "超级月亮", x["rise"], x["rise"] + timedelta(hours=1),
                             f"月出时在{compass(x['az'])}方低空", 55, "时刻可精确计算", light="光污染影响不大",
                             note=f"满月 {ck.day(x['full'])} {ck.hm(x['full'])}，地月距离约{x['km']/1e4:.1f}万公里；肉眼看大小差别不明显",
                             tip=f"月出在{compass(x['az'])}方低空"))
    for x in sky.conjunctions(a, b):
        moon = x["q"] == "月亮"
        rare = not moon and x["sep"] <= cfg["planets"]["planet_pair_rare_deg"]
        out.append(sky_event(ctx, f"conj-{x['key']}-{ck.local(x['best'] - timedelta(hours=12)):%Y%m%d}", "行星相合", f"{x['p']}与{x['q']}靠近",
                             x["start"], x["end"], f"{compass(x['az'])}方，高约{x['alt']:.0f}°",
                             90 if rare else 45 if moon else 62, "位置可精确计算", rare=rare, light="亮星体，光污染影响不大",
                             note=f"{ck.hm(x['best'])} 相距约{x['sep']:.1f}°" + ("（月亮直径约0.5°）" if x["sep"] < 3 else ""),
                             tip=f"{compass(x['az'])}方，{ck.hm(x['best'])} 相距约{x['sep']:.1f}°"))
    for x in sky.planet_highlights(a, b):
        if x["type"] == "opp":
            noon = datetime.combine(ck.local(x["time"]).date(), dtime(12), ck.tz).astimezone(UTC)
            if noon > x["time"]:
                noon -= timedelta(days=1)
            g = sky.grid(noon, noon + timedelta(hours=24), 20)
            body = {"mars": "mars", "jupiter": "jupiter barycenter", "saturn": "saturn barycenter"}[x["key"]]
            al, az, _ = sky.altaz(sky.eph[body], g)
            w = np.where((sky.sun_alt(g) < -8) & (al > 15))[0]
            if len(w):
                k = int(w[al[w].argmax()])
                out.append(sky_event(ctx, f"opp-{x['key']}-{x['time'].year}", "行星", f"{x['name']}冲日", g[w[0]], g[w[-1]],
                                     f"午夜前后在{compass(az[k])}方最高（{al[k]:.0f}°）", 50, "时刻可精确计算",
                                     light="光污染影响不大", note="一年中最亮、整夜可见，前后数周都适合看",
                                     tip=f"午夜前后在{compass(az[k])}方最高，前后数周都适合看"))
        elif x["alt"] >= 6:
            out.append(sky_event(ctx, f"elong-{x['key']}-{x['time']:%Y%m%d}", "行星", f"{x['name']}{'东' if x['east'] else '西'}大距",
                                 x["start"], x["end"], f"{compass(x['az'])}方低空，最高{x['alt']:.0f}°", 40, "时刻可精确计算",
                                 light="需要地平线开阔", note=f"{'傍晚' if x['east'] else '黎明'}可见，与太阳相距{x['deg']:.0f}°，前后几天都行",
                                 tip=f"{compass(x['az'])}方低空，前后几天都行"))
    return [e for e in out if e.end > a and e.start < b]


# ---------- 朝晚霞 ----------
def canvas(c):
    return float(np.interp(c, [5, 35, 75, 100], [0, 1, 1, .45]))


def glow_score(W, typ, t):
    """经验评分（未经实测校准）：中高云作“画布”，本地与太阳方向低云作“遮挡”。"""
    a, b = (t - timedelta(minutes=40), t + timedelta(minutes=10)) if typ == "sunrise" else (t - timedelta(minutes=10), t + timedelta(minutes=40))
    i = W.idx(a, b)
    out, parts = [], []
    for m in range(len(W.models)):
        def v(var, p="home"):
            x = W.series(var, i, p)
            return np.nanmean(x[m]) if x.shape[0] > m and np.isfinite(x[m]).any() else np.nan
        lo, mi, hi = v("cloud_cover_low"), v("cloud_cover_mid"), v("cloud_cover_high")
        path = [max(v("cloud_cover_low", f"{typ}{km}"), .6 * v("cloud_cover_mid", f"{typ}{km}")) for km in (80, 160, 280)]
        if not np.isfinite([lo, mi, hi, *path]).all():
            continue
        out.append(100 * canvas(max(mi, hi)) * (1 - .85 * lo / 100) * (1 - .9 * np.mean(path) / 100))
        parts.append((lo, mi, hi, np.mean(path)))
    if not out:
        return None
    return float(np.median(out)), float(max(out) - min(out)), np.median(parts, axis=0), len(out)


def glow_scores(ctx):
    """未来每次日出日落 → (类型, 时刻, 方位, 自算结果|None, Sunsethue分|None, 综合评分|None)"""
    G, out, hue = ctx.cfg["glow"], [], ctx.hue
    for typ, t, az in ctx.sky.sunrise_sunset(ctx.now, ctx.end):
        s = glow_score(ctx.weather, typ, t)
        if not s:
            out.append((typ, t, az, None, None, None))
            continue
        own, h = s[0], None
        if not isinstance(hue, SourceError):
            h = next((e["quality"] for e in hue["events"] if e["type"] == typ and abs(e["time"] - t) < timedelta(minutes=45)), None)
        out.append((typ, t, az, s, h, own if h is None else G["sunsethue_weight"] * h + (1 - G["sunsethue_weight"]) * own))
    return out


def glow_summary(ctx):
    """一行朝晚霞概况。达标的已在正文列出，这里只补充“没有达标”和“缺数据”。"""
    head = "🌅 朝晚霞："
    if isinstance(ctx.weather, SourceError):
        return head + "云量未获取到，无法评分"
    G, days, ck = ctx.cfg["glow"], ctx.cfg["schedule"]["detail_days"], ctx.clock
    rows = glow_scores(ctx)
    ok = [r for r in rows if r[5] is not None]
    if not ok:
        return head + "云层数据不足，无法评分"
    miss = f"{len(rows) - len(ok)}次缺数据未评分" if len(ok) < len(rows) else ""
    typ, t, _, s, _, score = max(ok, key=lambda r: r[5])
    if score >= G["report_score"] or ctx.cfg.get("special_only"):   # 只推特别天象时，不提普通霞光
        return head + miss if miss else ""
    return head + f"{days}天内无达标，最高 {ck.day(t)}{'朝霞' if typ == 'sunrise' else '晚霞'} {score:.0f}/100" + \
        ("（模式分歧大）" if s[1] > G["disagree"] else "") + (f"；{miss}" if miss else "")


def glows(ctx):
    if isinstance(ctx.weather, SourceError):
        return []
    G, out = ctx.cfg["glow"], []
    for typ, t, az, s, h, score in glow_scores(ctx):
        if score is None or score < G["report_score"]:
            continue
        own, spread, (lo, mi, hi, path), n = s
        lead = ctx.lead(t)
        if lead > G["firm_days"]:
            conf, why = TREND, "超过3天，朝晚霞无法可靠预报"
        else:
            conf = "中" if lead <= 1.5 and spread <= 35 else "低"
            why = f"{n}个模式评分相差{spread:.0f}分"
            if h is None:
                why += "；无 Sunsethue 数据，仅凭云层经验评分"
            elif abs(h - own) > G["disagree"]:
                conf, why = "低", f"Sunsethue {h:.0f}分与自算{own:.0f}分分歧大"
            else:
                why += f"；Sunsethue {h:.0f}分、自算{own:.0f}分一致"
                if lead <= 1 and spread <= 20:
                    conf = "高"
        fire = score >= G["fire_score"]
        a, b = (t - timedelta(minutes=35), t + timedelta(minutes=5)) if typ == "sunrise" else (t - timedelta(minutes=5), t + timedelta(minutes=35))
        nm = "朝霞" if typ == "sunrise" else "晚霞"
        out.append(Event(f"{typ}-{ctx.clock.local(t):%Y%m%d}", "霞光", f"{nm}（火烧云级别）" if fire else nm, a, b,
                         f"{compass(az)}方地平线（{az:.0f}°），全天也可能染色", "可能",
                         f"中云{mi:.0f}%、高云{hi:.0f}%，低云{lo:.0f}%，太阳方向遮挡{path:.0f}%；不受月光和光污染影响",
                         conf, why, [ctx.weather.name] + (["Sunsethue"] if h is not None else []), score,
                         fire and conf != TREND,
                         note=f"{'日出' if typ == 'sunrise' else '日落'} {ctx.clock.hm(t)}；综合评分 {score:.0f}/100",
                         short=f"评分{score:.0f}" + ("，模式分歧大" if spread > G["disagree"] else ""), tip=f"{compass(az)}方"))
    return out


# ---------- 无月晴夜 ----------
def nights(ctx, n):
    """未来 n 夜的（正午, 正午+24h）"""
    d0 = (ctx.clock.local(ctx.now) - timedelta(hours=12)).date()
    for i in range(n):
        noon = datetime.combine(d0 + timedelta(days=i), dtime(12), ctx.clock.tz).astimezone(UTC)
        yield d0 + timedelta(days=i), noon, noon + timedelta(hours=24)


def stars(ctx):
    if isinstance(ctx.weather, SourceError):
        return []
    S, out = ctx.cfg["stars"], []
    for day, a, b in nights(ctx, ctx.cfg["schedule"]["detail_days"]):
        g = [x for x in ctx.sky.grid(a, b, 20) if x >= ctx.now]
        if not g:
            continue
        sun = ctx.sky.sun_alt(g)
        astro_dark = bool((sun < -18).any())
        dark = sun < (-18 if astro_dark else -12)
        mal, ill = ctx.sky.moon(g)
        ok = []
        for i, x in enumerate(g):
            s = ctx.weather.stat("cloud_cover", x, x) if dark[i] and (mal[i] < 0 or ill[i] <= S["max_moon_illum"]) else None
            ok.append(bool(s and s[0] <= S["max_cloud"]))
        best, cur = (0, 0), None
        for i, o in enumerate(ok + [False]):
            if o and cur is None: cur = i
            if not o and cur is not None:
                if i - cur > best[1] - best[0]: best = (cur, i)
                cur = None
        hrs = (best[1] - best[0]) / 3
        if hrs < S["min_hours"]:
            continue
        s, e = g[best[0]], g[best[1] - 1] + timedelta(minutes=20)
        vis, det, conf, med = cloud(ctx, s, e)
        out.append(Event(f"stars-{day:%Y%m%d}", "观星夜", "无月晴夜", s, e, "全天；避开市中心方向的光", vis,
                         det + "；无月光干扰；郊外暗处才看得到银河" + ("" if astro_dark else "；夏季无完全天文黑夜，天空略亮"),
                         conf, f"月相精确，云量提前{max(0, ctx.lead(s)):.0f}天预报", [ctx.weather.name, astro.SRC],
                         min(72, 45 + 3 * hrs + (S["max_cloud"] - (med or 0)) / 3), hrs >= S["rare_hours"], note=f"连续约{hrs:.0f}小时",
                         short=cloud_short(ctx, s, e)))
    return out


# ---------- 极光预报 ----------
def aurora_forecast(ctx):
    if isinstance(ctx.kp, SourceError):
        return []
    A, out = ctx.cfg["aurora"], []
    for day, a, b in nights(ctx, 4):
        g = [x for x in ctx.sky.grid(a, b, 20) if x >= ctx.now]
        if not g:
            continue
        sun = ctx.sky.sun_alt(g)
        cand = []
        for t, kp in ctx.kp:
            i = [k for k, x in enumerate(g) if t <= x < t + timedelta(hours=3) and sun[k] < A["dark_sun_alt"]]
            if i and kp >= A["kp_mention"]:
                cand.append((kp, g[i[0]], g[i[-1]]))
        if not cand:
            continue
        kp = max(c[0] for c in cand)
        s, e = min(c[1] for c in cand), max(c[2] for c in cand)
        vis, det, _, _ = cloud(ctx, s, e)
        far = ctx.lead(s) > 1
        strong = kp >= A["kp_rare"]
        out.append(Event(f"aurora-fc-{day:%Y%m%d}", "极光", f"极光可能（预报 Kp {kp:.1f}）", s, e, "北方低空，找北面无遮挡的暗处",
                         "看不到" if vis == "看不到" else "可能", det + "；光污染影响很大，相机比肉眼容易拍到",
                         TREND if far else "低", "极光超过1天只能看趋势" if far else "Kp 是全球指数，不能保证牛津可见；以实时提醒为准",
                         ["NOAA SWPC Kp 预报"] + ([ctx.weather.name] if vis != "未知" else []),
                         (85 if strong else 60) * (0.5 if vis == "看不到" else 1), strong and vis != "看不到",
                         short=cloud_short(ctx, s, e), tip="北方低空，相机比肉眼易拍到"))
    return out


# ---------- 雾/雾凇 ----------
def fogs(ctx):
    if isinstance(ctx.weather, SourceError):
        return []
    F, W, out = ctx.cfg["fog"], ctx.weather, []
    for day, a, b in nights(ctx, F["max_days"] + 1):
        a, b = max(a + timedelta(hours=6), ctx.now), min(b, ctx.now + timedelta(days=F["max_days"]))   # 18 时至次日正午
        if b <= a:
            continue
        i = W.idx(a, b)
        code, vis, tmp = W.series("weather_code", i), W.series("visibility", i), W.series("temperature_2m", i)
        if not code.size:
            continue
        nan = np.full(code.shape, np.nan)
        vis = vis if vis.shape == code.shape else nan
        tmp = tmp if tmp.shape == code.shape else nan
        fog = np.isin(code, (45, 48)) | (vis < F["visibility_m"])
        rime = fog & (tmp <= F["rime_temp_c"])
        for mask, nm, base in ((rime, "雾凇可能", 62), (fog, "晨雾/夜雾", 50)):
            k = np.where(mask.sum(axis=0) >= F["min_models"])[0]
            if len(k) < 2:
                continue
            s, e = W.times[i[k[0]]], W.times[i[k[-1]]]
            m = int(mask[:, k].sum(axis=0).max())
            t = tmp[:, k]
            out.append(Event(f"{'rime' if nm[1] == '凇' else 'fog'}-{day:%Y%m%d}", "雾景", nm, s, e, "泰晤士河、Port Meadow 等低洼水边；想俯瞰雾面可到周边高处",
                             "可能", (f"气温约{np.nanmedian(t):.0f}°C；" if np.isfinite(t).any() else "") + "雾的位置和时间很局地",
                             "中" if m >= 3 and ctx.lead(s) <= 1 else "低", f"{m}个模式同时预报有雾；雾凇、云海本身没有专门预报" , [W.name], base, False,
                             note="雾中驾车、骑行请注意安全",
                             short=f"{m}个模式支持", tip="低洼水边；驾车、骑行注意安全"))
            break
    return out


# ---------- 下雪 ----------
def has_snow_data(W):
    return not isinstance(W, SourceError) and bool(np.isfinite(W.data["home"]["snowfall"]).any())


def snows(ctx):
    """至少 min_models 个模式在相近时段（前后2小时）都报有雪才提醒。"""
    if not has_snow_data(ctx.weather):
        return []
    S, W, out = ctx.cfg["snow"], ctx.weather, []
    i = W.idx(ctx.now + timedelta(minutes=31), ctx.now + timedelta(days=S["max_days"]))
    x = W.series("snowfall", i)
    x = np.nan_to_num(x[np.isfinite(x).any(axis=1)])
    if len(i) < 5 or len(x) < S["min_models"]:
        return []
    near = np.array([np.convolve(r, np.ones(5), "same") for r in x])
    k = np.where((near >= S["min_cm"]).sum(axis=0) >= S["min_models"])[0]
    for g in np.split(k, np.where(np.diff(k) > 3)[0] + 1) if len(k) else []:
        y = x[:, g[0]:g[-1] + 1]
        cm = y.sum(axis=1)
        w = np.where(np.median(y, axis=0) >= .05)[0]
        w = w if len(w) else np.where(y.max(axis=0) >= .05)[0]
        s = max(ctx.now, W.times[i[g[0] + w[0]]] - timedelta(hours=1))   # 数值是前一小时的累计
        e = W.times[i[g[0] + w[-1]]]
        n, lead = int((cm >= S["min_cm"]).sum()), ctx.lead(s)
        lo, hi = round(float(cm.min())), round(float(cm.max()))
        amt = "不足1厘米" if hi < 1 else f"约{hi}厘米" if lo == hi else f"约{lo}–{hi}厘米"
        t = W.stat("temperature_2m", s, e)
        sure = n == len(x) and n >= 3
        out.append(Event(f"snow-{ctx.clock.local(s):%Y%m%d}", "降雪", "下雪", s, e, "", "能看到" if sure and lead <= 1.5 else "可能",
                         f"{n}/{len(x)}个模式预报有雪，新雪{amt}", "中" if sure and lead <= 2 else "低", "雨雪界线对气温很敏感",
                         [W.name], min(95, 60 + 7 * float(np.median(cm))), True, extra={"shift_min": 180, "cm": round(float(np.median(cm)), 1)},
                         short=f"新雪{amt}，{n}/{len(x)}个模式支持",
                         tip=(f"气温约{t[0]:.0f}°C" + ("，可能夹雨、不易积雪" if t[0] >= .5 else "")) if t else ""))
    return out


# ---------- 彗星 ----------
def comet_events(ctx):
    if isinstance(ctx.comets, SourceError):
        return []
    C, out = ctx.cfg["comets"], []
    for c in ctx.comets:
        if not c["eph"]:
            continue
        for day, a, b in nights(ctx, 5):
            w = [(t, az, al) for t, az, al in c["eph"] if max(a, ctx.now) <= t < b and al >= C["min_alt"]]
            if w:
                sun = ctx.sky.sun_alt([x[0] for x in w])
                w = [x for x, s in zip(w, sun) if s < -12]
            if not w or cloud(ctx, w[0][0], w[-1][0])[0] == "看不到":
                continue
            k = max(w, key=lambda x: x[2])
            naked = c["mag"] <= C["rare_mag"]
            out.append(sky_event(ctx, f"comet-{c['des'].replace(' ', '')}", "彗星", f"彗星 {c['name']}", w[0][0], w[-1][0],
                                 f"{compass(k[1])}方，最高{k[2]:.0f}°", 88 if naked else 58, "位置可计算，亮度变化难预测",
                                 src="COBS 亮度估计 + JPL Horizons", rare=naked,
                                 light="月光和光污染会明显影响", note=f"COBS 估计当前约{c['mag']:.1f}等，{'暗处肉眼可能看到' if naked else '需要双筒望远镜'}",
                                 tip=f"{compass(k[1])}方，约{c['mag']:.1f}等，{'暗处肉眼可能看到' if naked else '需双筒望远镜'}"))
            break
    return out


def special(e, cfg):
    """是否“特别”。普通霞光、晴夜、雾、行星大距/冲日、月亮与行星靠近都不算。"""
    return {"霞光": e.rare,                                       # 火烧云级别，且在可预报范围内
            "流星雨": e.extra.get("rate", 0) >= cfg.get("special_min_meteors", 10),
            "月食": "半影" not in e.title, "行星相合": e.rare, "雾景": "雾凇" in e.title,
            "观星夜": False, "行星": False}.get(e.kind, True)


def keep(evs, cfg):
    return [e for e in evs if special(e, cfg)] if cfg.get("special_only") else evs


def collect(ctx):
    ev = exact(ctx, ctx.now, ctx.end) + glows(ctx) + stars(ctx) + aurora_forecast(ctx) + fogs(ctx) + snows(ctx) + comet_events(ctx)
    return sorted(keep(ev, ctx.cfg), key=lambda e: (-e.score, e.start))
