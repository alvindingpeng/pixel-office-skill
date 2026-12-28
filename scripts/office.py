#!/usr/bin/env python3
"""pixel-office 技能脚本：让 agent 客户端（Codex/Claude/Qoder/Qwen）接入像素办公室控制台。

Python 3 标准库单文件，跨 Mac/Windows/Linux，零依赖。
子命令：serve（推荐：上线+前台持续领活）/ join / wait / report / request-approval / handoff / review / complete / fail / leave / status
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
    """领取任务：保存 current_task、下载输入附件，并把任务完整 JSON 以 UTF-8 写文件（prompt/cwd 以文件为准）。"""
    local_atts = download_input_attachments(cfg, agent, task)
    if local_atts:
        task["local_attachments"] = local_atts
    agent["current_task"] = {"id": task["id"], "cwd": task["cwd"],
                             "started_at": time.time()}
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
    result = {"ok": True, "machine_id": resp["machine_id"], "tool": tool,
                "machine_name": machine, "region": region, "roots": roots,
                **info, "heartbeat_healthy": healthy,
                "message": "已上线到像素办公室。**现在必须立即在前台运行 serve 持续领活**（serve --tool <工具名>，领到任务才返回）："
                           "不要 join 完就结束会话汇报，"
                           "否则控制台派的任务会一直排队无人领取。只有用户明确说下线才 leave。"
                           + ("" if healthy else " 警告：心跳进程自检未通过（见 heartbeat_* 字段），"
                              "工位可能很快显示离线；请把 heartbeat_last_error 告诉用户，并保持 serve 前台循环（serve 本身也会保持在线）。")}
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
            task_file = claim_task(cfg, tool, agent, task)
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
    _, agent = pick_agent(cfg, tool)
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
    print(json.dumps({"ok": True, "event": "serving", "tool": tool,
                      "message": "已进入前台领活循环，持续等待控制台派活。命令返回前不要结束回合；"
                                 "领到任务后执行并 complete/fail，然后再次运行 serve。"},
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
            task_file = claim_task(cfg, tool, agent, task)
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
    cwd = args.cwd or current.get("cwd") or os.getcwd()
    if not cwd_in_roots(cwd, agent.get("roots")):
        return out({"ok": False, "error": f"任务目录 {cwd} 不在 join 时声明的白名单 {agent.get('roots')} 内，拒绝上报完成"}, EXIT_INVALID)
    diff, changed = git_report(cwd)
    duration_ms = int((time.time() - current.get("started_at", time.time())) * 1000) if current else 0
    usage, uerr = usage_from_args(args)
    if uerr:
        return out({"ok": False, "error": uerr}, EXIT_INVALID)
    uploaded, aerr = upload_attachments(cfg, agent, task_id, getattr(args, "attach", None))
    if aerr:
        return out({"ok": False, "error": aerr + "。任务尚未上报" +
                    ("完成" if success else "失败") + "，修好附件后重试同一命令"}, EXIT_INVALID)
    body = {"task_id": task_id, "final_output": summary if success else (summary or reason),
            "reason": reason,
            "diff_stat": diff, "changed_files": changed, "duration_ms": duration_ms}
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
    try:
        resp = hub_request(cfg, "GET", "/api/skill/status", token=agent["token"], timeout=10)
    except HubError as e:
        return out({"ok": False, "tool": tool, "error": e.message, **local}, EXIT_ERR)
    hint = ""
    if not local["heartbeat_alive"]:
        hint = ("本地心跳进程未存活：工位会显示离线、派的任务会排队无人领取。"
                "运行 serve 恢复心跳并进入前台领活循环，不要只跑一次 join/status 就结束。")
    waiting = bool(resp.get("waiting_subtask"))
    child_results = resp.get("child_results") or []
    if waiting:
        hint = (hint + " " if hint else "") + \
            "有转交子任务尚未回传（waiting_subtask=true）：保持 serve/report 轮询 status 看 child_results，" \
            "子任务全部回传前不要 complete 父任务（除非你决定不等并在 summary 说明）。"
    return out({"ok": True, "tool": tool, **resp, **local,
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
    if args.cmd == "leave":
        return cmd_leave(args)
    if args.cmd == "status":
        return cmd_status(args)
    if args.cmd == "_heartbeat":
        return heartbeat_loop(args.tool)
    return EXIT_ERR


if __name__ == "__main__":
    sys.exit(main())
