"""Salma regression suite. Synthetic test database only; no external model calls."""
import hashlib
import json
import os
from urllib.parse import urlsplit

import pytest

URL = os.getenv('SALMA_TEST_DATABASE_URL', '')
if not URL:
    pytest.skip('requires isolated Salma database', allow_module_level=True)
target = urlsplit(URL)
assert target.hostname in ('localhost', '127.0.0.1') and target.path.endswith('_test')
assert not target.query and not target.fragment
os.environ['DATABASE_URL'] = URL

from app import client_documents as cd, staff_documents as sd
from app.storage import db


def result(company, kind, **kwargs):
    obj = dict(readable=True, multiple_documents=False, company=company, company_evidence='المنشأة: '+company,
               kind=kind, heading=cd.LABEL[kind], number='123456', issued='2026-01-01', expiry='2027-01-01')
    obj.update(kwargs)
    return json.dumps(obj, ensure_ascii=False)


# 64 synthetic classification cases (all supported classes, multiple companies).
@pytest.mark.parametrize('kind', tuple(cd.LABEL))
@pytest.mark.parametrize('company', ('شركة مدى التطوير للتجارة', 'شركة سلة الرحائب', 'آفاق طويق', 'شركة أخرى'))
def test_structured_document_types(kind, company):
    obj = cd._parse_facts(result(company, kind))
    assert obj['kind'] == kind and obj['company'] == company


@pytest.mark.parametrize('patch', [
    {'readable':False}, {'multiple_documents':True}, {'company':''}, {'company_evidence':'اسم آخر'},
    {'heading':'العنوان الوطني'}, {'expiry':'2026-02-30'}, {'expiry':'20200101'}, {'issued':'2028-01-01'},
    {'kind':'unknown'}, {'number':12345},
])
def test_invalid_extractions(patch):
    obj = json.loads(result('شركة مدى التطوير للتجارة', 'commercial_registration'))
    obj.update(patch)
    with pytest.raises((ValueError,TypeError)):
        cd._parse_facts(json.dumps(obj))


def test_names_types():
    assert cd.type_of('خطاب تفويض') == 'authorization_letter'
    assert cd.type_of('خطاب بنكي') == 'bank_letter'
    assert cd.type_of('السجل التجاري') == 'commercial_registration'
    assert cd._compatible_company('مدي التطوير','شركة مدى التطوير للتجارة')
    assert not cd._compatible_company('مدى التطوير','شركة مدى التطوير المتقدم')
    assert not cd._compatible_company('مدى','مدى التطوير')


def test_receipts_archive_integrity(monkeypatch):
    sd.init(); cd.init()
    owner='office:salma-test'
    other='office:salma-other'
    mada='شركة مدى التطوير للتجارة'
    different='شركة سلة الرحائب'
    data = {b'%PDF-1.4 synthetic CR A':(mada,'commercial_registration'),
            b'%PDF-1.4 synthetic VAT A':(mada,'vat_certificate'),
            b'%PDF-1.4 synthetic unrelated B':(different,'national_address'),
            b'%PDF-1.4 unreadable':None}
    def extract(row):
        info = data[bytes(row['data'])]
        if info is None:
            raise ValueError('unreadable')
        return cd._parse_facts(result(*info))
    monkeypatch.setattr(cd,'inspect_document',extract)
    ids=[]
    try:
        for content,sender in zip(data,(owner,owner,other,owner)):
            ids.append(sd.save(sender,'same.pdf','application/pdf',content,preserve=True))
        a,b,c,bad=ids
        assert c not in [r['id'] for r in cd.recent(owner)]
        with pytest.raises(ValueError):
            cd.save(owner,mada,'commercial_registration',name='same.pdf')
        with pytest.raises(ValueError):
            cd.save(owner,mada,'commercial_registration',source_id=c)
        assert 'لم تُحفظ' in cd.save_recent(owner,mada)
        token=cd.SOURCE_IDS.set((a,))
        try:
            with pytest.raises(ValueError):
                cd.save(owner,mada,'commercial_registration',source_id=b)
            saved=cd.save(owner,'مدى التطوير','commercial_registration')
        finally:
            cd.SOURCE_IDS.reset(token)
        assert 'حفظت' in saved
        row=cd.find(mada,'commercial_registration')
        assert bytes(row['data']) == list(data)[0]
        assert hashlib.sha256(bytes(row['data'])).hexdigest() == row['sha256']
        assert '/office/docs/' in cd.send(mada,'commercial_registration',None)
        assert 'محفوظ من قبل' in cd.save(owner,mada,source_id=a)
        assert 'لم يُؤرشف' in cd.save(owner,different,source_id=b)
        assert 'لم يُؤرشف' in cd.save(owner,mada,doc_type='commercial_registration',source_id=b)
        assert 'لم يُؤرشف' in cd.save(owner,mada,source_id=bad)
        assert 'حفظت' in cd.save_recent(owner,mada,source_ids=[b])
        with db() as conn:
            assert conn.execute('SELECT COUNT(*) n FROM client_documents WHERE sha256=ANY(%s)',
                                 ([hashlib.sha256(v).hexdigest() for v in data],)).fetchone()['n']==2
            pending=conn.execute('SELECT status,data FROM client_document_intake WHERE source_id=%s',(bad,)).fetchone()
            assert pending['status']=='review' and bytes(pending['data'])==list(data)[3]
        assert str(bad) in cd.pending_text(owner)
        assert 'ضريبة' in cd.list_text(mada)
        # Simulate legacy metadata conflict; never update/delete the existing archived row.
        with db() as conn:
            conn.execute('UPDATE client_documents SET doc_type=%s WHERE id=%s',('contract',row['id']))
        assert 'متعارض' in cd.save(owner,mada,source_id=a)
        with db() as conn:
            assert conn.execute('SELECT doc_type FROM client_documents WHERE id=%s',(row['id'],)).fetchone()['doc_type']=='contract'
    finally:
        # All rows belong only to this disposable local test database.
        with db() as conn:
            conn.execute('DELETE FROM client_document_intake WHERE source_id=ANY(%s)',(ids,))
            conn.execute('DELETE FROM staff_documents WHERE id=ANY(%s)',(ids,))
            conn.execute('DELETE FROM client_documents WHERE sha256=ANY(%s)',([hashlib.sha256(v).hexdigest() for v in data],))


def test_single_file_model_call(monkeypatch):
    import asyncio
    seen=[]
    async def fake(row, prompt, max_tokens=900, *, include_companions=True):
        seen.append((row['id'],include_companions))
        return result('شركة مدى التطوير','commercial_registration')
    monkeypatch.setattr(sd,'_ask_model',fake)
    from app import transport_desk
    monkeypatch.setattr(transport_desk,'run_async',lambda fn,timeout: asyncio.run(fn()))
    assert cd.inspect_document({'id':42})['kind']=='commercial_registration'
    assert seen==[(42,False)]


def test_links_preserved():
    url='https://example.invalid/salma-archive-test'
    try:
        assert 'حفظت رابط' in cd.save_link('رابط تجريبي',url)
        assert url in cd.open_link('رابط تجريبي')
        with pytest.raises(ValueError):
            cd.save_link('secret',url+'?password=123')
    finally:
        with db() as conn:
            conn.execute('DELETE FROM saved_links WHERE url=%s',(url,))


def test_real_uploads_of_19_december_are_readable():
    # «أكثر من 4 ساعات عشان نرفع مستندات مدى التطوير» — every real upload failed with ValueError / JSONDecodeError.
    raw = '```json\n' + result('مؤسسة سلة الرحائب للتجارة', 'fasah_authorization', heading='تفويض مخلص جمركي') + '\n```'
    facts = cd._parse_facts(raw)
    assert facts['kind'] == 'fasah_authorization'
    # pdftotext gives Arabic presentation forms; the same name must count as evidence.
    cd._check_source(facts, 'ﺗﻔﻮﻳﺾ ﻣﺨﻠﺺ ﺟﻤﺮﻛﻲ ' * 3 + 'ﻣﺆﺳﺴﺔ ﺳﻠﺔ ﺍﻟﺮﺣﺎﺋﺐ ﻟﻠﺘﺠﺎﺭﺓ ' * 3)
    for title, kind in (('بوليصة الشحن', 'bill_of_lading'), ('سداد البيان الجمركي', 'payment_receipt'),
                        ('البيان الجمركي', 'customs_declaration'), ('فاتورة الوكيل', 'commercial_invoice'),
                        ('تفويض مخلص جمركي', 'fasah_authorization'), ('رخصة تخليص جمركي', 'customs_license')):
        assert cd.type_of(title) == kind


def test_wrong_company_in_source_is_still_refused():
    facts = cd._parse_facts(result('شركة مدى التطوير للتجارة', 'commercial_registration'))
    with pytest.raises(ValueError):
        cd._check_source(facts, 'السجل التجاري ' * 5 + 'شركة سلة الرحائب للتجارة ' * 3)


def test_saber_shipment_certificate_is_not_a_broker_licence():
    import json
    from app import client_documents as cd
    raw = json.dumps({'readable': True, 'multiple_documents': False, 'company': 'مؤسسة مدى التطوير الحديث للتجارة',
                      'company_evidence': 'مؤسسة مدى التطوير الحديث للتجارة', 'kind': 'customs_license',
                      'heading': 'رخصة تخليص', 'number': 'CN-26-2689498', 'issued': '2026-12-14', 'expiry': '2027-03-14'},
                     ensure_ascii=False)
    assert cd._parse_facts(raw)['kind'] == 'saber_certificate'
    assert cd.type_of('شهادة مطابقة الإرسالية') == 'saber_certificate'
    assert cd.type_of('رخصة مخلص جمركي') == 'customs_license'


def test_shipping_line_letters_and_address_proof_have_their_own_types():
    """Owner 25 Dec 2026: Al-Dayar's chamber-certified letters for Hapag-Lloyd and its address proof were refused."""
    from app import client_documents as cd
    assert cd.type_of('الموضوع: تفويض باستلام أذونات التسليم واسترجاع مبالغ التأمين') == 'authorization_letter'
    assert cd.type_of('تفويض مخلص جمركي') == 'fasah_authorization'
    assert cd.type_of('No Containers Deposit Undertaking Letter') == 'undertaking_letter'
    assert cd.type_of('طلب إلغاء التأمين مقابل تعهد') == 'undertaking_letter'
    assert cd.type_of('إثبات عنوان') == 'national_address'
    assert cd._heading_fits('Address Proof', 'national_address')
    import json
    raw = json.dumps({'readable': True, 'multiple_documents': False, 'company': 'شركة الديار المتألفة للتجارة',
                      'company_evidence': 'شركة الديار المتألفة للتجارة', 'kind': 'authorization_letter',
                      'heading': 'تفويض باستلام أذونات التسليم واسترجاع مبالغ التأمين', 'number': None,
                      'issued': None, 'expiry': None}, ensure_ascii=False)
    assert cd._parse_facts(raw)['kind'] == 'authorization_letter'


def test_broken_text_layer_falls_back_to_ocr(monkeypatch):
    from app import client_documents as cd
    import json
    raw = json.dumps({'readable': True, 'multiple_documents': False, 'company': 'شركة الديار المتألفة للتجارة',
                      'company_evidence': 'شركة الديار المتألفة للتجارة', 'kind': 'undertaking_letter',
                      'heading': 'خطاب تعهد', 'number': None, 'issued': None, 'expiry': None}, ensure_ascii=False)
    monkeypatch.setattr(cd, '_source_text', lambda row: 'ركة الدي#أر ‪-‬ب ! أت ( ' * 5)
    monkeypatch.setattr(cd, '_ocr_text', lambda row: 'شركة الديار المتألفة للتجارة — خطاب تعهد مقابل إلغاء التأمين')
    import app.staff_documents as sd
    monkeypatch.setattr(sd, '_ask_model', lambda *a, **k: _done(raw))
    import app.transport_desk as td
    monkeypatch.setattr(td, 'run_async', lambda f, timeout=0: raw)
    assert cd.inspect_document({'data': b'%PDF-1.4', 'mime': 'application/pdf'})['kind'] == 'undertaking_letter'
    monkeypatch.setattr(cd, '_ocr_text', lambda row: 'something else entirely with no company name in it at all here')
    import pytest
    with pytest.raises(ValueError):
        cd.inspect_document({'data': b'%PDF-1.4', 'mime': 'application/pdf'})


async def _done(v):
    return v
