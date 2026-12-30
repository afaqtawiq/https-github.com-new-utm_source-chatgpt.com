"""30 Dec 2026: the office did not know a delivery order was linked. Notices stuck, silent check, no shared update."""
import datetime as dt
import os
import subprocess
import sys

import pytest

os.environ.setdefault('DATABASE_URL', 'postgresql://x@localhost/x')
from app import line_mail as lm

db_only = pytest.mark.skipif('afaaq_test' not in os.getenv('DATABASE_URL', ''), reason='needs local afaaq_test')


@pytest.mark.parametrize('text,ok', [
    ('Please note that the delivery order has been linked .', True),
    ('The D/O was released today.', True),
    ('تم ربط إذن التسليم في فسح', True),
    ('The delivery order has not been linked yet.', False),
    ('Once the delivery order is released we will inform you.', False),
    ('Please pay the invoice for the delivery order.', False),
    ('لم يتم ربط إذن التسليم', False),
    ('We will check. From: us Sent: today the delivery order has been linked', False),
])
def test_linked_statement(text, ok):
    assert lm.says_linked(text) is ok


SCRIPT = r'''
import datetime as dt, os, json
os.environ['SECRETARY_GROUP_ENABLED'] = '1'
os.environ['SECRETARY_GROUP_BIND_SHA256'] = ''
from app.storage import db, utcnow
from app import secretary_group as sg, do_chain as dc, shipment_files as sf, shipment_workflow as sw, line_mail as lm, mgmt_group, agent_runner
from app.owner_briefing import _outbox
agent_runner.init()
os.environ['SECRETARY_GROUP_BIND_SHA256'] = sg.sha('the original phrase')
with db() as c:
    c.execute('DROP TABLE IF EXISTS secretary_group_outbox, secretary_group_identity, secretary_group_outages, owner_outbox, do_chain_runs, line_mail_alerts')
    sg.init(c); _outbox(c)
    anchor = 'anchor:' + sg.sha('OFFICEPOST') + ':' + sg.sha('office post')
    c.execute("INSERT INTO secretary_group_identity(singleton,jid,verified_at) VALUES(1,%s,NOW()-INTERVAL '4 days')", (anchor,))
    c.execute("INSERT INTO secretary_group_outbox(body,state) VALUES(%s,'posted')", (sg.TEST_NOTICE,))
    for i in range(4):
        c.execute("INSERT INTO secretary_group_outbox(body,created_at) VALUES(%s,NOW()-INTERVAL '2 days')", (f'head\n\n▫️ old {i}\nx',))
    c.execute("INSERT INTO secretary_group_outbox(body) VALUES('fresh news')")
msgs = [{'id': 'OFFICEPOST', 'text': 'office post'}, {'id': 'X2', 'text': 'hi'}]
mgmt_group.runner_online = lambda *a: True
w = sg.outage(); assert 'متوقفة: 5 تنبيه' in w and 'old' not in w, w
assert sg.outage() == ''
assert sg.observe(sg.TITLE, [{'id': 'OTHER', 'text': 'office post'}]) is None
assert sg.observe('قروب آخر', msgs) is None
assert sg.observe(sg.TITLE, msgs) == anchor
sent = []
sg.post = lambda text='', **k: sent.append(text) or len(sent)
sg.flush()
assert len(sent) == 2 and any('fresh news' in s for s in sent), sent
old = next(s for s in sent if '📦' in s)
assert '(4 رسالة)' in old and old.index('old 3') < old.index('old 0')
# a post that provably never left is retried, news before files; an unconfirmed one is not
sent.clear()
with db() as c:
    c.execute('DELETE FROM secretary_group_outbox WHERE body<>%s', (sg.TEST_NOTICE,))
    def failed(body, why, attach=None):
        t = c.execute("""INSERT INTO runner_tasks(kind,params_json,status,created_by,created_at,finished_at) VALUES('wa_group_post',%s,'failed','x',NOW(),NOW()) RETURNING id""",
                      (json.dumps({'purpose': sg.PURPOSE}),)).fetchone()['id']
        c.execute('INSERT INTO runner_steps(task_id,text,ok,created_at) VALUES(%s,%s,FALSE,NOW())', (t, why))
        c.execute("INSERT INTO secretary_group_outbox(body,state,task_id,attachment_json) VALUES(%s,'uncertain',%s,%s)", (body, t, attach))
    failed('FILE', 'توقفت المهمة: Locator.get_attribute: Timeout 30000ms exceeded.', json.dumps({'file_name': 'a.pdf', 'file_b64': 'eA=='}))
    failed('NEWS', 'توقفت المهمة: رسالة ربط السكرتارية غير موجودة في القروب المفتوح؛ لم تُرسل رسالة.')
    failed('MAYBE', sg.UNCERTAIN_CONFIRMATION_ERROR)
sg.flush()
assert len(sent) == 2 and 'NEWS' in sent[0] and sent[1] == '', sent
with db() as c:
    assert c.execute("SELECT state FROM secretary_group_outbox WHERE body='MAYBE'").fetchone()['state'] == 'uncertain'
    c.execute("UPDATE secretary_group_outbox SET state='uncertain', preflight_retries=3, task_id=(SELECT MAX(id)-1 FROM runner_tasks) WHERE body='NEWS'")
    assert sg.recover_unsent(c) == 0
# one shipment, linked by the line's email: recorded once, office told
sw.init()
with db() as c:
    c.execute("DELETE FROM shipment_files WHERE bill_no IN ('TESTAW000001','TESTAW000002')")
    for b, box in (('TESTAW000001', 'TEMU1234567'), ('TESTAW000002', 'TEMU7654321')):
        c.execute("INSERT INTO shipment_files(bill_no,customer,containers,stage,eta,created_at,updated_at) VALUES(%s,'عميل تجريبي',%s,'released',%s,%s,%s)", (b, json.dumps([box]), utcnow(), utcnow(), utcnow()))
assert lm.alert('x@service.hlag.com', 'RE: B/L TESTAW000001', 'Please note that the delivery order has been linked.')
assert dc.current(dc.state(sf.find('TESTAW000001')[0])) == 'returned'
assert lm.alert('x@service.hlag.com', 'RE: TESTAW000001 TESTAW000002', 'The delivery order has been linked.')
assert dc.current(dc.state(sf.find('TESTAW000002')[0])) == 'requested'
dc.record('TESTAW000002', 'linked', 'تحقق آلي من فسح', 'سلطان'); dc.record('TESTAW000002', 'linked')
with db() as c:
    got = [r['body'] for r in c.execute('SELECT body FROM owner_outbox ORDER BY id').fetchall()]
assert sum('🟢' in g for g in got) == 2 and sum('📢 تحديث شحنة' in g for g in got) == 1, got
said = []
agent_runner.notify = said.append
assert 'تسجيل دخول' in dc.check_failed('لم يكتمل تسجيل الدخول في فسح خلال 10 دقائق') and dc.check_failed('x') == '' and len(said) == 1
print('OK')
'''


@db_only
def test_flow_on_database():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    r = subprocess.run([sys.executable, '-c', SCRIPT], cwd=root, capture_output=True, text=True, timeout=90)
    assert r.stdout.strip().endswith('OK'), r.stderr[-3000:] + r.stdout[-1500:]
