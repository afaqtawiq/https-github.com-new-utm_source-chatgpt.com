"""Real transaction + office approval integration; use isolated CI PostgreSQL only."""
import re
import uuid
import hashlib
import os
import pytest


def test_deleted_only_after_explicit_owner_approval(monkeypatch):
    url = os.getenv('OFFICE_ARCHIVE_TEST_URL')
    if not url:
        pytest.skip('isolated OFFICE_ARCHIVE_TEST_URL required')
    monkeypatch.setenv('DATABASE_URL', url)
    monkeypatch.setenv('NOURA_ACCOUNTS_ENABLED', '0')
    from app.storage import db, init_db
    init_db('archive-delete-test@example.invalid', 'isolated-test-password')
    from app import command_agent as ca, client_documents as cd, virtual_office as vo, mgmt_group
    from app.team import ROLE
    cd.init()
    company = 'شركة اختبار حذف ' + uuid.uuid4().hex
    ck = cd.key_of(company)
    with db() as c:
        from app.whatsapp_admin import ensure_admin
        ensure_admin(c)
        ids = []
        for n in range(3):
            data = f'%PDF-1.4 isolated archive {n}'.encode()
            ids.append(c.execute("""INSERT INTO client_documents(company,company_key,doc_type,title,filename,mime,data,sha256,created_at)
                VALUES(%s,%s,'vat_certificate','شهادة ضريبة',%s,'application/pdf',%s,%s,NOW()) RETURNING id""",
                (company, ck, f'version-{n}.pdf', data, hashlib.sha256(data).hexdigest())).fetchone()['id'])
    monkeypatch.setattr(vo, 'snapshot_text', lambda key: '')
    assert all('archive_delete' in vo.scope(k)['tools'] for k in vo.DEPARTMENTS if k != 'agriculture')
    assert vo.scope('agriculture')['tools'] == set()  # Agriculture edits its own prices only.
    assert vo.route('سلمى احذفي الملف') == ('archive', 'احذفي الملف')
    role = ROLE.set({'name': 'مدير الاختبار', 'manager': True})
    office = ca.OFFICE.set(dict(vo.scope('archive'), channel='المنصة'))
    chat = ca.CHAT.set(ca.OFFICE_CHAT)
    group = mgmt_group.IN_GROUP.set(False)
    code = None
    try:
        with db() as c:
            listing = ca.tool_archive_delete(c, {'action': 'versions', 'company': company})
            assert all(f'رقم {i}' in listing for i in ids)
            result = ca.tool_archive_delete(c, {'action': 'prepare', 'doc_ids': ids[:2]})
            code = re.search(r'نفذ ([0-9A-F]{6})', result).group(1)
            assert c.execute('SELECT COUNT(*) n FROM client_documents WHERE company_key=%s', (ck,)).fetchone()['n'] == 3
        with db() as c:
            out = vo.confirm(c, code, ca.OFFICE_CHAT)
            assert 'تم حذف 2' in out, out
            assert 'غير صحيح' in vo.confirm(c, code, ca.OFFICE_CHAT)
            rows = c.execute('SELECT id FROM client_documents WHERE company_key=%s', (ck,)).fetchall()
            assert [r['id'] for r in rows] == ids[2:]
            assert c.execute("SELECT COUNT(*) n FROM activity WHERE action='office_archive_delete' AND entity_id=ANY(%s)", (ids,)).fetchone()['n'] == 2
        for channel, manager in [('واتساب عميل', True), ('زميل', True), ('المنصة', False)]:
            t = ca.OFFICE.set(dict(vo.scope('archive'), channel=channel))
            r = ROLE.set({'name': 'test', 'manager': manager})
            try:
                with db() as c:
                    refusal = ca.tool_archive_delete(c, {'action': 'prepare', 'doc_ids': [ids[-1]]})
                    assert 'لم يُحذف شيء' in refusal
                    assert 'نفذ' not in refusal
            finally:
                ROLE.reset(r)
                ca.OFFICE.reset(t)
    finally:
        mgmt_group.IN_GROUP.reset(group)
        ca.CHAT.reset(chat)
        ca.OFFICE.reset(office)
        ROLE.reset(role)
        with db() as c:
            if code:
                c.execute('DELETE FROM whatsapp_voice_pending WHERE token=%s', (code,))
            c.execute("DELETE FROM activity WHERE action='office_archive_delete' AND entity_id=ANY(%s)", (ids,))
            c.execute('DELETE FROM client_documents WHERE company_key=%s', (ck,))



def test_agriculture_price_versions_are_owner_scoped_and_reversible(monkeypatch):
    url = os.getenv('OFFICE_ARCHIVE_TEST_URL')
    if not url:
        pytest.skip('isolated OFFICE_ARCHIVE_TEST_URL required')
    monkeypatch.setenv('DATABASE_URL', url)
    from app.storage import db
    from app import virtual_office as office
    owner = 'office:' + uuid.uuid4().hex
    other = 'office:' + uuid.uuid4().hex

    def command(text, who=owner, **kwargs):
        return office.ask('agriculture', text, 'Test admin', owner=who, **kwargs)

    assert 'متاح للمدير' in command('اعرض أسعار الزراعة', manager=False)
    assert 'بدون' in command('طريقة تحديث أسعار الزراعة')
    added = command('سجل سعر: الفول السوداني | قرون جافة بقشرها | ١٬٧٥٠٬٠٠٠ | 2020-01-01 | عرض اختبار')
    first = int(re.search(r'#(\d+)', added).group(1))
    assert '1,750,000.00' in command('اعرض أسعار الزراعة')
    assert 'غير موجود' in command(f'احذف سعر: {first}', other)
    assert 'ما فيه' in command('اعرض أسعار الزراعة', other)
    assert 'محادثة مروان' in command(f'احذف سعر: {first}', meeting=True)
    assert 'محادثة مروان' in command(f'احذف سعر: {first}', attached=('fake.pdf', 'pdf'))
    updated = command(f'عدل سعر: {first} | 1850000 | 2020-01-02 | عرض جديد')
    second = int(re.search(r'#(\d+)', updated).group(1))
    assert first != second and 'غير موجود' in command(f'احذف سعر: {first}')
    assert '1,850,000.00' in command('اعرض أسعار الزراعة')
    assert '1,750,000.00' in command('سجل تغييرات الأسعار')
    removed = command(f'احذف سعر: {second}')
    third = int(re.search(r'#(\d+)', removed).group(1))
    assert 'ما فيه' in command('اعرض أسعار الزراعة')
    assert 'مستبعد' in command('سجل تغييرات الأسعار')
    assert 'حُفظ' in command(f'استرجع سعر: {third}')
    assert '1,850,000.00' in command('اعرض أسعار الزراعة')
    with db() as c:
        assert c.execute('SELECT COUNT(*) n FROM agriculture_price_versions WHERE owner=%s', (owner,)).fetchone()['n'] == 4
        c.execute('DELETE FROM agriculture_price_versions WHERE owner=%s', (owner,))



def test_agriculture_history_and_documents_are_private_to_owner(monkeypatch):
    url = os.getenv('OFFICE_ARCHIVE_TEST_URL')
    if not url:
        pytest.skip('isolated OFFICE_ARCHIVE_TEST_URL required')
    monkeypatch.setenv('DATABASE_URL', url)
    from unittest.mock import Mock
    from fastapi import HTTPException
    from app import virtual_office as office, staff_documents as docs
    from app.storage import db

    ids = [uuid.uuid4().hex, uuid.uuid4().hex]
    owners = ['office:' + i for i in ids]
    senders = ['office:agriculture:' + owner for owner in owners]
    names = ['PRIVATE_CROP_A_' + ids[0], 'PRIVATE_CROP_B_' + ids[1]]
    for owner, marker in zip(owners, names):
        office.log('agriculture', 'المنصة', owner, marker, marker)
    doc = docs.save(senders[0], 'farm-test.csv', 'text/csv', b'price,unit\n12,ton', preserve=True)
    try:
        assert docs.by_id(doc) is None
        assert docs.agriculture_by_id(doc, senders[1]) is None
        assert docs.agriculture_by_id(doc, senders[0])['filename'] == 'farm-test.csv'
        assert all(r['id'] != doc for r in docs.recent_all(limit=100))
        assert office.history('agriculture') == []
        assert [r['reply'] for r in office.history('agriculture', owner=owners[0])] == [names[0]]
        monkeypatch.setattr(office, 'snapshot', lambda key: [])
        monkeypatch.setattr(office, 'photo_version', lambda key: '')
        anonymous = Mock(side_effect=HTTPException(401, 'sign in'))
        monkeypatch.setattr(office, '_admin', anonymous)
        with pytest.raises(HTTPException) as err:
            office.office_history('agriculture', Mock())
        assert err.value.status_code == 401
        for i, j in [(0, 1), (1, 0)]:
            session = {'user_id': ids[i], 'name': 'Farm admin', 'csrf': 'dummy'}
            monkeypatch.setattr(office, '_admin', lambda request: session)
            got = office.office_history('agriculture', Mock())
            assert [m['reply'] for m in got['messages']] == [names[i]]
            assert [m['author'] for m in got['messages']] == ['Farm admin']
            dept = next(d for d in office._state(session)['departments'] if d['key'] == 'agriculture')
            assert dept['last']['reply'] == names[i]
            page = office.department_page('agriculture', Mock()).body.decode()
            assert names[i] in page and names[j] not in page
    finally:
        with db() as c:
            c.execute("DELETE FROM office_messages WHERE department='agriculture' AND author=ANY(%s)", (owners,))
            c.execute("DELETE FROM staff_documents WHERE id=%s AND sender=%s", (doc, senders[0]))
