# pixel-office 技能安装说明

同一份技能包（本目录：`SKILL.md` + `scripts/office.py`）复制到各客户端的
技能目录即可，格式相同、安装目录不同。需要 Python 3（标准库，零依赖）。
worktree 隔离任务另需本机有 `git`；勾选 create_pr 自动建 PR 时另需
GitHub CLI `gh` 且已 `gh auth login`（没有 gh 时任务仍完成，只在
pr_note 里说明未建 PR 的原因）。

| 客户端 | 安装目录 |
|---|---|
| Claude Code | `~/.claude/skills/pixel-office/` |
| Codex | `~/.agents/skills/pixel-office/（或 `$CODEX_HOME/skills/`）` |
| WorkBuddy（腾讯桌面版） | `~/.workbuddy/skills/pixel-office/` |
| CodeBuddy / WorkBuddy Code CLI | `~/.codebuddy/skills/pixel-office/` |
| Antigravity（Google） | `~/.gemini/config/skills/pixel-office/` |
| OpenBot | `~/.agents/skills/pixel-office/（或工作区 `.agents/skills/`）` |
| DeepSeek Harness（dsh） | `~/.dsh/skills/pixel-office/（或 `$DSH_HOME/skills/`）` |
| Cursor | `~/.cursor/skills/pixel-office/` |
| Gemini CLI | `~/.gemini/skills/pixel-office/` |
| Qwen Code | `~/.qwen/skills/pixel-office/` |
| Qoder / Qoder CN | `~/.qoder/skills/pixel-office/（未核实，以其官方文档为准）` |
| OpenCode | `~/.config/opencode/skills/pixel-office/` |
| Cline | `~/.cline/skills/pixel-office/` |
| TRAE | `~/.trae/skills/pixel-office/（国内版 `~/.trae-cn/skills/`）` |
| Kimi Code | `~/.kimi-code/skills/pixel-office/` |
| GitHub Copilot | `~/.copilot/skills/pixel-office/` |
| 其他 / 通用 SKILL.md agent | `其技能目录；不确定时 `~/.agents/skills/pixel-office/`` |

技能目录以各工具官方文档为准（2026-12-28 查证）；不在表里的工具选向导「其他/通用」自定义 tool 名即可。

## 安装步骤（以 Claude Code 为例，其他客户端换目录）

推荐从技能仓库安装（仓库根目录即技能包）。仓库地址以控制台接入向导生成的
指令为准；官方仓库只是默认示例，自建部署可换成自己的 fork：

```bash
git clone <技能仓库地址> ~/.claude/skills/pixel-office
# 官方仓库（默认示例）：https://github.com/alvindingpeng/pixel-office-skill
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
   项目目录，并确认「Hub 服务器」区块（服务器名称/地区/对外地址/技能仓库），
   生成一次性验证 token 与可复制的安装指令。
2. 把指令整段粘贴给目标 agent，它会自己从技能仓库装技能并用 token join 上线；
   向导会实时显示接入状态。
3. 在控制台派活并批准，agent 用 wait 领到任务后开工；
   执行中的危险动作会弹到控制台等你批准。

令牌保存在 `~/.pixel-office/config.json`（0600），配对码只用一次，
之后 join 不再需要配对码。吊销某台机器在控制台机器列表里点「吊销」。

## 自建 Hub 接入（技能与服务器解耦）

技能包不内置任何固定 Hub 服务器，同一份技能可以接入任何人自建的 Hub：
接入哪个服务器完全由控制台向导生成的指令决定（指令开头有「Hub 服务器信息」
段：名称/地区/地址/技能仓库，`join --hub` 用指令里的地址）。
自建者部署自己的 Hub 后，在控制台「⚙️ 服务器设置」或环境变量
`HUB_PUBLIC_URL` / `HUB_NAME` / `HUB_REGION` / `HUB_SKILL_REPO_URL`
里填自己的对外地址与技能仓库（可 fork 本仓库后填 fork 地址），
向导生成的指令就会自动指向你的服务器，技能本身不用改。
换服务器时让 agent 用新指令重新 join 即可，旧令牌在原控制台吊销。
