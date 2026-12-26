import datetime as dt
import os
import subprocess
import sys

import pytest

from app import do_chain as dc

db_only = pytest.mark.skipif('afaaq_test' not in os.getenv('DATABASE_URL', ''), reason='needs local afaaq_test')
NOW = dt.datetime(2026, 12, 26, 14, 0, tzinfo=dc.RIYADH)


def row(**kw):
    return dict({'id': 1, 'bill_no': 'TESTDO0001', 'customer': 'شركة تجريبية', 'containers': '["TEMU1234567"]', 'steps': '{}',
                 'stage': 'released', 'shipping_line': 'Hapag-Lloyd', 'declaration_no': '1000001'}, **kw)


def test_request_sent_is_not_the_end():
    done = dc.state(row(steps='{"delivery_order":{"status":"sent","at":"2026-12-24T10:00+03:00"}}'))
    assert dc.current(done) == 'invoice'


def test_paid_implies_earlier_and_link_is_open_with_age():
    r = row(steps='{"do_chain":{"paid":{"at":"2026-12-24T10:00+03:00","note":"SADAD 1"}}}')
    done = dc.state(r)
    assert dc.current(done) == 'linked'
    text = '\n'.join(dc.lines(r, [], NOW))
    assert 'المفتوح الآن: ربط إذن التسليم في فسح منذ 2 يوم' in text
    assert 'آخر يوم مجاني غير مسجل: TEMU1234567' in text
    subject, body = dc.reminder(r, done)
    assert 'has been paid' in body and 'SADAD 1' in body


def test_no_payment_claim_before_payment():
    r = row(steps='{"delivery_order":{"status":"sent"}}')
    assert 'paid' not in dc.reminder(r, dc.state(r))[1].lower().replace('payable', '')


def test_released_is_not_linked_but_out_of_port_is():
    assert 'linked' not in dc.state(row())
    assert dc.current(dc.state(row(stage='trucking'))) == 'returned'


def test_returned_needs_every_container():
    r = row(stage='delivered', containers='["TEMU1234567","TEMU7654321"]')
    one = [{'container': 'TEMU1234567', 'status': 'returned'}]
    assert dc.current(dc.state(r, one)) == 'returned'
    assert dc.current(dc.state(r, one + [{'container': 'TEMU7654321', 'status': 'returned'}])) == 'closed'


def test_sultan_has_the_tool():
    from app import command_agent, virtual_office
    assert 'delivery_order_chain' in virtual_office.DEPARTMENTS['containers']['tools']
    assert callable(command_agent.tool_delivery_order_chain)


SCRIPT = r'''
import datetime as dt, json, os
os.environ['WHATSAPP_COMMAND_OWNER'] = '966500000001'
from app import shipment_files as sf, shipment_workflow as sw, container_returns as cr, line_desk, do_chain as dc
from app.storage import db, utcnow
real_open = dc.open_files
sf._start_flow = lambda b: None; sf._handoff = lambda b: None
sf.init(); sw.init(); cr.init(); line_desk.init()
now = dt.datetime.now(dc.RIYADH)
with db() as c:
    c.execute("DELETE FROM shipment_files WHERE bill_no='TESTDO0001'")
    c.execute("DELETE FROM container_return_events WHERE container_id IN (SELECT id FROM container_returns WHERE container='TEMU1234567')")
    c.execute("DELETE FROM container_returns WHERE container='TEMU1234567'")
    c.execute("CREATE TABLE IF NOT EXISTS whatsapp_admin_audit(id BIGSERIAL PRIMARY KEY, sender TEXT, conversation_id TEXT, created_at TIMESTAMPTZ DEFAULT NOW())")
    c.execute("CREATE TABLE IF NOT EXISTS whatsapp_voice_pending(token TEXT PRIMARY KEY, sender TEXT NOT NULL, conversation_id TEXT NOT NULL, command TEXT NOT NULL, expires_at TIMESTAMPTZ NOT NULL, consumed BOOLEAN DEFAULT FALSE)")
    c.execute("INSERT INTO whatsapp_admin_audit(sender,conversation_id) VALUES('966500000001','conv1')")
    c.execute("""INSERT INTO shipment_files(bill_no,customer,shipping_line,containers,stage,eta,created_at,updated_at)
        VALUES('TESTDO0001','شركة تجريبية','Hapag-Lloyd','["TEMU1234567"]','released',%s,%s,%s)""", (now-dt.timedelta(days=12), utcnow(), utcnow()))
dc.open_files = lambda c, now: c.execute("SELECT * FROM shipment_files WHERE bill_no='TESTDO0001' AND stage<>'closed'").fetchall()
sw.line_contact = lambda row: {'name': 'Hapag-Lloyd', 'email': 'line@example.com', 'purpose': 'D/O'}
sent = []
sw.execute = lambda action: sent.append(action)
assert 'لا أقفل' in dc.record('TESTDO0001', 'closed')
assert 'لم أسجل' in dc.record('TESTDO0001', 'returned')
out = dc.record('TESTDO0001', 'سداد', 'INV 1 — SADAD 2', 'سلطان')
assert 'سجّلت «سداد الفاتورة»' in out and 'المفتوح الآن: ربط إذن التسليم' in out, out
with db() as c:
    assert 'TESTDO0001' in [r['bill_no'] for r in real_open(c, now)]
d = dc.digest(now + dt.timedelta(hours=50))
assert 'ربط إذن التسليم في فسح: لم يتم منذ 2 يوم' in d and 'نفذ ' in d and 'line@example.com' in d, d
again = dc.digest(now + dt.timedelta(hours=1))
assert 'تذكير الوكيل مجهّز' in again, again
assert sent == []
nine = now.replace(hour=9, minute=5)
with db() as c:
    c.execute('DROP TABLE IF EXISTS do_chain_runs')
assert dc.tick(nine) and dc.tick(nine) == '' and dc.tick(now.replace(hour=22)) == ''
dc.record('TESTDO0001', 'linked')
assert dc.current(dc.state(sf.find('TESTDO0001')[0])) == 'returned'
assert 'سلسلة الإذن' in sf.card(sf.find('TESTDO0001')[0])
cr.track({'container': 'TEMU1234567', 'bill': 'TESTDO0001', 'free_until': str(now.date())})
assert 'اليوم آخر يوم' in dc.record('TESTDO0001')
with db() as c:
    c.execute("UPDATE container_returns SET status='returned' WHERE container='TEMU1234567'")
assert 'سجّلت «تقفيل الملف»' in dc.record('TESTDO0001', 'closed')
assert sf.find('TESTDO0001')[0]['stage'] == 'closed' and dc.digest(now) == ''
with db() as c:
    c.execute("DELETE FROM shipment_files WHERE bill_no='TESTDO0001'")
    c.execute("DELETE FROM container_return_events WHERE container_id IN (SELECT id FROM container_returns WHERE container='TEMU1234567')")
    c.execute("DELETE FROM container_returns WHERE container='TEMU1234567'")
print('OK')
'''


@db_only
def test_chain_on_database():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    r = subprocess.run([sys.executable, '-c', SCRIPT], cwd=root, capture_output=True, text=True, timeout=90)
    assert r.stdout.strip().endswith('OK'), r.stderr[-3000:] + r.stdout[-1500:]


# ---- FASAH proof of the D/O link (owner, 26 Dec 2026: «تأخير إذن التسليم تقصير مباشر») ----
def test_check_line_shows_fasah_proof():
    assert dc.check_line(row()) == ''
    no = row(steps='{"do_check":{"at":"2026-12-26T08:31+03:00","result":"no_do"}}')
    assert 'لا يوجد إذن تسليم' in dc.check_line(no) and '08:31' in dc.check_line(no)
    ok = row(steps='{"do_check":{"at":"2026-12-26T08:31+03:00","result":"linked"}}')
    assert 'مربوط' in dc.check_line(ok)


def test_check_slots_before_digest():
    assert all(h + 1 in dc.SLOTS for h in dc.CHECK_SLOTS)


def test_sultan_has_the_fasah_check():
    from app import agent_runner, command_agent, virtual_office
    assert 'fasah_do_check' in virtual_office.DEPARTMENTS['containers']['tools']
    assert callable(command_agent.tool_fasah_do_check)
    assert agent_runner.KINDS.get('fasah_do_check')


def test_runner_check_is_read_only():
    src = open('desktop-runner/afaq_runner.py', encoding='utf-8').read()
    body = src[src.index('DO_CHECK_AREAS'):src.index('def find_row')]
    assert 'تقديم الطلب' not in body and "type=radio" not in body and 'التالي' not in body
    assert 'لا يوجد إذن تسليم' in body or 'إذن تسليم' in body


@db_only
def test_create_task_validates_numbers():
    from app import agent_runner as ar
    tid, msg = ar.create_task('fasah_do_check', {'numbers': ['abc']}, 'اختبار')
    assert tid is None and 'رقم بيان' in msg
