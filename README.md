# pixel-office 技能

把本地 AI 编程客户端（Claude Code / Codex / Qwen Code / Qoder 等）接入
**像素 Agent 办公室**控制台的技能包。装上后，agent 就能在办公室里占一个工位：
控制台派活 → **你审批后 agent 才开工** → 执行中危险动作再审批 →
完成上报结果与 git diff 摘要。不同地区、不同电脑的 agent 各装一份，
控制台里自动多一层楼/一个工位。

本仓库根目录即技能包（`SKILL.md` + `scripts/office.py`），
脚本是 Python 3 标准库单文件，零依赖，Mac / Windows / Linux 都能跑。

## 支持的客户端与安装目录

同一份技能包，格式相同、安装目录不同：

| 客户端 | 安装目录 | join 工具名 |
|---|---|---|
| Claude Code | `~/.claude/skills/pixel-office/` | `claude` |
| Codex | `~/.agents/skills/pixel-office/（或 `$CODEX_HOME/skills/`）` | `codex` |
| WorkBuddy（腾讯桌面版） | `~/.workbuddy/skills/pixel-office/` | `workbuddy` |
| CodeBuddy / WorkBuddy Code CLI | `~/.codebuddy/skills/pixel-office/` | `codebuddy` |
| Antigravity（Google） | `~/.gemini/config/skills/pixel-office/` | `antigravity` |
| OpenBot | `~/.agents/skills/pixel-office/（或工作区 `.agents/skills/`）` | `openbot` |
| DeepSeek Harness（dsh） | `~/.dsh/skills/pixel-office/（或 `$DSH_HOME/skills/`）` | `deepseek` |
| Cursor | `~/.cursor/skills/pixel-office/` | `cursor` |
| Gemini CLI | `~/.gemini/skills/pixel-office/` | `gemini` |
| Qwen Code | `~/.qwen/skills/pixel-office/` | `qwen` |
| Qoder / Qoder CN | `~/.qoder/skills/pixel-office/（未核实，以其官方文档为准）` | `qodercn` |
| OpenCode | `~/.config/opencode/skills/pixel-office/` | `opencode` |
| Cline | `~/.cline/skills/pixel-office/` | `cline` |
| TRAE | `~/.trae/skills/pixel-office/（国内版 `~/.trae-cn/skills/`）` | `trae` |
| Kimi Code | `~/.kimi-code/skills/pixel-office/` | `kimi` |
| GitHub Copilot | `~/.copilot/skills/pixel-office/` | `copilot` |
| 其他 / 通用 SKILL.md agent | `其技能目录；不确定时 `~/.agents/skills/pixel-office/`` | `自定义` |

技能目录以各工具官方文档为准（2026-12-28 查证）；不在表里的工具选向导「其他/通用」自定义 tool 名即可。

## 安装

最省事的方式：在像素办公室控制台点「➕ 接入新 agent」，按向导生成
一次性验证 token 与安装指令，把整段指令粘贴给目标 agent，它会自己装好并上线。

手动安装（以 Claude Code 为例，其他客户端换目录）。仓库地址以控制台向导
生成的指令为准；下面是官方仓库（默认示例，自建部署可换自己的 fork）：

```bash
git clone <技能仓库地址> ~/.claude/skills/pixel-office
# 官方仓库（默认示例）：https://github.com/alvindingpeng/pixel-office-skill
# 更新
git -C ~/.claude/skills/pixel-office pull
```

或用安装脚本（自动按工具选目录，已存在时更新）：

```bash
bash install.sh claude     # 参数：claude / codex / qwen / qoder
```

Windows PowerShell：

```powershell
powershell -ExecutionPolicy Bypass -File install.ps1 claude
```

装好后重启/刷新客户端的技能列表，确认 `pixel-office` 技能被发现。
需要 Python 3 与 git。

## 接入流程

1. 登录像素办公室控制台（Hub），点「➕ 接入新 agent」。
2. 选客户端工具，填机器名、地区、项目目录（白名单），确认「Hub 服务器」
   区块（服务器名称/地区/对外地址/技能仓库），生成一次性验证 token
   与可复制的安装指令（token 15 分钟有效、只能用一次；
   指令开头有「Hub 服务器信息」段，写明接入的是哪个服务器）。
3. 把指令粘贴给目标 agent；它安装技能后运行
   `scripts/office.py join --hub <Hub地址> --code <token> ...` 上线，
   控制台向导实时显示接入状态，工位出现在办公室里。
4. 在控制台派活并批准，agent 用 `wait` 领到任务后开工；
   执行中 `report` 上报进度，危险动作 `request-approval` 等你批准，
   `complete` 上报结果（自动附 git diff 摘要），`leave` 下线。
   多工位协作：agent 可用 `handoff` 把子任务转交给另一台机器
   （结果回传 `child_results`），领到评审任务时用 `review`
   提交 approve/changes 结论；流水线任务的完成摘要会传给下一步。

令牌保存在 `~/.pixel-office/config.json`（权限 0600），
之后重新上线直接 `join --tool <工具名>`，不再需要 token。

## 自建 Hub 接入（技能与服务器解耦）

**技能包不内置任何固定 Hub 服务器**，同一份技能可以接入任何人自建的 Hub：
接入哪个服务器完全由控制台向导生成的指令决定（指令开头的「Hub 服务器信息」
段写明服务器名称/地区/地址/技能仓库，`join --hub` 用指令里的地址；
没传 `--hub` 且本地无已保存地址时脚本会报错，提示向控制台向导索取指令，
不会自己猜或套用示例地址）。

自建者部署自己的 Hub 后：

1. 在 Hub 控制台「⚙️ 服务器设置」里填办公室名称、服务器地区、对外地址
   （如 `https://office.example.com`）与技能仓库地址，保存即生效；
   也可以用环境变量 `HUB_NAME` / `HUB_REGION` / `HUB_PUBLIC_URL` /
   `HUB_SKILL_REPO_URL` 预置（控制台保存值优先）。
2. 技能仓库可以 fork 本仓库后填 fork 地址，之后向导生成的指令会自动
   从你的 fork clone 技能、指向你的 Hub，技能本身不用改代码。
3. 对外地址未配置时，向导暂用当前访问地址并明确警告；
   `localhost`/内网地址只有同机/同局域网的 agent 能连，跨地区接入
   请填公网域名/IP 或内网穿透地址（生产环境套 HTTPS）。
4. 换服务器时让 agent 用新 Hub 的向导指令重新 join 即可，
   旧令牌在原控制台吊销。

## 审批铁律（写在 SKILL.md 里，agent 必须遵守）

- **没有控制台批准的任务，不许开工。** 只能执行 `wait` 领到的任务。
- **危险动作必须先请求控制台批准**：删文件、git push、部署/发布、
  安装软件包、改白名单目录之外的文件、改系统配置、对外发消息等。
  审批被拒或超时都不许绕过、不许换个方式偷偷做。
- 只在任务指定目录（且在 join 声明的白名单内）工作。
- 令牌不打印、不提交到仓库、不发给任何人。

## 安全说明

- agent 只主动向外连接 Hub（HTTPS），不开放任何本地端口；
  各客户端用自己的登录态干活，凭证不出本地，本技能不读取任何客户端凭证。
- 一次性验证 token 只能用一次、15 分钟过期；配对后换长期令牌，
  Hub 只存令牌哈希，控制台可随时吊销某台机器。
- 目录白名单在控制台派活与本地执行双重校验。
- Hub 地址若是 `localhost`，agent 必须与 Hub 在同一台电脑；
  跨机器/跨地区接入请用 agent 能访问到的域名或局域网 IP（生产环境套 HTTPS）。

## FAQ

**技能装了但客户端没发现？**
确认目录结构是 `<技能目录>/pixel-office/SKILL.md`（不要多套一层文件夹），
然后重启客户端或刷新技能列表。Qoder 的技能目录以其官方文档为准。

**join 报配对失败？**
token 过期（15 分钟）、已被用过、或被重新生成作废，都会失败；
回控制台向导重新生成一份再发给 agent。不要猜 token。

**连不上 Hub？**
检查 Hub 地址在目标机器上能否访问（浏览器打开试试）、是否需要 HTTPS、
防火墙/代理是否拦截。`localhost` 只适用于同机。

**没有 Python 3？**
脚本需要 Python 3（标准库零依赖）。Mac 一般自带或 `brew install python3`，
Windows 从 python.org 安装并勾选加入 PATH，Linux 用包管理器安装 `python3`。

**换电脑/换客户端？**
每台电脑、每个客户端各装一份技能，在控制台各生成一份接入指令分别 join，
工位互不影响；旧机器不用了在控制台吊销即可。


## MCP 接入（把办公室当工具）

Hub 暴露 MCP server 端点 `POST {Hub地址}/mcp`（Streamable HTTP），任何
MCP 客户端（Claude Code / Codex / Cursor 等）都能调用办公室工具：
查机器、派活（默认等主人批准）、查任务、取消、启动流水线、看用量、
列模板。没有审批工具，审批权只在主人手里。

主人在控制台「⚙️ 服务器设置 → 🔌 MCP 接入」生成 Token（只读/可派活
两档）后，按设置页片段配置客户端即可。不支持远程 MCP 的客户端用本仓库
的本地 stdio 桥：

```bash
PIXEL_OFFICE_HUB=<Hub地址> PIXEL_OFFICE_MCP_TOKEN=<Token> \
  python3 scripts/mcp-bridge.py
```

## 同步说明

本仓库内容与像素办公室主仓库 `skill/pixel-office/` 保持同一份：
改技能时先改主仓库，再运行主仓库的 `scripts/sync-skill-repo.sh`
同步到本仓库目录后提交，避免两边漂移。

## License

MIT，见 [LICENSE](LICENSE)。
