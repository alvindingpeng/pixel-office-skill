# pixel-office 技能安装说明

同一份技能包（本目录：`SKILL.md` + `scripts/office.py`）复制到各客户端的
技能目录即可，格式相同、安装目录不同。需要 Python 3（标准库，零依赖）。

| 客户端 | 安装目录 |
|---|---|
| Claude Code | `~/.claude/skills/pixel-office/` |
| Codex | `~/.agents/skills/pixel-office/`（或 `$CODEX_HOME/skills/pixel-office/`） |
| Qwen Code | `~/.qwen/skills/pixel-office/` |
| Qoder / Qoder CN | 目录未核实，以 Qoder 官方文档的技能目录为准，把本包复制过去即可 |

## 安装步骤（以 Claude Code 为例，其他客户端换目录）

推荐从 GitHub 技能仓库安装（仓库根目录即技能包）：

```bash
git clone https://github.com/alvindingpeng/pixel-office-skill ~/.claude/skills/pixel-office
# 更新：git -C ~/.claude/skills/pixel-office pull
```

也可以用仓库里的安装脚本（自动选目录）：`bash install.sh claude`
（参数 claude/codex/qwen/qoder；Windows 用 `powershell -ExecutionPolicy Bypass -File install.ps1 claude`）。

离线分发包：

```bash
mkdir -p ~/.claude/skills
unzip pixel-office-skill.zip -d ~/.claude/skills/
```

Windows 把 `~` 换成用户目录，如 `C:\Users\<你>\.claude\skills\pixel-office\`。

## 首次接入

1. 登录像素办公室控制台，点顶部「➕ 接入新 agent」，按向导选客户端、填机器名/地区/
   项目目录，生成一次性验证 token 与可复制的安装指令。
2. 把指令整段粘贴给目标 agent，它会自己从 GitHub 装技能并用 token join 上线；
   向导会实时显示接入状态。
3. 在控制台派活并批准，agent 用 wait 领到任务后开工；
   执行中的危险动作会弹到控制台等你批准。

令牌保存在 `~/.pixel-office/config.json`（0600），配对码只用一次，
之后 join 不再需要配对码。吊销某台机器在控制台机器列表里点「吊销」。
