"""Owner (2 Dec 2026): «موظف التخليص يتابع إجراءات البيان إلى التخليص، يرسلها في قروب العميل لطلب السداد،
ويطلب من موظف الوكلاء فاتورة إذن التسليم».

- find(importer): the customer's single WhatsApp group on the agent number whose name carries the importer's distinctive
  word (e.g. «مواقيد»). None when no group or more than one matches: then nothing is sent to a group.
- send(conversation_id, text): one text message into that group.
- delivery_order_line(importer, number): Sultan's part — the open shipment file of the same importer gets its D/O
  request prepared for the line (the line email goes out after «نفذ», as before), or a clear task when no line contact.
"""
import re

from app.storage import db

GENERIC = {'شركه', 'شركة', 'مؤسسه', 'مؤسسة', 'للتجاره', 'للتجارة', 'التجاريه', 'التجارية', 'التجاره', 'التجارة', 'تجاره',
           'المحدوده', 'المحدودة', 'محدوده', 'شخص', 'واحد', 'مساهمه', 'مساهمة', 'مقفله', 'مقفلة', 'وشركاه', 'دافئه', 'دافئة',
           'trading', 'company', 'co', 'ltd', 'llc', 'est', 'for', 'the', 'and'}


def _fold(text):
    text = re.sub(r'[إأآ]', 'ا', str(text or '').lower()).replace('ة', 'ه').replace('ى', 'ي')
    return re.sub(r'[^\w\s]', ' ', text)


def keys(importer):
    """Distinctive words of the importer name (3+ letters, not company boilerplate)."""
    out = []
    for w in _fold(importer).split():
        w2 = w[2:] if w.startswith('ال') and len(w) > 4 else w
        if len(w2) >= 3 and w not in GENERIC and w2 not in {_fold(g) for g in GENERIC}:
            out.append(w2)
    return out[:3]


def find(importer, found=None):
    ks = keys(importer)
    if not ks:
        return None
    if found is None:
        from app import statement_groups
        from app.transport_desk import run_async
        found = run_async(statement_groups.groups, timeout=60) or []
    hits = [(cid, name) for cid, name in found if ks[0] in _fold(name)]
    if len(hits) > 1 and len(ks) > 1:
        hits = [h for h in hits if all(k in _fold(h[1]) for k in ks[:2])]
    return hits[0] if len(hits) == 1 else None


def find_named(hint, found):
    """Request #11 (28 Dec 2026): a group the manager names explicitly — exact name first, else the single group whose
    name contains the whole hint. None when none or ambiguous (never a guess)."""
    h = ' '.join(_fold(hint).split())
    if not h:
        return None
    norm = [(cid, name, ' '.join(_fold(name).split())) for cid, name in found]
    exact = [(cid, name) for cid, name, n in norm if n == h]
    if len(exact) == 1:
        return exact[0]
    hits = [(cid, name) for cid, name, n in norm if h in n]
    return hits[0] if len(hits) == 1 else None


def send(conversation_id, text):
    """One text into the group conversation. Returns the provider message id; raises on refusal."""
    import hashlib
    import secrets
    from urllib.parse import quote
    from app import zernio_whatsapp as z
    from app.transport_desk import run_async

    async def go():
        key = 'wa-group-' + hashlib.sha256(text.encode() + conversation_id.encode() + secrets.token_bytes(8)).hexdigest()
        async with z.transport_batch() as batch:
            c = await batch.get_client()
            await z.validate_account(c)
            r = await c.post(z.BASE + '/inbox/conversations/' + quote(conversation_id, safe='') + '/messages',
                             json={'accountId': batch.account, 'message': text}, headers={'Idempotency-Key': key},
                             follow_redirects=False)
        data = r.json() if r.headers.get('content-type', '').startswith('application/json') else {}
        if r.status_code >= 400 or not isinstance(data, dict) or data.get('success') is not True:
            raise z.WhatsAppBlocked(f'رفض واتساب الإرسال للقروب (HTTP {r.status_code})')
        return ((data.get('data') or {}) if isinstance(data.get('data'), dict) else {}).get('messageId') or 'sent'
    out = run_async(go, timeout=60)
    from app import shipment_activity
    shipment_activity.record(text, '💬 أُرسلت رسالة في قروب واتساب: ' + ' '.join(str(text).split())[:140])
    return out


def deliver(importer, text, number, what):
    """Send `text` to the importer's group as Faisal (clearance). Returns a manager line, or '' when no single group."""
    try:
        hit = find(importer)
    except Exception as exc:
        return f'⚠️ تعذر قراءة قروبات واتساب: {type(exc).__name__}'
    if not hit:
        return ''
    try:
        send(hit[0], text)
    except Exception as exc:
        return f"⚠️ تعذر إرسال {what} في قروب «{hit[1]}»: {str(exc)[:120]}"
    try:
        from app import virtual_office
        virtual_office.log('clearance', 'whatsapp_group', 'فيصل', f'{what} — البيان {number} — قروب {hit[1]}', text)
    except Exception:
        pass
    print('CLEARANCE_GROUP_SENT', number, what, hit[1][:60], flush=True)
    return f"✅ فيصل أرسل {what} في قروب «{hit[1]}»."


def delivery_order_line(importer, number):
    """Sultan: request the D/O (and its invoice) from the shipping line for the importer's open shipment file."""
    from app import shipment_workflow as sw
    try:
        sw.init()
        with db() as c:
            rows = c.execute("""SELECT * FROM shipment_files WHERE stage NOT IN ('closed','returned')
                ORDER BY (declaration_no=%s) DESC, updated_at DESC LIMIT 40""", (number,)).fetchall()
        row = next((r for r in rows if r.get('declaration_no') == number or sw.same_party(r['customer'], importer)), None)
        if not row:
            return f'سلطان: لا يوجد ملف شحنة مفتوح لـ{importer} — أرسل البوليصة ليفتح الملف ونطلب إذن التسليم وفاتورته.'
        if not row.get('declaration_no'):
            with db() as c:
                c.execute('UPDATE shipment_files SET declaration_no=%s WHERE id=%s', (number, row['id']))
        step = (sw._steps(row).get('delivery_order') or {}).get('status')
        if step == 'sent':
            return f"سلطان: طلب إذن التسليم للبوليصة {row['bill_no']} مرسل ✅ — يتابع الفاتورة مع الوكيل."
        contact = sw.line_contact(row)
        if not contact:
            return (f"سلطان: اطلب إذن التسليم وفاتورته من وكيل {row.get('shipping_line') or 'الخط'} للبوليصة {row['bill_no']} "
                    '— إيميل الوكيل غير مسجل؛ أضفه من صفحة وكلاء الملاحة.')
        subject, body = sw.do_message(row)
        body = body.replace('advise any charges due', 'send the D/O invoice with all charges due')
        code = sw._prepare(row, 'delivery_order', body, 'طلب إذن التسليم وفاتورته من الوكيل', subject, contact['email'])
        if str(code).startswith('✅'):
            return f"سلطان: {code.lstrip('✅ ')} — طلب إذن التسليم وفاتورته لـ{contact['name']} ({contact['email']})."
        return f"سلطان: جهّز طلب إذن التسليم وفاتورته لـ{contact['name']} ({contact['email']}). " + (code or '')
    except Exception as exc:
        return f'سلطان: تعذر تجهيز طلب إذن التسليم ({type(exc).__name__}).'


def port_group_name(port):
    """The office's port group for the declaration's port (e.g. «ميناء جدة»)."""
    p = _fold(port)
    if 'جده' in p or 'jeddah' in p:
        return 'ميناء جده'
    if 'ملك عبدالله' in p or 'king abdullah' in p:
        return 'ميناء الملك عبدالله'
    if 'دمام' in p:
        return 'ميناء الدمام'
    return ''


def deliver_pdf(names, content, filename, caption, number, what, named=False):
    """Owner (2 Dec 2026): «خلي فيصل يطبع البيان ويرسلو في قروب مواقيد وقروب ميناء جدة». Sends the PDF to each named
    group (customer + port), one single match each. Returns the manager lines."""
    from app import statement_groups
    from app.transport_desk import run_async
    try:
        found = run_async(statement_groups.groups, timeout=60) or []
    except Exception as exc:
        return [f'⚠️ تعذر قراءة قروبات واتساب: {type(exc).__name__}']
    out, done = [], set()
    for name in names:
        if not name:
            continue
        hit = find_named(name, found) if named else find(name, found)
        if not hit:
            # Owner 25 Dec 2026 (Mada invoice #4 not sent): say what the agent number actually sees, so the gap is fixable.
            ks = keys(name)
            near = [n for _, n in found if any(k in _fold(n) for k in ks)]
            if named and len(near) > 1 and any(' '.join(_fold(name).split()) in ' '.join(_fold(n).split()) for n in near):
                near = [n for n in near if ' '.join(_fold(name).split()) in ' '.join(_fold(n).split())]
                out.append(f'⚠️ اسم القروب «{name}» يطابق أكثر من قروب — لم يُرسل {what}. حددي جزءًا أدق من الاسم: '
                           + '، '.join(f'«{n}»' for n in near[:5]) + '.')
                print('GROUP_MATCH_AMBIGUOUS', name[:60], len(near), flush=True)
                continue
            seen = ('القروبات القريبة على رقم الوكيل: ' + '، '.join(f'«{n}»' for n in near[:5]) if near else
                    f'رقم الوكيل يرى {len(found)} قروبًا وليس بينها قروب باسم يحتوي «{"» أو «".join(ks)}»')
            out.append(f'⚠️ ما لقيت قروبًا واحدًا واضحًا لـ«{name}» — لم يُرسل {what} له. {seen}.')
            print('GROUP_MATCH_MISS', name[:60], len(found), '|'.join(n[:40] for n in near[:5]), flush=True)
            continue
        if hit[0] in done:
            continue
        try:
            run_async(lambda: statement_groups.send_pdf(hit[0], content, filename, caption), timeout=90)
            done.add(hit[0])
            out.append(f"✅ فيصل أرسل {what} في قروب «{hit[1]}».")
            print('CLEARANCE_GROUP_PDF', number, hit[1][:60], flush=True)
            try:
                from app import virtual_office
                virtual_office.log('clearance', 'whatsapp_group', 'فيصل', f'{what} — {number} — قروب {hit[1]}', caption)
            except Exception:
                pass
        except Exception as exc:
            out.append(f"⚠️ تعذر إرسال {what} في قروب «{hit[1]}»: {str(exc)[:120]}")
    return out
