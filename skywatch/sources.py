"""外部数据源。任何异常都转成 SourceError，绝不返回编造值。"""
import math, os, re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from concurrent.futures import ThreadPoolExecutor
import numpy as np
import omfiles
import requests
from .common import UA, UTC, SourceError, get_json, http_get, parse_utc

MODELS = ["ukmo_seamless", "ecmwf_ifs025", "icon_seamless"]
VARS = ["cloud_cover", "cloud_cover_low", "cloud_cover_mid", "cloud_cover_high",
        "temperature_2m", "relative_humidity_2m", "visibility", "weather_code", "wind_speed_10m", "snowfall"]


def offset(lat, lon, az, km):
    d, la, lo, b = km / 6371, math.radians(lat), math.radians(lon), math.radians(az)
    la2 = math.asin(math.sin(la) * math.cos(d) + math.cos(la) * math.sin(d) * math.cos(b))
    lo2 = lo + math.atan2(math.sin(b) * math.sin(d) * math.cos(la), math.cos(d) - math.sin(la) * math.sin(la2))
    return round(math.degrees(la2), 3), round(math.degrees(lo2), 3)


class Weather:
    """三个气象模式；取中位数，用极差衡量不确定性。"""

    def __init__(self, points, raw, fetched, models=MODELS, name="Open-Meteo（UKMO/ECMWF/ICON）"):
        self.fetched, self.points, self.models, self.name = fetched, points, models, name
        raw = raw if isinstance(raw, list) else [raw]
        if len(raw) != len(points):
            raise SourceError("Open-Meteo 返回的地点数不符")
        self.data = {}
        try:
            self.times = [parse_utc(x) for x in raw[0]["hourly"]["time"]]
            for key, r in zip(points, raw):
                h = r["hourly"]
                miss = [None] * len(self.times)     # 缺的变量补空行，保持各模式行号一致
                self.data[key] = {v: np.array([[np.nan if x is None else x for x in h.get(f"{v}_{m}", miss)]
                                               for m in models], float) for v in VARS}
        except (KeyError, TypeError, ValueError) as e:
            raise SourceError(f"Open-Meteo 数据格式异常（{type(e).__name__}）")
        if not np.isfinite(self.data["home"]["cloud_cover"]).any():
            raise SourceError("Open-Meteo 云量全部为空")

    def idx(self, a, b):
        """与 [a,b] 相交的整点，至少取最近的一个；超出预报范围返回空。"""
        if not self.times or b < self.times[0] or a > self.times[-1]:
            return []
        i = [k for k, t in enumerate(self.times) if a - timedelta(minutes=30) <= t <= b + timedelta(minutes=30)]
        return i

    def series(self, var, i, point="home"):
        x = self.data[point][var]
        return x[:, i] if x.size and len(i) else np.empty((0, len(i)))

    def stat(self, var, a, b, point="home"):
        """(中位数, 模式间极差, 模式数)；无数据为 None"""
        x = self.series(var, self.idx(a, b), point)
        per = [np.nanmean(r) for r in x if np.isfinite(r).any()]
        return (float(np.median(per)), float(max(per) - min(per)), len(per)) if per else None


def open_meteo(points, now, days=7):
    """先用 API；共享 IP 额度用尽等情况下，改读 Open-Meteo 官方的 AWS 开放数据。"""
    try:
        return _om_api(points, now, days)
    except SourceError as e:
        print("Open-Meteo API 不可用，改用 AWS 开放数据：", e)
        try:
            return _om_s3(points, now, days)
        except SourceError as e2:
            raise SourceError(f"{e}；备用源：{e2}")


def _om_api(points, now, days):
    raw = get_json("https://api.open-meteo.com/v1/forecast", params={
        "latitude": ",".join(str(p[0]) for p in points.values()),
        "longitude": ",".join(str(p[1]) for p in points.values()),
        "hourly": ",".join(VARS), "models": ",".join(MODELS), "timezone": "UTC",
        "forecast_days": days, "wind_speed_unit": "ms"})
    return Weather(points, raw, now)


S3 = "https://openmeteo.s3.amazonaws.com/data/"
S3_MODELS = {"ukmo": {"*": "ukmo_global_deterministic_10km"}, "ecmwf": {"*": "ecmwf_ifs025"},
             "gfs": {"*": "ncep_gfs013", "visibility": "ncep_gfs025"}}
S3_SKIP = {("ecmwf", "visibility")}
S3_VARS = ["cloud_cover", "cloud_cover_low", "cloud_cover_mid", "cloud_cover_high", "temperature_2m", "visibility"]


class _HttpFS:
    """omfiles 所需的最小文件系统接口：按字节范围读取，不下载整个文件。"""
    def size(self, path):
        r = requests.head(path, headers=UA, timeout=25)
        if r.status_code != 200:
            raise OSError(f"HTTP {r.status_code}")
        return int(r.headers["Content-Length"])

    def cat_file(self, path, start=None, end=None, **_):
        for i in range(3):
            try:
                r = requests.get(path, headers={**UA, "Range": f"bytes={start}-{end - 1}"}, timeout=25)
                if r.status_code == 206:
                    return r.content
            except requests.RequestException:
                pass
        raise OSError("范围读取失败")


def _om_s3(points, now, days):
    hours = [now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=i) for i in range(-1, days * 24)]
    want = np.array([h.timestamp() for h in hours])
    fs, metas = _HttpFS(), {}

    def meta(m):
        try:
            j = get_json(f"{S3}{m}/static/meta.json")
            init = datetime.fromtimestamp(j["last_run_initialisation_time"], UTC)
            if now - init > timedelta(hours=24):        # 桶里有已停更的模式，必须检查
                return None
            bb = [float(x) for x in re.search(r"BBOX\[([^\]]+)\]", j["crs_wkt"]).group(1).split(",")]
            return j["temporal_resolution_seconds"], j["chunk_time_length"], bb, init
        except (SourceError, KeyError, TypeError, ValueError, AttributeError):
            return None

    def read(job):
        label, var = job
        m = S3_MODELS[label].get(var, S3_MODELS[label]["*"])
        if not metas.get(m):
            return job, None
        dt, n, (la0, lo0, la1, lo1), _ = metas[m]
        pts = points if var in ("cloud_cover_low", "cloud_cover_mid") else {"home": points["home"]}
        ts, vals = [], {k: [] for k in pts}
        for c in range(int(want[0] // dt // n), int(want[-1] // dt // n) + 1):
            try:
                r = omfiles.OmFileReader.from_fsspec(fs, f"{S3}{m}/{var}/chunk_{c}.om")
                ny, nx, nt = r.shape
                got = {k: np.asarray(r[round((la - la0) / (la1 - la0) * (ny - 1)), round((lo - lo0) / (lo1 - lo0) * (nx - 1)), :], float)
                       for k, (la, lo) in pts.items()}
            except Exception:                           # 块不存在或读取失败：该时段留空
                continue
            ts.append((c * n + np.arange(nt)) * dt)
            for k in pts: vals[k].append(got[k])
        if not ts:
            return job, None
        t = np.concatenate(ts)
        out = {}
        for k in pts:
            v = np.concatenate(vals[k]); ok = np.isfinite(v)
            out[k] = np.interp(want, t[ok], v[ok], left=np.nan, right=np.nan) if ok.sum() > 1 else None
        return job, out

    names = {m for d in S3_MODELS.values() for m in d.values()}
    with ThreadPoolExecutor(8) as ex:
        metas.update(zip(names, ex.map(meta, names)))
        res = dict(ex.map(read, [(l, v) for l in S3_MODELS for v in S3_VARS if (l, v) not in S3_SKIP]))
    live = [l for l in S3_MODELS if res.get((l, "cloud_cover")) and res[(l, "cloud_cover")]["home"] is not None]
    if len(live) < 2:
        raise SourceError("AWS 开放数据可用且未过期的模式不足2个")
    raw = []
    for k in points:
        h = {"time": [x.isoformat() for x in hours]}
        for (l, v), o in res.items():
            if o and o.get(k) is not None:
                h[f"{v}_{l}"] = list(o[k])
        raw.append({"hourly": h})
    init = min(metas[S3_MODELS[l]["*"]][3] for l in live)
    return Weather(points, raw, now, list(S3_MODELS),
                   f"Open-Meteo 开放数据（{'/'.join(l.upper() for l in live)}，最早起报 {init:%m-%d %H}时UTC）")


def sunsethue(lat, lon):
    key = os.getenv("SUNSETHUE_API_KEY", "").strip()
    if not key:
        raise SourceError("未配置密钥")
    d = get_json("https://api.sunsethue.com/forecast", params={"latitude": round(lat, 2), "longitude": round(lon, 2)},
                 headers={"x-api-key": key})
    try:
        ev = [dict(type=e["type"], time=parse_utc(e["time"]), quality=float(e["quality"]) * 100)
              for e in d["data"] if e.get("model_data") and e.get("quality") is not None]
        return {"run": parse_utc(d["run"]), "events": ev}
    except (KeyError, TypeError, ValueError) as e:
        raise SourceError(f"Sunsethue 数据格式异常（{type(e).__name__}）")


def _rows(raw):
    """兼容 SWPC 旧格式（首行为表头的二维数组）与 2026 年起的对象数组。"""
    if not isinstance(raw, list) or not raw:
        raise SourceError("NOAA 返回空数据")
    if isinstance(raw[0], list):
        return [dict(zip(raw[0], r)) for r in raw[1:]]
    return raw


def kp_forecast(now):
    raw = _rows(get_json("https://services.swpc.noaa.gov/products/noaa-planetary-k-index-forecast.json"))
    try:
        rows = [(parse_utc(r["time_tag"]), float(r["kp"])) for r in raw if str(r.get("observed")).lower() == "predicted"]
    except (KeyError, TypeError, ValueError) as e:
        raise SourceError(f"NOAA Kp 预报格式异常（{type(e).__name__}）")
    rows = [r for r in rows if r[0] + timedelta(hours=3) > now]
    if not rows:
        raise SourceError("NOAA Kp 预报已过期")
    return rows


def kp_now(now, stale_min):
    raw = _rows(get_json("https://services.swpc.noaa.gov/json/planetary_k_index_1m.json"))
    try:
        r = raw[-1]
        t = parse_utc(r["time_tag"])
        kp = float(r["estimated_kp"] if r.get("estimated_kp") is not None else r["kp_index"])
    except (KeyError, TypeError, ValueError) as e:
        raise SourceError(f"NOAA 实时 Kp 格式异常（{type(e).__name__}）")
    if now - t > timedelta(minutes=stale_min):
        raise SourceError("NOAA 实时 Kp 已过期")
    return kp, t


def aurorawatch(now, stale_min):
    r = http_get("https://aurorawatch-api.lancs.ac.uk/0.2/status/current-status.xml")
    try:
        x = ET.fromstring(r.content)
        status = x.find("site_status").attrib["status_id"]
        upd = parse_utc(x.find("updated/datetime").text)
    except (ET.ParseError, AttributeError, KeyError, ValueError) as e:
        raise SourceError(f"AuroraWatch 格式异常（{type(e).__name__}）")
    if status not in ("green", "yellow", "amber", "red"):
        raise SourceError("AuroraWatch 状态未知")
    if now - upd > timedelta(minutes=stale_min):
        raise SourceError("AuroraWatch 数据已过期")
    return status, upd


def comets(cfg, now):
    """亮度取 COBS 的当前亮度估计，方位取 JPL Horizons。"""
    lim = cfg["comets"]["max_mag"]
    d = get_json("https://cobs.si/api/comet_list.api", params={"cur-mag": math.ceil(lim)})
    objs = d.get("objects") if isinstance(d, dict) else None
    if not isinstance(objs, list):
        raise SourceError("COBS 数据格式异常")
    out = []
    for o in objs:
        try:
            mag = float(o["current_mag"])
        except (KeyError, TypeError, ValueError):
            continue
        if mag <= lim:
            out.append(dict(name=o.get("fullname") or o.get("name"), des=o.get("name") or "", mag=mag))
    L = cfg["location"]
    for c in out:
        try:
            c["eph"] = _horizons(c["des"], L, now)
        except SourceError as e:
            c["eph"], c["err"] = None, str(e)
    return out


def _horizons(des, L, now):
    r = http_get("https://ssd.jpl.nasa.gov/api/horizons.api", params={
        "format": "text", "COMMAND": f"'DES={des};CAP;NOFRAG'", "OBJ_DATA": "NO", "MAKE_EPHEM": "YES",
        "EPHEM_TYPE": "OBSERVER", "CENTER": "'coord@399'", "COORD_TYPE": "GEODETIC",
        "SITE_COORD": f"'{L['lon']},{L['lat']},{L['elev_m'] / 1000}'", "START_TIME": f"'{now:%Y-%m-%d %H:%M}'",
        "STOP_TIME": f"'{now + timedelta(days=5):%Y-%m-%d %H:%M}'", "STEP_SIZE": "'30m'", "QUANTITIES": "'4'",
        "CSV_FORMAT": "YES"}).text
    if "$$SOE" not in r:
        raise SourceError("JPL Horizons 未返回星历")
    out = []
    try:
        for line in r.split("$$SOE")[1].split("$$EOE")[0].strip().splitlines():
            f = [x.strip() for x in line.split(",")]
            nums = [x for x in f[1:] if x.replace(".", "").replace("-", "").isdigit()]
            out.append((datetime.strptime(f[0], "%Y-%b-%d %H:%M").replace(tzinfo=UTC), float(nums[0]), float(nums[1])))
    except (ValueError, IndexError):
        raise SourceError("JPL Horizons 格式异常")
    return out
