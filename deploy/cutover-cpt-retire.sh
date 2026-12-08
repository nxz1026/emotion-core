#!/usr/bin/env bash
# 2026-12-08 CPT 退役（方案 C：停 CPT，只留 emotion-core）
#
# 做什么：
#   1. 停/禁用 CPT 全部单元（8010 行情、A股看板、盘中采集、8092 门面）
#   2. nginx 受管区间换成 /ecpt/ → 302 /ecpt/emotion/，删掉 /ecpt/cpt/*
#   3. 重启门户（app.py 已移除 CPT/ECPT 卡片与告警）
#   4. 自检：门户 /api/status 不再有 cpt/ecpt；/ecpt/emotion/ 内网可达
#
# 不做：不删数据库表（建议先留 7 天再清）、不删 /var/www/cpt-dashboard 静态文件、
#       不动新采集器（用户级 emotion-intraday-collect.timer，它是接替者）。
#
# 需要 root ⇒ sudo bash deploy/cutover-cpt-retire.sh
# 可回滚：/home/ubuntu/logs/cpt-retire-backup/ 下有 nginx 备份；单元 enable 状态
#         见 backup 里的 unit-state.txt。
set -euo pipefail

REPO=/home/ubuntu/DSH/emotion-core
NGINX_SITE=/etc/nginx/sites-enabled/dsh-web
INSTALLER=/home/ubuntu/DSH/Emotion-CPT/scripts/install_nginx_route.sh
SNIPPET=$REPO/deploy/nginx/ecpt-retired.conf
BACKUP=/home/ubuntu/logs/cpt-retire-backup
TS=$(date -u +%Y%m%dT%H%M%SZ)

[[ ${EUID:-$(id -u)} -eq 0 ]] || { echo "❌ 需要 root：sudo bash $0" >&2; exit 1; }
mkdir -p "$BACKUP"
cp -a "$NGINX_SITE" "$BACKUP/dsh-web.$TS.bak"

# ── 1. 停 CPT 单元 ──
units=(
  cpt-intraday-collect.timer
  cpt-intraday-collect.service
  cpt-dashboard-ashare.timer
  cpt-dashboard-ashare.service
  cpt-dashboard.service
  emotion-cpt-web.service
)
systemctl list-unit-files --no-legend "${units[@]}" 2>/dev/null > "$BACKUP/unit-state.$TS.txt" || true
for u in "${units[@]}"; do
  if systemctl list-unit-files --no-legend "$u" 2>/dev/null | grep -q .; then
    if systemctl disable --now "$u" 2>/dev/null; then
      echo "  ✓ 已停 + 禁用 $u"
    elif systemctl stop "$u" 2>/dev/null; then
      echo "  ✓ 已停 $u（disable 不适用，静态单元）"
    else
      echo "  ⚠️ 停不掉 $u（继续）"
    fi
  else
    echo "  · 无此单元 $u（跳过）"
  fi
done
systemctl daemon-reload

# ── 2. nginx 收口（标记区间替换，失败即停）──
SNIPPET="$SNIPPET" PREFIX=/ecpt/emotion/ bash "$INSTALLER"

# ── 3. 重启门户 ──
systemctl restart portal.service
sleep 1

# ── 4. 自检 ──
curl -fsS http://127.0.0.1:8099/api/status -o /tmp/portal-status.json
python3 - /tmp/portal-status.json <<'PY'
import json
import sys

data = json.load(open(sys.argv[1], encoding="utf-8"))
keys = sorted(data)
retired = [k for k in ("cpt", "ecpt") if k in data]
print("  门户服务项:", ", ".join(keys))
assert not retired, f"❌ 门户仍暴露 {retired}（portal.service 重启失败？）"
print("  ✓ 门户已无 cpt/ecpt")
PY
code=$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8098/ || true)
[[ "$code" == "200" ]] || { echo "❌ 8098 emotion-core 不健康（HTTP $code）" >&2; exit 1; }
echo "  ✓ 8098 emotion-core HTTP 200"

echo "✅ CPT 已退役（回滚备份：$BACKUP）"
echo "  接替采集器（用户级，不动它）：systemctl --user status emotion-intraday-collect.timer"
