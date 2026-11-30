#!/usr/bin/env python3
"""生成 N1 盒子（OpenClash / Mihomo Meta）专用的完整 clash 配置。

与 make_router_config.py 的区别：
- 只读仓库静态清单 tools/static_nodes.json，不拉订阅、不并入住宅池节点；
- 分组口径固定为：🏠 高环境（high，固定 SS）/ 🌐 普通测速（general，CF 中转，url-test）；
- 不含 secret / 代理认证等本地私有字段（这些由 OpenClash 面板 UCI 注入，不下发到公开产物）；
- 头部端口为模板默认值，OpenClash 启动时按面板设置覆盖。

用法: python tools/make_n1_config.py [输出路径]
"""
import json
import os
import sys

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_FILE = os.path.join(SCRIPT_DIR, "static_nodes.json")

# 命中走 🏠 高环境组的域名（DOMAIN-SUFFIX），与线上 N1 现状保持一致
HIGH_ENV_DOMAINS = [
    "openai.com", "chatgpt.com", "oaiusercontent.com", "auth0.openai.com",
    "x.com", "twitter.com", "twimg.com", "t.co", "videodelivery.net",
    "tiktok.com", "tiktokcdn.com", "ttwstatic.com",
    "x.ai", "grok.x.ai",
    "firstrade.com",
    "gemini.google.com", "aisandbox.google.com",
    "cloudflare.com", "cloudflareinsights.com", "cloudflarestream.com", "cloudflarestatus.com",
]

HEAD = """# 由 GitHub Actions 自动生成：N1/OpenClash 专用配置（不含 secret 与认证，由面板注入）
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
sniffer:
  enable: true
  force-dns-mapping: true
  parse-pure-ip: true
  override-destination: false
  sniff:
    HTTP:
      ports: [80, 8080-8880]
    TLS:
      ports: [443, 8443]
    QUIC:
      ports: [443, 8443]
  skip-domain:
    - 'Mijia Cloud'
    - '+.push.apple.com'
proxies:
"""


def render_ss(p):
    return [
        f"  - name: {p['name']}",
        "    type: ss",
        f"    server: {p['server']}",
        f"    port: {p['port']}",
        f"    cipher: {p.get('cipher', 'aes-256-gcm')}",
        f"    password: {p['password']}",
        "    udp: true",
    ]


def render_vless(p):
    sni = p.get("sni") or p.get("host")
    host = p.get("host") or p.get("sni")
    path = p.get("path", "/")
    return [
        f"  - name: {p['name']}",
        "    type: vless",
        f"    server: {p['server']}",
        f"    port: {p['port']}",
        f"    uuid: {p['uuid']}",
        "    udp: true",
        "    tls: true",
        f"    skip-cert-verify: {str(p.get('skip-cert-verify', True)).lower()}",
        f"    servername: {sni}",
        f"    client-fingerprint: {p.get('fp', 'chrome')}",
        "    network: ws",
        "    ws-opts:",
        f"      path: {path}",
        "      headers:",
        f"        Host: {host}",
    ]


def main() -> int:
    dst = sys.argv[1] if len(sys.argv) > 1 else "public/router.n1.yaml"
    data = json.load(open(STATIC_FILE, encoding="utf-8"))
    high = list(data.get("high", []))
    general = list(data.get("general", []))
    if not high and not general:
        print("static_nodes.json 无节点，放弃生成", file=sys.stderr)
        return 1

    high_names = [p["name"] for p in high]
    general_names = [p["name"] for p in general]

    lines = [HEAD.rstrip("\n")]
    for p in high:
        lines.extend(render_ss(p) if p["type"] == "ss" else render_vless(p))
    for p in general:
        lines.extend(render_vless(p))

    lines.append("")
    lines.append("proxy-groups:")
    lines.append("  - name: 🚀 节点选择")
    lines.append("    type: select")
    lines.append("    proxies:")
    if high_names:
        lines.append("      - 🏠 高环境")
    if general_names:
        lines.append("      - 🌐 普通测速")
    lines.append("      - DIRECT")

    if high_names:
        lines.append("  - name: 🏠 高环境")
        lines.append("    type: fallback")
        lines.append("    url: 'https://www.gstatic.com/generate_204'")
        lines.append("    interval: 300")
        lines.append("    proxies:")
        for n in high_names:
            lines.append(f"      - {n}")
        backup_order = ["普通-美国-01","普通-日本-01","普通-新加坡-01","普通-韩国-01","普通-德国-01","普通-加拿大-01","普通-新加坡-02","普通-韩国-02","普通-韩国-03","普通-新加坡-03"]
        for n in backup_order:
            if n in general_names:
                lines.append(f"      - {n}")
        for n in general_names:
            if n not in backup_order:
                lines.append(f"      - {n}")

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
    lines.append("  - GEOSITE,cn,DIRECT")
    lines.append("  - GEOIP,CN,DIRECT")
    if high_names:
        for d in HIGH_ENV_DOMAINS:
            lines.append(f"  - DOMAIN-SUFFIX,{d},🏠 高环境")
    fallback = "🌐 普通测速" if general_names else ("🏠 高环境" if high_names else "DIRECT")
    lines.append(f"  - MATCH,{fallback}")
    lines.append("")

    os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
    with open(dst, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines))
    print(f"router.n1.yaml written: {dst}, high={len(high_names)}, general={len(general_names)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
