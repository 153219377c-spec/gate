#!/usr/bin/env python3
"""监控 N1 备用池：连续 N 天挑不出节点就提醒。

状态文件 tools/pool_state.json 记录连续为空天数、最近提醒日期；
同一轮空池最多每 REALERT_DAYS 天提醒一次，避免天天打扰。

提醒渠道（配置了哪个就走哪个，可多选）：
- GitHub Issue（默认，零配置；需要 workflow 的 issues: write 权限）
- Bark:            BARK_URL=https://api.day.app/<key>
- Server酱(微信):  SERVERCHAN_KEY=SCTxxxx（不需要实名，免费每天5条）
- PushPlus(微信):  PUSHPLUS_TOKEN=xxx（注意：未实名账号发不出去，返回 905）
- Telegram:        TG_BOT_TOKEN=xxx  TG_CHAT_ID=xxx
- 邮件(SMTP):      SMTP_HOST / SMTP_PORT / SMTP_USER / SMTP_PASS / MAIL_TO [/ MAIL_FROM]

用法:
  python tools/pool_watch.py          # 正常巡检（每天由 workflow 调用）
  python tools/pool_watch.py --test   # 只发一条测试消息，不改状态文件
"""
import base64
import datetime
import json
import os
import smtplib
import ssl
import sys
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


def http_post_json(url, payload, headers=None):
    """POST JSON 并返回 (HTTP 状态码, 响应体)。"""
    data = json.dumps(payload).encode()
    h = {"Content-Type": "application/json", "User-Agent": "pool-watch/1.0"}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, data=data, method="POST", headers=h)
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
        code, raw = http_get(url)
        try:
            j = json.loads(raw.decode() or "{}")
        except Exception:
            j = {}
        if code == 200 and str(j.get("code", 200)) in ("200", "None"):
            print("notify: Bark 已推送")
            return True
        print("notify: Bark 返回错误", code, j.get("code"), j.get("message"))
        return False
    except Exception as e:
        print("notify: Bark 失败", type(e).__name__, e)
        return False


def notify_pushplus(title, body):
    token = os.environ.get("PUSHPLUS_TOKEN")
    if not token:
        return False
    try:
        code, raw = http_post_json("https://www.pushplus.plus/send",
                                   {"token": token, "title": title,
                                    "content": body, "template": "txt"})
        try:
            j = json.loads(raw.decode() or "{}")
        except Exception:
            j = {}
        if code == 200 and str(j.get("code", 200)) == "200":
            print("notify: PushPlus 已推送")
            return True
        print("notify: PushPlus 返回错误", code, j.get("code"), j.get("msg"))
        return False
    except Exception as e:
        print("notify: PushPlus 失败", type(e).__name__, e)
        return False


def notify_serverchan(title, body):
    key = os.environ.get("SERVERCHAN_KEY") or os.environ.get("SCT_KEY")
    if not key:
        return False
    try:
        data = urllib.parse.urlencode({"title": title, "desp": body}).encode()
        req = urllib.request.Request(
            "https://sctapi.ftqq.com/%s.send" % key, data=data, method="POST",
            headers={"Content-Type": "application/x-www-form-urlencoded",
                     "User-Agent": "pool-watch/1.0"})
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            code, raw = r.getcode(), r.read()
        try:
            j = json.loads(raw.decode() or "{}")
        except Exception:
            j = {}
        if code == 200 and str(j.get("code")) == "0":
            print("notify: Server酱 已推送")
            return True
        print("notify: Server酱 返回错误", code, j.get("code"), j.get("message"))
        return False
    except Exception as e:
        print("notify: Server酱 失败", type(e).__name__, e)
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


CHANNELS = {
    "issue": notify_issue,
    "bark": notify_bark,
    "serverchan": notify_serverchan,
    "pushplus": notify_pushplus,
    "telegram": notify_telegram,
    "smtp": notify_smtp,
}


def notify_all(title, body, channels=None):
    """依次尝试各渠道，返回 {渠道: 是否成功}。channels 为空表示全部。"""
    names = list(CHANNELS) if not channels else [c for c in channels if c in CHANNELS]
    results = {}
    for name in names:
        try:
            results[name] = bool(CHANNELS[name](title, body))
        except Exception as e:
            print("notify: %s 异常" % name, type(e).__name__, e)
            results[name] = False
    return results


def test_mode() -> int:
    """只发测试消息，不读写 pool_state.json。渠道用 POOL_TEST_CHANNEL 指定。"""
    sel = (os.environ.get("POOL_TEST_CHANNEL") or "serverchan").strip().lower()
    if sel in ("", "auto"):
        sel = "all"
    channels = list(CHANNELS) if sel == "all" else [x.strip() for x in sel.split(",") if x.strip()]
    unknown = [c for c in channels if c not in CHANNELS]
    if unknown:
        print("::error::未知渠道 %s，可选：%s 或 all" % (",".join(unknown), ",".join(CHANNELS)))
        return 2

    title = "N1 备用池 · 测试推送"
    body = (
        "这是一条来自 GitHub Actions 的测试消息。\n\n"
        "收到就说明该提醒渠道已接通；以后备用池连续 2 天挑不出节点，会用同样的方式提醒你。\n"
        "时间(UTC)：%s\n"
        "仓库：%s"
    ) % (datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
         os.environ.get("GITHUB_REPOSITORY", "local"))

    results = notify_all(title, body, channels)
    for name, ok in results.items():
        print("test: %-8s %s" % (name, "OK" if ok else "FAILED"))
    ok_names = [k for k, v in results.items() if v]
    if ok_names:
        print("test: %d/%d 渠道成功：%s" % (len(ok_names), len(results), ",".join(ok_names)))
        return 0
    print("::error::所有测试渠道都失败，请检查对应的 Secret 是否配置正确")
    return 1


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
        results = notify_all(title, body)
        ok_names = [k for k, v in results.items() if v]
        if ok_names:
            print("notified via %d channel(s): %s" % (len(ok_names), ",".join(ok_names)))
        else:
            print("::warning::备用池连续为空，但没有任何提醒渠道可用（配置 SERVERCHAN_KEY / BARK_URL / PUSHPLUS_TOKEN / TG_* / SMTP_*）")
        state["last_alert_date"] = today

    save_json(STATE_FILE, state)
    return 0


if __name__ == "__main__":
    if "--test" in sys.argv[1:]:
        raise SystemExit(test_mode())
    raise SystemExit(main())
