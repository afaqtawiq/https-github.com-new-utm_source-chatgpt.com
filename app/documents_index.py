"""One clear index of the work documents (owner, 31 Dec 2026: «المستندات غير مرتبة وغير واضحة»).

Documents live in three places: the company archive, the shipment files and the team inbox. This page shows them together,
each under its company or bill of lading, with a readable Arabic name (type — owner — number) instead of the file name it
arrived with, and lists apart the inbox files that are filed nowhere. The manager files or corrects documents through
/office/documents/file: a copy goes under its company or shipment, a wrong label is corrected; no file is ever deleted.
"""
import datetime as dt
import hashlib
import html
import json
import re
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, Response

from app.storage import db, utcnow

router = APIRouter()
KINDS = {'shipping_document': 'مستند شحن', 'commercial_invoice': 'فاتورة', 'customs_declaration': 'بيان جمركي',
         'statement': 'كشف حساب', 'container_return': 'إرجاع حاوية', 'rate_table': 'جدول أسعار'}
BILL_NAME = re.compile(r'(?:^|[\s_-])B/?L(?:[\s_-]|$)', re.I)


def kind_label(kind, filename=''):
    from app import client_documents, payment_papers
    paid = re.fullmatch(r'payment_(\w+)_(\w+)', str(kind or ''))
    if paid:
        side = 'إيصال سداد' if paid[2] == 'receipt' else 'فاتورة'
        return f'{side} {payment_papers.LABEL.get(paid[1], "")}'.strip()
    if re.search('[\u0621-\u064a]', str(kind or '')):
        return str(kind)  # the label the manager filed it under
    name = re.sub(r'\.[A-Za-z0-9]{2,5}$', '', str(filename or ''))
    if BILL_NAME.search(name):
        return 'بوليصة شحن'
    guess = client_documents.type_of(name.replace('-', ' ').replace('_', ' '))
    if guess != 'other':
        return client_documents.LABEL[guess]
    return KINDS.get(str(kind or ''), 'مستند غير مصنف')


def _fields(raw):
    try:
        value = json.loads(raw or '{}')
        return value if isinstance(value, dict) else {}
    except ValueError:
        return {}


def _join(*parts):
    return ' — '.join(str(p).strip() for p in parts if str(p or '').strip())


def collect():
    """Metadata only; the file bytes are read when one document is opened."""
    from app import client_documents, shipment_files, staff_documents
    client_documents.init()
    shipment_files.init()
    staff_documents.init()
    with db() as c:
        archive = c.execute(f'''SELECT DISTINCT ON (d.company_key,d.doc_type,d.title) d.id,d.company,d.company_key,d.title,d.filename,d.expires_on,
            d.note,d.created_at,COUNT(*) OVER (PARTITION BY d.company_key,d.doc_type,d.title) copies,
            {client_documents.VERIFIED} verified FROM client_documents d WHERE {client_documents.SHOWN}
            ORDER BY d.company_key,d.doc_type,d.title,verified DESC,d.id DESC''').fetchall()
        shipments = c.execute('''SELECT d.id,d.bill_no,d.filename,d.kind,d.created_at,f.customer,f.declaration_no
            FROM shipment_file_docs d LEFT JOIN shipment_files f ON f.bill_no=d.bill_no ORDER BY d.id DESC''').fetchall()
        # Hashes recorded at upload; a file from before that is hashed once here.
        inbox = c.execute("""WITH s AS (SELECT d.id,d.filename,d.fields,d.sender,d.created_at,
                COALESCE(h.sha,encode(sha256(d.data),'hex')) sha
                FROM staff_documents d LEFT JOIN staff_document_sha h ON h.document_id=d.id
                WHERE LEFT(d.sender,19) <> 'office:agriculture:'),
            u AS (SELECT DISTINCT ON (sha) *,COUNT(*) OVER (PARTITION BY sha) copies FROM s ORDER BY sha,(filename='') ,id DESC)
            SELECT * FROM u WHERE NOT EXISTS(SELECT 1 FROM client_documents k WHERE k.sha256=u.sha)
                AND NOT EXISTS(SELECT 1 FROM shipment_file_docs k WHERE k.sha=u.sha)
                AND NOT EXISTS(SELECT 1 FROM document_reviews k WHERE k.place='inbox' AND k.ref=u.sha AND k.status='skip') ORDER BY id DESC""").fetchall()
    return archive, shipments, inbox


def _row(url, title, detail, badge=''):
    e = html.escape
    return (f'<li data-t="{e((title + " " + detail).casefold())}"><a href="{url}" target="_blank">{e(title)}</a>{badge}'
            f'<div class="muted">{e(detail)}</div></li>')


def _day(value):
    from app.shipment_files import RIYADH
    return value.astimezone(RIYADH).strftime('%d/%m/%Y')


def _groups(groups):
    return ''.join(f'<details class="card" open><summary>{html.escape(name)} <span class="muted">({len(rows)})</span></summary>'
                   f'<ul>{"".join(rows)}</ul></details>' for name, rows in groups.items())


def render(archive, shipments, inbox, csrf=''):
    from app.client_documents import NO_EXPIRY
    today = utcnow().date()
    companies, bills, loose, expired = {}, {}, [], 0
    for r in archive:
        if r['title'] in NO_EXPIRY:
            r = dict(r, expires_on=None)
        number = re.search(r'الرقم:\s*([^|]+)', r['note'] or '')
        number = number[1].strip() if number and number[1].strip() != '-' else ''
        hijri = bool(r['expires_on'] and r['expires_on'].year < 1900)  # an old copy stored with its Hijri date as written
        badge = '' if r['verified'] else ' <b class="warn">لم يُراجع</b>'
        if r['expires_on'] and not hijri and r['expires_on'] < today:
            badge, expired = badge + ' <b class="bad">منتهي</b>', expired + 1
        detail = _join(f'ينتهي {r["expires_on"]}' + (' هـ' if hijri else '') if r['expires_on'] else '', f'حُفظ {_day(r["created_at"])}',
                       f'{r["copies"]} نسخ' if r['copies'] > 1 else '', r['filename'])
        companies.setdefault(r['company_key'], (r['company'], []))[1].append(
            _row(f'/office/docs/{r["id"]}', _join(r['title'], r['company'], number), detail, badge))
    for r in shipments:
        bills.setdefault(_join(r['customer'] or 'عميل غير مسجل', r['bill_no'], f'بيان {r["declaration_no"]}' if r['declaration_no'] else ''), []).append(
            _row(f'/office/documents/shipment/{r["id"]}', _join(kind_label(r['kind'], r['filename']), r['customer'], r['bill_no']),
                 _join(f'حُفظ {_day(r["created_at"])}', r['filename'])))
    for r in inbox:
        f = _fields(r['fields'])
        loose.append(_row(f'/office/documents/inbox/{r["id"]}',
                          _join(kind_label(f.get('document_kind'), r['filename']), f.get('consignee'), f.get('bill_no')),
                          _join(f'رقم الاستلام {r["id"]}', 'رُفع من المكتب' if r['sender'].startswith('office:') else 'وصل على واتساب',
                                _day(r['created_at']), f'مكرر {r["copies"]} مرات' if r['copies'] > 1 else '', r['filename'] or 'بدون اسم')))
    kpis = ''.join(f'<div class="card kpi"><span>{label}</span><b>{n}</b></div>' for label, n in (
        ('شركات', len(companies)), ('ملفات شحنات', len(bills)), ('بانتظار الترتيب', len(loose)), ('مستندات منتهية', expired)))
    empty = '<p class="muted">لا يوجد.</p>'
    return (f'<meta name="csrf" content="{html.escape(csrf)}"><style>'
            'summary{cursor:pointer;font-weight:bold}ul{list-style:none;padding:0;margin:8px 0}li{padding:8px 0;border-bottom:1px solid #1d3a4f}'
            'li a{overflow-wrap:anywhere}.muted{overflow-wrap:anywhere}.card{margin-bottom:10px}.card.kpi{padding:12px 16px}.bad{color:#ff8a8a}.warn{color:#ffd166}'
            '#q{width:100%;box-sizing:border-box;padding:12px;margin:14px 0;border-radius:10px;border:1px solid #28475d;background:#0b1c29;color:#eef6fb;font-size:16px}</style>'
            '<p><a href="/office/archive">← سلمى، أمينة المستندات</a></p><h1>📁 فهرس المستندات</h1>'
            f'<div class="grid">{kpis}</div>'
            '<input id="q" type="search" aria-label="بحث في المستندات" placeholder="ابحث باسم الشركة أو نوع المستند أو رقم البوليصة">'
            f'<h2>بانتظار الترتيب</h2><p class="muted">ملفات وصلت ولم تُحفظ تحت شركة أو شحنة.</p>'
            + (_groups({'ملفات غير مرتبة': loose}) if loose else empty)
            + '<h2>الشركات</h2>' + (''.join(_groups({name: rows}) for name, rows in companies.values()) or empty)
            + '<h2>الشحنات</h2>' + (_groups(bills) or empty)
            + '''<script>q.oninput=()=>{const w=q.value.toLowerCase().trim().split(/\\s+/);document.querySelectorAll('li[data-t]').forEach(l=>{
l.hidden=!w.every(x=>l.dataset.t.includes(x))});document.querySelectorAll('details').forEach(d=>{d.hidden=!d.querySelector('li:not([hidden])')})}</script>''')


@router.get('/office/documents', response_class=HTMLResponse)
def documents_page(request: Request):
    from app.virtual_office import _admin, _page
    session = _admin(request)
    page = _page('فهرس المستندات', render(*collect(), session.get('csrf') or ''))
    page.headers['Cache-Control'] = 'no-store, private'
    return page


@router.get('/office/documents/{place}/{doc_id}')
def open_document(place: str, doc_id: int, request: Request):
    from app.virtual_office import _admin
    _admin(request)
    with db() as c:
        if place == 'shipment':
            row = c.execute('SELECT filename,mime,kind,bill_no,data FROM shipment_file_docs WHERE id=%s', (doc_id,)).fetchone()
        elif place == 'inbox':
            row = c.execute("""SELECT filename,mime,fields,data FROM staff_documents WHERE id=%s
                AND LEFT(sender,19) <> 'office:agriculture:'""", (doc_id,)).fetchone()
        else:
            row = None
    if not row:
        raise HTTPException(404, 'المستند غير موجود')
    data = bytes(row['data'])
    from app.staff_documents import kind_of
    kind, mime = kind_of(row['filename'], data)
    mime = mime if kind else 'application/octet-stream'
    f = _fields(row.get('fields'))
    name = _join(kind_label(row.get('kind') or f.get('document_kind'), row['filename']), row.get('bill_no') or f.get('bill_no') or doc_id)
    suffix = {'application/pdf': '.pdf', 'image/jpeg': '.jpg', 'image/png': '.png', 'image/webp': '.webp'}.get(mime)
    if not suffix:
        found = re.search(r'\.[A-Za-z0-9]{2,5}$', row['filename'] or '')
        suffix = found[0] if found else ''
    where = 'inline' if mime == 'application/pdf' or mime.startswith('image/') else 'attachment'
    return Response(data, media_type=mime, headers={
        'Content-Disposition': f"{where}; filename*=UTF-8''" + quote(re.sub(r'[/\\\r\n]', '-', name) + suffix, safe=''),
        'Cache-Control': 'no-store, private', 'X-Content-Type-Options': 'nosniff'})


def _text(value, limit):
    return ' '.join(str(value or '').split())[:limit]


def _review(c, place, ref, status, actor):
    c.execute("""INSERT INTO document_reviews(place,ref,status,reviewed_by,reviewed_at) VALUES(%s,%s,%s,%s,%s)
        ON CONFLICT(place,ref) DO UPDATE SET status=EXCLUDED.status,reviewed_by=EXCLUDED.reviewed_by,reviewed_at=EXCLUDED.reviewed_at""",
              (place, str(ref), status, actor, utcnow()))


def file_one(item, actor):
    """File or relabel one document. `to` is company, shipment or skip (not a work document: hidden from the lists)."""
    from app import client_documents as cd
    place, to = item.get('place'), item.get('to')
    if place not in ('inbox', 'archive', 'shipment') or to not in ('company', 'shipment', 'skip'):
        raise ValueError('حدد مكان المستند ووجهته.')
    if type(item.get('id')) is not int or item['id'] <= 0:
        raise ValueError('رقم المستند غير صحيح.')
    title, number, company = _text(item.get('title'), 80), _text(item.get('number'), 80), _text(item.get('company'), 120)
    expires = dt.date.fromisoformat(item['expires']) if item.get('expires') else None
    if expires and not 1990 <= expires.year <= 2100:
        raise ValueError('اكتب تاريخ الانتهاء بالميلادي.')
    if to != 'skip' and len(title) < 3:
        raise ValueError('اكتب نوع المستند.')
    with db() as c:
        c.execute('SELECT pg_advisory_xact_lock(73002231)')  # the same lock as the inbox clean-up
        table = {'inbox': 'staff_documents', 'archive': 'client_documents', 'shipment': 'shipment_file_docs'}[place]
        private = " AND LEFT(sender,19) <> 'office:agriculture:'" if place == 'inbox' else ''
        row = c.execute(f'SELECT * FROM {table} WHERE id=%s{private}', (item['id'],)).fetchone()
        if not row:
            raise ValueError('المستند غير موجود.')
        data = bytes(row['data'])
        sha = hashlib.sha256(data).hexdigest()
        if to == 'skip':
            if place == 'shipment':
                raise ValueError('مستند الشحنة يُصحح اسمه فقط.')
            _review(c, place, row['id'] if place == 'archive' else sha, 'skip', actor)
        elif to == 'shipment':
            bill = _text(item.get('bill'), 40).upper()
            if not c.execute('SELECT 1 FROM shipment_files WHERE bill_no=%s', (bill,)).fetchone():
                raise ValueError(f'لا يوجد ملف شحنة برقم {bill}.')
            if place == 'shipment':
                if row['bill_no'] != bill:
                    raise ValueError('المستند محفوظ على شحنة أخرى.')
                c.execute('UPDATE shipment_file_docs SET kind=%s WHERE id=%s', (title, row['id']))
            else:
                c.execute("""INSERT INTO shipment_file_docs(bill_no,filename,mime,kind,data,sha,created_at) VALUES(%s,%s,%s,%s,%s,%s,%s)
                    ON CONFLICT(bill_no,sha) DO UPDATE SET kind=EXCLUDED.kind""",
                          (bill, row['filename'][:160], row['mime'] or '', title, data, sha, row['created_at']))
                if place == 'archive':
                    _review(c, 'archive', row['id'], 'skip', actor)
        else:
            key = cd.key_of(company)
            if not key:
                raise ValueError('اكتب اسم الشركة.')
            if place == 'shipment':
                raise ValueError('مستند الشحنة يبقى على شحنته.')
            kind = item.get('kind') or next((k for k, label in cd.LABEL.items() if label == title), 'other')
            if kind != 'other' and kind not in cd.LABEL:
                raise ValueError('نوع المستند غير معروف.')
            note = f'النوع: {title} | المنشأة: {company} | الرقم: {number or "-"} | الانتهاء: {expires or "-"}'
            twin = c.execute('SELECT id FROM client_documents WHERE company_key=%s AND sha256=%s', (key, sha)).fetchone()
            doc_id = twin['id'] if twin else row['id'] if place == 'archive' else None
            if doc_id:
                c.execute('UPDATE client_documents SET company=%s,company_key=%s,doc_type=%s,title=%s,expires_on=%s,note=%s WHERE id=%s',
                          (company, key, kind, title, expires, note, doc_id))
                if place == 'archive' and doc_id != row['id']:
                    _review(c, 'archive', row['id'], 'skip', actor)  # the same file is already under the right company
            else:
                doc_id = c.execute("""INSERT INTO client_documents(company,company_key,doc_type,title,filename,mime,data,sha256,expires_on,note,
                    added_by,created_at) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                                   (company, key, kind, title, row['filename'] or 'document', row['mime'] or '', data, sha, expires, note,
                                    actor, utcnow())).fetchone()['id']
            _review(c, 'archive', doc_id, 'ok', actor)
    print('DOCUMENT_FILED', place, item['id'], to, flush=True)


@router.post('/office/documents/file')
async def file_documents(request: Request):
    import hmac
    from starlette.concurrency import run_in_threadpool
    from app import client_documents, shipment_files, staff_documents
    from app.virtual_office import _admin
    session = _admin(request)
    if not hmac.compare_digest(str(session.get('csrf') or ''), request.headers.get('x-csrf-token', '')) or not session.get('csrf'):
        raise HTTPException(403, 'حدّث الصفحة ثم أعد المحاولة.')
    body = await request.json()
    items = body.get('items') if isinstance(body, dict) else None
    if not isinstance(items, list) or not 1 <= len(items) <= 100 or not all(isinstance(x, dict) for x in items):
        raise HTTPException(400, 'أرسل من 1 إلى 100 مستند.')
    actor = str(session.get('name') or session.get('email') or 'المدير')[:80]

    def run():
        client_documents.init(), shipment_files.init(), staff_documents.init()
        out = []
        for x in items:
            try:
                file_one(x, actor)
                out.append({'place': x.get('place'), 'id': x.get('id'), 'ok': True})
            except (ValueError, TypeError) as exc:
                out.append({'place': x.get('place'), 'id': x.get('id'), 'ok': False, 'error': str(exc)[:200]})
        return out
    return {'results': await run_in_threadpool(run)}
