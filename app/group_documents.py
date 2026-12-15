"""Documents posted in the work WhatsApp groups go straight into the shipment files (owner, 4 Dec 2026: «كل قروبات العمل
في الواتساب رقم الوكيل موجود فيها، لماذا لا يستلم المستندات مباشرة من قروبات العمل»).

Until now a group PDF was only read when the message was «important» and nobody from Afaq had answered, and even then
it was only summarised for a department: never registered. Now every PDF in a work group — from a customer, a line or
a team member forwarding it — is read once with the same reader as the private chat; a B/L opens or refreshes its
shipment file, every document that names an open shipment is kept on it and ticked on its checklist, and the file's
history says which group it came from.
"""
import asyncio
import os
import threading

import httpx

from app.storage import db, utcnow

MAX_PER_MESSAGE = 4
_LOCK = threading.Lock()


def init():
    with db() as c:
        c.execute('''CREATE TABLE IF NOT EXISTS group_document_reads(message_id TEXT NOT NULL, idx INTEGER NOT NULL,
            status TEXT NOT NULL, bill TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL DEFAULT '', created_at TIMESTAMPTZ NOT NULL,
            PRIMARY KEY(message_id, idx))''')


def download(m, i, client, key):
    """Bytes of attachment i of a stored group message (media id endpoint first, /attachments/{i} as fallback)."""
    ids = [x for x in str(m.get('media_ids') or '').split(',') if x]
    if i < len(ids):
        r = client.get(f'https://zernio.com/api/v1/whatsapp/media/{ids[i]}', params={'accountId': m['account_id']},
                       headers={'Authorization': 'Bearer ' + key}, follow_redirects=True)
        r.raise_for_status()
        return r.content
    r = client.get(f"https://zernio.com/api/v1/inbox/conversations/{m['conversation_id']}/messages/{m['message_id']}/attachments/{i}",
                   params={'accountId': m['account_id'], 'format': 'json'}, headers={'Authorization': 'Bearer ' + key})
    r.raise_for_status()
    url = (r.json() or {}).get('url')
    return client.get(url).content if url and str(url).startswith('https://') else b''


def register(fields, data, group, filename, caption=''):
    """File one read document. Returns (bill or '', what was done)."""
    from app import shipment_activity, shipment_files, shipment_workflow
    kind = fields.get('document_kind') or ''
    done = ''
    if kind == 'shipping_document' and (fields.get('bill_no') or fields.get('container_numbers')):
        from app import shipping_docs
        try:
            shipping_docs.register(fields, caption)  # opens/refreshes the shipment file and its containers
            done = 'سُجلت البوليصة'
        except Exception as exc:
            print('GROUP_DOC_REGISTER', type(exc).__name__, str(exc)[:120], flush=True)
    try:
        shipment_workflow.note_document(fields)
    except Exception as exc:
        print('GROUP_DOC_TICK', type(exc).__name__, str(exc)[:120], flush=True)
    bill = shipment_files.keep_document(fields, filename, data) or ''
    label = {'shipping_document': 'بوليصة/مستند شحن', 'commercial_invoice': 'فاتورة تجارية', 'customs_declaration': 'بيان جمركي',
             'statement': 'كشف حساب'}.get(kind, fields.get('document_title') or kind or 'مستند')
    if bill:
        shipment_activity.record(bill, f'📎 وصل في قروب «{str(group)[:50]}» مستند: {str(label)[:60]} ({filename}) — حُفظ في الملف')
        done = (done + '، ' if done else '') + 'حُفظ في ملف ' + bill
    return bill, done or 'قُرئ (لا يخص ملف شحنة مفتوح)'


def ingest(m):
    """Read every PDF of one stored group message once."""
    if str(m.get('conversation_id') or '').startswith('waweb:'):
        return []  # read from WhatsApp Web: its files are not at the provider (group_files downloads them on request)
    key = os.getenv('ZERNIO_API_KEY', '')
    n = min(int(m.get('media') or 0), MAX_PER_MESSAGE)
    if not key or not n:
        return []
    from app import load_vision
    init()
    out = []
    with httpx.Client(timeout=40, follow_redirects=False) as client:
        for i in range(n):
            with db() as c:
                if c.execute('SELECT 1 FROM group_document_reads WHERE message_id=%s AND idx=%s', (m['message_id'], i)).fetchone():
                    continue
                c.execute("INSERT INTO group_document_reads(message_id,idx,status,created_at) VALUES(%s,%s,'reading',%s)",
                          (m['message_id'], i, utcnow()))
            status, bill, kind = 'not_pdf', '', ''
            try:
                data = download(m, i, client, key)
                if data.startswith(b'%PDF'):
                    fields = asyncio.run(load_vision.extract_pdf(data)) or {}
                    kind = fields.get('document_kind') or ''
                    filename = f"{(m.get('group_name') or 'group')[:30]}-{str(m['message_id'])[-8:]}-{i + 1}.pdf"
                    bill, status = register(fields, data, m.get('group_name') or '', filename, m.get('text') or '')
                    out.append((bill, kind, status))
                    print('GROUP_DOC_READ', (m.get('group_name') or '')[:30], kind, bill or '-', status[:60], flush=True)
            except Exception as exc:
                status = 'failed: ' + type(exc).__name__
                print('GROUP_DOC_FAILED', type(exc).__name__, str(exc)[:120], flush=True)
            with db() as c:
                c.execute('UPDATE group_document_reads SET status=%s, bill=%s, kind=%s WHERE message_id=%s AND idx=%s',
                          (status[:200], bill, kind[:40], m['message_id'], i))
    return out


def ingest_message(message_id):
    try:
        with db() as c:
            m = c.execute('SELECT * FROM whatsapp_group_messages WHERE message_id=%s', (str(message_id),)).fetchone()
        if m:
            with _LOCK:
                ingest(dict(m))
    except Exception as exc:
        print('GROUP_DOC_FAILED', type(exc).__name__, str(exc)[:120], flush=True)


def kick(message_id):
    threading.Thread(target=ingest_message, args=(message_id,), daemon=True).start()


def backfill(days=2):
    """Once per start: group PDFs of the last days that were never read."""
    try:
        init()
        with db() as c:
            rows = c.execute('''SELECT m.* FROM whatsapp_group_messages m WHERE m.media > 0
                AND m.conversation_id NOT LIKE 'waweb:%%' AND m.received_at > now() - %s * interval '1 day'
                AND NOT EXISTS (SELECT 1 FROM group_document_reads r WHERE r.message_id = m.message_id) ORDER BY m.received_at''',
                             (int(days),)).fetchall()
        n = 0
        for m in rows:
            with _LOCK:
                n += len(ingest(dict(m)))
        print('GROUP_DOC_BACKFILL', len(rows), n, flush=True)
        return n
    except Exception as exc:
        print('GROUP_DOC_BACKFILL_FAILED', type(exc).__name__, str(exc)[:120], flush=True)
        return 0
