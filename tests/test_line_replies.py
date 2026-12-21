import os
import subprocess
import sys

import pytest

db_only = pytest.mark.skipif(not os.environ.get('AFAAQ_TEST_DATABASE_URL'), reason='needs test database')

SCRIPT = r'''
from app import line_replies as lr
from app.storage import db, utcnow
with db() as c:
    c.execute("CREATE TABLE IF NOT EXISTS users(id BIGSERIAL PRIMARY KEY)")
    c.execute("INSERT INTO users(id) VALUES(1) ON CONFLICT DO NOTHING")
    c.execute("""CREATE TABLE IF NOT EXISTS spacemail_inbox(id BIGSERIAL PRIMARY KEY, user_id BIGINT NOT NULL, uidvalidity TEXT NOT NULL,
        uid BIGINT NOT NULL, message_id TEXT, sender TEXT, subject TEXT, body TEXT, received TEXT, imported_at TIMESTAMPTZ NOT NULL)""")
    c.execute("DELETE FROM spacemail_inbox WHERE subject LIKE '%TESTLR12611BUJX2%'")
    rows = [
      ('No Reply - Hapag <do-not-reply@hlag.com>', 'Re: DO TESTLR12611BUJX2', 'Dear info, We received your request, thank you! Here is your case number 1.'),
      ('Hapag-Lloyd CS <saudiarabia@service.hlag.com>', 'RE: Payment Notice TESTLR12611BUJX2',
       'Dear info,\nPease note that the OBL is required with all below documents to be surrendered all at counter to link the DO\n* NCD letter MUST be filled\n--------------- Original Message ---------------\nFrom: info@afaqtawiqs.net\nWe confirm payment telex'),
    ]
    for i, (s, sub, b) in enumerate(rows):
        c.execute("INSERT INTO spacemail_inbox(user_id,uidvalidity,uid,sender,subject,body,received,imported_at) VALUES(1,'t',%s,%s,%s,%s,'2026-12-19',%s)",
                  (900000 + i, s, sub, b, utcnow()))
rs = lr.replies('TESTLR12611BUJX2')
assert len(rs) == 1, rs
assert 'أصل البوليصة في الكاونتر' in rs[0]['asks'] and 'خطاب NCD مختوم' in rs[0]['asks']
assert 'تلكس ريليز / سرندر' not in rs[0]['asks']   # «telex» was only in OUR quoted email
t = lr.text('TESTLR12611BUJX2')
assert 'لا تعيد نفس الطلب' in t
assert 'لا يوجد رد' in lr.text('TESTLRNOTHING99')
print('OK')
'''


@db_only
def test_line_reply_bodies_and_what_the_line_asked():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = dict(os.environ, DATABASE_URL=os.environ['AFAAQ_TEST_DATABASE_URL'])
    r = subprocess.run([sys.executable, '-c', SCRIPT], cwd=root, capture_output=True, text=True, timeout=60, env=env)
    assert r.stdout.strip().endswith('OK'), r.stderr[-2500:] + r.stdout[-500:]


def test_sultan_has_line_replies():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    vo = open(os.path.join(root, 'app', 'virtual_office.py'), encoding='utf-8').read()
    assert "'freight_quote_request', 'line_replies')" in vo and 'شغّل line_replies' in vo
