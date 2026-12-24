import datetime as dt
import os
import pathlib
from decimal import Decimal

import pytest

os.environ.setdefault('DATABASE_URL', 'postgresql://unused@localhost/unused')

from app import shadrisi_exchange as sx  # noqa: E402


def test_groups_are_told_apart():
    assert sx.group_kind('حسابات الشدريسي') == 'sales'
    assert sx.group_kind('تحاويل شدرة') == 'transfers'
    assert sx.group_kind('حسابات تحاويل الشدريسي') == 'statement'
    assert sx.group_kind('قروب الياسمين') is None
    assert sx.group_kind('حساب تحويلات الشدريسى') == 'statement' and sx.group_kind('تحويل شدره') == 'transfers'


def test_numbers_and_profit():
    assert sx.num('١٬٢٥٠') == Decimal('1250') and sx.num('') is None and sx.num('abc') is None
    two_m = {'sell_rate': Decimal('3140'), 'buy_rate': Decimal('3100'), 'amount': Decimal('2000000'), 'currency': 'SDG'}
    assert sx.sar_amount(two_m) == Decimal('645.16') and sx.profit(two_m) == (Decimal('40'), Decimal('25806.45'))
    assert sx.profit({'sell_rate': Decimal('620'), 'buy_rate': Decimal('600'), 'amount': Decimal('1000'), 'currency': 'SAR'}) == (Decimal('20'), Decimal('20000.00'))
    assert sx.profit({'sell_rate': Decimal('620'), 'buy_rate': Decimal('600'), 'amount': None}) == (Decimal('20'), None)
    assert sx.profit({'sell_rate': None, 'buy_rate': Decimal('600'), 'amount': 1}) == (None, None)


STATEMENT = {'month': '2026-12', 'sold': Decimal('5000'), 'paid': Decimal('3000'), 'remaining': Decimal('2000'),
             'profit': Decimal('20000'), 'incomplete': 1, 'transfer_sdg': Decimal('600000'), 'transfer_sar': Decimal('1000'),
             'sales': [{'entry_date': dt.date(2026, 12, 13), 'party': 'عثمان', 'rate': Decimal('625'), 'amount': Decimal('5000'),
                        'currency': 'SAR', 'paid': Decimal('2000')}],
             'payments': [{'entry_date': dt.date(2026, 12, 13), 'party': 'عثمان', 'amount': Decimal('1000'), 'currency': 'SAR'}],
             'transfers': [{'entry_date': dt.date(2026, 12, 13), 'sender': 'أحمد', 'recipient': 'محمد', 'amount': Decimal('1000'),
                            'sell_rate': Decimal('620'), 'buy_rate': Decimal('600'), 'unit_profit': Decimal('20'), 'profit': Decimal('20000'),
                            'sdg': Decimal('600000'), 'sar': Decimal('1000'), 'currency': 'SAR'}]}


def test_statement_text():
    out = sx.text(STATEMENT)
    assert 'الباقي 2,000' in out and 'أحمد ← محمد' in out and 'ربح 20,000 جنيه' in out and '600,000 جنيه = 1,000 ريال' in out


def test_statement_pdf():
    pytest.importorskip('reportlab')
    if not pathlib.Path('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf').is_file():
        pytest.skip('Arabic PDF font is not installed')
    data = sx.pdf(STATEMENT)
    assert data.startswith(b'%PDF-') and b'%%EOF' in data[-1024:]


def test_sync_reads_each_message_once_and_builds_the_statement():
    try:
        from app.storage import db
        from app import group_watch
        group_watch.init()
    except Exception as exc:  # no local PostgreSQL
        pytest.skip(f'database unavailable: {type(exc).__name__}')
    sx._READY = False
    sx.init()
    now = dt.datetime.now(dt.timezone.utc)
    with db() as c:
        c.execute("DELETE FROM shadrisi_entries")
        c.execute("DELETE FROM whatsapp_group_messages WHERE message_id LIKE 'shadrisi-test-%%' OR message_id LIKE 'waweb:%%'")
        ids = []
        for i, (group, text) in enumerate((('حسابات الشدريسي', 'بيع 5000 ريال لعثمان بسعر 625 استلمنا 2000'),
                                           ('تحاويل شدرة', 'من أحمد إلى محمد 1000 ريال بيع 620 شراء 600'),
                                           ('حسابات الشدريسي', 'صباح الخير'),
                                           ('حسابات تحاويل الشدريسي', 'كشف'))):
            ids.append(c.execute('''INSERT INTO whatsapp_group_messages(account_id,conversation_id,group_name,message_id,direction,sender,
                sender_name,text,media,team,important,received_at,created_at) VALUES('a','c',%s,%s,'incoming','1','x',%s,0,false,false,%s,%s)
                RETURNING id''', (group, f'shadrisi-test-{now.timestamp()}-{i}', text, now, now)).fetchone()['id'])
    seen = []

    def model(group, messages):
        seen.append((group, [m['id'] for m in messages]))
        out = {}
        for m in messages:
            if 'بيع 5000' in m['text']:
                out[m['id']] = [{'kind': 'sale', 'party': 'عثمان', 'rate': '625', 'amount': '5000', 'currency': 'SAR', 'paid': '2000'}]
            elif 'أحمد' in m['text']:
                out[m['id']] = [{'kind': 'transfer', 'sender': 'أحمد', 'recipient': 'محمد', 'amount': '1000', 'currency': 'SAR', 'sell_rate': '620', 'buy_rate': '600'}]
            else:
                out[m['id']] = []  # an explicit empty list marks a message as read
        return out
    assert sx.sync(model=model) == (3, 2)
    assert sorted(g for g, _ in seen) == ['تحاويل شدرة', 'حسابات الشدريسي'] and ids[3] not in sum((x for _, x in seen), [])
    assert sx.sync(model=model) == (0, 0)          # nothing is read twice
    s = sx.statement()
    assert s['sold'] == 5000 and s['paid'] == 2000 and s['remaining'] == 3000 and s['profit'] == 20000


def test_profit_split_half_then_thirds():
    parts = dict(sx.split(Decimal('1000')))
    assert parts == {'محمد عبدالعزيز': Decimal('500.00'), 'أمل عبدالعزيز': Decimal('166.67'), 'فهد عبدالعزيز': Decimal('166.67'),
                     'آية محمد عوض': Decimal('166.66')}
    assert sum(v for _, v in sx.split(Decimal('20000'))) == Decimal('20000')
    assert 'محمد عبدالعزيز 10,000' in sx.text(STATEMENT)


def test_daily_posts_once_through_whatsapp_web(monkeypatch):
    try:
        from app.storage import db
        from app import group_watch
        group_watch.init()
    except Exception as exc:
        pytest.skip(f'database unavailable: {type(exc).__name__}')
    sx._READY = False
    sx.init()
    with db() as c:
        c.execute('DELETE FROM shadrisi_daily')
        c.execute("DELETE FROM shadrisi_entries")
        c.execute("""INSERT INTO shadrisi_entries(group_message_id,seq,kind,entry_date,sender,recipient,amount,currency,sell_rate,buy_rate)
            VALUES(-1,0,'transfer',%s,'أحمد','محمد',1000,'SAR',620,600)""", (dt.datetime.now(sx.RIYADH).date(),))
    posted = []
    monkeypatch.setattr(sx, 'sync', lambda **k: (0, 0))
    monkeypatch.setattr(sx, 'post_to_group', lambda s: posted.append(sx.text(s)) or (77, None))
    assert sx.daily() == '' and len(posted) == 1 and 'محمد عبدالعزيز 10,000' in posted[0]
    assert sx.daily() == '' and len(posted) == 1        # once per day


def test_manager_rates_go_on_the_latest_transfer(monkeypatch):
    try:
        from app.storage import db
        from app import group_watch
        group_watch.init()
    except Exception as exc:
        pytest.skip(f'database unavailable: {type(exc).__name__}')
    sx._READY = False
    sx.init()
    monkeypatch.setattr(sx, 'sync', lambda **k: (0, 0))
    with db() as c:
        c.execute('DELETE FROM shadrisi_entries')
        c.execute("""INSERT INTO shadrisi_entries(group_message_id,seq,kind,entry_date,sender,recipient)
            VALUES(-5,0,'transfer',%s,'رامي','هند')""", (dt.datetime.now(sx.RIYADH).date(),))
    out = sx.record_transfer({'sell_rate': '٣١٤٠', 'buy_rate': '3100'}, 'محمد')
    assert '✅' in out and 'المبلغ ناقص' in out and sx.statement()['profit'] == 0
    # owner, 13 Dec 2026: «محول مبلغ ٢مليون بسعر ٣١٠٠» — the pounds go on the same transfer, riyals = pounds ÷ buy rate
    out = sx.record_transfer({'amount': '2000000', 'buy_rate': '3100'}, 'محمد')
    assert '2,000,000 جنيه = 645.16 ريال' in out and 'الربح 25,806.45 جنيه' in out
    s = sx.statement()
    assert s['profit'] == Decimal('25806.45') and s['transfer_sar'] == Decimal('645.16') and len(s['transfers']) == 1
    assert s['profit_sar'] == Decimal('8.22')       # 2,000,000 ÷ 3100 − 2,000,000 ÷ 3140
    out = sx.text(s)
    assert 'الربح 25,806.45 جنيه = 8.22 ريال' in out and 'محمد عبدالعزيز 12,903.23 جنيه = 4.11 ريال' in out, out
    out = sx.record_transfer({'sender': 'علي', 'amount': '10', 'currency': 'ريال', 'sell_rate': '3140', 'buy_rate': '3100'}, 'محمد')
    assert 'الربح 400 جنيه' in out and sx.statement()['profit'] == Decimal('26206.45')
    assert 'اكتب' in sx.record_transfer({})

def test_daily_only_alerts_the_owner_when_the_post_cannot_be_queued(monkeypatch):
    try:
        from app.storage import db
        from app import group_watch
        group_watch.init()
    except Exception as exc:
        pytest.skip(f'database unavailable: {type(exc).__name__}')
    sx._READY = False
    sx.init()
    with db() as c:
        c.execute('DELETE FROM shadrisi_daily')
        c.execute("DELETE FROM shadrisi_entries")
        c.execute("""INSERT INTO shadrisi_entries(group_message_id,seq,kind,entry_date,sender,recipient,sell_rate,buy_rate)
            VALUES(-2,0,'transfer',%s,'رامي','هند',3140,3100)""", (dt.datetime.now(sx.RIYADH).date(),))
    monkeypatch.setattr(sx, 'sync', lambda **k: (0, 0))
    monkeypatch.setattr(sx, 'post_to_group', lambda s: (None, 'x'))
    assert sx.daily() == sx.FAILED_NOTE


def test_whatsapp_web_meta_and_read_results(monkeypatch):
    now = dt.datetime(2026, 12, 13, 21, 30, tzinfo=sx.RIYADH)
    at, who = sx.parse_meta('[9:19 م, 13\u200f/12\u200f/2026] ابوالعيال: ', now)
    assert (at.hour, at.minute, at.day, at.month, who) == (21, 19, 13, 12, 'ابوالعيال')
    at, who = sx.parse_meta('[٠٩:٠٥, ١٢/١٣/٢٠٢٦] Rami: ', now)
    assert (at.day, at.month, at.hour, who) == (13, 12, 9, 'Rami')
    try:
        from app.storage import db
        from app import agent_runner, group_watch
        group_watch.init()
        agent_runner.init()
    except Exception as exc:
        pytest.skip(f'database unavailable: {type(exc).__name__}')
    import json as _json
    sx._READY = False
    sx.init()
    data = _json.dumps([{'group': 'تحاويل شدرة', 'messages': [{'id': 'true_1@g.us_ABC', 'meta': '[9:19 م, 13/12/2026] رامي: ',
                                                               'text': 'حوالة 500 لهند', 'media': 0}]}], ensure_ascii=False).encode()
    with db() as c:
        c.execute("DELETE FROM whatsapp_group_messages WHERE message_id LIKE 'waweb:%%'")
        tid, _ = agent_runner.create_task('wa_group_read', {'groups': ['تحاويل شدر']}, 'test')
        c.execute("""INSERT INTO runner_files(task_id,name,mime,size,sha256,verified,data,created_at)
            VALUES(%s,'wa_groups.txt','text/plain',%s,%s,true,%s,NOW())""", (tid, len(data), 'x' * 64, data))
    synced = []
    monkeypatch.setattr(sx, 'sync', lambda **k: synced.append(1) or (1, 1))
    sx.after_read(tid)
    sx.after_read(tid)
    with db() as c:
        rows = c.execute("SELECT * FROM whatsapp_group_messages WHERE message_id LIKE 'waweb:%%'").fetchall()
    assert len(rows) == 1 and rows[0]['group_name'] == 'تحاويل شدرة' and rows[0]['sender_name'] == 'رامي' and len(synced) == 2
    assert sx.group_kind(rows[0]['group_name']) == 'transfers'


def test_statement_never_goes_to_the_owner_chat(monkeypatch):
    """Owner, 16 Dec 2026: the statement PDF goes to the group and not to his own number."""
    import inspect
    from app import command_agent as ca, owner_briefing
    assert not hasattr(sx, 'send_to_owner') and not hasattr(sx, 'to_owner')
    assert 'send_document' not in inspect.getsource(sx)
    tool = next(t for t in ca.TOOLS if t['name'] == 'shadrisi')
    assert 'to_me' not in tool['input_schema']['properties']['action']['enum']
    monkeypatch.setattr(sx, 'report', lambda m='': sx.text(STATEMENT))
    monkeypatch.setattr(sx, 'statement', lambda m='': STATEMENT)
    out = sx.prepare_send('', lambda action: 'K1')
    assert 'نفذ K1' in out and 'محمد عبدالعزيز' not in out
    sent = []

    async def deliver(body, *a, **k):
        sent.append(body)
    monkeypatch.setattr(owner_briefing, 'deliver', deliver)
    sx.post_failed()
    assert sent == [sx.FAILED_NOTE]
    monkeypatch.setattr(sx, 'post_to_group', lambda s: (None, 'x'))
    assert 'ما أُرسل شيء' in sx.execute({'month': '2026-12'})


def test_amjad_is_reached_without_a_colon():
    from app import virtual_office as vo
    assert vo.route('امجد ارسل لي الكشف') == ('exchange', 'ارسل لي الكشف')
    assert vo.route('أمجد: كشف') == ('exchange', 'كشف')
    assert vo.route('نورة كلمت العميل') is None and vo.route('امجد') is None


def test_whatsapp_command_without_colon_reaches_amjad(monkeypatch):
    """Owner, 13 Dec 2026: «امجد ارسل لي كشف الحساب» from WhatsApp got no answer — run_agent only routed «اسم:»."""
    from app import command_agent as ca, virtual_office as vo
    seen = {}
    real = ca.run_agent

    def fake(c, raw):
        if ca.OFFICE.get():
            seen['key'], seen['raw'] = ca.OFFICE.get()['key'], raw
            return 'تم'
        return real(c, raw)
    monkeypatch.setattr(ca, 'run_agent', fake)
    monkeypatch.setattr(vo, 'log', lambda *a, **k: None)
    out = real(None, 'امجد ارسل لي كشف الحساب')
    assert seen == {'key': 'exchange', 'raw': 'ارسل لي كشف الحساب'} and 'تم' in out


def test_manager_records_a_riyal_sale_with_its_pound_total():
    """Owner, 13 Dec 2026: «سجل بيع ٥ الف ريال راشد النصري بسعر ٣١٤٠ بتاريخ اليوم ويسجل اجمالي المبلغ جنيه»."""
    from app.storage import db
    sx.init()
    with db() as c:
        c.execute("DELETE FROM shadrisi_entries WHERE party='راشد النصري (اختبار)'")
    out = sx.record_sale({'party': 'راشد النصري (اختبار)', 'amount': '٥٠٠٠', 'rate': '٣١٤٠', 'date': 'اليوم'}, 'محمد')
    assert '15,700,000 جنيه' in out and '5,000 ريال' in out, out
    s = sx.statement()
    row = [r for r in s['sales'] if r['party'] == 'راشد النصري (اختبار)'][0]
    assert row['sdg'] == Decimal('15700000.00') and row['currency'] == 'SAR'
    assert '15,700,000 جنيه' in sx.text(s) and sx.pdf(s)[:4] == b'%PDF'
    assert 'اكتب' in sx.record_sale({'party': 'x', 'amount': '100'})
    assert sx._day('13/12/2026') == dt.date(2026, 12, 13)
    with db() as c:
        c.execute("DELETE FROM shadrisi_entries WHERE party='راشد النصري (اختبار)'")


def test_transfers_come_out_of_the_pounds_sold(monkeypatch):
    """Owner, 13 Dec 2026: a second transfer of 4,300,000 pounds with no rates; both transfers are taken from the pounds sold
    and the pound balance is shown."""
    from app.storage import db
    sx.init()
    tag = 'مرتضى (اختبار)'
    with db() as c:
        c.execute("DELETE FROM shadrisi_entries WHERE party=%s OR sender=%s", (tag, tag))
    before = sx.statement()
    sx.record_sale({'party': tag, 'amount': '5000', 'rate': '3140'}, 'محمد')
    out = sx.record_transfer({'sender': tag, 'recipient': tag, 'amount': '4300000', 'currency': 'جنيه'}, 'محمد')
    assert out.startswith('✅') and '4,300,000 جنيه' in out, out
    s = sx.statement()
    assert s['balance_sdg'] - before['balance_sdg'] == Decimal('15700000') - Decimal('4300000')
    assert 'رصيد الجنيه' in sx.text(s) and sx.pdf(s)[:4] == b'%PDF'
    with db() as c:
        c.execute("DELETE FROM shadrisi_entries WHERE party=%s OR sender=%s", (tag, tag))


def test_reads_the_three_work_groups():
    assert sx.READ_GROUPS == ('حسابات الشدريسي', 'تحاويل شدر', 'حسابات تحاويل الشدريسي')


def test_a_transfer_recorded_by_hand_is_not_counted_again_from_the_group():
    """Owner, 14 Dec 2026: he recorded the 3,100,000 transfer himself; reading the group later must not add it twice."""
    from app.storage import db
    sx.init()
    tag = 'فهد (اختبار تكرار)'
    with db() as c:
        c.execute("DELETE FROM shadrisi_entries WHERE recipient=%s", (tag,))
    sx.record_transfer({'sender': 'س', 'recipient': tag, 'amount': '3100000', 'currency': 'جنيه'}, 'محمد')
    msg = {'id': 987654321, 'at': dt.datetime.now(sx.RIYADH), 'text': tag + ' 3.100.000ج'}
    with db() as c:
        c.execute('DELETE FROM shadrisi_entries WHERE group_message_id=%s', (msg['id'],))
        sx._store(c, msg, [{'kind': 'transfer', 'recipient': tag, 'amount': '3100000', 'currency': 'SDG'}])
        kinds = [r['kind'] for r in c.execute("SELECT kind FROM shadrisi_entries WHERE recipient=%s ORDER BY id", (tag,))]
        c.execute("DELETE FROM shadrisi_entries WHERE recipient=%s", (tag,))
    assert kinds == ['transfer', 'none']


def test_after_read_ignores_a_chat_that_is_not_a_work_group():
    """14 Dec 2026: a preview «📒 أمجد — كشف حسابات الشدريسي…» opened the owner's chat; it must not be stored."""
    import inspect
    assert 'READ_GROUPS' in inspect.getsource(sx.after_read)
    from app import group_dispatch
    assert "شدري|شدر|تحاويل" in inspect.getsource(group_dispatch.pending)  # 16 Dec 2026: other WhatsApp Web groups go to the departments


def test_daily_rate_question_until_abu_awad_answers(monkeypatch):
    """Owner, 14 Dec 2026: «عايز امجد يوميا يسال عن سعر البيع الي ان يتلقي الرد من ابوعوض»."""
    from app import agent_runner, group_watch
    from app.storage import db
    posts = []
    monkeypatch.setattr(agent_runner, 'create_task', lambda kind, params, who: (posts.append((kind, params)) or (len(posts), None)))
    day = dt.date(2031, 3, 4)
    t0 = dt.datetime(2031, 3, 4, 10, 5, tzinfo=sx.RIYADH)
    with db() as c:
        sx._rate_init(c)
        c.execute('DELETE FROM shadrisi_rate WHERE day=%s', (day,))
        c.execute("DELETE FROM whatsapp_group_messages WHERE message_id LIKE 'waweb:rate-test-%%'")
    assert sx.rate_round(dt.datetime(2031, 3, 4, 8, 0, tzinfo=sx.RIYADH)) is None and posts == []  # before 10:00
    assert sx.rate_round(t0) is None
    assert posts == [('wa_group_post', {'group': 'حسابات الشدريسي', 'text': 'ابو عوض كم سعر الريال اليوم؟', 'purpose': 'shadrisi_rate'})]
    assert sx.rate_round(t0 + dt.timedelta(minutes=30)) is None and len(posts) == 1   # not again within 2 hours
    assert sx.rate_round(t0 + dt.timedelta(hours=2, minutes=1)) is None and len(posts) == 2  # no answer: asked again
    group_watch.store('waweb', 'waweb:حسابات الشدريسي', 'حسابات الشدريسي', 'waweb:rate-test-1', 'incoming', '',
                      'نعيم ابوعوض', 'اليوم 3,150', 0, t0 + dt.timedelta(hours=2, minutes=20))
    note = sx.rate_round(t0 + dt.timedelta(hours=2, minutes=25))
    assert note and '3,150' in note, note
    assert sx.rate_round(t0 + dt.timedelta(hours=5)) is None and len(posts) == 2  # answered: no more questions today
    with db() as c:
        c.execute('DELETE FROM shadrisi_rate WHERE day=%s', (day,))
        c.execute("DELETE FROM whatsapp_group_messages WHERE message_id LIKE 'waweb:rate-test-%%'")


def test_rate_answer_from_a_sender_shown_by_number():
    from app import group_watch
    from app.storage import db
    day = dt.date(2031, 3, 5)
    t0 = dt.datetime(2031, 3, 5, 10, 39, tzinfo=sx.RIYADH)
    with db() as c:
        c.execute("DELETE FROM whatsapp_group_messages WHERE message_id LIKE 'waweb:rate-num-%%'")
    for i, (who, text, mins) in enumerate([('+249 91 234 5678', '180', 12), ('افاق طويق للتخليص الجمركي', 'أبو عوض أرسل الرقم كامل', 13),
                                           ('+249 91 234 5678', '3180', 13)]):
        group_watch.store('waweb', 'waweb:حسابات الشدريسي', 'حسابات الشدريسي', f'waweb:rate-num-{i}', 'incoming', '', who, text, 0,
                          t0 + dt.timedelta(minutes=mins))
    with db() as c:
        got = sx.rate_answer(c, day, t0)
        c.execute("DELETE FROM whatsapp_group_messages WHERE message_id LIKE 'waweb:rate-num-%%'")
    assert got and got[0] == Decimal('3180'), got


def test_statement_shows_abu_awads_rate_of_today():
    from app.storage import db
    today = dt.datetime.now(sx.RIYADH).date()
    with db() as c:
        sx._rate_init(c)
        old = c.execute('SELECT * FROM shadrisi_rate WHERE day=%s', (today,)).fetchone()
        c.execute('DELETE FROM shadrisi_rate WHERE day=%s', (today,))
        c.execute("INSERT INTO shadrisi_rate(day, asked, last_asked_at, answered_at, rate, answer) VALUES(%s,1,NOW(),NOW(),3180,'3180')", (today,))
    try:
        assert 'سعر الريال اليوم حسب أبو عوض: 3,180 جنيه' in sx.text(sx.statement())
    finally:
        with db() as c:
            c.execute('DELETE FROM shadrisi_rate WHERE day=%s', (today,))


def test_receipt_picture_is_read_and_a_same_amount_transfer_to_another_name_is_kept(monkeypatch):
    """Owner, 14 Dec 2026: «في تحويل تم» — the receipt is a picture (3,100,000 to مرتضى), the same amount as فهد's."""
    import base64
    import json
    from app.storage import db
    monkeypatch.setattr(sx, 'read_picture', lambda b64: 'المبلغ 3100000.00\nإسم المرسل اليه مرتضى محمد عبدالباقي')
    monkeypatch.setattr(sx, 'sync', lambda model=None: (0, 0))
    payload = json.dumps([{'group': 'تحاويل شدرة', 'messages': [
        {'id': 'pic-test-1', 'meta': '[1:44 م, 14/12/2026] افاق طويق للتخليص الجمركي: ', 'text': '', 'media': 1,
         'shot': base64.b64encode(b'x').decode()}]}], ensure_ascii=False).encode()
    with db() as c:
        c.execute("DELETE FROM whatsapp_group_messages WHERE message_id='waweb:pic-test-1'")
        c.execute("DELETE FROM runner_files WHERE task_id=-77")
        c.execute("""INSERT INTO runner_files(task_id,name,mime,size,sha256,verified,data,created_at)
            VALUES(-77,'wa_groups.txt','text/plain',%s,'x',TRUE,%s,NOW())""", (len(payload), payload))
    sx.after_read(-77)
    with db() as c:
        row = c.execute("SELECT text FROM whatsapp_group_messages WHERE message_id='waweb:pic-test-1'").fetchone()
        c.execute("DELETE FROM whatsapp_group_messages WHERE message_id='waweb:pic-test-1'")
        c.execute("DELETE FROM runner_files WHERE task_id=-77")
    assert row and 'مرتضى' in row['text'] and '3100000' in row['text']
    # same amount, another recipient → not a duplicate of a hand-recorded transfer
    tag = 'فهدتجربة'
    sx.record_transfer({'sender': 'س', 'recipient': tag + ' عبدالعزيز', 'amount': '3100000', 'currency': 'جنيه'}, 'محمد')
    msg = {'id': 987654322, 'at': dt.datetime.now(sx.RIYADH), 'text': 'x'}
    with db() as c:
        c.execute('DELETE FROM shadrisi_entries WHERE group_message_id=%s', (msg['id'],))
        sx._store(c, msg, [{'kind': 'transfer', 'recipient': 'مرتضىتجربة محمد', 'amount': '3100000', 'currency': 'SDG'}])
        kind = c.execute('SELECT kind FROM shadrisi_entries WHERE group_message_id=%s', (msg['id'],)).fetchone()['kind']
        c.execute('DELETE FROM shadrisi_entries WHERE group_message_id=%s OR recipient LIKE %s', (msg['id'], tag + '%'))
    assert kind == 'transfer'


def test_manager_cancels_one_of_two_duplicate_entries():
    """Owner, 14 Dec 2026: «القيد باسم فهد مكرر الغي واحد من القيدين»."""
    from app.storage import db
    tag = 'فهدمكرر'
    with db() as c:
        sx.init()
        c.execute("DELETE FROM shadrisi_entries WHERE recipient LIKE %s", (tag + '%',))
    sx.record_transfer({'sender': 'سامي', 'recipient': tag + ' عبدالعزيز', 'amount': '3100000', 'currency': 'جنيه',
                        'sell_rate': '3140', 'buy_rate': '3100'}, 'محمد')
    sx.record_transfer({'sender': 'x', 'recipient': tag + ' عبدالعزيز', 'amount': '3100000', 'currency': 'جنيه'}, 'محمد')
    with db() as c:
        c.execute("UPDATE shadrisi_entries SET sender='' WHERE recipient LIKE %s AND sell_rate IS NULL", (tag + '%',))
    out = sx.cancel_entry({'recipient': tag, 'kind': 'transfer'}, 'محمد')
    with db() as c:
        rows = c.execute("SELECT kind, sender FROM shadrisi_entries WHERE recipient LIKE %s ORDER BY id", (tag + '%',)).fetchall()
        c.execute("DELETE FROM shadrisi_entries WHERE recipient LIKE %s", (tag + '%',))
    assert out.startswith('✅') and [r['kind'] for r in rows] == ['transfer', 'none'], (out, rows)


def test_rates_go_on_the_named_transfer_not_the_latest():
    """Owner, 14 Dec 2026: rates for «مرتضي» landed on نعيم العوض's transfer."""
    from app.storage import db
    with db() as c:
        sx.init()
        c.execute("DELETE FROM shadrisi_entries WHERE recipient LIKE '%تجربةاسم%'")
    sx.record_transfer({'sender': 'س', 'recipient': 'مرتضى محمد عبدالباقي تجربةاسم', 'amount': '3100000', 'currency': 'جنيه'}, 'م')
    sx.record_transfer({'sender': 'نعيم العوض', 'recipient': 'قسم السيد تجربةاسم', 'amount': '28280450', 'currency': 'جنيه'}, 'م')
    out = sx.record_transfer({'recipient': 'مرتضي محمد', 'sell_rate': '3140', 'buy_rate': '3100'}, 'م')
    with db() as c:
        rows = {r['recipient']: r for r in c.execute("SELECT * FROM shadrisi_entries WHERE recipient LIKE '%تجربةاسم%'")}
        c.execute("DELETE FROM shadrisi_entries WHERE recipient LIKE '%تجربةاسم%'")
    assert rows['مرتضى محمد عبدالباقي تجربةاسم']['sell_rate'] == Decimal('3140'), out
    assert rows['قسم السيد تجربةاسم']['sell_rate'] is None


def test_customer_account_is_transfers_minus_receipts_in_riyals():
    """Owner, 14 Dec 2026: transfers to مرتضى worth 7,000 riyals, he paid 5,000 — 2,000 remain on him."""
    from app.storage import db
    tag = 'زبونتجربة'
    with db() as c:
        sx.init()
        c.execute("DELETE FROM shadrisi_entries WHERE recipient LIKE %s OR party LIKE %s", ('%' + tag + '%', '%' + tag + '%'))
    sx.record_transfer({'sender': f'مرتضى {tag}', 'recipient': f'مرتضى {tag}', 'amount': '12400000', 'buy_rate': '3100'}, 'م')
    sx.record_transfer({'sender': f'مرتضى {tag}', 'recipient': f'مرتضى {tag}', 'amount': '9300000', 'buy_rate': '3100'}, 'م')
    msg = {'id': 987654323, 'at': dt.datetime.now(sx.RIYADH), 'text': 'x'}
    with db() as c:
        c.execute('DELETE FROM shadrisi_entries WHERE group_message_id=%s', (msg['id'],))
        sx._store(c, msg, [{'kind': 'payment', 'party': f'مرتضى {tag} محمد', 'amount': '5000', 'currency': 'SAR'}])
    cs = sx.customers()
    b = [x for x in cs['customers'] if tag in x['name']][0]
    txt = sx.customers_text(cs)
    with db() as c:
        c.execute("DELETE FROM shadrisi_entries WHERE recipient LIKE %s OR party LIKE %s", ('%' + tag + '%', '%' + tag + '%'))
    assert b['due'] == Decimal('7000.00') and b['paid'] == Decimal('5000.00') and b['rest'] == Decimal('2000.00'), b
    assert b['transfers'] == 2 and b['receipts'] == 1 and '2,000' in txt


def test_abid_group_read_marks_its_declarations(monkeypatch):
    """Owner, 14 Dec 2026: the Abid group is read through WhatsApp Web and its declarations go to Abid, not عمران."""
    from app import billing_rules
    try:
        from app.storage import db
        from app import agent_runner, group_watch
        group_watch.init()
        agent_runner.init()
    except Exception as exc:
        pytest.skip(f'database unavailable: {type(exc).__name__}')
    import json as _json
    marked = []
    monkeypatch.setattr(billing_rules, 'mark_from_group', lambda g, t: marked.append((g, t)) or [])
    monkeypatch.setattr(sx, 'sync', lambda **k: (0, 0))
    data = _json.dumps([{'group': 'Abid fast / Afaq twiq', 'messages': [{'id': 'true_abid_TEST1', 'meta': '[6:20 م, 14/12/2026] Abid: ',
                                                               'text': 'بيان 475005', 'media': 0}]}], ensure_ascii=False).encode()
    with db() as c:
        c.execute("DELETE FROM whatsapp_group_messages WHERE message_id='waweb:true_abid_TEST1'")
        tid, _ = agent_runner.create_task('wa_group_read', {'groups': ['A bid']}, 'test')
        c.execute("""INSERT INTO runner_files(task_id,name,mime,size,sha256,verified,data,created_at)
            VALUES(%s,'wa_groups.txt','text/plain',%s,%s,true,%s,NOW())""", (tid, len(data), 'x' * 64, data))
    sx.after_read(tid)
    with db() as c:
        c.execute("DELETE FROM whatsapp_group_messages WHERE message_id='waweb:true_abid_TEST1'")
    assert ('Abid fast / Afaq twiq', 'بيان 475005') in marked
    assert 'Abid' in sx.WATCH_GROUPS


def test_group_gets_the_pdf_only(monkeypatch):
    """Owner (16 Dec 2026): the statement goes to the group as a PDF only, never as text."""
    from app import agent_runner, shadrisi_exchange as sx
    seen = {}
    monkeypatch.setattr(sx, 'pdf', lambda s: b'%PDF-1.4 test' * 20)
    monkeypatch.setattr(agent_runner, 'create_task', lambda kind, params, actor='': seen.update(kind=kind, **params) or (5, None))
    tid, err = sx.post_to_group({'month': '2026-12'})
    assert tid == 5 and seen['kind'] == 'wa_group_post' and seen['text'] == ''
    assert seen['file_b64'] and seen['file_name'].endswith('.pdf')


def test_model_answer_with_one_object_per_line_is_read():
    import pytest
    wrapped = '{"items":[{"id":5,"entries":[{"kind":"sale"}]},{"id":6,"entries":[]}]}'
    lines = '{"id":5,"entries":[{"kind":"sale"}]}\n{"id":6,"entries":[]}'
    assert sx.parse_entries(wrapped, [5, 6]) == sx.parse_entries(lines, [5, 6]) == {5: [{'kind': 'sale'}], 6: []}
    with pytest.raises(ValueError):  # never store a skipped message as «no entry»
        sx.parse_entries(lines, [5, 6, 7])
    with pytest.raises(ValueError):
        sx.parse_entries('{"items":[{"id":5 "entries":[]}]}', [5])


def test_unverified_secretary_group_defers_the_approved_pdf(monkeypatch):
    """Request #1 (23 Dec 2026): «نفذ» while the group's verification lapsed keeps the PDF and sends it after re-verification."""
    from app import secretary_group, shadrisi_exchange as sx
    kept = {}
    monkeypatch.setenv('SECRETARY_GROUP_ENABLED', '1')
    monkeypatch.setattr(sx, 'pdf', lambda s: b'%PDF-1.4 test')
    monkeypatch.setattr(secretary_group, 'post', lambda *a, **k: None)
    monkeypatch.setattr(secretary_group, 'defer_file', lambda name, data: kept.update(name=name, data=data) or 3)
    tid, err = sx.post_to_group({'month': '2026-12'})
    assert tid is None and err == sx.DEFERRED
    assert kept['name'] == 'كشف الشدريسي 2026-12.pdf' and kept['data']
    monkeypatch.setattr(sx, 'statement', lambda month: {'month': month})
    monkeypatch.setattr(sx, 'post_to_group', lambda s: (None, sx.DEFERRED))
    reply = sx.execute({'month': '2026-12'})
    assert 'تلقائيًا' in reply and 'ما أُرسل شيء' not in reply


def test_secretary_group_failure_without_deferral_still_reports(monkeypatch):
    from app import secretary_group, shadrisi_exchange as sx
    monkeypatch.setenv('SECRETARY_GROUP_ENABLED', '1')
    monkeypatch.setattr(sx, 'pdf', lambda s: b'%PDF-1.4 test')
    monkeypatch.setattr(secretary_group, 'post', lambda *a, **k: None)
    monkeypatch.setattr(secretary_group, 'defer_file', lambda name, data: None)
    tid, err = sx.post_to_group({'month': '2026-12'})
    assert tid is None and 'لم يُتحقق' in err
