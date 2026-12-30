"""مروان in the farm group: asks مأمون, answers once, completes only what is missing, never counts his own words."""
import datetime as dt
import json

import pytest

from tests.test_shadra_ledger import TITLE, db, say  # noqa: F401
from app import shadra_ledger as sl
from app import shadra_talk as st
from app import shadrisi_exchange as sx


@pytest.fixture
def talk(db, monkeypatch):  # noqa: F811
    st._READY = False
    st.init()

    def clean():
        with db() as c:
            for t in ('shadra_talk_replies', 'shadra_talk_asks', 'shadra_talk_alerts'):
                c.execute(f'DELETE FROM {t}')
            c.execute('DELETE FROM runner_tasks WHERE created_by=%s', (sl.ACTOR,))
    clean()
    yield db
    clean()


def posts(connect):
    with connect() as c:
        return [json.loads(r['params_json']) for r in c.execute(
            "SELECT params_json FROM runner_tasks WHERE kind='wa_group_post' AND created_by=%s ORDER BY id", (sl.ACTOR,)).fetchall()]


def write(connect, mid, text, who='مأمون', minutes=1, direction='incoming'):
    from app import group_watch
    at = dt.datetime.now(sx.RIYADH) - dt.timedelta(minutes=minutes)
    group_watch.store('waweb', 'waweb:' + TITLE, TITLE, 'waweb:' + mid, direction, '', who, text, 0, at)
    return {'id': mid, 'text': text, 'meta': '', 'mine': int(direction != 'incoming')}


def test_introduces_once_then_asks_daily_and_reminds_only_without_an_answer(talk):
    day = dt.datetime(2031, 5, 4, 10, tzinfo=sx.RIYADH)
    assert st.ask_round(day) is None                       # the group was never read: nothing is posted
    say(talk, 'السلام عليكم', dt.date(2031, 5, 1))
    assert st.ask_round(day.replace(hour=7)) is None
    assert st.ask_round(day) and st.ask_round(day) is None
    assert 'المساعد الآلي' in posts(talk)[0]['text'] and posts(talk)[0]['group'] == TITLE
    assert st.ask_round(day.replace(hour=17)) and st.ask_round(day.replace(hour=18)) is None
    next_day = day + dt.timedelta(days=1)
    assert st.ask_round(next_day)
    say(talk, 'لا يوجد', next_day.date())                  # an answer at 12:00
    assert st.ask_round(next_day.replace(hour=17)) is None
    texts = [p['text'] for p in posts(talk)]
    assert texts[1] == st.SIGN + st.REMINDER and all(q in texts[0] and q in texts[2] for q in st.NEEDS.values())
    assert not any('سابق' in t or 'أمس' in t or 'بداية الشهر' in t for t in texts + [st.DAILY])  # nothing about the past


def test_feed_figures_in_riyals_and_only_the_missing_ones_are_asked(talk):
    with talk() as c:
        c.execute("INSERT INTO shadrisi_rate(day,rate) VALUES('2020-03-10',3000)")
    ref, day = say(talk, 'أرقام العلف'), dt.datetime(2031, 5, 4, 10, tzinfo=sx.RIYADH)
    feed = {'unit': sl.FEED, 'quantity_unit': 'طن', 'currency': 'SDG'}
    sl.sync(model=lambda part: {ref: [{**feed, 'kind': 'cost', 'item': 'علف تسمين', 'amount': 1500000},
                                      {**feed, 'kind': 'material', 'item': 'ذرة', 'amount': 1200000, 'quantity': 0.6}]})
    st.ask_round(day)
    st.ask_round(day + dt.timedelta(days=1))
    asked = posts(talk)[1]['text']
    assert st.NEEDS['price'] in asked and st.NEEDS['cost'] not in asked and st.NEEDS['material'] not in asked
    ref = say(talk, 'البيع 1650000')
    sl.sync(model=lambda part: {ref: [{**feed, 'kind': 'price', 'item': 'علف تسمين', 'amount': 1650000}]})
    a = sl.accounts()
    out = sl.text(a)
    assert '1,500,000 جنيه / طن = 500 ريال' in out and 'مجموع المواد المسجلة لطن العلف: 240 ريال' in out
    assert 'هامش الطن (علف تسمين): 50 ريال' in out and not any(a['total'].values())
    st.ask_round(day + dt.timedelta(days=2))
    assert posts(talk)[2]['text'] == st.SIGN + st.DAILY


def test_answers_new_messages_once_and_retries_after_a_failure(talk):
    msgs = [write(talk, 'false_old', 'قديمة', minutes=300), write(talk, 'true_x', 'منا', direction='outgoing'),
            write(talk, 'false_1', 'يا مروان وصلت؟'), write(talk, 'false_2', 'اشترينا سماد')]
    seen = []

    def broken(context):
        raise ValueError('x')
    assert st.handle(TITLE, msgs, model=broken) is None and not posts(talk)
    assert st.handle(TITLE, msgs, model=lambda ctx: seen.append(ctx) or {'reply': 'مروان: كم المبلغ؟'})
    new = seen[0].split('الرسائل الجديدة')[1]
    assert 'اشترينا سماد' in new and 'قديمة' not in new and 'منا' not in new
    assert st.handle(TITLE, msgs, model=broken) is None
    assert [p['text'] for p in posts(talk)] == [st.SIGN + 'كم المبلغ؟'] and posts(talk)[0]['purpose'] == 'shadra'
    assert st.handle('تحاويل شدرة', msgs, model=lambda ctx: {'reply': 'x'}) is None
    assert st.handle(TITLE, [write(talk, 'false_3', 'شكرا')], model=lambda ctx: {'reply': ''}) is None and len(posts(talk)) == 1


def test_completes_only_missing_fields_and_ignores_his_own_words(talk):
    ref = say(talk, 'دفعنا 900 للسواق')
    write(talk, 'true_9', st.SIGN + 'سجلت 900 للسواق، كم العملة؟', direction='outgoing')
    parts = []
    sl.sync(model=lambda part: parts.extend(m['id'] for m in part) or
            {m['id']: [{'kind': 'expense', 'unit': 'عام', 'item': 'ترحيل', 'amount': 900}] for m in part})
    assert parts == [ref] and 'العملة؟' in sl.open_text()
    with talk() as c:
        entry = c.execute('SELECT id FROM shadra_ledger').fetchone()['id']
    assert st.complete([{'id': entry, 'currency': 'SDG', 'amount': 5}, {'id': entry, 'currency': 'SAR'}, {'id': 'x'}]) == 1
    with talk() as c:
        row = c.execute('SELECT amount, currency FROM shadra_ledger').fetchone()
    assert (row['amount'], row['currency']) == (900, 'SDG') and sl.open_text() == ''


def test_a_failed_post_tells_only_the_owner_once_a_day(talk, monkeypatch):
    from app import owner_briefing
    notes = []

    async def deliver(text, urgent=False):
        notes.append(text)
    monkeypatch.setattr(owner_briefing, 'deliver', deliver)
    st.post_failed(1)
    st.post_failed(2)
    assert len(notes) == 1 and not posts(talk)


def test_switch_off(talk, monkeypatch):
    monkeypatch.setenv('SHADRA_TALK_ENABLED', '0')
    say(talk, 'مرحبا', dt.date(2031, 5, 1))
    assert st.ask_round(dt.datetime(2031, 5, 4, 10, tzinfo=sx.RIYADH)) is None and st.handle(TITLE, []) is None


def test_never_answers_or_counts_his_own_message_stored_as_incoming(talk):
    """30 Dec 2026: WhatsApp Web gave his introduction back without the «ours» mark, and he answered himself twice."""
    for i, text in enumerate((st.SIGN + st.INTRO, 'مروان: كم سعر الذرة؟', '\u200f🌱 مروان: شكرا')):
        msg = write(talk, f'ABC{i}', text, who='')
        assert st.handle(TITLE, [msg], model=lambda ctx: {'reply': 'x'}) is None
    assert not posts(talk) and sl.sync(model=lambda part: {m['id']: [] for m in part}) == (0, 0)
    assert not sl.own('يا مروان: التكلفة 5') and st.handle(TITLE, [write(talk, 'ABC9', 'يا مروان: التكلفة 5')], model=lambda ctx: {'reply': 'x'})
