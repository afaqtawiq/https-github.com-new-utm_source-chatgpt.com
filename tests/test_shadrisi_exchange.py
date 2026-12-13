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
    assert sx.profit({'sell_rate': Decimal('620'), 'buy_rate': Decimal('600'), 'amount': Decimal('1000')}) == (Decimal('20'), Decimal('20000'))
    assert sx.profit({'sell_rate': Decimal('620'), 'buy_rate': Decimal('600'), 'amount': None}) == (Decimal('20'), None)
    assert sx.profit({'sell_rate': None, 'buy_rate': Decimal('600'), 'amount': 1}) == (None, None)


STATEMENT = {'month': '2026-12', 'sold': Decimal('5000'), 'paid': Decimal('3000'), 'remaining': Decimal('2000'),
             'profit': Decimal('20000'), 'incomplete': 1,
             'sales': [{'entry_date': dt.date(2026, 12, 13), 'party': 'عثمان', 'rate': Decimal('625'), 'amount': Decimal('5000'),
                        'currency': 'SAR', 'paid': Decimal('2000')}],
             'payments': [{'entry_date': dt.date(2026, 12, 13), 'party': 'عثمان', 'amount': Decimal('1000'), 'currency': 'SAR'}],
             'transfers': [{'entry_date': dt.date(2026, 12, 13), 'sender': 'أحمد', 'recipient': 'محمد', 'amount': Decimal('1000'),
                            'sell_rate': Decimal('620'), 'buy_rate': Decimal('600'), 'unit_profit': Decimal('20'), 'profit': Decimal('20000')}]}


def test_statement_text():
    out = sx.text(STATEMENT)
    assert 'الباقي 2,000' in out and 'أحمد ← محمد' in out and 'ربح 20,000' in out and 'ناقص' in out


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
        c.execute("DELETE FROM whatsapp_group_messages WHERE message_id LIKE 'shadrisi-test-%%'")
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
                out[m['id']] = [{'kind': 'transfer', 'sender': 'أحمد', 'recipient': 'محمد', 'amount': '1000', 'sell_rate': '620', 'buy_rate': '600'}]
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


def test_daily_sends_once_to_the_statement_group(monkeypatch):
    try:
        from app.storage import db
        from app import group_watch, statement_groups
        group_watch.init()
    except Exception as exc:
        pytest.skip(f'database unavailable: {type(exc).__name__}')
    pytest.importorskip('reportlab')
    sx._READY = False
    sx.init()
    with db() as c:
        c.execute('DELETE FROM shadrisi_daily')
        c.execute("DELETE FROM shadrisi_entries")
        c.execute("DELETE FROM whatsapp_group_messages WHERE message_id LIKE 'shadrisi-test-%%'")
        c.execute("""INSERT INTO shadrisi_entries(group_message_id,seq,kind,entry_date,sender,recipient,amount,sell_rate,buy_rate)
            VALUES(-1,0,'transfer',%s,'أحمد','محمد',1000,620,600)""", (dt.datetime.now(sx.RIYADH).date(),))
    sent = []

    async def groups():
        return [('g1', 'حسابات تحاويل الشدريسي'), ('g2', 'حسابات الشدريسي'), ('g3', 'تحاويل شدرة')]

    async def send_pdf(cid, content, name, caption):
        sent.append((cid, content[:5], caption))
        return 'm1'
    monkeypatch.setattr(statement_groups, 'groups', groups)
    monkeypatch.setattr(statement_groups, 'send_pdf', send_pdf)
    monkeypatch.setattr(sx, 'sync', lambda **k: (0, 0))
    assert sx.daily() == '' and len(sent) == 1
    assert sent[0][0] == 'g1' and sent[0][1] == b'%PDF-' and 'محمد عبدالعزيز 10,000' in sent[0][2]
    assert sx.daily() == '' and len(sent) == 1        # once per day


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
        c.execute("""INSERT INTO shadrisi_entries(group_message_id,seq,kind,entry_date,sender,recipient,amount)
            VALUES(-5,0,'transfer',%s,'أحمد','محمد',1000)""", (dt.datetime.now(sx.RIYADH).date(),))
    out = sx.record_transfer({'sell_rate': '٣١٤٠', 'buy_rate': '3100'}, 'محمد')
    assert '✅' in out and 'الربح 40,000' in out
    assert sx.statement()['profit'] == 40000
    out = sx.record_transfer({'sender': 'علي', 'amount': '10', 'sell_rate': '3140', 'buy_rate': '3100'}, 'محمد')
    assert 'الربح 400' in out and sx.statement()['profit'] == 40400
    assert 'سعر البيع' in sx.record_transfer({'sell_rate': '3140'})


def test_daily_falls_back_to_the_owner_when_no_group(monkeypatch):
    try:
        from app.storage import db
        from app import group_watch, statement_groups
        group_watch.init()
    except Exception as exc:
        pytest.skip(f'database unavailable: {type(exc).__name__}')
    sx._READY = False
    sx.init()
    with db() as c:
        c.execute('DELETE FROM shadrisi_daily')
        c.execute("DELETE FROM shadrisi_entries")
        c.execute("DELETE FROM whatsapp_group_messages WHERE message_id LIKE 'shadrisi-test-%%'")
        c.execute("""INSERT INTO shadrisi_entries(group_message_id,seq,kind,entry_date,sender,recipient,sell_rate,buy_rate)
            VALUES(-2,0,'transfer',%s,'رامي','هند',3140,3100)""", (dt.datetime.now(sx.RIYADH).date(),))

    async def groups():
        return []
    owner = []
    monkeypatch.setattr(statement_groups, 'groups', groups)
    monkeypatch.setattr(sx, 'sync', lambda **k: (0, 0))
    monkeypatch.setattr(sx, 'send_to_owner', lambda s, note='': owner.append((s['profit'], note)) or True)
    assert sx.daily() == '' and owner and owner[0][0] == 40 and 'حوّله' in owner[0][1]
