#!/bin/sh
# 一键安装 N1/OpenClash 自动更新脚本（方案 B）
# 从云端三源拉取 n1_auto_update.sh -> 安装 -> 挂每日 05:00 cron -> 立即演练一次。
# 任一下载/语法步骤失败都不会改动现网配置；更新脚本本身带备份与自动回滚。

AUTO_PRIMARY="https://153219377c-spec.github.io/gate/n1_auto_update.sh"
AUTO_FALLBACK="https://cdn.jsdelivr.net/gh/153219377c-spec/gate@main/public/n1_auto_update.sh"
AUTO_THIRD="https://raw.githubusercontent.com/153219377c-spec/gate/main/public/n1_auto_update.sh"

DST="/etc/openclash/n1_auto_update.sh"
CRON_LINE="0 5 * * * /etc/openclash/n1_auto_update.sh >> /etc/openclash/n1_update.log 2>&1"

mkdir -p /etc/openclash

echo "[1/4] 下载自动更新脚本..."
ok=0
for u in "$AUTO_PRIMARY" "$AUTO_FALLBACK" "$AUTO_THIRD"; do
    if curl -fsSL -m 30 -A "openclash-n1-install/1.0" -o "$DST" "$u"; then
        echo "  下载成功: $u"
        ok=1
        break
    fi
    echo "  该源失败: $u"
done
[ "$ok" = 1 ] || { echo "  三个下载源均失败，未改动任何配置"; exit 1; }
chmod 755 "$DST"
if ! sh -n "$DST"; then
    echo "  脚本语法校验失败，未安装"
    exit 1
fi
echo "  脚本语法 OK"

echo "[2/4] 挂载每日 05:00 定时任务..."
touch /etc/crontabs/root
if grep -q 'n1_auto_update.sh' /etc/crontabs/root; then
    echo "  cron 已存在，跳过"
else
    echo "$CRON_LINE" >> /etc/crontabs/root
    echo "  已追加: $CRON_LINE"
fi
/etc/init.d/cron restart 2>/dev/null || /etc/init.d/crond restart 2>/dev/null

echo "[3/4] 当前 root 定时任务:"
cat /etc/crontabs/root

echo "[4/4] 立即演练一次更新（健康检查失败会自动回滚，不断网）..."
"$DST"

echo "=== 最近 30 行日志 ==="
tail -n 30 /etc/openclash/n1_update.log 2>/dev/null
