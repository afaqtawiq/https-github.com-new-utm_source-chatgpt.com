"""King Abdullah shipment: found by the port in Arabic, «آفاق طويق» misread is us, هند's daily review (owner, 27-29 Nov 2026)."""
import datetime as dt
import uuid

from app import office_scorecard, shipment_files, virtual_office
from app.storage import db, utcnow


def test_file_found_by_port_in_arabic_and_broker_misread_is_us():
    shipment_files.init()
    bill = 'MEDU' + uuid.uuid4().hex[:8].upper()
    now = utcnow()
    with db() as c:
        c.execute('''INSERT INTO shipment_files(bill_no,customer,pod,stage,declaration_no,history,created_at,updated_at)
            VALUES(%s,'SALAT ALRAHAIB ESTABLISHMENT FOR TRADING','KING ABDULLAH PORT, SAUDI ARABIA','inspection','70464','[]',%s,%s)''',
                  (bill, now, now))
    try:
        for q in ('ميناء الملك عبدالله', 'شحنة ميناء الملك عبد الله', 'الملك عبدالله SALAT', 'King Abdullah'):
            assert bill in [r['bill_no'] for r in shipment_files.find(q)], q
        assert bill not in [r['bill_no'] for r in shipment_files.find('ميناء جدة')]
    finally:
        with db() as c:
            c.execute('DELETE FROM shipment_files WHERE bill_no=%s', (bill,))
    assert shipment_files.broker_name('مؤسسة فاطو الطريق').startswith('آفاق طويق (نحن)')
    assert shipment_files.broker_name('مؤسسة آفاق طويق للتخليص الجمركي والنقل') == 'آفاق طويق (نحن)'
    assert shipment_files.broker_name('مؤسسة عبدالله الحويط') == 'مؤسسة عبدالله الحويط'
    assert shipment_files.broker_name('مؤسسة سلة الرحائب للتجارة') == 'مؤسسة سلة الرحائب للتجارة'


def test_hind_daily_review_lists_corrections_failures_and_codes():
    virtual_office.init()
    day = (utcnow() + dt.timedelta(days=500)).astimezone(office_scorecard.RIYADH).date()
    at = dt.datetime.combine(day, dt.time(12), office_scorecard.RIYADH)
    rows = [('clearance', 'واتساب', 'البولصتين ديل ما مرو عليك من قبل', 'تصحيح: الشحنة موجودة.'),
            ('clearance', 'واتساب عميل', 'ايش المطلوب لاصدار سابر', 'لم أتمكن من التحقق من نتيجة سابر الرسمية الآن'),
            ('transport', 'قروب', 'سعر نقل', 'للإرسال اكتب: نفذ ABC123'),
            ('containers', 'المنصة', 'وين الحاوية', 'الوصول المتوقع 2 ديسمبر.')]
    with db() as c:
        for key, ch, cmd, reply in rows:
            c.execute('''INSERT INTO office_messages(department,channel,author,command,reply,created_at) VALUES(%s,%s,'t',%s,%s,%s)''',
                      (key, ch, cmd, reply, at))
    try:
        text, work = office_scorecard.daily_review(day)
        assert work and '4 طلب' in text and 'صحّحتهم أنت (1)' in text and 'ما مرو عليك' in text
        assert 'ما قدروا يخلّصونه (1)' in text and 'لم أتمكن' in text and 'تنتظر موافقتك بـ«نفذ»: 1 (خالد)' in text
        assert text.endswith('— هند (الإدارة)')
        assert office_scorecard.daily_review(day + dt.timedelta(days=1)) == ('', False)
    finally:
        with db() as c:
            c.execute('DELETE FROM office_messages WHERE created_at=%s', (at,))
