#!/bin/sh
# N1/OpenClash 自动更新脚本（方案 B）
# 云端三源依次拉取完整 clash 配置 -> 静态/语法校验 -> 备份 -> 覆盖源配置 -> 重启 -> 健康检查 -> 失败自动回滚。
# 原则：任一步失败都不破坏现网；secret/认证/端口由 OpenClash 面板(UCI)注入，本脚本不下发私有字段。

PRIMARY_URL="https://153219377c-spec.github.io/gate/router.n1.yaml"
FALLBACK_URL="https://cdn.jsdelivr.net/gh/153219377c-spec/gate@main/public/router.n1.yaml"
THIRD_URL="https://raw.githubusercontent.com/153219377c-spec/gate/main/public/router.n1.yaml"

SRC_CFG="/etc/openclash/config/router.yaml"
RUN_CFG="/etc/openclash/router.yaml"
TMP="/tmp/router.n1.yaml.tmp"
LOG="/etc/openclash/n1_update.log"
BACKUP_DIR="/etc/openclash/backup_n1"
CTRL="127.0.0.1:9090"
MIXED_PORT="7893"
MAX_BACKUPS=10
DOWNLOAD_TIMEOUT=30
CORE_WAIT=30
CONTROLLER_WAIT=60
OUTPUT_RETRY=2

SECRET=$(uci -q get openclash.config.dashboard_password)
AUTH_USER=$(uci -q get openclash.@authentication[0].username)
AUTH_PASS=$(uci -q get openclash.@authentication[0].password)

log() {
    echo "$(date '+%Y-%m-%d %H:%M:%S') $*" >> "$LOG"
}

cleanup_tmp() {
    rm -f "$TMP" 2>/dev/null
}

# 自适应探测内核二进制（OpenClash 常见位置）
detect_clash() {
    for c in \
        /etc/openclash/clash \
        /etc/openclash/core/clash_meta \
        /etc/openclash/core/clash \
        /etc/openclash/core/mihomo \
        /etc/openclash/mihomo ; do
        [ -x "$c" ] && { echo "$c"; return 0; }
    done
    command -v clash 2>/dev/null && return 0
    return 1
}
CLASH=$(detect_clash)

# 进程存活（兼容 clash / clash_meta / mihomo）
core_alive() {
    pidof clash >/dev/null 2>&1 && return 0
    pidof clash_meta >/dev/null 2>&1 && return 0
    pidof mihomo >/dev/null 2>&1 && return 0
    return 1
}

# 1) 下载：主源 Pages -> 兜底 jsDelivr -> 第三 raw
download() {
    rm -f "$TMP" 2>/dev/null
    log "--- 开始更新配置 ---"
    for url in "$PRIMARY_URL" "$FALLBACK_URL" "$THIRD_URL"; do
        log "尝试下载: $url"
        if curl -fsSL -m "$DOWNLOAD_TIMEOUT" -A "openclash-n1/1.0" -o "$TMP" "$url"; then
            log "下载成功: $url"
            return 0
        fi
        log "该源失败，继续下一个"
    done
    log "三个下载源均失败，保留现网配置，退出"
    return 1
}

# 2) 静态 + 语法校验
validate() {
    [ -s "$TMP" ] || { log "临时文件为空"; return 1; }
    grep -q '^proxies:' "$TMP" || { log "缺少 proxies 段"; return 1; }
    grep -q '^proxy-groups:' "$TMP" || { log "缺少 proxy-groups 段"; return 1; }
    grep -q '^rules:' "$TMP" || { log "缺少 rules 段"; return 1; }
    grep -qi '<!DOCTYPE\|404: Not Found\|Not Found' "$TMP" && { log "下载内容是错误页"; return 1; }
    node_cnt=$(grep -cE '^[[:space:]]*- name:' "$TMP")
    log "解析到节点数: $node_cnt"
    [ "$node_cnt" -ge 1 ] || { log "节点数为 0"; return 1; }

    if [ -z "$CLASH" ]; then
        log "未找到内核二进制，跳过语法测试（静态校验已通过）"
        return 0
    fi
    # clash 语法测试（复用本地 geo 数据目录）
    if ! "$CLASH" -t -d /etc/openclash -f "$TMP" >> "$LOG" 2>&1; then
        log "clash -t 语法校验失败"
        return 1
    fi
    log "语法校验通过 ($CLASH)"
    return 0
}

# 3) 备份现网两份配置
backup() {
    mkdir -p "$BACKUP_DIR"
    ts=$(date +%Y%m%d%H%M%S)
    cp "$SRC_CFG" "$BACKUP_DIR/router.src.$ts" 2>/dev/null
    cp "$RUN_CFG" "$BACKUP_DIR/router.run.$ts" 2>/dev/null
    LATEST_SRC="$BACKUP_DIR/router.src.$ts"
    LATEST_RUN="$BACKUP_DIR/router.run.$ts"
    log "已备份: $LATEST_SRC / $LATEST_RUN"
    # 只保留最近 MAX_BACKUPS 份
    ls -1t "$BACKUP_DIR"/router.src.* 2>/dev/null | tail -n +$((MAX_BACKUPS+1)) | xargs rm -f 2>/dev/null
    ls -1t "$BACKUP_DIR"/router.run.* 2>/dev/null | tail -n +$((MAX_BACKUPS+1)) | xargs rm -f 2>/dev/null
}

# 4) 健康检查：进程 -> 控制器(轮询等待就绪) -> 代理出口(重试, 任一通即可)
core_wait() {
    i=0
    while [ "$i" -lt "$CORE_WAIT" ]; do
        core_alive && return 0
        sleep 1; i=$((i+1))
    done
    return 1
}

controller_wait() {
    i=0
    while [ "$i" -lt "$CONTROLLER_WAIT" ]; do
        ctrl_code=$(curl -m 5 -s -o /dev/null -w '%{http_code}' -H "Authorization: Bearer $SECRET" "http://$CTRL/configs")
        if [ "$ctrl_code" = "200" ]; then
            log "控制器 HTTP 200（等待约 ${i}s 就绪）"
            return 0
        fi
        sleep 3; i=$((i+3))
    done
    log "控制器最终 HTTP: $ctrl_code"
    return 1
}

proxy_url="http://127.0.0.1:$MIXED_PORT"
if [ -n "$AUTH_USER" ] && [ -n "$AUTH_PASS" ]; then
    proxy_url="http://$AUTH_USER:$AUTH_PASS@127.0.0.1:$MIXED_PORT"
fi

output_probe() {
    round=1
    while [ "$round" -le "$OUTPUT_RETRY" ]; do
        for tgt in "https://www.gstatic.com/generate_204" "https://cp.cloudflare.com/generate_204"; do
            code=$(curl -m 10 -s -o /dev/null -w '%{http_code}' -x "$proxy_url" "$tgt")
            log "代理出口(第${round}轮) $tgt -> $code"
            case "$code" in
                200|204) return 0 ;;
            esac
        done
        sleep 3; round=$((round+1))
    done
    return 1
}

health_check() {
    core_wait || { log "健康检查失败: 内核进程未起来"; return 1; }
    controller_wait || { log "健康检查失败: 控制器不可达"; return 1; }
    output_probe || { log "健康检查失败: 代理出口不通"; return 1; }
    return 0
}

# 5) 回滚
rollback() {
    log "执行回滚..."
    [ -f "$LATEST_SRC" ] && cp "$LATEST_SRC" "$SRC_CFG"
    [ -f "$LATEST_RUN" ] && cp "$LATEST_RUN" "$RUN_CFG"
    /etc/init.d/openclash restart >/dev/null 2>&1
    sleep 5
    if core_alive; then
        log "回滚完成，已恢复备份配置"
    else
        log "回滚后内核仍未起来，请人工检查"
    fi
}

main() {
    if ! download; then cleanup_tmp; exit 1; fi
    if ! validate; then cleanup_tmp; log "校验未通过，未改动现网"; exit 1; fi

    backup

    # 覆盖源配置；运行配置由 OpenClash 重启时按 UCI 重新生成
    cp "$TMP" "$SRC_CFG" || { log "写入源配置失败"; rollback; exit 1; }
    log "已覆盖源配置，重启 OpenClash..."
    /etc/init.d/openclash restart >/dev/null 2>&1

    if health_check; then
        log "更新成功，健康检查通过"
        cleanup_tmp
        exit 0
    else
        log "更新后健康检查未通过"
        rollback
        cleanup_tmp
        exit 1
    fi
}

main "$@"
