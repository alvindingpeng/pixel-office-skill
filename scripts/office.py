#!/usr/bin/env python3
"""pixel-office 技能脚本：让 agent 客户端（Codex/Claude/Qoder/Qwen）接入像素办公室控制台。

Python 3 标准库单文件，跨 Mac/Windows/Linux，零依赖。
子命令：join / wait / report / request-approval / complete / fail / leave / status
退出码：0 成功；1 其他错误；2 超时/无任务；3 未配对；4 审批被拒；5 本地校验失败。
所有输出为 JSON（给 agent 读），不要把令牌打印给用户或写进代码仓库。
"""
import argparse
import json
import os
import platform
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

EXIT_OK, EXIT_ERR, EXIT_TIMEOUT, EXIT_UNPAIRED, EXIT_REJECTED, EXIT_INVALID = 0, 1, 2, 3, 4, 5


def out(obj, code=EXIT_OK):
    print(json.dumps(obj, ensure_ascii=False))
    return code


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


def pick_agent(cfg, tool):
    agents = cfg.get("agents", {})
    if tool:
        return tool, agents.get(tool)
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


def require_agent(cfg, tool):
    name, agent = pick_agent(cfg, tool)
    if not agent or not agent.get("token"):
        return None, None, out({"ok": False, "error": "尚未配对，请先运行 join（需要控制台生成的一次性配对码）"}, EXIT_UNPAIRED)
    return name, agent, None


# ---------- 心跳后台进程 ----------

def heartbeat_loop(tool):
    interval = float(os.environ.get("PIXEL_OFFICE_HEARTBEAT_SEC", "10"))
    while True:
        cfg = load_config()
        _, agent = pick_agent(cfg, tool)
        if not agent or not agent.get("token") or agent.get("left"):
            return 0
        try:
            hub_request(cfg, "POST", "/api/bridge/heartbeat", {}, token=agent["token"], timeout=10)
        except HubError:
            pass
        time.sleep(interval)


def start_heartbeat(tool):
    stop_heartbeat(tool)
    kwargs = {}
    if os.name == "nt":
        kwargs["creationflags"] = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    proc = subprocess.Popen(
        [sys.executable, os.path.abspath(__file__), "_heartbeat", "--tool", tool],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, **kwargs)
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
    agent["heartbeat_pid"] = start_heartbeat(tool)
    save_config(cfg)
    return out({"ok": True, "machine_id": resp["machine_id"], "tool": tool,
                "machine_name": machine, "region": region, "roots": roots,
                "message": "已上线到像素办公室。接下来运行 wait 领任务（控制台批准的任务才能领到）。"})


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
                        "message": "暂无已批准任务，可稍后再次 wait"}, EXIT_TIMEOUT)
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
            agent["current_task"] = {"id": task["id"], "cwd": task["cwd"],
                                     "started_at": time.time()}
            save_config(cfg)
            return out({"ok": True, "task": task,
                        "message": "已领到控制台批准的任务。先 report 开始，再动手；危险动作先 request-approval。"})
        # task 为空但未到总超时，继续长轮询


def cmd_report(args):
    cfg = load_config()
    tool, agent, err = require_agent(cfg, args.tool)
    if err is not None:
        return err
    task_id = args.task or (agent.get("current_task") or {}).get("id", "")
    try:
        hub_request(cfg, "POST", "/api/skill/report",
                    {"task_id": task_id, "kind": args.kind, "status": args.status or "",
                     "text": args.text or ""}, token=agent["token"])
    except HubError as e:
        return out({"ok": False, "error": e.message}, EXIT_ERR)
    return out({"ok": True})


def cmd_request_approval(args):
    cfg = load_config()
    tool, agent, err = require_agent(cfg, args.tool)
    if err is not None:
        return err
    task_id = args.task or (agent.get("current_task") or {}).get("id", "")
    try:
        ap = hub_request(cfg, "POST", "/api/skill/approval-requests",
                         {"task_id": task_id, "action": args.action, "detail": args.detail or ""},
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


def cmd_finish(args, success):
    cfg = load_config()
    tool, agent, err = require_agent(cfg, args.tool)
    if err is not None:
        return err
    current = agent.get("current_task") or {}
    task_id = args.task or current.get("id", "")
    if not task_id:
        return out({"ok": False, "error": "没有当前任务，请用 --task 指定"}, EXIT_INVALID)
    cwd = args.cwd or current.get("cwd") or os.getcwd()
    if not cwd_in_roots(cwd, agent.get("roots")):
        return out({"ok": False, "error": f"任务目录 {cwd} 不在 join 时声明的白名单 {agent.get('roots')} 内，拒绝上报完成"}, EXIT_INVALID)
    diff, changed = git_report(cwd)
    duration_ms = int((time.time() - current.get("started_at", time.time())) * 1000) if current else 0
    body = {"task_id": task_id, "final_output": args.summary or "",
            "reason": getattr(args, "reason", "") or "",
            "diff_stat": diff, "changed_files": changed, "duration_ms": duration_ms}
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
                "message": "已上报" + ("完成" if success else "失败") + "。可继续 wait 领下一个任务。"})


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
    try:
        resp = hub_request(cfg, "GET", "/api/skill/status", token=agent["token"], timeout=10)
    except HubError as e:
        return out({"ok": False, "error": e.message}, EXIT_ERR)
    return out({"ok": True, "tool": tool, **resp})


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

    p = sub.add_parser("wait", help="长轮询领已批准任务")
    p.add_argument("--tool"); p.add_argument("--timeout", type=int, default=120)

    p = sub.add_parser("report", help="上报进度")
    p.add_argument("--tool"); p.add_argument("--task")
    p.add_argument("--kind", default="log", choices=["status", "log", "tool", "file"])
    p.add_argument("--status", choices=["thinking", "working", "waiting_approval", "error", "done", "idle"])
    p.add_argument("--text", default="")

    p = sub.add_parser("request-approval", help="危险动作先请求控制台批准（阻塞等待）")
    p.add_argument("--tool"); p.add_argument("--task")
    p.add_argument("--action", required=True); p.add_argument("--detail", default="")
    p.add_argument("--timeout", type=int, default=600)

    p = sub.add_parser("complete", help="上报任务完成（自动附 git diff 摘要）")
    p.add_argument("--tool"); p.add_argument("--task"); p.add_argument("--cwd")
    p.add_argument("--summary", default="")

    p = sub.add_parser("fail", help="上报任务失败")
    p.add_argument("--tool"); p.add_argument("--task"); p.add_argument("--cwd")
    p.add_argument("--summary", default=""); p.add_argument("--reason", default="")

    p = sub.add_parser("leave", help="下线")
    p.add_argument("--tool")

    p = sub.add_parser("status", help="查看本工位状态")
    p.add_argument("--tool")

    p = sub.add_parser("_heartbeat", help=argparse.SUPPRESS)
    p.add_argument("--tool", required=True)

    args = parser.parse_args(argv)
    if args.cmd == "join":
        return cmd_join(args)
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
    if args.cmd == "leave":
        return cmd_leave(args)
    if args.cmd == "status":
        return cmd_status(args)
    if args.cmd == "_heartbeat":
        return heartbeat_loop(args.tool)
    return EXIT_ERR


if __name__ == "__main__":
    sys.exit(main())
