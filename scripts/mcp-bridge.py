#!/usr/bin/env python3
"""像素办公室 MCP stdio 桥：给不支持远程 MCP 的客户端用。

把本地 stdio JSON-RPC（每行一条）转发到 Hub 的 Streamable HTTP MCP 端点
（POST {HUB}/mcp，Bearer MCP Token 鉴权），响应写回 stdout。
通知（无 id）转发后不回响应；转发失败回 JSON-RPC error。

配置（环境变量优先，也可用命令行参数）：
  PIXEL_OFFICE_HUB        Hub 地址，如 https://office.example.com（可带 /mcp 后缀）
  PIXEL_OFFICE_MCP_TOKEN  控制台「服务器设置 → MCP 接入」生成的 Token

用法示例（Claude Code 本地 stdio 方式）：
  claude mcp add pixel-office \
    --env PIXEL_OFFICE_HUB=https://office.example.com \
    --env PIXEL_OFFICE_MCP_TOKEN=mcp_xxx \
    -- python3 ~/.agents/skills/pixel-office/scripts/mcp-bridge.py

仅 Python 标准库，零依赖。日志写 stderr，不污染 stdout 协议通道。
"""

import argparse
import json
import os
import sys
import urllib.error
import urllib.request


def log(*args):
    print("[mcp-bridge]", *args, file=sys.stderr, flush=True)


def endpoint(hub):
    hub = hub.strip().rstrip("/")
    if hub.endswith("/mcp"):
        return hub
    return hub + "/mcp"


def forward(url, token, payload):
    """POST 一条 JSON-RPC 消息，返回 (status, body_bytes)。"""
    req = urllib.request.Request(
        url,
        data=payload,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "Authorization": "Bearer " + token,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def main():
    parser = argparse.ArgumentParser(description="像素办公室 MCP stdio 桥")
    parser.add_argument("--hub", default=os.environ.get("PIXEL_OFFICE_HUB", ""),
                        help="Hub 地址（默认读 PIXEL_OFFICE_HUB）")
    parser.add_argument("--token", default=os.environ.get("PIXEL_OFFICE_MCP_TOKEN", ""),
                        help="MCP Token（默认读 PIXEL_OFFICE_MCP_TOKEN）")
    args = parser.parse_args()
    if not args.hub or not args.token:
        log("缺少配置：请设 PIXEL_OFFICE_HUB 与 PIXEL_OFFICE_MCP_TOKEN"
            "（Token 在办公室控制台「服务器设置 → MCP 接入」生成）")
        return 2
    url = endpoint(args.hub)
    log("转发 stdio <->", url)

    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            log("收到非 JSON 行，已忽略")
            continue
        is_notification = isinstance(msg, dict) and "id" not in msg
        try:
            status, body = forward(url, args.token, line.encode("utf-8"))
        except Exception as e:  # 网络错误：回 JSON-RPC error，不退出
            log("转发失败:", e)
            if not is_notification:
                err = {"jsonrpc": "2.0", "id": msg.get("id"),
                       "error": {"code": -32000, "message": f"连接 Hub 失败: {e}"}}
                out.write(json.dumps(err, ensure_ascii=False) + "\n")
                out.flush()
            continue
        if is_notification:
            continue  # Hub 对通知回 202 无体，stdio 侧同样不回
        if body:
            # Hub 返回单条 JSON-RPC 响应，原样转发（确保一行）
            try:
                resp = json.loads(body.decode("utf-8"))
                out.write(json.dumps(resp, ensure_ascii=False) + "\n")
            except (ValueError, UnicodeDecodeError):
                err = {"jsonrpc": "2.0", "id": msg.get("id"),
                       "error": {"code": -32000,
                                 "message": f"Hub 返回非 JSON（HTTP {status}）"}}
                out.write(json.dumps(err, ensure_ascii=False) + "\n")
            out.flush()
        else:
            err = {"jsonrpc": "2.0", "id": msg.get("id"),
                   "error": {"code": -32000, "message": f"Hub 无响应体（HTTP {status}）"}}
            out.write(json.dumps(err, ensure_ascii=False) + "\n")
            out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
