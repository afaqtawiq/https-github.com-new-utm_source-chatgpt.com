import os
import subprocess
import sys

import pytest

db_only = pytest.mark.skipif(not os.environ.get('AFAAQ_TEST_DATABASE_URL'), reason='needs test database')

SCRIPT = r'''
from app import line_email as le, staff_documents as sd
from app.storage import db
with db() as c:
    c.execute("""CREATE TABLE IF NOT EXISTS shipping_agent_contacts(id BIGSERIAL PRIMARY KEY, agent_id BIGINT NOT NULL, purpose TEXT NOT NULL,
        email TEXT, phone TEXT, contact_name TEXT, is_verified INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'active',
        created_at TIMESTAMPTZ NOT NULL, updated_at TIMESTAMPTZ NOT NULL, UNIQUE(agent_id,email,purpose))""")
    c.execute("""INSERT INTO shipping_agent_contacts(agent_id,purpose,email,created_at,updated_at) VALUES(1,'DO','saudiarabia@service.hlag.com',now(),now())
        ON CONFLICT DO NOTHING""")
assert le.registered('SaudiArabia@service.hlag.com') == 'saudiarabia@service.hlag.com'
assert le.registered('saudiarabia@servi.hapag-lloyd.com') is None
doc = sd.save('test:le', 'NCD.pdf', 'application/pdf', b'%PDF-1.4 test')
pend = []
out = le.prepare({'to': 'saudiarabia@servi.hapag-lloyd.com', 'subject': 's', 'body': 'body text here', 'doc_ids': [doc]}, pend.append)
assert 'غير مسجل' in out and not pend
out = le.prepare({'to': 'saudiarabia@service.hlag.com', 'subject': 's', 'body': 'body text here', 'doc_ids': []}, pend.append)
assert 'ما لقيت ملفًا' in out and not pend
out = le.prepare({'to': 'saudiarabia@service.hlag.com', 'bill': 'HLCUSGN2611BUEN7', 'subject': 'DO request', 'body': 'body text here', 'doc_ids': [doc]},
                 lambda action: pend.append(action) or 'AB12CD')
assert 'نفذ AB12CD' in out and 'NCD.pdf' in out and pend[0]['files'] == [['sd', doc]]
print('OK')
'''


@db_only
def test_line_email_attaches_and_only_to_registered_addresses():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = dict(os.environ, DATABASE_URL=os.environ['AFAAQ_TEST_DATABASE_URL'])
    r = subprocess.run([sys.executable, '-c', SCRIPT], cwd=root, capture_output=True, text=True, timeout=60, env=env)
    assert r.stdout.strip().endswith('OK'), r.stderr[-2500:] + r.stdout[-500:]
