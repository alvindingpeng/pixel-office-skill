#!/usr/bin/env bash
# pixel-office 技能安装脚本（Mac / Linux）
# 用法：bash install.sh <工具> [--force]，工具见下方 case（claude/codex/workbuddy/codebuddy/
#       antigravity/openbot/deepseek/cursor/gemini/qwen/qoder/opencode/cline/trae/kimi/copilot/other）
# 行为：把技能装到对应客户端的技能目录；已存在且是 git 仓库则 pull 更新；
#       已存在但不是 git 仓库时提示确认（--force 直接覆盖备份后重装）。
set -eu

TOOL="${1:-}"
FORCE="${2:-}"
# 技能仓库地址：默认官方仓库（示例）；自建部署 fork 后用环境变量
# PIXEL_OFFICE_SKILL_REPO=<你的技能仓库地址> 覆盖，或以控制台向导指令为准。
# 注意：技能不内置 Hub 服务器地址，接入哪个 Hub 由向导指令的 join --hub 决定。
REPO_URL="${PIXEL_OFFICE_SKILL_REPO:-https://github.com/alvindingpeng/pixel-office-skill}"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

case "$TOOL" in
  claude) DEST="$HOME/.claude/skills/pixel-office" ;;
  codex)  DEST="${CODEX_HOME:-$HOME/.agents}/skills/pixel-office"
          # CODEX_HOME 已含 skills 时避免重复：若以 /skills 结尾则直接用
          case "${CODEX_HOME:-}" in */skills) DEST="$CODEX_HOME/pixel-office" ;; esac ;;
  workbuddy) DEST="$HOME/.workbuddy/skills/pixel-office" ;;
  codebuddy) DEST="$HOME/.codebuddy/skills/pixel-office" ;;
  antigravity) DEST="$HOME/.gemini/config/skills/pixel-office" ;;
  openbot|other) DEST="$HOME/.agents/skills/pixel-office" ;;
  deepseek) DEST="${DSH_HOME:-$HOME/.dsh}/skills/pixel-office" ;;
  cursor) DEST="$HOME/.cursor/skills/pixel-office" ;;
  gemini) DEST="$HOME/.gemini/skills/pixel-office" ;;
  qwen)   DEST="$HOME/.qwen/skills/pixel-office" ;;
  qoder)  DEST="$HOME/.qoder/skills/pixel-office"
          echo "提示：Qoder 技能目录未核实，默认装到 $DEST；若技能没被发现，请查 Qoder 官方文档后移动目录。" ;;
  opencode) DEST="$HOME/.config/opencode/skills/pixel-office" ;;
  cline)  DEST="$HOME/.cline/skills/pixel-office" ;;
  trae)   DEST="$HOME/.trae/skills/pixel-office"
          echo "提示：TRAE 国内版技能目录为 ~/.trae-cn/skills/pixel-office，请按版本确认。" ;;
  kimi)   DEST="$HOME/.kimi-code/skills/pixel-office" ;;
  copilot) DEST="$HOME/.copilot/skills/pixel-office" ;;
  *) echo "用法：bash install.sh <claude|codex|workbuddy|codebuddy|antigravity|openbot|deepseek|cursor|gemini|qwen|qoder|opencode|cline|trae|kimi|copilot|other> [--force]" >&2; exit 1 ;;
esac

install_from_local() {
  # 脚本就在技能仓库里运行时，直接复制本地文件（离线可用）
  mkdir -p "$DEST/scripts"
  cp "$SCRIPT_DIR/SKILL.md" "$SCRIPT_DIR/INSTALL.md" "$DEST/"
  cp "$SCRIPT_DIR/scripts/office.py" "$DEST/scripts/"
}

if [ -d "$DEST/.git" ]; then
  echo "已存在且是 git 仓库，更新中：$DEST"
  git -C "$DEST" pull --ff-only
elif [ -e "$DEST" ]; then
  if [ "$FORCE" != "--force" ]; then
    printf "目标已存在：%s\n覆盖安装？旧目录会备份为 pixel-office.bak-<时间戳> [y/N] " "$DEST"
    read -r ans
    case "$ans" in y|Y) ;; *) echo "已取消。"; exit 1 ;; esac
  fi
  mv "$DEST" "$DEST.bak-$(date +%Y%m%d%H%M%S)"
  if [ -f "$SCRIPT_DIR/SKILL.md" ] && [ -f "$SCRIPT_DIR/scripts/office.py" ]; then
    install_from_local
  else
    git clone "$REPO_URL" "$DEST"
  fi
else
  mkdir -p "$(dirname "$DEST")"
  if [ -f "$SCRIPT_DIR/SKILL.md" ] && [ -f "$SCRIPT_DIR/scripts/office.py" ] && [ "$SCRIPT_DIR" != "$DEST" ]; then
    install_from_local
  else
    git clone "$REPO_URL" "$DEST"
  fi
fi

echo "✅ pixel-office 技能已安装到：$DEST"
echo "下一步：重启/刷新客户端技能列表，然后在像素办公室控制台点「➕ 接入新 agent」，"
echo "把生成的安装指令粘贴给 agent，或直接对 agent 说「接入办公室」并给出 Hub 地址与一次性 token。"
