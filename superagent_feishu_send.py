"""Deliver a Superagent outbox item through the existing bot credentials."""
import json
import os
from pathlib import Path
import sys
import uuid
from urllib import request, error
from bridge_env import load_env


def deliver(payload):
    load_env(Path(__file__).with_name('.env'))
    import bridge
    allowed = {s.strip() for s in os.environ['FEISHU_ALLOWED_CHAT_IDS'].split(',')}
    if payload.get('chat_id') not in allowed:
        raise ValueError('Destination is outside the bridge allowlist')
    if not str(payload.get('message_id', '')).startswith('om_'):
        raise ValueError('A Feishu source message is required')
    text = payload.get('text')
    if not isinstance(text, str) or not text.strip() or len(text) > 30000:
        raise ValueError('Invalid reply text')
    sender = bridge.FeishuSender(os.environ['FEISHU_APP_ID'], os.environ['FEISHU_APP_SECRET'])
    card = sender._card('Superagent', text)
    body = {'msg_type':'interactive', 'content':json.dumps(card, ensure_ascii=False),
            'uuid':str(uuid.uuid5(uuid.NAMESPACE_URL, 'superagent:' + payload['id']))}
    req = request.Request('https://open.feishu.cn/open-apis/im/v1/messages/' + payload['message_id'] + '/reply',
        data=json.dumps(body).encode(), headers={'Content-Type':'application/json',
        'Authorization':'Bearer ' + sender._tenant_access_token()}, method='POST')
    with request.urlopen(req, timeout=25) as response:
        result = json.load(response)
    if result.get('code', 0) != 0:
        raise RuntimeError('Feishu reply error code ' + str(result.get('code')))
    return {'sent':True}


def main():
    try:
        # Node writes UTF-8 bytes; Windows text stdin may otherwise decode GBK.
        payload = json.loads(sys.stdin.buffer.read().decode('utf-8'))
        print(json.dumps(deliver(payload)))
        return 0
    except Exception as exc:
        print('Superagent Feishu delivery failed: ' + type(exc).__name__, file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
