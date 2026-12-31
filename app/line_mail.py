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


DO = r'(?:delivery\s+order|\bD/?O\b)'
# The line's own statement that the D/O is in FASAH; a request, a condition or a negation never counts.
LINKED = re.compile(DO + r'[^.?!\n]{0,60}?\b(?:has|have|is|was)\s+(?:already\s+|now\s+|been\s+|successfully\s+){0,3}'
                    r'(?:linked|approved|released|issued)\b|تم\s+(?:ربط|إصدار|اصدار|اعتماد)\s+(?:إذن|اذن)\s+التسليم', re.I)
NOT_LINKED = re.compile(r'\b(?:not|once|after|when|until|unless|if|will|cannot|before)\b|n\'t\b|لم\s|بعد\s|عند\s|إذا\s', re.I)


def own_text(body):
    """What the sender wrote, without the quoted thread."""
    clean = ' '.join(re.sub(r'(?im)^>.*$', '', str(body or '')).split())
    return re.split(r'(?i)\bFrom:\s|\bOn .{5,80} wrote:|-{5,}\s*Original', clean)[0]


def says_linked(body):
    return any(LINKED.search(s) and not NOT_LINKED.search(s) for s in re.split(r'(?<=[.!?؟])\s+', own_text(body)))


def record_linked(subject, body):
    """Close «ربط الإذن» on the ONE file the subject names. Two bills in one subject stay for a person to confirm."""
    from app import do_chain, shipment_activity
    files = shipment_activity.files_for(subject)
    if len(files) != 1 or not says_linked(body):
        return ''
    do_chain.record(files[0]['bill_no'], 'linked', 'أكده الخط بالإيميل', 'سلطان', announce=False)
    return files[0]['bill_no']


def text_for(sender, subject, body):
    from app import shipment_activity
    files = shipment_activity.files_for(f'{subject}\n{body}')
    clean = own_text(body)
    if says_linked(body):
        named = shipment_activity.files_for(subject) or files
        return '\n'.join([f'🟢 سلطان: {line_name(sender)} أكد ربط إذن التسليم',
                          '• البوليصة: ' + ('، '.join(f['bill_no'] for f in named) or str(subject)[:160]),
                          '• نصه: ' + clean[:300], '➡️ فيصل/خالد: تأكدوا في فسح واحجزوا موعد الشاحنة.'])
    lines = [f'📨 سلطان: إيميل من {line_name(sender)} على البريد الرسمي ينتظر ردنا',
             f'• الموضوع: {str(subject)[:160]}']
    if files:
        lines.append('• ملف الشحنة: ' + '، '.join(f['bill_no'] for f in files))
    lines.append('• نصه: ' + (clean[:600] or '(بدون نص — غالبًا مرفق)'))
    lines.append('اكتب للمدير ما المطلوب إرساله لهم (مثل «أرسل لهاباق البيان والسداد»)، أو «اقرأ إيميل هاباق» للتفاصيل.')
    return '\n'.join(lines)


RETURN_ADVICE = re.compile(r'free\s*time\s+has\s+been\s+(?:successfully\s+)?extended|return\s+(?:your|the)\s+(?:empty\s+)?containers?\b|'
                           r'empty\s+return\s+(?:advice|acceptance|approval)|kindly\s+accept\s+the\s+below', re.I)
CONTAINER = re.compile(r'\b([A-Z]{3}U)\s?(\d{7})\b')
# Depots whose location was confirmed from the line's own link (TEMU8961695, 31 Dec 2026).
DEPOTS = {'INQLHA': ('ساحة انقله INQLHA — جدة', 'https://maps.google.com/?q=21.2534101,39.2109317')}


def forward_return_advice(sender, subject, body):
    """The line approved an empty return: tell the container's driver/carrier on WhatsApp at once (owner, 31 Dec 2026:
    «المفروض يتابع الايميل ويرسل للناقل مجرد وصول الرد»). Returns lines for the owner alert."""
    text = f'{subject}\n{own_text(body)}'
    if not RETURN_ADVICE.search(text):
        return []
    from app import container_returns
    containers = list(dict.fromkeys(a + b for a, b in CONTAINER.findall(text.upper())))
    if not containers:
        return []
    depot_m = re.search(r'Dear\s+([A-Z][A-Z0-9&-]{2,30})\s+depot', text, re.I)
    depot_key = depot_m.group(1).upper() if depot_m else ''
    depot, link = DEPOTS.get(depot_key, (f'ساحة {depot_key}' if depot_key else 'الساحة المحددة من الخط', ''))
    until = re.search(r'\b(20\d\d-[A-Za-z]{3}-\d{1,2}|\d{1,2}[/-]\d{1,2}[/-]20\d\d)\b', text)
    out = []
    container_returns.init()
    for cont in containers[:3]:
        with db() as c:
            init(c)
            row = c.execute('SELECT * FROM container_returns WHERE container=%s', (cont,)).fetchone()
            first = c.execute('INSERT INTO line_mail_alerts(key,sender,subject) VALUES(%s,%s,%s) ON CONFLICT DO NOTHING RETURNING key',
                              ('return:' + cont + ':' + depot_key, str(sender)[:200], str(subject)[:300])).fetchone()
        if not first:
            continue
        phone = (row or {}).get('driver_phone')
        if not phone:
            out.append(f'⚠️ إذن إرجاع {cont} وصل ({depot}) لكن ما عندي رقم الناقل — اكتب: «حاوية {cont} رقم السائق 05xxxxxxxx» وأرسله له.')
            continue
        msg = (f'✅ إذن إرجاع الحاوية الفاضية {cont} وصل من {line_name(sender)}.\n'
               f'رجّعها إلى {depot}' + (f' قبل نهاية {until.group(1)}' if until else '') + '.'
               + (f'\nالموقع: {link}' if link else '') + '\nبعد التسليم أرسل لنا صورة الـ EIR.\n'
               f'✅ کنٹینر {cont} کی واپسی کی اجازت آ گئی ہے۔ {depot_key or "ڈپو"} میں جمع کرائیں اور EIR کی تصویر بھیجیں۔')
        try:
            from app.manager_actions import deliver
            deliver(phone, msg)
            with db() as c:
                container_returns.event(c, row['id'], 'return_advice_sent', f'{depot} — {line_name(sender)}', 'line_mail')
            out.append(f'📤 أُرسل إذن الإرجاع للناقل (+{str(phone).lstrip("+")}) على واتساب — {cont} → {depot}.')
            print('LINE_MAIL_RETURN_FORWARDED', cont, depot_key, flush=True)
        except Exception as exc:
            out.append(f'⚠️ تعذر إرسال إذن إرجاع {cont} للناقل (+{str(phone).lstrip("+")}): {type(exc).__name__} — أرسله يدويًا.')
    return out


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
        try:
            extra = forward_return_advice(sender, subject, body)
        except Exception as exc:
            extra = [f'⚠️ تعذر تحويل إذن الإرجاع للناقل تلقائيًا: {type(exc).__name__}']
            print('LINE_MAIL_RETURN_FAILED', type(exc).__name__, str(exc)[:120], flush=True)
        with db() as c:
            _outbox(c)
            c.execute('INSERT INTO owner_outbox(body) VALUES(%s)', ('\n'.join([text_for(sender, subject, body)] + extra)[:3000],))
        try:
            record_linked(subject, body)
        except Exception as exc:
            print('LINE_MAIL_LINKED_FAILED', type(exc).__name__, str(exc)[:120], flush=True)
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
