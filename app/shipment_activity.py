"""One record per shipment of everything that happened to it (owner, 3 Dec 2026: «ممارسة حقيقية لشحنة حقيقية كشفت عن
خلل كبير» — Sultan said no D/O email existed although one went at 2:17 and the payment proof at 3:34: each desk saw a
different part). Every official email in or out, every WhatsApp group message and every payment/charge that names a
shipment (B/L, container or declaration number of an open file) is written into that file's history, and the file card
shows the latest entries to every desk.
"""
import re

from app.storage import db

CONTAINER = re.compile(r'\b([A-Z]{4})\s?(\d{6})\s?-?\s?(\d)\b')
TOKEN = re.compile(r'\b[A-Z0-9]{8,25}\b')
DECLARATION = re.compile(r'(?<!\d)(\d{6,7})(?!\d)')


def refs(text):
    """Candidate references in a text: containers (spaces/dashes removed), B/L-like tokens, declaration numbers."""
    t = str(text or '').upper()
    out = [a + b + c for a, b, c in CONTAINER.findall(t)]
    out += [x for x in TOKEN.findall(t) if re.search(r'\d{4}', x) and re.search(r'[A-Z]', x)]
    out += DECLARATION.findall(t)
    return list(dict.fromkeys(out))[:30]


def files_for(text):
    """Open shipment files that one of the references names exactly."""
    found = refs(text)
    if not found:
        return []
    try:
        from app import shipment_files
        shipment_files.init()
        with db() as c:
            rows = c.execute('''SELECT id, bill_no, containers, declaration_no FROM shipment_files
                WHERE stage NOT IN ('closed') ORDER BY updated_at DESC LIMIT 800''').fetchall()
    except Exception:
        return []
    hits = []
    for r in rows:
        keys = {r['bill_no'].upper()} | {str(x).upper().replace(' ', '') for x in _boxes(r['containers'])}
        if r.get('declaration_no'):
            keys.add(str(r['declaration_no']))
        if keys & set(found):
            hits.append(r)
    return hits[:5]


def _boxes(raw):
    import json
    try:
        return json.loads(raw or '[]')
    except ValueError:
        return []


def record(text, entry):
    """Append `entry` to the history of every open file `text` names. Never raises; returns the bills touched."""
    try:
        hits = files_for(text)
        if not hits:
            return []
        from app.shipment_files import _log
        from app.storage import utcnow
        with db() as c:
            for h in hits:
                row = c.execute('SELECT * FROM shipment_files WHERE id=%s', (h['id'],)).fetchone()
                if not row or entry[:120] in str(row.get('history') or ''):
                    continue
                c.execute('UPDATE shipment_files SET history=%s, updated_at=%s WHERE id=%s', (_log(row, entry[:300]), utcnow(), h['id']))
        bills = [h['bill_no'] for h in hits]
        print('SHIPMENT_ACTIVITY', ','.join(bills), entry[:80], flush=True)
        return bills
    except Exception as exc:
        print('SHIPMENT_ACTIVITY_FAILED', type(exc).__name__, str(exc)[:120], flush=True)
        return []


def mail_out(recipient, subject, body, files=0):
    return record(f'{subject}\n{body}', f"📧 أُرسل إيميل من البريد الرسمي إلى {recipient}: «{str(subject)[:120]}»"
                  + (f' + {files} مرفق' if files else ''))


def mail_in(sender, subject, body):
    return record(f'{subject}\n{body}', f"📥 إيميل وارد من {str(sender)[:80]}: «{str(subject)[:120]}»")


def group_message(group, text, outgoing=False, who=''):
    head = f"💬 {'أُرسل في' if outgoing else 'وصل في'} قروب «{str(group)[:50]}»" + (f' ({who})' if who else '')
    return record(text, head + ': ' + ' '.join(str(text or '').split())[:140])


def backfill(days=14):
    """Once per start: official emails already sent/received in the last days, into their files."""
    try:
        with db() as c:
            sent = c.execute(f'''SELECT recipient, subject, created_at FROM office_mail_log
                WHERE created_at > now() - interval '{int(days)} days' ORDER BY id''').fetchall() \
                if c.execute("SELECT to_regclass('office_mail_log') t").fetchone()['t'] else []
            got = c.execute(f'''SELECT sender, subject, body FROM spacemail_inbox
                WHERE imported_at > now() - interval '{int(days)} days' AND duplicate_of IS NULL ORDER BY id''').fetchall() \
                if c.execute("SELECT to_regclass('spacemail_inbox') t").fetchone()['t'] else []
        n = 0
        for r in sent:
            n += bool(record(r['subject'], f"📧 أُرسل إيميل من البريد الرسمي إلى {r['recipient']}: «{str(r['subject'])[:120]}» "
                                           f"({r['created_at'].strftime('%d/%m %H:%M')} UTC)"))
        for r in got:
            n += bool(mail_in(r['sender'], r['subject'], (r['body'] or '')[:4000]))
        print('SHIPMENT_ACTIVITY_BACKFILL', n, flush=True)
        return n
    except Exception as exc:
        print('SHIPMENT_ACTIVITY_BACKFILL_FAILED', type(exc).__name__, str(exc)[:120], flush=True)
        return 0


def recent_lines(row, n=8):
    import json
    try:
        hist = json.loads(row.get('history') or '[]')
    except ValueError:
        hist = []
    return hist[-n:]
