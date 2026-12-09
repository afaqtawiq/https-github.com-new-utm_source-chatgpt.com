import asyncio
import json
import uuid
from datetime import datetime, timedelta, timezone

from app import quote_chase as qc
from app import whatsapp_agent_store as store
from app.storage import db


def _job(c, sender, reply, *, created, reason='natural_answer', text='كم نقل حاوية من جدة للرياض؟'):
    now = datetime.now(timezone.utc)
    return c.execute('''INSERT INTO whatsapp_agent_jobs(account_id,message_id,event_id,sender,conversation_id,payload,status,
        reply_text,diagnostics,idempotency_key,created_at,updated_at,completed_at)
        VALUES('acc-qc',%s,%s,%s,%s,%s,'sent',%s,%s,%s,%s,%s,%s) RETURNING id''',
        (uuid.uuid4().hex, uuid.uuid4().hex, sender, 'conv-' + sender, json.dumps({'conversation_text': text}),
         reply, json.dumps({'model_reason': reason}), uuid.uuid4().hex, created, now, created + timedelta(minutes=1))).fetchone()['id']


def test_due_stages_and_exclusions():
    store.init_storage()
    now = datetime.now(timezone.utc)
    a, b, s, d = ('9665' + uuid.uuid4().hex[:8] for _ in range(4))
    with db() as c:
        ja = _job(c, a, 'نقل حاوية من جدة للرياض: 4,800 ريال. نبدأ؟', created=now - timedelta(hours=3))
        _job(c, b, 'أهلًا وسهلًا، كيف أقدر أخدمك؟', created=now - timedelta(hours=3))           # no price
        _job(c, s, 'السعر 350 ريال', created=now - timedelta(hours=3), text='مو مهتم شكرا')     # said no
        _job(c, d, 'السعر 350 ريال', created=now - timedelta(hours=3), reason='driver_price_quote')
        ids = {r['id']: st for r, st in qc.due(c, now)}
        senders = {r['sender'] for r, _ in qc.due(c, now)}
    assert ids.get(ja) == 1
    assert not senders & {b, s, d}
    qc.mark({'id': ja, 'sender': a}, 1, 'sent', 'x')
    with db() as c:
        assert ja not in {r['id'] for r, _ in qc.due(c, now)}           # stage 1 done, too early for stage 2
        later = now + timedelta(hours=16)
        c.execute("UPDATE quote_chases SET created_at=%s WHERE job_id=%s", (now - timedelta(hours=6), ja))
        assert {r['id']: st for r, st in qc.due(c, later)}.get(ja) == 2


def test_round_sends_and_never_twice(monkeypatch):
    store.init_storage()
    monkeypatch.setenv('QUOTE_CHASE', '1')
    now = datetime.now(timezone.utc)
    sender = '9665' + uuid.uuid4().hex[:8]
    with db() as c:
        _job(c, sender, 'تخليص الحاوية 350 ريال. أرسل البوليصة ونبدأ', created=now - timedelta(hours=3))

    async def fake_write(convo, stage, lang):
        assert 'العميل:' in convo and stage == 1
        return 'شحنتك للرياض جاهزين لها، تقدر ترسل صورة البوليصة ونبدأ؟'
    monkeypatch.setattr(qc, 'write', fake_write)
    monkeypatch.setattr(qc, 'blocked', lambda row: False)
    original = qc.due
    monkeypatch.setattr(qc, 'due', lambda c, n: [x for x in original(c, n) if x[0]['sender'] == sender])
    out = []

    async def fake_send(row, text):
        out.append((row['sender'], text))
    assert asyncio.run(qc.round_(now, send=fake_send)) == 1
    assert asyncio.run(qc.round_(now, send=fake_send)) == 0
    assert out == [(sender, 'شحنتك للرياض جاهزين لها، تقدر ترسل صورة البوليصة ونبدأ؟')]



def test_clean_script():
    from app.whatsapp_natural import clean_script
    assert clean_script('নقل الحاويات') == 'قل الحاويات'
    assert clean_script('Hello') == 'Hello'
