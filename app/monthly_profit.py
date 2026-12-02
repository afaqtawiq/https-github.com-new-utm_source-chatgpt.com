"""Owner (2 Dec 2026): «هل نورة تقدر تحسب الأرباح الشهرية وكيف بتحسبه». An ESTIMATED monthly profit from the recorded
declarations (billing drafts or posted) and the month's recorded expenses — clearly labelled as an estimate until the
month is closed in /finance/monthly-closing.

income   = what we charge beyond customs fees (registry, clearance, Saber, VAT 15%, zakat 2.5%, flat rates)
pass-through = FASAH customs fees collected for the government (not income)
costs    = shares payable to سلة الرحائب + expenses recorded in finance for the month
"""
import datetime as dt
import json
from decimal import Decimal

from app.storage import db

PASS = ('customs_duty', 'customs_other')
LABELS = {'registry': 'السجل التجاري', 'tax': 'ضريبة 15%', 'zakat': 'زكاة 2.5%', 'clearance': 'التخليص', 'saber': 'سابر',
          'clearance_transport': 'نقل وتخليص (سعر مقطوع)'}


def _month(month):
    now = dt.datetime.now(dt.timezone(dt.timedelta(hours=3)))
    try:
        start = dt.date.fromisoformat((month or now.strftime('%Y-%m'))[:7] + '-01')
    except ValueError:
        start = now.date().replace(day=1)
    return start, (start + dt.timedelta(days=32)).replace(day=1)


def compute(month=None):
    start, end = _month(month)
    with db() as c:
        if not c.execute("SELECT to_regclass('billing_declarations') t").fetchone()['t']:
            return None
        rows = c.execute("""SELECT number, kind, party, items_json, status FROM billing_declarations
            WHERE status IN ('drafted','posted') AND COALESCE(decl_date, created_at::date) >= %s
            AND COALESCE(decl_date, created_at::date) < %s""", (start, end)).fetchall()
        marks = {r['number'] for r in c.execute('SELECT number FROM billing_contract_marks').fetchall()} \
            if c.execute("SELECT to_regclass('billing_contract_marks') t").fetchone()['t'] else set()
        exp = c.execute("""SELECT COUNT(*) n, COALESCE(SUM(amount_minor),0) s FROM finance_documents WHERE kind='expense'
            AND currency='SAR' AND document_date >= %s AND document_date < %s AND status NOT IN ('void','reversed')""",
                        (start, end)).fetchone() if c.execute("SELECT to_regclass('finance_documents') t").fetchone()['t'] else {'n': 0, 's': 0}
    income, by_comp, by_party, passthru, payables = Decimal(0), {}, {}, Decimal(0), Decimal(0)
    count = {'import': 0, 'export': 0}
    for r in rows:
        count[r['kind']] = count.get(r['kind'], 0) + 1
        for it in json.loads(r['items_json'] or '[]'):
            amt = Decimal(str(it.get('amount') or 0))
            if it.get('kind') == 'claim':
                for k, v in (it.get('components') or {}).items():
                    v = Decimal(str(v or 0))
                    if k in PASS:
                        passthru += v
                    else:
                        income += v
                        by_comp[k] = by_comp.get(k, Decimal(0)) + v
                        by_party[it['party']] = by_party.get(it['party'], Decimal(0)) + v
            elif it.get('kind') == 'payable':
                payables += amt
    expenses = Decimal(exp['s']) / 100
    return {'month': start.strftime('%Y-%m'), 'declarations': count, 'income': income, 'by_comp': by_comp,
            'by_party': by_party, 'pass_through': passthru, 'salla_share': payables, 'expenses': expenses,
            'expense_count': exp['n'], 'profit': income - payables - expenses,
            'new_contract': len([r for r in rows if r['number'] in marks])}


def report(month=None):
    d = compute(month)
    if not d or not (d['declarations']['import'] or d['declarations']['export']):
        return f'لا توجد بيانات مسجلة في الحسابات لشهر {_month(month)[0].strftime("%Y-%m")} لحساب الربح.'
    f = lambda v: format(v, ',.2f')
    lines = [f"📈 نورة — الربح التقديري لشهر {d['month']}",
             f"البيانات المسجلة: {d['declarations']['import']} استيراد، {d['declarations']['export']} تصدير"
             + (f" — منها {d['new_contract']} على عقد عمران الجديد" if d['new_contract'] else ''),
             f"الإيراد (بدون الرسوم الجمركية): {f(d['income'])} ريال"]
    lines += [f"  • {LABELS.get(k, k)}: {f(v)}" for k, v in sorted(d['by_comp'].items(), key=lambda x: -x[1]) if v]
    lines += [f"  حسب العميل: " + '، '.join(f"{p} {f(v)}" for p, v in d['by_party'].items())]
    lines += [f"ناقص نصيب سلة الرحائب: {f(d['salla_share'])} ريال",
              f"ناقص المصروفات المسجلة: {f(d['expenses'])} ريال ({d['expense_count']} مصروف)",
              f"= الربح التقديري: {f(d['profit'])} ريال",
              f"(رسوم جمركية محصّلة للدولة لا تدخل في الربح: {f(d['pass_through'])} ريال)",
              '⚠️ تقديري: محسوب من قيود البيانات (مسودات أو مرحّلة) والمصروفات المسجلة فقط. تكلفة سابر الفعلية والنقل '
              'والرواتب لا تُخصم إلا إذا سُجّلت مصروفات. الإقفال الرسمي من صفحة الإقفال الشهري.']
    return '\n'.join(lines)
