"""Owner, 15 Dec 2026: سلمى keeps the authorized companies' documents and gives a copy on request."""
import pytest


def test_save_list_find_and_link(monkeypatch):
    from app import client_documents as _cd
    monkeypatch.setattr(_cd, 'details', lambda row: ('', None))
    try:
        from app.storage import db
        from app import client_documents as cd, staff_documents
        staff_documents.init()
        cd.init()
    except Exception as exc:
        pytest.skip(f'database unavailable: {type(exc).__name__}')
    owner = 'office:test-cd'
    with db() as c:
        c.execute("DELETE FROM client_documents WHERE company LIKE '%%تجربةأرشيف%%'")
        c.execute('DELETE FROM staff_documents WHERE sender=%s', (owner,))
    staff_documents.save(owner, 'CR-mada.pdf', 'application/pdf', b'%PDF-1.4 cr %%EOF')
    msg = cd.save(owner, 'شركة مدى التطوير تجربةأرشيف', 'سجل تجاري', expires='2027-05-01')
    again = cd.save(owner, 'مدي التطوير تجربةأرشيف', 'السجل التجاري')
    listing = cd.list_text('مدي التطوير تجربةأرشيف')
    row = cd.find('مدى التطوير تجربةأرشيف', 'سجل تجاري')
    link = cd.send('مدى التطوير تجربةأرشيف', 'سجل تجاري', None)
    with db() as c:
        c.execute("DELETE FROM client_documents WHERE company LIKE '%%تجربةأرشيف%%'")
        c.execute('DELETE FROM staff_documents WHERE sender=%s', (owner,))
    assert 'حفظت «السجل التجاري»' in msg and 'من قبل' in again
    assert 'السجل التجاري' in listing and 'ناقص' in listing and 'تفويض فسح' in listing
    assert row and bytes(row['data']).startswith(b'%PDF') and f'/office/docs/{row["id"]}' in link


def test_types_and_names():
    from app import client_documents as cd
    assert cd.type_of('شهادة الضريبة') == 'vat_certificate' and cd.type_of('العنوان الوطني') == 'national_address'
    assert cd.key_of('شركة مدى التطوير') == cd.key_of('مدي التطوير')


def test_afaq_own_documents_types():
    from app import client_documents as cd
    assert cd.type_of('رخصة التخليص') == 'customs_license' and cd.type_of('رخصة النقل') == 'transport_license'


def test_links_save_and_open():
    try:
        from app.storage import db
        from app import client_documents as cd
        cd.init_links()
    except Exception as exc:
        pytest.skip(f'database unavailable: {type(exc).__name__}')
    url = 'https://www.dpworld.com/test-afaq-link'
    with db() as c:
        c.execute('DELETE FROM saved_links WHERE url=%s', (url,))
    msg = cd.save_link('موانئ دبي', 'هذا الرابط ' + url, actor='المدير')
    opened = cd.open_link('موانئ دبي')
    with pytest.raises(ValueError):
        cd.save_link('x', 'https://x.com/login?password=123')
    with db() as c:
        c.execute('DELETE FROM saved_links WHERE url=%s', (url,))
    assert 'حفظت رابط' in msg and url in opened


def test_office_sees_files_sent_on_whatsapp(monkeypatch):
    from app import client_documents as _cd
    monkeypatch.setattr(_cd, 'details', lambda row: ('', None))
    try:
        from app.storage import db
        from app import client_documents as cd, staff_documents
        staff_documents.init(); cd.init()
    except Exception as exc:
        pytest.skip(f'database unavailable: {type(exc).__name__}')
    monkeypatch.setenv('WHATSAPP_COMMAND_OWNER', '966500009991')
    with db() as c:
        c.execute("DELETE FROM staff_documents WHERE sender='966500009991'")
        c.execute("DELETE FROM client_documents WHERE company LIKE '%%تجربةسلة%%'")
    staff_documents.save('+966500009991', 'سجل سلة الرحائب.pdf', 'application/pdf', b'%PDF-1.4 salla %%EOF')
    inbox = cd.inbox_text('office:42')
    msg = cd.save('office:42', 'سلة الرحائب تجربةسلة', 'سجل تجاري', name='سجل سلة')
    with db() as c:
        c.execute("DELETE FROM staff_documents WHERE sender='966500009991'")
        c.execute("DELETE FROM client_documents WHERE company LIKE '%%تجربةسلة%%'")
    assert 'سجل سلة الرحائب.pdf' in inbox and 'حفظت' in msg


def test_save_recent_classifies_unnamed_files(monkeypatch):
    from app import client_documents as _cd
    monkeypatch.setattr(_cd, 'details', lambda row: ('النوع: شهادة | الرقم: 300000 | الانتهاء: 2027-01-01', '2027-01-01'))
    try:
        from app.storage import db
        from app import client_documents as cd, staff_documents
        staff_documents.init(); cd.init()
    except Exception as exc:
        pytest.skip(f'database unavailable: {type(exc).__name__}')
    owner = 'office:test-sr'
    monkeypatch.setattr(cd, '_pdf_text', lambda data: 'شهادة تسجيل في ضريبة القيمة المضافة' if b'vat' in data else 'إثبات عنوان العنوان الوطني')
    with db() as c:
        c.execute("DELETE FROM client_documents WHERE company LIKE '%%تجربةحفظ%%'")
        c.execute("DELETE FROM staff_documents WHERE sender LIKE 'office:%%' OR sender='966500009992'")
    staff_documents.save(owner, '', 'application/pdf', b'%PDF-1.4 vat %%EOF')
    staff_documents.save(owner, '', 'application/pdf', b'%PDF-1.4 addr %%EOF')
    msg = cd.save_recent(owner, 'سلة الرحائب تجربةحفظ')
    again = cd.save_recent(owner, 'سلة الرحائب تجربةحفظ')
    with db() as c:
        c.execute("DELETE FROM client_documents WHERE company LIKE '%%تجربةحفظ%%'")
        c.execute("DELETE FROM staff_documents WHERE sender=%s", (owner,))
    assert 'شهادة ضريبة القيمة المضافة' in msg and 'العنوان الوطني' in msg and 'حفظت' in msg and 'الرقم: 300000' in msg
    assert 'محفوظ من قبل' in again
