"""Khaled's market watch: our approved price against market prices per lane (no model, no sends)."""
import datetime as dt

from app import market_watch as mw
from app.storage import db

SRC = 'مورد اختبار السوق'


def _clean():
    mw.init()
    with db() as c:
        c.execute('DELETE FROM market_prices WHERE source LIKE %s', (SRC + '%',))


def test_verdicts():
    assert mw.verdict(4800, 5000)[0] == '🔴' and 'خسارة 200' in mw.verdict(4800, 5000)[1]
    assert mw.verdict(4800, 4750)[0] == '🟠'
    assert mw.verdict(4800, 3000)[0] == '🟡'
    assert mw.verdict(4800, 4500)[0] == '🟢'
    assert mw.verdict(None, 4000)[0] == '🔵' and 'المقترح للعميل 4,600' in mw.verdict(None, 4000)[1]
    assert mw.verdict(4800, None)[0] == '⚪'


def test_record_and_report_against_our_price():
    _clean()
    try:
        today = dt.date.today().isoformat()
        assert mw.record('ميناء جدة الإسلامي', 'الرياض', '4,700', SRC, 'supplier', today).startswith('✅')
        assert mw.record('ميناء جدة الإسلامي', 'الرياض', 4700, SRC, 'supplier', today).startswith('↩️')   # same offer kept once
        assert mw.record('جدة', 'الرياض', 'abc', SRC).startswith('❌')
        assert mw.record('ميناء جدة الإسلامي', 'القصيم', 4900, SRC + ' 2', 'carrier', today).startswith('✅')
        text, stale = mw.report()
        riyadh = next(line for line in text.splitlines() if 'إلى الرياض: سعرنا 4,800' in line and 'جدة' in line)
        assert riyadh.startswith('🟢') and 'السوق 4,700' in riyadh and 'هامش 100' in riyadh
        qassim = next(line for line in text.splitlines() if 'إلى القصيم: سعرنا 4,500' in line)
        assert qassim.startswith('🔴') and 'خسارة 400' in qassim
        assert text.index(qassim) < text.index(riyadh)           # losses first
        assert 'تغيير أي سعر معتمد بقرارك فقط' in text
        assert not any(s['destination'] == 'الرياض' and 'جدة' in s['origin'] for s in stale)
    finally:
        _clean()
