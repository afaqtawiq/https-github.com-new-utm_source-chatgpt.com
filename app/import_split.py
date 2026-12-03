"""Owner (1 Dec 2026): «هذا كل بيانات الاستيراد لسلة الرحائب، المطلوب فرز حساب عمران لحالو وحساب الياسمين لحالو، فواتير الياسمين
تبدأ بـ AB». Noura could not read the 43-row table image (the answer was cut at 900 tokens).

Noura reads the whole statement table (image, PDF or Excel) row by row into JSON with a large output budget, checks every
row (VAT 15% and zakat 2% of the invoice value, the row total), and splits it by party:
- الياسمين: invoice number starts with AB;
- Abid Fast Cargo: invoice of the AFCT series;
- a declaration already on another customer's card in finance (e.g. Abid Fast Cargo) is left out and named;
- an invoice of the same series as such a declaration (e.g. AFCT-…) is held «للتأكيد»;
- عمران: every other invoice.
One PDF per party, sent to the requester on WhatsApp and downloadable from the office (/finance/import-split/<id>/<party>.pdf).
Read-only: nothing is posted to the ledger.
"""
import base64
import io
import json
import re
from decimal import Decimal, InvalidOperation

import httpx

from app.storage import db, utcnow

YASMEN, OMRAN, HOLD = 'الياسمين', 'عمران', 'للتأكيد'
ABID = 'Abid Fast Cargo Shipping LLC'
PROMPT = ('اقرأ جدول بيانات الاستيراد في الملف كاملًا، كل الصفوف من أول صف لآخر صف بدون استثناء، ولا تلخص. '
          'أرجع JSON فقط بهذا الشكل: {"rows":[{"sr":1,"date":"01/11/26","declaration":"417967","type":"استيراد",'
          '"invoice":"AB-584","value":"7000","zakat":"140","registry":"700","vat":"1050","other":"200","total":"1690"}],'
          '"sheet_total":"120862.34"}. انسخ الأرقام كما هي مكتوبة (بدون فواصل الآلاف)، والخانة الفارغة اتركها "". '
          'rows لازم تحتوي كل صف مرقم في الجدول (عمود Sr). sheet_total = رقم الإجمالي أسفل عمود Total Amount إن وجد.')


def _d(v):
    try:
        s = re.sub(r'[^\d.\-]', '', str(v if v is not None else '').replace('٫', '.').translate(str.maketrans('٠١٢٣٤٥٦٧٨٩', '0123456789')))
        return Decimal(s) if s not in ('', '-', '.') else None
    except InvalidOperation:
        return None


def _blocks(data, mime):
    """The file as model content; a tall image is sent as overlapping strips so small rows stay readable."""
    from app import staff_documents
    kind, mime = staff_documents.kind_of('', data)
    if kind != 'image':
        from app.statement_import import content_for
        return content_for(data, mime)
    try:
        from PIL import Image
        img = Image.open(io.BytesIO(data)).convert('RGB')
        w, h = img.size
        scale = min(1.0, 1568 / w)
        if scale < 1:
            img = img.resize((int(w * scale), int(h * scale)))
            w, h = img.size
        if h <= 1400:
            return [staff_documents._image_block(data, mime)]
        out, top, step = [{'type': 'text', 'text': 'الصورة مقسومة لشرائح من الأعلى للأسفل بينها تداخل؛ الصف المكرر بين شريحتين اكتبه مرة وحدة.'}], 0, 1100
        while top < h:
            part = img.crop((0, top, w, min(h, top + 1200)))
            buf = io.BytesIO()
            part.save(buf, 'JPEG', quality=88)
            out.append({'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/jpeg', 'data': base64.b64encode(buf.getvalue()).decode()}})
            top += step
        return out
    except Exception:
        return [staff_documents._image_block(data, mime)]


async def extract(data, mime):
    import os
    key = os.getenv('ANTHROPIC_API_KEY', '')
    if not key:
        raise ValueError('قراءة الملفات غير مفعّلة على الخادم.')
    body = {'model': os.getenv('LOAD_VISION_MODEL', 'claude-sonnet-5'), 'max_tokens': 16000,
            'messages': [{'role': 'user', 'content': _blocks(data, mime) + [{'type': 'text', 'text': PROMPT}]}]}
    async with httpx.AsyncClient(timeout=180) as client:
        r = await client.post('https://api.anthropic.com/v1/messages', json=body,
                              headers={'x-api-key': key, 'anthropic-version': '2023-06-01'})
        r.raise_for_status()
    text = ''.join(p.get('text', '') for p in r.json().get('content', []) if p.get('type') == 'text')
    m = re.search(r'\{.*\}', text, re.S)
    if not m:
        raise ValueError('ما قدرت أقرأ الجدول من الملف.')
    return json.loads(m.group())


def check(rows):
    """Normalised rows with their issues."""
    out = []
    for i, r in enumerate(rows, 1):
        row = {'sr': str(r.get('sr') or i), 'date': str(r.get('date') or ''), 'declaration': re.sub(r'\D', '', str(r.get('declaration') or '')),
               'invoice': ' '.join(str(r.get('invoice') or '').split()), 'issues': []}
        for k in ('value', 'zakat', 'registry', 'vat', 'other', 'total'):
            row[k] = _d(r.get(k))
        v = row['value']
        if v is None:
            row['issues'].append('بدون قيم في الكشف')
        else:
            if row['vat'] is not None and abs(row['vat'] - v * Decimal('0.15')) > 1:
                row['issues'].append(f"الضريبة {row['vat']} لا تساوي 15% من {v}")
            if row['zakat'] is not None and abs(row['zakat'] - v * Decimal('0.02')) > Decimal('0.5'):
                row['issues'].append(f"الزكاة {row['zakat']} لا تساوي 2% من {v}")
        out.append(row)
    return out


def _series(invoice):
    m = re.search(r'([A-Za-z]{2,})\s*-?\s*\d', invoice or '')
    return m.group(1).upper() if m else ''


def classify(rows, elsewhere):
    """elsewhere: {declaration: party name} already on another finance card. Returns {party: [rows]}."""
    groups = {YASMEN: [], OMRAN: [], HOLD: []}
    out_series = {}
    for r in rows:
        if r['declaration'] in elsewhere:
            out_series[_series(r['invoice'])] = elsewhere[r['declaration']]
    for r in rows:
        inv = r['invoice'].upper().replace(' ', '')
        if r['declaration'] in elsewhere:
            groups.setdefault(elsewhere[r['declaration']], []).append(r)
        elif inv.startswith('AB'):
            groups[YASMEN].append(r)
        elif 'AFCT' in inv:  # owner, 3 Dec 2026: AFCT invoices belong to Abid Fast Cargo
            groups.setdefault(ABID, []).append(r)
        elif _series(r['invoice']) and _series(r['invoice']) in out_series:
            r['issues'].append(f"نفس سلسلة فواتير {out_series[_series(r['invoice'])]} — أكد صاحبه")
            groups[HOLD].append(r)
        else:
            groups[OMRAN].append(r)
    if YASMEN in groups:
        regs = [r['registry'] for r in groups[YASMEN] if r['registry'] is not None]
        usual = max(set(regs), key=regs.count) if regs else None
        for r in groups[YASMEN]:
            if usual is not None and r['registry'] is not None and r['registry'] != usual:
                r['issues'].append(f"السجل {r['registry']:,.0f} بدل {usual:,.0f} المعتاد للياسمين")
    return {k: v for k, v in groups.items() if v}


def elsewhere_for(declarations):
    """Declarations already claimed on a finance card other than عمران / الياسمين / سلة الرحائب."""
    if not declarations:
        return {}
    try:
        with db() as c:
            rows = c.execute('''SELECT d.customs_ref, p.name FROM finance_documents d JOIN finance_party_display p ON p.id=d.counterparty_id
                WHERE d.customs_ref = ANY(%s) AND d.kind='claim' AND d.status NOT IN ('void','reversed')''', (list(declarations),)).fetchall()
    except Exception:
        return {}
    return {r['customs_ref']: r['name'] for r in rows
            if not any(x in r['name'] for x in ('عمران', 'الياسمين', 'ياسمين', 'سلة'))}


def total(rows):
    return sum((r['total'] for r in rows if r['total'] is not None), Decimal(0))


def pdf(party, rows, period):
    from app.finance_monthly_pdf import Report
    from app.finance_pdf_table import table
    f = (lambda x: '—' if x is None else f'{x:,.2f}')
    ltr = (lambda s: ' '.join(reversed(s.split())) if s.isascii() else s)
    rep = Report('كشف بيانات الاستيراد — ' + party, period)
    body = []
    for i, r in enumerate(rows, 1):
        body.append([str(i), r['date'], r['declaration'], ltr(r['invoice']), f(r['value']), f(r['zakat']), f(r['registry']), f(r['vat']),
                     f(r['total']) if r['value'] is not None else 'بدون قيم'])
    n = sum(1 for r in rows if r['value'] is not None)
    body.append(['', '', '', f'الإجمالي: {n} بيان', f(sum((r['value'] or 0 for r in rows), Decimal(0))),
                 f(sum((r['zakat'] or 0 for r in rows), Decimal(0))), f(sum((r['registry'] or 0 for r in rows), Decimal(0))),
                 f(sum((r['vat'] or 0 for r in rows), Decimal(0))), f(total(rows))])
    table(rep, ['م', 'التاريخ', 'رقم البيان', 'رقم الفاتورة', 'قيمة الفاتورة', 'الزكاة', 'السجل', 'الضريبة', 'المبلغ'], body,
          [0.04, 0.09, 0.08, 0.17, 0.12, 0.1, 0.1, 0.12, 0.18], size=7.5)
    rep.y -= 8
    rep.line(f'إجمالي {party}: {f(total(rows))} ريال', bold=True, size=12)
    for r in rows:
        for issue in r['issues']:
            rep.line(f"• البيان {r['declaration']}: {issue}", size=9, gap=2)
    return rep.finish()


def summary(groups, sheet_total):
    lines = ['📊 فرز كشف الاستيراد:']
    for party, rows in groups.items():
        n = sum(1 for r in rows if r['value'] is not None)
        lines.append(f'• {party}: {n} بيان — {total(rows):,.2f} ريال' + (' (مستبعد من عمران والياسمين)' if party not in (YASMEN, OMRAN, HOLD) else ''))
    allsum = sum((total(r) for r in groups.values()), Decimal(0))
    lines.append(f'المجموع {allsum:,.2f}' + (f' — إجمالي الكشف {sheet_total:,.2f}' if sheet_total is not None else ''))
    if sheet_total is not None and abs(allsum - sheet_total) > 0:
        lines.append(f'الفرق {allsum - sheet_total:,.2f} ريال: كسور تقريب في عمود الإجمالي' if abs(allsum - sheet_total) < 10 else
                     f'⚠️ الفرق {allsum - sheet_total:,.2f} ريال — صف ناقص أو مقروء غلط، راجع الجدول')
    notes = [f"• البيان {r['declaration']} ({r['invoice'] or '—'}): {i}" for rows in groups.values() for r in rows for i in r['issues']]
    if notes:
        lines += ['', 'للمراجعة:'] + notes[:20]
    return '\n'.join(lines)


def save(groups, sheet_total, period):
    with db() as c:
        c.execute('''CREATE TABLE IF NOT EXISTS import_splits(id BIGSERIAL PRIMARY KEY, period TEXT NOT NULL, data TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL)''')
        data = {p: [{k: (str(v) if isinstance(v, Decimal) else v) for k, v in r.items()} for r in rows] for p, rows in groups.items()}
        return c.execute('INSERT INTO import_splits(period,data,created_at) VALUES(%s,%s,%s) RETURNING id',
                         (period, json.dumps(data, ensure_ascii=False), utcnow())).fetchone()['id']


def load(split_id):
    with db() as c:
        row = c.execute('SELECT * FROM import_splits WHERE id=%s', (split_id,)).fetchone()
    if not row:
        return None, ''
    groups = {p: [{k: (_d(v) if k in ('value', 'zakat', 'registry', 'vat', 'other', 'total') else v) for k, v in r.items()} for r in rows]
              for p, rows in json.loads(row['data']).items()}
    return groups, row['period']


def run(row, chat=None, period=''):
    from app.transport_desk import run_async
    got = run_async(lambda: extract(bytes(row['data']), row.get('mime') or ''), timeout=200)
    if not got or not got.get('rows'):
        return 'ما قدرت أقرأ صفوف الجدول من الملف؛ أرسله بصورة أوضح أو ملف Excel.'
    rows = check(got['rows'])
    groups = classify(rows, elsewhere_for({r['declaration'] for r in rows}))
    sheet_total = _d(got.get('sheet_total'))
    period = period or 'سلة الرحائب — كشف الاستيراد'
    split_id = save(groups, sheet_total, period)
    text = summary(groups, sheet_total) + f'\n\nالملفات: /finance/import-split/{split_id} في المكتب.'
    if chat and chat[0] and chat[1] and chat[0] != 'office':
        from app.advance_reconcile import send_pdf
        for party, prow in groups.items():
            ok = run_async(lambda p=party, r=prow: send_pdf(chat, pdf(p, r, period), f'Afaq-Import-{split_id}-{len(r)}.pdf',
                                                         f'كشف {p} — {total(r):,.2f} ريال'), timeout=90)
            text += f'\n📎 كشف {party} ' + ('أُرسل PDF' if ok else '— تعذر الإرسال الآن')
    return text


from fastapi import APIRouter, HTTPException, Request  # noqa: E402
from fastapi.responses import HTMLResponse, Response  # noqa: E402

router = APIRouter()


@router.get('/finance/import-split/{split_id}', response_class=HTMLResponse)
def page(split_id: int, request: Request):
    import html
    from app.finance_workspace import auth
    auth(request)
    groups, period = load(split_id)
    if groups is None:
        raise HTTPException(404, 'غير موجود')
    items = ''.join(f'<li><a href="/finance/import-split/{split_id}/{i}.pdf">{html.escape(p)} — {total(r):,.2f} ريال</a></li>'
                    for i, (p, r) in enumerate(groups.items()))
    return HTMLResponse(f'<!doctype html><html lang="ar" dir="rtl"><meta charset="utf-8"><h1>{html.escape(period)}</h1><ul>{items}</ul></html>',
                        headers={'Cache-Control': 'no-store'})


@router.get('/finance/import-split/{split_id}/{index}.pdf')
def party_pdf(split_id: int, index: int, request: Request):
    from app.finance_workspace import auth
    auth(request)
    groups, period = load(split_id)
    if groups is None or not 0 <= index < len(groups):
        raise HTTPException(404, 'غير موجود')
    party, rows = list(groups.items())[index]
    return Response(pdf(party, rows, period), media_type='application/pdf',
                    headers={'Content-Disposition': f'inline; filename="Afaq-Import-{split_id}-{index}.pdf"', 'Cache-Control': 'no-store'})
