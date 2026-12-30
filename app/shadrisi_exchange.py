"""أمجد — موظف حسابات الشدريسي (owner request, 13 Dec 2026).

«عايز موظف جديد في المكتب مهمته يسجل سعر البيع للريال مقابل الجنيه السوداني ويسجل المبلغ الذي تم بيعه والمبلغ المسدد
من البيع والباقي منه — من قروب حسابات الشدريسي. ويسجل اسم المحول والمحول إليه وسعر البيع وسعر الشراء بحيث الربح يساوي
سعر البيع ناقص سعر الشراء — من قروب تحاويل شدرة. ويرسل كشف الحساب إلى قروب حسابات تحاويل الشدريسي.»

Source: the WhatsApp group messages the agent number already stores (group_watch → whatsapp_group_messages). Every new
text message of the two source groups is read once by the model and turned into a ledger entry:
- قروب حسابات الشدريسي → «بيع» (rate SDG per SAR, amount sold, amount paid) or «سداد» (a later payment on sales);
- قروب تحاويل شدرة → «تحويل» (sender, recipient, amount, sell rate, buy rate). Profit = sell − buy per unit, × amount
  when the amount is given.
Messages without such figures are marked «لا شيء» so they are never read twice. Nothing is invented: a figure the
message does not state stays empty and the entry is flagged «ناقص».

The statement (PDF) goes to «حسابات تحاويل الشدريسي» on request after the manager's «نفذ CODE», and by itself every
day at 22:00 Riyadh (owner, 13 Dec 2026: «يرسل كشف الحساب يومي الساعة ١٠ مساء بتوقيت الرياض»), once per day.

Profit split (owner, 13 Dec 2026): half to محمد عبدالعزيز, the other half equally to أمل عبدالعزيز، فهد عبدالعزيز، آية محمد عوض.
"""
import asyncio
import datetime as dt
import json
import os
import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from io import BytesIO

RIYADH = dt.timezone(dt.timedelta(hours=3))
MODEL = os.getenv('COMMAND_AI_MODEL', 'claude-sonnet-5')
SOURCE = re.compile(r'شدري|شدره|شدرة|shad', re.I)
_READY = False
DAILY_HOUR = int(os.getenv('SHADRISI_DAILY_HOUR', '22'))
OWNER_SHARE = ('محمد عبدالعزيز', Decimal('0.5'))
OTHERS = ('أمل عبدالعزيز', 'فهد عبدالعزيز', 'آية محمد عوض')
# The agent's number is a WhatsApp Business App (coexistence) number: the Zernio API cannot see its groups, so the
# groups are read and written through WhatsApp Web on the work computer (owner, 13 Dec 2026).
# Owner (14 Dec 2026): «عايز امجد يقرا قروبات العمل التلاتة».
READ_GROUPS = ('حسابات الشدريسي', 'تحاويل شدر', 'حسابات تحاويل الشدريسي')
# Owner, 14 Dec 2026: «قروب abid بيترسل فيه كل شي وموظفة المالية ما تعرف اي شي وتسجل البيان علي عمران — القروب فاتح في
# واتساب الوكيل». Zernio does not see groups (coexistence), so the WhatsApp Web read covers the Abid group too: every
# declaration number written there is marked Abid Fast Cargo by group_watch.store → billing_rules.mark_from_group.
WATCH_GROUPS = ('Abid', 'A bid')  # the group is «Abid fast / Afaq twiq»
STATEMENT_GROUP = 'حسابات تحاويل الشدريسي'


def statement_target():
    from app import secretary_group
    return secretary_group.TITLE if secretary_group.enabled() else STATEMENT_GROUP


def _fold(text):
    text = re.sub(r'[ً-ٰٟـ]', '', str(text or ''))
    return text.translate(str.maketrans('أإآىة', 'ااايه'))


def group_kind(name):
    """'sales' (حسابات الشدريسي), 'transfers' (تحاويل شدرة), 'statement' (حسابات تحاويل الشدريسي) or None."""
    n = _fold(name)
    if not SOURCE.search(n):
        return None
    accounts = 'حساب' in n
    transfers = any(w in n for w in ('تحاويل', 'تحويلات', 'تحويل', 'حوالات', 'حواله'))
    if accounts and transfers:
        return 'statement'
    if accounts:
        return 'sales'
    if transfers:
        return 'transfers'
    return None


def init():
    global _READY
    if _READY:
        return
    from app.storage import db
    with db() as c:
        c.execute('''CREATE TABLE IF NOT EXISTS shadrisi_entries(
            id BIGSERIAL PRIMARY KEY, group_message_id BIGINT NOT NULL, seq INT NOT NULL DEFAULT 0, kind TEXT NOT NULL,
            entry_date DATE, party TEXT NOT NULL DEFAULT '', sender TEXT NOT NULL DEFAULT '', recipient TEXT NOT NULL DEFAULT '',
            rate NUMERIC, sell_rate NUMERIC, buy_rate NUMERIC, amount NUMERIC, currency TEXT NOT NULL DEFAULT '',
            paid NUMERIC, note TEXT NOT NULL DEFAULT '', source_text TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), UNIQUE(group_message_id, seq))''')
        c.execute('CREATE INDEX IF NOT EXISTS shadrisi_entries_date ON shadrisi_entries(entry_date)')
        c.execute('CREATE TABLE IF NOT EXISTS shadrisi_daily(day DATE PRIMARY KEY, outcome TEXT NOT NULL, sent_at TIMESTAMPTZ NOT NULL DEFAULT NOW())')
        c.execute('''CREATE TABLE IF NOT EXISTS shadrisi_deductions(id BIGSERIAL PRIMARY KEY, entry_date DATE NOT NULL,
            amount NUMERIC NOT NULL, parties TEXT NOT NULL, note TEXT NOT NULL DEFAULT '', created_by TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), cancelled BOOLEAN NOT NULL DEFAULT FALSE)''')
    _READY = True


def num(value):
    """Decimal from «1,250» / «١٢٥٠» / 1250.5; None when empty or not a number."""
    if value is None or value == '':
        return None
    text = str(value).translate(str.maketrans('٠١٢٣٤٥٦٧٨٩٫٬', '0123456789.,')).replace(',', '').strip()
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


PROMPT = """أنت أمجد، محاسب صرافة. تقرأ رسائل قروب واتساب وتستخرج القيود فقط كما هي مكتوبة، بلا تخمين.
القروب: {group}.
- إذا القروب «حسابات الشدريسي»: كل عملية بيع ريال سعودي مقابل جنيه سوداني = {{"kind":"sale","party":اسم المشتري إن ذُكر,
  "rate":سعر البيع (جنيه لكل ريال),"amount":المبلغ المباع,"currency":"SAR" أو "SDG" حسب المكتوب,"paid":المسدد منه إن ذُكر}}.
  سداد لاحق على مبيعات سابقة = {{"kind":"payment","party":..,"amount":المبلغ المسدد,"currency":..}}.
- إذا القروب «تحاويل شدرة»: كل تحويل أو إشعار تحويل (إشعار بنكي/بنكك/فوري بمبلغ محوّل بالجنيه السوداني) =
  {{"kind":"transfer","sender":اسم المحول,"recipient":اسم المحول إليه,"amount":المبلغ المحوّل,"currency":"SDG" للجنيه (الافتراضي في
  الإشعارات) أو "SAR" إذا مكتوب ريال,"sell_rate":سعر البيع إن ذُكر,"buy_rate":سعر الشراء إن ذُكر}}.
- في أي قروب من القروبات: إيصال سداد من عميل بالريال (تحويل بنكي سعودي: الراجحي/الأهلي/STC Pay… أو «ر.س»/ريال، نصًا أو
  «[صورة إشعار تحويل]») = سداد من العميل لما حوّلناه له: {{"kind":"payment","party":اسم العميل الدافع (المحوِّل في الإيصال أو
  المذكور في الرسالة),"amount":المبلغ,"currency":"SAR"}}. إشعار بنكك/فوري بالجنيه في «تحاويل شدرة» يبقى تحويل لا سداد.
أي رقم غير مكتوب في الرسالة اتركه null. الأرقام كما هي (1.250 بالآلاف = 1250 إذا السياق مبلغ). رسالة بلا قيد = [].
أعد JSON فقط: {{"items":[{{"id":رقم الرسالة,"entries":[...]}}]}}. أعد كل رقم رسالة مرة واحدة فقط،
حتى الرسائل بلا قيد (entries: []). ضع كل القيود المختلفة للرسالة داخل القائمة نفسها بلا تكرار."""


def _model(group, messages):
    """{message_id: [entries]} from the model, or None when the model is unavailable."""
    import httpx
    key = os.getenv('ANTHROPIC_API_KEY', '')
    if not key:
        return None
    user = json.dumps([{'id': m['id'], 'date': str(m['at'])[:16], 'from': m['sender_name'], 'text': m['text'][:1500]}
                       for m in messages], ensure_ascii=False)
    body = {'model': MODEL, 'max_tokens': 4000, 'system': PROMPT.format(group=group),
            'messages': [{'role': 'user', 'content': user}]}
    with httpx.Client(timeout=90) as client:
        r = client.post('https://api.anthropic.com/v1/messages', json=body,
                        headers={'x-api-key': key, 'anthropic-version': '2023-06-01'})
        r.raise_for_status()
    answer = r.json()
    if answer.get('stop_reason') not in (None, 'end_turn', 'stop_sequence'):
        raise ValueError('model answer did not finish normally')
    out = ''.join(p.get('text', '') for p in answer.get('content', []) if p.get('type') == 'text')
    return parse_entries(out, [m['id'] for m in messages])


def _unique_json_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate key in model answer')
        result[key] = value
    return result


def _reject_json_constant(value):
    raise ValueError('non-JSON number in model answer')


def _entry_key(entry):
    """Compare the fields actually stored, not JSON key order or number formatting."""
    numbers = tuple(num(entry.get(k)) for k in ('rate', 'sell_rate', 'buy_rate', 'amount', 'paid'))
    if any(n is not None and not n.is_finite() for n in numbers):
        raise ValueError('non-finite number in model entry')
    names = tuple(str(entry.get(k) or '')[:120] for k in ('party', 'sender', 'recipient'))
    return (entry['kind'], names, numbers, str(entry.get('currency') or '')[:8])


def _validate_entries(found, ids):
    """A complete batch has exactly one explicit entries list per requested message."""
    if not isinstance(found, dict) or any(type(mid) is not int for mid in found):
        raise ValueError('invalid message mapping in model answer')
    expected = set(ids)
    if expected - found.keys():
        raise ValueError('model answer does not cover every message')
    if found.keys() - expected:
        raise ValueError('unexpected message id in model answer')
    for entries in found.values():
        if not isinstance(entries, list):
            raise ValueError('model entries must be an explicit list')
        seen = set()
        for entry in entries:
            if not isinstance(entry, dict) or entry.get('kind') not in ('sale', 'payment', 'transfer'):
                raise ValueError('invalid ledger entry in model answer')
            key = _entry_key(entry)
            if key in seen:
                # Do not silently drop an operation: identical ledger rows may be ambiguous.
                # Reject the batch so a fresh extraction can disambiguate them.
                raise ValueError('duplicate ledger entry in model answer')
            seen.add(key)


def parse_entries(out, ids):
    """Read wrapped, single-item, array or consecutive JSON objects; reject incomplete or ambiguous batches."""
    if not isinstance(out, str) or not out.strip():
        raise ValueError('empty model answer')
    text = out.strip()
    # Allow a complete Markdown JSON fence, but never discard trailing text or a truncated object.
    fenced = re.fullmatch(r'```(?:json)?\s*([\s\S]*?)\s*```', text, re.I)
    if fenced:
        text = fenced.group(1).strip()
    if not text:
        raise ValueError('empty model answer')
    decoder = json.JSONDecoder(object_pairs_hook=_unique_json_object, parse_constant=_reject_json_constant)
    expected = set(ids)
    found = {}
    while text:
        part, pos = decoder.raw_decode(text)
        if isinstance(part, dict) and 'items' in part and 'id' not in part:
            items = part['items']
        elif isinstance(part, dict):
            items = [part]
        else:
            items = part
        if not isinstance(items, list):
            raise ValueError('model items must be a list')
        if expected and not items:
            raise ValueError('empty items in model answer')
        for item in items:
            if not isinstance(item, dict) or 'id' not in item or 'entries' not in item or 'items' in item:
                raise ValueError('invalid message item in model answer')
            mid = item['id']
            if isinstance(mid, str) and mid.isdecimal():
                mid = int(mid)
            if type(mid) is not int:
                raise ValueError('invalid message id in model answer')
            if mid in found:
                raise ValueError('duplicate message id in model answer')
            found[mid] = item['entries']
        text = text[pos:].lstrip()
        # The line-by-line response may also use comma separators; a trailing comma is incomplete.
        if text.startswith(','):
            text = text[1:].lstrip()
            if not text:
                raise ValueError('incomplete model answer')
    _validate_entries(found, expected)
    return found


def _store(c, msg, entries):
    day = (msg['at'].astimezone(RIYADH).date() if hasattr(msg['at'], 'astimezone') else None)
    if not entries:
        entries = [{'kind': 'none'}]
    for seq, e in enumerate(entries):
        kind = e.get('kind') if e.get('kind') in ('sale', 'payment', 'transfer') else 'none'
        # Owner (14 Dec 2026): he records some transfers/sales himself; the same one read later from the group must
        # not count twice — a manual entry (negative message id) of the same kind and amount within a day wins.
        # 14 Dec 2026: two transfers of 3,100,000 the same day (فهد, then مرتضى) — the name must match too.
        who = str(e.get('recipient') or e.get('party') or '').split()
        if kind in ('sale', 'transfer') and num(e.get('amount')) is not None and day is not None and c.execute(
                '''SELECT 1 FROM shadrisi_entries WHERE group_message_id<0 AND kind=%s AND amount=%s
                   AND entry_date BETWEEN %s AND %s AND (%s = '' OR COALESCE(recipient, party, '') LIKE %s) LIMIT 1''',
                (kind, num(e.get('amount')), day - dt.timedelta(days=1), day + dt.timedelta(days=1),
                 who[0] if who else '', '%' + (who[0] if who else '') + '%')).fetchone():
            kind = 'none'
        c.execute('''INSERT INTO shadrisi_entries(group_message_id,seq,kind,entry_date,party,sender,recipient,rate,sell_rate,
            buy_rate,amount,currency,paid,source_text) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT(group_message_id,seq) DO NOTHING''',
                  (msg['id'], seq, kind, day, str(e.get('party') or '')[:120], str(e.get('sender') or '')[:120],
                   str(e.get('recipient') or '')[:120], num(e.get('rate')), num(e.get('sell_rate')), num(e.get('buy_rate')),
                   num(e.get('amount')), str(e.get('currency') or '')[:8], num(e.get('paid')), msg['text'][:1000]))


def sync(limit=200, model=None):
    """Read the new messages of the two source groups once. Returns (read, entries) counts."""
    from app.storage import db
    init()
    model = model or _model
    with db() as c:
        # Messages of the statement group and of مروان's farm group never become entries here: left out in SQL, or
        # 200 of them would fill the limit and hide every newer sale (30 Dec 2026).
        rows = c.execute('''SELECT m.id, m.group_name, m.sender_name, m.text, m.received_at AS at FROM whatsapp_group_messages m
            WHERE m.group_name ~* 'شدري|شدره|شدرة|shad' AND COALESCE(m.text,'') <> ''
              AND m.group_name !~ 'زراع|حيوان|حساب.*(تحاويل|تحويل|حوال)'
              AND NOT EXISTS (SELECT 1 FROM shadrisi_entries e WHERE e.group_message_id=m.id)
            ORDER BY m.id LIMIT %s''', (limit,)).fetchall()
    rows = [dict(r) for r in rows if group_kind(r['group_name']) in ('sales', 'transfers')]
    stored = 0
    for kind in ('sales', 'transfers'):
        batch = [r for r in rows if group_kind(r['group_name']) == kind]
        for i in range(0, len(batch), 30):
            part = batch[i:i + 30]
            found = model('حسابات الشدريسي' if kind == 'sales' else 'تحاويل شدرة', part)
            if found is None:
                return len(rows), stored
            # Validate before opening the write transaction, including injected model implementations.
            _validate_entries(found, [msg['id'] for msg in part])
            with db() as c:
                for msg in part:
                    # Concurrent reads can select the same message before either model returns.
                    # Serialize only storage (no network call under the lock), then re-check the
                    # ledger in a separate statement after acquiring the source row lock.
                    if not c.execute('SELECT id FROM whatsapp_group_messages WHERE id=%s FOR UPDATE',
                                     (msg['id'],)).fetchone():
                        continue
                    if c.execute('SELECT 1 FROM shadrisi_entries WHERE group_message_id=%s LIMIT 1',
                                 (msg['id'],)).fetchone():
                        continue
                    entries = found[msg['id']]
                    _store(c, msg, entries)
                    stored += len(entries)
    return len(rows), stored


def _period(text):
    today = dt.datetime.now(RIYADH).date()
    m = re.search(r'(\d{4})-(\d{1,2})', str(text or ''))
    if m:
        start = dt.date(int(m.group(1)), int(m.group(2)), 1)
    else:
        start = today.replace(day=1)
    end = (start.replace(day=28) + dt.timedelta(days=4)).replace(day=1)
    return start, end


def sar_amount(e, exact=False):
    """Riyals of a transfer: the SDG amount ÷ the buy rate (owner, 13 Dec 2026), or the amount itself when it is in SAR."""
    if e.get('amount') is None:
        return None
    if str(e.get('currency') or '').upper() == 'SAR':
        return Decimal(e['amount'])
    if not e.get('buy_rate'):
        return None
    sar = Decimal(e['amount']) / Decimal(e['buy_rate'])
    return sar if exact else sar.quantize(Decimal('0.01'))


def profit(e):
    """(per riyal, total) in Sudanese pounds: sell − buy, × the riyals of the transfer when they are known."""
    if e.get('sell_rate') is None or e.get('buy_rate') is None:
        return None, None
    unit = Decimal(e['sell_rate']) - Decimal(e['buy_rate'])
    sar = sar_amount(e, exact=True)
    return unit, ((unit * sar).quantize(Decimal('0.01')) if sar is not None else None)


def _norm_name(t):
    t = re.sub(r'[\u064b-\u0652\u0640]', '', str(t or ''))
    return t.translate(str.maketrans('ىةأإآ', 'يهااا')).replace('ال', '').lower()


def record_transfer(a, actor=''):
    """Manager's own transfer rates (owner, 13 Dec 2026: «سجل التحويل الجا الآن سعر البيع ٣١٤٠ وسعر الشراء ٣١٠٠»).
    With sender/amount: a new entry. Without them: the rates go on the latest transfer read from «تحاويل شدرة»
    (after reading the new messages) — first one still without rates, today's first."""
    from app.storage import db
    init()
    sell, buy = num(a.get('sell_rate')), num(a.get('buy_rate'))
    today = dt.datetime.now(RIYADH).date()
    amount = num(a.get('amount'))
    currency = 'SAR' if re.search(r'sar|ريال|ر\.?س', str(a.get('currency') or ''), re.I) else 'SDG'
    if a.get('sender'):
        # Owner (13 Dec 2026): «يسجل حوالة تانية … المبلغ جنيه ٤٣٠٠٠٠٠» with no rates — record it; its profit waits for the rates.
        if amount is None and (sell is None or buy is None):
            return 'اكتب مبلغ التحويل (أو سعر البيع وسعر الشراء).'
    elif sell is None and buy is None and amount is None:
        return 'اكتب المبلغ أو سعر البيع وسعر الشراء، مثل: «التحويل 2 مليون جنيه بسعر شراء 3100».'
    if a.get('sender'):
        mid = -int(dt.datetime.now(dt.timezone.utc).timestamp() * 1000)
        with db() as c:
            c.execute("""INSERT INTO shadrisi_entries(group_message_id,seq,kind,entry_date,sender,recipient,amount,currency,
                sell_rate,buy_rate,note) VALUES(%s,0,'transfer',%s,%s,%s,%s,%s,%s,%s,%s)""",
                      (mid, today, str(a.get('sender') or '')[:120], str(a.get('recipient') or '')[:120], amount,
                       currency, sell, buy, ('سجله ' + actor)[:120]))
        e = {'sender': a.get('sender'), 'recipient': a.get('recipient'), 'amount': amount, 'currency': currency,
             'sell_rate': sell, 'buy_rate': buy}
    else:
        try:
            sync()
        except Exception as exc:
            print('SHADRISI_SYNC', type(exc).__name__, str(exc)[:160], flush=True)
        with db() as c:
            row = None
            name = str(a.get('recipient') or a.get('party') or '').strip()
            if name:
                # Owner (14 Dec 2026): rates «لمرتضى» kept landing on نعيم العوض's transfer — a named transfer is found
                # by that name (spelling-tolerant: ى/ي، ة/ه، أ/إ/آ/ا), never the latest one.
                want = [w for w in _norm_name(name).split() if len(w) >= 3][:3]
                cand = c.execute("""SELECT * FROM shadrisi_entries WHERE kind='transfer' AND entry_date >= %s
                    ORDER BY (entry_date=%s) DESC, (sell_rate IS NULL OR buy_rate IS NULL OR amount IS NULL) DESC,
                    group_message_id DESC, seq DESC""", (today - dt.timedelta(days=60), today)).fetchall()
                hits = [r for r in cand if want and all(w in _norm_name((r['recipient'] or '') + ' ' + (r['sender'] or ''))
                                                         for w in want[:2])]
                if amount is not None and len(hits) > 1:
                    hits = [r for r in hits if r['amount'] == amount] or hits
                if not hits:
                    return f'ما لقيت تحويلًا باسم «{name}». اكتب المحول والمحول إليه والمبلغ لتسجيله كتحويل جديد.'
                row = hits[0]
            if row is None:
                row = c.execute("""SELECT * FROM shadrisi_entries WHERE kind='transfer'
                ORDER BY (entry_date=%s) DESC, (sell_rate IS NULL OR buy_rate IS NULL OR amount IS NULL) DESC, group_message_id DESC, seq DESC
                LIMIT 1""", (today,)).fetchone()
            if not row or (row['entry_date'] != today and row['sell_rate'] is not None and row['amount'] is not None):
                return ('ما لقيت تحويلًا جديدًا من قروب «تحاويل شدرة» عند رقم الوكيل. تأكد أن رقم الوكيل عضو في القروب، '
                        'أو اكتب التحويل كاملًا: المحول والمحول إليه والمبلغ وسعر البيع وسعر الشراء.')
            e = dict(row)
            if sell is not None:
                e['sell_rate'] = sell
            if buy is not None:
                e['buy_rate'] = buy
            if amount is not None:
                e['amount'], e['currency'] = amount, currency
            c.execute('UPDATE shadrisi_entries SET sell_rate=%s, buy_rate=%s, amount=%s, currency=%s, note=%s WHERE id=%s',
                      (e['sell_rate'], e['buy_rate'], e['amount'], e['currency'] or '', ('عدّله ' + actor)[:120], row['id']))
    unit, total = profit(e)
    return (f"✅ سجلت التحويل: {e.get('sender') or '-'} ← {e.get('recipient') or '-'}، {_amounts(e)}، "
            f"سعر البيع {_m(e.get('sell_rate')) or '؟'}، سعر الشراء {_m(e.get('buy_rate')) or '؟'}، "
            + (f"الربح {_m(total)} جنيه = {_m((total / Decimal(e['sell_rate'])).quantize(Decimal('0.01')))} ريال" if total is not None else f"الربح {_m(unit) or '؟'} جنيه للريال (المبلغ ناقص)") + '.')


def sale_sdg(r):
    """Pounds for a riyal sale = riyals × sale rate (owner, 13 Dec 2026: «يسجل اجمالي المبلغ جنيه»)."""
    if r.get('amount') is None or r.get('rate') is None:
        return None
    if str(r.get('currency') or 'SAR').upper() == 'SDG':
        return Decimal(r['amount'])
    return (Decimal(r['amount']) * Decimal(r['rate'])).quantize(Decimal('0.01'))


def _day(value):
    v = str(value or '').strip().translate(str.maketrans('٠١٢٣٤٥٦٧٨٩', '0123456789'))
    today = dt.datetime.now(RIYADH).date()
    if not v or re.search(r'اليوم|today', v):
        return today
    if re.search(r'امس|أمس|yesterday', v):
        return today - dt.timedelta(days=1)
    m = re.search(r'(\d{4})[-/](\d{1,2})[-/](\d{1,2})', v) or re.search(r'(\d{1,2})[-/](\d{1,2})[-/](\d{4})', v)
    if m:
        a, b, c = (int(x) for x in m.groups())
        try:
            return dt.date(a, b, c) if a > 31 else dt.date(c, b, a)
        except ValueError:
            return None
    return None


def cancel_entry(a, actor=''):
    """Owner, 14 Dec 2026: «القيد باسم فهد مكرر الغي واحد من القيدين». The entry is set aside (kind 'none', note kept) —
    never deleted — so it leaves the statement and can be restored from the database."""
    from app.storage import db
    init()
    name = str(a.get('recipient') or a.get('party') or a.get('sender') or '').strip()
    if not name:
        return 'اكتب اسمًا من القيد اللي تبي تلغيه.'
    kinds = [a['kind']] if a.get('kind') in ('sale', 'transfer', 'payment') else ['sale', 'transfer', 'payment']
    amount = num(a.get('amount'))
    with db() as c:
        rows = c.execute("""SELECT * FROM shadrisi_entries WHERE kind = ANY(%s)
            AND (COALESCE(recipient,'') ILIKE %s OR COALESCE(party,'') ILIKE %s OR COALESCE(sender,'') ILIKE %s)
            AND (%s::numeric IS NULL OR amount = %s::numeric) ORDER BY entry_date DESC, id DESC LIMIT 20""",
                         (kinds, f'%{name}%', f'%{name}%', f'%{name}%', amount, amount)).fetchall()
        if not rows:
            return f'ما لقيت قيد فيه «{name}».'
        # the incomplete one (no sender / no rates) goes first, then the newest
        rows = sorted(rows, key=lambda r: (bool(r['sender']) + (r['sell_rate'] is not None) + (r['buy_rate'] is not None)
                                           + (r['rate'] is not None), -r['id']))
        r = rows[0]
        c.execute("""UPDATE shadrisi_entries SET kind='none', note=%s WHERE id=%s""",
                  ((f"ملغى ({r['kind']}) بطلب {actor} — " + str(r['note'] or ''))[:300], r['id']))
    left = len(rows) - 1
    who = r['recipient'] or r['party'] or '-'
    return (f"✅ ألغيت قيد {('التحويل' if r['kind'] == 'transfer' else 'البيع' if r['kind'] == 'sale' else 'السداد')} "
            f"{r['entry_date']}: {r['sender'] or '-'} ← {who}، {_m(r['amount'])} {r['currency'] or ''}. "
            + (f"باقي {left} قيد بنفس الاسم في الكشف." if left else 'ما بقي قيد آخر بنفس الاسم.'))


def record_sale(a, actor=''):
    """Manager's own riyal sale (owner, 13 Dec 2026: «سجل بيع ٥ الف ريال راشد النصري بسعر ٣١٤٠ بتاريخ اليوم»)."""
    from app.storage import db
    init()
    party = str(a.get('party') or a.get('recipient') or '').strip()
    amount, rate = num(a.get('amount')), num(a.get('rate') or a.get('sell_rate'))
    paid = num(a.get('paid'))
    day = _day(a.get('date'))
    missing = [n for n, v in (('اسم المشتري', party), ('المبلغ بالريال', amount), ('سعر البيع', rate)) if not v]
    if missing:
        return 'لتسجيل البيع اكتب: ' + '، '.join(missing) + ' — مثل «سجل بيع 5 آلاف ريال لراشد النصري بسعر 3140».'
    if day is None:
        return 'التاريخ غير واضح؛ اكتبه مثل 2026-12-13 أو «اليوم».'
    currency = 'SDG' if re.search(r'sdg|جنيه', str(a.get('currency') or ''), re.I) else 'SAR'
    mid = -int(dt.datetime.now(dt.timezone.utc).timestamp() * 1000)
    with db() as c:
        c.execute("""INSERT INTO shadrisi_entries(group_message_id,seq,kind,entry_date,party,rate,amount,currency,paid,note)
            VALUES(%s,0,'sale',%s,%s,%s,%s,%s,%s,%s)""",
                  (mid, day, party[:120], rate, amount, currency, paid, ('سجله ' + actor)[:120]))
    e = {'amount': amount, 'rate': rate, 'currency': currency}
    sdg = sale_sdg(e)
    rest = (amount - (paid or 0)) if currency == 'SAR' else None
    return (f"✅ سجلت البيع بتاريخ {day}: {party}، {_m(amount)} {'ريال' if currency == 'SAR' else 'جنيه'} بسعر {_m(rate)} "
            f"= إجمالي {_m(sdg)} جنيه" + (f"، المسدد {_m(paid)} والباقي {_m(rest)} ريال" if paid is not None else '') + '.')


def _amounts(e):
    sar = sar_amount(e)
    if e.get('amount') is None:
        return 'المبلغ غير مكتوب'
    if str(e.get('currency') or '').upper() == 'SAR':
        return f"المبلغ {_m(e['amount'])} ريال"
    return f"المبلغ {_m(e['amount'])} جنيه = {_m(sar) or '؟'} ريال"


def split(total):
    """[(name, amount)]: half to محمد عبدالعزيز, the rest equally to the three others; cents add up to the total."""
    total = Decimal(total or 0).quantize(Decimal('0.01'))
    owner = (total * OWNER_SHARE[1]).quantize(Decimal('0.01'), ROUND_HALF_UP)
    each = ((total - owner) / len(OTHERS)).quantize(Decimal('0.01'), ROUND_HALF_UP)
    out = [(OWNER_SHARE[0], owner)] + [(n, each) for n in OTHERS]
    out[-1] = (out[-1][0], total - owner - each * (len(OTHERS) - 1))
    return out


def _parties(text):
    """«فهد وامل وايه» → the partners named; nothing named → the three partners (not محمد عبدالعزيز)."""
    f = _fold(text or '')
    keys = {'أمل عبدالعزيز': ('امل',), 'فهد عبدالعزيز': ('فهد',), 'آية محمد عوض': ('ايه', 'ايه', 'اية', 'ايه محمد')}
    hit = [n for n, ks in keys.items() if any(k in f for k in ks)]
    if 'محمد عبدالعزيز' in (text or '') and 'محمد عوض' not in (text or ''):
        hit = [OWNER_SHARE[0]] + hit
    return hit or list(OTHERS)


def deduct(a, actor=''):
    """Owner (16 Dec 2026): «خلي أمجد يخصم 134000 من أرباح أمس من أرباح فهد وأمل وآية ويرسل الكشف» — a deduction from the
    day's profit, in Sudanese pounds, shared equally by the partners named; the statement shows it and the net shares."""
    from app.storage import db
    init()
    amount = num(a.get('amount'))
    if not amount or amount <= 0:
        return 'اذكر مبلغ الخصم بالجنيه.'
    day = _date(a.get('date')) if a.get('date') else None
    day = day or (dt.datetime.now(RIYADH).date() - dt.timedelta(days=1))
    parties = _parties(a.get('party') or a.get('note') or '')
    with db() as c:
        c.execute('INSERT INTO shadrisi_deductions(entry_date,amount,parties,note,created_by) VALUES(%s,%s,%s,%s,%s)',
                  (day, amount, '|'.join(parties), str(a.get('note') or '')[:300], actor[:80]))
    each = (Decimal(amount) / len(parties)).quantize(Decimal('0.01'))
    return (f"✂️ سجلت خصم {_m(amount)} جنيه من أرباح {day} على {'، '.join(parties)} ({_m(each)} جنيه لكل واحد). "
            'الكشف يظهر الخصم وصافي نصيب كل شريك.')


def _date(text):
    t = str(text or '').strip()
    if t in ('امس', 'أمس', 'yesterday'):
        return dt.datetime.now(RIYADH).date() - dt.timedelta(days=1)
    if t in ('اليوم', 'today'):
        return dt.datetime.now(RIYADH).date()
    for fmt in ('%Y-%m-%d', '%d/%m/%Y', '%d-%m-%Y', '%d/%m'):
        try:
            d = dt.datetime.strptime(t, fmt).date()
            return d.replace(year=dt.datetime.now(RIYADH).year) if fmt == '%d/%m' else d
        except ValueError:
            pass
    return None


def net_split(s):
    """[(name, pounds, riyals)] after the month's deductions (each split equally on its partners; riyals at that
    day's profit rate, or the month's)."""
    base = [[n, v, r] for (n, v), (_, r) in zip(split(s['profit']), split(s.get('profit_sar') or 0))]
    month_rate = (Decimal(s['profit']) / Decimal(s['profit_sar'])) if s.get('profit') and s.get('profit_sar') else None
    for d in s.get('deductions') or []:
        day_t = [t for t in s['transfers'] if t['entry_date'] == d['entry_date'] and t['profit'] and t.get('profit_sar')]
        rate = (sum(t['profit'] for t in day_t) / sum(t['profit_sar'] for t in day_t)) if day_t else month_rate
        names = [n for n in str(d['parties']).split('|') if n]
        each = (Decimal(d['amount']) / len(names)).quantize(Decimal('0.01'))
        for row in base:
            if row[0] in names:
                row[1] = Decimal(row[1]) - each
                if rate:
                    row[2] = (Decimal(row[2]) - each / rate).quantize(Decimal('0.01'))
    return [tuple(r) for r in base]


def deductions_text(s):
    return '\n'.join(f"✂️ خصم {_m(d['amount'])} جنيه من أرباح {d['entry_date']} على {'، '.join(str(d['parties']).split('|'))}"
                     + (f" ({d['note']})" if d.get('note') else '') for d in s.get('deductions') or [])


def statement(month_text=''):
    from app.storage import db
    init()
    start, end = _period(month_text)
    with db() as c:
        rows = [dict(r) for r in c.execute('''SELECT * FROM shadrisi_entries WHERE kind<>'none' AND entry_date>=%s AND entry_date<%s
            ORDER BY entry_date, group_message_id, seq''', (start, end)).fetchall()]
        # Owner (14 Dec 2026): «كم سعر البيع اليوم حسب ابوعوض» — أمجد did not see the rate he recorded.
        _rate_init(c)
        rate_today = c.execute('SELECT * FROM shadrisi_rate WHERE day=%s', (dt.datetime.now(RIYADH).date(),)).fetchone()
        rate_today = dict(rate_today) if rate_today else None
    sales = [r for r in rows if r['kind'] == 'sale']
    payments = [r for r in rows if r['kind'] == 'payment']
    transfers = [r for r in rows if r['kind'] == 'transfer']
    sold = sum((r['amount'] or 0) for r in sales)
    for r in sales:
        r['sdg'] = sale_sdg(r)
    paid = sum((r['paid'] or 0) for r in sales) + sum((r['amount'] or 0) for r in payments)
    for t in transfers:
        t['unit_profit'], t['profit'] = profit(t)
        t['sar'] = sar_amount(t)
        # Profit in riyals = pounds profit ÷ sell rate (= pounds ÷ buy − pounds ÷ sell), owner 13 Dec 2026.
        t['profit_sar'] = ((t['profit'] / Decimal(t['sell_rate'])).quantize(Decimal('0.01'))
                           if t['profit'] is not None and t.get('sell_rate') else None)
        t['sdg'] = t['amount'] if str(t.get('currency') or '').upper() != 'SAR' else (
            t['amount'] * t['buy_rate'] if t.get('amount') is not None and t.get('buy_rate') else None)
    with db() as c:
        deductions = c.execute('''SELECT * FROM shadrisi_deductions WHERE NOT cancelled AND entry_date>=%s AND entry_date<%s
            ORDER BY entry_date, id''', (start, end)).fetchall()
    return {'month': start.strftime('%Y-%m'), 'deductions': deductions, 'deducted': sum(Decimal(d['amount']) for d in deductions), 'sales': sales, 'payments': payments, 'transfers': transfers, 'rate_today': rate_today,
            'sold': Decimal(sold), 'sold_sdg': sum((r['sdg'] or 0) for r in sales), 'paid': Decimal(paid), 'remaining': Decimal(sold) - Decimal(paid),
            'profit': sum((t['profit'] or 0) for t in transfers), 'profit_sar': sum((t['profit_sar'] or 0) for t in transfers),
            'transfer_sdg': sum((t['sdg'] or 0) for t in transfers),
            # Owner (13 Dec 2026): transfers are paid out of the pounds sold — the pound balance left.
            'balance_sdg': sum((r['sdg'] or 0) for r in sales) - sum((t['sdg'] or 0) for t in transfers), 'transfer_sar': sum((t['sar'] or 0) for t in transfers),
            'incomplete': sum(1 for r in sales if r['rate'] is None or r['amount'] is None)
                          + sum(1 for t in transfers if t['profit'] is None)}


def _m(v):
    return '' if v is None else f'{Decimal(v):,.2f}'.rstrip('0').rstrip('.')


def customers():
    """Owner, 14 Dec 2026: «مرتضى عندو حوالات حولناها ليهو جنيه بقيمة 7 الف ريال، سدد لينا منها 5 الف، والباقي عليهو 2 الف
    ريال». Per customer, all time, in riyals: what we transferred to him (riyal value of each transfer, as in the statement)
    − what he paid back (his receipts in the groups)."""
    from app.storage import db
    init()
    with db() as c:
        rows = [dict(r) for r in c.execute("""SELECT * FROM shadrisi_entries WHERE kind IN ('transfer','payment')
            ORDER BY entry_date, id""").fetchall()]
    book, order = {}, []

    def key(name):
        words = [w for w in _norm_name(name).split() if len(w) >= 2]
        return ' '.join(words[:2]) if words else ''

    def find(name):
        k = key(name)
        if not k:
            return None
        if k in book:
            return k
        for x in order:  # the payer may be the one who asked for the transfer (its sender)
            if k in book[x]['aliases']:
                return x
        first = k.split()[0]
        hits = [x for x in order if x.split()[0] == first]
        return hits[0] if len(hits) == 1 else None

    for r in rows:
        if r['kind'] != 'transfer':
            continue
        k = key(r['recipient'] or '') or key(r['sender'] or '') or 'بدون اسم'
        if k not in book:
            book[k] = {'name': r['recipient'] or r['sender'] or 'بدون اسم', 'transfers': 0, 'due': Decimal(0), 'paid': Decimal(0),
                       'receipts': 0, 'no_rate': 0, 'rates': [], 'aliases': set()}
            order.append(k)
        b = book[k]
        b['transfers'] += 1
        if r.get('sender'):
            b['aliases'].add(key(r['sender']))
        sar = sar_amount(r)
        if sar is None:
            b['no_rate'] += 1
        else:
            b['due'] += sar
        if r.get('buy_rate'):
            b['rates'].append(Decimal(r['buy_rate']))
    unmatched = []
    for r in rows:
        if r['kind'] != 'payment' or r.get('amount') is None:
            continue
        k = find(r['party'] or '')
        if k is None:
            unmatched.append(r)
            continue
        b = book[k]
        amt = Decimal(r['amount'])
        if str(r.get('currency') or 'SAR').upper() == 'SDG':
            if not b['rates']:
                unmatched.append(r)
                continue
            amt = amt / b['rates'][-1]
        b['paid'] += amt
        b['receipts'] += 1
    out = []
    for k in order:
        b = book[k]
        q = Decimal('0.01')
        out.append({'name': b['name'], 'transfers': b['transfers'], 'no_rate': b['no_rate'], 'receipts': b['receipts'],
                    'due': b['due'].quantize(q), 'paid': b['paid'].quantize(q), 'rest': (b['due'] - b['paid']).quantize(q)})
    return {'customers': out, 'unmatched': unmatched}


def customers_text(cs=None):
    cs = cs or customers()
    if not cs['customers'] and not cs['unmatched']:
        return 'ما في تحاويل للعملاء مسجلة للحين.'
    lines = ['👥 حسابات العملاء (بالريال) — المحوّل لهم − المسدد منهم:']
    for b in cs['customers']:
        lines.append(f"• {b['name']}: حوّلنا له {_m(b['due'])} ريال ({b['transfers']} حوالة) — سدد {_m(b['paid'])} ريال "
                     f"({b['receipts']} إيصال) — الباقي عليه {_m(b['rest'])} ريال"
                     + (f" ⚠️ {b['no_rate']} حوالة بدون سعر شراء لم تُحسب" if b['no_rate'] else ''))
    tot = sum((b['rest'] for b in cs['customers']), Decimal(0))
    lines.append(f"إجمالي الباقي على العملاء: {_m(tot)} ريال")
    for p in cs['unmatched'][:10]:
        lines.append(f"⚠️ إيصال بدون عميل مطابق: {p['entry_date']} {p['party'] or '-'} {_m(p['amount'])} {p['currency'] or ''} — حدّد صاحبه")
    return '\n'.join(lines)


def text(s):
    rt = s.get('rate_today') or {}
    lines = [f"📒 كشف حسابات الشدريسي — {s['month']}",
             (f"💱 سعر الريال اليوم حسب أبو عوض: {_m(rt['rate'])} جنيه ({rt.get('answer') or ''})" if rt.get('rate') is not None
              else ('💱 سعر اليوم: سألنا أبو عوض ولم يرد بعد' if rt.get('last_asked_at') else '💱 سعر اليوم: لم يُسأل أبو عوض بعد')),
             f"المبيعات: {len(s['sales'])} عملية — المباع {_m(s['sold'])} ريال = {_m(s.get('sold_sdg'))} جنيه، المسدد {_m(s['paid'])}، الباقي {_m(s['remaining'])}"]
    for r in s['sales'][-10:]:
        rest = (r['amount'] or 0) - (r['paid'] or 0) if r['amount'] is not None else None
        lines.append(f"• {r['entry_date']} {r['party'] or '-'}: سعر {_m(r['rate']) or '؟'} — مباع {_m(r['amount']) or '؟'} "
                     f"{r['currency']} = {_m(r.get('sdg')) or '؟'} جنيه — مسدد {_m(r['paid']) or 0} — باقي {_m(rest) or '؟'}")
    if s['payments']:
        lines.append(f"سدادات لاحقة: {len(s['payments'])} بمجموع {_m(sum((p['amount'] or 0) for p in s['payments']))}")
    try:
        lines.append(customers_text())
    except Exception as exc:
        print('SHADRISI_CUSTOMERS', type(exc).__name__, str(exc)[:120], flush=True)
    lines.append(f"التحاويل: {len(s['transfers'])} — المحوّل {_m(s['transfer_sdg'])} جنيه = {_m(s['transfer_sar'])} ريال — "
                 f"الربح {_m(s['profit'])} جنيه = {_m(s.get('profit_sar'))} ريال")
    for t in s['transfers'][-10:]:
        lines.append(f"• {t['entry_date']} {t['sender'] or '-'} ← {t['recipient'] or '-'}: {_m(t['sdg']) or '؟'} جنيه = "
                     f"{_m(t['sar']) or '؟'} ريال — بيع {_m(t['sell_rate']) or '؟'} شراء {_m(t['buy_rate']) or '؟'} — "
                     f"ربح {_m(t['profit']) or '؟'} جنيه = {_m(t.get('profit_sar')) or '؟'} ريال")
    lines.append(f"رصيد الجنيه: المباع {_m(s.get('sold_sdg'))} − المحوّل {_m(s['transfer_sdg'])} = الباقي {_m(s.get('balance_sdg'))} جنيه")
    if s.get('deductions'):
        lines.append(deductions_text(s))
        lines.append(f"صافي الربح بعد الخصم: {_m(Decimal(s['profit']) - s['deducted'])} جنيه")
    lines.append('توزيع الأرباح' + (' بعد الخصم' if s.get('deductions') else '') + ': ' + '، '.join(
        f'{n} {_m(v)} جنيه = {_m(r)} ريال' for n, v, r in net_split(s)))
    if s['incomplete']:
        lines.append(f"⚠️ {s['incomplete']} قيد ناقص رقم (السعر أو المبلغ غير مكتوب)؛ ربحه غير محسوب في الإجمالي.")
    return '\n'.join(lines)


def pdf(s):
    import arabic_reshaper
    from bidi.algorithm import get_display
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfgen import canvas
    from app import finance_claim_pdf as base
    base._fonts()
    font, bold = base._FONT, base._BOLD
    width, height = landscape(A4)
    margin, out = 28, BytesIO()
    doc = canvas.Canvas(out, pagesize=landscape(A4))
    doc.setTitle('Shadrisi statement')
    ink, pale, border = colors.HexColor('#17354b'), colors.HexColor('#f0f6f7'), colors.HexColor('#d9e3e7')

    def ar(v):
        return get_display(arabic_reshaper.reshape(str(v if v is not None else '')))

    state = {'y': 0}

    def title():
        doc.setFillColor(ink)
        doc.setFont(bold, 15)
        doc.drawRightString(width - margin, height - 40, ar(f"كشف حسابات تحاويل الشدريسي — {s['month']}"))
        doc.setFont(font, 8)
        doc.drawString(margin, height - 40, ar('صدر ' + dt.datetime.now(RIYADH).strftime('%Y-%m-%d %H:%M')))
        state['y'] = height - 70

    def table(heads, rows, weights):
        unit = (width - 2 * margin) / sum(weights)
        widths = [w * unit for w in weights]

        def line(cells, face, fill):
            if state['y'] < 50:
                doc.showPage()
                title()
            x = width - margin
            for w, cell in zip(widths, cells):
                x -= w
                if fill is not None:
                    doc.setFillColor(fill)
                    doc.rect(x, state['y'] - 5, w, 18, stroke=0, fill=1)
                doc.setStrokeColor(border)
                doc.rect(x, state['y'] - 5, w, 18, stroke=1, fill=0)
                doc.setFillColor(ink)
                t, size = ar(cell), 9
                while size > 5 and pdfmetrics.stringWidth(t, face, size) > w - 6:
                    size -= 0.5
                doc.setFont(face, size)
                doc.drawCentredString(x + w / 2, state['y'], t)
            state['y'] -= 18
        line(heads, bold, pale)
        for r in rows:
            line(r, font, None)
        state['y'] -= 10

    def say(t, face=bold):
        if state['y'] < 50:
            doc.showPage()
            title()
        doc.setFont(face, 11)
        doc.setFillColor(ink)
        doc.drawRightString(width - margin, state['y'], ar(t))
        state['y'] -= 18

    title()
    say('مبيعات الريال مقابل الجنيه السوداني (قروب حسابات الشدريسي)')
    table(['#', 'التاريخ', 'المشتري', 'سعر البيع', 'المبلغ المباع', 'العملة', 'الإجمالي جنيه', 'المسدد', 'الباقي'],
          [[i, r['entry_date'], r['party'] or '-', _m(r['rate']), _m(r['amount']), r['currency'], _m(r.get('sdg')),
            _m(r['paid']) or '0', _m((r['amount'] or 0) - (r['paid'] or 0)) if r['amount'] is not None else '']
           for i, r in enumerate(s['sales'], 1)], [0.5, 1.3, 2, 1.1, 1.4, 0.7, 1.7, 1.3, 1.3])
    if s['payments']:
        table(['#', 'التاريخ', 'الجهة', 'سداد لاحق', 'العملة'],
              [[i, p['entry_date'], p['party'] or '-', _m(p['amount']), p['currency']] for i, p in enumerate(s['payments'], 1)],
              [0.5, 1.3, 2.5, 1.5, 0.8])
    say(f"إجمالي المباع {_m(s['sold'])} ريال = {_m(s.get('sold_sdg'))} جنيه — المسدد {_m(s['paid'])} — الباقي {_m(s['remaining'])}")
    state['y'] -= 8
    say('التحاويل (قروب تحاويل شدرة) — الريال = الجنيه ÷ سعر الشراء، والربح = (سعر البيع − سعر الشراء) × الريال')
    table(['#', 'التاريخ', 'المحول', 'المحول إليه', 'المبلغ جنيه', 'المبلغ ريال', 'سعر البيع', 'سعر الشراء', 'الربح جنيه', 'الربح ريال'],
          [[i, t['entry_date'], t['sender'] or '-', t['recipient'] or '-', _m(t['sdg']), _m(t['sar']), _m(t['sell_rate']),
            _m(t['buy_rate']), _m(t['profit']), _m(t.get('profit_sar'))] for i, t in enumerate(s['transfers'], 1)],
          [0.5, 1.2, 1.7, 1.7, 1.5, 1.2, 1.0, 1.0, 1.3, 1.1])
    say(f"إجمالي المحوّل: {_m(s['transfer_sdg'])} جنيه = {_m(s['transfer_sar'])} ريال — إجمالي الربح: {_m(s['profit'])} جنيه = "
        f"{_m(s.get('profit_sar'))} ريال")
    say(f"رصيد الجنيه: إجمالي المباع {_m(s.get('sold_sdg'))} − إجمالي المحوّل {_m(s['transfer_sdg'])} = الباقي {_m(s.get('balance_sdg'))} جنيه")
    if s.get('deductions'):
        for line in deductions_text(s).split('\n'):
            say(line)
        say(f"صافي الربح بعد الخصم: {_m(Decimal(s['profit']) - s['deducted'])} جنيه")
    table(['الشريك', 'النسبة', 'نصيبه (جنيه)', 'نصيبه (ريال)'],
          [[n, '50%' if i == 0 else 'ثلث النصف الباقي', _m(v), _m(r)]
           for i, (n, v, r) in enumerate(net_split(s))], [2.5, 2, 1.8, 1.6])
    if s['incomplete']:
        say(f"تنبيه: {s['incomplete']} قيد ناقص رقم في الرسالة الأصلية.", font)
    doc.save()
    return out.getvalue()


def report(month_text='', model=None):
    """Sync the new group messages, then the statement as text for the manager."""
    try:
        request_read()
    except Exception as exc:
        print('SHADRISI_READ_REQUEST', type(exc).__name__, str(exc)[:120], flush=True)
    try:
        read, stored = sync(model=model)
        head = f'قرأت {read} رسالة جديدة وسجلت {stored} قيد.\n' if read else ''
    except Exception as exc:
        head = f'⚠️ تعذر قراءة الرسائل الجديدة الآن ({type(exc).__name__})؛ الكشف من القيود المسجلة.\n'
    s = statement(month_text)
    if not (s['sales'] or s['payments'] or s['transfers']):
        return head + (f"لا توجد قيود للشدريسي في {s['month']}. أقرأ القروبات من واتساب ويب على جهاز العمل كل 10 دقائق، "
                       'فلازم برنامج جهاز العمل شغال وواتساب ويب مسجّل برقم الوكيل.')
    return head + text(s)


def statement_group():
    """(conversation_id, name, note): the «حسابات تحاويل الشدريسي» group from the agent's WhatsApp groups, plus the groups
    already seen in stored group messages (a group the agent administers is there even if the inbox list misses it)."""
    from app import statement_groups
    from app.storage import db
    from app.transport_desk import run_async
    found, err = [], ''
    try:
        found = list(run_async(statement_groups.groups, timeout=60))
    except Exception as exc:
        err = type(exc).__name__
    try:
        with db() as c:
            found += [(r['conversation_id'], r['group_name']) for r in c.execute(
                """SELECT DISTINCT ON (conversation_id) conversation_id, group_name FROM whatsapp_group_messages
                   WHERE group_name ~* 'شدري|شدره|شدرة|shad' ORDER BY conversation_id, id DESC""").fetchall()]
    except Exception as exc:
        err = err or type(exc).__name__
    hits = {}
    for cid, name in found:
        if cid and group_kind(name) == 'statement':
            hits[cid] = name
    if len(hits) == 1:
        cid, name = next(iter(hits.items()))
        return cid, name, ''
    seen = sorted({n for _, n in found if n and SOURCE.search(_fold(n))})
    if hits:
        return None, '', 'فيه أكثر من قروب يطابق «حسابات تحاويل الشدريسي»: ' + '، '.join(f'«{n}»' for n in hits.values())
    return None, '', ('ما لقيت قروب «حسابات تحاويل الشدريسي» عند رقم الوكيل'
                      + (f' (تعذر قراءة قائمة القروبات: {err})' if err else '') + '. '
                      + ('قروبات الشدريسي الظاهرة للوكيل: ' + '، '.join(f'«{n}»' for n in seen) + '. ' if seen else '')
                      + 'مزود واتساب الوكيل (Zernio) ما يعرض حاليًا أي قروب لرقم الوكيل، فالقراءة من القروبات والإرسال لها متوقفان حتى يظهر القروب عنده.')


def prepare_send(month_text, make_code):
    """Statement PDF → «حسابات تحاويل الشدريسي»: returns the «نفذ» text; nothing is sent here.
    Owner, 16 Dec 2026: the statement goes to the group only, so his own chat gets the confirmation, not the statement."""
    body = report(month_text)
    s = statement(month_text)
    if not (s['sales'] or s['payments'] or s['transfers']):
        return body
    warning = body.split('\n', 1)[0] + '\n' if body.startswith('⚠️') else ''
    code = make_code({'tool': 'shadrisi_send', 'month': s['month'], 'group': statement_target()})
    return warning + f"📤 كشف الشدريسي لشهر {s['month']} جاهز PDF لقروب «{statement_target()}».\nللإرسال اكتب: نفذ {code}"


DEFERRED = 'الكشف في دور الإرسال لقروب السكرتارية'


def post_to_group(s):
    """Queue the statement PDF in «حسابات تحاويل الشدريسي» through WhatsApp Web on the work computer (the agent's
    number). Returns (task id or None, error). A failed post only alerts the owner (post_failed)."""
    from app import agent_runner
    import base64
    # Owner, 16 Dec 2026: «أمجد يرسل كشف الحساب PDF فقط للقروب وما يرسل الكشف كتابة».
    from app import secretary_group
    if secretary_group.enabled():
        name, data = f"كشف الشدريسي {s['month']}.pdf", base64.b64encode(pdf(s)).decode()
        # 30 Dec 2026: a statement queued directly was dropped for good when WhatsApp Web failed, and nobody was told. It
        # always goes through the outbox now: sent once the group is verified, retried when nothing left, reported if it fails.
        if secretary_group.defer_file(name, data):
            return None, DEFERRED
        return None, 'قروب السكرتارية لم يُتحقق منه بعد؛ لم يُرسل الكشف.'
    tid, err = agent_runner.create_task('wa_group_post', {
        'group': STATEMENT_GROUP, 'text': '', 'purpose': 'shadrisi', 'file_name': f"كشف الشدريسي {s['month']}.pdf",
        'file_b64': base64.b64encode(pdf(s)).decode()}, 'تلقائي')
    return tid, err


FAILED_NOTE = (f'⚠️ أمجد: ما تأكد إرسال كشف الشدريسي PDF في قروب «{STATEMENT_GROUP}». تأكد أن جهاز العمل شغال وواتساب ويب '
               'مفتوح برقم الوكيل، وراجع القروب، وإذا ما وصل اكتب: امجد ارسل الكشف للقروب')


def post_failed():
    """WhatsApp Web could not post the statement: a short alert to the owner, never the statement itself
    (owner, 16 Dec 2026: «يرسل كشف الحساب PDF إلى القروب وما يرسل في رقمي الخاص»)."""
    try:
        from app.owner_briefing import deliver
        from app.transport_desk import run_async
        run_async(lambda: deliver(FAILED_NOTE), timeout=60)
    except Exception as exc:
        print('SHADRISI_POST_FAILED', type(exc).__name__, str(exc)[:160], flush=True)


def execute(action):
    s = statement(action['month'])
    tid, err = post_to_group(s)
    if not tid and err == DEFERRED:
        return (f"⏳ كشف الشدريسي لشهر {s['month']} جاهز في دور الإرسال لقروب «{statement_target()}». "
                'يرسله جهاز العمل PDF تلقائيًا خلال دقائق بعد التأكد من القروب، بدون رمز جديد. إذا ما وصل، ينزل تنبيه في القروب.')
    if not tid:
        return f"⚠️ ما قدرت أجهز إرسال الكشف للقروب ({err}). ما أُرسل شيء."
    return (f"✅ أمجد بيرسل كشف الشدريسي لشهر {s['month']} PDF في قروب «{statement_target()}» من واتساب ويب على جهاز العمل (مهمة {tid}). "
            'إذا ما قدر، يوصلك تنبيه.')


def daily():
    """22:00 Riyadh: this month's statement to «حسابات تحاويل الشدريسي» once per day (WhatsApp Web on the work
    computer). The owner gets only a short alert when that fails. Returns that note, else ''."""
    from app.storage import db
    init()
    today = dt.datetime.now(RIYADH).date()
    with db() as c:
        if not c.execute("INSERT INTO shadrisi_daily(day,outcome) VALUES(%s,'started') ON CONFLICT(day) DO NOTHING RETURNING day",
                         (today,)).fetchone():
            return ''                                   # already done today (restart or second replica)
    try:
        sync()
    except Exception as exc:
        print('SHADRISI_SYNC', type(exc).__name__, str(exc)[:160], flush=True)
    s = statement(today.strftime('%Y-%m'))

    def done(outcome, note=''):
        with db() as c:
            c.execute('UPDATE shadrisi_daily SET outcome=%s, sent_at=NOW() WHERE day=%s', (outcome[:200], today))
        return note
    if not (s['sales'] or s['payments'] or s['transfers']):
        return done('empty')
    # Owner (16 Dec 2026): PDF to the group only, nothing to his own number (replaces 13 Dec «يرسل لي انا»).
    tid, err = post_to_group(s)
    print('SHADRISI_DAILY_SENT', tid or err, flush=True)
    return done(str(tid or err), '' if tid or err == DEFERRED else FAILED_NOTE)


READ_EVERY = dt.timedelta(minutes=int(os.getenv('SHADRISI_READ_MINUTES', '10')))


def request_read(force=False):
    """Queue one read-only WhatsApp Web read of the two source groups, unless one is pending or ran recently."""
    from app import agent_runner
    from app.storage import db
    with db() as c:
        busy = c.execute("""SELECT 1 FROM runner_tasks WHERE kind='wa_group_read' AND params_json LIKE %s AND (status IN ('queued','running')
            OR (%s = FALSE AND created_at > NOW() - %s)) LIMIT 1""", ('%حسابات الشدريسي%', force, READ_EVERY)).fetchone()
    if busy:
        return None
    from app.amjad_replies import REPLY_GROUPS
    from app import secretary_group
    groups = list(READ_GROUPS) + list(WATCH_GROUPS)
    if secretary_group.enabled():
        groups = [secretary_group.TITLE if g == secretary_group.FORMER else g for g in groups]
    tid, _ = agent_runner.create_task('wa_group_read', {'groups': groups,
                                                        'voice_groups': list(REPLY_GROUPS)}, 'تلقائي')
    return tid


META = re.compile(r'\[(\d{1,2}):(\d{2})\s*(ص|م|AM|PM|am|pm)?\s*,\s*(\d{1,2})/(\d{1,2})/(\d{4})\]\s*(.*?):\s*$')


def parse_meta(meta, now=None):
    """WhatsApp Web «[9:19 م, 13/12/2026] ابوالعيال: » → (aware datetime, sender name)."""
    now = now or dt.datetime.now(RIYADH)
    t = str(meta or '').translate(str.maketrans('٠١٢٣٤٥٦٧٨٩', '0123456789'))
    t = re.sub(r'[\u200e\u200f\u202a-\u202e\u2066-\u2069]', '', t)
    m = META.search(t)
    if not m:
        return now, ''
    hour, minute, ap, a, b, year = int(m.group(1)), int(m.group(2)), m.group(3), int(m.group(4)), int(m.group(5)), int(m.group(6))
    if ap in ('م', 'PM', 'pm') and hour < 12:
        hour += 12
    if ap in ('ص', 'AM', 'am') and hour == 12:
        hour = 0
    for day, month in ((a, b), (b, a)):
        try:
            at = dt.datetime(year, month, day, hour, minute, tzinfo=RIYADH)
        except ValueError:
            continue
        if at <= now + dt.timedelta(days=1):
            return at, m.group(7).strip()
    return now, m.group(7).strip()


def management_message_time(meta, now=None):
    """WhatsApp locales can use an Arabic comma, two-digit year, or year-first dates."""
    now = now or dt.datetime.now(RIYADH)
    t = str(meta or '').translate(str.maketrans('٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹', '01234567890123456789'))
    t = re.sub(r'[\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]', '', t)
    header = re.search(r'\[([^\]]+)\]', t)
    if not header:
        return None
    value = header.group(1)
    tm = re.search(r'(\d{1,2})\s*[:：]\s*(\d{2})\s*(ص|م|AM|PM|am|pm)?', value)
    dm = re.search(r'(?<!\d)(\d{1,4})\s*[/.-]\s*(\d{1,2})\s*[/.-]\s*(\d{1,4})(?!\d)', value)
    if not tm or not dm:
        return None
    h, mi, period = int(tm.group(1)), int(tm.group(2)), (tm.group(3) or '').lower()
    if period in ('م','pm') and h < 12:
        h += 12
    if period in ('ص','am') and h == 12:
        h = 0
    a,b,c = (int(dm.group(i)) for i in (1,2,3))
    if len(dm.group(1)) == 4:
        dates = [(a,b,c)]
    else:
        year = c + 2000 if c < 100 else c
        dates = [(year,b,a), (year,a,b)]
    values = []
    for year,month,day in dates:
        try:
            values.append(dt.datetime(year, month, day, h, mi, tzinfo=RIYADH))
        except ValueError:
            continue
    return min(values, key=lambda at: abs((now-at).total_seconds())) if values else None


def read_picture(b64, prompt=''):
    """The text of a receipt picture from WhatsApp Web (owner, 14 Dec 2026: transfers in «تحاويل شدرة» are pictures)."""
    import httpx
    key = os.getenv('ANTHROPIC_API_KEY', '')
    if not key or not b64:
        return ''
    body = {'model': MODEL, 'max_tokens': 800, 'messages': [{'role': 'user', 'content': [
        {'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/jpeg', 'data': b64}},
        {'type': 'text', 'text': prompt or 'انسخ كل النص المكتوب في هذه الصورة (إشعار تحويل بنكي غالبًا) كما هو، سطرًا بسطر: '
                                 'رقم العملية، التاريخ والوقت، المبلغ، من، إلى، اسم المرسل إليه، التعليق. بدون أي شرح.'}]}]}
    try:
        with httpx.Client(timeout=60) as client:
            r = client.post('https://api.anthropic.com/v1/messages', json=body,
                            headers={'x-api-key': key, 'anthropic-version': '2023-06-01'})
            r.raise_for_status()
        return ''.join(p.get('text', '') for p in r.json().get('content', []) if p.get('type') == 'text').strip()[:1500]
    except Exception as exc:
        print('SHADRISI_PICTURE', type(exc).__name__, str(exc)[:120], flush=True)
        return ''


def after_read(tid):
    """A finished WhatsApp Web read: store the messages as group messages (once each), then record the entries."""
    from app import group_watch, mgmt_group, secretary_group, shadra_ledger
    from app.storage import db
    collected = False
    try:
        with db() as c:
            row = c.execute("""SELECT data FROM runner_files WHERE task_id=%s AND mime='text/plain' ORDER BY id DESC LIMIT 1""",
                            (tid,)).fetchone()
            task = c.execute('SELECT params_json FROM runner_tasks WHERE id=%s', (tid,)).fetchone()
        params = json.loads((task or {}).get('params_json') or '{}')
        asked = [str(g) for g in params.get('groups') or []] if params.get('collect') else []
        every = bool(params.get('unread'))  # wa_follow: all groups with new messages go to the departments
        groups = json.loads(bytes(row['data']).decode('utf-8')) if row else []
        new = 0
        mgmt_read = 0
        secretary_read = 0
        secretary_verified = False
        targeted_secretary = any(secretary_group.is_target(g) for g in params.get('groups') or [])
        replies = []
        farm, farm_groups = 0, {}
        for g in groups if isinstance(groups, list) else []:
            name = str(g.get('group') or '')[:200]
            secretariat = secretary_group.is_target(name) and (every or any(
                secretary_group.is_target(g) for g in params.get('groups') or []))
            jid = secretary_group.observe(name, g.get('messages') or []) if secretariat else None
            if secretariat:
                secretary_read += len(g.get('messages') or [])
                secretary_verified = secretary_verified or bool(jid)
            work = any(w in name for w in READ_GROUPS)
            management = mgmt_group.enabled() and mgmt_group.is_mgmt(name) and (every or any(
                mgmt_group.is_mgmt(g) for g in params.get('groups') or []))
            marwan = shadra_ledger.is_group(name)  # the Shadra farm group (owner, 30 Dec 2026)
            if not work and not every and not management and not secretariat and not marwan and not any(w.lower() in name.lower() for w in tuple(WATCH_GROUPS) + tuple(asked)):
                continue  # only the work groups asked for (14 Dec 2026: a chat preview matched)
            if work:
                try:  # أمجد answers new messages of the transfers accounts group (owner, 15 Dec 2026)
                    from app import amjad_replies
                    if amjad_replies.is_reply_group(name):
                        ids = ['waweb:' + str(m.get('id'))[:200] for m in (g.get('messages') or []) if isinstance(m, dict) and m.get('id')]
                        with db() as c:
                            seen = {r['message_id'] for r in c.execute(
                                'SELECT message_id FROM whatsapp_group_messages WHERE message_id = ANY(%s)', (ids,)).fetchall()}
                        replies.append((name, amjad_replies.candidates(
                            name, g.get('messages') or [], seen, parse_meta, voice_retry_at=management_message_time)))
                except Exception as exc:
                    print('AMJAD_REPLY_PICK', type(exc).__name__, str(exc)[:120], flush=True)
            for m in g.get('messages') or []:
                if not isinstance(m, dict) or not m.get('id'):
                    continue
                at, who = parse_meta(m.get('meta'))
                mid = 'waweb:' + str(m['id'])[:200]
                body = str(m.get('text') or '')
                if m.get('shot') and work:  # receipt pictures matter only for أمجد's groups
                    with db() as c:
                        seen = c.execute('SELECT 1 FROM whatsapp_group_messages WHERE message_id=%s', (mid,)).fetchone()
                    if not seen:
                        pic = read_picture(m['shot'])
                        if pic:
                            body = (body + '\n' if body else '') + '[صورة إشعار تحويل]\n' + pic
                if marwan:
                    farm += 1
                    farm_groups[name] = g.get('messages') or []
                    body = shadra_ledger.enrich(m, mid)
                if management:
                    mgmt_read += 1
                mine = bool(m.get('mine')) or str(m.get('id')).startswith('true_')  # our own message is not a request
                ref = f"rf:{tid}:{m['file']}" if m.get('file') else ''  # a document the work computer downloaded
                new += bool(group_watch.store('waweb', 'waweb:' + name, name, mid, 'outgoing' if mine else 'incoming', '',
                                              who, body, int(m.get('media') or 0), at, ref))
                if jid:
                    secretary_group.receive(jid, mid, body, management_message_time(m.get('meta')), who,
                                            observed_messages=g.get('messages') or [], strict_read=g.get('secretary_verified_rows') is True)
                if management and mgmt_group.web_request(body):
                    when = management_message_time(m.get('meta'))
                    # A benign presence check, and only the latest visible message, can be answered once
                    # using the first-seen time if WA omitted a usable date. No financial data or action
                    # is ever authorised by a missing timestamp. DB idempotency prevents repeated replies.
                    targeted = mgmt_group.web_request(body)
                    if when is None and m is (g.get('messages') or [])[-1] and mgmt_group.presence_reply(*targeted):
                        with db() as c:
                            observed = c.execute('SELECT created_at FROM whatsapp_group_messages WHERE message_id=%s',
                                                 (mid,)).fetchone()
                        when = (observed or {}).get('created_at')
                    print('MGMT_GROUP_CANDIDATE', bool(mine), bool(when), flush=True)
                    mgmt_group.note_web_observation(name, mid, body, when, mine)
        if targeted_secretary or secretary_read:
            print('SECRETARY_GROUP_READ_RESULT', tid, 'messages', secretary_read, 'verified', secretary_verified, flush=True)
        try:
            read, stored = sync()
            print('SHADRISI_READ', tid, new, read, stored, flush=True)
        except Exception as exc:  # the accounts are retried on the next read; the management group must still be answered
            print('SHADRISI_READ', tid, type(exc).__name__, str(exc)[:160], flush=True)
        if farm:
            try:
                print('SHADRA_LEDGER_READ', tid, 'seen', farm, 'read/entries', *shadra_ledger.sync(), flush=True)
            except Exception as exc:
                print('SHADRA_LEDGER_READ', tid, type(exc).__name__, str(exc)[:160], flush=True)
            else:  # مروان answers after the entries are in, so he speaks from them
                from app import shadra_talk
                for name, messages in farm_groups.items():
                    shadra_talk.handle(name, messages)
        if mgmt_read or any(mgmt_group.is_mgmt(g) for g in params.get('groups') or []):
            print('MGMT_GROUP_READ_RESULT', tid, mgmt_read, flush=True)
            # This is a background thread; send authorised, queued web replies immediately
            # rather than waiting for the general worker startup delay. Atomic claim prevents duplicates.
            if mgmt_read:
                try:
                    asyncio.run(mgmt_group.process(web_only=True))
                except Exception as exc:
                    print('MGMT_GROUP_DIRECT_PROCESS', type(exc).__name__, flush=True)
        for name, items in replies:  # after sync: the numbers أمجد quotes include what was just recorded
            from app import amjad_replies
            amjad_replies.handle(name, items)
        if params.get('collect'):  # a department asked for this group's files (group_files)
            from app import group_files
            collected = True
            group_files.after(tid)
    except Exception as exc:
        print('SHADRISI_READ', tid, type(exc).__name__, str(exc)[:160], flush=True)
    if not collected:
        # 30 Dec 2026 (هند): an error while recording the group's messages skipped group_files.after, so the department
        # that asked for the files never got an answer. The collection is finished on its own, whatever happened above.
        try:
            with db() as c:
                task = c.execute('SELECT params_json FROM runner_tasks WHERE id=%s', (tid,)).fetchone()
            if json.loads((task or {}).get('params_json') or '{}').get('collect'):
                from app import group_files
                group_files.after(tid)
        except Exception as exc:
            print('SHADRISI_READ_COLLECT', tid, type(exc).__name__, str(exc)[:160], flush=True)


# Owner (14 Dec 2026): «عايز امجد يوميا يسال عن سعر البيع الي ان يتلقي الرد من ابوعوض».
RATE_GROUP = 'حسابات الشدريسي'
RATE_QUESTION = 'ابو عوض كم سعر الريال اليوم؟'
RATE_HOUR = int(os.getenv('SHADRISI_RATE_HOUR', '10'))
RATE_EVERY = dt.timedelta(hours=float(os.getenv('SHADRISI_RATE_EVERY_HOURS', '2')))
RATE_LAST_HOUR = 21
RATE_FROM = re.compile(r'عوض', re.I)
US = re.compile(r'افاق|آفاق|afaq', re.I)


def _rate_init(c):
    c.execute("""CREATE TABLE IF NOT EXISTS shadrisi_rate(day DATE PRIMARY KEY, asked INT NOT NULL DEFAULT 0,
        last_asked_at TIMESTAMPTZ, answered_at TIMESTAMPTZ, rate NUMERIC, sender TEXT, answer TEXT)""")


def rate_answer(c, day, since):
    """Abu Awad's reply in «حسابات الشدريسي» after the question: (rate, sender, text) or None."""
    rows = c.execute("""SELECT sender_name, text, received_at FROM whatsapp_group_messages
        WHERE conversation_id LIKE 'waweb:%%' AND group_name LIKE %s AND group_name NOT LIKE %s
          AND received_at >= %s ORDER BY received_at""",
                     ('%' + RATE_GROUP + '%', '%تحاويل%', since - dt.timedelta(minutes=2))).fetchall()
    # 14 Dec 2026: Abu Awad answered «3180» but WhatsApp Web named him by his number, not «ابوعوض» — so the first
    # plain rate-like number from anyone but us after the question counts; his own name wins when it shows.
    found = []
    for r in rows:
        who, text = str(r['sender_name'] or ''), str(r['text'] or '')
        if US.search(who) or RATE_QUESTION[:10] in text:
            continue
        for n in re.findall(r'\d[\d,.]*', text.translate(str.maketrans('٠١٢٣٤٥٦٧٨٩', '0123456789'))):
            v = num(n)
            if v is not None and 1500 <= v <= 10000:
                found.append((v, who, text[:300]))
                break
    print('SHADRISI_RATE_WAIT', day, len(rows), len(found), flush=True)
    return next((f for f in found if RATE_FROM.search(f[1])), found[0] if found else None)


def rate_round(now=None):
    """One pass: record Abu Awad's answer, or ask (again) in the group. Returns a note for the owner or None."""
    from app import agent_runner
    from app.storage import db
    now = now or dt.datetime.now(RIYADH)
    day = now.date()
    with db() as c:
        _rate_init(c)
        row = c.execute('SELECT * FROM shadrisi_rate WHERE day=%s', (day,)).fetchone()
        if row and row['answered_at']:
            return None
        if not row:
            # Already asked today by hand (the owner had it sent at 10:39 on 14 Dec): count that question.
            asked = c.execute("""SELECT received_at FROM whatsapp_group_messages WHERE conversation_id LIKE 'waweb:%%'
                AND group_name LIKE %s AND group_name NOT LIKE %s AND text LIKE %s AND received_at >= %s
                ORDER BY received_at DESC LIMIT 1""", ('%' + RATE_GROUP + '%', '%تحاويل%', '%' + RATE_QUESTION[:12] + '%',
                                                     dt.datetime.combine(day, dt.time(0), RIYADH))).fetchone()
            if asked:
                c.execute('INSERT INTO shadrisi_rate(day, asked, last_asked_at) VALUES(%s,1,%s) ON CONFLICT DO NOTHING',
                          (day, asked['received_at']))
                row = c.execute('SELECT * FROM shadrisi_rate WHERE day=%s', (day,)).fetchone()
        if row and row['last_asked_at']:
            got = rate_answer(c, day, row['last_asked_at'])
            if got:
                rate, who, text = got
                c.execute('UPDATE shadrisi_rate SET answered_at=%s, rate=%s, sender=%s, answer=%s WHERE day=%s',
                          (now, rate, who[:120], text, day))
                print('SHADRISI_RATE', day, rate, flush=True)
                return f'💱 أمجد: سعر الريال اليوم {_m(rate)} جنيه — رد {who or "أبو عوض"} في قروب «{RATE_GROUP}»: «{text[:200]}»'
        if now.hour < RATE_HOUR or now.hour > RATE_LAST_HOUR:
            return None
        if row and row['last_asked_at'] and now - row['last_asked_at'] < RATE_EVERY:
            return None
        busy = c.execute("""SELECT 1 FROM runner_tasks WHERE kind='wa_group_post' AND status IN ('queued','running')
            AND params_json LIKE %s""", ('%shadrisi_rate%',)).fetchone()
        if busy:
            return None
    tid, err = agent_runner.create_task('wa_group_post', {'group': RATE_GROUP, 'text': RATE_QUESTION,
                                                          'purpose': 'shadrisi_rate'}, 'تلقائي')
    if tid:
        with db() as c:
            c.execute("""INSERT INTO shadrisi_rate(day, asked, last_asked_at) VALUES(%s,1,%s)
                ON CONFLICT(day) DO UPDATE SET asked=shadrisi_rate.asked+1, last_asked_at=EXCLUDED.last_asked_at""", (day, now))
        print('SHADRISI_RATE_ASK', day, tid, flush=True)
    else:
        print('SHADRISI_RATE_ASK_FAILED', err, flush=True)
    return None


def register_worker(app):
    async def loop():
        from starlette.concurrency import run_in_threadpool
        await asyncio.sleep(150)
        while True:
            try:
                now = dt.datetime.now(RIYADH)
                await run_in_threadpool(request_read)
                rate_note = await run_in_threadpool(rate_round)
                if rate_note:
                    from app.owner_briefing import deliver
                    await deliver(rate_note)
                if now.hour == DAILY_HOUR:
                    note = await run_in_threadpool(daily)
                    if note:
                        from app.owner_briefing import deliver
                        await deliver(note)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                print('SHADRISI_DAILY', type(exc).__name__, str(exc)[:160], flush=True)
            await asyncio.sleep(300)

    @app.on_event('startup')
    async def start():
        app.state.shadrisi_worker = asyncio.create_task(loop())
