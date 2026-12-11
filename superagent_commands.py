"""Route explicit /superagent commands to the loopback Superagent service."""
import hashlib
import json
import logging
from urllib import request, error

BASE = "http://127.0.0.1:3082/superagent-bridge/"
log = logging.getLogger("dsh-feishu.superagent")


def command_text(text):
    text = text.strip()
    prefix = "/superagent"
    if text.lower() == prefix:
        return ""
    if text[:len(prefix)].lower() == prefix and text[len(prefix):len(prefix)+1].isspace():
        return text[len(prefix):].strip()
    return None


class SuperagentChannel:
    def __init__(self, sender, app_secret):
        self.sender = sender
        self.token = hashlib.sha256(("superagent-bridge-v1:" + app_secret).encode()).hexdigest()

    def call(self, endpoint, payload):
        req = request.Request(BASE + endpoint, data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json", "x-superagent-bridge": self.token})
        with request.urlopen(req, timeout=20) as response:
            return json.load(response)

    def handle(self, chat_id, sender_id, message_id, text, root_id=""):
        task = command_text(text)
        if task is None:
            return
        if not task or task.lower() in ("help", "帮助"):
            self.sender.send_card(chat_id, "Superagent", "发送 `/superagent 任务内容` 创建工单。\n\n"
                "发送 `/superagent 状态` 查看运行状态。普通消息仍由原桥接处理。", reply_message_id=message_id)
            return
        payload = {"chat_id": chat_id, "sender_id": sender_id, "message_id": message_id,
                   "root_id": root_id, "text": task}
        try:
            if task.lower() in ("status", "状态"):
                result = self.call("status", payload)
                body = (f"服务：{result['state']}\n运行中：{result['running']}\n排队：{result['queued']}\n"
                        f"接单：{'已暂停' if result['paused'] else '已开启'}\n\n面板：http://127.0.0.1:3082/")
                self.sender.send_card(chat_id, "Superagent 状态", body, reply_message_id=message_id)
            else:
                result = self.call("submit", payload)
                if result.get("paused"):
                    self.sender.send_card(chat_id, "Superagent 已排队", "请求已保存，当前接单暂停；恢复后处理。", reply_message_id=message_id)
        except (error.URLError, TimeoutError, OSError, ValueError, KeyError) as exc:
            log.warning("Superagent request failed: %s", type(exc).__name__)
            self.sender.send_card(chat_id, "Superagent 暂不可用", "本地 Superagent 未能接收请求。请检查 3082 端口服务后重试。", reply_message_id=message_id)
