"""Every WhatsApp request goes to the virtual office: private customer chats (office_inbox) and groups (group_dispatch)."""
import datetime as dt
import uuid
from unittest.mock import patch

from app import office_inbox as oi
from app.storage import db, utcnow


import pytest


@pytest.fixture(autouse=True)
def _no_manager_review(monkeypatch):
    monkeypatch.setenv('OFFICE_MANAGER_REVIEW', '0')  # هند's review is covered in test_office_manager


def _conv():
    return 'conv-' + uuid.uuid4().hex[:8]


def test_customer_requests_are_kept_small_talk_is_not():
    cid = _conv()
    assert oi.keep('acc', cid, 'm-' + cid + '1', '966500000123', 'محمد', 'كم سعر نقل حاوية 40 من جدة للرياض؟', 0)
    assert not oi.keep('acc', cid, 'm-' + cid + '2', '966500000123', 'محمد', 'شكرا', 0)
    assert oi.keep('acc', cid, 'm-' + cid + '3', '966500000123', 'محمد', '', 2)          # documents
    assert not oi.keep('acc', cid, 'm-' + cid + '1', '966500000123', 'محمد', 'كم سعر نقل؟', 0)  # same message twice


def test_burst_waits_for_quiet_then_goes_to_the_department_owner_only_for_codes():
    cid = _conv()
    old = utcnow() - dt.timedelta(minutes=10)
    oi.keep('acc', cid, 'a-' + cid, '966500000321', 'شركة الندى', 'ابغى سعر نقل سطحة من الدمام للرياض', 0, at=old)
    oi.keep('acc', cid, 'b-' + cid, '966500000321', 'شركة الندى', 'الحمولة 25 طن ضروري', 0, at=old + dt.timedelta(minutes=1))
    bursts = [b for b in oi.pending() if b[0]['conversation_id'] == cid]
    assert len(bursts) == 1 and len(bursts[0]) == 2
    calls, sent = [], []

    def ask(key, request, author, **kw):
        calls.append((key, request))
        return 'طلبت أسعار من 5 سائقين. للإرسال للعميل اكتب: نفذ A1B2C3'

    async def deliver(text):
        sent.append(text)
    with patch('app.virtual_office.ask', side_effect=ask), patch('app.virtual_office.owner_chat', return_value=None), \
            patch('app.owner_briefing.deliver', side_effect=deliver), patch.object(oi, 'pending', return_value=bursts):
        assert oi.run_round() == 1
    assert calls[0][0] == 'transport' and 'الدمام للرياض' in calls[0][1] and 'نفذ' in calls[0][1]
    assert len(sent) == 1 and 'خالد' in sent[0] and 'نفذ A1B2C3' in sent[0]
    with db() as c:
        rows = c.execute('SELECT dept, dispatched_at FROM office_inbox WHERE conversation_id=%s', (cid,)).fetchall()
    assert all(r['dept'] == 'transport' and r['dispatched_at'] for r in rows)
    assert not [b for b in oi.pending() if b[0]['conversation_id'] == cid]   # never twice
    # Owner 23 Dec 2026: هند comes back with every result, code or not.
    cid2 = _conv()
    oi.keep('acc', cid2, 'c-' + cid2, '966500000999', '', 'وين وصلت الحاوية MSCU1234565؟', 0, at=old)
    b2 = [b for b in oi.pending() if b[0]['conversation_id'] == cid2]
    with patch('app.virtual_office.ask', return_value='الحاوية في الطريق، الوصول المتوقع 2 ديسمبر.'), \
            patch('app.virtual_office.owner_chat', return_value=None), patch('app.owner_briefing.deliver', side_effect=deliver), \
            patch.object(oi, 'pending', return_value=b2):
        oi.run_round()
    assert len(sent) == 2 and 'هند' in sent[1]


def test_recent_message_waits_and_cap_stops():
    cid = _conv()
    oi.keep('acc', cid, 'd-' + cid, '966500000777', '', 'ممكن عرض سعر تخليص؟', 0)   # just now → not yet
    assert not [b for b in oi.pending() if b[0]['conversation_id'] == cid]
    with patch.dict('os.environ', {'OFFICE_INBOX_DAILY_CAP': '0'}), patch('app.virtual_office.ask') as ask, \
            patch.object(oi, 'pending', return_value=[[{'conversation_id': 'x'}]]):
        assert oi.run_round() == 0 and not ask.called


def test_groups_dispatch_answered_requests_too():
    from app import group_dispatch, group_watch
    group_watch.init()
    group_dispatch.init()
    cid = 'grp-' + uuid.uuid4().hex[:8]
    at = utcnow() - dt.timedelta(minutes=10)
    group_watch.store('acc', cid, 'قروب ميناء جدة', 'g1-' + cid, 'incoming', '966511111111', 'عميل', 'ممكن بيان لهالشحنة؟', 1, at)
    with db() as c:
        c.execute('UPDATE whatsapp_group_messages SET answered_at=%s WHERE conversation_id=%s', (at + dt.timedelta(minutes=1), cid))
    bursts = [b for b in group_dispatch.pending() if b[0]['conversation_id'] == cid]
    assert len(bursts) == 1 and bursts[0][0]['answered_at'] is not None
    sent = []

    async def deliver(text):
        sent.append(text)
    with patch('app.virtual_office.ask', return_value='جهزت البيان.') as ask, patch('app.virtual_office.owner_chat', return_value=None), \
            patch.object(group_dispatch, '_read_pdfs', return_value=[]), patch('app.owner_briefing.deliver', side_effect=deliver), \
            patch.object(group_dispatch, 'pending', return_value=bursts):
        assert group_dispatch.run_round() == 1
    assert ask.call_args[0][0] == 'clearance' and 'رد عليه أحد من الفريق' in ask.call_args[0][1]
    assert len(sent) == 1 and 'هند' in sent[0] and 'فيصل' in sent[0]   # owner 23 Dec 2026: هند reports every result


def test_not_office_work_is_ignored(monkeypatch):
    """Owner (16 Dec 2026): a document that is not office work gets no department run and no owner update."""
    from app import group_dispatch, office_inbox as oi
    monkeypatch.setattr(group_dispatch, 'classify', lambda text, docs, names=(): 'none')
    called = []
    from app import virtual_office
    monkeypatch.setattr(virtual_office, 'ask', lambda *a, **k: called.append(1) or 'x')
    oi.init()
    with oi.db() as c:
        c.execute('DELETE FROM office_inbox')
    oi.keep('acc', 'conv-ignored', 'mid-ignored-1', '966500000001', 'زبون', 'صورة عيد ميلاد', 1)
    burst = oi.pending(oi.utcnow() + __import__('datetime').timedelta(minutes=10))
    assert burst
    note, needs = oi.dispatch(burst[0])
    assert note == '' and needs is False and not called
    with oi.db() as c:
        assert c.execute("SELECT dept FROM office_inbox WHERE message_id='mid-ignored-1'").fetchone()['dept'] == 'none'


def test_classify_falls_back_to_keywords_without_key(monkeypatch):
    from app import group_dispatch
    monkeypatch.delenv('ANTHROPIC_API_KEY', raising=False)
    assert group_dispatch.classify('ارسلت البيان الجمركي', []) == 'clearance'


def test_team_shipment_documents_go_to_sultan_then_faisal():
    # owner 16 Dec 2026: «سلطان ليش ما استلم المستندات لطلب فاتورة الوكيل»
    cid = 'staffdoc:9665' + uuid.uuid4().hex[:6]
    old = utcnow() - dt.timedelta(minutes=10)
    for i in range(3):
        assert oi.keep('', cid, f'sd:{cid}{i}', '966530130435', 'فريق آفاق طويق', 'مستند من فريق آفاق طويق', 1, at=old,
                       media_ids=[f'sd:{i}'])
    burst = [b for b in oi.pending() if b[0]['conversation_id'] == cid][0]
    calls = []

    def ask(key, request, author, **kw):
        calls.append((key, request, kw.get('channel')))
        return 'تم'
    docs = [{'bill_of_lading': 'MEDUAMI18812', 'vessel': 'MSC ULSAN III'}, {'invoice_no': '7'}]
    with patch('app.group_dispatch._read_pdfs', return_value=docs), patch('app.group_dispatch.classify', return_value='clearance'), \
            patch('app.virtual_office.ask', side_effect=ask), patch('app.virtual_office.owner_chat', return_value=None):
        note, needs = oi.dispatch(burst)
    assert [c[0] for c in calls] == ['containers', 'clearance']
    assert 'فاتورة الوكيل' in calls[0][1] and 'team_documents' in calls[1][1]
    assert calls[0][2] == 'واتساب الفريق' and needs and 'سلطان' in note or 'فيصل' in note


def test_staff_document_from_whatsapp_reaches_office_but_office_upload_does_not():
    from app import staff_documents
    with patch.object(oi, 'keep', return_value=True) as keep:
        assert staff_documents.to_office(77, '966530130435', 'x.pdf')
        assert keep.call_args.kwargs['media_ids'] == ['sd:77'] and keep.call_args.args[1] == 'staffdoc:966530130435'
        assert not staff_documents.to_office(78, 'office:clearance', 'y.pdf')
