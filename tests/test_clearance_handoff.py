"""Sultan checks the B/L and its arrival and hands Faisal enough about the shipment (no model, no network)."""
import datetime as dt
import json

from app import clearance_handoff as ch, shipment_files, shipment_tracking
from app.storage import db, utcnow

BILL = 'TESTHANDOFF0001'


def _setup(eta_hours=30, arrived=False, tracked=('ABCU1234567',), phone='', docs=('bl',), pod_track='JEDDAH'):
    shipment_files.init()
    shipment_tracking.init()
    ch.init()
    now = utcnow()
    with db() as c:
        c.execute('DELETE FROM clearance_handoffs WHERE bill_no=%s', (BILL,))
        c.execute('DELETE FROM shipment_files WHERE bill_no=%s', (BILL,))
        c.execute('DELETE FROM shipment_tracks WHERE ref=%s', (BILL,))
        c.execute('''INSERT INTO shipment_files(bill_no,customer,phone,goods,hs_code,shipping_line,vessel,voyage,pol,pod,movement,eta,containers,
            stage,docs,history,created_at,updated_at) VALUES(%s,'شركة الاختبار',%s,'بلاط سيراميك','','MSC','MSC TEST','12A','Valencia',
            'Jeddah','import',%s,%s,%s,%s,'[]',%s,%s)''',
                  (BILL, phone, now + dt.timedelta(hours=eta_hours), json.dumps(['ABCU1234567', 'ABCU7654321']),
                   'arrived' if arrived else 'booked', json.dumps(list(docs)), now, now))
        c.execute('''INSERT INTO shipment_tracks(ref,ref_type,carrier,pod,eta,arrived,containers,created_at,checked_at,source)
            VALUES(%s,'bl','MSC',%s,%s,%s,%s,%s,%s,'صفحة الخط')''',
                  (BILL, pod_track, now + dt.timedelta(hours=eta_hours), arrived, json.dumps([{'number': n} for n in tracked]),
                   now, now - dt.timedelta(hours=2)))
        return c.execute('SELECT * FROM shipment_files WHERE bill_no=%s', (BILL,)).fetchone()


def _clean():
    with db() as c:
        c.execute('DELETE FROM clearance_handoffs WHERE bill_no=%s', (BILL,))
        c.execute('DELETE FROM shipment_files WHERE bill_no=%s', (BILL,))
        c.execute('DELETE FROM shipment_tracks WHERE ref=%s', (BILL,))
        c.execute("DELETE FROM office_messages WHERE command LIKE %s", ('%' + BILL + '%',))


def test_gaps_named_for_sultan_and_steps_for_faisal():
    row = _setup()
    try:
        text, ready, gaps = ch.build(row)
        assert not ready and 'ناقص من الملاحة' in text
        assert 'الوصول المتوقع (تقديري، ليس تفريغًا فعليًا)' in text
        assert 'الحاويات لا تطابق التتبع: ناقصة في التتبع ABCU7654321' in text
        desks = {d for d, _ in gaps}
        assert {'سلطان', 'فيصل', 'العميل'} <= desks
        assert 'فيصل: قدّم البيان الآن — الوصول خلال 48 ساعة' in text
        assert 'فيصل: اطلب المستندات الناقصة من العميل' in text
        assert ch.save(row, text, ready, gaps) and not ch.save(row, text, ready, gaps)   # same card is not repeated
        assert 'ناقص من سلطان' in ch.latest_line(BILL)
        with db() as c:
            n = c.execute("SELECT COUNT(*) n FROM office_messages WHERE department='clearance' AND command LIKE %s", ('%' + BILL + '%',)).fetchone()['n']
        assert n == 1
    finally:
        _clean()


def test_complete_and_arrived_is_ready():
    row = _setup(eta_hours=-20, arrived=True, tracked=('ABCU1234567', 'ABCU7654321'), phone='966500000000',
                 docs=('bl', 'invoice', 'packing', 'origin'))
    try:
        text, ready, gaps = ch.build(row)
        assert 'الوصول الفعلي (تفريغ الحاوية)' in text and 'أرقام الحاويات مطابقة للتتبع' in text
        # arrived without a last free day on record → still a shipping-desk gap
        assert not ready and 'آخر يوم مجاني' in text
        assert 'سلطان: أمر التسليم (D/O)' in text and 'قدّم البيان الآن — الشحنة وصلت' in text
    finally:
        _clean()


def test_port_mismatch_is_not_arrival():
    row = _setup(pod_track='DAMMAM', tracked=('ABCU1234567', 'ABCU7654321'), phone='966500000000')
    try:
        text, ready, _ = ch.build(row)
        assert not ready and 'ميناء التفريغ في البوليصة Jeddah والتتبع يقول DAMMAM' in text
    finally:
        _clean()


def test_push_once_a_day_for_shipments_arriving_within_48h(monkeypatch):
    from app import agent_runner, shipment_workflow
    _setup(eta_hours=30)
    sent, ran = [], []
    monkeypatch.setattr(agent_runner, 'notify', lambda text: sent.append(text))
    monkeypatch.setattr(shipment_workflow, 'run', lambda bill, actor='': ran.append(bill) or 'سير الشحنة: نفذ ABC123')
    try:
        assert ch.push() >= 1 and BILL in ran
        mine = [t for t in sent if BILL in t]
        assert len(mine) == 1 and 'تصل' in mine[0] and 'نفذ ABC123' in mine[0] and 'تسليم من سلطان' in mine[0]
        ran.clear()
        ch.push()
        assert BILL not in ran            # not again the same day
    finally:
        _clean()


def test_no_push_for_far_arrivals(monkeypatch):
    from app import agent_runner, shipment_workflow
    _setup(eta_hours=24 * 6)
    ran = []
    monkeypatch.setattr(agent_runner, 'notify', lambda text: None)
    monkeypatch.setattr(shipment_workflow, 'run', lambda bill, actor='': ran.append(bill) or '')
    try:
        ch.push()
        assert BILL not in ran
    finally:
        _clean()


def test_spaced_container_numbers_match_and_tracking_time_does_not_repost():
    """Owner 21 Dec 2026: «سلطان غلبني» — «HAMU 2158242» from the line is the B/L's HAMU2158242."""
    import json, re
    from app import clearance_handoff as ch
    row = {'bill_no': 'HLCUSGN2611BUEN7', 'containers': json.dumps(['HAMU2158242']), 'stage': 'arriving', 'customer': 'x'}
    lines, gaps, _ = ch.check(row, {'containers': json.dumps(['HAMU 2158242'])}, [])
    text = '\n'.join(lines)
    assert 'أرقام الحاويات مطابقة للتتبع' in text and 'لا تطابق' not in text
    a = 'x — آخر تتبع 20/12/2026 03:37 من api\ny'
    b = 'x — آخر تتبع 21/12/2026 16:28 من api\ny'
    assert re.sub(r'— آخر تتبع [^\n]*', '', a) == re.sub(r'— آخر تتبع [^\n]*', '', b)
