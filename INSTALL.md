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

## 本地活动上报（手动 activity / 钩子自动上报）

控制台派活之外，用户在本地会话直接交代的任务也可以上报到工位
（小人显示忙碌+任务标题）。前提：该工具已 join 上线
（`~/.pixel-office/config.json` 里有令牌），未 join 时 activity 会报错提示先 join。

手动上报（任何工具都能用）：

```bash
python3 <技能目录>/scripts/office.py activity --tool claude --state working --title "修复登录页报错"
python3 <技能目录>/scripts/office.py activity --tool claude --state idle   # 结束/等用户时，别忘记
```

`working` 必须带 `--title`（一句话摘要，截断 120 字；中文可用 `--title-file` 传 UTF-8 文件），
`--project <目录>` 可选（默认当前目录），`--detail-file` 可带补充摘要。
只上报标题摘要，不上报对话全文/代码/密钥。

### 钩子自动上报（推荐，装一次）

```bash
python3 <技能目录>/scripts/office.py install-hooks --tool claude    # 安装
python3 <技能目录>/scripts/office.py install-hooks --tool claude --uninstall  # 卸载
```

install-hooks 把钩子写进对应客户端的用户级配置：每轮用户提交任务时自动上报
`working`（标题取 prompt 前 60 字——注意这段摘录会发到 Hub，介意就别装钩子、改手动上报），
一轮结束自动上报 `idle`。写入前自动备份原配置为 `<配置文件>.bak-<时间>`，
幂等（重复运行不重复添加；技能搬家/更新后重跑会更新脚本路径），
保留配置里的其他设置与已有钩子；`--uninstall` 只移除本技能写入的条目。
钩子命令本身快速返回、失败静默（Hub 不通/未 join 都不阻塞 agent）。

各工具钩子支持情况（2026-12-28 查各官方文档；未真机逐个验证，以客户端实际版本为准）：

| 工具 | 钩子机制 | 配置文件（用户级） | 开始/结束事件 | install-hooks |
|---|---|---|---|---|
| Claude Code | 官方 hooks，stdin 传 JSON（`prompt`/`cwd` 字段） | `~/.claude/settings.json` | `UserPromptSubmit` / `Stop` | ✅ `--tool claude` |
| Codex | 官方 hooks（默认开）+ `notify` 程序（仅回合结束） | `~/.codex/hooks.json`（或 `$CODEX_HOME/hooks.json`） | `UserPromptSubmit` / `Stop` | ✅ `--tool codex`，装完须在 CLI 里 `/hooks` 审查信任新钩子才生效 |
| WorkBuddy（桌面版） | 与 Claude Code 同构的 hooks（同源 CodeBuddy CLI 官方文档有载；桌面版为社区实测、非官方承诺） | `~/.workbuddy/settings.json` | `UserPromptSubmit` / `Stop` | ✅ `--tool workbuddy`，改配置后须完全重启客户端 |
| CodeBuddy CLI | 官方 hooks（Beta），Claude 同构 | `~/.codebuddy/settings.json` | `UserPromptSubmit` / `Stop` | ✅ `--tool codebuddy` |
| Qwen Code | 官方 hooks，Claude 同构 | `~/.qwen/settings.json` | `UserPromptSubmit` / `Stop` | ✅ `--tool qwen` |
| Gemini CLI | 官方 hooks，事件名不同、timeout 单位毫秒 | `~/.gemini/settings.json` | `BeforeAgent` / `AfterAgent` | ✅ `--tool gemini` |
| Cursor | 官方 hooks，扁平条目 | `~/.cursor/hooks.json` | `beforeSubmitPrompt` / `stop` | ✅ `--tool cursor` |
| Antigravity | 官方 hooks.json（命名组）；无 prompt 提交事件 | `~/.gemini/config/hooks.json` | `PreInvocation`（每次调模型前，一轮可多次）/ `Stop` | ✅ `--tool antigravity`，新开会话生效 |
| DeepSeek Harness（dsh） | 本体无内置 hooks；第一方桥包 `@deepseek-ai/dsh-hooks-claude-code` 在 profile 的 `cordis.patch.yml` 里 bare insert 挂载（`id`/`name`/`config.configPath` 指向 CC 形状 hooks JSON），或社区插件 dsh-hooks-plugin 读全局 hooks.json | `~/.dsh/hooks.json`（社区插件）+ `~/.dsh/pixel-office/hooks.json` 与 `~/.dsh/profiles/*/cordis.patch.yml` 挂载块（第一方桥）；`$DSH_HOME` 优先于 `~/.dsh` | `UserPromptSubmit` / `Stop`（`PreCompact`/`PostToolUseFailure`/`SessionEnd` 不能桥接，本技能不用） | ✅ `--tool dsh`（`deepseek`/`deepseek-harness` 别名互认），双写两条路；重启 dsh 会话/服务后生效，桥包未随 dsh 安装需先装桥包（或社区插件）二选一 |
| 其他工具 | 未查证/无钩子 | — | — | ❌ install-hooks 会明确报错；用手动 `activity`，或靠 Bridge watch 监测本地会话 |

说明：

- Codex 另有 `notify` 机制（`~/.codex/config.toml` 顶层 `notify = [...]`，仅
  `agent-turn-complete` 一个事件、JSON 以命令行参数传入、只能配一个程序）。
  本技能不用它装钩子（没有「开始」事件、且会占用用户唯一的 notify 位），
  用官方 hooks 实现开始+结束双向报；`office.py hook` 本身兼容 notify 的参数传 JSON 方式。
- 钩子只是自动层：没装钩子、或不确定装没装/生没生效时，本地任务开始前
  必须先手动 `activity` 上报 working、结束报 idle 兜底，不要假设钩子会替你报。
  确认钩子已生效后才不用手动报，避免重复上报互相覆盖。
  join/status 输出含自检字段：`hooks_installed`（true 已装 / false 未装或不完整 /
  null 工具不支持钩子）、`last_activity_report_at`（上次成功上报时间）、
  未装时 `activity_hint` 给确切的 install-hooks 命令。
- 各工具生效条件：Codex 须 `/hooks` 审查信任；WorkBuddy 须完全重启客户端
  （「装了钩子但 activity 一直 null」最常见原因就是没重启）；Antigravity 新开会话；
  dsh 须重启会话/服务且桥包（或社区插件）存在；Claude/CodeBuddy/Qwen/Gemini/Cursor
  新开会话生效。
- dsh 细节：install-hooks 双写 `~/.dsh/hooks.json`（合并现有、保留其他钩子）与
  `~/.dsh/pixel-office/hooks.json`（仅本技能钩子），并把带标记注释的 bare insert
  挂载块（`id: pixel-office-hooks`）写进每个已存在 profile 的 `cordis.patch.yml`
  （幂等、自动备份）；没有 profiles 目录时创建 `profiles/web/cordis.patch.yml`
  并在输出 message 里说明，实际 profile 不是 web 时在该 profile 出现后重跑一次。
  `--uninstall` 三处一并移除。桥包未随 dsh 安装时先装：
  `dsh plugin --profile <profile> add @deepseek-ai/dsh-hooks-claude-code`
  （或装社区 dsh-hooks-plugin 读 `~/.dsh/hooks.json`），然后重启 dsh 会话/服务。
- 钩子命令里写的是安装时本技能 `scripts/office.py` 的绝对路径与当前 Python 解释器；
  技能目录搬家或换 Python 后重跑一次 `install-hooks` 更新路径即可。
