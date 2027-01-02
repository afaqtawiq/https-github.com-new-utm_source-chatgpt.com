"""Owner-requested (20 Nov 2026): «خلي نورة تسجل المنصرفات». Noura records company expenses as finance DRAFTS
(an expense document, plus a payment document when it was already paid). Nothing is posted: the owner reviews and
posts them from the finance page, like receipts.
"""
import datetime as dt
import re
import uuid
from decimal import Decimal, InvalidOperation

from app.storage import db

CURRENCY_WORDS = {'دولار': 'USD', '$': 'USD', 'usd': 'USD', 'ريال': 'SAR', 'sar': 'SAR', 'درهم': 'AED', 'aed': 'AED',
                  'يورو': 'EUR', 'eur': 'EUR'}


def _currency(value):
    v = str(value or 'SAR').strip().lower()
    return CURRENCY_WORDS.get(v, v.upper() if len(v) == 3 else 'SAR')


def _amount(value):
    text = str(value or '').translate(str.maketrans('٠١٢٣٤٥٦٧٨٩٫٬', '0123456789.,')).replace(',', '')
    m = re.search(r'\d+(?:\.\d+)?', text)
    try:
        return Decimal(m.group(0)) if m else None
    except InvalidOperation:
        return None


def vendor(c, name, actor):
    """The confirmed counterparty for this supplier; created once (identity VENDOR:<name>)."""
    name = ' '.join(str(name or '').split())[:120]
    row = c.execute("SELECT id,name FROM finance_parties WHERE kind='counterparty' AND lower(name)=lower(%s) ORDER BY id LIMIT 1",
                    (name,)).fetchone()
    if row:
        return row['id']
    from app import finance_service as service
    return service.create_party({'name': name, 'kind': 'counterparty', 'identity_ref': 'VENDOR:' + name.upper(), 'confirmed': '1'}, actor)


def record(vendor_name, amount, actor, *, currency='SAR', date=None, description='', ref='', paid=True, method=''):
    vendor_name = ' '.join(str(vendor_name or '').split())
    value = _amount(amount)
    if len(vendor_name) < 2:
        return 'اذكر الجهة المدفوع لها (المورد).'
    if not value or value <= 0:
        return 'المبلغ غير واضح؛ لم يُسجل شيء.'
    cur = _currency(currency)
    date = date or dt.date.today()
    description = ' '.join(str(description or '').split())[:200] or 'مصروف'
    from app import finance_service as service
    with db() as c:
        owner = c.execute("SELECT id FROM finance_party_display WHERE kind='owner' AND confirmed ORDER BY id LIMIT 1").fetchone()
    if not owner:
        return 'لا يوجد حساب مالك مؤكد في المالية؛ لم يُسجل شيء.'
    try:
        with db() as c:
            vid = vendor(c, vendor_name, actor)
    except Exception as exc:
        return 'تعذر إنشاء حساب المورد: ' + str(getattr(exc, 'detail', exc))[:160]
    base = f'{vid}:{date.isoformat()}:{format(value, "f")}:{cur}:{ref or description}'
    common = {'currency': cur, 'amount': format(value, 'f'), 'document_date': date.isoformat(), 'amount_basis': 'gross',
              'source_role': 'detail', 'source_verification': 'recorded', 'owner_id': str(owner['id']),
              'counterparty_id': str(vid), 'source_amount_raw': format(value, 'f') + ' ' + cur,
              'source_locator': 'إفادة المالك لنورة (المكتب الافتراضي)' + (' — ' + ref if ref else '')}
    out = []
    try:
        eid = service.create_document({**common, 'kind': 'expense',
            'source_ref': f'مصروف: {description} — {vendor_name} بتاريخ {date.isoformat()}',
            'economic_ref': 'EXPENSE:' + base,
            'notes': 'مصروف مسجل عن طريق نورة؛ مسودة بانتظار مراجعة المالك وترحيلها.',
            'idempotency_key': str(uuid.uuid5(uuid.NAMESPACE_URL, 'expense:' + base))}, actor)
        out.append(f'مصروف رقم {eid}')
        if paid:
            pid = service.create_document({**common, 'kind': 'payment',
                'source_ref': f'سداد: {description} — {vendor_name} بتاريخ {date.isoformat()}' + (f' ({method})' if method else ''),
                'economic_ref': 'PAYMENT:' + base,
                'notes': 'سداد المصروف ' + str(eid) + (f' — {method}' if method else '') + '؛ مسودة بانتظار مراجعة المالك.',
                'idempotency_key': str(uuid.uuid5(uuid.NAMESPACE_URL, 'expense-payment:' + base))}, actor)
            out.append(f'سداد رقم {pid}')
    except Exception as exc:
        return 'تعذر التسجيل: ' + str(getattr(exc, 'detail', exc))[:200] + ('\nسُجل: ' + '، '.join(out) if out else '')
    return (f'✅ سجلت {description} لـ{vendor_name}: {format(value, ",.2f")} {cur} بتاريخ {date.isoformat()} — '
            + ' + '.join(out) + ' (مسودات). اعتمدها من صفحة المالية لترحيلها.')


def record_existing_payment(vendor_name, amount, actor, *, currency='SAR', date=None,
                            description='', ref='', method=''):
    """A previously incurred debt is paid: no expense or new supplier identity."""
    from app import finance_core as core, finance_service as service, noura_accounts as na, noura_confirmed as nc
    if not na.enabled():
        return 'حسابات نورة الجديدة غير مفعلة.'
    try:
        cur=core.currency_code(currency)
        raw=str(amount or '').strip().translate(str.maketrans('٠١٢٣٤٥٦٧٨٩٫','0123456789.'))
        minor=core.exact_minor(raw,cur)
        day=date or na.today()
        if not na.START<=day<=na.today():
            raise ValueError('تاريخ السداد خارج نطاق الحسابات الجديدة')
        name=' '.join(str(vendor_name or '').split())
        with db() as c:
            accounts=[a for a in nc.project(nc.read_rows(c),na.today())
                if a['side']=='payable' and a['currency']==cur and a['party_name'].casefold()==name.casefold()]
            if len(accounts)!=1:
                raise ValueError('لم أجد حساب مورد مؤكداً واحداً بهذا الاسم والعملة؛ حددي الحساب من كشف نورة')
            a=accounts[0]
            if day<a['checkpoint_day'] or minor>a['balance_minor']:
                raise ValueError('التاريخ أو مبلغ السداد لا يطابق الرصيد المعتمد')
            prior=c.execute("""SELECT id,status FROM finance_documents WHERE owner_id=%s AND counterparty_id=%s
                AND currency=%s AND document_date=%s AND amount_minor=%s AND kind='payment' AND status NOT IN ('void','reversed')""",
                (a['owner_id'],a['party_id'],cur,day,minor)).fetchall()
        if prior:
            return 'لم أكرر السداد؛ توجد حركة مطابقة محتملة: '+', '.join(f"#{r['id']} ({r['status']})" for r in prior)+'. راجعيها واعتمدي رقم القيد الصحيح.'
        desc=' '.join(str(description or 'سداد رصيد سابق').split())[:100]
        value=core.display_minor(minor,cur)
        base=f"{a['party_id']}:{day}:{value}:{cur}:{(ref or desc)[:80]}"
        payment=service.create_document(dict(owner_id=str(a['owner_id']),counterparty_id=str(a['party_id']),
            kind='payment',currency=cur,amount=value,document_date=day.isoformat(),amount_basis='net',
            source_role='detail',source_ref=f"سداد: {desc} — {name} بتاريخ {day}"[:300],
            source_locator=('إفادة المالك لنورة (المكتب الافتراضي) — '+ref)[:300],
            economic_ref='PAYMENT:'+base,notes='سداد رصيد سابق دون إعادة تسجيل مصروف؛ '+method,
            idempotency_key=str(uuid.uuid5(uuid.NAMESPACE_URL,'noura-existing-payment:'+str(a['owner_id'])+':'+base))),actor)
        return f'✅ سند سداد #{payment} بمبلغ {value} {cur} لـ{name} بتاريخ {day} (مسودة فقط، لا مصروف جديد). يمكن اعتمادها وترحيلها من محادثة نورة بأداة finance_post بعد المعاينة.'
    except (ValueError, service.HTTPException) as exc:
        return 'تعذر تسجيل سند السداد: '+str(getattr(exc,'detail',None) or exc)[:200]


def recent_text(days=30):
    with db() as c:
        rows = c.execute('''SELECT d.id,d.kind,d.document_date,d.amount_minor,d.currency,d.status,p.name FROM finance_documents d
            JOIN finance_parties p ON p.id=d.counterparty_id WHERE d.kind='expense' AND d.created_at > now() - (%s || ' days')::interval
            ORDER BY d.document_date DESC, d.id DESC LIMIT 30''', (str(days),)).fetchall()
    if not rows:
        return f'لا توجد مصروفات مسجلة خلال آخر {days} يوم.'
    lines = [f"• {r['document_date']} — {r['name']}: {r['amount_minor'] / 100:,.2f} {r['currency']} ({'مرحّل' if r['status'] == 'posted' else 'مسودة'}) #{r['id']}"
             for r in rows]
    return f'مصروفات آخر {days} يوم:\n' + '\n'.join(lines)
