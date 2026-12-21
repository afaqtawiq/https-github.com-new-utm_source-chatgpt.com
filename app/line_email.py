"""An email to a shipping line WITH the shipment's files attached (owner, 21 Dec 2026: «ابدا» — Sultan's send_email
could not attach anything, so he wrote «يشمل كل المستندات» over a text-only email and once invented his own «نفذ»
code; another email went to saudiarabia@servi.hapag-lloyd.com, an address that is not the line's).

- the recipient must be an address registered in the shipping-agents directory (exact match);
- the files are the team documents named by id (staff_documents) and/or the documents kept in the shipment file;
- nothing goes out before «نفذ CODE»; the confirmation lists every attachment by name and size, and the payload keeps
  only the ids, so what is sent is exactly what was listed."""
import re

from app.storage import db

MAX_TOTAL = 18 * 1024 * 1024


def registered(address):
    """The address exactly as registered in the shipping-agents directory, or None."""
    a = str(address or '').strip().lower()
    if not re.fullmatch(r'[^@\s]+@[^@\s]+\.[a-z]{2,}', a):
        return None
    with db() as c:
        if not c.execute("SELECT to_regclass('shipping_agent_contacts') t").fetchone()['t']:
            return None
        row = c.execute("SELECT email FROM shipping_agent_contacts WHERE lower(email)=%s AND status='active' LIMIT 1", (a,)).fetchone()
    return row['email'].strip() if row else None


def _ids(value):
    if isinstance(value, (list, tuple)):
        raw = ' '.join(str(x) for x in value)
    else:
        raw = str(value or '')
    return [int(x) for x in dict.fromkeys(re.findall(r'\d+', raw))][:12]


def files(doc_ids=(), bill='', shipment_docs=False):
    """[(source, id, filename, mime, data)] — team documents by id, then the shipment file's documents if asked."""
    out = []
    from app import staff_documents
    for i in _ids(doc_ids):
        row = staff_documents.by_id(i)
        if row and row.get('data'):
            out.append(('sd', i, row.get('filename') or f'document-{i}.pdf', row.get('mime') or 'application/pdf', bytes(row['data'])))
    if shipment_docs and bill:
        from app import shipment_files
        shipment_files.init()
        with db() as c:
            for r in c.execute('SELECT id, filename, mime, data FROM shipment_file_docs WHERE upper(bill_no)=%s ORDER BY id',
                               (str(bill).upper(),)).fetchall():
                out.append(('sf', r['id'], r['filename'] or f"{bill}-{r['id']}.pdf", r['mime'] or 'application/pdf', bytes(r['data'])))
    seen, unique = set(), []
    for f in out:
        key = (f[2], len(f[4]))
        if key not in seen:
            seen.add(key)
            unique.append(f)
    return unique


def prepare(a, pending):
    """Validate and return the confirmation text with a real «نفذ» code (from `pending`)."""
    to = registered(a.get('to'))
    if not to:
        return (f"العنوان «{str(a.get('to') or '')[:80]}» غير مسجل في دليل وكلاء الملاحة؛ لم أجهز شيئًا. "
                'افتح shipping_agents_directory وخذ العنوان كما هو مسجل (هاباغ لويد: saudiarabia@service.hlag.com).')
    bill = re.sub(r'[^A-Za-z0-9]', '', str(a.get('bill') or '')).upper()
    subject = ' '.join(str(a.get('subject') or '').split())[:200]
    body = str(a.get('body') or '').strip()[:6000]
    if not subject or len(body) < 10:
        return 'العنوان ونص الإيميل مطلوبان.'
    found = files(a.get('doc_ids'), bill, bool(a.get('shipment_docs')))
    if not found:
        return ('ما لقيت ملفًا واحدًا لأرفقه (doc_ids من team_documents، أو shipment_docs=true لمستندات ملف الشحنة). '
                'لم أجهز شيئًا — لا يُرسل إيميل يقول إن المستندات مرفقة وهي غير مرفقة.')
    total = sum(len(f[4]) for f in found)
    if total > MAX_TOTAL:
        return f'المرفقات {total / 1048576:.1f} ميجا وتتجاوز حد البريد (18 ميجا)؛ قلل الملفات.'
    token = pending({'tool': 'line_email', 'to': to, 'subject': subject, 'body': body, 'bill': bill,
                     'files': [[f[0], f[1]] for f in found]})
    listing = '\n'.join(f'  📎 {f[2]} ({len(f[4]) / 1024:.0f} KB)' for f in found)
    return (f'📧 جاهز إلى {to}\nالعنوان: {subject}\nالمرفقات ({len(found)}):\n{listing}\n\nالنص:\n{body[:1500]}\n\n'
            f'للإرسال اكتب: نفذ {token}')


def execute(c, action, user_id):
    from app import spacemail, staff_documents, shipment_files
    to = registered(action.get('to'))
    if not to:
        return 'العنوان لم يعد مسجلًا في دليل الوكلاء؛ لم يُرسل شيء.'
    attach = []
    for source, i in action.get('files') or []:
        if source == 'sd':
            row = staff_documents.by_id(int(i))
            if row and row.get('data'):
                attach.append((row.get('filename') or f'document-{i}.pdf', row.get('mime') or 'application/pdf', bytes(row['data'])))
                continue
        elif source == 'sf':
            shipment_files.init()
            row = c.execute('SELECT filename, mime, data FROM shipment_file_docs WHERE id=%s', (int(i),)).fetchone()
            if row:
                attach.append((row['filename'] or f'doc-{i}.pdf', row['mime'] or 'application/pdf', bytes(row['data'])))
                continue
        return f'ملف مرفق ({source}:{i}) لم يعد محفوظًا؛ لم يُرسل شيء — جهّز الإيميل من جديد.'
    try:
        spacemail.send(user_id, to, action['subject'], action['body'], attach)
    except Exception as exc:
        return 'تعذر إرسال البريد (' + type(exc).__name__ + '). لم أعد المحاولة.'
    print('LINE_EMAIL_SENT', action.get('bill'), to, len(attach), flush=True)
    return f"✅ أُرسل البريد إلى {to} ومعه {len(attach)} مرفق: " + '، '.join(a[0] for a in attach)
