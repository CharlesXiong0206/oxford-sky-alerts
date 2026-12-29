"""可精确计算的天象（Skyfield + JPL DE421，全部本地计算）。"""
import warnings
from datetime import timedelta
from functools import lru_cache
from itertools import combinations
import numpy as np
from skyfield import almanac, eclipselib
from skyfield.api import Loader, Star, wgs84
from skyfield.framelib import ecliptic_J2000_frame
from skyfield_data import get_skyfield_data_path
from .common import UTC, compass

SRC = "本地计算（Skyfield/JPL DE421）"
PLANETS = {"mercury": "水星", "venus": "金星", "mars": "火星",
           "jupiter barycenter": "木星", "saturn barycenter": "土星"}
R_SUN, R_MOON = 695700.0, 1737.4


@lru_cache(1)
def _load():
    warnings.filterwarnings("ignore", module="skyfield_data")   # 地球自转表过期，影响远小于1分钟
    ld = Loader(get_skyfield_data_path(), verbose=False)
    return ld.timescale(builtin=True), ld("de421.bsp")


class Sky:
    def __init__(self, cfg):
        L = cfg["location"]
        self.cfg = cfg
        self.ts, self.eph = _load()
        self.geo = wgs84.latlon(L["lat"], L["lon"], elevation_m=L["elev_m"])
        self.obs = self.eph["earth"] + self.geo

    def t(self, d):
        return self.ts.from_datetime(d) if not isinstance(d, (list, np.ndarray)) else self.ts.from_datetimes(list(d))

    def grid(self, a, b, minutes):
        n = int((b - a) / timedelta(minutes=minutes)) + 1
        return [a + timedelta(minutes=minutes * i) for i in range(max(n, 1))]

    def body(self, name):
        return self.eph[name]

    def altaz(self, target, times):
        al, az, dist = self.obs.at(self.t(times)).observe(target).apparent().altaz()
        return al.degrees, az.degrees, dist.km

    def sun_alt(self, times):
        return self.altaz(self.eph["sun"], times)[0]

    def moon(self, times):
        """(高度角, 照亮比例)"""
        al, _, _ = self.altaz(self.eph["moon"], times)
        return al, almanac.fraction_illuminated(self.eph, "moon", self.t(times))

    def sunrise_sunset(self, a, b):
        ts, ev = almanac.find_discrete(self.t(a), self.t(b), almanac.sunrise_sunset(self.eph, self.geo))
        out = []
        for t, e in zip(ts, ev):
            d = t.utc_datetime()
            out.append(("sunrise" if e else "sunset", d, float(self.altaz(self.eph["sun"], d)[1])))
        return out

    # ---------- 流星雨 ----------
    def sun_longitude(self, times):
        _, lon, _ = self.eph["earth"].at(self.t(times)).observe(self.eph["sun"]).apparent().frame_latlon(ecliptic_J2000_frame)
        return lon.degrees

    def showers(self, a, b):
        """返回峰值前后一夜半内、以牛津实际可见率最高时段为准的流星雨。"""
        out, m = [], self.cfg["meteors"]
        times = self.grid(a - timedelta(days=2), b + timedelta(days=2), 60)
        lon = self.sun_longitude(times)
        for s in self.cfg["showers"]:
            if s["zhr"] < m["min_zhr"]:
                continue
            d = (lon - s["peak"] + 180) % 360 - 180
            hit = [i for i in range(len(d) - 1) if d[i] <= 0 < d[i + 1] and d[i + 1] - d[i] < 1]
            for i in hit:
                peak = times[i] + timedelta(hours=float(-d[i] / (d[i + 1] - d[i])))
                g = self.grid(peak - timedelta(hours=36), peak + timedelta(hours=36), 15)
                sun = self.sun_alt(g)
                alt, az, _ = self.altaz(Star(ra_hours=s["ra"] / 15, dec_degrees=s["dec"]), g)
                mal, ill = self.moon(g)
                dl = np.array([abs((x - peak).total_seconds()) / 86400 * 0.9856 for x in g])
                lm = m["limiting_mag"] - np.where(mal > 0, 1.5 * ill, 0)
                rate = s["zhr"] * 10 ** (-s["b"] * dl) * np.sin(np.radians(np.clip(alt, 0, 90))) * s["r"] ** (lm - 6.5)
                rate = np.where(sun < -12, rate, 0)
                k = int(rate.argmax())
                if rate[k] <= 0:
                    continue
                lo = hi = k
                while lo > 0 and rate[lo - 1] >= 0.6 * rate[k]: lo -= 1
                while hi < len(g) - 1 and rate[hi + 1] >= 0.6 * rate[k]: hi += 1
                out.append(dict(s, peak_time=peak, start=g[lo], end=g[hi], best=g[k], rate=float(rate[k]),
                                alt=float(alt[k]), az=float(az[k]), moon_alt=float(mal[k]), illum=float(ill[k])))
        return [x for x in out if x["end"] > a and x["start"] < b]

    # ---------- 日月食 ----------
    def lunar_eclipses(self, a, b):
        out = []
        ts, kinds, det = eclipselib.lunar_eclipses(self.t(a - timedelta(hours=6)), self.t(b), self.eph)
        for i, t in enumerate(ts):
            mid = t.utc_datetime()
            g = self.grid(mid - timedelta(hours=4), mid + timedelta(hours=4), 1)
            e = self.eph["earth"].at(self.t(g))
            sep = np.radians(180 - e.observe(self.eph["sun"]).apparent().separation_from(
                e.observe(self.eph["moon"]).apparent()).degrees)
            k = int(kinds[i])
            shadow = det["penumbra_radius_radians" if k == 0 else "umbra_radius_radians"][i]
            inside = np.where(sep < shadow + det["moon_radius_radians"][i])[0]
            if not len(inside):
                continue
            al, az, _ = self.altaz(self.eph["moon"], g)
            up = [j for j in inside if al[j] > 0]
            out.append(dict(kind=["半影月食", "月偏食", "月全食"][k], k=k, mid=mid, c1=g[inside[0]], c4=g[inside[-1]],
                            visible=bool(up), start=g[up[0]] if up else g[inside[0]], end=g[up[-1]] if up else g[inside[-1]],
                            az=float(az[up[len(up) // 2]]) if up else 0.0, alt=float(max(al[j] for j in up)) if up else 0.0,
                            mid_alt=float(self.altaz(self.eph["moon"], mid)[0])))
        return [x for x in out if x["c4"] > a]

    def solar_eclipses(self, a, b):
        out = []
        ts, ph = almanac.find_discrete(self.t(a - timedelta(hours=8)), self.t(b), almanac.moon_phases(self.eph))
        for t, p in zip(ts, ph):
            if p != 0:
                continue
            nm = t.utc_datetime()
            g = self.grid(nm - timedelta(hours=5), nm + timedelta(hours=5), 1)
            o = self.obs.at(self.t(g))
            s, m = o.observe(self.eph["sun"]).apparent(), o.observe(self.eph["moon"]).apparent()
            sep = np.radians(s.separation_from(m).degrees)
            rs, rm = np.arcsin(R_SUN / s.distance().km), np.arcsin(R_MOON / m.distance().km)
            alt, az, _ = self.altaz(self.eph["sun"], g)
            hit = np.where((sep < rs + rm) & (alt > 0))[0]
            if not len(hit):
                continue
            mag = (rs + rm - sep) / (2 * rs)
            k = hit[int(mag[hit].argmax())]
            out.append(dict(start=g[hit[0]], end=g[hit[-1]], best=g[k], mag=float(mag[k]),
                            obsc=_obscuration(sep[k], rs[k], rm[k]), alt=float(alt[k]), az=float(az[k])))
        return [x for x in out if x["end"] > a]

    # ---------- 满月/行星 ----------
    def supermoons(self, a, b):
        ts, ph = almanac.find_discrete(self.t(a), self.t(b), almanac.moon_phases(self.eph))
        out = []
        for t, p in zip(ts, ph):
            km = self.eph["earth"].at(t).observe(self.eph["moon"]).apparent().distance().km
            if p == 2 and km <= self.cfg["supermoon_km"]:
                d = t.utc_datetime()
                # 取离满月最近的一次月出
                r, _ = almanac.find_risings(self.obs, self.eph["moon"], self.t(d - timedelta(hours=26)), self.t(d + timedelta(hours=26)))
                rise = min((x.utc_datetime() for x in r), key=lambda x: abs(x - d))
                out.append(dict(full=d, km=float(km), rise=rise, az=float(self.altaz(self.eph["moon"], rise)[1])))
        return [x for x in out if x["rise"] + timedelta(hours=1) > a]

    def conjunctions(self, a, b):
        """夜间可见时，两天体视距的极小值。窗口向两侧扩展，边界极小值不算，保证 id 稳定。"""
        P = self.cfg["planets"]
        g = np.array(self.grid(a - timedelta(days=5), b + timedelta(days=5), 20))
        g = g[self.sun_alt(g) < -6]
        o = self.obs.at(self.t(g))
        names = {**PLANETS, "moon": "月亮"}
        app = {n: o.observe(self.eph[n]).apparent() for n in names}
        aa = {n: [x.degrees for x in v.altaz()[:2]] for n, v in app.items()}
        night = np.array([(x - timedelta(hours=12)).toordinal() for x in g])
        out = []
        for p, q in combinations(names, 2):
            lim = P["moon_planet_deg"] if q == "moon" else P["planet_pair_deg"]
            sep = app[p].separation_from(app[q]).degrees
            ok = (aa[p][0] > P["min_alt"]) & (aa[q][0] > P["min_alt"])
            best = {}
            for i in np.where(ok)[0]:
                n = night[i]
                if n not in best or sep[i] < sep[best[n]]:
                    best[n] = i
            ns = sorted(best)
            for j, n in enumerate(ns):
                i = best[n]
                prev = sep[best[ns[j - 1]]] if j and ns[j - 1] == n - 1 else 999
                nxt = sep[best[ns[j + 1]]] if j + 1 < len(ns) and ns[j + 1] == n + 1 else 999
                if sep[i] > lim or prev < sep[i] or nxt <= sep[i]:
                    continue
                if n in (night[0], night[-1]):
                    continue
                w = [x for x in np.where(ok & (night == n))[0]]
                out.append(dict(p=names[p], q=names[q], key=f"{p.split()[0]}-{q.split()[0]}", sep=float(sep[i]),
                                start=g[w[0]], end=g[w[-1]], best=g[i], alt=float(aa[p][0][i]), az=float(aa[p][1][i])))
        return [x for x in out if x["end"] > a and x["start"] < b]

    def planet_highlights(self, a, b):
        """外行星冲日；水星/金星大距。"""
        out = []
        for n in ("mars", "jupiter barycenter", "saturn barycenter"):
            ts, ev = almanac.find_discrete(self.t(a), self.t(b), almanac.oppositions_conjunctions(self.eph, self.eph[n]))
            out += [dict(type="opp", key=n.split()[0], name=PLANETS[n], time=t.utc_datetime()) for t, e in zip(ts, ev) if e == 1]
        g = self.grid(a - timedelta(days=5), b + timedelta(days=5), 360)
        e = self.eph["earth"].at(self.t(g))
        s = e.observe(self.eph["sun"]).apparent()
        for n in ("mercury", "venus"):
            v = e.observe(self.eph[n]).apparent()
            el = v.separation_from(s).degrees
            for i in range(1, len(g) - 1):
                if el[i] > 15 and el[i - 1] < el[i] >= el[i + 1] and a < g[i] < b:
                    _, l1, _ = v.frame_latlon(ecliptic_J2000_frame)
                    _, l2, _ = s.frame_latlon(ecliptic_J2000_frame)
                    east = (l1.degrees[i] - l2.degrees[i]) % 360 < 180
                    base = g[i].replace(hour=12, minute=0, second=0, microsecond=0) + timedelta(hours=0 if east else -12)
                    h = self.grid(base, base + timedelta(hours=12), 5)
                    sa = self.sun_alt(h)
                    al, az, _ = self.altaz(self.eph[n], h)
                    w = [j for j in range(len(h)) if sa[j] < -6 and al[j] > 3]
                    if w:
                        k = max(w, key=lambda j: al[j])
                        out.append(dict(type="elong", key=n, name=PLANETS[n], time=g[i], deg=float(el[i]), east=east,
                                        start=h[w[0]], end=h[w[-1]], alt=float(al[k]), az=float(az[k])))
        return out


def _obscuration(d, rs, rm):
    if d >= rs + rm: return 0.0
    if d <= abs(rs - rm): return float(min(1, (rm / rs) ** 2))
    a1 = np.arccos((d * d + rs * rs - rm * rm) / (2 * d * rs))
    a2 = np.arccos((d * d + rm * rm - rs * rs) / (2 * d * rm))
    area = rs * rs * (a1 - np.sin(2 * a1) / 2) + rm * rm * (a2 - np.sin(2 * a2) / 2)
    return float(area / (np.pi * rs * rs))
