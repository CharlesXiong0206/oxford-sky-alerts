from datetime import datetime, timedelta, timezone
import pytest
from skywatch import astro, aurora, daily, events, notify, sources
from skywatch.common import Clock, SourceError, load_config

U = timezone.utc
CFG = {**load_config(), "special_only": False}                    # 多数测试针对完整内容
SPECIAL = {**CFG, "special_only": True}
SKY, CK = astro.Sky(CFG), Clock(CFG)
ERR = SourceError("x")
D = lambda *a: datetime(*a, tzinfo=U)


def wx(now, **kw):
    """合成天气（只用于测试）"""
    base = dict(cloud_cover=10, cloud_cover_low=0, cloud_cover_mid=0, cloud_cover_high=0, temperature_2m=5,
                relative_humidity_2m=70, visibility=20000, weather_code=0, wind_speed_10m=3, snowfall=0)
    pts = events.glow_points(CFG, SKY, now)
    h0 = now.replace(hour=0, minute=0)
    raw = []
    for p in pts:
        v = {**base, **{k[5:]: x for k, x in kw.items() if k.startswith("home_") and p == "home"},
             **{k: x for k, x in kw.items() if not k.startswith("home_")}}
        h = {"time": [(h0 + timedelta(hours=i)).strftime("%Y-%m-%dT%H:%M") for i in range(168)]}
        for k, x in v.items():
            for m in sources.MODELS:
                h[f"{k}_{m}"] = [x] * 168
        raw.append({"hourly": h})
    return sources.Weather(pts, raw, now)


def ctx(now, w=ERR, kp=ERR, hue=ERR, com=ERR):
    return events.Ctx(CFG, now, CK, SKY, w, kp, hue, com)


# --- 天文 ---
def test_known_eclipses():
    x, = SKY.solar_eclipses(D(2027, 7, 25), D(2027, 8, 10))
    assert CK.hm(x["best"])[:2] in ("09", "10") and .35 < x["obsc"] < .45
    x, = SKY.lunar_eclipses(D(2026, 8, 20), D(2026, 9, 1))       # NASA: 偏食 02:34–05:52 UT
    assert abs(x["c1"] - D(2026, 8, 28, 2, 34)) < timedelta(minutes=2) and x["kind"] == "月偏食"


def test_quadrantids_matches_imo():                              # IMO 2027: 1/4 03:25 UT
    x, = SKY.showers(D(2027, 1, 1), D(2027, 1, 6))
    assert abs(x["peak_time"] - D(2027, 1, 4, 3, 25)) < timedelta(minutes=30)


def test_solar_eclipse_has_safety_warning():
    e = next(e for e in events.collect(ctx(D(2027, 7, 31, 8))) if e.kind == "日食")
    assert "日食眼镜" in e.note and e.visible == "未知" and "未获取到" in e.detail


# --- 时区 ---
def test_dst():
    assert CK.hm(D(2027, 3, 28, 0, 59)) == "00:59" and CK.hm(D(2027, 3, 28, 1, 0)) == "02:00"
    assert CK.hm(D(2027, 10, 31, 0, 30)) == "01:30" and CK.hm(D(2027, 10, 31, 1, 30)) == "01:30"
    assert "次日" in CK.span(D(2027, 7, 1, 22, 0), D(2027, 7, 1, 23, 30))


def test_three_day_cadence_across_dst():
    st, modes = {}, []
    for d in range(26, 33):
        now = CK.local(D(2027, 3, 1)).replace(hour=8) + timedelta(days=d - 1)
        m, _, _, st = daily.build(ctx(now.astimezone(U)), st)
        modes.append(m == "report")
    assert modes == [True, False, False, True, False, False, True]


# --- 朝晚霞 ---
NOW = D(2027, 1, 12, 8)


def test_glow_logic():
    good = events.glows(ctx(NOW, wx(NOW, home_cloud_cover_high=55, home_cloud_cover=55)))
    assert good and all(e.confidence != "高" for e in good)       # 无 Sunsethue 不给高把握
    when = {f"{k}-{CK.local(t):%Y%m%d}": t for k, t, _ in SKY.sunrise_sunset(NOW, NOW + timedelta(days=6))}
    assert {e.confidence == "趋势参考" for e in good} == {True, False}
    assert all((e.confidence == "趋势参考") == (when[e.id] - NOW > timedelta(days=3)) for e in good)
    assert not any(e.rare and e.confidence == "趋势参考" for e in good)
    assert not events.glows(ctx(NOW, wx(NOW)))                   # 无云无霞
    assert not events.glows(ctx(NOW, wx(NOW, cloud_cover_low=95, cloud_cover_high=55)))


def test_glow_disagreement_low_confidence():
    w = wx(NOW, home_cloud_cover_high=55)
    t = next(t for k, t, _ in SKY.sunrise_sunset(NOW, NOW + timedelta(days=1)) if k == "sunset")
    es = events.glows(ctx(NOW, w, hue={"events": [dict(type="sunset", time=t, quality=40.0)]}))
    e = next(e for e in es if e.id == f"sunset-{CK.local(t):%Y%m%d}")
    assert e.confidence == "低" and "分歧" in e.why and "Sunsethue" in e.sources


def test_glow_summary():
    low = events.glow_summary(ctx(NOW, wx(NOW)))                 # 无云：不达标，但要说明最高分
    assert "无达标，最高" in low and "\n" not in low
    assert events.glow_summary(ctx(NOW, wx(NOW, home_cloud_cover_high=55, home_cloud_cover=55))) == ""   # 达标的在正文，不重复
    w = wx(NOW)
    for v in ("cloud_cover_low", "cloud_cover_mid", "cloud_cover_high"):
        w.data["home"][v][:] = float("nan")                      # 缺数据不能说成“评分低”
    assert "数据不足" in events.glow_summary(ctx(NOW, w)) and "无达标" not in events.glow_summary(ctx(NOW, w))
    assert "未获取到" in events.glow_summary(ctx(NOW))


def test_glow_summary_only_in_report():
    m, _, b, st = daily.build(ctx(NOW, wx(NOW)), {})
    assert m == "report" and sum("🌅" in x for x in b) == 1
    n2 = NOW + timedelta(days=1)
    m, _, b, _ = daily.build(ctx(n2, wx(n2)), st)
    assert m == "quiet" and not b                                # 静默日不因概况而推送


def test_report_is_concise(monkeypatch):
    monkeypatch.delenv("SUNSETHUE_API_KEY", raising=False)
    n = D(2026, 12, 31, 8)
    c = ctx(n, wx(n))
    t = "\n\n".join(daily.build(c, {})[2])
    assert "Sunsethue" not in t and "来源" not in t and "Open-Meteo" in t
    assert t.count("象限仪座流星雨") == 1 and "超级月亮" in t      # 正文列过的，后面不再重复
    assert t.count("🌌") == 1 and t.count("无月晴夜") == 1         # 观星夜合并
    monkeypatch.setenv("SUNSETHUE_API_KEY", "k")                 # 配了密钥却失败，仍要提示
    assert "Sunsethue" in "\n".join(daily.build(c, {})[2])


def test_no_past_events():
    n = D(2027, 1, 4, 12)                                        # 象限仪座已结束
    evs = daily.build(ctx(n, wx(n)), {})
    assert "象限仪座" not in "\n".join(evs[2])


def test_solar_eclipse_push_keeps_warning():
    n = D(2027, 7, 31, 8)
    assert "必须戴合格的日食眼镜" in "\n".join(daily.build(ctx(n), {})[2])
    assert "必须戴合格的日食眼镜" in "\n".join(daily.build(ctx(n - timedelta(days=20)), {})[2])   # 远期列表里也要有


# --- 只推送特别的天象 ---
def sctx(now, w=ERR, **k):
    c = ctx(now, w, **k); c.cfg = SPECIAL
    return c


def test_special_is_default():
    assert load_config()["special_only"] is True


def test_special_ordinary_days_are_silent():
    n = D(2027, 1, 6, 8)                                         # 晴夜、无流星雨
    assert events.stars(ctx(n, wx(n)))
    m, _, b, st = daily.build(sctx(n, wx(n)), {})
    assert m == "quiet" and not b and "last_report" not in st and st["last_check"]
    m, _, b, _ = daily.build(sctx(n, wx(n)), {}, force=True)     # 手动测试仍会发送
    t = "\n".join(b)
    assert m == "report" and "没有特别的天象" in t and "无月晴夜" not in t and "朝晚霞" not in t


def test_special_glow_only_fire():
    es = events.collect(sctx(NOW, wx(NOW, home_cloud_cover_high=55, home_cloud_cover=55)))
    assert es and all(e.score >= CFG["glow"]["fire_score"] and e.confidence != "趋势参考" for e in es if e.kind == "霞光")
    mid = wx(NOW, home_cloud_cover_high=55, cloud_cover_low=25)   # 普通霞光：达到汇报线但不到火烧云
    assert any(55 <= e.score < 75 for e in events.glows(ctx(NOW, mid)))
    assert not [e for e in events.collect(sctx(NOW, mid)) if e.kind == "霞光"]


def test_special_keeps_showers_and_eclipses():
    n = D(2027, 1, 1, 8)
    m, _, b, st = daily.build(sctx(n, wx(n)), {})
    assert m == "report" and "象限仪座流星雨" in "\n".join(b) and "金星" not in "\n".join(b)
    n2 = n + timedelta(days=3)
    assert daily.build(sctx(n2 - timedelta(hours=8), wx(n2)), st)[0] == "quiet"      # 已报且无变化：不重复推
    n = D(2027, 7, 31, 8)
    t = "\n".join(daily.build(sctx(n, wx(n)), {})[2])
    assert "日偏食" in t and "日食眼镜" in t and "南宝瓶座" not in t


def test_special_tells_when_forecast_turns_bad():
    st = daily.build(sctx(NOW, wx(NOW, home_cloud_cover_high=55, home_cloud_cover=55)), {})[3]
    n = NOW + timedelta(days=1)
    m, _, b, _ = daily.build(sctx(n, wx(n, cloud_cover_low=100, cloud_cover=100)), st)
    assert m == "extra" and "转差" in "\n".join(b)


# --- 下雪 ---
def snow_wx(now, hours, cms, temp=0):
    """hours：从 now 起第几个小时有雪；cms：三个模式各自的每小时新雪"""
    w = wx(now, temperature_2m=temp)
    k0 = w.times.index(now)
    for m, c in enumerate(cms):
        for h in hours: w.data["home"]["snowfall"][m, k0 + h] = c
    return w


def test_snow_needs_two_models():
    assert not events.snows(ctx(NOW, wx(NOW)))
    assert not events.snows(ctx(NOW, snow_wx(NOW, range(24, 28), (2, 0, 0))))     # 单一模式不报
    e, = events.snows(ctx(NOW, snow_wx(NOW, range(24, 28), (1, 1, 0))))
    assert e.visible == "可能" and e.confidence == "低" and "2/3" in e.short
    e, = events.snows(ctx(NOW, snow_wx(NOW, range(24, 28), (.5, 1, 1.5))))
    assert e.start == NOW + timedelta(hours=23) and e.end == NOW + timedelta(hours=27)
    assert e.visible == "能看到" and "约2–6厘米" in e.short
    assert not events.snows(ctx(NOW, snow_wx(NOW, range(90, 94), (1, 1, 1))))      # 超过3天不报


def test_snow_timing_offset_and_missing_model():
    w = wx(NOW); k = w.times.index(NOW); a = w.data["home"]["snowfall"]
    a[0, k + 20] = 1; a[1, k + 22] = 1                            # 两个模式时段略有先后，仍算同一场
    assert len(events.snows(ctx(NOW, w))) == 1
    w.data["home"]["snowfall"][:] = float("nan")
    c = ctx(NOW, w)
    assert not events.snows(c) and any("降雪" in x for x in daily.source_notes(c))


def test_snow_pushed_on_silent_day_and_not_repeated():
    st = {"last_report": NOW.date().isoformat()}
    n = NOW + timedelta(days=1)
    m, title, b, st2 = daily.build(sctx(n, snow_wx(n, range(24, 28), (1, 1, 1))), st)
    assert m == "extra" and "下雪" in title and "下雪" in b[0]
    n2 = n + timedelta(hours=12)
    assert daily.build(sctx(n2, snow_wx(n2, range(13, 17), (1, 1, 1))), st2)[0] == "quiet"        # 只差1小时：不重复
    m, _, b, _ = daily.build(sctx(n2, snow_wx(n2, range(12, 16), (3, 3, 3))), st2)
    assert m == "extra" and "雪量预报增加" in b[0]
    m, _, b, _ = daily.build(sctx(n2, wx(n2)), st2)
    assert m == "extra" and "转差" in b[0]
    w = wx(n2); w.data["home"]["snowfall"][:] = float("nan")
    assert daily.build(sctx(n2, w), st2)[0] == "quiet"            # 缺数据不能说成“转差”


def test_fog_needs_models():
    es = events.fogs(ctx(NOW, wx(NOW, weather_code=48, temperature_2m=-3, visibility=300)))
    assert es and es[0].title == "雾凇可能"
    assert not events.fogs(ctx(NOW, wx(NOW)))


def test_stars_no_moon():
    assert events.stars(ctx(D(2027, 1, 7, 12), wx(D(2027, 1, 7, 12))))
    assert not events.stars(ctx(D(2027, 1, 7, 12), wx(D(2027, 1, 7, 12), cloud_cover=90)))


# --- 去重 ---
def test_dedupe_and_change():
    w = wx(NOW, home_cloud_cover_high=55, home_cloud_cover=55)
    m, _, b, st = daily.build(ctx(NOW, w), {})
    assert m == "report"
    n2 = NOW + timedelta(days=1)
    m, _, b, st2 = daily.build(ctx(n2, wx(n2, home_cloud_cover_high=55, home_cloud_cover=55)), st)
    assert not any(x.startswith("🟡 晚霞") and "1月13日" in x for x in b)   # 不重复
    m, _, b, st3 = daily.build(ctx(n2, wx(n2, cloud_cover_low=100, cloud_cover=100)), st)
    assert m == "extra" and any("转差" in x for x in b)
    m, _, b, _ = daily.build(ctx(n2, wx(n2, cloud_cover_low=100, cloud_cover=100)), st3)
    assert m == "quiet" and not b                                # 转差也只说一次


def test_all_sources_down():
    m, _, b, _ = daily.build(ctx(NOW), {})
    t = "\n".join(b)
    assert m == "report" and "未获取到" in t and "晚霞" not in t.replace("朝晚霞", "")


# --- 极光 ---
OK = lambda v: (v, NOW)


@pytest.mark.parametrize("dark,aw,kp,cloud,want", [
    (True, OK("red"), ERR, None, "red"), (False, OK("red"), OK(9.0), 0, None),
    (True, OK("amber"), OK(5.0), 10, None), (True, OK("amber"), OK(6.3), 10, "amber"),
    (True, OK("amber"), OK(6.3), 95, None), (True, OK("green"), OK(8.0), 0, None),
    (True, ERR, OK(7.0), 0, "kp"), (True, ERR, ERR, None, None)])
def test_aurora_decide(dark, aw, kp, cloud, want):
    assert aurora.decide(CFG, dark, aw, kp, cloud) == want


def test_aurora_dedupe():
    st = {"last_alert": dict(level="amber", night="2027-01-12", at=NOW.isoformat())}
    t = NOW + timedelta(hours=1)
    assert not aurora.should_send("amber", st, "2027-01-12", t, 6)
    assert aurora.should_send("red", st, "2027-01-12", t, 6)       # 升级立即再发
    assert aurora.should_send("amber", st, "2027-01-13", t, 6)
    assert not aurora.should_send(None, st, "2027-01-13", t, 6)


def test_aurora_failure_notice_once(monkeypatch):
    sent = []
    monkeypatch.setattr(aurora, "send", lambda *a, **k: sent.append(a[0]))
    def bad(*a): raise SourceError("超时")
    monkeypatch.setattr(sources, "aurorawatch", bad); monkeypatch.setattr(sources, "kp_now", bad)
    st, night = {}, D(2027, 1, 12, 23)
    for _ in range(10): st, _ = aurora.check(CFG, SKY, CK, st, night)
    assert sent == ["极光监测异常"]
    monkeypatch.setattr(sources, "aurorawatch", lambda *a: ("green", night))
    st, _ = aurora.check(CFG, SKY, CK, st, night)
    assert sent[-1] == "极光监测已恢复" and not st


# --- 数据源解析与过期 ---
def test_kp_both_formats_and_stale(monkeypatch):
    new = [{"time_tag": "2027-01-12T21:00:00", "kp": 6.33, "observed": "predicted", "noaa_scale": "G2"}]
    old = [["time_tag", "kp", "observed", "noaa_scale"], ["2027-01-12 21:00:00", "6.33", "predicted", "G2"]]
    for raw in (new, old):
        monkeypatch.setattr(sources, "get_json", lambda *a, **k: raw)
        assert sources.kp_forecast(NOW) == [(D(2027, 1, 12, 21), 6.33)]
        with pytest.raises(SourceError): sources.kp_forecast(NOW + timedelta(days=5))
    for raw in ([], {}, [{"a": 1}]):
        monkeypatch.setattr(sources, "get_json", lambda *a, **k: raw)
        with pytest.raises(SourceError): sources.kp_forecast(NOW)


def test_aurorawatch_parse(monkeypatch):
    class R: content = b'<current_status><updated><datetime>2027-01-12T07:55:00+0000</datetime></updated><site_status site_id="x" status_id="red"/></current_status>'
    monkeypatch.setattr(sources, "http_get", lambda *a, **k: R)
    assert sources.aurorawatch(NOW, 30)[0] == "red"
    with pytest.raises(SourceError): sources.aurorawatch(NOW + timedelta(hours=1), 30)


# --- 推送 ---
def test_split_utf8():
    p = notify.split(["极光" * 900, "流星" * 100, "a"])
    assert all(len(x.encode()) <= notify.LIMIT for x in p) and "".join(p).replace("\n", "") == "极光" * 900 + "流星" * 100 + "a"


def test_push_failure_raises_without_topic_leak(monkeypatch):
    import requests
    monkeypatch.setenv("NTFY_TOPIC", "secret-topic"); monkeypatch.delenv("DRY_RUN", raising=False)
    monkeypatch.setattr(notify.time, "sleep", lambda s: None)
    def boom(*a, **k): raise requests.ConnectionError("secret-topic")
    monkeypatch.setattr(notify.requests, "post", boom)
    with pytest.raises(RuntimeError) as e: notify.send("t", ["b"])
    assert "secret-topic" not in str(e.value)


def test_s3_fallback_rejects_stale(monkeypatch):
    def fake(url, **k):
        if "api.open-meteo" in url: raise SourceError("429")
        return {"last_run_initialisation_time": (NOW - timedelta(days=20)).timestamp(), "temporal_resolution_seconds": 3600,
                "chunk_time_length": 193, "crs_wkt": "BBOX[-90,-180,90,179.75]"}
    monkeypatch.setattr(sources, "get_json", fake)
    with pytest.raises(SourceError, match="不足2个"): sources.open_meteo({"home": (51.75, -1.26)}, NOW)


def test_model_disagreement_is_not_certain():
    w = wx(NOW)
    w.data["home"]["cloud_cover"][0] = 90
    vis, det, conf, _ = events.cloud(ctx(NOW, w), NOW, NOW + timedelta(hours=2))
    assert vis == "可能" and conf == "低" and "分歧" in det
