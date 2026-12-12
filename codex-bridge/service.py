#!/usr/bin/env python3
"""Persistent, local-only Codex controller. Execution lives in a separate service."""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import queue
import socket
import socketserver
import sys
import sqlite3
import threading
import time
import uuid

from websockets.sync.client import connect as websocket_connect

HOME = Path(__file__).resolve().parent
# --- 传输层：POSIX 用 Unix socket（更安全），Windows 用 TCP 回环 ---
IS_WINDOWS = sys.platform == 'win32'
TCP_HOST = os.environ.get('DSH_CODEX_CONTROL_HOST', '127.0.0.1')
TCP_PORT = int(os.environ.get('DSH_CODEX_CONTROL_PORT', '4510'))

if IS_WINDOWS:
    RUNTIME = None
    SOCKET = None
    ADDRESS = (TCP_HOST, TCP_PORT)
else:
    RUNTIME = Path(os.environ.get('XDG_RUNTIME_DIR') or f'/run/user/{os.getuid()}')
    SOCKET = Path(os.environ.get('DSH_CODEX_CONTROL_SOCKET')
                  or RUNTIME / 'dsh-codex-control.sock')
    ADDRESS = str(SOCKET)

# 新建/导入会话时的默认工作目录。
# 原值是一个 Linux 路径（/home/clawdbot/...），在 Windows 上必然触发「项目目录不存在」。
# 用 DSH_CODEX_DEFAULT_CWD 覆盖；没设时 POSIX 沿原默认、Windows 落在家目录。
_POSIX_DEFAULT_CWD = '/home/clawdbot/xiaoxinghua ranliaodianchi/miniaturized-ht-pemfc'
DEFAULT_CWD = (os.environ.get('DSH_CODEX_DEFAULT_CWD')
               or (str(Path.home()) if IS_WINDOWS else _POSIX_DEFAULT_CWD))
# 桥新建/导入会话时的默认模型。
# 必须显式给：codex 全局 config.toml 的 model= 是 deepseek-flash，而 codex 这里是
# ChatGPT 登录（auth_mode=chatgpt），两者不匹配会直接 400
# "The 'deepseek-flash' model is not supported when using Codex with a ChatGPT account"。
# 实测可用：gpt-6-astra（VS Code 与桥的旧会话都用的这个）。可用 DSH_CODEX_MODEL 覆盖。
DEFAULT_MODEL = os.environ.get('DSH_CODEX_MODEL', 'gpt-6-astra')
log = logging.getLogger('dsh-codex')


class ControlError(Exception):
    pass


class AppServer:
    def __init__(self, events):
        self.events = events
        self.pending = {}
        self.lock = threading.RLock()
        self.connect_lock = threading.Lock()
        self.ws = None
        self.ready = False
        self.generation = 0

    def connect(self):
        with self.connect_lock:
            if self.ready:
                return
            token = (HOME / 'appserver.token').read_text().strip()
            ws = websocket_connect('ws://127.0.0.1:4507', proxy=None,
                                   additional_headers={'Authorization': 'Bearer ' + token},
                                   open_timeout=5, max_size=16 * 1024 * 1024)
            with self.lock:
                self.ws = ws
                self.generation += 1
                gen = self.generation
            threading.Thread(target=self.reader, args=(ws, gen), daemon=True).start()
            try:
                self.call('initialize', {
                    'clientInfo': {'name': 'dsh_codex_bridge', 'title': 'DSH Codex Bridge', 'version': '1.0.0'},
                    'capabilities': {'experimentalApi': True},
                }, connect=False)
                ws.send(json.dumps({'method': 'initialized', 'params': {}}))
                self.ready = True
            except Exception:
                ws.close()
                raise

    def reader(self, ws, gen):
        try:
            for raw in ws:
                m = json.loads(raw)
                if 'id' in m and 'method' not in m:
                    with self.lock:
                        q = self.pending.get(m['id'])
                    if q:
                        q.put(m)
                elif 'method' in m:
                    # Deltas can be numerous; persist completed messages and lifecycle events.
                    if not m['method'].endswith('/delta'):
                        self.events.put((gen, m))
        except Exception as exc:
            log.warning('App Server disconnected: %s', type(exc).__name__)
        finally:
            with self.lock:
                if self.ws is ws:
                    self.ready = False
                    self.ws = None
                    for q in self.pending.values():
                        q.put({'error': {'message': '执行服务连接中断；指令结果未知，请先查看状态，不要直接重发。'}})
                    self.events.put((gen, {'method': '_disconnected', 'params': {}}))

    def call(self, method, params, timeout=45, connect=True):
        if connect:
            self.connect()
        ident = str(uuid.uuid4())
        q = queue.Queue()
        with self.lock:
            self.pending[ident] = q
            ws = self.ws
        try:
            if ws is None:
                raise ControlError('Codex 执行服务暂不可用。')
            ws.send(json.dumps({'id': ident, 'method': method, 'params': params}))
            try:
                m = q.get(timeout=timeout)
            except queue.Empty:
                raise ControlError('请求超时，执行结果未知；请查看状态。桥接不会自动重发。')
            if 'error' in m:
                raise ControlError(str(m['error'].get('message', 'Codex 调用失败'))[:1200])
            return m.get('result', {})
        finally:
            with self.lock:
                self.pending.pop(ident, None)

    def respond(self, ident, result, generation):
        with self.lock:
            if not self.ready or generation != self.generation:
                raise ControlError('这个问题所属的连接已失效，请重新查看当前状态。')
            self.ws.send(json.dumps({'id': ident, 'result': result}))


class Store:
    def __init__(self, path):
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript('''
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS threads(id TEXT PRIMARY KEY,title TEXT,cwd TEXT,status TEXT,turn_id TEXT,updated REAL);
            CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY AUTOINCREMENT,thread_id TEXT,kind TEXT,text TEXT,created REAL);
            CREATE TABLE IF NOT EXISTS bindings(channel TEXT PRIMARY KEY,thread_id TEXT);
            CREATE TABLE IF NOT EXISTS watchers(channel TEXT,thread_id TEXT,cursor INTEGER,PRIMARY KEY(channel,thread_id));
            CREATE TABLE IF NOT EXISTS operations(id TEXT PRIMARY KEY,request TEXT,response TEXT,created REAL);
        ''')
        self.db.commit()

    def execute(self, sql, args=()):
        with self.lock:
            cur = self.db.execute(sql, args)
            self.db.commit()
            return [dict(x) for x in cur.fetchall()]

    def event(self, tid, kind, text):
        self.execute('INSERT INTO events(thread_id,kind,text,created) VALUES(?,?,?,?)',
                     (tid, kind, str(text)[:14000], time.time()))


class Controller:
    def __init__(self, path=HOME / 'state.sqlite', app=None):
        self.store = Store(path)
        self.queue = queue.Queue()
        self.app = app or AppServer(self.queue)
        self.dispatch_lock = threading.RLock()
        self.requests_lock = threading.RLock()
        self.requests = {}
        self.stopping = threading.Event()
        self.last_output = {}

    def start(self):
        threading.Thread(target=self.event_worker, daemon=True).start()
        threading.Thread(target=self.reconnect_worker, daemon=True).start()

    def managed(self, tid):
        rows = self.store.execute('SELECT * FROM threads WHERE id=?', (tid,))
        if not rows:
            raise ControlError('会话不属于独立服务；请先新建，或用“导入”复制历史到独立会话。')
        return rows[0]

    def resolve(self, p):
        tid = p.get('thread_id')
        if not tid and p.get('channel'):
            rows = self.store.execute('SELECT thread_id FROM bindings WHERE channel=?', (p['channel'],))
            tid = rows[0]['thread_id'] if rows else None
        if not tid:
            raise ControlError('尚未选择会话。发送 /codex 新建 任务名称，或 /codex 选择 会话ID。')
        self.managed(tid)
        return tid

    def bind(self, channel, tid):
        self.store.execute('INSERT OR REPLACE INTO bindings VALUES(?,?)', (channel, tid))

    def adopt(self, p):
        """接管一个已存在的 Codex 会话（例如 VS Code 里那个），而不是复制成新会话。

        与 fork 的区别：fork 生成新 threadId（上下文是快照，之后两边分叉）；
        adopt 直接用原 threadId 注册，之后 send 会走 thread/resume，
        所以是**同一个会话**。Codex 对同一会话的每次续写各写一个 rollout 分片，
        因此不会和 VS Code 抢同一个文件。
        """
        tid = str(p.get('thread_id') or '').strip()
        if not tid:
            raise ControlError('接管需要会话ID。')
        # 校验字段：只允许 Codex 会话 ID 的形状，避免把任意字符串写进 threads 表
        if len(tid) != 36 or tid.count('-') != 4:
            raise ControlError('会话ID格式不正确（应为 36 位 UUID）。')
        rows = self.store.execute('SELECT * FROM threads WHERE id=?', (tid,))
        if not rows:
            try:
                thread = self.app.call('thread/read', {'threadId': tid})['thread']
            except Exception as exc:
                raise ControlError('这个会话不在 Codex 服务里，无法接管：%s' % exc)
            cwd = str(p.get('cwd') or thread.get('cwd') or DEFAULT_CWD)
            if not Path(cwd).is_dir():
                # 源会话的工作目录可能已被移动/删除，退回默认项目而不是直接失败
                log.warning('Adopted thread cwd missing, falling back: %s', cwd)
                cwd = DEFAULT_CWD
            title = str(p.get('title') or thread.get('name') or '接管的外部会话')[:120]
            live = (thread.get('status') or {}).get('type') == 'active'
            self.store.execute('INSERT OR REPLACE INTO threads VALUES(?,?,?,?,?,?)',
                               (tid, title, cwd, 'active' if live else 'idle',
                                None, time.time()))
            log.info('Adopted external thread %s (%s) cwd=%s', tid, title, cwd)
        if p.get('channel'):
            self.bind(p['channel'], tid)
            self.watch(p['channel'], tid)
        return self.managed(tid)

    def watch(self, channel, tid, enabled=True):
        if not channel:
            raise ControlError('通知需要指定渠道。')
        if enabled:
            cursor = self.store.execute('SELECT COALESCE(MAX(seq),0) AS n FROM events')[0]['n']
            self.store.execute('INSERT OR IGNORE INTO watchers VALUES(?,?,?)', (channel, tid, cursor))
        else:
            self.store.execute('DELETE FROM watchers WHERE channel=? AND thread_id=?', (channel, tid))

    def snapshot(self, tid, load=False):
        self.managed(tid)
        thread = self.app.call('thread/read', {'threadId': tid})['thread']
        if load and thread.get('status', {}).get('type') == 'notLoaded':
            thread = self.app.call('thread/resume', {'threadId': tid, 'excludeTurns': True})['thread']
        status = thread.get('status', {}).get('type', 'unknown')
        row = self.managed(tid)
        turn = row['turn_id']
        if status == 'active':
            page = self.app.call('thread/turns/list', {'threadId': tid, 'limit': 1, 'itemsView': 'notLoaded'})
            latest = (page.get('data') or [{}])[0]
            turn = latest.get('id') if latest.get('status') == 'inProgress' else turn
        else:
            turn = None
        self.store.execute('UPDATE threads SET status=?,turn_id=?,updated=? WHERE id=?', (status, turn, time.time(), tid))
        return {**self.managed(tid), 'runtime': thread.get('status', {})}

    def reconnect_worker(self):
        while not self.stopping.is_set():
            if not self.app.ready:
                try:
                    self.app.connect()
                    # Resume managed history to subscribe; never automatically replay a turn.
                    for row in self.store.execute('SELECT id FROM threads'):
                        try:
                            before = self.managed(row['id'])
                            self.app.call('thread/resume', {'threadId': row['id'], 'excludeTurns': True})
                            after = self.snapshot(row['id'])
                            if before['status'] == 'active' and after['status'] != 'active':
                                latest = self.app.call('thread/turns/list', {'threadId': row['id'], 'limit': 1, 'itemsView': 'full'})
                                turn = (latest.get('data') or [{}])[0]
                                status = turn.get('status', 'interrupted')
                                messages = [x.get('text', '') for x in turn.get('items', []) if x.get('type') == 'agentMessage']
                                text = (turn.get('error') or {}).get('message') or (messages[-1] if messages else '执行服务已恢复，上次运行已结束；查看状态后发送新指令。')
                                self.store.event(row['id'], status if status in ('completed', 'failed', 'interrupted') else 'interrupted', text)
                        except Exception as exc:
                            log.warning('Session recovery: %s', str(exc)[:200])
                except Exception:
                    pass
            self.stopping.wait(3)

    def event_worker(self):
        while not self.stopping.is_set():
            try:
                generation, m = self.queue.get(timeout=1)
            except queue.Empty:
                continue
            try:
                self.handle_event(generation, m)
            except Exception:
                log.exception('Event handling failed')

    def handle_event(self, generation, m):
        method, p = m['method'], m.get('params', {})
        if method == '_disconnected':
            with self.requests_lock:
                self.requests = {k: v for k, v in self.requests.items() if v['generation'] != generation}
            for row in self.store.execute("SELECT id FROM threads WHERE status='active'"):
                self.store.event(row['id'], 'interrupted', 'Codex 执行服务连接中断（可能退出或触及内存上限）。控制通道仍在；任务不会自动重跑。')
                self.store.execute("UPDATE threads SET status='disconnected',turn_id=NULL WHERE id=?", (row['id'],))
            return
        tid = p.get('threadId', p.get('conversationId'))
        if not tid:
            if 'id' in m:
                self.app.ws.send(json.dumps({'id': m['id'], 'error': {'code': -32601, 'message': 'Unsupported host request'}}))
            return
        if not self.store.execute('SELECT id FROM threads WHERE id=?', (tid,)):
            return
        if 'id' in m:
            key = uuid.uuid4().hex[:10]
            supported = method in ('item/tool/requestUserInput', 'item/commandExecution/requestApproval', 'item/fileChange/requestApproval')
            if not supported:
                self.app.ws.send(json.dumps({'id': m['id'], 'error': {'code': -32601, 'message': 'Unsupported request; use a desktop client'}}))
                self.store.event(tid, 'error', f'需要桌面处理的请求：{method}。当前手机桥不支持此类型。')
                return
            with self.requests_lock:
                self.requests[key] = {'id': m['id'], 'method': method, 'params': p, 'generation': generation, 'thread_id': tid}
            text = f'请求编号：{key}\n'
            if method == 'item/tool/requestUserInput':
                for q in p.get('questions', []):
                    text += f"\n{q.get('id')}: {q.get('question', '')}\n"
                    text += '\n'.join('- ' + o.get('label', '') for o in q.get('options') or []) + '\n'
                text += f'\n回复：/codex 回答 {key} 你的回答（多题按题目ID传 JSON）'
            else:
                text += f"{p.get('reason') or ''}\n{p.get('command') or ''}\n"
                text += f'回复：/codex 批准 {key} 或 /codex 拒绝 {key}'
            self.store.event(tid, 'attention', text)
        elif method == 'turn/started':
            self.store.execute("UPDATE threads SET status='active',turn_id=?,updated=? WHERE id=?", (p['turn']['id'], time.time(), tid))
            self.last_output.pop(tid, None)
        elif method == 'item/completed':
            item = p.get('item', {})
            if item.get('type') == 'agentMessage':
                text = item.get('text', '')
                self.last_output[tid] = text
                self.store.event(tid, 'output', text)
        elif method == 'item/started':
            item = p.get('item', {})
            if item.get('type') in ('commandExecution', 'fileChange', 'mcpToolCall', 'dynamicToolCall'):
                self.store.event(tid, 'progress', '正在执行：' + item['type'])
        elif method == 'turn/completed':
            turn = p['turn']
            status = turn.get('status', 'completed')
            self.store.execute("UPDATE threads SET status='idle',turn_id=NULL,updated=? WHERE id=?", (time.time(), tid))
            with self.requests_lock:
                self.requests = {k: v for k, v in self.requests.items() if not (v['thread_id'] == tid and v['params'].get('turnId') == turn['id'])}
            error = turn.get('error') or {}
            text = error.get('message') or self.last_output.get(tid) or '本轮已结束。'
            self.store.event(tid, status, text)
        elif method == 'error':
            message = (p.get('error') or {}).get('message', 'Codex 出错')
            # App Server emits temporary reconnect notices as error events.
            # Record them for status without repeatedly waking the phone.
            kind = 'progress' if message.lower().startswith('reconnecting') else 'error'
            self.store.event(tid, kind, message)

    def respond(self, p):
        with self.requests_lock:
            key = p.get('request_id', '')
            req = self.requests.get(key)
            if not req:
                raise ControlError('请求不存在或已结束。')
            if p.get('channel') and self.resolve(p) != req['thread_id']:
                raise ControlError('请求不属于当前选定会话，请先选择对应会话。')
            if req['method'] == 'item/tool/requestUserInput':
                qs = req['params']['questions']
                answers = p.get('answers')
                if answers is None and len(qs) == 1:
                    answers = {qs[0]['id']: [str(p.get('text', ''))]}
                if not isinstance(answers, dict) or set(answers) != {q['id'] for q in qs}:
                    raise ControlError('请按所有题目ID提供 answers JSON。')
                result = {'answers': {k: {'answers': v if isinstance(v, list) else [str(v)]} for k, v in answers.items()}}
            else:
                decision = p.get('decision')
                if decision not in ('accept', 'decline'):
                    raise ControlError('decision 必须是 accept 或 decline。')
                result = {'decision': decision}
            self.app.respond(req['id'], result, req['generation'])
            del self.requests[key]
            return {'message': '已提交回答。'}

    def dispatch(self, action, p):
        if action == 'health':
            return {'controller': 'running', 'executor_connected': self.app.ready, 'independent_of_vscode': True,
                    'memory_limit': '24 GiB', 'concurrent_turn_limit': 1}
        if action == 'list':
            return {'threads': self.store.execute('SELECT * FROM threads ORDER BY updated DESC LIMIT 50')}
        if action == 'history':
            r = self.app.call('thread/list', {'limit': 20, 'sortKey': 'updated_at', 'archived': False, 'searchTerm': p.get('search')})
            return {'threads': [{k: x.get(k) for k in ('id', 'name', 'preview', 'cwd')} for x in r.get('data', [])]}
        if action in ('new', 'fork'):
            with self.dispatch_lock:
                cwd = str(Path(p.get('cwd') or DEFAULT_CWD).expanduser().resolve())
                if not Path(cwd).is_dir():
                    raise ControlError('项目目录不存在。')
                params = {'cwd': cwd, 'approvalPolicy': 'never', 'sandbox': 'danger-full-access'}
                if action == 'fork':
                    if not p.get('source_id'):
                        raise ControlError('导入需要完整的源会话ID。')
                    params.update(threadId=p['source_id'], excludeTurns=True, deferGoalContinuation=True)
                else:
                    params['serviceName'] = 'dsh-codex-bridge'
                # 总是显式带模型，否则会落到 config.toml 的 deepseek-flash 上
                params['model'] = str(p.get('model') or DEFAULT_MODEL)
                # 思考强度走 thread/start 的 config.model_reasoning_effort
                # （协议里 ThreadStartParams 没有顶层 effort，TurnStartParams 才有）
                if p.get('effort'):
                    params['config'] = {'model_reasoning_effort': str(p['effort'])}
                thread = self.app.call('thread/fork' if action == 'fork' else 'thread/start', params)['thread']
                tid = thread['id']
                title = str(p.get('title') or '手机 Codex 任务')[:120]
                self.store.execute('INSERT INTO threads VALUES(?,?,?,?,?,?)', (tid, title, cwd, 'idle', None, time.time()))
                # Naming is cosmetic and should never turn a successful create into a retry.
                try:
                    self.app.call('thread/name/set', {'threadId': tid, 'name': title})
                except Exception:
                    log.warning('Thread created but naming failed')
                if p.get('channel'):
                    self.bind(p['channel'], tid)
                    self.watch(p['channel'], tid)
                return self.managed(tid)
        if action in ('notifications', 'ack'):
            channel = str(p.get('channel', ''))
            if not channel:
                raise ControlError('缺少 channel。')
            if action == 'ack':
                seq = int(p['seq'])
                self.store.execute('UPDATE watchers SET cursor=MAX(cursor,?) WHERE channel=? AND thread_id=?', (seq, channel, p['thread_id']))
                return {'ok': True}
            events = self.store.execute('''SELECT e.* FROM events e JOIN watchers w ON e.thread_id=w.thread_id
                WHERE w.channel=? AND e.seq>w.cursor AND e.kind IN ('completed','failed','interrupted','error','attention')
                ORDER BY e.seq LIMIT 20''', (channel,))
            return {'events': events}
        if action == 'respond':
            return self.respond(p)
        if action == 'adopt':
            return self.adopt(p)
        tid = self.resolve(p)
        if action == 'bind':
            self.bind(p['channel'], tid)
            self.watch(p['channel'], tid)
            return self.managed(tid)
        if action == 'watch':
            self.watch(p.get('channel'), tid, p.get('enabled', True))
            return {'message': '通知已开启。' if p.get('enabled', True) else '通知已关闭。'}
        if action == 'status':
            try:
                row = self.snapshot(tid)
            except Exception:
                row = {**self.managed(tid), 'executor_unavailable': True}
            events = self.store.execute('SELECT seq,kind,text,created FROM events WHERE thread_id=? ORDER BY seq DESC LIMIT 8', (tid,))
            with self.requests_lock:
                reqs = [{'request_id': k, 'method': v['method'], 'params': v['params']} for k, v in self.requests.items() if v['thread_id'] == tid]
            return {**row, 'events': list(reversed(events)), 'requests': reqs}
        if action == 'send':
            text = str(p.get('text', '')).strip()
            if not text or len(text) > 32000:
                raise ControlError('指令需要 1–32000 个字符。')
            with self.dispatch_lock:
                state = self.snapshot(tid, load=True)
                params = {'threadId': tid, 'input': [{'type': 'text', 'text': text}], 'clientUserMessageId': str(uuid.uuid4())}
                if state['status'] == 'active':
                    if not state['turn_id']:
                        raise ControlError('任务正在运行，但暂未取得轮次ID；请稍后查看状态。')
                    params['expectedTurnId'] = state['turn_id']
                    r = self.app.call('turn/steer', params)
                    return {'thread_id': tid, 'mode': 'steer', 'turn_id': r.get('turnId'), 'message': '补充指令已送达正在运行的任务。'}
                for other in self.store.execute('SELECT id FROM threads WHERE id<>?', (tid,)):
                    if self.snapshot(other['id'])['status'] == 'active':
                        raise ControlError('另一个任务正在运行；当前限制为单任务执行，请先停止它或等待完成。')
                r = self.app.call('turn/start', params)
                turn = r['turn']
                self.store.execute("UPDATE threads SET status='active',turn_id=?,updated=? WHERE id=?", (turn['id'], time.time(), tid))
                return {'thread_id': tid, 'mode': 'start', 'turn_id': turn['id'], 'message': '已开始执行，完成或需要回答时会通知已订阅渠道。'}
        if action == 'stop':
            state = self.snapshot(tid)
            if state['status'] != 'active' or not state['turn_id']:
                return {'message': '当前没有正在执行的轮次。'}
            self.app.call('turn/interrupt', {'threadId': tid, 'turnId': state['turn_id']})
            return {'message': '停止请求已送达；请以任务结束通知为准。', 'turn_id': state['turn_id']}
        raise ControlError('未知操作。')

    def request(self, envelope):
        action = envelope.get('action')
        p = envelope.get('params') or {}
        if not isinstance(p, dict):
            raise ControlError('params 必须是对象。')
        mutable = action in ('new', 'fork', 'send', 'stop', 'respond')
        ident = envelope.get('id')
        if mutable:
            if not isinstance(ident, str) or not ident or len(ident) > 200:
                raise ControlError('写操作需要唯一 id。')
            canonical = json.dumps([action, p], sort_keys=True, ensure_ascii=False)
            with self.store.lock:
                old = self.store.execute('SELECT * FROM operations WHERE id=?', (ident,))
                if old:
                    if old[0]['request'] != canonical:
                        raise ControlError('相同 id 对应了不同指令。')
                    if old[0]['response'] is None:
                        raise ControlError('这条指令已提交但结果未确认，请查看状态；不会重复执行。')
                    return json.loads(old[0]['response'])
                self.store.execute('INSERT INTO operations VALUES(?,?,NULL,?)', (ident, canonical, time.time()))
        try:
            result = {'ok': True, 'result': self.dispatch(action, p)}
        except Exception as exc:
            result = {'ok': False, 'error': str(exc)[:1600]}
        if mutable:
            self.store.execute('UPDATE operations SET response=? WHERE id=?', (json.dumps(result, ensure_ascii=False), ident))
        return result


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        self.connection.settimeout(60)
        raw = self.rfile.readline(256 * 1024 + 1)
        try:
            if len(raw) > 256 * 1024 or not raw.endswith(b'\n'):
                raise ControlError('请求过大或不完整。')
            result = self.server.controller.request(json.loads(raw))
        except Exception as exc:
            result = {'ok': False, 'error': str(exc)[:1000]}
        self.wfile.write((json.dumps(result, ensure_ascii=False) + '\n').encode())


# AF_UNIX 只在 POSIX 上存在：Windows 的 socketserver 没有 ThreadingUnixStreamServer，
# 无条件定义会在 import 阶段就抛 AttributeError（服务启动即退出，且 4507 侧看不到任何日志）。
if hasattr(socketserver, 'ThreadingUnixStreamServer'):
    class UnixServer(socketserver.ThreadingUnixStreamServer):
        daemon_threads = True
        allow_reuse_address = True
else:  # Windows：只走 TCP 回环（make_server 里 IS_WINDOWS 分支）
    UnixServer = None


class TcpServer(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True


def make_server(controller):
    """按平台返回监听对象，并把 controller 挂上去。"""
    if IS_WINDOWS:
        server = TcpServer(ADDRESS, Handler)
    else:
        server = UnixServer(ADDRESS, Handler)
    server.controller = controller
    return server


def main():
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    if not IS_WINDOWS:
        os.umask(0o077)
    # Refuse to displace an existing healthy controller.
    if not IS_WINDOWS and SOCKET and SOCKET.exists():
        probe = socket.socket(socket.AF_UNIX)
        try:
            probe.connect(str(SOCKET))
        except OSError:
            SOCKET.unlink()
        else:
            raise SystemExit('Controller already running')
        finally:
            probe.close()
    controller = Controller()
    with make_server(controller) as server:
        controller.start()
        log.info('Local controller ready: %s', ADDRESS)
        try:
            server.serve_forever()
        finally:
            controller.stopping.set()
            if not IS_WINDOWS and SOCKET:
                SOCKET.unlink(missing_ok=True)


if __name__ == '__main__':
    main()
