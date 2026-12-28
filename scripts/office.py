#!/usr/bin/env python3
"""pixel-office 技能脚本：让 agent 客户端（Codex/Claude/Qoder/Qwen）接入像素办公室控制台。

Python 3 标准库单文件，跨 Mac/Windows/Linux，零依赖。
子命令：serve（推荐：上线+前台持续领活）/ join / wait / report / request-approval / handoff / review / complete / fail / leave / status /
activity（本地活动上报：用户直接交代的本地任务 working/idle）/ hook（供客户端钩子调用，失败静默）/
install-hooks（把钩子写入各客户端配置，--uninstall 移除）
isolation=worktree 任务：领活时自动建/复用 git worktree（office/<短id> 分支）并改写 cwd，
失败直接 fail 上报不退回原目录；complete 自动 commit+diff，create_pr 时 push 并 gh 建 PR（失败写 pr_note 降级）。
退出码：0 成功；1 其他错误；2 超时/无任务；3 未配对；4 审批被拒；5 本地校验失败。
所有输出为 JSON（给 agent 读），不要把令牌打印给用户或写进代码仓库。
"""
import argparse
import copy
import json
import os
import platform
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import uuid
import urllib.request

EXIT_OK, EXIT_ERR, EXIT_TIMEOUT, EXIT_UNPAIRED, EXIT_REJECTED, EXIT_INVALID = 0, 1, 2, 3, 4, 5


def out(obj, code=EXIT_OK):
    # ensure_ascii=True：中文输出为 \uXXXX 转义，Windows GBK 等任意代码页终端都不会乱码，
    # agent 解析 JSON 后自动还原中文。任务原文另以 UTF-8 文件 current-task-<tool>.json 为准。
    print(json.dumps(obj, ensure_ascii=True))
    return code


def read_text_arg(value, file_path, label):
    """中文长文本优先从 UTF-8 文件读，避免 GBK 终端传中文参数乱码。返回 (text, error)。"""
    if file_path:
        try:
            with open(file_path, "r", encoding="utf-8") as f:
                return f.read().strip(), None
        except (OSError, UnicodeDecodeError) as e:
            return None, f"读取 {label} 文件失败（须为 UTF-8 文本）: {e}"
    return (value or "").strip(), None


def current_task_path(tool):
    return os.path.join(home_dir(), f"current-task-{tool}.json")


# ---------- worktree 隔离（isolation="worktree"） ----------

class IsolationError(Exception):
    """隔离准备/收尾失败。branch/worktree_path 已知时带上，便于 fail 上报控制台清理。"""

    def __init__(self, message, branch="", worktree_path=""):
        super().__init__(message)
        self.message = message
        self.branch = branch
        self.worktree_path = worktree_path


def _cmd_env():
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"  # push 等不许卡在交互式凭据提示上
    return env


def run_cmd(argv, cwd=None, timeout=60):
    """跑本地命令（git/gh），返回 CompletedProcess；命令不存在等 OSError 转成失败结果。"""
    try:
        return subprocess.run(argv, cwd=cwd, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout,
                              env=_cmd_env())
    except subprocess.TimeoutExpired as e:
        return subprocess.CompletedProcess(argv, 124, e.stdout or "",
                                           f"命令超时（{timeout}s）: {' '.join(argv)}")
    except OSError as e:
        return subprocess.CompletedProcess(argv, 127, "", str(e))


def run_git(repo, *args, timeout=60):
    argv = ["git"]
    if repo:
        argv += ["-C", repo]
    argv += list(args)
    return run_cmd(argv, timeout=timeout)


def _key_lines(text, max_lines=5, max_chars=1000):
    """stderr 关键行摘要：取最后几行非空行拼接并截断（pr_note/报错用）。"""
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    joined = " | ".join(lines[-max_lines:])
    return joined[:max_chars]


def _norm_path(p):
    return os.path.normcase(os.path.realpath(p))


def _git_out(repo, *args, timeout=60):
    """git 命令成功返回 strip 后 stdout，失败返回 None。"""
    r = run_git(repo, *args, timeout=timeout)
    return r.stdout.strip() if r.returncode == 0 else None


def prepare_worktree(task):
    """isolation=worktree 领任务时建/复用 worktree 并改写 task（cwd/prompt/隔离字段）。

    成功原地修改 task 并返回；失败抛 IsolationError，调用方必须 fail 上报，
    绝不退回原目录执行。重试任务同名 worktree/分支复用，不重置已有改动。
    """
    task_id = str(task.get("id") or "")
    short = task_id[2:] if task_id.startswith("t_") else task_id
    short = re.sub(r"[^A-Za-z0-9._-]", "-", short).strip(".-")
    if not short:
        raise IsolationError(f"隔离任务 id 无法生成分支名: {task_id!r}")
    branch = f"office/{short}"
    original_cwd = (task.get("cwd") or "").strip()
    if not original_cwd:
        raise IsolationError("隔离任务未指定 cwd，无法创建 worktree", branch=branch)
    # 校验 git 仓库；仓库根可能与 cwd 不同（cwd 是子目录）
    r = run_git(original_cwd, "rev-parse", "--show-toplevel", timeout=15)
    if r.returncode != 0 or not r.stdout.strip():
        raise IsolationError(
            f"隔离任务要求 worktree，但 cwd 不是 git 仓库（或目录不存在）: {original_cwd}。"
            f"git rev-parse 报错: {_key_lines(r.stderr) or '无输出'}。"
            "已按隔离失败上报，不在原目录执行。", branch=branch)
    repo_root = os.path.realpath(r.stdout.strip())
    rel = os.path.relpath(os.path.realpath(original_cwd), repo_root)
    if rel.startswith(".." + os.sep) or rel == "..":
        raise IsolationError(f"cwd 不在 git 仓库根内: cwd={original_cwd} repo={repo_root}",
                             branch=branch)
    repo_name = os.path.basename(repo_root)
    if not repo_name:
        raise IsolationError(f"无法从仓库根生成 worktree 路径: {repo_root}", branch=branch)
    worktree_path = os.path.join(os.path.dirname(repo_root), f"{repo_name}-wt-{short}")
    base_branch = (task.get("base_branch") or "").strip()

    def fail(msg):
        return IsolationError(msg, branch=branch, worktree_path=worktree_path)

    # 已注册 worktree 清单：路径 -> 分支（detached 时为 None）
    registered = {}
    branch_checked_out_at = None
    lst = run_git(repo_root, "worktree", "list", "--porcelain", timeout=15)
    if lst.returncode != 0:
        raise fail(f"git worktree list 失败: {_key_lines(lst.stderr)}")
    cur_path = None
    for line in lst.stdout.splitlines():
        if line.startswith("worktree "):
            cur_path = line[len("worktree "):].strip()
            registered[_norm_path(cur_path)] = None
        elif line.startswith("branch ") and cur_path:
            ref = line[len("branch "):].strip()
            name = ref[len("refs/heads/"):] if ref.startswith("refs/heads/") else ref
            registered[_norm_path(cur_path)] = name
            if name == branch:
                branch_checked_out_at = cur_path
    branch_exists = run_git(repo_root, "show-ref", "--verify", "--quiet",
                            f"refs/heads/{branch}", timeout=15).returncode == 0
    path_registered_branch = registered.get(_norm_path(worktree_path), "<未注册>")
    path_exists = os.path.exists(worktree_path)

    reuse = False
    if path_exists:
        if path_registered_branch == branch:
            reuse = True  # 重试任务复用已有 worktree（含未提交改动，不重置）
        elif path_registered_branch == "<未注册>":
            raise fail(f"worktree 路径已存在但不是已注册的 git worktree，拒绝覆盖: {worktree_path}。"
                       "请人工清理该目录后重试任务。")
        else:
            raise fail(f"worktree 路径已被其他分支占用: {worktree_path} 当前分支="
                       f"{path_registered_branch or '(detached HEAD)'}，期望 {branch}。拒绝复用。")
    elif branch_checked_out_at:
        raise fail(f"分支 {branch} 已在其他 worktree 检出: {branch_checked_out_at}，"
                   f"无法再建 {worktree_path}。请人工清理后重试任务。")

    # base 解析：base_branch 非空基于它，否则当前 HEAD；复用时以 merge-base 为 diff 基准
    base_commit = None
    if base_branch:
        base_commit = _git_out(repo_root, "rev-parse", "--verify", "--quiet",
                               f"{base_branch}^{{commit}}", timeout=15)
        if not base_commit:
            raise fail(f"隔离任务的 base 分支不存在: {base_branch}（仓库 {repo_root}）。"
                       "已按隔离失败上报，不在原目录执行。")
    if not reuse:
        if branch_exists:
            # 分支存在但无 worktree：基于已有分支建 worktree
            if not base_commit:
                base_commit = (_git_out(repo_root, "merge-base", branch, "HEAD", timeout=15)
                               or _git_out(repo_root, "rev-parse", "--verify", "--quiet",
                                           f"{branch}^{{commit}}", timeout=15))
            r = run_git(repo_root, "worktree", "add", worktree_path, branch, timeout=120)
        else:
            base_ref = base_branch or "HEAD"
            if not base_commit:
                base_commit = _git_out(repo_root, "rev-parse", "--verify", "--quiet",
                                       "HEAD^{commit}", timeout=15)
                if not base_commit:
                    raise fail(f"仓库尚无任何提交（HEAD 不存在），无法创建 worktree: {repo_root}")
            r = run_git(repo_root, "worktree", "add", worktree_path, "-b", branch, base_ref,
                        timeout=120)
        if r.returncode != 0:
            raise fail(f"git worktree add 失败（{worktree_path}，分支 {branch}，"
                       f"base {base_branch or 'HEAD'}）: {_key_lines(r.stderr) or _key_lines(r.stdout)}。"
                       "已按隔离失败上报，不在原目录执行。")
    elif not base_commit:
        base_commit = (_git_out(repo_root, "merge-base", branch, "HEAD", timeout=15)
                       or _git_out(repo_root, "rev-parse", "--verify", "--quiet",
                                   f"{branch}^{{commit}}", timeout=15) or "")

    # 复核 worktree 真实状态：顶层目录与当前分支必须对得上
    top = _git_out(worktree_path, "rev-parse", "--show-toplevel", timeout=15)
    cur_branch = _git_out(worktree_path, "rev-parse", "--abbrev-ref", "HEAD", timeout=15)
    if not top or _norm_path(top) != _norm_path(worktree_path) or cur_branch != branch:
        raise fail(f"worktree 复核不一致: path={worktree_path} toplevel={top} "
                   f"branch={cur_branch}，期望分支 {branch}。拒绝在该目录执行。")
    work_cwd = worktree_path if rel == "." else os.path.join(worktree_path, rel)
    try:
        os.makedirs(work_cwd, exist_ok=True)  # 子目录在 base 分支上可能不存在
    except OSError as e:
        raise fail(f"无法创建 worktree 内工作目录 {work_cwd}: {e}")

    create_pr = bool(task.get("create_pr"))
    task["original_cwd"] = original_cwd
    task["cwd"] = work_cwd
    task["branch"] = branch
    task["worktree_path"] = worktree_path
    task["base_branch"] = base_branch
    task["base_commit"] = base_commit or ""
    task["create_pr"] = create_pr
    prompt = task.get("prompt") or ""
    if "[像素办公室隔离任务]" not in prompt:
        pr_note = ("本任务已勾选 create_pr：push 该分支并创建 PR 已预批准，由 complete 脚本自动执行，"
                   "无需再 request-approval，也不要自己重复 push/建 PR；"
                   "若你已手动建好 PR，complete 时用 --pr-url <URL> 上报。"
                   if create_pr else
                   "本任务未勾选 create_pr：不要 push、不要建 PR；如确需 push/PR 必须先 request-approval。")
        prompt += (
            "\n\n[像素办公室隔离任务]\n"
            f"- 本任务在 git worktree 内隔离执行：工作目录 {work_cwd}，分支 {branch}，"
            f"worktree {worktree_path}，base {base_branch or '当前 HEAD'}"
            + ("（复用已有 worktree/分支，可能含上次尝试的未提交改动，先 git status 核查）" if reuse else "")
            + "。\n"
            f"- 只在上述 worktree 工作目录内修改文件；原目录 {original_cwd} 是主仓库，"
            "不要在那里改任何文件，不要动主仓库的分支与工作区。\n"
            "- 完成后用 office.py complete 上报：脚本会自动把未提交改动 commit 到 "
            f"{branch} 分支并上报 diff（你也可以先自行 commit 到该分支）。"
            "不要 merge 回主分支，不要删除 worktree/分支，控制台统一处理清理。\n"
            f"- {pr_note}")
        task["prompt"] = prompt
    return task


def report_isolation_failure(cfg, agent, task, err):
    """隔离准备失败时调用 fail 接口上报；返回 (是否上报成功, 上报错误信息)。"""
    body = {"task_id": task.get("id", ""), "final_output": "", "reason": err.message,
            "diff_stat": "", "changed_files": [], "duration_ms": 0,
            "branch": err.branch or task.get("branch") or "",
            "worktree_path": err.worktree_path or task.get("worktree_path") or "",
            "pr_url": "", "pr_note": "", "diff_text": ""}
    try:
        hub_request(cfg, "POST", "/api/skill/fail", body, token=agent.get("token"))
        return True, ""
    except HubError as e:
        return False, e.message


def download_input_attachments(cfg, agent, task):
    """领任务时自动下载控制台下发的输入附件到 ~/.pixel-office/attachments/<task_id>/，
    返回本地清单 [{name,path,size}]（失败条目带 error，不阻断领活）。"""
    atts = [a for a in (task.get("attachments") or []) if a.get("direction") == "input"]
    if not atts:
        return []
    dest_dir = os.path.join(home_dir(), "attachments", task["id"])
    out_list = []
    used = set()
    for a in atts:
        name = os.path.basename((a.get("name") or "file").replace("\\", "/")) or "file"
        base, ext = os.path.splitext(name)
        candidate, i = name, 1
        while candidate in used:
            i += 1
            candidate = f"{base}-{i}{ext}"
        used.add(candidate)
        entry = {"name": a.get("name"), "size": a.get("size")}
        try:
            data = hub_download(cfg, f"/api/skill/attachments/{task['id']}/{a['id']}",
                                token=agent.get("token"))
            os.makedirs(dest_dir, exist_ok=True)
            path = os.path.join(dest_dir, candidate)
            with open(path, "wb") as f:
                f.write(data)
            entry["path"] = path
        except Exception as e:  # 下载失败不阻断领活，清单里标 error 让 agent 知道
            entry["error"] = str(getattr(e, "message", e))
        out_list.append(entry)
    return out_list


def claim_task(cfg, tool, agent, task):
    """领取任务：保存 current_task、下载输入附件，并把任务完整 JSON 以 UTF-8 写文件（prompt/cwd 以文件为准）。

    isolation=worktree 时先建/复用 worktree 并改写 cwd/prompt；失败抛 IsolationError，
    调用方 fail 上报后继续领活，绝不退回原目录执行。
    """
    if (task.get("isolation") or "") == "worktree":
        prepare_worktree(task)
    local_atts = download_input_attachments(cfg, agent, task)
    if local_atts:
        task["local_attachments"] = local_atts
    agent["current_task"] = {"id": task["id"], "cwd": task["cwd"],
                             "started_at": time.time()}
    if (task.get("isolation") or "") == "worktree":
        # 隔离字段双写 config 与 current-task 文件，complete 时任一处都能找回
        agent["current_task"].update({
            "isolation": "worktree", "original_cwd": task.get("original_cwd", ""),
            "branch": task.get("branch", ""), "worktree_path": task.get("worktree_path", ""),
            "base_branch": task.get("base_branch", ""), "base_commit": task.get("base_commit", ""),
            "create_pr": bool(task.get("create_pr"))})
    cfg.setdefault("agents", {})[tool] = agent
    save_config(cfg)
    path = current_task_path(tool)
    try:
        os.makedirs(home_dir(), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(task, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except OSError:
        path = None
    return path


def task_hint(task):
    """领到协作类任务时的额外提示（流水线/转交子任务/评审/返工）。"""
    hints = []
    if task.get("pipeline_id"):
        hints.append(f"这是流水线「{task.get('pipeline_name') or ''}」第 {task.get('pipeline_step')} 步，"
                     "complete 的 --summary 会作为 {{prev.result}} 传给下一步，写清结果本身。")
    if task.get("parent_task_id"):
        hints.append(f"这是 {task.get('handoff_from') or '其他 agent'} 转交的子任务（深度 {task.get('depth', 0)}），"
                     "结果会回传给原 agent，summary 写清产出与关键结论。")
    if task.get("review_of"):
        hints.append("这是评审任务：只读评审不要改文件。先用 review 子命令提交结论"
                     f"（review --task-id {task.get('id')} --verdict approve|changes --comment ...，"
                     "changes 必须给具体可执行意见），再 complete 本评审任务，summary 写结论本身。")
    if task.get("review_round"):
        hints.append(f"这是第 {task['review_round']} 轮返工任务：prompt 里有评审意见，逐条处理，"
                     "complete 的 summary 说明每条意见如何处理；完成后会再次送评审。")
    if task.get("local_attachments"):
        paths = "；".join(a.get("path") or f"{a.get('name')}（下载失败：{a.get('error')}）"
                          for a in task["local_attachments"])
        hints.append(f"本任务带 {len(task['local_attachments'])} 个输入附件，已下载到本地：{paths}。先读附件再动手。")
    if task.get("reviewer_machine_id"):
        hints.append("本任务配了评审：complete 后会自动生成评审任务，评审通过才算最终完成；"
                     "summary 与 diff 要让评审者能核查。")
    if (task.get("isolation") or "") == "worktree":
        hints.append(f"这是 worktree 隔离任务：只在 cwd（{task.get('cwd')}，分支 "
                     f"{task.get('branch')}）内改文件，不要动主仓库 {task.get('original_cwd')}，"
                     "不要 merge 回主分支、不要删 worktree；complete 脚本会自动 commit 并上报 diff"
                     + ("，且 create_pr 已预批准、脚本会自动 push 该分支并建 PR，无需 request-approval。"
                        if task.get("create_pr") else
                        "；未勾选 create_pr，不要 push/建 PR，需要时先 request-approval。"))
    if task.get("review_of") and re.search(r"https?://\S+/pull/\d+", task.get("prompt") or ""):
        hints.append("评审 prompt 含 PR 链接：本机有 gh 时可用 gh pr view/diff/checks <链接> "
                     "辅助核查（只读）；结论仍必须用 office.py review 提交，不要只在 PR 上留言代替 verdict。")
    return (" " + " ".join(hints)) if hints else ""


def home_dir():
    return os.environ.get("PIXEL_OFFICE_HOME") or os.path.join(os.path.expanduser("~"), ".pixel-office")


def config_path():
    return os.path.join(home_dir(), "config.json")


def load_config():
    try:
        with open(config_path(), "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"hub_urls": [], "agents": {}}


def save_config(cfg):
    os.makedirs(home_dir(), exist_ok=True)
    path = config_path()
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)  # Windows 上尽力而为
    except OSError:
        pass


# 工具别名归一：DeepSeek Harness 注册名常用 deepseek，钩子/命令里写 dsh，
# 两边必须互认（install-hooks --tool deepseek/deepseek-harness 都归一为 dsh；
# hook --tool dsh 能找到以 deepseek 注册的 agent，上报 tool 用注册名）。
TOOL_ALIASES = {"deepseek": "dsh", "deepseek-harness": "dsh"}


def normalize_tool(tool):
    name = (tool or "").strip().lower()
    return TOOL_ALIASES.get(name, name)


def tool_alias_names(tool):
    """同一工具的全部等价名（规范名 + 别名），钩子条目识别/匹配用。"""
    canon = normalize_tool(tool)
    return {canon} | {alias for alias, target in TOOL_ALIASES.items() if target == canon}


def pick_agent(cfg, tool):
    agents = cfg.get("agents", {})
    if tool:
        name = (tool or "").strip().lower()
        if name in agents:
            return name, agents[name]
        # 别名容错：--tool dsh 找 deepseek 注册的 agent（反之亦然），
        # 返回注册名，activity 上报的 tool 字段以注册名为准。
        canon = normalize_tool(name)
        for registered, agent in agents.items():
            if normalize_tool(registered) == canon:
                return registered, agent
        return name, None
    if len(agents) == 1:
        name = next(iter(agents))
        return name, agents[name]
    return None, None


class HubError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def hub_request(cfg, method, path, body=None, token=None, timeout=30):
    """多 Hub 入口按序故障切换；成功后把可用入口排到前面。"""
    urls = cfg.get("hub_urls") or []
    if not urls:
        raise HubError(0, "未配置 Hub 地址：技能不内置固定服务器，请按控制台向导生成的指令先 join --hub <Hub地址>")
    last_err = None
    for i, base in enumerate(urls):
        req = urllib.request.Request(
            base.rstrip("/") + path,
            method=method,
            data=json.dumps(body).encode("utf-8") if body is not None else None,
            headers={"Content-Type": "application/json",
                     **({"Authorization": "Bearer " + token} if token else {})},
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8") or "{}")
            if i > 0:
                cfg["hub_urls"] = [base] + [u for u in urls if u != base]
                save_config(cfg)
            return data
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", "replace")
            try:
                msg = json.loads(raw).get("error", raw)
            except ValueError:
                msg = raw
            # 4xx 是业务错误，不切换入口
            raise HubError(e.code, msg)
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            last_err = e
            continue
    raise HubError(0, f"所有 Hub 入口都连不上: {last_err}")


def hub_upload(cfg, path, file_paths, token=None, timeout=120):
    """multipart 上传多个文件（字段名 file）到 Hub，标准库手拼 body。"""
    boundary = "----pixel-office-" + uuid.uuid4().hex
    chunks = []
    for fp in file_paths:
        with open(fp, "rb") as f:
            data = f.read()
        filename = os.path.basename(fp).replace('"', "_")
        chunks.append((f"--{boundary}\r\n"
                       f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
                       "Content-Type: application/octet-stream\r\n\r\n").encode("utf-8"))
        chunks.append(data)
        chunks.append(b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
    body = b"".join(chunks)
    urls = cfg.get("hub_urls") or []
    if not urls:
        raise HubError(0, "未配置 Hub 地址，请先 join")
    last_err = None
    for base in urls:
        req = urllib.request.Request(
            base.rstrip("/") + path, method="POST", data=body,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}",
                     **({"Authorization": "Bearer " + token} if token else {})})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", "replace")
            try:
                msg = json.loads(raw).get("error", raw)
            except ValueError:
                msg = raw
            raise HubError(e.code, msg)
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            last_err = e
            continue
    raise HubError(0, f"所有 Hub 入口都连不上: {last_err}")


def hub_download(cfg, path, token=None, timeout=120):
    """从 Hub 下载文件字节（输入附件）。"""
    urls = cfg.get("hub_urls") or []
    if not urls:
        raise HubError(0, "未配置 Hub 地址，请先 join")
    last_err = None
    for base in urls:
        req = urllib.request.Request(
            base.rstrip("/") + path, method="GET",
            headers={**({"Authorization": "Bearer " + token} if token else {})})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", "replace")
            try:
                msg = json.loads(raw).get("error", raw)
            except ValueError:
                msg = raw
            raise HubError(e.code, msg)
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            last_err = e
            continue
    raise HubError(0, f"所有 Hub 入口都连不上: {last_err}")


def upload_attachments(cfg, agent, task_id, paths):
    """上传产物附件；返回 (已上传清单, error)。文件不存在/超限明确报错。"""
    if not paths:
        return [], None
    if not task_id:
        return None, "--attach 需要当前任务（先 serve 领任务，或用 --task 指定）"
    for fp in paths:
        if not os.path.isfile(fp):
            return None, f"附件文件不存在：{fp}"
    try:
        resp = hub_upload(cfg, f"/api/skill/attachments?task_id={task_id}",
                          paths, token=agent.get("token"))
    except HubError as e:
        return None, f"附件上传失败：{e.message}"
    except OSError as e:
        return None, f"附件读取失败：{e}"
    return resp.get("attachments") or [], None


def require_agent(cfg, tool):
    name, agent = pick_agent(cfg, tool)
    if not agent or not agent.get("token"):
        return None, None, out({"ok": False, "error": "尚未配对，请先运行 join（需要控制台生成的一次性配对码）"}, EXIT_UNPAIRED)
    return name, agent, None


# ---------- 心跳后台进程 ----------

def heartbeat_status_path(tool):
    return os.path.join(home_dir(), f"heartbeat-{tool}.json")


def _now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())


def write_heartbeat_status(tool, **fields):
    """心跳进程把自身状态写到 config 同目录，便于排查在线保持问题。"""
    try:
        os.makedirs(home_dir(), exist_ok=True)
        path = heartbeat_status_path(tool)
        data = {}
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            data = {}
        data.update(fields)
        data["tool"] = tool
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except OSError:
        pass


def read_heartbeat_status(tool):
    try:
        with open(heartbeat_status_path(tool), "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def pid_alive(pid):
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                return False
            try:
                code = ctypes.c_ulong(0)
                if kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return code.value == 259  # STILL_ACTIVE
                return True
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def heartbeat_info(tool, agent=None):
    """本地心跳进程存活与最近结果（status/join 自检共用）。"""
    st = read_heartbeat_status(tool)
    pid = (agent or {}).get("heartbeat_pid") or st.get("pid")
    alive = pid_alive(pid) if pid else False
    age = None
    if st.get("last_ok_at"):
        try:
            age = max(0, int(time.time() - time.mktime(
                time.strptime(st["last_ok_at"], "%Y-%m-%dT%H:%M:%S"))))
        except (ValueError, OverflowError):
            age = None
    if not pid:
        diagnosis = "没有心跳进程记录：尚未 join，或 join 时心跳没启动。运行 serve 重新上线并进入领活循环。"
    elif not alive:
        diagnosis = ("心跳进程已死（疑似随 agent 会话/沙箱进程树被回收，只跳了有限次就停）。"
                     "工位会显示离线、任务排队无人领取。运行 serve 重新上线并在前台持续领活，不要只跑一次 join/status 就结束。")
    elif age is not None and age > 60:
        diagnosis = f"心跳进程存活但最近成功心跳在 {age} 秒前，可能连不上 Hub，看 heartbeat_last_error。"
    else:
        diagnosis = "心跳正常。"
    return {
        "heartbeat_pid": pid,
        "heartbeat_alive": alive,
        "heartbeat_started_at": st.get("started_at"),
        "heartbeat_last_ok_at": st.get("last_ok_at"),
        "heartbeat_last_ok_age_sec": age,
        "heartbeat_last_error_at": st.get("last_error_at"),
        "heartbeat_last_error": st.get("last_error"),
        "heartbeat_diagnosis": diagnosis,
        "heartbeat_status_file": heartbeat_status_path(tool),
    }


def heartbeat_loop(tool):
    interval = float(os.environ.get("PIXEL_OFFICE_HEARTBEAT_SEC", "10"))
    write_heartbeat_status(tool, pid=os.getpid(), started_at=_now_iso(),
                           last_ok_at=None, last_error_at=None, last_error=None)
    while True:
        cfg = load_config()
        _, agent = pick_agent(cfg, tool)
        if not agent or not agent.get("token") or agent.get("left"):
            write_heartbeat_status(tool, pid=os.getpid(), stopped_at=_now_iso(),
                                   last_error="agent 已下线或令牌缺失，心跳退出")
            return 0
        try:
            hub_request(cfg, "POST", "/api/bridge/heartbeat", {}, token=agent["token"], timeout=10)
            write_heartbeat_status(tool, pid=os.getpid(), last_ok_at=_now_iso(), last_error=None)
        except HubError as e:
            write_heartbeat_status(tool, pid=os.getpid(), last_error_at=_now_iso(),
                                   last_error=f"HTTP {e.status}: {e.message}"[:300])
        except Exception as e:  # 心跳进程不能因单次异常退出
            write_heartbeat_status(tool, pid=os.getpid(), last_error_at=_now_iso(),
                                   last_error=str(e)[:300])
        time.sleep(interval)


def start_heartbeat(tool):
    stop_heartbeat(tool)
    argv = [sys.executable, os.path.abspath(__file__), "_heartbeat", "--tool", tool]
    if os.name == "nt":
        # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_BREAKAWAY_FROM_JOB：
        # 脱离父进程的 Job Object，避免 agent 会话/沙箱进程树被回收时心跳被连带杀掉。
        # 部分环境不允许 breakaway（父 Job 未设 BREAKAWAY_OK），失败时回退不带该 flag 重试。
        base = 0x00000008 | 0x00000200
        try:
            proc = subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    stdin=subprocess.DEVNULL, creationflags=base | 0x01000000)
        except OSError:
            proc = subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    stdin=subprocess.DEVNULL, creationflags=base)
    else:
        proc = subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                stdin=subprocess.DEVNULL, start_new_session=True)
    return proc.pid


def stop_heartbeat(tool):
    cfg = load_config()
    _, agent = pick_agent(cfg, tool)
    pid = (agent or {}).get("heartbeat_pid")
    if pid:
        try:
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True)
            else:
                os.kill(int(pid), signal.SIGTERM)
        except (OSError, ValueError):
            pass


# ---------- 子命令 ----------

def cmd_join(args):
    cfg = load_config()
    if args.hub:
        urls = []
        for h in args.hub:
            urls.extend(u.strip() for u in h.split(",") if u.strip())
        cfg["hub_urls"] = urls
    if not cfg.get("hub_urls"):
        # 技能不内置任何默认 Hub 服务器：地址只能来自控制台向导生成的接入指令，
        # 或此前 join 成功后保存在本地 config 的地址。
        return out({"ok": False, "error": "未指定 Hub 地址：技能不内置固定服务器，"
                    "请用控制台「接入新 agent」向导生成的指令执行 join --hub <Hub地址> --code <一次性token>，"
                    "不要自己猜地址"}, EXIT_INVALID)
    tool = (args.tool or "").strip().lower()
    # tool 名不设白名单（新工具随时可接入），只校验格式
    if not tool or len(tool) > 32 or not all(
            c.isascii() and (c.islower() or c.isdigit() or (i > 0 and c in "-_"))
            for i, c in enumerate(tool)):
        return out({"ok": False, "error": "join 需要 --tool <工具名>（如 claude/codex/workbuddy/antigravity/openbot/deepseek，"
                    "或自定义名：小写字母/数字开头，只允许小写字母、数字、连字符、下划线，最长 32）"}, EXIT_INVALID)
    agents = cfg.setdefault("agents", {})
    agent = agents.get(tool, {})
    machine = args.machine or agent.get("machine_name") or socket.gethostname()
    region = args.region or agent.get("region") or ""
    roots = [r.strip() for r in (args.roots or "").split(",") if r.strip()] or agent.get("roots") or [os.getcwd()]
    roots = [os.path.abspath(os.path.expanduser(r)) for r in roots]
    body = {"code": args.code or "", "machine_name": machine, "region": region,
            "tool": tool, "roots": roots,
            "os": platform.system().lower(), "arch": platform.machine()}
    try:
        resp = hub_request(cfg, "POST", "/api/skill/join", body, token=agent.get("token"))
    except HubError as e:
        if e.status in (401, 403):
            return out({"ok": False, "error": f"配对失败: {e.message}。请在控制台生成新的一次性配对码后重试 join --code <码>"}, EXIT_UNPAIRED)
        return out({"ok": False, "error": e.message}, EXIT_ERR)
    agent.update({"machine_id": resp["machine_id"], "machine_name": machine,
                  "region": region, "roots": roots, "left": False})
    if resp.get("token"):
        agent["token"] = resp["token"]
    agents[tool] = agent
    save_config(cfg)
    started = time.time()
    agent["heartbeat_pid"] = start_heartbeat(tool)
    save_config(cfg)
    # 自检心跳进程：存活且在数秒内完成一次成功心跳，才算在线保持正常
    info = heartbeat_info(tool, agent)
    deadline = time.time() + 4
    while time.time() < deadline:
        info = heartbeat_info(tool, agent)
        if not info["heartbeat_alive"]:
            break
        ok_at = info.get("heartbeat_last_ok_at")
        if ok_at:
            try:
                if time.mktime(time.strptime(ok_at, "%Y-%m-%dT%H:%M:%S")) >= started - 1:
                    break
            except (ValueError, OverflowError):
                break
        time.sleep(0.3)
    healthy = bool(info["heartbeat_alive"] and info.get("heartbeat_last_ok_at"))
    act_check = activity_self_check(tool, agent)
    result = {"ok": True, "machine_id": resp["machine_id"], "tool": tool,
                "machine_name": machine, "region": region, "roots": roots,
                **info, "heartbeat_healthy": healthy, **act_check,
                "message": "已上线到像素办公室。**现在必须立即在前台运行 serve 持续领活**（serve --tool <工具名>，领到任务才返回）："
                           "不要 join 完就结束会话汇报，"
                           "否则控制台派的任务会一直排队无人领取。只有用户明确说下线才 leave。"
                           + ("" if healthy else " 警告：心跳进程自检未通过（见 heartbeat_* 字段），"
                              "工位可能很快显示离线；请把 heartbeat_last_error 告诉用户，并保持 serve 前台循环（serve 本身也会保持在线）。")
                           + ((" ⚠️ " + act_check["activity_hint"]) if act_check.get("activity_hint") else "")}
    out(result)
    if getattr(args, "wait", False):
        # join --wait：上线后直接进入前台领活循环，减少 agent 自行编排出错
        args.hub = None
        args.code = None
        args.max_wait = getattr(args, "max_wait", 0)
        return cmd_serve(args)
    return EXIT_OK


def cmd_wait(args):
    cfg = load_config()
    tool, agent, err = require_agent(cfg, args.tool)
    if err is not None:
        return err
    deadline = time.time() + args.timeout
    while True:
        remaining = deadline - time.time()
        if remaining <= 0:
            return out({"ok": True, "task": None, "timeout": True,
                        "next_action": "立即再次运行 wait（同一命令），持续循环领活",
                        "message": "暂无已批准任务。**不要结束会话、不要停下来汇报**：立即再次运行 "
                                   "wait 继续等（控制台随时可能派活，你不在 wait 循环里任务就会一直排队）。"
                                   "只有用户明确说下线/停止才 leave。"}, EXIT_TIMEOUT)
        chunk = min(25, max(1, int(remaining)))
        try:
            resp = hub_request(cfg, "GET", f"/api/skill/wait?timeout={chunk}",
                               token=agent["token"], timeout=chunk + 10)
        except HubError as e:
            if e.status == 401:
                return out({"ok": False, "error": "令牌失效，请重新 join"}, EXIT_UNPAIRED)
            time.sleep(2)
            continue
        task = resp.get("task")
        if task:
            cfg = load_config()
            _, agent = pick_agent(cfg, tool)
            try:
                task_file = claim_task(cfg, tool, agent, task)
            except IsolationError as e:
                reported, report_err = report_isolation_failure(cfg, agent, task, e)
                return out({"ok": False, "error": e.message, "task_failed": reported,
                            "task_id": task.get("id"), "branch": e.branch,
                            "worktree_path": e.worktree_path,
                            **({"fail_report_error": report_err} if report_err else {}),
                            "message": "worktree 隔离准备失败，任务已 fail 上报"
                                       "（绝不在原目录继续执行）。立即再次 wait 领下一个任务。"
                                       if reported else
                                       "worktree 隔离准备失败，且 fail 上报也失败（见 fail_report_error）；"
                                       "绝不在原目录执行该任务，请把情况告诉用户。"},
                           EXIT_ERR)
            return out({"ok": True, "task": task, "task_file": task_file,
                        "message": "已领到控制台批准的任务。任务 prompt/cwd 以 task_file（UTF-8 JSON）为准，"
                                   "终端显示乱码时不要猜、不要因此放弃，读文件。先 report 开始，再动手；"
                                   "危险动作先 request-approval。complete 必须 --summary 写清结果本身；"
                                   "complete/fail 上报后立即再次 wait 领下一个，不要结束会话。"
                                   + task_hint(task)})
        # task 为空但未到总超时，继续长轮询


def cmd_serve(args):
    """前台领活循环（推荐入口）：必要时先 join，然后持续 wait 直到领到任务才返回。

    agent 只需在前台运行这一条命令并等它返回，不要自行编排 join/wait/重试：
    内部自动处理 wait 超时重等、断线重试、心跳进程死亡后重启。
    领到任务后命令返回 task，agent 执行并 complete/fail，然后再次运行 serve。
    --max-wait 0 = 无限等（默认）；>0 则总等待超时后退出码 2 返回。
    """
    cfg = load_config()
    tool = (args.tool or "").strip().lower()
    registered, agent = pick_agent(cfg, tool)
    if agent is not None:
        tool = registered  # 别名容错：--tool dsh 找到 deepseek 注册时用注册名
    need_join = bool(args.hub or args.code or not agent or not agent.get("token") or agent.get("left"))
    if need_join:
        rc = cmd_join(args)
        if rc != EXIT_OK:
            return rc
        cfg = load_config()
        tool, agent = pick_agent(cfg, tool)
    else:
        # 已配对：心跳死了就重启（前台 wait 本身也保持在线，双保险）
        info = heartbeat_info(tool, agent)
        if not info["heartbeat_alive"]:
            agent["heartbeat_pid"] = start_heartbeat(tool)
            cfg["agents"][tool] = agent
            save_config(cfg)
    act_check = activity_self_check(tool, agent)
    print(json.dumps({"ok": True, "event": "serving", "tool": tool, **act_check,
                      "message": "已进入前台领活循环，持续等待控制台派活。命令返回前不要结束回合；"
                                 "领到任务后执行并 complete/fail，然后再次运行 serve。"
                                 "等待期间用户在同一会话交代本地任务时，也要先 activity 上报 working、"
                                 "做完报 idle（钩子没装/不确定装没装就手动报）。"
                                 + ((" ⚠️ " + act_check["activity_hint"])
                                    if act_check.get("activity_hint") else "")},
                     ensure_ascii=True), flush=True)
    deadline = time.time() + args.max_wait if args.max_wait and args.max_wait > 0 else None
    while True:
        remaining = None if deadline is None else deadline - time.time()
        if remaining is not None and remaining <= 0:
            return out({"ok": True, "task": None, "timeout": True,
                        "next_action": "立即再次运行 serve，持续前台领活",
                        "message": "等待超时仍无任务。不要结束会话，立即再次运行 serve 继续等；"
                                   "只有用户明确说下线才 leave。"}, EXIT_TIMEOUT)
        chunk = 25 if remaining is None else min(25, max(1, int(remaining)))
        try:
            resp = hub_request(cfg, "GET", f"/api/skill/wait?timeout={chunk}",
                               token=agent["token"], timeout=chunk + 10)
        except HubError as e:
            if e.status == 401:
                return out({"ok": False, "error": "令牌失效，请用控制台向导的新配对码重新 serve --code <码>"},
                           EXIT_UNPAIRED)
            time.sleep(2)
            continue
        task = resp.get("task")
        if task:
            cfg = load_config()
            _, agent = pick_agent(cfg, tool)
            try:
                task_file = claim_task(cfg, tool, agent, task)
            except IsolationError as e:
                # 隔离失败已 fail 上报（绝不退回原目录执行），serve 继续领下一任务
                reported, report_err = report_isolation_failure(cfg, agent, task, e)
                print(json.dumps({"ok": False, "event": "isolation_failed",
                                  "task_id": task.get("id"), "error": e.message,
                                  "task_failed": reported, "branch": e.branch,
                                  "worktree_path": e.worktree_path,
                                  **({"fail_report_error": report_err} if report_err else {}),
                                  "message": "worktree 隔离准备失败，任务已 fail 上报，继续领下一任务"},
                                 ensure_ascii=True), flush=True)
                continue
            return out({"ok": True, "task": task, "task_file": task_file,
                        "next_action": "读 task_file 执行任务 -> complete --summary 写清结果 -> 再次运行 serve",
                        "message": "已领到控制台批准的任务。任务 prompt/cwd 以 task_file（UTF-8 JSON）为准，"
                                   "终端显示乱码时不要猜、不要因此放弃，读文件。先 report 开始，再动手；"
                                   "危险动作先 request-approval。complete 必须 --summary 写清结果本身"
                                   "（查天气类把答案写进 summary，不要只写「已完成」）；"
                                   "complete/fail 上报后立即再次运行 serve 领下一个，不要结束会话。"
                                   + task_hint(task)})


def usage_from_args(args):
    """可选用量上报：能从自身上下文/工具输出得知才填，不知道留空不要编造。
    tokens-in 为非缓存输入，tokens-cached 为缓存命中输入（不重叠）。"""
    usage = {}
    if getattr(args, "model", None):
        usage["model"] = args.model
    for attr, key in (("tokens_in", "tokens_in"), ("tokens_out", "tokens_out"),
                      ("tokens_cached", "tokens_cached")):
        v = getattr(args, attr, None)
        if v is not None:
            if v < 0:
                return None, f"--{attr.replace('_', '-')} 不能为负数"
            usage[key] = v
    cost = getattr(args, "cost_usd", None)
    if cost is not None:
        if cost < 0:
            return None, "--cost-usd 不能为负数"
        usage["cost_usd"] = cost
    return (usage or None), None


def add_usage_args(p):
    p.add_argument("--model", help="本任务用的模型名（可选，如 claude-sonnet-4-5 / gpt-5-codex）")
    p.add_argument("--tokens-in", type=int, help="非缓存输入 token 数（可选，不知道就不要填，不要编造）")
    p.add_argument("--tokens-out", type=int, help="输出 token 数（可选）")
    p.add_argument("--tokens-cached", type=int, help="缓存命中输入 token 数（可选）")
    p.add_argument("--cost-usd", type=float, help="本任务成本美元（可选，有真实值才填）")


def cmd_report(args):
    cfg = load_config()
    tool, agent, err = require_agent(cfg, args.tool)
    if err is not None:
        return err
    task_id = args.task or (agent.get("current_task") or {}).get("id", "")
    text, err = read_text_arg(args.text, getattr(args, "text_file", None), "--text")
    if err:
        return out({"ok": False, "error": err}, EXIT_INVALID)
    uploaded, aerr = upload_attachments(cfg, agent, task_id, getattr(args, "attach", None))
    if aerr:
        return out({"ok": False, "error": aerr}, EXIT_INVALID)
    try:
        hub_request(cfg, "POST", "/api/skill/report",
                    {"task_id": task_id, "kind": args.kind, "status": args.status or "",
                     "text": text}, token=agent["token"])
    except HubError as e:
        return out({"ok": False, "error": e.message}, EXIT_ERR)
    result = {"ok": True}
    if uploaded:
        result["attachments"] = uploaded
    return out(result)


def cmd_request_approval(args):
    cfg = load_config()
    tool, agent, err = require_agent(cfg, args.tool)
    if err is not None:
        return err
    task_id = args.task or (agent.get("current_task") or {}).get("id", "")
    detail, err = read_text_arg(args.detail, getattr(args, "detail_file", None), "--detail")
    if err:
        return out({"ok": False, "error": err}, EXIT_INVALID)
    try:
        ap = hub_request(cfg, "POST", "/api/skill/approval-requests",
                         {"task_id": task_id, "action": args.action, "detail": detail},
                         token=agent["token"])
    except HubError as e:
        return out({"ok": False, "error": e.message}, EXIT_ERR)
    deadline = time.time() + args.timeout
    while time.time() < deadline:
        try:
            got = hub_request(cfg, "GET", f"/api/skill/approval-requests/{ap['id']}?timeout=25",
                              token=agent["token"], timeout=35)
        except HubError as e:
            if e.status == 404:
                return out({"ok": False, "error": e.message}, EXIT_ERR)
            time.sleep(2)
            continue
        if got.get("status") == "approved":
            return out({"ok": True, "approved": True, "action": args.action,
                        "message": "控制台已批准，可以执行该动作"})
        if got.get("status") == "rejected":
            return out({"ok": False, "approved": False, "action": args.action,
                        "message": "控制台已拒绝。不要执行该动作，也不要绕过；换方案或向用户说明"}, EXIT_REJECTED)
    return out({"ok": False, "approved": False, "timeout": True,
                "message": "等待审批超时。不要执行该动作，可再次 request-approval 或提醒用户去控制台审批"}, EXIT_TIMEOUT)


def git_report(cwd):
    def run(*a):
        try:
            r = subprocess.run(["git", "-C", cwd, *a], capture_output=True, text=True, timeout=10)
            return r.stdout if r.returncode == 0 else None
        except (OSError, subprocess.TimeoutExpired):
            return None
    inside = run("rev-parse", "--is-inside-work-tree")
    if not inside or inside.strip() != "true":
        return "（不是 git 仓库，无 diff 摘要）", []
    diff = (run("diff", "--stat") or "").strip()
    changed = []
    status = run("status", "--porcelain") or ""
    for line in status.splitlines():
        if len(line) > 3:
            name = line[3:].strip()
            if " -> " in name:
                name = name.split(" -> ", 1)[1]
            changed.append(name)
    if not diff and changed:
        diff = "（无已跟踪文件 diff，变更见文件列表，含未跟踪文件）"
    return diff or "（无文件变更）", changed


def cwd_in_roots(cwd, roots):
    cwd = os.path.realpath(cwd)
    for root in roots or []:
        root = os.path.realpath(root)
        if cwd == root or cwd.startswith(root + os.sep):
            return True
    return False


def load_current_task_file(tool, task_id):
    """读 current-task-<tool>.json；id 与当前任务不符（旧任务残留）时不用。"""
    try:
        with open(current_task_path(tool), "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict) or str(data.get("id") or "") != str(task_id):
        return {}
    return data


def finalize_worktree(task_id, stored, summary, manual_pr_url=""):
    """隔离任务 complete 收尾：commit 未提交改动、算 diff、按 create_pr push+建 PR。

    返回上报字段 dict（diff_stat/changed_files/diff_text/branch/worktree_path/pr_url/pr_note）。
    commit/diff 等硬失败抛 IsolationError（任务不上报完成，agent 修好后重试 complete）；
    push/gh 失败只降级写 pr_note，任务仍 complete，绝不假装建了 PR。
    """
    branch = stored.get("branch") or ""
    worktree_path = stored.get("worktree_path") or ""
    base_branch = (stored.get("base_branch") or "").strip()
    base_commit = (stored.get("base_commit") or "").strip()
    create_pr = bool(stored.get("create_pr"))

    def fail(msg):
        return IsolationError(msg, branch=branch, worktree_path=worktree_path)

    if not worktree_path or not os.path.isdir(worktree_path):
        raise fail(f"隔离任务的 worktree 不存在: {worktree_path or '(current-task 未记录)'}，"
                   "无法收尾 commit/diff，任务未上报完成。")
    top = _git_out(worktree_path, "rev-parse", "--show-toplevel", timeout=15)
    if not top or _norm_path(top) != _norm_path(worktree_path):
        raise fail(f"{worktree_path} 不是 git worktree 顶层目录（toplevel={top}），拒绝收尾。")
    cur_branch = _git_out(worktree_path, "rev-parse", "--abbrev-ref", "HEAD", timeout=15)
    if branch and cur_branch != branch:
        raise fail(f"worktree 当前分支是 {cur_branch}，不是任务分支 {branch}；"
                   f"请先 git -C {worktree_path} switch {branch} 再重试 complete，任务未上报完成。")
    branch = branch or cur_branch or ""

    # 未提交改动自动 commit（agent 已自行 commit 且工作区干净则跳过）
    committed = False
    first_line = (summary or "").strip().splitlines()[0][:100] if (summary or "").strip() else ""
    for _ in range(3):  # commit hook 可能再改文件，循环到干净为止
        status = run_git(worktree_path, "status", "--porcelain", timeout=30)
        if status.returncode != 0:
            raise fail(f"git status 失败: {_key_lines(status.stderr)}")
        if not status.stdout.strip():
            break
        add = run_git(worktree_path, "add", "-A", timeout=120)
        if add.returncode != 0:
            raise fail(f"git add -A 失败: {_key_lines(add.stderr)}")
        # git 身份缺失时 -c 兜底（只补缺失项，不覆盖已有配置）
        ident = []
        if not _git_out(worktree_path, "config", "--get", "user.name", timeout=15):
            ident += ["-c", "user.name=Pixel Office"]
        if not _git_out(worktree_path, "config", "--get", "user.email", timeout=15):
            ident += ["-c", "user.email=office@localhost"]
        commit = run_cmd(["git", "-C", worktree_path, *ident, "commit", "-m",
                          f"office task {task_id}: {first_line}"], timeout=120)
        if commit.returncode != 0:
            raise fail("git commit 失败（任务未上报完成，修好后重试 complete）: "
                       + (_key_lines(commit.stderr) or _key_lines(commit.stdout)))
        committed = True
    else:
        raise fail("commit 后工作区仍有未提交改动（疑似 hook 反复改文件），任务未上报完成，请人工核查。")

    # diff：以领任务时记录的 base_commit 为准（base 分支后续推进也不影响），
    # 三点 diff 取 merge-base；无 base_commit 时退回 base_branch。
    base_ref = ""
    if base_commit and _git_out(worktree_path, "rev-parse", "--verify", "--quiet",
                                f"{base_commit}^{{commit}}", timeout=15):
        base_ref = base_commit
    elif base_branch and _git_out(worktree_path, "rev-parse", "--verify", "--quiet",
                                  f"{base_branch}^{{commit}}", timeout=15):
        base_ref = base_branch
    if base_ref:
        rng = f"{base_ref}...HEAD"
        stat = run_git(worktree_path, "diff", rng, "--stat", timeout=60)
        names = run_git(worktree_path, "diff", rng, "--name-only", timeout=60)
        full = run_git(worktree_path, "diff", rng, timeout=60)
        for label, r in (("--stat", stat), ("--name-only", names), ("全文", full)):
            if r.returncode != 0:
                raise fail(f"git diff {rng} {label} 失败: {_key_lines(r.stderr)}")
        diff_stat = stat.stdout.strip() or "（无文件变更）"
        changed = [ln.strip() for ln in names.stdout.splitlines() if ln.strip()]
        diff_text = full.stdout
        if len(diff_text) > 100000:
            marker = f"\n...[diff 已截断，原文共 {len(diff_text)} 字符，仅上报前 100000 字符]"
            diff_text = diff_text[:100000 - len(marker)] + marker
    else:
        diff_stat, changed, diff_text = "（无 base 记录，无法计算 diff）", [], ""

    # PR：手动 --pr-url 优先；create_pr=true 才自动 push+gh 建 PR（已预批准）
    pr_url = (manual_pr_url or "").strip()
    pr_note = ""
    if pr_url:
        if not re.match(r"https?://\S+$", pr_url):
            raise fail(f"--pr-url 不是合法 URL: {pr_url}")
    elif create_pr:
        pr_url, pr_note = _push_and_create_pr(worktree_path, branch, base_branch,
                                              stored, summary, task_id)
    return {"diff_stat": diff_stat, "changed_files": changed, "diff_text": diff_text,
            "branch": branch, "worktree_path": worktree_path,
            "pr_url": pr_url, "pr_note": pr_note, "committed": committed}


def _push_and_create_pr(worktree_path, branch, base_branch, stored, summary, task_id):
    """push -u origin <branch> 后 gh pr create；任一步失败返回 ("", pr_note 降级原因)。"""
    remote = run_git(worktree_path, "remote", "get-url", "origin", timeout=15)
    if remote.returncode != 0:
        return "", ("create_pr 降级：仓库无 origin remote，未 push、未建 PR"
                    f"（分支 {branch} 与 worktree {worktree_path} 已保留在本地，控制台可清理/人工处理）。"
                    f"git remote 报错: {_key_lines(remote.stderr) or '无输出'}")
    push = run_git(worktree_path, "push", "-u", "origin", branch, timeout=180)
    if push.returncode != 0:
        return "", (f"create_pr 降级：git push -u origin {branch} 失败，未建 PR"
                    f"（本地分支与 worktree 已保留）。push 报错: "
                    f"{_key_lines(push.stderr) or _key_lines(push.stdout) or '无输出'}")
    if not shutil.which("gh"):
        return "", (f"create_pr 降级：分支 {branch} 已 push 到 origin，但本机未安装 gh CLI，"
                    "未建 PR；可人工在仓库页面用该分支创建 PR。")
    prompt_first = ((stored.get("prompt") or "").strip().splitlines() or [""])[0].strip()
    summary_first = ((summary or "").strip().splitlines() or [""])[0].strip()
    title = (prompt_first or summary_first or f"office task {task_id}")[:80]
    body = f"{summary}\n\n任务ID: {task_id}"
    argv = ["gh", "pr", "create", "--title", title, "--body", body, "--head", branch]
    if base_branch:
        argv += ["--base", base_branch]
    gh = run_cmd(argv, cwd=worktree_path, timeout=120)
    output = (gh.stdout or "") + "\n" + (gh.stderr or "")
    m = re.search(r"https?://\S+/pull/\d+", output)
    if gh.returncode == 0 and m:
        return m.group(0), ""
    if m:  # 如 PR 已存在：报错里带已有 PR 链接，是真实 PR，可上报
        return m.group(0), (f"gh pr create 未新建 PR（疑似已存在），已上报已有 PR 链接。"
                            f"gh 输出: {_key_lines(output)}")
    if gh.returncode == 0:
        return "", (f"create_pr 降级：分支 {branch} 已 push，gh pr create 返回成功但未解析到 PR URL，"
                    f"不假装已建 PR，请人工核查。gh 输出: {_key_lines(output) or '无输出'}")
    return "", (f"create_pr 降级：分支 {branch} 已 push 到 origin，但 gh pr create 失败"
                f"（gh 未登录/无权限/无默认仓库等），未建 PR。gh 报错: "
                f"{_key_lines(output) or '无输出'}")


def cmd_finish(args, success):
    cfg = load_config()
    tool, agent, err = require_agent(cfg, args.tool)
    if err is not None:
        return err
    current = agent.get("current_task") or {}
    task_id = args.task or current.get("id", "")
    if not task_id:
        return out({"ok": False, "error": "没有当前任务，请用 --task 指定"}, EXIT_INVALID)
    summary, err = read_text_arg(getattr(args, "summary", ""), getattr(args, "summary_file", None), "--summary")
    if err:
        return out({"ok": False, "error": err}, EXIT_INVALID)
    reason, err = read_text_arg(getattr(args, "reason", ""), getattr(args, "reason_file", None), "--reason")
    if err:
        return out({"ok": False, "error": err}, EXIT_INVALID)
    if success and not summary:
        return out({"ok": False, "error": "complete 必须带 --summary 写清任务结果本身"
                    "（如查天气把天气答案写进去，不要只写「已完成」）；"
                    "中文长结果先写 UTF-8 文件再用 --summary-file <文件> 传，避免终端编码乱码"},
                   EXIT_INVALID)
    if not success and not (reason or summary):
        return out({"ok": False, "error": "fail 必须带 --reason 写清失败原因；"
                    "中文长文本先写 UTF-8 文件再用 --reason-file <文件> 传，避免终端编码乱码"},
                   EXIT_INVALID)
    if not success and not reason:
        reason = summary
    # 隔离信息以 current-task 文件为准，config 的 current_task 双写兜底
    stored = load_current_task_file(tool, task_id)
    iso = {}
    if (stored.get("isolation") or current.get("isolation") or "") == "worktree":
        iso = {k: (stored.get(k) if stored.get(k) not in (None, "") else current.get(k))
               for k in ("isolation", "original_cwd", "branch", "worktree_path",
                         "base_branch", "base_commit", "create_pr", "prompt", "cwd")}
        iso["create_pr"] = bool(stored.get("create_pr", current.get("create_pr")))
    cwd = (args.cwd or (current.get("cwd") if str(current.get("id") or "") == str(task_id) else None)
           or iso.get("cwd") or os.getcwd())
    if iso:
        # worktree 在仓库根同级、通常不在白名单内：原目录在白名单内即放行，
        # 或 cwd 本身在白名单/worktree 内。
        wt = iso.get("worktree_path") or ""
        allowed = (cwd_in_roots(cwd, agent.get("roots"))
                   or (iso.get("original_cwd") and cwd_in_roots(iso["original_cwd"], agent.get("roots")))
                   or (wt and cwd_in_roots(cwd, [wt])))
        if not allowed:
            return out({"ok": False, "error": f"隔离任务原目录 {iso.get('original_cwd')} 与工作目录 {cwd} "
                        f"都不在 join 时声明的白名单 {agent.get('roots')} 内，拒绝上报"}, EXIT_INVALID)
    elif not cwd_in_roots(cwd, agent.get("roots")):
        return out({"ok": False, "error": f"任务目录 {cwd} 不在 join 时声明的白名单 {agent.get('roots')} 内，拒绝上报完成"}, EXIT_INVALID)
    usage, uerr = usage_from_args(args)
    if uerr:
        return out({"ok": False, "error": uerr}, EXIT_INVALID)
    # 附件先校验存在（隔离收尾有 commit/push 副作用，附件坏时不要先收尾再报错）
    for fp in getattr(args, "attach", None) or []:
        if not os.path.isfile(fp):
            return out({"ok": False, "error": f"附件文件不存在：{fp}。任务尚未上报" +
                        ("完成" if success else "失败") + "，修好附件后重试同一命令"}, EXIT_INVALID)
    manual_pr_url = (getattr(args, "pr_url", None) or "").strip()
    if manual_pr_url and not re.match(r"https?://\S+$", manual_pr_url):
        return out({"ok": False, "error": f"--pr-url 不是合法 URL: {manual_pr_url}"}, EXIT_INVALID)
    iso_result = None
    if iso and success:
        try:
            iso_result = finalize_worktree(task_id, iso, summary, manual_pr_url)
        except IsolationError as e:
            return out({"ok": False, "error": e.message, "branch": e.branch,
                        "worktree_path": e.worktree_path}, EXIT_ERR)
        diff, changed = iso_result["diff_stat"], iso_result["changed_files"]
    else:
        diff, changed = git_report(cwd)
    duration_ms = int((time.time() - current.get("started_at", time.time())) * 1000) if current else 0
    uploaded, aerr = upload_attachments(cfg, agent, task_id, getattr(args, "attach", None))
    if aerr:
        return out({"ok": False, "error": aerr + "。任务尚未上报" +
                    ("完成" if success else "失败") + "，修好附件后重试同一命令"}, EXIT_INVALID)
    body = {"task_id": task_id, "final_output": summary if success else (summary or reason),
            "reason": reason,
            "diff_stat": diff, "changed_files": changed, "duration_ms": duration_ms,
            "branch": (iso_result or {}).get("branch") or iso.get("branch") or "",
            "worktree_path": (iso_result or {}).get("worktree_path") or iso.get("worktree_path") or "",
            "pr_url": (iso_result or {}).get("pr_url") or manual_pr_url or "",
            "pr_note": (iso_result or {}).get("pr_note") or "",
            "diff_text": (iso_result or {}).get("diff_text") or ""}
    if usage:
        body["usage"] = usage
    try:
        hub_request(cfg, "POST", "/api/skill/complete" if success else "/api/skill/fail",
                    body, token=agent["token"])
    except HubError as e:
        return out({"ok": False, "error": e.message}, EXIT_ERR)
    cfg = load_config()
    _, agent = pick_agent(cfg, tool)
    agent.pop("current_task", None)
    save_config(cfg)
    return out({"ok": True, "task_id": task_id, "changed_files": changed, "diff_stat": diff,
                **({"branch": body["branch"], "worktree_path": body["worktree_path"],
                    "pr_url": body["pr_url"], "pr_note": body["pr_note"]} if iso or manual_pr_url else {}),
                **({"attachments": uploaded} if uploaded else {}),
                "next_action": "立即再次运行 serve，持续前台领活",
                "message": "已上报" + ("完成" if success else "失败") +
                           "。**立即再次 serve 领下一个任务，不要结束会话汇报**；只有用户明确说下线才 leave。"})


def cmd_handoff(args):
    cfg = load_config()
    tool, agent, err = require_agent(cfg, args.tool)
    if err is not None:
        return err
    task_id = args.task_id or (agent.get("current_task") or {}).get("id", "")
    if not task_id:
        return out({"ok": False, "error": "没有当前任务，请用 --task-id 指定正在执行的父任务"}, EXIT_INVALID)
    prompt, err = read_text_arg(args.prompt, getattr(args, "prompt_file", None), "--prompt")
    if err:
        return out({"ok": False, "error": err}, EXIT_INVALID)
    if not prompt:
        return out({"ok": False, "error": "handoff 必须带 --prompt（或 --prompt-file）写清上下文、目标与期望产出，"
                    "对方看不到你的会话上下文"}, EXIT_INVALID)
    body = {"task_id": task_id, "prompt": prompt}
    to_machine = (args.to_machine or "").strip()
    if to_machine.startswith("m_"):
        body["to_machine_id"] = to_machine
    else:
        body["to_machine_name"] = to_machine
    if args.to_tool:
        body["to_tool"] = args.to_tool
    if args.cwd:
        body["cwd"] = args.cwd
    if args.mode:
        body["mode"] = args.mode
    if args.priority:
        body["priority"] = args.priority
    try:
        resp = hub_request(cfg, "POST", "/api/skill/handoff", body, token=agent["token"])
    except HubError as e:
        return out({"ok": False, "error": e.message}, EXIT_ERR)
    status = resp.get("status")
    msg = ("子任务已转交并排队。等待期间保持 serve/report 轮询 status 看 child_results 回传，"
           "全部子任务回传前不要 complete 父任务。" if status == "queued" else
           "子任务已转交，待控制台审批（已通知用户）。审批通过后对方工位才会领取；"
           "等待期间轮询 status 看 child_results，全部回传前不要 complete 父任务。")
    return out({"ok": True, **resp, "message": msg})


def cmd_review(args):
    cfg = load_config()
    tool, agent, err = require_agent(cfg, args.tool)
    if err is not None:
        return err
    task_id = args.task_id or (agent.get("current_task") or {}).get("id", "")
    if not task_id:
        return out({"ok": False, "error": "没有当前任务，请用 --task-id 指定评审任务 id"}, EXIT_INVALID)
    comment, err = read_text_arg(args.comment, getattr(args, "comment_file", None), "--comment")
    if err:
        return out({"ok": False, "error": err}, EXIT_INVALID)
    if args.verdict == "changes" and not comment:
        return out({"ok": False, "error": "verdict=changes 必须带 --comment（或 --comment-file）"
                    "给具体可执行的修改意见（文件/位置/期望改法）"}, EXIT_INVALID)
    try:
        resp = hub_request(cfg, "POST", "/api/skill/review",
                           {"task_id": task_id, "verdict": args.verdict, "comment": comment},
                           token=agent["token"])
    except HubError as e:
        return out({"ok": False, "error": e.message}, EXIT_ERR)
    msg = ("评审已通过，原任务最终完成（流水线会推进下一步）。现在 complete 本评审任务，"
           "--summary 写评审结论，然后立即再次 serve。" if args.verdict == "approve" else
           "已要求返工，返工任务已生成回原工位。现在 complete 本评审任务，"
           "--summary 写评审结论，然后立即再次 serve。")
    return out({"ok": True, **resp, "message": msg})


# ---------- 本地活动上报（activity / hook / install-hooks） ----------
#
# 用户在本地会话直接交代的任务（非控制台派活）也要让工位小人动起来：
# 手动 activity 上报 working/idle，或装客户端钩子（UserPromptSubmit/Stop 等）
# 自动上报。只报标题摘要（钩子取 prompt 前 60 字），不报对话全文。

ACTIVITY_TITLE_MAX = 120
HOOK_TITLE_MAX = 60


def record_activity_report(tool):
    """activity/hook 成功上报后把时间写回 config 对应 agent，
    join/status 自检据此判断「钩子到底有没有真的报过」。失败不抛（钩子静默）。"""
    try:
        cfg = load_config()
        name, agent = pick_agent(cfg, tool)
        if agent is not None:
            agent["last_activity_report_at"] = _now_iso()
            cfg.setdefault("agents", {})[name] = agent
            save_config(cfg)
    except Exception:
        pass


def post_activity(cfg, tool, agent, state, title, detail, project, source, timeout_total=10):
    """POST /api/skill/activity，鉴权同其他 skill 接口（机器令牌 Bearer）。

    timeout_total 是全部 Hub 入口合计的时间预算（钩子模式 3 秒），
    按入口数均分，避免多入口故障切换把钩子拖久。
    """
    urls = cfg.get("hub_urls") or []
    per_url = max(0.5, timeout_total / max(1, len(urls)))
    body = {"tool": tool, "state": state, "title": (title or "")[:ACTIVITY_TITLE_MAX],
            "detail": (detail or "")[:1000], "project": project or "", "source": source}
    return hub_request(cfg, "POST", "/api/skill/activity", body,
                       token=agent.get("token"), timeout=per_url)


def cmd_activity(args):
    title, err = read_text_arg(args.title, getattr(args, "title_file", None), "--title")
    if err:
        return out({"ok": False, "error": err}, EXIT_INVALID)
    detail, err = read_text_arg(getattr(args, "detail", ""), getattr(args, "detail_file", None), "--detail")
    if err:
        return out({"ok": False, "error": err}, EXIT_INVALID)
    title = " ".join((title or "").split())[:ACTIVITY_TITLE_MAX]
    if args.state == "working" and not title:
        return out({"ok": False, "error": "activity --state working 必须带 --title（一句话说清在做什么，"
                    "中文可用 --title-file 传 UTF-8 文件）"}, EXIT_INVALID)
    cfg = load_config()
    tool, agent, err = require_agent(cfg, args.tool)
    if err is not None:
        return err
    project = (args.project or "").strip() or os.getcwd()
    try:
        resp = post_activity(cfg, tool, agent, args.state, title, detail, project, args.source)
    except HubError as e:
        if e.status in (401, 403):
            return out({"ok": False, "error": f"令牌失效（{e.message}），请先重新 join 上线后再上报本地活动"},
                       EXIT_UNPAIRED)
        return out({"ok": False, "error": e.message}, EXIT_ERR)
    record_activity_report(tool)
    result = {"ok": True, "tool": tool, "state": args.state, "title": title,
              "project": project, "source": args.source,
              "last_activity_report_at": _now_iso()}
    if resp:
        result["hub"] = resp
    return out(result)


def _prompt_text_from_value(value):
    """从钩子 JSON 的某个字段值里提取 prompt 文本（字符串/列表/嵌套 dict 容错）。"""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        for item in value:
            text = _prompt_text_from_value(item)
            if text:
                return text
        return ""
    if isinstance(value, dict):
        for key in ("prompt", "text", "content", "message", "input"):
            text = _prompt_text_from_value(value.get(key))
            if text:
                return text
    return ""


def extract_hook_prompt(payload):
    """容错提取 prompt：各客户端字段名不一（prompt/user_prompt/lastUserInput/
    input-messages 等），取不到返回空串，调用方用「本地任务」兜底。"""
    if not isinstance(payload, dict):
        return ""
    keys = ("prompt", "user_prompt", "userPrompt", "lastUserInput", "last_user_input",
            "input-messages", "input_messages", "inputMessages", "message", "input", "text")
    for key in keys:
        text = _prompt_text_from_value(payload.get(key))
        if text.strip():
            return text
    for nest_key in ("data", "event", "payload"):
        nested = payload.get(nest_key)
        if isinstance(nested, dict):
            text = extract_hook_prompt(nested)
            if text.strip():
                return text
    return ""


def extract_hook_project(payload):
    if not isinstance(payload, dict):
        return ""
    for key in ("cwd", "project_dir", "projectDir", "workspace", "workspace_root"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    roots = payload.get("workspace_roots") or payload.get("workspaceRoots")
    if isinstance(roots, list):
        for root in roots:
            if isinstance(root, str) and root.strip():
                return root.strip()
    return ""


def cmd_hook(args):
    """供客户端钩子调用：hook --tool claude --event prompt|stop，stdin 读钩子 JSON。

    铁则：快速返回、任何失败都静默退出 0，绝不阻塞 agent、绝不向 stdout 输出
    会被客户端当上下文/决策的文本（只输出 {}，各客户端都视为无决策放行）。
    Codex notify 把事件 JSON 作为最后一个命令行参数传入，也兼容（位置参数 payload）。
    """
    try:
        raw = ""
        if getattr(args, "payload", None):
            raw = args.payload
        else:
            try:
                raw = sys.stdin.buffer.read().decode("utf-8", "replace")
            except Exception:
                raw = ""
        try:
            payload = json.loads(raw) if raw.strip() else {}
        except ValueError:
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        cfg = load_config()
        tool, agent = pick_agent(cfg, (args.tool or "").strip().lower())
        if agent and agent.get("token") and not agent.get("left"):
            if args.event == "prompt":
                prompt = " ".join(extract_hook_prompt(payload).split())
                title = prompt[:HOOK_TITLE_MAX] or "本地任务"
                state = "working"
            else:
                title, state = "", "idle"
            project = extract_hook_project(payload) or os.getcwd()
            post_activity(cfg, tool, agent, state, title, "", project, "hook", timeout_total=3)
            record_activity_report(tool)
    except Exception:
        pass  # 钩子失败静默：未 join/Hub 不通/超时都不许影响 agent 本身
    print("{}")
    return EXIT_OK


# 各客户端钩子配置（2026-12-28 查官方文档，详见 INSTALL.md 支持表）：
# style=settings：settings.json 的 hooks -> 事件 -> [{hooks:[handler]}]（Claude 同构系）
# style=cursor：~/.cursor/hooks.json，hooks -> 事件 -> [handler]（扁平）
# style=antigravity：hooks.json 顶层命名组 -> 事件 -> [handler]
# dsh（DeepSeek Harness）本体无内置 Claude 式 hooks：靠第一方桥包
# @deepseek-ai/dsh-hooks-claude-code（profile 的 cordis.patch.yml 里 bare insert
# 挂载，configPath 指向 CC 形状 hooks JSON）或社区插件读 ~/.dsh/hooks.json。
# install-hooks --tool dsh 两条路都写：~/.dsh/hooks.json（社区插件）+
# ~/.dsh/pixel-office/hooks.json（仅我们的钩子）并挂进每个 profile（第一方桥）。
HOOK_TOOL_SPECS = {
    "claude": {"style": "settings", "path": ("~", ".claude", "settings.json"),
               "events": {"prompt": "UserPromptSubmit", "stop": "Stop"}, "timeout": 10},
    "codex": {"style": "settings", "path": ("~", ".codex", "hooks.json"),
              "env_home": "CODEX_HOME", "env_file": "hooks.json",
              "events": {"prompt": "UserPromptSubmit", "stop": "Stop"}, "timeout": 10},
    "codebuddy": {"style": "settings", "path": ("~", ".codebuddy", "settings.json"),
                  "events": {"prompt": "UserPromptSubmit", "stop": "Stop"}, "timeout": 10},
    "workbuddy": {"style": "settings", "path": ("~", ".workbuddy", "settings.json"),
                  "events": {"prompt": "UserPromptSubmit", "stop": "Stop"}, "timeout": 10},
    "qwen": {"style": "settings", "path": ("~", ".qwen", "settings.json"),
             "events": {"prompt": "UserPromptSubmit", "stop": "Stop"}, "timeout": 10},
    # Gemini CLI 事件名不同、timeout 单位是毫秒
    "gemini": {"style": "settings", "path": ("~", ".gemini", "settings.json"),
               "events": {"prompt": "BeforeAgent", "stop": "AfterAgent"}, "timeout": 10000},
    "cursor": {"style": "cursor", "path": ("~", ".cursor", "hooks.json"),
               "events": {"prompt": "beforeSubmitPrompt", "stop": "stop"}, "timeout": 10},
    # Antigravity 无 prompt-submit 事件：PreInvocation 在每次调用模型前触发
    # （一轮可能多次，重复 working 上报无害），Stop 在一轮结束时触发
    "antigravity": {"style": "antigravity", "path": ("~", ".gemini", "config", "hooks.json"),
                    "events": {"prompt": "PreInvocation", "stop": "Stop"}, "timeout": 10},
    # dsh：$DSH_HOME 优先于 ~/.dsh；别名 deepseek/deepseek-harness 归一为 dsh
    "dsh": {"style": "settings", "path": ("~", ".dsh", "hooks.json"),
            "env_home": "DSH_HOME", "env_file": "hooks.json",
            "events": {"prompt": "UserPromptSubmit", "stop": "Stop"}, "timeout": 10},
}


def hook_config_path(spec):
    env_home = spec.get("env_home")
    if env_home and os.environ.get(env_home):
        return os.path.join(os.path.expanduser(os.environ[env_home]), spec["env_file"])
    return os.path.join(*[os.path.expanduser(p) if p == "~" else p for p in spec["path"]])


def _quote_cmd_part(part):
    if os.name == "nt":
        return '"' + part.replace('"', '\\"') + '"' if re.search(r'[\s"]', part) else part
    return shlex.quote(part)


def hook_command(tool, event):
    """钩子命令：当前 Python 解释器 + 本脚本绝对路径（技能更新/搬家后重跑 install-hooks 更新路径）。"""
    script = os.path.abspath(__file__)
    return " ".join(_quote_cmd_part(p) for p in
                    [sys.executable or "python3", script, "hook", "--tool", tool, "--event", event])


def _is_our_hook(handler, tool, event):
    """识别本技能写入的钩子条目（脚本路径可变，靠 office.py + hook + --tool/--event 识别）。"""
    if not isinstance(handler, dict):
        return False
    command = handler.get("command") or ""
    if not isinstance(command, str):
        return False
    names = "|".join(re.escape(n) for n in sorted(tool_alias_names(tool)))
    return bool(re.search(r"office\.py", command)
                and re.search(r"\bhook\b", command)
                and re.search(r"--tool[= ](?:" + names + r")\b", command)
                and re.search(r"--event[= ]" + re.escape(event) + r"\b", command))


def _hook_handler(spec, tool, event):
    handler = {"type": "command", "command": hook_command(tool, event),
               "timeout": spec["timeout"]}
    if spec["style"] == "cursor":
        handler = {"command": handler["command"], "timeout": spec["timeout"]}
    return handler


def _strip_our_hooks(data, spec, tool):
    """从配置里移除本技能的全部钩子条目（install 前清旧、uninstall 用），原地修改并返回是否移除过。"""
    removed = False
    style = spec["style"]
    if style == "antigravity":
        group = data.get("pixel-office")
        if isinstance(group, dict):
            for event, event_name in spec["events"].items():
                entries = group.get(event_name)
                if isinstance(entries, list):
                    kept = [h for h in entries if not _is_our_hook(h, tool, event)]
                    if len(kept) != len(entries):
                        removed = True
                    if kept:
                        group[event_name] = kept
                    else:
                        group.pop(event_name, None)
            if not any(k in group for k in spec["events"].values()):
                data.pop("pixel-office", None)
        return removed
    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        return False
    for event, event_name in spec["events"].items():
        entries = hooks.get(event_name)
        if not isinstance(entries, list):
            continue
        if style == "cursor":
            kept = [h for h in entries if not _is_our_hook(h, tool, event)]
            if len(kept) != len(entries):
                removed = True
            entries = kept
        else:  # settings：事件 -> matcher 组 -> hooks 数组
            new_groups = []
            for group in entries:
                if isinstance(group, dict) and isinstance(group.get("hooks"), list):
                    kept = [h for h in group["hooks"] if not _is_our_hook(h, tool, event)]
                    if len(kept) != len(group["hooks"]):
                        removed = True
                        if not kept:
                            continue  # 组里只剩我们的钩子且已移除，整组去掉
                        group = {**group, "hooks": kept}
                new_groups.append(group)
            entries = new_groups
        if entries:
            hooks[event_name] = entries
        else:
            hooks.pop(event_name, None)
    if not hooks:
        data.pop("hooks", None)
    return removed


def _add_our_hooks(data, spec, tool):
    style = spec["style"]
    if style == "antigravity":
        group = data.setdefault("pixel-office", {})
        if not isinstance(group, dict):
            raise ValueError("配置里 pixel-office 不是对象，拒绝覆盖，请人工检查")
        group["enabled"] = True
        for event, event_name in spec["events"].items():
            entries = group.setdefault(event_name, [])
            if not isinstance(entries, list):
                raise ValueError(f"配置里 pixel-office.{event_name} 不是数组，拒绝覆盖，请人工检查")
            entries.append(_hook_handler(spec, tool, event))
        return
    hooks = data.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise ValueError("配置里 hooks 不是对象，拒绝覆盖，请人工检查")
    if style == "cursor":
        data.setdefault("version", 1)
    for event, event_name in spec["events"].items():
        entries = hooks.setdefault(event_name, [])
        if not isinstance(entries, list):
            raise ValueError(f"配置里 hooks.{event_name} 不是数组，拒绝覆盖，请人工检查")
        handler = _hook_handler(spec, tool, event)
        entries.append(handler if style == "cursor" else {"hooks": [handler]})


def _has_our_hooks(data, spec, tool):
    """配置里是否已有我们的 prompt+stop 两个钩子（join/status 自检用）。"""
    if not isinstance(data, dict):
        return False
    found = set()
    style = spec["style"]
    if style == "antigravity":
        group = data.get("pixel-office")
        if not isinstance(group, dict):
            return False
        for event, event_name in spec["events"].items():
            entries = group.get(event_name)
            if isinstance(entries, list) and any(_is_our_hook(h, tool, event) for h in entries):
                found.add(event)
        return found == set(spec["events"])
    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        return False
    for event, event_name in spec["events"].items():
        entries = hooks.get(event_name)
        if not isinstance(entries, list):
            continue
        handlers = []
        for entry in entries:
            if style == "cursor":
                handlers.append(entry)
            elif isinstance(entry, dict) and isinstance(entry.get("hooks"), list):
                handlers.extend(entry["hooks"])
        if any(_is_our_hook(h, tool, event) for h in handlers):
            found.add(event)
    return found == set(spec["events"])


def _backup_file(path):
    """备份为 <path>.bak-<时间>（同秒重跑不覆盖旧备份），返回备份路径。"""
    base = f"{path}.bak-{time.strftime('%Y%m%d-%H%M%S')}"
    backup, n = base, 1
    while os.path.exists(backup):
        n += 1
        backup = f"{base}-{n}"
    shutil.copyfile(path, backup)
    return backup


def _update_hook_json_file(path, spec, tool, uninstall, delete_if_empty=False):
    """把我们的钩子合并进/移出一个 JSON 配置文件（保留其他设置与已有钩子）。

    返回 {path, changed, backup, existed}；现有文件不是合法 JSON 对象时抛
    ValueError（拒绝覆盖），IO 失败抛 OSError。delete_if_empty 时 uninstall
    后文件只剩空对象则删文件（dsh 的 pixel-office/hooks.json 专用）。
    """
    data, existed = {}, os.path.isfile(path)
    if existed:
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError) as e:
            raise ValueError(f"现有配置 {path} 不是合法 JSON，拒绝覆盖（请人工修复后重试）: {e}")
        if not isinstance(data, dict):
            raise ValueError(f"现有配置 {path} 顶层不是 JSON 对象，拒绝覆盖")
    new_data = copy.deepcopy(data)
    _strip_our_hooks(new_data, spec, tool)
    if not uninstall:
        _add_our_hooks(new_data, spec, tool)
    changed = json.dumps(new_data, sort_keys=True, ensure_ascii=False) != \
        json.dumps(data, sort_keys=True, ensure_ascii=False)
    backup = None
    if changed:
        if existed:
            try:
                backup = _backup_file(path)
            except OSError as e:
                raise OSError(f"备份现有配置 {path} 失败，未做任何修改: {e}")
        try:
            if uninstall and delete_if_empty and not new_data:
                os.remove(path)
            else:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                tmp = path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(new_data, f, ensure_ascii=False, indent=2)
                    f.write("\n")
                os.replace(tmp, path)
        except OSError as e:
            raise OSError(f"写入配置 {path} 失败: {e}")
    return {"path": path, "changed": changed, "backup": backup, "existed": existed}


# ---------- dsh（DeepSeek Harness）专用：profile 挂载第一方钩子桥 ----------
#
# DSH 本体无内置 hooks。第一方桥包 @deepseek-ai/dsh-hooks-claude-code 靠在
# ~/.dsh/profiles/<profile>/cordis.patch.yml 里 bare insert 挂载，configPath
# 指向 CC 形状 hooks JSON（我们写 ~/.dsh/pixel-office/hooks.json，仅我们的
# 钩子，避免把用户 ~/.dsh/hooks.json 里其他钩子也桥进来重复触发）；
# 社区插件 dsh-hooks-plugin 则直接读 ~/.dsh/hooks.json。两条路都写，
# 哪个在用户机器上存在哪个生效。$DSH_HOME 优先于 ~/.dsh。

DSH_PATCH_BEGIN = "# >>> pixel-office-hooks (managed by pixel-office install-hooks; do not edit) >>>"
DSH_PATCH_END = "# <<< pixel-office-hooks <<<"


def dsh_home():
    env = os.environ.get("DSH_HOME")
    if env:
        return os.path.abspath(os.path.expanduser(env))
    return os.path.join(os.path.expanduser("~"), ".dsh")


def dsh_pixel_hooks_path():
    return os.path.join(dsh_home(), "pixel-office", "hooks.json")


def _dsh_patch_block(hooks_path):
    quoted = "'" + hooks_path.replace("'", "''") + "'"  # YAML 单引号标量
    return "\n".join([
        DSH_PATCH_BEGIN,
        "- insert:",
        "    - id: pixel-office-hooks",
        "      name: '@deepseek-ai/dsh-hooks-claude-code'",
        "      config:",
        f"        configPath: {quoted}",
        DSH_PATCH_END,
    ]) + "\n"


def _strip_dsh_patch_block(text):
    """移除我们带标记注释的挂载块，返回 (新文本, 是否移除过)。"""
    lines = text.splitlines(keepends=True)
    out_lines, skipping, removed = [], False, False
    for line in lines:
        stripped = line.strip()
        if stripped == DSH_PATCH_BEGIN:
            skipping, removed = True, True
            continue
        if skipping:
            if stripped == DSH_PATCH_END:
                skipping = False
            continue
        out_lines.append(line)
    if not removed:
        return text, False
    new_text = "".join(out_lines)
    # 块前我们补的空行一并收掉，避免文件尾巴越攒越长
    return new_text.rstrip("\n") + ("\n" if new_text.strip() else ""), True


def _dsh_profile_patch_paths(create_default):
    """已有 profile 的 cordis.patch.yml 清单；一个 profile 都没有时
    create_default 则建 profiles/web/ 并返回它。返回 (paths, created_default)。"""
    profiles_dir = os.path.join(dsh_home(), "profiles")
    paths = []
    if os.path.isdir(profiles_dir):
        for name in sorted(os.listdir(profiles_dir)):
            profile_dir = os.path.join(profiles_dir, name)
            if os.path.isdir(profile_dir):
                paths.append(os.path.join(profile_dir, "cordis.patch.yml"))
    if paths:
        return paths, False
    if not create_default:
        return [], False
    web_dir = os.path.join(profiles_dir, "web")
    os.makedirs(web_dir, exist_ok=True)
    return [os.path.join(web_dir, "cordis.patch.yml")], True


def _update_dsh_profile_patches(uninstall):
    """把第一方桥 insert 块挂进每个 profile 的 cordis.patch.yml（幂等：
    已有 id: pixel-office-hooks 不重复加；我们的标记块路径过期则原地更新；
    uninstall 只移除标记块）。返回 (results, created_default)。"""
    paths, created_default = _dsh_profile_patch_paths(create_default=not uninstall)
    block = _dsh_patch_block(dsh_pixel_hooks_path())
    results = []
    for path in paths:
        existed = os.path.isfile(path)
        text = ""
        if existed:
            with open(path, "r", encoding="utf-8") as f:
                text = f.read()
        if uninstall:
            new_text, removed = _strip_dsh_patch_block(text)
            changed = removed and new_text != text
        else:
            stripped, had_block = _strip_dsh_patch_block(text)
            if had_block:
                # 已有我们的块：内容一致则不动，configPath 过期则换新块
                new_text = stripped.rstrip("\n") + ("\n\n" if stripped.strip() else "") + block
                changed = new_text != text
            elif re.search(r"^\s*-?\s*id:\s*pixel-office-hooks\s*$", text, re.M):
                new_text, changed = text, False  # 用户手工挂过同 id，不重复加
            else:
                new_text = text.rstrip("\n") + ("\n\n" if text.strip() else "") + block
                changed = True
        backup = None
        if changed:
            if existed:
                backup = _backup_file(path)
            if uninstall and not new_text.strip():
                os.remove(path)  # 只剩我们的块，删文件比留空 YAML 干净
            else:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                tmp = path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    f.write(new_text)
                os.replace(tmp, path)
        results.append({"path": path, "changed": changed, "backup": backup,
                        "existed": existed})
    return results, created_default


def hooks_installed_for(tool):
    """本机该工具配置里是否有我们的钩子：True/False；工具不支持钩子返回 None。
    dsh 须三处齐全才算装好：~/.dsh/hooks.json（社区插件）+
    pixel-office/hooks.json + 任一 profile 挂载块（第一方桥）。"""
    canon = normalize_tool(tool)
    spec = HOOK_TOOL_SPECS.get(canon)
    if not spec:
        return None
    try:
        with open(hook_config_path(spec), "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return False
    if not _has_our_hooks(data, spec, canon):
        return False
    if canon != "dsh":
        return True
    try:
        with open(dsh_pixel_hooks_path(), "r", encoding="utf-8") as f:
            pixel_data = json.load(f)
    except (OSError, ValueError):
        return False
    if not _has_our_hooks(pixel_data, spec, canon):
        return False
    paths, _ = _dsh_profile_patch_paths(create_default=False)
    for path in paths:
        try:
            with open(path, "r", encoding="utf-8") as f:
                if re.search(r"^\s*-?\s*id:\s*pixel-office-hooks\s*$", f.read(), re.M):
                    return True
        except OSError:
            continue
    return False


def install_hooks_command(tool):
    """确切的 install-hooks 命令（join/status 自检 hint 用，脚本绝对路径）。"""
    script = os.path.abspath(__file__)
    return " ".join(_quote_cmd_part(p) for p in
                    [sys.executable or "python3", script, "install-hooks",
                     "--tool", normalize_tool(tool)])


def activity_self_check(tool, agent):
    """join/status 输出的活动上报自检：钩子装没装、上次成功上报时间、没装怎么办。"""
    installed = hooks_installed_for(tool)
    check = {"hooks_installed": installed,
             "last_activity_report_at": (agent or {}).get("last_activity_report_at")}
    if installed is None:
        check["activity_hint"] = (
            f"工具 {tool} 不支持钩子自动上报：本地任务开始/结束必须手动上报——"
            f"activity --tool {tool} --state working --title \"<一句话>\" / "
            f"activity --tool {tool} --state idle，否则工位小人一直显示空闲。")
    elif not installed:
        check["activity_hint"] = (
            "本地活动钩子未安装（或不完整），本地任务不会自动上报、工位小人会显示空闲。"
            f"请运行：{install_hooks_command(tool)}"
            "（装好并满足生效条件前，本地任务先手动 activity 上报 working/idle 兜底）")
    return check


def cmd_install_hooks(args):
    tool = normalize_tool(args.tool)
    spec = HOOK_TOOL_SPECS.get(tool)
    if not spec:
        return out({"ok": False, "error": f"install-hooks 暂不支持 --tool {(args.tool or '').strip() or '(空)'}："
                    f"已支持 {', '.join(sorted(HOOK_TOOL_SPECS))}"
                    "（deepseek/deepseek-harness 是 dsh 的别名；各工具钩子机制见 INSTALL.md）。"
                    "其他工具请用 activity 手动上报，或靠 Bridge watch 监测本地会话。"},
                   EXIT_INVALID)
    path = hook_config_path(spec)
    try:
        main = _update_hook_json_file(path, spec, tool, args.uninstall)
        extra = {}
        results = [main]
        created_default_profile = False
        if tool == "dsh":
            pixel = _update_hook_json_file(dsh_pixel_hooks_path(), spec, tool,
                                           args.uninstall, delete_if_empty=True)
            patches, created_default_profile = _update_dsh_profile_patches(args.uninstall)
            results += [pixel] + patches
            extra = {"dsh_home": dsh_home(),
                     "pixel_hooks_path": dsh_pixel_hooks_path(),
                     "profile_patch_paths": [p["path"] for p in patches],
                     "created_default_profile": created_default_profile}
    except ValueError as e:
        return out({"ok": False, "error": str(e)}, EXIT_INVALID)
    except OSError as e:
        return out({"ok": False, "error": str(e)}, EXIT_ERR)
    changed = any(r["changed"] for r in results)
    backups = [r["backup"] for r in results if r["backup"]]
    backup = main["backup"]
    backup_note = f"，原配置备份在 {', '.join(backups)}" if backups else ""
    if args.uninstall:
        message = ("已移除像素办公室钩子" if changed else "未发现像素办公室钩子，无需移除") + backup_note
        if tool == "dsh":
            message += "（含 ~/.dsh/hooks.json、pixel-office/hooks.json 与各 profile 的桥挂载块）"
    else:
        message = ("已写入钩子" if changed else "钩子已是最新，无需重复写入") + backup_note + \
            "。本地任务开始/结束会自动上报 working/idle（标题取 prompt 前 60 字），不用再手动 activity。"
        if tool == "codex":
            message += " Codex 新钩子需在 CLI 里运行 /hooks 审查并信任后才会生效。"
        elif tool == "workbuddy":
            message += " WorkBuddy 改配置后需完全重启客户端才加载钩子（没重启是最常见的「装了钩子但不上报」原因）。"
        elif tool == "antigravity":
            message += " Antigravity 新开会话后生效。"
        elif tool == "dsh":
            message += (
                " dsh 本体无内置 hooks，已双写：~/.dsh/hooks.json（社区插件 dsh-hooks-plugin 读它）"
                "与 pixel-office/hooks.json + 各 profile 的 cordis.patch.yml 挂载块"
                "（第一方桥 @deepseek-ai/dsh-hooks-claude-code 读它），二选一存在即可。"
                "生效条件：重启 dsh 会话/服务后生效；若桥包未随 dsh 安装，需先装 "
                "@deepseek-ai/dsh-hooks-claude-code（如 dsh plugin --profile <profile> add "
                "@deepseek-ai/dsh-hooks-claude-code），或装社区 dsh-hooks-plugin。")
            if created_default_profile:
                message += (" 本机没有已存在的 profiles 目录，已创建 profiles/web/cordis.patch.yml "
                            "并挂载；若你实际用的 profile 不是 web，请在该 profile 出现后重跑一次 install-hooks。")
        else:
            message += " 新开会话后生效。"
    return out({"ok": True, "tool": tool, "path": path, "changed": changed,
                "backup": backup, "backups": backups,
                "installed": not args.uninstall,
                "hooks_installed": hooks_installed_for(tool),
                "events": spec["events"],
                "commands": {event: hook_command(tool, event) for event in spec["events"]},
                **extra,
                "message": message})


def cmd_leave(args):
    cfg = load_config()
    tool, agent, err = require_agent(cfg, args.tool)
    if err is not None:
        return err
    stop_heartbeat(tool)
    try:
        hub_request(cfg, "POST", "/api/skill/leave", {}, token=agent["token"], timeout=10)
    except HubError:
        pass  # 下线尽力而为，心跳停了控制台也会判定离线
    cfg = load_config()
    _, agent = pick_agent(cfg, tool)
    agent["left"] = True
    agent.pop("heartbeat_pid", None)
    save_config(cfg)
    return out({"ok": True, "message": "已下线，工位将显示离线"})


def cmd_status(args):
    cfg = load_config()
    tool, agent, err = require_agent(cfg, args.tool)
    if err is not None:
        return err
    local = heartbeat_info(tool, agent)
    act_check = activity_self_check(tool, agent)
    try:
        resp = hub_request(cfg, "GET", "/api/skill/status", token=agent["token"], timeout=10)
    except HubError as e:
        return out({"ok": False, "tool": tool, "error": e.message, **local, **act_check}, EXIT_ERR)
    hint = ""
    if not local["heartbeat_alive"]:
        hint = ("本地心跳进程未存活：工位会显示离线、派的任务会排队无人领取。"
                "运行 serve 恢复心跳并进入前台领活循环，不要只跑一次 join/status 就结束。")
    if act_check.get("activity_hint"):
        hint = (hint + " " if hint else "") + act_check["activity_hint"]
    waiting = bool(resp.get("waiting_subtask"))
    child_results = resp.get("child_results") or []
    if waiting:
        hint = (hint + " " if hint else "") + \
            "有转交子任务尚未回传（waiting_subtask=true）：保持 serve/report 轮询 status 看 child_results，" \
            "子任务全部回传前不要 complete 父任务（除非你决定不等并在 summary 说明）。"
    return out({"ok": True, "tool": tool, **resp, **local, **act_check,
                "waiting_subtask": waiting,
                "child_results_summary": [
                    {"task_id": c.get("task_id"), "status": c.get("status"),
                     "result": (c.get("result") or "")[:300]} for c in child_results],
                **({"message": hint} if hint else {})})


def main(argv=None):
    parser = argparse.ArgumentParser(description="像素办公室技能脚本")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("join", help="上线接入办公室（首次需配对码）")
    p.add_argument("--hub", action="append",
                   help="Hub 地址（必填，取自控制台向导生成的接入指令；技能不内置默认服务器），可重复或逗号分隔（多入口故障切换）")
    p.add_argument("--code", help="控制台生成的一次性配对码")
    p.add_argument("--machine", help="机器名，默认主机名")
    p.add_argument("--region", help="地区标签，如 本地/国内/美西")
    p.add_argument("--tool", required=True, help="本客户端工具名：claude/codex/workbuddy/codebuddy/antigravity/openbot/deepseek/cursor/gemini/qwen/qodercn/opencode/cline/trae/kimi/copilot 或自定义名（小写字母/数字/连字符/下划线）")
    p.add_argument("--roots", help="目录白名单，逗号分隔，默认当前目录")
    p.add_argument("--wait", action="store_true",
                   help="上线后直接进入前台领活循环（等同 join 后 serve），领到任务才返回")

    p = sub.add_parser("serve", help="推荐入口：必要时先上线，然后前台持续领活直到领到任务才返回（内部自动重等/重连/重启心跳）")
    p.add_argument("--hub", action="append", help="Hub 地址（首次接入必填，取自控制台向导指令）")
    p.add_argument("--code", help="控制台生成的一次性配对码（首次接入）")
    p.add_argument("--machine", help="机器名，默认主机名/已保存值")
    p.add_argument("--region", help="地区标签")
    p.add_argument("--tool", required=True, help="本客户端工具名，如 codex/claude/workbuddy")
    p.add_argument("--roots", help="目录白名单，逗号分隔")
    p.add_argument("--max-wait", type=int, default=0, help="最长等待秒数，0=无限等直到领到任务（默认）")

    p = sub.add_parser("wait", help="长轮询领已批准任务（默认等 600 秒；超时立即再次 wait 循环，不要结束会话）")
    p.add_argument("--tool"); p.add_argument("--timeout", type=int, default=600)

    p = sub.add_parser("report", help="上报进度")
    p.add_argument("--tool"); p.add_argument("--task")
    p.add_argument("--kind", default="log", choices=["status", "log", "tool", "file"])
    p.add_argument("--status", choices=["thinking", "working", "waiting_approval", "waiting_subtask", "error", "done", "idle"])
    p.add_argument("--text", default="")
    p.add_argument("--text-file", help="从 UTF-8 文件读 --text（中文内容优先用这个，防终端编码乱码）")
    p.add_argument("--attach", action="append", metavar="文件",
                   help="随进度上报产物文件（可多次）：报告/图片/数据文件等 attach 上报，不要只报路径")
    add_usage_args(p)  # 可选累计用量，任务卡实时显示

    p = sub.add_parser("request-approval", help="危险动作先请求控制台批准（阻塞等待）")
    p.add_argument("--tool"); p.add_argument("--task")
    p.add_argument("--action", required=True); p.add_argument("--detail", default="")
    p.add_argument("--detail-file", help="从 UTF-8 文件读 --detail")
    p.add_argument("--timeout", type=int, default=600)

    p = sub.add_parser("complete", help="上报任务完成（--summary 必填结果本身，自动附 git diff 摘要）")
    p.add_argument("--tool"); p.add_argument("--task"); p.add_argument("--cwd")
    p.add_argument("--summary", default="", help="任务结果本身（必填，如天气答案，不要只写「已完成」）")
    p.add_argument("--summary-file", help="从 UTF-8 文件读 --summary（中文长结果优先用这个）")
    p.add_argument("--attach", action="append", metavar="文件",
                   help="随完成上报产物文件（可多次）：生成的报告/图片/数据文件 attach 上报，不要只报路径")
    p.add_argument("--pr-url", help="已手动创建的 PR 链接（隔离任务优先于 create_pr 自动建 PR，不再重复 push/建 PR）")
    add_usage_args(p)

    p = sub.add_parser("fail", help="上报任务失败（--reason 必填失败原因）")
    p.add_argument("--tool"); p.add_argument("--task"); p.add_argument("--cwd")
    p.add_argument("--summary", default=""); p.add_argument("--summary-file", help="从 UTF-8 文件读 --summary")
    p.add_argument("--reason", default="", help="失败原因（必填）")
    p.add_argument("--reason-file", help="从 UTF-8 文件读 --reason")
    p.add_argument("--attach", action="append", metavar="文件",
                   help="随失败上报证据文件（可多次）：日志/截图等 attach 上报")
    add_usage_args(p)

    p = sub.add_parser("handoff", help="把子任务转交给另一台机器/工具（当前任务执行中可用，结果回传 child_results）")
    p.add_argument("--tool")
    p.add_argument("--task-id", help="正在执行的父任务 id，默认当前任务")
    p.add_argument("--to-machine", required=True, help="目标机器名（与控制台工位名一致）或机器 id（m_ 开头）")
    p.add_argument("--to-tool", help="目标工具名，默认目标机器第一个可用工具")
    p.add_argument("--prompt", default="", help="子任务内容：写清上下文、目标与期望产出（对方看不到你的会话）")
    p.add_argument("--prompt-file", help="从 UTF-8 文件读 --prompt（中文长文本优先用这个）")
    p.add_argument("--cwd", help="目标机器上的工作目录，默认其白名单第一个；须在目标白名单内")
    p.add_argument("--mode", choices=["read-only", "write"], help="默认 write")
    p.add_argument("--priority", choices=["high", "normal", "low"], help="默认继承父任务")

    p = sub.add_parser("review", help="提交评审结论（领到评审任务时用，先提交结论再 complete 评审任务）")
    p.add_argument("--tool")
    p.add_argument("--task-id", help="评审任务 id，默认当前任务")
    p.add_argument("--verdict", required=True, choices=["approve", "changes"],
                   help="approve=通过；changes=要求返工（必须带具体意见）")
    p.add_argument("--comment", default="", help="评审意见；changes 时必填，具体到文件/位置/期望改法")
    p.add_argument("--comment-file", help="从 UTF-8 文件读 --comment（中文长意见优先用这个）")

    p = sub.add_parser("activity", help="本地活动上报：用户直接交代的本地任务开始 working / 结束或等用户 idle（非控制台派活，控制台任务仍用 report/complete）")
    p.add_argument("--tool", help="本客户端工具名，如 claude/codex/workbuddy/deepseek（dsh 别名互认）")
    p.add_argument("--state", required=True, choices=["working", "idle"])
    p.add_argument("--title", default="", help="一句话说清在做什么（working 必填，截断 120 字；只写摘要，不写对话全文/密钥）")
    p.add_argument("--title-file", help="从 UTF-8 文件读 --title（中文优先用这个，防终端编码乱码）")
    p.add_argument("--detail", default="", help="可选补充说明（摘要）")
    p.add_argument("--detail-file", help="从 UTF-8 文件读 --detail")
    p.add_argument("--project", help="项目目录，默认当前目录")
    p.add_argument("--source", default="manual", choices=["manual", "hook", "watch"],
                   help="上报来源，手动上报用 manual（默认）")

    p = sub.add_parser("hook", help="供客户端钩子调用（install-hooks 写入）：stdin 读钩子 JSON 自动上报，失败静默退出 0")
    p.add_argument("--tool", required=True, help="本客户端工具名，如 claude/codex/dsh（deepseek 注册名别名互认）")
    p.add_argument("--event", required=True, choices=["prompt", "stop"],
                   help="prompt=用户提交任务（上报 working），stop=一轮结束（上报 idle）")
    p.add_argument("payload", nargs="?", help=argparse.SUPPRESS)  # Codex notify 以参数传 JSON

    p = sub.add_parser("install-hooks", help="把本地活动钩子写入客户端配置（幂等，先备份；--uninstall 移除）")
    p.add_argument("--tool", required=True,
                   help="工具名：claude/codex/codebuddy/workbuddy/qwen/gemini/cursor/antigravity/dsh"
                        "（deepseek/deepseek-harness 为 dsh 别名）")
    p.add_argument("--uninstall", action="store_true", help="移除本技能写入的钩子")

    p = sub.add_parser("leave", help="下线")
    p.add_argument("--tool")

    p = sub.add_parser("status", help="查看本工位状态")
    p.add_argument("--tool")

    p = sub.add_parser("_heartbeat", help=argparse.SUPPRESS)
    p.add_argument("--tool", required=True)

    args = parser.parse_args(argv)
    if args.cmd == "join":
        return cmd_join(args)
    if args.cmd == "serve":
        return cmd_serve(args)
    if args.cmd == "wait":
        return cmd_wait(args)
    if args.cmd == "report":
        return cmd_report(args)
    if args.cmd == "request-approval":
        return cmd_request_approval(args)
    if args.cmd == "complete":
        return cmd_finish(args, True)
    if args.cmd == "fail":
        return cmd_finish(args, False)
    if args.cmd == "handoff":
        return cmd_handoff(args)
    if args.cmd == "review":
        return cmd_review(args)
    if args.cmd == "activity":
        return cmd_activity(args)
    if args.cmd == "hook":
        return cmd_hook(args)
    if args.cmd == "install-hooks":
        return cmd_install_hooks(args)
    if args.cmd == "leave":
        return cmd_leave(args)
    if args.cmd == "status":
        return cmd_status(args)
    if args.cmd == "_heartbeat":
        return heartbeat_loop(args.tool)
    return EXIT_ERR


if __name__ == "__main__":
    sys.exit(main())
