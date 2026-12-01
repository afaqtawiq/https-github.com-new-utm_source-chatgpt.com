"""Google Maps lookup of FASAH prospects (no network): name match, phone normalised, held out of outreach, searched once."""
from app import lead_enrichment as le
from app.storage import db, utcnow

NAME = 'شركة اختبار الخرائط للتجارة شركة شخص واحد'


def test_enrich(monkeypatch):
    with db() as c:
        c.execute('DELETE FROM accounts WHERE name LIKE %s', ('شركة اختبار الخرائط%',))
        c.execute('''INSERT INTO accounts(name,country,status,notes,created_at,updated_at) VALUES(%s,'السعودية','lead',%s,%s,%s)''',
                  (NAME, 'عميل محتمل — مستورد ظهر في أذونات التسليم بفسح', utcnow(), utcnow()))
        c.execute('''INSERT INTO accounts(name,country,status,notes,created_at,updated_at) VALUES(%s,'السعودية','lead',%s,%s,%s)''',
                  ('شركة اختبار الخرائط الثانية', 'عميل محتمل — مستورد ظهر في أذونات التسليم بفسح', utcnow(), utcnow()))
    monkeypatch.setenv('GOOGLE_MAPS_API_KEY', 'x')
    monkeypatch.setattr(le, 'places', lambda q: [{'name': 'اختبار الخرائط للتجارة', 'address': 'جدة، حي الروضة', 'phone': '012 345 6789',
                                                  'website': 'https://x.sa', 'map': 'https://maps/x', 'source': 'خرائط Google'}]
                        if 'الثانية' not in q else [{'name': 'شركة مختلفة تمامًا', 'address': '', 'phone': '0500000000', 'website': '',
                                                     'map': '', 'source': 'خرائط Google'}])
    try:
        text = le.run(50)
        assert '+966123456789' in text
        with db() as c:
            a = c.execute('SELECT * FROM accounts WHERE name=%s', (NAME,)).fetchone()
            b = c.execute("SELECT * FROM accounts WHERE name='شركة اختبار الخرائط الثانية'").fetchone()
        assert a['phone'] == '966123456789' and a['status'] == le.HOLD and 'جدة، حي الروضة' in a['notes']
        assert not b['phone'] and 'لم يُعثر' in b['notes']          # a different company's number is never written
        assert not [r for r in le.pending(1000) if r['name'].startswith('شركة اختبار الخرائط')]   # searched once
        from app import daily_prospects
        assert le.HOLD in daily_prospects.BLOCKED
        assert '1 شركة' in le.release() or 'شركة برقم' in le.release()
    finally:
        with db() as c:
            c.execute('DELETE FROM accounts WHERE name LIKE %s', ('شركة اختبار الخرائط%',))
