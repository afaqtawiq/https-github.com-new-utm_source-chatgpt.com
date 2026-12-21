import os
import subprocess
import sys

import pytest

from app import invoice_collection as ic

db_only = pytest.mark.skipif('afaaq_test' not in os.getenv('DATABASE_URL', ''), reason='needs local afaaq_test')


def test_message_matches_template_body():
    import datetime as dt
    row = {'contact_name': 'أبو خالد', 'customer': 'مؤسسة الوثبة', 'invoice_no': '3613', 'invoice_date': dt.date(2026, 10, 27), 'amount': 7131.55}
    text = ic.message(row)
    assert '3613' in text and '7,131.55' in text and '2026-10-27' in text and 'أبو خالد' in text
    from app.zernio_whatsapp import template_parameters
    spec = ic.template_spec()
    params = template_parameters({'components': [{'type': 'BODY', 'text': spec['components'][0]['text']}]}, text)
    assert params is not None


SCRIPT = r'''
from app import invoice_collection as ic
from app.storage import db
ic.init()
with db() as c:
    c.execute("DELETE FROM invoice_collections WHERE invoice_no='T3613'")
row = ic.add('T3613', 'مؤسسة الوثبة السريعة', '7,131.55', '0551234567', 'أبو خالد', '2026-10-27')
assert row['phone'] == '966551234567' and float(row['amount']) == 7131.55
assert 'T3613' in ic.open_text()
assert 'مسددة' in ic.mark_paid('T3613') and 'T3613' not in ic.open_text()
assert 'مغلقة' in ic.send('T3613')
print('OK')
'''


@db_only
def test_register_and_close():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    r = subprocess.run([sys.executable, '-c', SCRIPT], cwd=root, capture_output=True, text=True, timeout=60)
    assert r.stdout.strip().endswith('OK'), r.stderr[-2500:] + r.stdout[-500:]


GROUP_SCRIPT = r'''
from app import invoice_collection as ic, statement_groups, customer_groups
from app import transport_desk
from app.storage import db
ic.init()
with db() as c:
    c.execute("DELETE FROM invoice_collections WHERE invoice_no='T475005'")
sent = []
async def fake_pdf(conv, content, name, caption):
    sent.append(('pdf', conv, name, caption)); return 'm1'
statement_groups.send_pdf = fake_pdf
customer_groups.send = lambda conv, text: sent.append(('text', conv, text)) or 'm2'
row = ic.add_group('T475005', 'Abid Fast Cargo Shipping LLC', '8,066.48', 'conv-abid', 'Abid Fast Cargo', b'%PDF-1.4 x', 'Abid-Payment-Request-475005.pdf')
assert row['channel'] == 'group' and float(row['amount']) == 8066.48 and row['phone'] == ''
assert 'مرفق مطالبة' in ic.group_text(row) and '8,066.48' in ic.group_text(row)
out = ic.send('T475005')
assert '✅' in out and sent[0][0] == 'pdf' and sent[0][1] == 'conv-abid', out
out = ic.send('T475005')
assert sent[1][0] == 'text' and 'تذكير' in sent[1][2], sent
assert 'قروب «Abid Fast Cargo»' in ic.open_text()
assert 'مسددة' in ic.mark_paid('T475005') and 'مغلقة' in ic.send('T475005') and len(sent) == 2
print('OK')
'''


@db_only
def test_claim_followed_in_client_group():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    r = subprocess.run([sys.executable, '-c', GROUP_SCRIPT], cwd=root, capture_output=True, text=True, timeout=60)
    assert r.stdout.strip().endswith('OK'), r.stderr[-2500:] + r.stdout[-500:]


def test_noura_has_group_collection_tool():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    src = open(os.path.join(root, 'app', 'virtual_office.py'), encoding='utf-8').read()
    agent = open(os.path.join(root, 'app', 'command_agent.py'), encoding='utf-8').read()
    assert "'collect_invoice', 'collect_in_group'," in src and "'name': 'collect_in_group'" in agent and 'def tool_collect_in_group' in agent
