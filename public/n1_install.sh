#!/bin/sh
# 一键安装 N1/OpenClash 方案 B（自动更新节点 + DNS 模式修复 + 兜底回滚）
# 流程：诊断现状 -> 三源拉取更新脚本 -> 挂 05:00 cron -> 备份 UCI -> 切 fake-ip -> 演练更新 -> 失败自动回滚。
# 任一步失败都尽量不断网：配置回滚由 n1_auto_update.sh 负责，UCI 回滚由本脚本负责。

AUTO_PRIMARY="https://raw.githubusercontent.com/153219377c-spec/gate/main/public/n1_auto_update.sh"
AUTO_FALLBACK="https://cdn.jsdelivr.net/gh/153219377c-spec/gate@main/public/n1_auto_update.sh"
AUTO_THIRD="https://153219377c-spec.github.io/gate/n1_auto_update.sh"

DST="/etc/openclash/n1_auto_update.sh"
LOG="/etc/openclash/n1_update.log"
CRON_LINE="0 5 * * * /etc/openclash/n1_auto_update.sh >> /etc/openclash/n1_update.log 2>&1"
BACKUP_DIR="/etc/openclash/backup_n1"

mkdir -p /etc/openclash "$BACKUP_DIR"

say() { echo "$*"; echo "$(date '+%Y-%m-%d %H:%M:%S') $*" >> "$LOG"; }

# ---------- 0) 现状诊断（便于定位模式 / DNS / 进程 / 出口） ----------
diag() {
    say "===== 现状诊断 ====="
    say "[UCI 模式] en_mode=$(uci -q get openclash.config.en_mode) operation_mode=$(uci -q get openclash.config.operation_mode) proxy_mode=$(uci -q get openclash.config.proxy_mode) enable_custom_dns=$(uci -q get openclash.config.enable_custom_dns) core_type=$(uci -q get openclash.config.core_type)"
    say "[运行配置 DNS 段]"
    grep -E "enhanced-mode|nameserver:|fallback:|fallback-filter" /etc/openclash/router.yaml 2>/dev/null | sed 's/^/  /'
    say "[进程] $(pidof clash clash_meta mihomo 2>/dev/null)"
    say "[监听端口]"
    netstat -tlnp 2>/dev/null | grep -E "9090|7893|7892|7895|7890|7891" | sed 's/^/  /'
    SECRET=$(uci -q get openclash.config.dashboard_password)
    code=$(curl -m 5 -s -o /dev/null -w '%{http_code}' -H "Authorization: Bearer $SECRET" "http://127.0.0.1:9090/configs")
    say "[控制器 9090] HTTP $code"
    pcode=$(curl -m 10 -s -o /dev/null -w '%{http_code}' -x http://127.0.0.1:7893 https://www.gstatic.com/generate_204)
    say "[代理出口 gstatic] $pcode"
    say "[本机解析 youtube.com]"
    if command -v nslookup >/dev/null 2>&1; then
        nslookup youtube.com 127.0.0.1 2>&1 | sed 's/^/  /'
    else
        say "  nslookup 不可用"
    fi
}

diag

# ---------- 1) 下载自动更新脚本 ----------
say "[1/5] 下载自动更新脚本..."
ok=0
for u in "$AUTO_PRIMARY" "$AUTO_FALLBACK" "$AUTO_THIRD"; do
    if curl -fsSL -m 30 -A "openclash-n1-install/1.0" -o "$DST" "$u"; then
        say "  下载成功: $u"
        ok=1
        break
    fi
    say "  该源失败: $u"
done
[ "$ok" = 1 ] || { say "  三个下载源均失败，未改动任何配置"; exit 1; }
chmod 755 "$DST"
if ! sh -n "$DST"; then
    say "  脚本语法校验失败，未安装"
    exit 1
fi
say "  脚本语法 OK"

# ---------- 2) 挂载 05:00 cron ----------
say "[2/5] 挂载每日 05:00 定时任务..."
touch /etc/crontabs/root
if grep -q 'n1_auto_update.sh' /etc/crontabs/root; then
    say "  cron 已存在，跳过"
else
    echo "$CRON_LINE" >> /etc/crontabs/root
    say "  已追加: $CRON_LINE"
fi
/etc/init.d/cron restart 2>/dev/null || /etc/init.d/crond restart 2>/dev/null

# ---------- 3) 备份 UCI（用于模式回滚） ----------
say "[3/5] 备份 OpenClash UCI 配置..."
UCI_BAK="$BACKUP_DIR/openclash.uci.$(date +%Y%m%d%H%M%S)"
uci export openclash > "$UCI_BAK" 2>/dev/null
OLD_OP=$(uci -q get openclash.config.operation_mode)
OLD_EN=$(uci -q get openclash.config.en_mode)
say "  备份: $UCI_BAK（原 operation_mode=$OLD_OP en_mode=$OLD_EN）"

# ---------- 4) 切 Fake-IP（增强），修复 DNS 污染 ----------
say "[4/5] 切换到 Fake-IP(增强) 模式..."
uci set openclash.config.operation_mode='fake-ip'
uci set openclash.config.en_mode='fake-ip'
uci set openclash.config.enable_meta_sniffer='1'
uci set openclash.config.enable_meta_sniffer_pure_ip='1'
uci set openclash.config.enable_meta_sniffer_custom='1'
uci commit openclash
say "  已写入 operation_mode=fake-ip en_mode=fake-ip"
say "  已开启 TLS/HTTP/QUIC 嗅探（兜底：设备误用主路由 DNS 时仍能按域名分流）"

# ---------- 5) 演练更新：拉新配置 -> 重启 -> 健康检查 -> 失败回滚 ----------
say "[5/5] 立即演练一次更新（健康检查失败会自动回滚配置，不断网）..."
"$DST"
RC=$?

if [ "$RC" -ne 0 ]; then
    say "更新演练未通过，恢复 UCI 备份（$OLD_OP / $OLD_EN）并重启..."
    uci import "$UCI_BAK" 2>/dev/null
    uci commit openclash
    /etc/init.d/openclash restart >/dev/null 2>&1
    sleep 8
    if pidof clash clash_meta mihomo >/dev/null 2>&1; then
        say "已回滚到改动前的 UCI 配置"
    else
        say "回滚后内核仍未起来，请人工检查"
    fi
else
    say "演练通过，Fake-IP 模式 + 新配置已上线"
fi

echo
say "===== 演练后诊断 ====="
diag

echo
say "=== 最近 40 行更新日志 ==="
tail -n 40 "$LOG" 2>/dev/null
