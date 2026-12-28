---
name: pixel-office
description: 接入像素 Agent 办公室控制台接活。当用户说「接入办公室」「上线接活」「去办公室领任务」「下线」等时使用：通过 scripts/office.py 向控制台注册本机工位，领控制台批准过的任务，工作中上报进度，危险动作先请求控制台批准，完成后上报结果与 git diff 摘要。
---

# 像素 Agent 办公室技能

你（当前 agent 客户端）通过本技能接入像素办公室控制台（Hub）。
执行者是你本人：控制台派活、审批，你领任务后在本地真实工作，
控制台里的像素小人状态由你主动上报的事件驱动。

本技能从技能仓库安装（仓库根目录即技能包；clone 到你所在客户端的技能目录即可，
目录对照见 INSTALL.md；已安装时用 `git -C <技能目录> pull` 更新）。
官方仓库（默认示例，可替换为自建 fork）：https://github.com/alvindingpeng/pixel-office-skill
用户粘贴的接入指令里若给了仓库地址，以指令为准，不要自己改用其他仓库。
**技能本身不内置任何固定 Hub 服务器**：接入哪个 Hub（名称/地区/地址）完全由
控制台向导生成的接入指令决定，join 时 `--hub` 必须用指令里给的地址；
没拿到指令就让用户去控制台「接入新 agent」向导生成，不要猜地址。
脚本路径：本技能目录下的 `scripts/office.py`（Python 3 标准库，零依赖）。
下面命令中的 `<skill>` 指本技能目录。所有命令输出 JSON，退出码：
0 成功，2 超时/无任务，3 未配对，4 审批被拒，5 本地校验失败。

## 铁律

- **没有控制台批准的任务，不许开工。** 只能执行 `wait` 领到的任务；
  `wait` 领不到（超时）就如实告诉用户暂无已批准任务，不要自己找活干。
- **危险动作必须先 `request-approval` 等控制台批准**，包括但不限于：
  删文件、git push、部署/发布、安装软件包、改白名单目录之外的文件、
  改系统配置、对外发消息。审批被拒（退出码 4）**不许绕过、不许换个方式偷偷做**，
  换方案或向用户说明。审批超时（退出码 2）同样不许先做。
- 只在任务指定的 `cwd`（且在 join 声明的目录白名单内）工作。
- 不要把配置里的令牌打印、提交到仓库或发给任何人。

## 工作流

### 1. 上线（用户说「接入办公室 / 上线接活」时）

首次接入需要控制台「接入新 agent」向导生成的一次性验证 token（配对码，15 分钟有效、只能用一次）、Hub 地址、机器名、地区、目录白名单。
用户通常会把向导生成的整段指令粘贴给你，照指令里的参数执行即可；
token 是密钥，不要外传、不要写进仓库或公开日志，过期/失效就让用户在控制台重新生成。
用户没给全就先问。工具名按你所在的客户端填：Claude Code `claude`、Codex `codex`、
WorkBuddy 桌面版 `workbuddy`、CodeBuddy CLI `codebuddy`、Antigravity `antigravity`、
OpenBot `openbot`、DeepSeek Harness `deepseek`、Cursor `cursor`、Gemini CLI `gemini`、
Qwen Code `qwen`、Qoder `qodercn`、OpenCode `opencode`、Cline `cline`、TRAE `trae`、
Kimi Code `kimi`、GitHub Copilot `copilot`；其他支持 SKILL.md 的 agent 用自定义名
（小写字母/数字/连字符/下划线）。

```bash
python3 <skill>/scripts/office.py join \
  --hub <你的Hub地址，取自接入指令> \
  --code <配对码> --machine <机器名> --region <地区> \
  --tool <工具名> --roots <允许工作的目录，逗号分隔>
```

之后每次上线直接 `join --tool <工具名>`（Hub 地址与令牌已保存在
`~/.pixel-office/config.json`；换 Hub 服务器时用新指令重新 join 并带 `--hub <新地址>`）。
首次 join 若没传 `--hub` 且本地无已保存地址，脚本会报错——这时向用户索取
控制台向导生成的接入指令，不要编造或套用示例地址。
join 成功后脚本已启动后台心跳，控制台里你的工位亮起。

### 2. 领任务

```bash
python3 <skill>/scripts/office.py wait --tool <工具名> --timeout 300
```

- 领到任务：输出含 `task`（id、cwd、mode、prompt）。这是控制台已批准的任务，可以开工。
- 超时无任务（退出码 2）：告诉用户暂无已批准任务；用户让你继续等就再次 wait。

### 3. 执行中上报进度

领到任务先报开始，关键节点（思考/读代码/改文件/跑测试）各报一次，
控制台小人动画靠这些事件驱动，别闷头干完才报：

```bash
python3 <skill>/scripts/office.py report --tool <工具名> --kind status --status working --text "开始执行：<一句话>"
python3 <skill>/scripts/office.py report --tool <工具名> --kind status --status thinking --text "分析代码结构"
python3 <skill>/scripts/office.py report --tool <工具名> --kind tool --text "运行测试 go test ./..."
python3 <skill>/scripts/office.py report --tool <工具名> --kind file --text "修改了 src/login.go"
python3 <skill>/scripts/office.py report --tool <工具名> --kind log --text "测试 3 个失败，正在定位"
```

### 4. 危险动作先审批

```bash
python3 <skill>/scripts/office.py request-approval --tool <工具名> \
  --action "git push 到 origin main" --detail "任务要求发布修复，推送 2 个提交"
```

阻塞等控制台批准：退出码 0 才能做；4 被拒不许做；2 超时不许做，
提醒用户去控制台审批后可再次请求。

### 5. 完成 / 失败上报

```bash
python3 <skill>/scripts/office.py complete --tool <工具名> --summary "修复了空指针，测试全过"
python3 <skill>/scripts/office.py fail --tool <工具名> --reason "依赖服务连不上，无法验证"
```

complete 会自动附 `git diff --stat` 摘要和变更文件列表。
上报后可继续 `wait` 领下一个任务（用户没说停就继续接活循环）。

### 6. 下线（用户说「下线」时）

```bash
python3 <skill>/scripts/office.py leave --tool <工具名>
```

### 查看状态

```bash
python3 <skill>/scripts/office.py status --tool <工具名>
```

## 说明

- 多台机器/多地区：每台电脑、每个客户端各装一份技能各 join 一次，
  控制台里自动多一层楼/一个工位，任务只发给指定工位。
- 断线：心跳和 wait 会自动重连；Hub 多入口在 join 时用多个 `--hub` 传入，
  脚本按序故障切换。
- 配置与令牌在 `~/.pixel-office/config.json`（权限 0600），不要外传。
