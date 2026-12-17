#!/usr/bin/env python3
"""生成 N1 盒子（OpenClash / Mihomo Meta）专用的完整 clash 配置。

与 make_router_config.py 的区别：
- 只读仓库静态清单 tools/static_nodes.json，不拉订阅、不并入住宅池节点；
- 分组口径：🇺🇸 券商 / 🏠 高环境 均为 fallback（自建 SS 优先，HY2 兜底，再退备用池/CF 节点）；🌐 普通测速（general，CF 中转，url-test）；
- 不含 secret / 代理认证等本地私有字段（这些由 OpenClash 面板 UCI 注入，不下发到公开产物）；
- 头部端口为模板默认值，OpenClash 启动时按面板设置覆盖。

用法: python tools/make_n1_config.py [输出路径]
"""
import json
import os
import sys

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_FILE = os.path.join(SCRIPT_DIR, "static_nodes.json")
# 每日挑选的北美备用池（pick_us_nodes.py 产出，可能为空）
POOL_FILE = os.path.join(SCRIPT_DIR, "us_pool.json")

# 命中走 🏠 高环境组的域名（DOMAIN-SUFFIX），与线上 N1 现状保持一致
HIGH_ENV_DOMAINS = [
    # OpenAI
    "openai.com", "chatgpt.com", "chat.com", "oaiusercontent.com", "auth0.openai.com", "sora.com",
    # Anthropic
    "anthropic.com", "claude.ai", "claudeusercontent.com",
    # Google AI
    "gemini.google.com", "aistudio.google.com", "aisandbox.google.com",
    "generativelanguage.googleapis.com", "bard.google.com", "makersuite.google.com",
    # Microsoft Copilot
    "copilot.microsoft.com", "copilot.cloud.microsoft",
    # 其他 AI / 工具
    "perplexity.ai", "poe.com", "midjourney.com", "character.ai", "meta.ai",
    "x.ai", "grok.com", "grok.x.ai",
    "elevenlabs.io", "suno.com", "runwayml.com", "replicate.com", "together.ai",
    "groq.com", "openrouter.ai", "huggingface.co", "mistral.ai",
    "cursor.com", "cursor.sh", "codeium.com", "windsurf.com", "v0.dev",
    # 社交 / 视频
    "x.com", "twitter.com", "twimg.com", "t.co", "videodelivery.net",
    "tiktok.com", "tiktokcdn.com", "ttwstatic.com",
    # 券商 / CDN
    "firstrade.com",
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


def render_hy2(p):
    out = [
        f"  - name: {p['name']}",
        "    type: hysteria2",
        f"    server: {p['server']}",
        f"    port: {p['port']}",
        f"    password: {p['password']}",
        f"    sni: {p.get('sni', '')}",
        "    skip-cert-verify: true",
    ]
    if p.get("up"):
        out.append(f'    up: "{p["up"]}"')
    if p.get("down"):
        out.append(f'    down: "{p["down"]}"')
    if p.get("dialer-proxy"):
        out.append(f"    dialer-proxy: {p['dialer-proxy']}")
    return out


def load_pool():
    """读取每日自动挑选的北美备用池，失败时返回空列表（不阻塞主配置）。"""
    if not os.path.exists(POOL_FILE):
        return []
    try:
        data = json.load(open(POOL_FILE, encoding="utf-8"))
    except Exception as e:
        print(f"us_pool.json 解析失败: {e}", file=sys.stderr)
        return []
    if not isinstance(data, list):
        return []
    out = []
    for p in data:
        if not isinstance(p, dict) or not p.get("server") or not p.get("uuid"):
            continue
        out.append(p)
    return out


def main() -> int:
    dst = sys.argv[1] if len(sys.argv) > 1 else "public/router.n1.yaml"
    data = json.load(open(STATIC_FILE, encoding="utf-8"))
    fast = list(data.get("fast", []))
    high = list(data.get("high", []))
    general = list(data.get("general", []))
    broker_extra = list(data.get("broker", []))
    broker_refs = list(data.get("broker_refs", []))
    if not fast and not high and not general and not broker_extra:
        print("static_nodes.json 无节点，放弃生成", file=sys.stderr)
        return 1

    fast_names = [p["name"] for p in fast]
    high_names = [p["name"] for p in high]
    general_names = [p["name"] for p in general]
    broker_extra_names = [p["name"] for p in broker_extra]

    pool = load_pool()
    used = {(p.get("server"), int(p.get("port", 443)), (p.get("ws-opts") or {}).get("path") or p.get("path")) for p in fast + high + general + broker_extra}
    pool_nodes = []
    for p in pool:
        key = (p.get("server"), int(p.get("port", 443)), p.get("path"))
        if key in used or p["name"] in high_names or p["name"] in general_names or p["name"] in broker_extra_names:
            continue
        used.add(key)
        pool_nodes.append(p)
    pool_names = [p["name"] for p in pool_nodes]
    known_names = set(general_names) | set(high_names) | set(fast_names) | set(broker_extra_names) | set(pool_names)
    broker_ref_names = []
    for n in broker_refs:
        if n in known_names and n not in broker_ref_names:
            broker_ref_names.append(n)

    lines = [HEAD.rstrip("\n")]
    for p in broker_extra:
        if p.get("type") == "ss":
            lines.extend(render_ss(p))
        elif p.get("type") == "hysteria2":
            lines.extend(render_hy2(p))
        else:
            lines.extend(render_vless(p))
    for p in fast:
        lines.extend(render_hy2(p))
    for p in high:
        lines.extend(render_ss(p) if p["type"] == "ss" else render_vless(p))
    for p in general:
        lines.extend(render_vless(p))
    for p in pool_nodes:
        lines.extend(render_vless(p))

    lines.append("")
    lines.append("proxy-groups:")
    lines.append("  - name: 🚀 节点选择")
    lines.append("    type: select")
    lines.append("    proxies:")
    high_group = bool(fast_names or general_names or pool_names)
    broker_names = high_names
    if high_group:
        lines.append("      - 🏠 高环境")
    if broker_names or broker_extra_names or broker_ref_names:
        lines.append("      - 🇺🇸 券商")
    if general_names:
        lines.append("      - 🌐 普通测速")
    lines.append("      - DIRECT")

    if broker_names or broker_extra_names or broker_ref_names:
        lines.append("  - name: 🇺🇸 券商")
        lines.append("    type: fallback")
        lines.append("    url: 'https://www.gstatic.com/generate_204'")
        lines.append("    interval: 60")
        lines.append("    proxies:")
        # 2026-12-17 实测：韩国节点优先；普通-美国-01 等 CF 节点实测能开 Firstrade；RackNerd SS/HY2 最末兜底
        seen = set()
        for n in broker_extra_names + broker_ref_names + broker_names + fast_names:
            if n not in seen:
                seen.add(n)
                lines.append(f"      - {n}")

    if high_group:
        lines.append("  - name: 🏠 高环境")
        lines.append("    type: fallback")
        lines.append("    url: 'https://www.gstatic.com/generate_204'")
        lines.append("    interval: 60")
        lines.append("    proxies:")
        for n in broker_names:
            lines.append(f"      - {n}")
        for n in fast_names:
            lines.append(f"      - {n}")
        # 自建节点不稳定时退到北美备用池、CF 中转节点
        pool_us = [n for n in pool_names if n.startswith("备用-US")]
        pool_other = [n for n in pool_names if not n.startswith("备用-US")]
        for n in pool_us:
            lines.append(f"      - {n}")
        backup_order = ["普通-美国-01","普通-日本-01","普通-新加坡-01","普通-韩国-01","普通-德国-01","普通-加拿大-01","普通-新加坡-02","普通-韩国-02","普通-韩国-03","普通-新加坡-03"]
        for n in backup_order:
            if n in general_names:
                lines.append(f"      - {n}")
        for n in general_names:
            if n not in backup_order:
                lines.append(f"      - {n}")
        for n in pool_other:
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
    lines.append("  - DOMAIN-SUFFIX,local,DIRECT")
    lines.append("  - DOMAIN-SUFFIX,lan,DIRECT")
    lines.append("  - IP-CIDR,192.168.0.0/16,DIRECT,no-resolve")
    lines.append("  - IP-CIDR,10.0.0.0/8,DIRECT,no-resolve")
    lines.append("  - IP-CIDR,172.16.0.0/12,DIRECT,no-resolve")
    lines.append("  - IP-CIDR,127.0.0.0/8,DIRECT,no-resolve")
    lines.append("  - GEOSITE,cn,DIRECT")
    lines.append("  - GEOIP,CN,DIRECT")
    if broker_names:
        for d in ("firstrade.com", "firstrade.net", "firstrade.info"):
            lines.append(f"  - DOMAIN-SUFFIX,{d},🇺🇸 券商")
    if high_group:
        for d in HIGH_ENV_DOMAINS:
            if d == "firstrade.com":
                continue
            lines.append(f"  - DOMAIN-SUFFIX,{d},🏠 高环境")
    fallback = "🌐 普通测速" if general_names else ("🏠 高环境" if high_group else "DIRECT")
    lines.append(f"  - MATCH,{fallback}")
    lines.append("")

    os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
    with open(dst, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines))
    print(f"router.n1.yaml written: {dst}, fast={len(fast_names)}, high={len(high_names)}, general={len(general_names)}, pool={len(pool_names)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
