#!/usr/bin/env bash
# 在 jinguoyang 登录会话中运行，先关闭桌面管理工具。
# 删除本机 Agent 安装目录（包括 jobs 中的任务与导出结果）及管理缓存，不操作 HDFS。
set -euo pipefail
cd "$HOME"
agent_dir=/data/tools/raw-data-agent
unit=raw-data-download.service
sudo -v
if [ -e "$agent_dir" ] && [ "$(readlink -f -- "$agent_dir")" != "$agent_dir" ]; then
    echo '部署目录含符号链接，停止清理，请先人工核对。' >&2
    exit 1
fi
working=$(sudo systemctl show -p WorkingDirectory "$unit" 2>/dev/null || true)
working=${working#WorkingDirectory=}
if [ -n "$working" ] && [ "$working" != "$agent_dir" ]; then
    echo "服务属于其他目录：$working，停止清理。" >&2
    exit 1
fi
sudo systemctl stop "$unit" 2>/dev/null || true
pid=$(sudo systemctl show -p MainPID "$unit" 2>/dev/null || true)
case "$pid" in ''|MainPID=0) ;; *) echo "服务仍有进程：$pid，停止清理。" >&2; exit 1;; esac
sudo systemctl disable "$unit" 2>/dev/null || true
sudo systemctl reset-failed "$unit" 2>/dev/null || true
sudo rm -f -- /etc/systemd/system/raw-data-download.service \
    /etc/systemd/system/multi-user.target.wants/raw-data-download.service \
    /etc/systemd/system/raw-data-download.service.d/20-rail-java.conf
sudo rmdir -- /etc/systemd/system/raw-data-download.service.d 2>/dev/null || true
sudo systemctl daemon-reload
sudo rm -rf -- "$agent_dir"
sudo rm -rf -- "$HOME/.rail-data-tool" /tmp/.rail-data-tool
sudo systemctl show -p LoadState -p ActiveState "$unit" || true
printf '\n安装目录/缓存检查（正常应无输出）：\n'
for path in "$agent_dir" "$HOME/.rail-data-tool" /tmp/.rail-data-tool; do
    if [ -e "$path" ] || [ -L "$path" ]; then ls -ld -- "$path"; fi
done
