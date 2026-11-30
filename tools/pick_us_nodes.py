#!/usr/bin/env python3
"""从机场订阅（worker /sub 输出）里挑北美备用节点，供 make_n1_config.py 使用。

挑选口径：
- 只考虑今天检测通过、且仍在最新 nodes.txt 里的节点（避免引用过期条目）；
- 排序：美国 > 加拿大 > 其他住宅中继（最后兜底），同档内按检测延迟升序；
- 每档最多 MAX_PER_GROUP 个，总数最多 MAX_NODES；
- 订阅里没有可用节点时输出空列表，配置也就不引用任何备用节点。

用法: python tools/pick_us_nodes.py <sub_file|-> [out_json]
"""
import base64
import json
import os
import sys
from urllib.parse import parse_qs, unquote, urlsplit

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PUBLIC_DIR = os.path.join(SCRIPT_DIR, os.pardir, "public")
NODES_TXT = os.path.join(PUBLIC_DIR, "nodes.txt")
DATA_JSON = os.path.join(PUBLIC_DIR, "data.json")

MAX_NODES = 4
MAX_PER_GROUP = 2
# 延迟预筛：超过这个毫秒数的节点不收录（可用环境变量 POOL_MAX_LATENCY_MS 调整）
MAX_LATENCY_MS = int(os.environ.get("POOL_MAX_LATENCY_MS", "6000"))
US_KEYS = ("美国", "美國", "united states", "usa", "america")
CA_KEYS = ("加拿大", "canada")
# 这些地区 OpenAI / 部分服务直接不可用，做兜底也没意义
BLOCK_KEYS = ("俄罗斯", "伊朗", "朝鲜", "古巴", "叙利亚", "白俄罗斯", "russia", "iran")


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
        name = "%s:%s" % (u.hostname, u.port)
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


def load_latency():
    """name -> 检测延迟(ms)，只保留今天成功且仍在 nodes.txt 的节点。"""
    if not (os.path.exists(NODES_TXT) and os.path.exists(DATA_JSON)):
        return {}
    fresh = {}
    for line in open(NODES_TXT, "r", encoding="utf-8", errors="replace"):
        line = line.strip()
        if not line or "#" not in line or "$sstp://" not in line:
            continue
        head, tail = line.split("$sstp://", 1)
        try:
            name = head.split("#", 1)[1].strip()
            hostport = tail.rsplit("@", 1)[1]
            host, port = hostport.rsplit(":", 1)
        except Exception:
            continue
        fresh[name] = (host.strip(), int(port))
    if not fresh:
        return {}
    try:
        data = json.load(open(DATA_JSON, "r", encoding="utf-8"))
    except Exception:
        return {}
    metrics = {}
    for grp in (data.get("countries") or {}).values():
        for node in grp.get("nodes") or []:
            if not node.get("success"):
                continue
            key = (node.get("host"), node.get("port"))
            lat = node.get("latency_ms")
            metrics[key] = int(lat) if isinstance(lat, (int, float)) and lat > 0 else 99999
    out = {}
    for name, key in fresh.items():
        if key in metrics:
            out[name] = metrics[key]
    return out


def region_rank(name):
    """0=美国 1=加拿大 2=其他可用地区（仅最后兜底）；不可用地区返回 None"""
    low = name.lower()
    if any(k in low for k in BLOCK_KEYS):
        return None
    if any(k in low for k in US_KEYS):
        return 0
    if any(k in low for k in CA_KEYS):
        return 1
    return 2


def main() -> int:
    src = sys.argv[1] if len(sys.argv) > 1 else "-"
    dst = sys.argv[2] if len(sys.argv) > 2 else os.path.join(SCRIPT_DIR, "us_pool.json")

    latency = load_latency()
    text = read_text(src)
    cands, seen, dropped = [], set(), []
    for line in text.splitlines():
        if not line.startswith("vless://"):
            continue
        node = parse_vless(line)
        if not node:
            continue
        name = node["src_name"]
        if latency and name not in latency:
            continue
        key = (node["server"], node["port"], node["path"])
        if key in seen:
            continue
        seen.add(key)
        rank = region_rank(name)
        if rank is None:
            continue
        lat = latency.get(name)
        if lat is not None and lat > MAX_LATENCY_MS:
            dropped.append("%s(%sms)" % (name, lat))
            continue
        node["_rank"] = rank
        node["_lat"] = lat if lat is not None else -1
        cands.append(node)

    cands.sort(key=lambda n: (n["_rank"], n["_lat"] if n["_lat"] > 0 else 99999))
    picked, per_group = [], {}
    for node in cands:
        r = node["_rank"]
        if per_group.get(r, 0) >= MAX_PER_GROUP:
            continue
        per_group[r] = per_group.get(r, 0) + 1
        picked.append(node)
        if len(picked) >= MAX_NODES:
            break

    labels = {0: "US", 1: "CA", 2: "池"}
    counters, out = {}, []
    for node in picked:
        tag = labels[node["_rank"]]
        counters[tag] = counters.get(tag, 0) + 1
        out.append({
            "name": "备用-%s-%02d" % (tag, counters[tag]),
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
            "latency_ms": node["_lat"],
        })

    os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
    with open(dst, "w", encoding="utf-8", newline="\n") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
        f.write("\n")
    detail = ", ".join("%s<-%s(%sms)" % (n["name"], n["src_name"], n["latency_ms"]) for n in out)
    print("us_pool written: %s, picked=%d (%s)" % (dst, len(out), detail or "none"))
    if dropped:
        print("过滤掉延迟 > %dms 的候选: %s" % (MAX_LATENCY_MS, ", ".join(dropped)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
