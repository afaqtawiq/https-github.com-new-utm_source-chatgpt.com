"""Shipping-line emails never sit unread (owner, 5 Dec 2026: «لقيت عدة رسايل من الوكيل هانق لويد ما رد عليهم المكتب
ولا ارسل لهم المطلوب»). Every new email in the official inbox from a shipping line, terminal or port is put in front of
the owner at once through the general manager's outbox, with the shipment file it names and what it says, so Sultan's
answer is prepared the same hour. Alerts are recorded once per email; nothing is sent to the line from here.
"""
import hashlib
import re

from app.storage import db

LINES = re.compile(r'hlag|hapag|cma-?cgm|msc\.com|maersk|one-line|evergreen|cosco|zim\.com|oocl|yangming|pilship|'
                   r'rsgt|dpworld|bahri|sealead|emirates\s*shipping|gulftainer', re.I)
NAMES = (('hlag', 'Hapag-Lloyd'), ('hapag', 'Hapag-Lloyd'), ('cma', 'CMA CGM'), ('msc', 'MSC'), ('maersk', 'Maersk'),
         ('one-line', 'ONE'), ('evergreen', 'Evergreen'), ('cosco', 'COSCO'), ('oocl', 'OOCL'), ('rsgt', 'RSGT'),
         ('dpworld', 'DP World'))
NOISE = re.compile(r'newsletter|unsubscribe|webinar|marketing|tariff update|surcharge announcement|We received your request|'
                   r'Your Feedback Matters|Online Business Suite|Arch\. Document|This case is now closed', re.I)


def init(c):
    c.execute('''CREATE TABLE IF NOT EXISTS line_mail_alerts(key TEXT PRIMARY KEY, sender TEXT, subject TEXT,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW())''')


def is_line(sender):
    return bool(LINES.search(str(sender or '')))


def line_name(sender):
    s = str(sender or '').lower()
    return next((name for key, name in NAMES if key in s), 'الوكيل الملاحي')


def _key(sender, subject, body):
    return hashlib.sha1('|'.join((str(sender)[:200], str(subject)[:300], ' '.join(str(body or '').split())[:300])).encode()).hexdigest()


def text_for(sender, subject, body):
    from app import shipment_activity
    files = shipment_activity.files_for(f'{subject}\n{body}')
    clean = ' '.join(re.sub(r'(?im)^>.*$', '', str(body or '')).split())
    clean = re.split(r'(?i)\bFrom:\s|\bOn .{5,80} wrote:|-----Original', clean)[0]
    lines = [f'📨 سلطان: إيميل من {line_name(sender)} على البريد الرسمي ينتظر ردنا',
             f'• الموضوع: {str(subject)[:160]}']
    if files:
        lines.append('• ملف الشحنة: ' + '، '.join(f['bill_no'] for f in files))
    lines.append('• نصه: ' + (clean[:600] or '(بدون نص — غالبًا مرفق)'))
    lines.append('اكتب للمدير ما المطلوب إرساله لهم (مثل «أرسل لهاباق البيان والسداد»)، أو «اقرأ إيميل هاباق» للتفاصيل.')
    return '\n'.join(lines)


def alert(sender, subject, body):
    """Queue one owner alert for a new shipping-line email. Returns True when queued."""
    if not is_line(sender) or NOISE.search(f'{subject} {body}'[:2000]):
        return False
    try:
        from app.owner_briefing import _outbox
        with db() as c:
            init(c)
            if not c.execute('INSERT INTO line_mail_alerts(key,sender,subject) VALUES(%s,%s,%s) ON CONFLICT DO NOTHING RETURNING key',
                             (_key(sender, subject, body), str(sender)[:200], str(subject)[:300])).fetchone():
                return False
            _outbox(c)
            c.execute('INSERT INTO owner_outbox(body) VALUES(%s)', (text_for(sender, subject, body)[:3000],))
        print('LINE_MAIL_ALERT', line_name(sender), str(subject)[:80], flush=True)
        return True
    except Exception as exc:
        print('LINE_MAIL_ALERT_FAILED', type(exc).__name__, str(exc)[:120], flush=True)
        return False


def backfill(days=4):
    """Once per start: line emails of the last days that were never alerted (those already sitting unanswered)."""
    try:
        with db() as c:
            if not c.execute("SELECT to_regclass('spacemail_inbox') t").fetchone()['t']:
                return 0
            rows = c.execute(f'''SELECT sender, subject, body FROM spacemail_inbox WHERE duplicate_of IS NULL
                AND imported_at > now() - interval '{int(days)} days' ORDER BY id''').fetchall()
        n = sum(alert(r['sender'], r['subject'], r['body'] or '') for r in rows)
        print('LINE_MAIL_BACKFILL', n, flush=True)
        return n
    except Exception as exc:
        print('LINE_MAIL_BACKFILL_FAILED', type(exc).__name__, str(exc)[:120], flush=True)
        return 0
