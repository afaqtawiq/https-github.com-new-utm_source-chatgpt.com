"""Read-only supplier/payable statement. Posted movements and drafts are never mixed silently."""
import datetime as dt

from app import finance_core as core, finance_monthly_core as monthly
from app.storage import db

KINDS = tuple(k for k, (side, _) in core.KINDS.items() if side == 'payable')
LABELS = {'opening_payable': 'رصيد افتتاحي دائن', 'payable': 'التزام دائن', 'expense': 'مصروف مستحق',
          'payment': 'سداد', 'payable_adjustment': 'تسوية دائنة'}
MAX_ROWS = 10000


def today_date():
    return dt.datetime.now(monthly.REPORT_TIMEZONE).date()


def parse_date(value):
    if isinstance(value, dt.date) and not isinstance(value, dt.datetime):
        return value
    return dt.date.fromisoformat(str(value))


def find(name, currency=None, owner=None):
    """Match a recorded confirmed supplier only. Do not combine different accounts/currencies."""
    name = ' '.join(str(name or '').split())
    if not name:
        return None, 'اذكر اسم المورد أو الجهة الدائنة.'
    cur = core.currency_code(currency) if currency else None
    with db() as c:
        rows = c.execute("""SELECT DISTINCT p.id, p.name, o.id owner_id, o.name owner_name,d.currency
            FROM finance_documents d JOIN finance_party_display p ON p.id=d.counterparty_id
            JOIN finance_party_display o ON o.id=d.owner_id
            WHERE p.kind='counterparty' AND p.confirmed AND o.kind='owner' AND o.confirmed
            AND d.kind=ANY(%s) AND d.status<>'void' AND strpos(lower(p.name),lower(%s))>0
            AND (%s::text IS NULL OR d.currency=%s) AND d.currency<>''
            ORDER BY p.name,o.name,d.currency LIMIT 101""", (list(KINDS), name, cur, cur)).fetchall()
    if len(rows) > 100:
        return None, 'وجدت جهات كثيرة؛ اذكر اسم المورد كاملًا.'
    if not rows:
        return None, 'لم أجد حركات ذمم دائنة مسجلة باسم «' + name + '»' + (' بالعملة ' + cur if cur else '') + '.'
    exact = [r for r in rows if r['name'].strip().casefold() == name.casefold()]
    if exact:
        rows = exact
    if len({r['id'] for r in rows}) > 1:
        return None, 'أي جهة تقصد؟ ' + '، '.join(dict.fromkeys(r['name'] for r in rows))
    if owner:
        rows = [r for r in rows if str(owner).strip().casefold() in r['owner_name'].casefold()]
    if not rows:
        return None, 'لم أجد حساب المورد عند الجهة المالكة المحددة.'
    if len(rows) > 1:
        return None, 'للمورد أكثر من حساب أو عملة؛ حدد واحدًا: ' + '، '.join(r['owner_name'] + ' (' + r['currency'] + ')' for r in rows)
    return dict(rows[0]), ''


def project(owner, party, currency, entries, drafts, start=None, end=None, today=None):
    """Exact integer-minor-unit balance. Reversal dates follow the accounting journal."""
    today = today or today_date()
    end = parse_date(end) if end else today
    if end > today:
        raise ValueError('تاريخ نهاية الكشف لا يمكن أن يتجاوز اليوم.')
    seen, movements = set(), []
    for e in entries:
        if e['side'] != 'payable' or e['kind'] not in KINDS or e['currency'] != currency or e['owner_id'] != owner['id'] or e['counterparty_id'] != party['id']:
            raise ValueError('لا يمكن خلط الحسابات والعملات في كشف المورد.')
        if e['id'] in seen:
            raise ValueError('قيد مكرر في الكشف.')
        seen.add(e['id'])
        movements.append(dict(e, when=monthly.effective_date(e), signed=monthly.integer(e['signed_minor'])))
    movements.sort(key=lambda e: (e['when'], e['id']))
    usable, excluded = [], []
    for d in drafts:
        if d['kind'] not in KINDS or d['status'] not in ('draft','reviewed') or d['currency'] != currency or d['owner_id'] != owner['id'] or d['counterparty_id'] != party['id']:
            raise ValueError('مسودة غير مطابقة لحساب المورد.')
        if d['source_role'] != 'detail' or not d['document_date'] or not d['amount_minor'] or d['amount_minor'] <= 0:
            excluded.append(dict(d, reason='مصدر إجمالي أو مبلغ/تاريخ غير مكتمل'))
            continue
        when = parse_date(d['document_date'])
        if when > today:
            excluded.append(dict(d, reason='تاريخ لاحق لليوم'))
            continue
        usable.append(dict(d, when=when, signed=core.KINDS[d['kind']][1] * monthly.integer(d['amount_minor'])))
    usable.sort(key=lambda d: (d['when'], d['id']))
    # Default is the entire recorded history up to the selected end, not just last month.
    candidates = [r['when'] for r in movements + usable if r['when'] <= end]
    start = parse_date(start) if start else min(candidates, default=end)
    if start > end:
        raise ValueError('تاريخ البداية بعد نهاية الكشف.')
    opening = sum(e['signed'] for e in movements if e['when'] < start)
    running = opening
    period = []
    for e in movements:
        if start <= e['when'] <= end:
            running += e['signed']
            period.append(dict(e, running=running))
    later = [e for e in movements if end < e['when'] <= today]
    posted_today = running + sum(e['signed'] for e in later)
    draft_close = sum(d['signed'] for d in usable if d['when'] <= end)
    draft_today = sum(d['signed'] for d in usable)
    return dict(owner=owner, party=party, currency=currency, start=start, end=end, today=today,
                opening=opening, period=period, closing=running, later=later, posted_today=posted_today,
                drafts=usable, excluded=excluded, draft_close=draft_close, draft_today=draft_today,
                provisional_close=running+draft_close, provisional_today=posted_today+draft_today)


def build(owner_id, counterparty_id, currency, start=None, end=None):
    from app.finance_service import identity
    currency = core.currency_code(currency)
    with db() as c:
        c.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        owner, party = identity(c, owner_id, counterparty_id)
        entries = c.execute("""SELECT e.id,e.document_id,e.phase,e.side,e.signed_minor,e.created_at,d.owner_id,d.counterparty_id,
            d.currency,d.document_date,d.kind,d.invoice_ref,d.customs_ref,d.source_ref
            FROM finance_entries e JOIN finance_documents d ON d.id=e.document_id
            WHERE d.owner_id=%s AND d.counterparty_id=%s AND d.currency=%s AND e.side='payable'
            ORDER BY e.id LIMIT %s""", (owner_id,counterparty_id,currency,MAX_ROWS+1)).fetchall()
        drafts = c.execute("""SELECT id,owner_id,counterparty_id,currency,kind,status,amount_minor,document_date,
            invoice_ref,customs_ref,source_ref,source_role FROM finance_documents
            WHERE owner_id=%s AND counterparty_id=%s AND currency=%s AND kind=ANY(%s) AND status IN ('draft','reviewed')
            ORDER BY document_date,id LIMIT %s""", (owner_id,counterparty_id,currency,list(KINDS),MAX_ROWS+1)).fetchall()
        if len(entries)>MAX_ROWS or len(drafts)>MAX_ROWS:
            raise ValueError('حجم سجل المورد يتجاوز حد الكشف؛ يلزم تقرير مخصص، لم يصدر كشف ناقص.')
        if not entries and not drafts:
            raise ValueError('لا توجد حركات دائنة أو مسودات في هذا الحساب.')
        return project(dict(owner),dict(party),currency,entries,drafts,start,end)


def money(amount, currency):
    return core.display_minor(amount,currency) + ' ' + currency


def balance(amount, currency):
    return money(abs(amount),currency) + (' دائن (علينا)' if amount>0 else ' مدين (لنا / دفعة زائدة)' if amount<0 else ' — صفر')


def path(report):
    return '/finance/supplier-statement/{}/{}/{}/{}/{}.pdf'.format(report['owner']['id'],report['party']['id'],report['currency'],report['start'],report['end'])


def summary(report):
    s,cur=report,report['currency']
    lines=[f"كشف حساب {s['party']['name']} — الذمم الدائنة ({cur})",
           f"الفترة: {s['start']} إلى {s['end']}",f"رصيد الإقفال المرحّل: {balance(s['closing'],cur)}",
           f"الرصيد المرحّل حتى اليوم: {balance(s['posted_today'],cur)}"]
    if s['drafts'] or s['excluded']:
        lines += [f"غير المرحّل: {len(s['drafts'])} حركة صافيها {money(s['draft_today'],cur)}.",
                  f"الرصيد شامل المسودات حتى اليوم (مبدئي وغير معتمد): {balance(s['provisional_today'],cur)}"]
    if s['excluded']:
        lines.append(f"تنبيه: {len(s['excluded'])} مسودة غير محسوبة (بيانات ناقصة أو إجمالية أو مستقبلية) موضحة في الكشف.")
    lines.append('تحميل كشف PDF من النظام: ' + path(s))
    return '\n'.join(lines)


def reference(row):
    value = str(row.get('invoice_ref') or row.get('customs_ref') or row.get('source_ref') or '—')
    return value[:157]+'…' if len(value)>158 else value


def pdf(s):
    from app.finance_monthly_pdf import Report
    from app.finance_pdf_table import table
    cur=s['currency']
    r=Report('كشف حساب مورد — الذمم الدائنة',f"{s['owner']['name']} | {s['party']['name']} | {s['start']} - {s['end']} | {cur}")
    r.line('الحركات المحاسبية المسجلة — كشف للمراجعة وليس فاتورة ضريبية',size=10)
    r.line('أولًا: القيود المرحّلة',bold=True,size=13)
    for label,value in [('رصيد قبل بداية الفترة',s['opening']),('رصيد الإقفال',s['closing']),('الرصيد المرحّل حتى اليوم',s['posted_today'])]:
        r.line(label+': '+balance(value,cur),bold=True)
    def movement_rows(items, running=False):
        rows=[]
        for e in items:
            x=e['signed']
            cells=[str(e['when']),('عكس ' if e['phase']=='reversal' else '')+LABELS[e['kind']], '#'+str(e['document_id']),
                   reference(e),core.display_minor(max(x,0),cur),core.display_minor(max(-x,0),cur)]
            if running: cells.append(core.display_minor(e['running'],cur))
            rows.append(cells)
        return rows
    if s['period']:
        table(r,['التاريخ','الحركة','المستند','المرجع','دائن','مدين','الرصيد'],movement_rows(s['period'],True),[.14,.17,.10,.21,.12,.12,.14])
    else:
        r.line('لا توجد قيود مرحّلة خلال الفترة المحددة.')
    if s['later']:
        r.rule();r.line('حركات بعد الإقفال حتى اليوم (لا تغيّر رصيد الإقفال)',bold=True)
        table(r,['التاريخ','الحركة','المستند','المرجع','دائن','مدين'],movement_rows(s['later']),[.16,.19,.10,.27,.14,.14])
    r.rule();r.line('ثانيًا: المسودات والقيود غير المرحّلة (للمراجعة فقط)',bold=True,size=13)
    if s['drafts']:
        table(r,['التاريخ','الحركة والحالة','المستند','المرجع','دائن','مدين'],
              [[str(d['when']),LABELS[d['kind']]+(' - مراجع' if d['status']=='reviewed' else ' - مسودة'),'#'+str(d['id']),reference(d),
                core.display_minor(max(d['signed'],0),cur),core.display_minor(max(-d['signed'],0),cur)] for d in s['drafts']],
              [.15,.23,.10,.24,.14,.14])
    else: r.line('لا توجد مسودات مكتملة قابلة للاحتساب.')
    for d in s['excluded']:
        amount = money(d['amount_minor'],cur) if d.get('amount_minor') is not None else 'مبلغ غير محدد'
        r.line('#'+str(d['id'])+' — '+LABELS[d['kind']]+' — '+str(d.get('document_date') or 'تاريخ غير محدد')+' — '+amount+' — '+d['reason']+' — غير محتسبة.',size=9)
    r.line('الرصيد في نهاية الفترة شامل غير المرحّل (مبدئي): '+balance(s['provisional_close'],cur),bold=True)
    r.line('الرصيد حتى اليوم شامل غير المرحّل (مبدئي): '+balance(s['provisional_today'],cur),bold=True)
    r.line('السداد يخفض الذمة الدائنة مرة واحدة؛ لا يُخصم التخصيص مرة أخرى ولا يُنسب سداد لمستند بالتخمين. المسودات ليست قيودًا معتمدة.',size=9)
    return r.finish()


def run(name, start=None, end=None, currency=None, owner=None, chat=None):
    found,msg=find(name,currency,owner)
    if not found:
        return msg
    s=build(found['owner_id'],found['id'],found['currency'],start,end)
    text=summary(s)
    if chat and chat[0] and chat[1] and chat[0]!='office':
        try:
            from app.advance_reconcile import send_pdf
            from app.transport_desk import run_async
            sent=run_async(lambda: send_pdf(chat,pdf(s),f'Afaq-Supplier-{found["id"]}-{s["end"]}.pdf','كشف حساب '+found['name']),timeout=90)
            text += '\n📎 أرسلت ملف الكشف PDF إلى محادثتك.' if sent else '\nلم يتأكد إرسال PDF على واتساب؛ حمّل الكشف من رابط النظام أعلاه.'
        except Exception as exc:
            print('SUPPLIER_PDF_DELIVERY',type(exc).__name__,flush=True)
            text += '\nتعذر إرسال PDF عبر واتساب؛ حمّل الكشف من رابط النظام أعلاه.'
    return text
