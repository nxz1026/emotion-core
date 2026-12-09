#!/usr/bin/env bash
# CPT 退役收尾（root）—— 2026-12-10
#
# 背景：CPT（Chan_Pattern_Trader / Emotion-CPT）已按方案 C 退役；采集器已迁到
#       emotion-core 的 emotion-intraday-collect.timer（用户级，已在跑）。
# 本脚本只做**需要 root**的收尾，全部幂等：
#   1) 删除 /etc/systemd/system 里 CPT 的六个单元文件及 .bak-* 残留
#   2) daemon-reload + reset-failed（清掉 failed 记录）
#   3) 归档 /var/www/cpt-dashboard 静态站（移动，不直接删）
#   4) 重启 portal（加载去 CPT 后的代码）+ 立刻验活
#   5) 以 ubuntu 身份刷新 systemd-units 镜像快照
#
# 用法：sudo bash /home/ubuntu/DSH/emotion-core/scripts/retire-cpt-root-20261210.sh
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo "需要 root：sudo bash $0"; exit 2; }

SYS=/etc/systemd/system
ARCHIVE=/home/ubuntu/cpt-retired-archive-20261210

echo "== 1. 删除 CPT 单元文件 =="
found=0
for pat in 'cpt-*.service' 'cpt-*.timer' 'emotion-cpt-*.service' 'emotion-cpt-*.timer' \
           'cpt-*.service.bak-*' 'cpt-*.timer.bak-*'; do
  for f in $SYS/$pat; do
    [[ -e "$f" ]] || continue
    found=$((found+1))
    echo "  rm $f"
    rm -f "$f"
  done
done
[[ $found -gt 0 ]] || echo "  （没有匹配文件，可能已清理过）"

echo "== 2. 清悬空 wants 符号链接 =="
for d in multi-user.target.wants timers.target.wants; do
  [[ -d "$SYS/$d" ]] || continue
  for l in "$SYS/$d"/*; do
    [[ -L "$l" && ! -e "$l" ]] && { echo "  unlink $l"; rm -f "$l"; }
  done
done

echo "== 3. daemon-reload + reset-failed =="
systemctl daemon-reload
systemctl reset-failed || true

echo "== 4. 归档 CPT 静态站 =="
if [[ -d /var/www/cpt-dashboard ]]; then
  mkdir -p "$ARCHIVE"
  mv /var/www/cpt-dashboard "$ARCHIVE/cpt-dashboard"
  echo "  moved -> $ARCHIVE/cpt-dashboard"
else
  echo "  /var/www/cpt-dashboard 不存在（已归档或已清理）"
fi

echo "== 5. 重启 portal =="
systemctl restart portal
sleep 2
systemctl is-active portal >/dev/null && echo "  portal active" || { echo "  portal 未起来！"; exit 4; }

echo "== 6. 刷新镜像快照（以 ubuntu 身份） =="
sudo -u ubuntu bash /home/ubuntu/DSH/portal/deploy/systemd-units/sync.sh pull || true

echo "== 7. 检查残留 =="
left=$(ls "$SYS" 2>/dev/null | grep -E '^(cpt-|emotion-cpt-)' || true)
echo "  剩余文件: ${left:-无}"
for u in cpt-dashboard.service cpt-dashboard-ashare.timer cpt-intraday-collect.timer emotion-cpt-web.service; do
  systemctl is-enabled "$u" 2>&1 | sed "s/^/  $u: /" || true
done
echo "DONE"
