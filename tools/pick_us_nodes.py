#!/usr/bin/env python3
"""从机场订阅（worker /sub 输出）里挑出北美（美国优先、其次加拿大）节点，
写成 tools/us_pool.json，供 make_n1_config.py 作为 🏠 高环境的备用节点使用。

设计原则：
- 订阅里没有北美节点时输出空列表（保留上一份不会被引用，配置也不引用它们）；
- 只做字段整理与去重，不做网络探测：上游节点是否可用由 vpngate.py 的检测流水线保证，
  运行期的存活由 mihomo fallback 的健康检查兜底；
- 结果按 美国 -> 加拿大 排序，最多 MAX_NODES 个。

用法: python tools/pick_us_nodes.py <sub_file|-> [out_json]
"""
import base64
import json
import os
import sys
from urllib.parse import parse_qs, unquote, urlsplit

MAX_NODES = 4
US_KEYS = ("美国", "美國", "united states", "us-", "-us", "usa", "america")
CA_KEYS = ("加拿大", "canada")

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))


def read_text(path):
    if path == "-":
        raw = sys.stdin.read()
    else:
        if not os.path.exists(path):
            return ""
        raw = open(path, "r", encoding="utf-8", errors="replace").read()
    raw = raw.strip()
    if "://" in raw:
        return raw
    pad = raw + "=" * (-len(raw) % 4)
    try:
        return base64.b64decode(pad).decode("utf-8", "replace")
    except Exception:
        return raw


def parse_vless(uri):
    u = urlsplit(uri.strip())
    if u.scheme != "vless":
        return None
    q = parse_qs(u.query)
    name = unquote(u.fragment or "").strip()
    if not name:
        name = f"{u.hostname}:{u.port}"
    return {
        "src_name": name,
        "type": "vless",
        "server": u.hostname,
        "port": int(u.port or 443),
        "uuid": unquote(u.username or ""),
        "sni": q.get("sni", q.get("peer", [""]))[0] or u.hostname,
        "host": q.get("host", [""])[0] or q.get("sni", [""])[0] or u.hostname,
        "path": q.get("path", ["/"])[0],
        "fp": q.get("fp", ["chrome"])[0],
    }


def region_rank(name):
    low = name.lower()
    if any(k in low for k in US_KEYS):
        return 0
    if any(k in low for k in CA_KEYS):
        return 1
    return None


def main() -> int:
    src = sys.argv[1] if len(sys.argv) > 1 else "-"
    dst = sys.argv[2] if len(sys.argv) > 2 else os.path.join(SCRIPT_DIR, "us_pool.json")

    text = read_text(src)
    picked, seen = [], set()
    for line in text.splitlines():
        if not line.startswith("vless://"):
            continue
        node = parse_vless(line)
        if not node:
            continue
        rank = region_rank(node["src_name"])
        if rank is None:
            continue
        key = (node["server"], node["port"], node["path"])
        if key in seen:
            continue
        seen.add(key)
        node["_rank"] = rank
        picked.append(node)

    picked.sort(key=lambda n: n["_rank"])
    picked = picked[:MAX_NODES]
    labels = {0: "US", 1: "CA"}
    out = []
    for i, node in enumerate(picked, 1):
        tag = labels[node["_rank"]]
        out.append({
            "name": f"备用-{tag}-{i:02d}",
            "type": "vless",
            "server": node["server"],
            "port": node["port"],
            "uuid": node["uuid"],
            "sni": node["sni"],
            "host": node["host"],
            "path": node["path"],
            "fp": node["fp"],
            "skip-cert-verify": True,
            "src_name": node["src_name"],
        })

    os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
    with open(dst, "w", encoding="utf-8", newline="\n") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
        f.write("\n")
    print(f"us_pool written: {dst}, picked={len(out)} "
          f"({', '.join(n['name'] + '<-' + n['src_name'] for n in out) or 'none'})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
