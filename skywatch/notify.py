"""推送：ntfy（主）或 Telegram（可选）。密钥只从环境变量读取。"""
import os, time
import requests
from .common import UA

LIMIT = 3600  # ntfy 单条上限 4096 字节，超出会变成附件


def split(blocks, limit=LIMIT):
    out, cur = [], ""
    for b in blocks:
        while len(b.encode()) > limit:          # 单块过长时硬切，不切坏汉字
            head = b.encode()[:limit].decode("utf-8", "ignore")
            if cur:
                out.append(cur); cur = ""
            out.append(head); b = b[len(head):]
        cand = f"{cur}\n\n{b}" if cur else b
        if len(cand.encode()) > limit:
            out.append(cur); cur = b
        else:
            cur = cand
    return out + ([cur] if cur else [])


def _post(url, body, headers=None):
    err = ""
    for i in range(4):
        try:
            r = requests.post(url, json=body, headers={**UA, **(headers or {})}, timeout=25)
            if r.status_code == 200:
                return
            err = f"HTTP {r.status_code}"
            if r.status_code < 500 and r.status_code != 429:
                break
        except requests.RequestException as e:
            err = type(e).__name__              # 不打印异常全文，其中可能含主题名或令牌
        time.sleep(5 * (i + 1))
    raise RuntimeError(f"推送失败：{err}")


def send(title, blocks, priority=3, tags=()):
    parts = split([b for b in blocks if b])
    topic = os.getenv("NTFY_TOPIC", "").strip()
    tok, chat = os.getenv("TELEGRAM_BOT_TOKEN", "").strip(), os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if os.getenv("DRY_RUN") == "1":
        for i, p in enumerate(parts, 1):
            print(f"--- [{title}] {i}/{len(parts)} P{priority}\n{p}\n")
        return
    if not topic and not (tok and chat):
        raise RuntimeError("未配置推送渠道：请设置 Secret NTFY_TOPIC")
    for i, p in enumerate(parts, 1):
        t = title + (f"（{i}/{len(parts)}）" if len(parts) > 1 else "")
        if topic:
            auth = os.getenv("NTFY_TOKEN", "").strip()
            _post(os.getenv("NTFY_SERVER") or "https://ntfy.sh",
                  {"topic": topic, "title": t, "message": p, "priority": priority, "tags": list(tags)},
                  {"Authorization": f"Bearer {auth}"} if auth else None)
        else:
            _post(f"https://api.telegram.org/bot{tok}/sendMessage", {"chat_id": chat, "text": f"{t}\n\n{p}"})
        time.sleep(1)
    print(f"已推送 {len(parts)} 条：{title}")
