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


def test_filing(env, monkeypatch):
    db, sd = env
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app import client_documents as cd, documents_index as di, virtual_office as vo
    with db() as c:
        c.execute('DELETE FROM document_reviews')
        shipment_copy(c, b'%PDF other')
        add = """INSERT INTO client_documents(company,company_key,doc_type,title,filename,mime,data,sha256,expires_on,created_at)
            VALUES(%s,%s,%s,%s,'f','application/pdf',%s,%s,%s,NOW()) RETURNING id"""
        row = lambda company, kind, data, exp=None: c.execute(add, (company, cd.key_of(company), kind, cd.LABEL.get(kind, 'مستند'), data,
                                                                    hashlib.sha256(data).hexdigest(), exp)).fetchone()['id']
        card = row('آفاق طويق', 'commercial_registration', b'%PDF bank card')
        lic = row('مدى التطوير', 'customs_license', b'%PDF licence', '1449-07-09')
        ours = row('آفاق طويق', 'customs_license', b'%PDF licence', '1449-07-09')
        row('آفاق طويق', 'national_address', b'%PDF address', '2020-01-01')
        racket = row('آفاق طويق', 'other', b'%PDF racket')
    a = sd.save('office:1', '', '', b'%PDF declaration')
    b = sd.save('966500000001', '', '', b'%PDF greeting')
    k = sd.save('966500000001', '', '', b'%PDF statement')
    app = FastAPI(); app.include_router(di.router)
    web = TestClient(app)
    assert web.post('/office/documents/file', json={'items': [{}]}).status_code == 401
    monkeypatch.setattr(vo, '_admin', lambda r: {'id': 1, 'csrf': 'tok', 'name': 'المدير'})
    assert web.post('/office/documents/file', json={'items': [{}]}).status_code == 403
    before = web.get('/office/documents').text
    assert 'ينتهي 1449-07-09 هـ' in before and '<b class="bad">' not in before
    assert 'العنوان الوطني — آفاق طويق' in before and '2020-01-01' not in before + cd.list_text('آفاق طويق')
    out = web.post('/office/documents/file', headers={'x-csrf-token': 'tok'}, json={'items': [
        {'place': 'inbox', 'id': a, 'to': 'shipment', 'bill': 'HLCU1', 'title': 'بيان جمركي'},
        {'place': 'inbox', 'id': b, 'to': 'skip'},
        {'place': 'inbox', 'id': k, 'to': 'company', 'company': 'هيفاء قايد', 'title': 'كشف حساب'},
        {'place': 'archive', 'id': card, 'to': 'company', 'company': 'آفاق طويق', 'title': 'بيانات حساب بنك الرياض', 'kind': 'bank_letter'},
        {'place': 'archive', 'id': lic, 'to': 'company', 'company': 'آفاق طويق', 'title': 'رخصة التخليص الجمركي', 'number': '2513', 'expires': '2027-12-08'},
        {'place': 'archive', 'id': racket, 'to': 'skip'},
        {'place': 'inbox', 'id': a, 'to': 'shipment', 'bill': 'NOPE', 'title': 'بيان جمركي'},
        {'place': 'archive', 'id': card, 'to': 'company', 'company': 'آفاق طويق', 'title': 'سجل', 'expires': '1449-01-01'}]}).json()['results']
    assert [r['ok'] for r in out] == [True] * 6 + [False] * 2, out
    page = web.get('/office/documents').text
    assert '/inbox/' not in page and 'بيان جمركي — شركة' in page and 'كشف حساب — هيفاء قايد' in page
    assert cd.find('آفاق طويق', 'السجل التجاري') is None  # a bank card is no longer sent as the commercial registration
    assert cd.find('آفاق طويق', 'خطاب بنكي')['id'] == card
    licence = cd.find('آفاق طويق', 'رخصة التخليص الجمركي')
    assert licence['id'] == ours and licence['verified'] and str(licence['expires_on']) == '2027-12-08'
    assert 'مدى' not in cd.list_text() and 'السجل التجاري' in cd.list_text('آفاق طويق').split('ناقص')[1]
    with db() as c:
        assert c.execute('SELECT COUNT(*) n FROM client_documents').fetchone()['n'] == 6 and len(ids(db)) == 3
