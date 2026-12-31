"""Inbox retention and the documents index, on an isolated PostgreSQL."""
import concurrent.futures
import hashlib
import json
import os
import re

import pytest

URL = os.getenv('DOCUMENTS_INDEX_TEST_URL')


@pytest.fixture
def env(monkeypatch):
    if not URL:
        pytest.skip('isolated DOCUMENTS_INDEX_TEST_URL required')
    monkeypatch.setenv('DATABASE_URL', URL)
    from app import storage
    monkeypatch.setattr(storage, 'DATABASE_URL', URL)
    storage.init_db('docs-index@example.invalid', 'isolated-test-password')
    from app import client_documents as cd, shipment_files as sf, staff_documents as sd
    monkeypatch.setattr(sd, 'to_office', lambda *a, **k: False)
    cd.init(); sf.init(); sd.init()
    with storage.db() as c:
        for t in ('staff_documents', 'staff_document_sha', 'client_documents', 'client_document_intake', 'shipment_file_docs', 'shipment_files'):
            c.execute('DELETE FROM ' + t)
    return storage.db, sd


def ids(db):
    with db() as c:
        return [r['id'] for r in c.execute('SELECT id FROM staff_documents ORDER BY id').fetchall()]


def shipment_copy(c, data, bill='HLCU1', name='BL-HLCU1.pdf'):
    c.execute('''INSERT INTO shipment_files(bill_no,customer,created_at,updated_at) VALUES(%s,'شركة <b>مواقيد</b>',NOW(),NOW())
        ON CONFLICT DO NOTHING''', (bill,))
    return c.execute('''INSERT INTO shipment_file_docs(bill_no,filename,mime,kind,data,sha,created_at)
        VALUES(%s,%s,'text/html','shipping_document',%s,%s,NOW()) RETURNING id''',
                     (bill, name, data, hashlib.sha256(data).hexdigest())).fetchone()['id']


def test_only_copy_is_never_deleted(env):
    db, sd = env
    first = [sd.save('office:1', f'{n}.pdf', '', b'%PDF only ' + str(n).encode()) for n in range(60)]
    assert ids(db) == first
    with db() as c:
        c.execute("UPDATE staff_documents SET created_at=NOW()-INTERVAL '90 days' WHERE id=%s", (first[0],))
        c.execute('DELETE FROM staff_document_sha')  # files received before this change have no recorded hash
        shipment_copy(c, b'%PDF only 1')             # and this one is safe on its shipment
    sd.save('office:1', 'new.pdf', '', b'%PDF new')
    left = ids(db)
    assert first[0] in left and first[1] not in left and first[2] in left and len(left) == 60


def test_repeats_past_the_limit_go_and_the_newest_copy_stays(env):
    db, sd = env
    same = [sd.save('966500000001', 'a.jpg', '', b'\xff\xd8\xff same') for _ in range(45)]
    other = sd.save('966500000002', 'a.jpg', '', b'\xff\xd8\xff same')
    assert ids(db) == same[-40:] + [other]


def test_concurrent_saves(env):
    db, sd = env
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        out = list(pool.map(lambda n: sd.save('office:1', 'x.pdf', '', b'%PDF ' + str(n % 3).encode()), range(64)))
    assert all(out) and len(ids(db)) == 40


def test_index(env, monkeypatch):
    db, sd = env
    from fastapi import FastAPI, HTTPException
    from fastapi.testclient import TestClient
    from app import documents_index as di, virtual_office as vo
    with db() as c:
        ship = shipment_copy(c, b'%PDF bill')
        evil = shipment_copy(c, b'<script>alert(1)</script>', name='x.html')
        c.execute("""INSERT INTO client_documents(company,company_key,doc_type,title,filename,mime,data,sha256,expires_on,note,created_at)
            VALUES('شركة الديار','ديار','vat_certificate','شهادة ضريبة القيمة المضافة','v.pdf','application/pdf','x','h','2020-01-01','النوع: س | الرقم: 3101 | الإصدار: -',NOW())""")
    sd.save('office:1', 'BL-HLCU1.pdf', '', b'%PDF bill')  # already on the shipment: not loose
    sd.save('966500000001', '', '', b'%PDF loose')
    loose = sd.save('office:1', 'فاتورة الوكيل.pdf', '', b'%PDF loose', {'document_kind': 'other', 'bill_no': 'HLCU9'})
    sd.save('office:agriculture:office:1', 'سر.pdf', '', b'%PDF private', preserve=True)
    app = FastAPI(); app.include_router(di.router); app.include_router(vo.router)
    web = TestClient(app)
    assert web.get('/office/documents').status_code == 401
    assert web.get(f'/office/documents/shipment/{ship}').status_code == 401
    monkeypatch.setattr(vo, '_admin', lambda r: {'id': 1})
    page = web.get('/office/documents').text
    assert 'بوليصة شحن — شركة &lt;b&gt;مواقيد&lt;/b&gt; — HLCU1' in page and '<b>مواقيد' not in page
    assert 'شهادة ضريبة القيمة المضافة — شركة الديار — 3101' in page and 'منتهي' in page
    assert re.findall(r'/office/documents/inbox/(\d+)', page) == [str(loose)] and 'مكرر 2 مرات' in page and 'فاتورة — HLCU9' in page
    assert 'سر.pdf' not in page
    got = web.get(f'/office/documents/shipment/{ship}')
    assert got.content == b'%PDF bill' and got.headers['content-type'] == 'application/pdf'
    bad = web.get(f'/office/documents/shipment/{evil}')
    assert bad.headers['content-type'] == 'application/octet-stream' and bad.headers['content-disposition'].startswith('attachment')
    with db() as c:
        private = c.execute("SELECT id FROM staff_documents WHERE filename='سر.pdf'").fetchone()['id']
    assert web.get(f'/office/documents/inbox/{private}').status_code == 404
