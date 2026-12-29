import json, os, time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
import requests, yaml

ROOT = Path(__file__).resolve().parent.parent
UTC = timezone.utc
UA = {"User-Agent": "oxford-sky-alerts/1.0 (personal, non-commercial)"}


def load_config(path=None):
    return yaml.safe_load(Path(path or ROOT / "config.yaml").read_text("utf-8"))


class SourceError(Exception):
    """数据源不可用或内容过期/异常。消息可直接给用户看，不含密钥。"""


def http_get(url, *, params=None, headers=None, tries=3, timeout=25):
    """GET，5xx/429/网络错误重试；错误信息只含主机名，避免泄露参数或密钥。"""
    host = url.split("/")[2]
    err = "未知错误"
    for i in range(tries):
        try:
            r = requests.get(url, params=params, headers={**UA, **(headers or {})}, timeout=timeout)
            if r.status_code == 200:
                return r
            err = f"HTTP {r.status_code}"
            if r.status_code < 500 and r.status_code != 429:
                break
            if int(r.headers.get("Retry-After") or 0) > 60:   # 当日额度已尽，不必再试
                break
        except (requests.RequestException, ValueError) as e:
            err = type(e).__name__
        if i < tries - 1:
            time.sleep(3 * (i + 1))
    raise SourceError(f"{host} {err}")


def get_json(url, **kw):
    try:
        return http_get(url, **kw).json()
    except ValueError:
        raise SourceError(f"{url.split('/')[2]} 返回的不是 JSON")


def parse_utc(s):
    """解析各种 ISO 时间；无时区的按 UTC。"""
    d = datetime.fromisoformat(str(s).strip().replace("Z", "+00:00").replace("+0000", "+00:00"))
    return d.replace(tzinfo=UTC) if d.tzinfo is None else d.astimezone(UTC)


@dataclass
class Event:
    id: str
    kind: str
    title: str
    start: datetime
    end: datetime
    where: str
    visible: str            # 能看到 / 可能 / 看不到 / 未知
    detail: str             # 可见性说明
    confidence: str         # 高 / 中 / 低 / 趋势参考
    why: str
    sources: list
    score: float
    rare: bool = False
    exact: bool = False     # 时间可精确计算
    note: str = ""
    short: str = ""         # 推送用：云量或评分
    tip: str = ""           # 推送用：方位与要点
    extra: dict = field(default_factory=dict)


WD = "一二三四五六日"


class Clock:
    def __init__(self, cfg):
        self.tz = ZoneInfo(cfg["location"]["timezone"])

    def local(self, d):
        return d.astimezone(self.tz)

    def day(self, d):
        d = self.local(d)
        return f"{d.month}月{d.day}日(周{WD[d.weekday()]})"

    def hm(self, d):
        # 四舍五入到分钟
        return self.local(d + timedelta(seconds=30)).strftime("%H:%M")

    def span(self, a, b):
        if b - a < timedelta(minutes=2):
            return f"{self.day(a)} {self.hm(a)}"
        la, lb = self.local(a), self.local(b)
        nxt = "次日" if lb.date() > la.date() else ""
        return f"{self.day(a)} {self.hm(a)}–{nxt}{self.hm(b)}"


def compass(az):
    return "北 东北 东 东南 南 西南 西 西北".split()[int((az % 360 + 22.5) // 45) % 8]


# ---------- 状态 ----------
def load_state(name):
    p = ROOT / "state" / f"{name}.json"
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text("utf-8"))
    except ValueError:
        print(f"警告：{p.name} 损坏，按空状态处理")
        return {}


def save_state(name, st):
    p = ROOT / "state" / f"{name}.json"
    p.parent.mkdir(exist_ok=True)
    new = json.dumps(st, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
    tmp = p.with_suffix(".tmp")
    tmp.write_text(new, "utf-8")
    os.replace(tmp, p)
