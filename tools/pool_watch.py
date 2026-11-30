#!/usr/bin/env python3
"""监控 N1 备用池：连续 N 天挑不出节点就提醒。

状态文件 tools/pool_state.json 记录连续为空天数、最近提醒日期；
同一轮空池最多每 REALERT_DAYS 天提醒一次，避免天天打扰。

提醒渠道（配置了哪个就走哪个，可多选）：
- GitHub Issue（默认，零配置；需要 workflow 的 issues: write 权限）
- Bark:            BARK_URL=https://api.day.app/<key>
- PushPlus(微信):  PUSHPLUS_TOKEN=xxx
- Telegram:        TG_BOT_TOKEN=xxx  TG_CHAT_ID=xxx
- 邮件(SMTP):      SMTP_HOST / SMTP_PORT / SMTP_USER / SMTP_PASS / MAIL_TO [/ MAIL_FROM]

用法: python tools/pool_watch.py
"""
import base64
import datetime
import json
import os
import smtplib
import ssl
import urllib.parse
import urllib.request

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PUBLIC_DIR = os.path.join(SCRIPT_DIR, os.pardir, "public")
POOL_FILE = os.path.join(SCRIPT_DIR, "us_pool.json")
STATE_FILE = os.path.join(SCRIPT_DIR, "pool_state.json")
NODES_TXT = os.path.join(PUBLIC_DIR, "nodes.txt")

ALERT_DAYS = int(os.environ.get("POOL_ALERT_DAYS", "2"))
REALERT_DAYS = int(os.environ.get("POOL_REALERT_DAYS", "7"))
TIMEOUT = 20


def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save_json(path, data):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
        f.write("\n")


def http_post(url, payload, headers=None):
    data = json.dumps(payload).encode()
    h = {"Content-Type": "application/json", "User-Agent": "pool-watch/1.0"}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, data=data, method="POST", headers=h)
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return r.getcode()


def http_get(url, headers=None):
    h = {"User-Agent": "pool-watch/1.0"}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return r.getcode(), r.read()


def pool_countries():
    out, seen = [], set()
    if not os.path.exists(NODES_TXT):
        return []
    for line in open(NODES_TXT, "r", encoding="utf-8", errors="replace"):
        if "#" not in line:
            continue
        name = line.split("#", 1)[1].split("$", 1)[0].strip()
        code = name.split("-")[0] if "-" in name else name
        if code and code not in seen:
            seen.add(code)
            out.append(code)
    return out


def notify_issue(title, body):
    repo = os.environ.get("GITHUB_REPOSITORY")
    token = os.environ.get("GITHUB_TOKEN")
    if not (repo and token):
        return False
    auth = {"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json"}
    base = "https://api.github.com/repos/" + repo
    try:
        _, raw = http_get(base + "/issues?state=open&labels=pool-watch&per_page=5", auth)
        found = json.loads(raw.decode() or "[]")
        if found:
            http_post(base + "/issues/%d/comments" % found[0]["number"], {"body": body}, auth)
            print("notify: GitHub Issue 已追加评论")
        else:
            http_post(base + "/issues", {"title": title, "body": body, "labels": ["pool-watch"]}, auth)
            print("notify: GitHub Issue 已创建")
        return True
    except Exception as e:
        print("notify: GitHub Issue 失败", type(e).__name__, e)
        return False


def notify_bark(title, body):
    base = os.environ.get("BARK_URL", "").rstrip("/")
    if not base:
        return False
    try:
        url = "%s/%s/%s?group=n1" % (base, urllib.parse.quote(title), urllib.parse.quote(body))
        http_get(url)
        print("notify: Bark 已推送")
        return True
    except Exception as e:
        print("notify: Bark 失败", type(e).__name__, e)
        return False


def notify_pushplus(title, body):
    token = os.environ.get("PUSHPLUS_TOKEN")
    if not token:
        return False
    try:
        http_post("https://www.pushplus.plus/send",
                  {"token": token, "title": title, "content": body, "template": "txt"})
        print("notify: PushPlus 已推送")
        return True
    except Exception as e:
        print("notify: PushPlus 失败", type(e).__name__, e)
        return False


def notify_telegram(title, body):
    token = os.environ.get("TG_BOT_TOKEN")
    chat = os.environ.get("TG_CHAT_ID")
    if not (token and chat):
        return False
    try:
        http_post("https://api.telegram.org/bot%s/sendMessage" % token,
                  {"chat_id": chat, "text": title + "\n" + body})
        print("notify: Telegram 已推送")
        return True
    except Exception as e:
        print("notify: Telegram 失败", type(e).__name__, e)
        return False


def notify_smtp(title, body):
    host = os.environ.get("SMTP_HOST")
    user = os.environ.get("SMTP_USER")
    pwd = os.environ.get("SMTP_PASS")
    to = os.environ.get("MAIL_TO")
    if not (host and user and pwd and to):
        return False
    port = int(os.environ.get("SMTP_PORT", "465"))
    sender = os.environ.get("MAIL_FROM") or user
    subj = base64.b64encode(title.encode()).decode()
    msg = ("From: %s\r\nTo: %s\r\nSubject: =?UTF-8?B?%s?=\r\n"
           "MIME-Version: 1.0\r\nContent-Type: text/plain; charset=UTF-8\r\n\r\n%s"
           % (sender, to, subj, body))
    try:
        if port == 465:
            with smtplib.SMTP_SSL(host, port, timeout=TIMEOUT, context=ssl.create_default_context()) as s:
                s.login(user, pwd)
                s.sendmail(sender, [x.strip() for x in to.split(",")], msg.encode())
        else:
            with smtplib.SMTP(host, port, timeout=TIMEOUT) as s:
                s.starttls(context=ssl.create_default_context())
                s.login(user, pwd)
                s.sendmail(sender, [x.strip() for x in to.split(",")], msg.encode())
        print("notify: 邮件已发送")
        return True
    except Exception as e:
        print("notify: 邮件失败", type(e).__name__, e)
        return False


def days_between(a, b):
    if not a:
        return 9999
    try:
        return (datetime.date.fromisoformat(b) - datetime.date.fromisoformat(a)).days
    except Exception:
        return 9999


def main() -> int:
    today = os.environ.get("RUN_DATE") or datetime.date.today().isoformat()
    pool = load_json(POOL_FILE, [])
    state = load_json(STATE_FILE, {})
    streak = int(state.get("empty_streak") or 0)
    last_alert = state.get("last_alert_date")

    streak = 0 if pool else streak + 1

    state["empty_streak"] = streak
    state["pool_size"] = len(pool)
    state["last_check_date"] = today
    if pool:
        state["last_nonempty_date"] = today
    state["last_pool"] = [{"name": p.get("name"), "src": p.get("src_name"),
                           "lat": p.get("latency_ms")} for p in pool[:6]]

    should_alert = streak >= ALERT_DAYS and days_between(last_alert, today) >= REALERT_DAYS
    print("pool=%d streak=%d threshold=%d last_alert=%s alert=%s"
          % (len(pool), streak, ALERT_DAYS, last_alert, should_alert))

    if should_alert:
        regions = "、".join(pool_countries()) or "无"
        title = "N1 备用池已连续 %d 天空着" % streak
        body = (
            "N1（192.168.2.18）的高环境备用池已经连续 %d 天挑不出可用节点（阈值 %d 天）。\n\n"
            "订阅池当前地区：%s\n"
            "最近一次检查：%s\n"
            "影响：美国固定 SS 到期或失效后，高环境只能退到普通 CF 中转节点，"
            "Firstrade 之类对地区敏感的服务可能不可用。\n\n"
            "排查建议：\n"
            "1) 打开仓库 Actions 看 VPN Gate 检测是否正常（success 数量、地区分布）\n"
            "2) 看 public/nodes.txt 里还有没有北美节点；没有就是当天池子本身没有\n"
            "3) 需要时手动在 tools/static_nodes.json 的 high 里补一个固定节点\n"
            "4) 检查 Worker 的节点同步是否成功（edgetunnel upload -> 200）\n"
        ) % (streak, ALERT_DAYS, regions, today)
        results = [
            notify_issue(title, body),
            notify_bark(title, body),
            notify_pushplus(title, body),
            notify_telegram(title, body),
            notify_smtp(title, body),
        ]
        if any(results):
            print("notified via %d channel(s)" % sum(1 for r in results if r))
        else:
            print("::warning::备用池连续为空，但没有任何提醒渠道可用（配置 BARK_URL / PUSHPLUS_TOKEN / TG_* / SMTP_*）")
        state["last_alert_date"] = today

    save_json(STATE_FILE, state)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
