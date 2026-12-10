import json
import uuid
from datetime import datetime, timedelta, timezone

from app import whatsapp_agent, whatsapp_agent_store as store
from app.storage import db


def _sent(c, sender, minutes_ago, now):
    return c.execute('''INSERT INTO whatsapp_agent_jobs(account_id,message_id,event_id,sender,conversation_id,payload,status,
        reply_text,idempotency_key,created_at,updated_at,completed_at)
        VALUES('acc-b',%s,%s,%s,'cv',%s,'sent','x',%s,%s,%s,%s) RETURNING id''',
        (uuid.uuid4().hex, uuid.uuid4().hex, sender, json.dumps({}), uuid.uuid4().hex, now, now,
         now - timedelta(minutes=minutes_ago))).fetchone()['id']


def test_burst_guard_stops_bot_loops_but_not_the_owner(monkeypatch):
    monkeypatch.setenv('WA_BURST_GUARD', '1')
    monkeypatch.setenv('WHATSAPP_COMMAND_OWNER', '+966500000001')
    from app import team
    monkeypatch.setattr(team, 'team', lambda: {})
    store.init_storage()
    now = datetime.now(timezone.utc)
    bot = '9661' + uuid.uuid4().hex[:8]
    with db() as c:
        ids = [_sent(c, bot, i, now) for i in range(5)]
        owner_ids = [_sent(c, '966500000001', i, now) for i in range(5)]
        old = '9662' + uuid.uuid4().hex[:8]
        old_ids = [_sent(c, old, 20 + i, now) for i in range(5)]
    assert whatsapp_agent.reply_burst({'account_id': 'acc-b', 'sender': bot, 'id': ids[0]})
    assert not whatsapp_agent.reply_burst({'account_id': 'acc-b', 'sender': '966500000001', 'id': owner_ids[0]})
    assert not whatsapp_agent.reply_burst({'account_id': 'acc-b', 'sender': old, 'id': old_ids[0]})
