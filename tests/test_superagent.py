import io
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.error import URLError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bridge
import superagent_commands as commands
import superagent_feishu_send as sender


class SuperagentTests(unittest.TestCase):
    def test_explicit_prefix_only(self):
        for text, expected in [('/superagent task', 'task'), (' /SUPERAGENT\n任务 ', '任务'),
                               ('/superagent', ''), ('/superagentx task', None), ('ordinary chat', None)]:
            self.assertEqual(commands.command_text(text), expected)

    def worker(self):
        worker = bridge.Bridge.__new__(bridge.Bridge)
        worker.allowed_senders = {'sender-a'}
        worker.allowed_chat_ids = {'chat-a'}
        worker.superagent = Mock()
        worker.superagent_executor = Mock()
        worker.executor = Mock()
        worker.codex_executor = Mock()
        worker._claim_message = Mock(return_value=True)
        return worker

    def event(self, text, sender_id='sender-a'):
        message = SimpleNamespace(chat_id='chat-a', message_id='om_test', message_type='text',
                                  content=json.dumps({'text':text}), root_id='om_root')
        return SimpleNamespace(event=SimpleNamespace(message=message,
            sender=SimpleNamespace(sender_id=SimpleNamespace(open_id=sender_id))))

    def test_explicit_task_bypasses_normal_chat(self):
        worker = self.worker()
        worker.on_feishu_message(self.event('/superagent create file'))
        worker.superagent_executor.submit.assert_called_once_with(
            worker.superagent.handle, 'chat-a', 'sender-a', 'om_test', '/superagent create file', 'om_root')
        worker.executor.submit.assert_not_called()
        worker.codex_executor.submit.assert_not_called()

    def test_normal_chat_is_preserved(self):
        worker = self.worker()
        worker.on_feishu_message(self.event('ordinary chat'))
        worker.superagent_executor.submit.assert_not_called()
        worker.executor.submit.assert_called_once()

    def test_duplicate_does_not_dispatch(self):
        worker = self.worker()
        worker._claim_message.return_value = False
        worker.on_feishu_message(self.event('/superagent create file'))
        worker.superagent_executor.submit.assert_not_called()

    def test_unlisted_sender_cannot_dispatch(self):
        worker = self.worker()
        with patch.object(bridge, 'BOOTSTRAP_MODE', False):
            worker.on_feishu_message(self.event('/superagent create file', 'intruder'))
        worker.superagent_executor.submit.assert_not_called()
        worker._claim_message.assert_not_called()

    def test_status_is_not_a_task(self):
        channel = commands.SuperagentChannel(Mock(), 'dummy-secret')
        channel.call = Mock(return_value={'state':'ready','running':0,'queued':0,'paused':False})
        channel.handle('chat-a','sender-a','om_test','/superagent 状态')
        self.assertEqual(channel.call.call_args.args[0], 'status')
        channel.sender.send_card.assert_called_once()

    def test_unavailable_service_returns_a_clear_card(self):
        channel = commands.SuperagentChannel(Mock(), 'dummy-secret')
        channel.call = Mock(side_effect=URLError('offline'))
        channel.handle('chat-a','sender-a','om_test','/superagent task')
        channel.sender.send_card.assert_called_once()

    def test_outbound_reply_is_idempotent_and_targets_original_message(self):
        payload={'id':'outbox-1','chat_id':'oc_test','message_id':'om_test','text':'result'}
        client=Mock()
        client._card.return_value={'schema':'2.0'}
        client._tenant_access_token.return_value='dummy-token'
        responses=[]
        def open_request(req, timeout):
            responses.append(req)
            return io.BytesIO(b'{"code":0}')
        with patch.object(sender,'load_env'), patch.dict(os.environ,{'FEISHU_ALLOWED_CHAT_IDS':'oc_test','FEISHU_APP_ID':'dummy','FEISHU_APP_SECRET':'dummy'}), \
             patch.object(bridge,'FeishuSender',return_value=client), patch.object(sender.request,'urlopen',side_effect=open_request):
            sender.deliver(payload)
            sender.deliver(payload)
            self.assertEqual(responses[0].full_url,'https://open.feishu.cn/open-apis/im/v1/messages/om_test/reply')
            self.assertEqual(json.loads(responses[0].data)['uuid'],json.loads(responses[1].data)['uuid'])
            with self.assertRaises(ValueError):
                sender.deliver({**payload,'chat_id':'oc_other'})
            self.assertEqual(len(responses),2)

    def test_node_utf8_input_preserves_chinese_with_windows_gbk_stdin(self):
        payload = {'id':'outbox-utf8', 'chat_id':'oc_test', 'message_id':'om_test',
                   'text':'飞书自测完成：中文正常，无 BOM、无换行。✅'}
        raw = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        windows_stdin = io.TextIOWrapper(io.BytesIO(raw), encoding='gbk', errors='replace')
        stdout = io.StringIO()
        with patch.object(sender.sys, 'stdin', windows_stdin), \
             patch.object(sender.sys, 'stdout', stdout), \
             patch.object(sender, 'deliver', return_value={'sent':True}) as deliver:
            self.assertEqual(sender.main(), 0)
            deliver.assert_called_once_with(payload)
        self.assertEqual(json.loads(stdout.getvalue()), {'sent':True})


if __name__ == '__main__':
    unittest.main()
