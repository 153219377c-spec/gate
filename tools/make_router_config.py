#!/usr/bin/env python3
"""把订阅(vless 链接，可 base64) + 仓库静态清单合并成一份轻量 clash/mihomo 配置。

分组口径：
- 🏠 高环境：订阅住宅节点 + 仓库内置的固定低风险节点（券商/ChatGPT 等）。
- 🌐 普通测速：CF 中转等一般节点，url-test 自动挑最快，给 YouTube 等低要求流量。
- 国内直连由防火墙层 china_ip_route 处理，本配置不写 GEOIP/GEOSITE，省内存。

静态清单：tools/static_nodes.json，结构 {"high": [...], "general": [...]}。
"""
import base64
import json
import os
import sys
from urllib.parse import parse_qs, unquote, urlsplit

# 高环境服务域名（DOMAIN-SUFFIX），命中走 🏠 高环境组
HIGH_ENV_DOMAINS = [
    "openai.com", "chatgpt.com", "oaiusercontent.com", "auth0.openai.com",
    "x.com", "twitter.com", "twimg.com", "t.co", "videodelivery.net",
    "tiktok.com", "tiktokcdn.com", "ttwstatic.com",
    "x.ai", "grok.x.ai",
    "firstrade.com",
    "gemini.google.com", "aisandbox.google.com",
]

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_FILE = os.path.join(SCRIPT_DIR, "static_nodes.json")


def b64decode_text(raw: str) -> str:
    raw = raw.strip()
    if "://" in raw:
        return raw
    pad = raw + "=" * (-len(raw) % 4)
    try:
        return base64.b64decode(pad).decode("utf-8", "replace")
    except Exception:
        return raw


def parse_vless(uri: str, group: str = "high"):
    u = urlsplit(uri.strip())
    if u.scheme != "vless":
        return None
    q = parse_qs(u.query)
    name = unquote(u.fragment) if u.fragment else f"{u.hostname}:{u.port}"
    item = {
        "name": name,
        "group": group,
        "type": "vless",
        "server": u.hostname,
        "port": int(u.port or 443),
        "uuid": unquote(u.username or ""),
        "udp": True,
        "tls": True,
        "skip-cert-verify": False,
        "client-fingerprint": q.get("fp", ["chrome"])[0],
        "network": q.get("type", ["ws"])[0],
        "servername": q.get("sni", q.get("peer", [u.hostname]))[0],
    }
    if item["network"] == "ws":
        item["ws-opts"] = {
            "path": q.get("path", ["/"])[0],
            "headers": {"Host": q.get("host", [item["servername"]])[0]},
        }
    return item


def load_static():
    """读取仓库内置静态节点清单，返回 (high, general) 两组列表。"""
    if not os.path.exists(STATIC_FILE):
        return [], []
    try:
        data = json.load(open(STATIC_FILE, encoding="utf-8"))
    except Exception as e:
        print(f"static_nodes.json 解析失败: {e}", file=sys.stderr)
        return [], []
    high = list(data.get("high", []))
    general = list(data.get("general", []))
    for p in high:
        p["group"] = "high"
    for p in general:
        p["group"] = "general"
    return high, general


def dedup(proxies):
    seen = set()
    out = []
    for p in proxies:
        key = (p["type"], p["server"], p["port"])
        if key in seen:
            continue
        seen.add(key)
        out.append(p)
    return out


def render_proxy(p):
    lines = [f"  - name: {p['name']}"]
    if p["type"] == "ss":
        lines.append("    type: ss")
        lines.append(f"    server: {p['server']}")
        lines.append(f"    port: {p['port']}")
        lines.append(f"    cipher: {p.get('cipher', 'aes-256-gcm')}")
        lines.append(f"    password: {p['password']}")
        lines.append("    udp: true")
    else:
        lines.append("    type: vless")
        lines.append(f"    server: {p['server']}")
        lines.append(f"    port: {p['port']}")
        lines.append(f"    uuid: {p['uuid']}")
        lines.append("    udp: true")
        lines.append("    tls: true")
        lines.append(f"    skip-cert-verify: {str(p.get('skip-cert-verify', False)).lower()}")
        lines.append(f"    servername: {p.get('servername') or p.get('sni')}")
        lines.append(f"    client-fingerprint: {p.get('client-fingerprint') or p.get('fp', 'chrome')}")
        lines.append(f"    network: {p.get('network', 'ws')}")
        ws = p.get("ws-opts") or {"path": p.get("path", "/"),
                                  "headers": {"Host": p.get("host") or p.get("sni")}}
        lines.append("    ws-opts:")
        lines.append(f"      path: {ws['path']}")
        lines.append("      headers:")
        lines.append(f"        Host: {ws['headers']['Host']}")
    return lines


HEAD = """# 由 GitHub Actions 自动生成：轻量配置（无 geosite，省内存）
mixed-port: 7890
redir-port: 7892
tproxy-port: 7893
allow-lan: true
bind-address: '*'
mode: rule
log-level: warning
ipv6: false
external-controller: :9999
external-ui: ui
unified-delay: true
tcp-concurrent: true
find-process-mode: 'off'
profile:
  store-selected: true
  store-fake-ip: true
dns:
  enable: true
  ipv6: false
  listen: 0.0.0.0:1053
  enhanced-mode: redir-host
  proxy-server-nameserver:
    - 223.5.5.5
    - 119.29.29.29
  nameserver:
    - 223.5.5.5
    - 119.29.29.29
  fallback:
    - 1.1.1.1
    - 8.8.8.8
proxies:
"""


def main() -> int:
    src = sys.argv[1] if len(sys.argv) > 1 else "public/nodes.txt"
    dst = sys.argv[2] if len(sys.argv) > 2 else "public/router.yaml"

    # 订阅 vless（住宅池）；订阅不可用时不报错，交由静态清单兜底
    subs = []
    if os.path.exists(src):
        text = b64decode_text(open(src, "r", encoding="utf-8").read())
        subs = [p for p in (parse_vless(line, "high") for line in text.splitlines()) if p]

    static_high, static_general = load_static()
    proxies = dedup(subs + static_high + static_general)
    if not proxies:
        print("no nodes parsed, skip", file=sys.stderr)
        return 1

    high_names = [p["name"] for p in proxies if p["group"] == "high"]
    general_names = [p["name"] for p in proxies if p["group"] == "general"]

    lines = [HEAD.rstrip("\n")]
    for p in proxies:
        lines.extend(render_proxy(p))

    lines.append("")
    lines.append("proxy-groups:")
    # 节点选择
    lines.append("  - name: 🚀 节点选择")
    lines.append("    type: select")
    lines.append("    proxies:")
    if high_names:
        lines.append("      - 🏠 高环境")
    if general_names:
        lines.append("      - 🌐 普通测速")
    lines.append("      - DIRECT")
    # 高环境
    if high_names:
        lines.append("  - name: 🏠 高环境")
        lines.append("    type: select")
        lines.append("    proxies:")
        for n in high_names:
            lines.append(f"      - {n}")
    # 普通测速
    if general_names:
        lines.append("  - name: 🌐 普通测速")
        lines.append("    type: url-test")
        lines.append("    url: 'https://cp.cloudflare.com/generate_204'")
        lines.append("    interval: 900")
        lines.append("    lazy: true")
        lines.append("    proxies:")
        for n in general_names:
            lines.append(f"      - {n}")

    lines.append("")
    lines.append("rules:")
    # 国内站点/IP 直连，不进代理
    lines.append("  - GEOSITE,cn,DIRECT")
    lines.append("  - GEOIP,CN,DIRECT")
    fallback = "🌐 普通测速" if general_names else ("🏠 高环境" if high_names else "DIRECT")
    if high_names:
        for d in HIGH_ENV_DOMAINS:
            lines.append(f"  - DOMAIN-SUFFIX,{d},🏠 高环境")
    lines.append(f"  - MATCH,{fallback}")
    lines.append("")

    os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
    with open(dst, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    print(f"router.yaml written: {dst}, proxies={len(proxies)} "
          f"(high={len(high_names)}, general={len(general_names)})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
