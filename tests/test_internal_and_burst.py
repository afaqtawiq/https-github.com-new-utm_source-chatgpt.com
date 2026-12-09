import json
import uuid
from datetime import datetime, timedelta, timezone

from app import owner_touch, whatsapp_agent, whatsapp_agent_store as store
from app.storage import db


def test_owner_and_team_are_internal(monkeypatch):
    monkeypatch.setenv('WHATSAPP_COMMAND_OWNER', '0507665873')
    from app import team
    monkeypatch.setattr(team, 'team', lambda: {'+966501112222': {'name': 'فهد'}})
    assert owner_touch.internal('+966507665873') and owner_touch.internal('966501112222')
    assert not owner_touch.internal('+966540661554')


def test_burst_guard(monkeypatch):
    monkeypatch.setenv('WA_BURST_GUARD', '1')
    store.init_storage()
    sender = '9661' + uuid.uuid4().hex[:8]
    now = datetime.now(timezone.utc)
    with db() as c:
        ids = []
        for i in range(5):
            ids.append(c.execute('''INSERT INTO whatsapp_agent_jobs(account_id,message_id,event_id,sender,conversation_id,payload,status,
                reply_text,idempotency_key,created_at,updated_at,completed_at)
                VALUES('acc-b',%s,%s,%s,'cv',%s,'sent','x',%s,%s,%s,%s) RETURNING id''',
                (uuid.uuid4().hex, uuid.uuid4().hex, sender, json.dumps({}), uuid.uuid4().hex, now, now, now - timedelta(minutes=i))).fetchone()['id'])
    job = {'account_id': 'acc-b', 'sender': sender, 'id': ids[0]}
    assert whatsapp_agent.reply_burst(job)
    other = {'account_id': 'acc-b', 'sender': sender + '9', 'id': 1}
    assert not whatsapp_agent.reply_burst(other)
