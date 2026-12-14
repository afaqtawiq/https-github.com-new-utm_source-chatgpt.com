"""Owner, 14 Dec 2026: «عايز الوكيل يعيد تشغيل الحملة التسويقية علي كل شركات الشحن البري الاماراتية»."""
import asyncio
import datetime as dt

import pytest

from app import campaign_relaunch as cr

TAG = 'رحلةتجربةإعادة'
PHONES = {'old': '+971501110001', 'new': '+971501110002', 'stop': '+971501110003', 'hot': '+971501110004', 'dup': '+971501110001'}


@pytest.fixture
def seeded():
    try:
        from app.storage import db, utcnow
        from app import daily_prospects, customer_marketing, prospect_replies
        from app.carrier_directory import init_storage
        daily_prospects.init()
        customer_marketing.init() if hasattr(customer_marketing, 'init') else None
        prospect_replies.init() if hasattr(prospect_replies, 'init') else None
        init_storage()
        cr.init()
    except Exception as exc:
        pytest.skip(f'database unavailable: {type(exc).__name__}: {exc}')
    now = utcnow()

    def clean():
        with db() as c:
            c.execute('DELETE FROM daily_prospects WHERE company_name LIKE %s', ('%' + TAG + '%',))
            c.execute('DELETE FROM carrier_companies WHERE company_name LIKE %s', ('%' + TAG + '%',))
            c.execute("DELETE FROM marketing_suppressions WHERE recipient=%s", (PHONES['stop'],))
            c.execute("DELETE FROM campaign_relaunch_sends WHERE company_name LIKE %s", ('%' + TAG + '%',))
    clean()
    with db() as c:
        def prospect(key, name, phone, status):
            c.execute('''INSERT INTO daily_prospects(source_key,company_name,phone,email,city,activity,website,score,segment,reason,
                message,message_source,status,batch_date,created_at,updated_at) VALUES(%s,%s,%s,'','دبي','','',50,'uae_carrier','',
                'x','template',%s,%s,%s,%s)''', ('test:' + key, name, phone, status, now.date(), now, now))
        prospect('r1', f'{TAG} قديمة', PHONES['old'], 'contacted')
        prospect('r2', f'{TAG} مهتمة', PHONES['hot'], 'interested')
        c.execute('''INSERT INTO carrier_companies(company_name,normalized_name,country,phone,created_at,updated_at)
            VALUES(%s,%s,'AE',%s,%s,%s)''', (f'{TAG} جديدة', TAG + '1', PHONES['new'], now, now))
        c.execute('''INSERT INTO carrier_companies(company_name,normalized_name,country,phone,created_at,updated_at)
            VALUES(%s,%s,'AE',%s,%s,%s)''', (f'{TAG} أوقفت', TAG + '2', PHONES['stop'], now, now))
        c.execute('''INSERT INTO carrier_companies(company_name,normalized_name,country,phone,created_at,updated_at)
            VALUES(%s,%s,'AE',%s,%s,%s)''', (f'{TAG} مكررة', TAG + '3', PHONES['dup'], now, now))
        c.execute("INSERT INTO marketing_suppressions(channel,recipient,created_at) VALUES('whatsapp',%s,%s) ON CONFLICT DO NOTHING",
                  (PHONES['stop'], now))
    yield
    clean()


def test_audience_is_every_uae_company_once_without_opt_outs(seeded):
    mine = {p['company_name']: p for p in cr.audience('uae') if TAG in p['company_name']}
    assert set(mine) == {f'{TAG} قديمة', f'{TAG} جديدة'}, mine  # stop, interested and the duplicate number are out
    assert mine[f'{TAG} قديمة']['before'] is True and mine[f'{TAG} جديدة']['before'] is False


def test_run_sends_follow_up_to_old_and_intro_to_new_once(seeded, monkeypatch):
    from app import prospect_autopilot as ap, prospect_followups as pf, zernio_whatsapp as wa
    sent = []

    async def ok():
        return 'APPROVED'

    async def send(phone, text, template_prefix=''):
        sent.append((phone, text))
    monkeypatch.setenv('AUTO_OUTREACH', '1')
    monkeypatch.setenv('ENABLE_EXTERNAL_ACTIONS', '1')
    monkeypatch.setattr(ap, 'ensure_template', ok)
    monkeypatch.setattr(pf, 'ensure_template', ok)
    monkeypatch.setattr(ap, 'sendable', lambda approved, options: options[0])
    monkeypatch.setattr(wa, 'send', send)
    monkeypatch.setattr(cr, 'audience', lambda seg, _real=cr.audience: [p for p in _real(seg) if TAG in p['company_name']])
    now = dt.datetime(2026, 12, 15, 8, 0, tzinfo=dt.timezone.utc)  # Tuesday 11:00 Riyadh
    asyncio.run(cr.run(now))
    asyncio.run(cr.run(now))
    by = {p: t for p, t in sent}
    assert len(sent) == 2, sent
    assert 'نتابع معكم رسالتنا السابقة' in by[PHONES['old']] and 'سجلنا التجاري' in by[PHONES['old']]
    assert 'آفاق طويق' in by[PHONES['new']] and 'ريال' not in by[PHONES['new']] + by[PHONES['old']]
    assert 'أُرسل: واتساب' in cr.report('uae_r3')


def test_no_sending_on_friday_or_at_night(seeded, monkeypatch):
    assert not cr.in_hours(dt.datetime(2026, 12, 18, 8, 0, tzinfo=dt.timezone.utc))  # Friday
    assert not cr.in_hours(dt.datetime(2026, 12, 15, 18, 0, tzinfo=dt.timezone.utc))  # 21:00 Riyadh
