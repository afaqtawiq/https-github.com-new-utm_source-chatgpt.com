"""طلب هند #27: صفحة كابتشا Hapag-Lloyd (المهمة #10213) لا تُحفظ كنتيجة ولا تتكرر مهام جهاز العمل الفاشلة."""
import asyncio
import datetime as dt

from app import carrier_tracking_api as cta, shipment_tracking as st
from app.storage import db, utcnow

CAPTCHA = ('Hapag-Lloyd\nPlease verify you are a human\nPress & Hold\nAccess to this page has been denied because we '
           'believe you are using automation tools to browse the website.')  # ~775 bytes like task #10213


def test_captcha_page_is_detected_but_real_results_are_not():
    assert st.blocked_page(CAPTCHA, 'HLCUSGN2611BUEN7')
    assert st.blocked_page('Just a moment... Checking your browser', '')
    results = ('HLCUSGN2611BUEN7 HAMU 2158242 Vessel arrival JEDDAH 2027-01-04 ' * 80) + ' recaptcha widget'
    assert not st.blocked_page(results, 'HLCUSGN2611BUEN7')
    assert not st.blocked_page('| Vessel arrival | JEDDAH | 2026-12-02 |', 'X')


def clear():
    with db() as c:
        st._blocks_init(c)
        c.execute('DELETE FROM tracking_page_blocks')


def test_block_stops_new_device_reads_for_the_line(monkeypatch):
    clear()
    from app import agent_runner
    monkeypatch.setattr(agent_runner, 'create_task', lambda *a, **k: (_ for _ in ()).throw(AssertionError('no device task')))
    monkeypatch.setattr(cta, 'configured', lambda: set())
    st.note_block('HLCU', 'HLCUSGN2611BUEN7')
    assert st.blocked_until('HLCU') > utcnow() and st.blocked_until('MSCU') is None
    text = st.runner_track('HLCUSGN2611BUEN7', 'bl', 'Hapag-Lloyd', 'سلطان', None)
    assert 'كابتشا' in text and '/settings/tracking' in text and 'Firecrawl' in text
    with db() as c:
        c.execute('UPDATE tracking_page_blocks SET until=%s', (utcnow() - dt.timedelta(minutes=1),))
    assert st.blocked_until('HLCU') is None
    clear()


def test_official_api_is_tried_by_container_when_the_bl_has_no_answer(monkeypatch):
    calls = []

    async def api(code, ref, kind, bl_pod=''):
        calls.append((ref, kind))
        if kind == 'bl':
            raise ValueError('Hapag-Lloyd: الرقم غير موجود عند الخط')
        return {'found': True, 'eta': '2027-01-04', 'vessel': 'BERLIN EXPRESS', 'carrier': 'Hapag-Lloyd'}

    async def boom(url):
        raise AssertionError('page reader must not run')
    monkeypatch.setattr(cta, 'lookup', api)
    monkeypatch.setattr(cta, 'read_page', boom)
    fields, source = asyncio.run(st.api_fields('HLCUSGN2611BUEN7', 'bl', 'Hapag-Lloyd', {'containers': ['HAMU2158242']}))
    assert calls == [('HLCUSGN2611BUEN7', 'bl'), ('HAMU2158242', 'container')]
    assert fields['eta'] == '2027-01-04' and source == 'الربط الرسمي مع Hapag-Lloyd'


def test_firecrawl_captcha_skips_the_paid_extraction(monkeypatch):
    async def none(*a):
        return None

    async def page(url):
        return CAPTCHA

    async def extract(*a):
        raise AssertionError('no extraction of a captcha page')
    monkeypatch.setattr(cta, 'lookup', none)
    monkeypatch.setattr(cta, 'read_page', page)
    monkeypatch.setattr(st, 'extract_page', extract)
    fields, why = asyncio.run(st.api_fields('HAMU2158242', 'container', 'Hapag-Lloyd'))
    assert fields is None and 'كابتشا' in why
