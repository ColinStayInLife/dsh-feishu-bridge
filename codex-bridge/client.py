#!/usr/bin/env python3
"""Codex 控制服务的客户端（跨平台）。

被三处调用：
  1. 飞书桥的 `codex_commands.py`（`from client import call`）
  2. DSH 的 codex_control 工具
  3. 本地诊断：`python client.py status`

传输方式按平台分派：
  · POSIX  → Unix domain socket（默认路径 `$XDG_RUNTIME_DIR/dsh-codex-control.sock`）
             更安全：文件系统权限即可控制访问，不占用端口
  · Windows → TCP 回环 `127.0.0.1:4510`（Windows 上 AF_UNIX 支持有限且路径语义不同）

环境变量（两端需一致）：
  DSH_CODEX_CONTROL_SOCKET  POSIX 下覆盖 socket 路径
  DSH_CODEX_CONTROL_HOST    Windows 下覆盖主机（默认 127.0.0.1）
  DSH_CODEX_CONTROL_PORT    Windows 下覆盖端口（默认 4510）
"""
import argparse
import json
import os
from pathlib import Path
import socket
import sys
import uuid

IS_WINDOWS = sys.platform == 'win32'

# 与 service.py 保持完全一致的地址解析逻辑
TCP_HOST = os.environ.get('DSH_CODEX_CONTROL_HOST', '127.0.0.1')
TCP_PORT = int(os.environ.get('DSH_CODEX_CONTROL_PORT', '4510'))

if IS_WINDOWS:
    SOCKET = None
    ADDRESS = (TCP_HOST, TCP_PORT)
else:
    _default_runtime = os.environ.get('XDG_RUNTIME_DIR') or f'/run/user/{os.getuid()}'
    SOCKET = Path(os.environ.get('DSH_CODEX_CONTROL_SOCKET')
                  or Path(_default_runtime) / 'dsh-codex-control.sock')
    ADDRESS = str(SOCKET)

MAX_REPLY_BYTES = 2 * 1024 * 1024
DEFAULT_TIMEOUT = 55


def _open_connection(timeout: int = DEFAULT_TIMEOUT) -> socket.socket:
    """建立到控制服务的连接。"""
    if IS_WINDOWS:
        conn = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        conn.settimeout(timeout)
        conn.connect(ADDRESS)
    else:
        conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        conn.settimeout(timeout)
        conn.connect(ADDRESS)
    return conn


def call(action, params=None, request_id=None):
    """调用控制服务的一个动作，返回结果字典。失败抛 RuntimeError。"""
    envelope = {
        'id': request_id or str(uuid.uuid4()),
        'action': action,
        'params': params or {},
    }
    conn = _open_connection()
    try:
        conn.sendall((json.dumps(envelope, ensure_ascii=False) + '\n').encode())
        with conn.makefile('rb') as reader:
            raw = reader.readline(MAX_REPLY_BYTES + 1)
    finally:
        conn.close()

    if len(raw) > MAX_REPLY_BYTES:
        raise RuntimeError('控制服务回复超过大小限制。')
    if not raw:
        raise RuntimeError('控制服务断开连接（无回复）。')

    response = json.loads(raw)
    if not response.get('ok'):
        raise RuntimeError(response.get('error', '控制服务调用失败。'))
    return response['result']


def describe_transport() -> str:
    if IS_WINDOWS:
        return f'tcp://{ADDRESS[0]}:{ADDRESS[1]}'
    return f'unix://{ADDRESS}'


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Codex 控制服务客户端')
    parser.add_argument('action', nargs='?', default='status')
    parser.add_argument('params', nargs='?', default='{}')
    parser.add_argument('--transport', action='store_true', help='只打印当前传输地址')
    args = parser.parse_args()

    if args.transport:
        print(describe_transport())
        raise SystemExit(0)

    try:
        result = call(args.action, json.loads(args.params))
    except Exception as exc:
        print(json.dumps({'error': str(exc), 'transport': describe_transport()},
                         ensure_ascii=False, indent=2))
        raise SystemExit(1)
    print(json.dumps(result, ensure_ascii=False, indent=2))
