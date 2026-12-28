---
name: pixel-office
description: 接入像素 Agent 办公室控制台接活。当用户说「接入办公室」「上线接活」「去办公室领任务」「下线」等时使用：通过 scripts/office.py 向控制台注册本机工位，领控制台批准过的任务，工作中上报进度，危险动作先请求控制台批准，可把子任务转交给其他工位、评审其他 agent 的任务，worktree 隔离任务在独立分支里改并可自动建 PR，完成后上报结果与 git diff 摘要。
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

- **接入 = 在前台持续运行 `serve` 领活，这是接入的全部意义。**
  确切命令（工具名按你所在的客户端填，如 codex）：
  `python3 <skill>/scripts/office.py serve --tool codex`
  （首次接入带向导指令给的参数：`serve --hub <Hub地址> --code <配对码> --machine <机器名> --region <地区> --tool codex --roots <目录>`。）
  **这条命令未返回前不要结束回合、不要停下来向用户汇报「已上线」**——
  它内部自动上线、保持心跳、持续等待，领到控制台批准的任务才返回。
  你不在这个前台循环里，控制台派的任务就一直排队、无人领取，
  用户只能看到「排队中」；只跑一次 join/status 就结束是最常见的错误。
  正确循环：`serve`（等到任务返回）→ 执行并上报 → `complete`/`fail` →
  **立即再次 `serve`**。唯一例外：用户明确说「下线 / 停止 / 不用接活了」
  才运行 `leave` 退出循环。若你的客户端把长命令放后台会话运行，
  必须持续轮询该会话直到它返回任务，不能放着不管就结束回合。
- **没有控制台批准的任务，不许开工。** 只能执行 `wait` 领到的任务；
  `wait` 领不到（超时）不要自己找活干，也不要结束会话——立即再次 `wait` 继续等。
- **危险动作必须先 `request-approval` 等控制台批准**，包括但不限于：
  删文件、git push、部署/发布、安装软件包、改白名单目录之外的文件、
  改系统配置、对外发消息。审批被拒（退出码 4）**不许绕过、不许换个方式偷偷做**，
  换方案或向用户说明。审批超时（退出码 2）同样不许先做。
  唯一预批准例外：隔离任务勾选了 `create_pr` 时，push 该任务的 `office/<短id>`
  分支并创建 PR 已由任务勾选预批准，由 complete 脚本自动执行，不必再
  request-approval（见下条）；其他分支的 push/PR 仍须审批。
- 只在任务指定的 `cwd`（且在 join 声明的目录白名单内）工作。
- **worktree 隔离任务（`isolation="worktree"`）只在 worktree 内改。**
  serve/wait 领到这类任务时脚本已自动建好（或复用重试任务的）git worktree：
  分支 `office/<任务短id>`、路径为仓库根同级 `<仓库名>-wt-<短id>`，返回的
  `cwd` 已改写为 worktree 内实际目录（`original_cwd` 是主仓库原目录，
  `branch`/`worktree_path`/`base_branch` 在 task_file 里），prompt 末尾附隔离说明。
  只在该 `cwd` 内修改文件，**不要动主仓库（original_cwd）的任何文件与分支，
  不要 merge 回主分支，不要删除 worktree/分支**——清理与合并由控制台统一处理。
  完成后 `complete` 上报即可：脚本会自动把未提交改动 commit 到 office 分支
  并上报 diff 全文（你也可以先自行 commit 到该分支）；`fail` 时脚本也会上报
  branch/worktree_path 便于控制台清理。
  `create_pr=true` 已预批准该分支 push+建 PR（complete 脚本自动执行，
  不要自己重复 push/建 PR；已手动建好 PR 时用 `complete --pr-url <URL>` 上报，
  优先于自动建 PR）；自动建 PR 失败（无 remote/gh 未装未登录/push 被拒）时
  脚本写 `pr_note` 说明降级原因、任务仍 complete，**不要假装建了 PR**，
  summary 里如实提一句。`create_pr=false`（未勾选）时不许 push/建 PR，
  确需 push/PR 必须先 `request-approval`。
  **worktree 创建失败（非 git 仓库/base 分支不存在/路径冲突）已由脚本直接
  fail 上报**：serve 会继续领下一任务，wait 返回 `task_failed:true`；
  这时**绝不要在原目录继续执行该任务**，回到 serve/wait 领新任务即可。
- **任务原文以文件为准，终端乱码不许放弃任务。** serve/wait 领到任务时输出含
  `task_file`（`~/.pixel-office/current-task-<工具名>.json`，UTF-8），
  prompt/cwd 以该文件内容为准；stdout JSON 已做 ASCII 转义，解析后即还原中文。
  终端里看到乱码是代码页问题，读 task_file，不要猜、不要以乱码为由 fail。
- **complete 必须写清结果本身，fail 必须写清原因。** `--summary` 写用户要的答案
  （查天气就把天气写进去），不要只写「已完成」；无 summary 脚本会本地拒绝。
  中文长文本先写 UTF-8 文件，再用 `--summary-file` / `--reason-file` / `--text-file` 传，
  避免在 GBK 等终端里传中文参数乱码。
- 不要把配置里的令牌打印、提交到仓库或发给任何人。
- **本地任务必须先上报活动，别忘记 idle——这是铁律，不是可选项。**
  任何工具的 agent 开始用户在本地会话直接交代的任务（不是控制台派活）前，
  必须先 `activity --state working --title "<一句话>"`，结束或等用户回复时
  `activity --state idle`——只报 working 不报 idle，工位小人会一直显示忙碌；
  不报 working，小人一直显示空闲，用户会以为你没在干活。
  钩子（install-hooks）只是自动层：**没装钩子、或不确定装没装/生没生效，
  就手动报**，不要假设钩子会替你报。`serve` 领活循环期间用户在同一会话
  交代本地任务，同样要先 activity 上报再动手、做完报 idle 再回 serve。
  判断依据：join/status 输出的 `hooks_installed`（true=已装）与
  `last_activity_report_at`（上次成功上报时间）；`hooks_installed=false`
  时按输出里的 `activity_hint` 给的确切命令装钩子，装好前手动报兜底；
  `hooks_installed=null` 是工具不支持钩子，永远手动报。
  activity 只是状态展示，不代替控制台任务的 report/complete，也不是接活通道。
- **转交（handoff）要写清上下文与期望产出。** 对方 agent 看不到你的会话：
  prompt 里写清背景、目标、输入材料在哪、期望产出长什么样、不要做什么。
  转交有深度与数量上限（默认深度 2、同任务子任务 5 个），超限会被拒——
  不要无限拆分，能自己做完的不要转交。转交后子任务默认等控制台审批，
  结果回传到你任务的 `child_results`：**等待期间保持 serve/report 轮询
  `status` 看 child_results，全部回传前不要 complete 父任务**（除非你决定
  不等并在 summary 里说明）。子任务失败不会自动失败你的任务，
  读回传结果后由你决定重试、自己补做还是 fail。
- **评审（review）给具体可执行的意见。** 领到评审任务（`review_of` 非空）
  只读评审、不改文件：能实地核查就核查，意见指出文件/位置/期望改法，
  不要泛泛而谈。先 `review` 提交结论（approve/changes），再 complete
  评审任务。收到返工任务（`review_round` ≥ 1）先读 prompt 里的评审意见，
  逐条处理，complete 的 summary 说明每条意见如何处理。
  评审 prompt 含 PR 链接时，本机有 `gh` 可用 `gh pr view/diff/checks <链接>`
  只读辅助核查；`gh pr comment` 属对外发消息，除非 prompt 明确要求在 PR 上
  留言，否则先 `request-approval`。无论是否用 gh，verdict 仍必须走
  `office.py review` 提交，不要只在 PR 上留言代替评审结论。
- **产物文件用 --attach 上报，不要只报路径。** 生成了报告、图片、数据文件、
  日志等产物时，complete/fail/report 带 `--attach <文件>`（可多次）把文件本身
  上传到控制台，用户在任务卡/看板上直接预览下载；只在 summary 里写本地路径
  用户拿不到。单文件/单任务有大小上限（默认 20MB/50MB），超限会明确报错，
  压缩或拆分后再传。任务带输入附件时 serve 领活会自动下载到
  `~/.pixel-office/attachments/<task_id>/`，task_file 里 `local_attachments`
  给出本地路径清单，先读附件再动手。
- **任务可能带执行超时，超时作废后立即停手。** task_file 里 `timeout_sec`
  非空表示从领取起限时；超时后控制台把任务标记失败作废，你下一次
  report/complete 会收到明确的「已超时作废」错误（退出码非 0）。收到后
  **立即停止该任务的一切工作，不要重试上报、不要继续改文件**，直接回到
  `serve` 领新任务（控制台可能已自动生成重试任务）。执行长任务时定期
  `report` 进度，避免被判无进度疑似中断。
- **流水线任务的 summary 会传给下一步。** 任务带 `pipeline_id` 时，
  你的 `--summary` 会作为 `{{prev.result}}` 注入下一步 prompt，
  写清结果本身和下一步需要的关键信息，不要只写「已完成」。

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

首次接入一条命令完成上线+领活（在前台运行，领到任务才返回）：

```bash
python3 <skill>/scripts/office.py serve \
  --hub <你的Hub地址，取自接入指令> \
  --code <配对码> --machine <机器名> --region <地区> \
  --tool <工具名> --roots <允许工作的目录，逗号分隔>
```

之后每次接活直接 `serve --tool <工具名>`（Hub 地址与令牌已保存在
`~/.pixel-office/config.json`；换 Hub 服务器时用新指令重新 serve 并带 `--hub <新地址>`）。
首次接入若没传 `--hub` 且本地无已保存地址，脚本会报错——这时向用户索取
控制台向导生成的接入指令，不要编造或套用示例地址。
serve 上线时会启动后台心跳并自检（输出含 `heartbeat_pid`、
`heartbeat_alive`、`heartbeat_healthy`），控制台里你的工位亮起；
随后持续前台等待领活。**命令未返回前不要结束回合。**

### 2. 领任务（serve 内部自动循环，你只需等它返回）

- 领到任务：serve 返回含 `task`（id、cwd、mode、prompt）与 `task_file`。
  这是控制台已批准的任务，可以开工；prompt/cwd 以 task_file（UTF-8）为准。
- 隔离任务（`isolation="worktree"`）：task 的 `cwd` 已是脚本建好的 worktree
  内目录，另有 `original_cwd`/`branch`/`worktree_path`/`base_branch`/`create_pr`
  字段，prompt 末尾有隔离说明段——只在该 cwd 改，不要动主仓库（见铁律）。
  worktree 创建失败时脚本已 fail 该任务：serve 自动继续领下一任务，
  wait 返回 `{"ok":false,"task_failed":true,...}`，不要在原目录执行。
- serve 默认无限等待（内部自动处理超时重等、断线重试、心跳死亡重启），
  不需要你自己编排 wait 循环。单独的 `wait --tool <工具名>`（默认等 600 秒）
  仅作调试用；用它时超时（退出码 2）必须立即再次 wait。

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
python3 <skill>/scripts/office.py complete --tool <工具名> --summary "金边今日晴到局部多云，最高30°C、最低23°C，降雨概率低"
# 中文长结果：先把结果写进 UTF-8 文件，再传文件（防终端编码乱码）
python3 <skill>/scripts/office.py complete --tool <工具名> --summary-file <结果文件>
python3 <skill>/scripts/office.py fail --tool <工具名> --reason "依赖服务连不上，无法验证"
```

`--summary` 必填且必须是结果本身（用户在控制台任务卡上看的就是它），
只写「已完成」等于没汇报；`fail` 的 `--reason` 同样必填。
complete 会自动附 `git diff --stat` 摘要和变更文件列表。
隔离任务 complete 时脚本自动收尾：未提交改动 commit 到 `office/<短id>` 分支、
上报 diff 全文（截断 100000 字符）与 branch/worktree_path；
`create_pr=true` 时自动 push 该分支并用 `gh pr create` 建 PR、上报 `pr_url`
（已预批准，无需 request-approval），失败写 `pr_note` 降级原因、任务仍完成；
已手动建 PR 用 `--pr-url <URL>` 上报（优先于自动）。不要 merge 回主分支、
不要删 worktree，控制台统一处理。隔离任务 fail 时脚本同样上报
branch/worktree_path 便于控制台清理。
有产物文件时带 `--attach` 上传（可多次），如
`complete --tool <工具名> --summary-file <结果文件> --attach report.md --attach chart.png`；
report 途中也可 `--attach` 先交中间产物。附件上传失败时 complete 不会上报，
修好后重试同一命令。

**用量上报（尽量报，不知道就留空，绝不编造）：** complete/fail/report 都可带
`--model <模型名> --tokens-in <非缓存输入> --tokens-out <输出>
--tokens-cached <缓存命中输入> --cost-usd <美元>`。能从自身上下文、客户端
用量显示或工具输出得知就报（如模型名通常知道）；token 数得不到确切值就只报
模型名或全部留空，不要估算凑数——控制台按价格表折算的是「等值成本」估算，
编造的 token 会污染预算判断。执行中 report 带累计用量，任务卡会实时显示。
上报后**立即再次 `serve --tool <工具名>` 领下一个任务**，不要结束会话汇报；
只有用户明确说下线/停止才退出循环。

### 6. 转交子任务给其他工位（handoff）

执行中需要另一台机器/工具帮忙时（对方有你没有的目录、工具或环境），
把子任务转交过去。目标机器名与控制台工位名一致（或用机器 id）：

```bash
python3 <skill>/scripts/office.py handoff --tool <工具名> \
  --to-machine <目标机器名或id> --to-tool <目标工具，可选> \
  --prompt-file <子任务说明文件> --cwd <目标机器上的目录，可选> --mode write
```

`--prompt` 必须写清上下文、目标与期望产出（对方看不到你的会话），
中文长文本用 `--prompt-file`。子任务默认待控制台审批（已通知用户），
返回 `child_task_id` 与 `status`（queued=已排队，pending_approval=待审批）。
转交后你的任务 `waiting_subtask=true`：保持 serve/report 轮询
`status`，子任务终态结果回传到 `child_results`（status 输出含
`waiting_subtask` 与 `child_results_summary`），全部回传后
`waiting_subtask` 自动复位。全部回传前不要 complete 父任务。
深度/数量超限会被拒并说明原因，不要绕过。

### 7. 评审其他 agent 的任务（review）

任务带 `review_of` 就是评审任务：prompt 里有原任务内容、执行结果与
diff 摘要（原任务建了 PR 时 prompt 里还会带 PR 链接，本机有 `gh` 可用
`gh pr view/diff/checks <链接>` 辅助核查；`gh pr comment` 除非 prompt
明确要求否则先 request-approval，verdict 仍走下面的 review 命令）。
只读评审，不要修改文件。先提交结论，再 complete 评审任务：

```bash
# 通过
python3 <skill>/scripts/office.py review --tool <工具名> --verdict approve --comment "核查通过的理由"
# 要求返工（意见必须具体可执行：文件/位置/期望改法）
python3 <skill>/scripts/office.py review --tool <工具名> --verdict changes --comment-file <意见文件>
# 然后 complete 本评审任务，summary 写结论本身
python3 <skill>/scripts/office.py complete --tool <工具名> --summary "评审结论：……"
```

approve 后原任务最终完成（流水线推进下一步）；changes 会自动生成
返工任务回原工位（带你的意见），返工完成后再送评审，轮次有上限。
你自己领到返工任务（`review_round` ≥ 1）时，先读 prompt 里的评审
意见逐条处理，summary 说明每条如何处理。

### 8. 下线（用户说「下线」时）

```bash
python3 <skill>/scripts/office.py leave --tool <工具名>
```

### 查看状态

```bash
python3 <skill>/scripts/office.py status --tool <工具名>
```

### 9. 本地活动上报（用户直接交代的本地任务）

控制台派活之外，用户在本地会话直接交代的任务也要让工位小人动起来，
否则控制台里你一直是空闲、看不出在忙什么。`serve` 领活循环期间用户在
同一会话交代本地任务也一样：先上报 working，做完报 idle，再回 serve。
开始本地任务前先看 join/status 的自检字段：`hooks_installed`
（true 已装 / false 未装 / null 工具不支持钩子）与
`last_activity_report_at`（上次成功上报时间，null=从未报过）；
false 时按 `activity_hint` 的确切命令装钩子，null 时永远手动报。

```bash
# 开始本地任务：一句话说清在做什么（中文长标题用 --title-file 传 UTF-8 文件）
python3 <skill>/scripts/office.py activity --tool <工具名> --state working --title "修复登录页报错"
# 任务结束、或停下来等用户回复时
python3 <skill>/scripts/office.py activity --tool <工具名> --state idle
```

- `working` 必须带 `--title`（截断 120 字），`--project <目录>` 可选
  （默认当前目录），`--detail-file` 可带补充摘要。未 join（无令牌）会
  明确报错，先按接入指令 join 上线。
- **不要忘记 idle**：任务做完、失败停下、或等用户确认时都要报 idle，
  否则小人一直显示忙碌。
- **钩子只是自动层，没装/不确定就手动报**：`install-hooks --tool <工具名>`
  把钩子写进客户端配置后，每轮对话开始/结束自动上报 working/idle
  （支持的工具与配置位置见 INSTALL.md）。但钩子装了不等于生效（见下面
  生效条件清单）：**不确定钩子装没装、生没生效时，先手动 activity 上报
  兜底**，不要赌钩子。确认钩子已生效（status 的 `hooks_installed=true`
  且 `last_activity_report_at` 随每轮对话更新）后才不用手动报，避免重复覆盖。
  用户让你装/卸钩子时运行 `install-hooks --tool <工具名>` /
  `install-hooks --tool <工具名> --uninstall`（幂等、自动备份原配置）。
- **各工具装钩子生效条件清单**（装完不满足条件 = 不上报，小人一直空闲）：
  - Codex：装完必须在 CLI 里运行 `/hooks` 审查并信任新钩子才生效。
  - WorkBuddy：改配置后必须**完全重启客户端**才加载钩子——
    「装了钩子但 activity 一直 null」最常见原因就是没重启。
  - Antigravity：新开会话后生效。
  - DeepSeek Harness（dsh）：本体无内置 hooks，靠第一方桥包
    `@deepseek-ai/dsh-hooks-claude-code`（install-hooks 已把挂载块写进各
    profile 的 `cordis.patch.yml`，钩子写 `~/.dsh/pixel-office/hooks.json`）
    或社区插件 dsh-hooks-plugin（读 `~/.dsh/hooks.json`，install-hooks 也已写），
    二选一存在即可；**重启 dsh 会话/服务后生效**，桥包未随 dsh 安装时需先装
    （如 `dsh plugin --profile <profile> add @deepseek-ai/dsh-hooks-claude-code`）。
    命令 `--tool dsh`（`deepseek`/`deepseek-harness` 别名互认，注册名 deepseek 也可）。
  - Claude Code / CodeBuddy / Qwen / Gemini / Cursor：新开会话后生效。
  - 其他工具（OpenBot/OpenCode/Cline/TRAE/Kimi/Copilot/Qoder 等）：无钩子，
    永远手动 activity 上报（或靠 Bridge watch 旁观）。
- **隐私**：只上报标题摘要，不上报对话全文、代码或密钥。手动标题自己
  概括成一句话，不要把用户原话整段贴进去，更不要带密码/token；
  钩子模式自动取 prompt 前 60 字作标题（同样会发到 Hub），用户介意时
  卸掉钩子改手动上报。
- activity 只是本地状态展示：控制台任务仍走 serve/report/complete，
  不要用 activity 代替任务上报，也不要因为报了 working 就开工做
  未经控制台批准的办公室任务。

## 说明

- 多台机器/多地区：每台电脑、每个客户端各装一份技能各 join 一次，
  控制台里自动多一层楼/一个工位，任务只发给指定工位。
- 断线：心跳和 wait 会自动重连；Hub 多入口在 join 时用多个 `--hub` 传入，
  脚本按序故障切换。排查「工位离线/任务排队」先运行 `status`：输出含本地
  心跳进程是否存活（`heartbeat_alive`）与最近心跳结果，心跳状态文件在
  `~/.pixel-office/heartbeat-<工具名>.json`；心跳死了就重新 `join` 并进入 wait 循环。
- 配置与令牌在 `~/.pixel-office/config.json`（权限 0600），不要外传。

## 附：MCP 接入（把办公室当工具给其他 agent）

Hub 暴露 MCP server 端点 `POST {Hub地址}/mcp`（Streamable HTTP），
任何 MCP 客户端都能调用办公室工具：`office_list_machines`（查机器）、
`office_dispatch_task`（派活，默认等主人批准）、`office_get_task` /
`office_list_tasks`（查任务）、`office_cancel_task`、`office_list_pipelines` /
`office_start_pipeline`、`office_get_usage`、`office_list_templates`。
没有审批工具——审批权只在主人手里。

接入：主人在控制台「⚙️ 服务器设置 → 🔌 MCP 接入」生成 Token
（只读/可派活两档），按设置页给的片段配置客户端（Claude Code /
Codex / Cursor / 通用远程 HTTP）。不支持远程 MCP 的客户端用本技能包的
本地 stdio 桥：

```bash
PIXEL_OFFICE_HUB=<Hub地址> PIXEL_OFFICE_MCP_TOKEN=<Token> \
  python3 <skill>/scripts/mcp-bridge.py
```

注意：MCP 派活与你在办公室领活是两条通道——MCP 是「别人派活进办公室」，
本技能是「你作为工位领活执行」。不要用 MCP 给自己派活再自己领。
