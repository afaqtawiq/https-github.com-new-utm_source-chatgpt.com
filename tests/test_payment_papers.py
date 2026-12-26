import datetime as dt
import os
import subprocess
import sys
from decimal import Decimal

import pytest

from app import payment_papers as pp

db_only = pytest.mark.skipif('afaaq_test' not in os.getenv('DATABASE_URL', ''), reason='needs local afaaq_test')
NOW = dt.datetime(2026, 12, 26, 14, 0, tzinfo=pp.RIYADH)


def paper(kind, **kw):
    return dict({'id': 1, 'kind': kind, 'ref': '', 'amount': None, 'invoice_doc': None, 'paid': None, 'receipt_doc': None,
                 'receipt_ref': '', 'not_due': False, 'note': ''}, **kw)


def test_owner_order_and_due_time():
    assert pp.KEYS == ['line', 'operator', 'mawani', 'storage']
    assert pp.due_kinds({'stage': 'booked', 'eta': NOW + dt.timedelta(days=2)}, now=NOW) == ['line']
    assert pp.due_kinds({'stage': 'arrived', 'eta': NOW - dt.timedelta(days=1)}, now=NOW) == ['line', 'operator', 'mawani']
    assert pp.due_kinds({'stage': 'arrived', 'eta': NOW - dt.timedelta(days=4)}, now=NOW) == pp.KEYS
    assert pp.due_kinds({'stage': 'trucking', 'eta': None}, now=NOW) == pp.KEYS


def test_invoice_without_receipt_is_not_settled():
    p = paper('line', invoice_doc=5, amount=Decimal('4498.75'), ref='2545')
    assert not pp.settled(p)
    assert pp.missing([p], ['line'])[0][1].startswith('إيصال سداد فاتورة الوكيل الملاحي رقم 2545 (4,498.75')
    assert 'الناقص الفاتورة نفسها' in pp.missing([paper('line', receipt_doc=6)], ['line'])[0][1]


def test_short_payment_is_named():
    p = paper('mawani', invoice_doc=5, amount=Decimal('2750'), receipt_doc=6, paid=Decimal('2000'))
    assert not pp.settled(p) and 'الناقص 750.00' in pp.missing([p], ['mawani'])[0][1]
    assert pp.settled(dict(p, paid=Decimal('2750')))


def test_noura_has_the_tool_and_role():
    from app import command_agent, virtual_office
    d = virtual_office.DEPARTMENTS
    assert 'payment_papers' in d['finance']['tools'] and 'payment_papers' in d['containers']['tools']
    assert 'payment_papers' in d['finance']['role']
    assert callable(command_agent.HANDLERS['payment_papers'])


SCRIPT = r'''
import datetime as dt
from app import payment_papers as pp, shipment_files as sf, shipment_workflow as sw, staff_documents as sd, do_chain as dc
from app.storage import db, utcnow
sf._start_flow = lambda b: None; sf._handoff = lambda b: None
sf.init(); sw.init(); sd.init(); pp.init()
now = dt.datetime.now(pp.RIYADH)
B = 'TESTPAY00001'
def clean(c):
    for t in ('payment_papers', 'shipment_file_docs', 'shipment_files'):
        c.execute(f"DELETE FROM {t} WHERE bill_no='{B}'")
    c.execute("DELETE FROM staff_documents WHERE sender='999'")
with db() as c:
    clean(c)
    c.execute("""INSERT INTO shipment_files(bill_no,customer,containers,stage,eta,created_at,updated_at)
        VALUES(%s,'شركة تجريبية','["TEMU7654321"]','trucking',%s,%s,%s)""", (B, now-dt.timedelta(days=9), utcnow(), utcnow()))
    d = [c.execute("INSERT INTO staff_documents(sender,filename,mime,data,created_at) VALUES('999',%s,'application/pdf',%s,%s) RETURNING id",
         (f'f{i}.pdf', b'%PDF-' + str(i).encode(), utcnow())).fetchone()['id'] for i in range(6)]
out = pp.record(B)
assert 'المطلوب الآن: فاتورة الوكيل' in out and out.count('لم تصل') == 4, out
assert 'لم أسجل شيئًا' in pp.record(B, 'line', 'receipt')
assert 'لم أسجل شيئًا' in pp.record(B, 'line', 'invoice', 999999999)
assert 'لم أسجل شيئًا' in pp.record(B, 'line', 'invoice', d[0], 'abc')
out = pp.record(B, 'line', 'invoice', d[0], '4,498.75', '2545')
assert 'المطلوب الآن: إيصال سداد فاتورة الوكيل الملاحي رقم 2545' in out, out
assert dc.current(dc.state(sf.find(B)[0])) == 'returned'  # already out of port
assert 'لم أكرره' in pp.record(B, 'line', 'invoice', d[0], '4498.75', '2545')
out = pp.record(B, 'line', 'receipt', d[1], '4498.75', receipt_ref='SADAD 9')
assert 'المطلوب الآن: فاتورة المشغل' in out, out
# receipt first, then its invoice
assert 'الفاتورة نفسها' in pp.record(B, 'operator', 'receipt', d[2], '3735.75')
assert 'المطلوب الآن: فاتورة الموانئ' in pp.record(B, 'operator', 'invoice', d[3], '3735.75', 'CE-1')
# second operator invoice stays separate and open
out = pp.record(B, 'operator', 'invoice', d[4], '577', 'CE-2')
assert 'إيصال سداد فاتورة المشغل (موانئ دبي أو بوابة البحر الأحمر) رقم CE-2' in out, out
assert 'لا أسجل «لا توجد»' in pp.record(B, 'operator', 'none')
pp.record(B, 'operator', 'receipt', d[5], '577', 'CE-2')
assert 'لا توجد' in pp.record(B, 'storage', 'none', note='أكده المالك')
w = pp.close_warning(f'مطالبة مقفلة 4 بيان 1 / {B}')
assert 'فاتورة الموانئ' in w and 'الأرضيات' not in w, w
assert pp.close_warning('بدون بوليصة') == ''
with db() as c:
    assert c.execute('SELECT count(*) n FROM shipment_file_docs WHERE bill_no=%s', (B,)).fetchone()['n'] == 6
assert 'مستندات السداد: ناقص' in sf.card(sf.find(B)[0])
dc.open_files = lambda c, now: c.execute("SELECT * FROM shipment_files WHERE bill_no=%s", (B,)).fetchall()
assert B in pp.digest() and 'فاتورة الموانئ' in pp.digest()
with db() as c:
    c.execute('DROP TABLE IF EXISTS payment_papers_runs')
ten = now.replace(hour=10, minute=5)
assert pp.tick(ten) and pp.tick(ten) == '' and pp.tick(now.replace(hour=22)) == ''
pp.record(B, 'mawani', 'invoice', d[0], '550'); pp.record(B, 'mawani', 'receipt', d[1], '550')
assert 'مكتملة' in pp.record(B) and pp.digest() == '' and pp.close_warning(B) == ''
with db() as c:
    clean(c)
    # the line invoice and payment reach Sultan's chain before the box leaves
    c.execute("INSERT INTO shipment_files(bill_no,customer,containers,stage,eta,created_at,updated_at) VALUES(%s,'ت','[]','arrived',%s,%s,%s)", (B, now, utcnow(), utcnow()))
    d = [c.execute("INSERT INTO staff_documents(sender,data,created_at) VALUES('999',%s,%s) RETURNING id", (b'%PDF-x' + bytes([65+i]), utcnow())).fetchone()['id'] for i in range(2)]
pp.record(B, 'line', 'invoice', d[0], '100', 'L1')
assert dc.current(dc.state(sf.find(B)[0])) == 'paid'
pp.record(B, 'line', 'receipt', d[1], '100')
assert dc.current(dc.state(sf.find(B)[0])) == 'linked'
with db() as c:
    clean(c)
print('OK')
'''


@db_only
def test_papers_on_database():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    r = subprocess.run([sys.executable, '-c', SCRIPT], cwd=root, capture_output=True, text=True, timeout=90)
    assert r.stdout.strip().endswith('OK'), r.stderr[-3000:] + r.stdout[-1500:]
