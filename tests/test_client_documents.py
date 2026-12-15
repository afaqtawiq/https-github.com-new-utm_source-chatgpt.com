"""Owner, 15 Dec 2026: سلمى keeps the authorized companies' documents and gives a copy on request."""
import pytest


def test_save_list_find_and_link():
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
