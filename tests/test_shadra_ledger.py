"""مروان's accounts from the farm group: riyals by أمجد's daily rate, nothing guessed, nothing read twice."""
import datetime as dt
import json
import os
from decimal import Decimal

import pytest

os.environ.setdefault('DATABASE_URL', 'postgresql://unused@localhost/unused')

from app import shadra_ledger as sl  # noqa: E402
from app import shadrisi_exchange as sx  # noqa: E402

TITLE = 'شدرة الانتاج الزراعي والحيواني'
DAY = dt.date(2020, 3, 10)


@pytest.fixture
def db():
    try:
        from app.storage import db as connect
        sl._READY = sx._READY = False
        sl.init()
        sx.init()
    except Exception as exc:
        pytest.skip(f'database unavailable: {type(exc).__name__}')

    def clean():
        with connect() as c:
            c.execute('DELETE FROM shadra_ledger')
            c.execute('DELETE FROM shadra_ledger_reads')
            c.execute("DELETE FROM shadrisi_rate WHERE day < '2021-01-01'")
            c.execute("DELETE FROM whatsapp_group_messages WHERE group_name LIKE %s", ('%شدر%',))
    clean()
    yield connect
    clean()


def say(connect, text, day=DAY, group=TITLE, media=0):
    from app import group_watch
    mid = f'waweb:t-{os.urandom(6).hex()}'
    group_watch.store('waweb', 'waweb:' + group, group, mid, 'incoming', '', 'مزارع', text, media,
                      dt.datetime.combine(day, dt.time(12), sx.RIYADH))
    with connect() as c:
        return c.execute('SELECT id FROM whatsapp_group_messages WHERE message_id=%s', (mid,)).fetchone()['id']


def test_only_the_farm_group():
    assert sl.is_group(TITLE) and sl.is_group('شدره الإنتاج الزراعي والحيواني') and sl.GROUP in TITLE
    for other in ('تحاويل شدرة', 'حسابات الشدريسي', 'حسابات تحاويل الشدريسي', 'قروب المزرعة'):
        assert not sl.is_group(other)


def test_commands_are_literal():
    assert sl.parse('حسابات شدرة') == ('accounts', '') and sl.parse('حسابات شدرة ٢٠٢٦-١٢') == ('accounts', '2026-12')
    assert sl.parse('الغ قيد شدرة: ٥') == ('cancel', 5, True) and sl.parse('ارجع قيد شدرة: 5') == ('cancel', 5, False)
    assert sl.parse('لو سمحت الغ قيد شدرة: 5') is None and sl.parse('تقرير مجموعة شدرة') is None


def test_accounts_in_riyals(db):
    with db() as c:
        c.execute("INSERT INTO shadrisi_rate(day,rate) VALUES('2020-03-09',3000),('2020-03-10',3300),('2020-03-12',4000)")
    ids = [say(db, 'شراء سماد 330000 جنيه'), say(db, 'أجور عمال 330000 جنيه', dt.date(2020, 3, 11)), say(db, 'بعنا ذرة 500 ريال'),
           say(db, 'دفعنا 900 للسواق'), say(db, 'وقود 100 جنيه', dt.date(2020, 3, 1)), say(db, 'صباح الخير')]
    found = {ids[0]: [{'kind': 'expense', 'unit': 'الزراعة', 'item': 'سماد', 'amount': 330000, 'currency': 'SDG'}],
             ids[1]: [{'kind': 'expense', 'unit': 'خيال', 'item': 'أجور', 'amount': 330000, 'currency': 'SDG', 'due': True}],
             ids[2]: [{'kind': 'income', 'unit': 'الزراعة', 'item': 'ذرة', 'amount': 500, 'currency': 'SAR'}],
             ids[3]: [{'kind': 'expense', 'unit': 'عام', 'item': 'ترحيل', 'amount': 900, 'currency': ''}],
             ids[4]: [{'kind': 'expense', 'unit': 'عام', 'item': 'وقود', 'amount': 100, 'currency': 'SDG'}], ids[5]: []}
    calls = []

    def model(part):
        calls.append(len(part))
        return {m['id']: found[m['id']] for m in part}
    assert sl.sync(model=model) == (6, 5) and sl.sync(model=model) == (0, 0) and calls == [6]
    a = sl.accounts('2020-03')
    # 11 March has no rate of its own: the rate of the 10th, never the later one of the 12th
    assert a['total'] == {'expense': Decimal('200.00'), 'income': Decimal('500'), 'funding': 0} and a['due']['expense'] == 100
    assert a['stale'] == [dt.date(2020, 3, 11)] and a['units']['عام']['expense'] == 100
    reasons = ' '.join(why for _, why in a['review'])
    assert 'العملة غير مكتوبة' in reasons and 'لا يوجد سعر' in reasons and 'ممكن مكرر' in reasons and len(a['review']) == 3
    out = sl.text(a)
    assert 'الصافي 300' in out and '330,000 جنيه = 100 ريال' in out
    ref = next(e['id'] for e in a['rows'] if e['item'] == 'أجور')
    assert 'ألغيت' in sl.execute(('cancel', ref, True)) and sl.accounts('2020-03')['total']['expense'] == 100
    assert 'رجّعت' in sl.execute(('cancel', ref, False)) and sl.accounts('2020-03')['total']['expense'] == 200


def test_one_odd_message_does_not_hold_back_the_rest(db):
    good, bad = say(db, 'بعنا 5 ريال'), say(db, 'غريب')

    def model(part):
        return {m['id']: [{'kind': 'income', 'unit': 'عام', 'item': 'x', 'amount': 5, 'currency': 'SAR'}] for m in part if m['id'] != bad}
    assert sl.sync(model=model) == (1, 1)
    assert sl.sync(model=lambda part: None) == (0, 0)  # no key: nothing is marked as read
    assert sl.sync(model=lambda part: {m['id']: [] for m in part}) == (1, 0) and good


def test_farm_messages_never_enter_or_block_amjads_accounts(db):
    for i in range(3):
        say(db, f'رسالة مزرعة {i}')
    sale = say(db, 'بيع 5000 ريال', group='حسابات الشدريسي')
    seen = []

    def model(group, part):
        seen.extend(m['id'] for m in part)
        return {m['id']: [] for m in part}
    sx.sync(limit=2, model=model)
    assert seen == [sale]


def test_after_read_collects_text_pictures_and_voice(db, monkeypatch):
    from app import agent_runner, amjad_replies
    agent_runner.init()
    pictures = []
    monkeypatch.setattr(sx, 'read_picture', lambda b64, prompt='': pictures.append(prompt) or 'مبلغ 1000 جنيه')
    monkeypatch.setattr(amjad_replies, 'transcribe', lambda audio: 'صرفنا ألف جنيه')
    monkeypatch.setattr(sx, 'sync', lambda *a, **k: (0, 0))
    monkeypatch.setattr(sl, '_model', lambda part: {m['id']: [] for m in part})
    meta = '[12:00 م, 10/3/2020] مزارع: '
    messages = [{'id': 'false_1', 'meta': meta, 'text': 'حصاد 5 طن', 'media': 0},
                {'id': 'false_2', 'meta': '', 'text': '', 'media': 1, 'shot': 'eA=='},
                {'id': 'false_3', 'meta': '', 'text': '', 'media': 1, 'voice': 1}]

    def finish():
        with db() as c:
            c.execute("UPDATE runner_tasks SET status='done' WHERE created_by=%s", (sl.ACTOR,))
        tid = sl.request_read(force=True)
        with db() as c:
            c.execute("INSERT INTO runner_files(task_id,name,mime,size,sha256,verified,data,created_at) VALUES(%s,'wa_groups.txt','text/plain',1,'x',TRUE,%s,NOW())",
                      (tid, json.dumps([{'group': TITLE, 'messages': messages}], ensure_ascii=False).encode()))
        sx.after_read(tid)
        with db() as c:
            return [r['text'] for r in c.execute('SELECT text FROM whatsapp_group_messages WHERE group_name=%s ORDER BY id', (TITLE,)).fetchall()]
    first = finish()
    assert first == ['حصاد 5 طن', '[صورة]\nمبلغ 1000 جنيه', ''] and sl.accounts('2020-03')['unread'] == 1
    messages[2]['audio'] = 'eA=='  # the audio arrives on a later read
    assert finish()[2] == '[رسالة صوتية] صرفنا ألف جنيه' and pictures == [sl.PICTURE_PROMPT]
    with db() as c:
        assert c.execute('SELECT COUNT(*) AS n FROM shadra_ledger_reads').fetchone()['n'] == 3
        assert not c.execute("SELECT 1 FROM runner_tasks WHERE created_by=%s AND kind<>'wa_group_read'", (sl.ACTOR,)).fetchone()
        c.execute('DELETE FROM runner_tasks WHERE created_by=%s', (sl.ACTOR,))
