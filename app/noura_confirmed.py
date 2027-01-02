"""Operator-approved balance checkpoints and later movements, independent of all ledgers."""
from datetime import date
import re
from app import finance_core as core, noura_accounts as na
from app.storage import db

LINK = '/finance/noura/confirmed-balances'
TABLE = 'noura_confirmed_movements'

def init(c):
    c.execute("""CREATE TABLE IF NOT EXISTS noura_confirmed_movements(
       id BIGSERIAL PRIMARY KEY, owner_id BIGINT NOT NULL, party_id BIGINT NOT NULL,
       currency TEXT NOT NULL, side TEXT NOT NULL CHECK(side IN ('receivable','payable')),
       kind TEXT NOT NULL CHECK(kind IN ('checkpoint','increase','decrease')),
       day DATE NOT NULL, amount_minor BIGINT NOT NULL, reference TEXT NOT NULL,
       ref_key TEXT NOT NULL, declaration TEXT NOT NULL DEFAULT '',
       source_note TEXT NOT NULL, actor BIGINT NOT NULL,
       created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
       UNIQUE(owner_id,party_id,currency,side,ref_key),
       CHECK(kind='checkpoint' OR amount_minor>0))""")
    c.execute('ALTER TABLE noura_confirmed_movements ADD COLUMN IF NOT EXISTS after_checkpoint_id BIGINT')
    c.execute('ALTER TABLE noura_confirmed_movements ADD COLUMN IF NOT EXISTS official_document_id BIGINT')
    c.execute('CREATE UNIQUE INDEX IF NOT EXISTS noura_confirmed_official_doc_uq ON noura_confirmed_movements(official_document_id) WHERE official_document_id IS NOT NULL')

def parse(form, today):
    kind = core.clean(form.get('kind'), 20, True)
    side = core.clean(form.get('side'), 20, True)
    if kind not in ('checkpoint','increase','decrease') or side not in ('receivable','payable'):
        raise ValueError('نوع الحركة أو جهة الذمة غير معروفة')
    if form.get('confirmed') != 'yes':
        raise ValueError('يلزم اعتماد صاحب الحساب ومطابقة الدليل')
    day = date.fromisoformat(core.clean(form.get('day'), 10, True))
    if day < na.START or day > today:
        raise ValueError('تاريخ الحركة خارج نطاق الحسابات الجديدة')
    currency = core.currency_code(form.get('currency'))
    raw = core.clean(form.get('amount'), 32, True)
    if not re.fullmatch(r'-?\d{1,12}(?:\.\d{1,8})?', raw):
        raise ValueError('اكتب المبلغ بدقة وبدون فواصل')
    sign = -1 if raw.startswith('-') else 1
    if kind != 'checkpoint' and sign < 0:
        raise ValueError('مبلغ الحركة يجب أن يكون موجباً')
    digits = raw.lstrip('-')
    amount = 0 if kind=='checkpoint' and re.fullmatch(r'0+(?:\.0+)?', digits) else core.exact_minor(digits,currency)*sign
    ref = core.clean(form.get('reference'), 160, True)
    key = re.sub(r'[^\w]', '', ref.casefold())
    if not key:
        raise ValueError('مرجع الحركة غير صالح')
    declaration = core.clean(form.get('declaration'), 80)
    dkey = re.sub(r'\W','',declaration.casefold())
    if declaration and not dkey:
        raise ValueError('رقم البيان غير صالح')
    owner = int(form.get('owner_id') or 0)
    party = int(form.get('party_id') or 0)
    if owner<=0 or party<=0 or owner==party:
        raise ValueError('اختر صاحب الحساب والجهة المقابلة')
    return dict(owner_id=owner,party_id=party,currency=currency,side=side,kind=kind,
                day=day,amount_minor=amount,reference=ref,ref_key=kind+':'+key,
                declaration=dkey,source_note=core.clean(form.get('source_note'), 1000, True))

def key_of(r):
    return tuple(r[k] for k in ('owner_id','party_id','currency','side'))

def validate_history(row, previous):
    if any(r['ref_key']==row['ref_key'] for r in previous):
        raise ValueError('هذا المرجع مسجل مسبقاً؛ لم تتكرر الحركة')
    checkpoints = [r for r in previous if r['kind']=='checkpoint']
    latest = max(checkpoints,key=lambda r:(r['day'],r.get('id',0)),default=None)
    last = latest['day'] if latest else None
    if row['kind']=='checkpoint':
        if previous and row['day'] <= max(r['day'] for r in previous):
            raise ValueError('لا يُستبدل الرصيد السابق؛ اعتماد كشف جديد لاحق فقط')
    elif last is None or row['day']<last or (row['day']==last and (
            not latest.get('id') or row.get('after_checkpoint_id')!=latest['id'])):
        raise ValueError('الحركة يجب أن تكون بعد تاريخ آخر رصيد معتمد؛ لا تكرر ما شمله الكشف')
    if row['kind']=='increase' and row['declaration'] and any(
            r['kind']=='increase' and r['declaration']==row['declaration'] for r in previous):
        raise ValueError('هذا البيان مسجل سابقاً لهذا الحساب؛ راجع المطالبة قبل إضافتها')

def insert(form, actor):
    if not na.enabled():
        raise ValueError('حسابات نورة الجديدة غير مفعلة')
    row = parse(form, na.today())
    with db() as c:
        # Serialisation also protects first-use table creation; no external action.
        c.execute('SELECT pg_advisory_xact_lock(20261217, 950)')
        init(c)
        parties = c.execute('SELECT id,kind,confirmed FROM finance_party_display WHERE id=ANY(%s::bigint[])',
                            ([row['owner_id'],row['party_id']],)).fetchall()
        found={p['id']:(p['kind'],p['confirmed']) for p in parties}
        if found.get(row['owner_id'])!=('owner',True) or found.get(row['party_id'])!=('counterparty',True):
            raise ValueError('اختر أطرافاً مؤكدة')
        prev=c.execute("""SELECT id,kind,day,ref_key,declaration FROM noura_confirmed_movements
            WHERE owner_id=%s AND party_id=%s AND currency=%s AND side=%s""",key_of(row)).fetchall()
        validate_history(row,prev)
        fields=tuple(row)
        return c.execute('INSERT INTO noura_confirmed_movements ('+','.join(fields)+',actor) VALUES ('+
                         ','.join(['%s']*(len(fields)+1))+') RETURNING id',
                         tuple(row.values())+(actor,)).fetchone()['id']

def project(rows, as_of):
    accounts={}
    for row in sorted(rows,key=lambda r:(r['day'],r['id'])):
        if row['day']>as_of:
            continue
        k=key_of(row)
        if row['kind']=='checkpoint':
            accounts[k]=dict(row, checkpoint_day=row['day'], checkpoint_minor=row['amount_minor'],
                             balance_minor=row['amount_minor'], increases=0, decreases=0, movements=0)
        elif k in accounts and (row['day']>accounts[k]['checkpoint_day'] or (
                row['day']==accounts[k]['checkpoint_day'] and row.get('after_checkpoint_id')==accounts[k]['id']
                and row['id']>accounts[k]['id'])):
            a=accounts[k]
            kind=row['kind']
            a['balance_minor']+=row['amount_minor']*(1 if kind=='increase' else -1)
            a['increases' if kind=='increase' else 'decreases']+=row['amount_minor']
            a['movements']+=1
    return sorted(accounts.values(),key=lambda a:(a['owner_name'],a['party_name'],a['currency'],a['side']))

def read_rows(c):
    if not c.execute("SELECT to_regclass('noura_confirmed_movements') t").fetchone()['t']:
        return []
    return c.execute("""SELECT m.*,o.name owner_name,p.name party_name FROM noura_confirmed_movements m
        JOIN finance_party_display o ON o.id=m.owner_id JOIN finance_party_display p ON p.id=m.party_id
        ORDER BY m.day,m.id""").fetchall()

def workspace():
    with db() as c:
        rows=read_rows(c)
        parties=c.execute("SELECT id,name,kind FROM finance_party_display WHERE confirmed AND kind IN ('owner','counterparty') ORDER BY name").fetchall()
    return parties,rows

def money(n,currency):
    return f'{core.display_minor(n,currency)} {currency}'

def text(accounts):
    lines=['الأرصدة المعتمدة من صاحب الحساب في دفتر نورة المستقل (لا تجمع مع أي مصدر آخر):']
    totals={}
    for a in accounts:
        t=totals.setdefault((a['owner_id'],a['owner_name'],a['currency']),dict(receivable=0,payable=0,credit=0,advance=0))
        t[a['side']]+=max(a['balance_minor'],0)
        t['credit' if a['side']=='receivable' else 'advance']+=max(-a['balance_minor'],0)
        side='لنا' if a['side']=='receivable' else 'علينا'
        lines.append(f"{a['owner_name']} / {a['party_name']} ({side}): {money(a['balance_minor'],a['currency'])}؛ "
                     f"رصيد مؤكد حتى {a['checkpoint_day']} {money(a['checkpoint_minor'],a['currency'])}؛ "
                     f"زيادات {money(a['increases'],a['currency'])}؛ تخفيضات {money(a['decreases'],a['currency'])}")
    for (_,owner,currency),t in totals.items():
        lines.append(f'{owner}: لنا {money(t["receivable"],currency)} | علينا {money(t["payable"],currency)} | رصيد لصالح العملاء {money(t["credit"],currency)} | مقدم للموردين {money(t["advance"],currency)} (الحسابات المعتمدة فقط)')
    if not accounts:
        lines.append('لا توجد أرصدة افتتاحية معتمدة في هذا الدفتر بعد.')
    lines.append('تعكس الأرقام آخر كشف معتمد والحركات المضافة بعده فقط؛ أي حركة غير مسجلة تبقى للمراجعة. '+LINK)
    return '\n'.join(lines)
