"""What the shipping line actually answered on one B/L (owner, 21 Dec 2026: «سلطان غلبني» — Hapag-Lloyd answered three
times that the original B/L had to be surrendered at the counter, and Sultan kept re-sending «Delivery Order request»
because only the subject of each reply reached him). Reads the bodies of the official inbox for one bill (or its
containers), drops quoted history and auto-acknowledgements, and lists what the line asked for."""
import re

from app.storage import db

ASKS = (
    ('أصل البوليصة في الكاونتر', r'\bOBL\b|original\s+b/?l|original bill|اصل البوليص|أصل البوليص'),
    ('تلكس ريليز / سرندر', r'telex|\bsurrender(ed)?\s+(b/?l|bill|at origin)|سرندر|تلكس'),
    ('تفويض مصدق من الغرفة', r'authori[sz]ation letter|تفويض'),
    ('خطاب NCD مختوم', r'\bNCD\b'),
    ('السجل التجاري', r'\bCR\b copy|السجل التجاري'),
    ('العنوان الوطني', r'national address|العنوان الوطني'),
    ('الشهادة الضريبية', r'tax certificate|الشهادة الضريبية'),
    ('رمز المستورد في فسح', r'importer code|customer code'),
    ('بيانات المخلص', r'information of broker|broker \('),
    ('نسخة SWB/البوليصة', r'\bSWB\b'),
    ('سداد فاتورة الوكيل', r'invoice.{0,40}(pay|settle)|payment (is )?(required|pending)|سداد'),
    ('إيميل منفصل لكل بوليصة', r'separate mail'),
)
QUOTE = re.compile(r'(-{5,}\s*Original Message|^From:\s|^On .{5,80} wrote:|^\s*>)', re.M | re.I)
AUTO = re.compile(r'We received your request|case number \d+\. It is our intention|Your Feedback Matters', re.I)


def _own(body):
    """The reply itself, without the quoted thread underneath."""
    text = str(body or '')
    m = QUOTE.search(text)
    return (text[:m.start()] if m else text).strip()


def replies(bill, containers=(), limit=6):
    keys = [k for k in [str(bill or '').upper()] + [re.sub(r'\W', '', str(x).upper()) for x in containers or ()] if len(k) >= 8]
    if not keys:
        return []
    with db() as c:
        if not c.execute("SELECT to_regclass('spacemail_inbox') t").fetchone()['t']:
            return []
        like = ' OR '.join(["(upper(coalesce(subject,'')) LIKE %s OR upper(coalesce(body,'')) LIKE %s)"] * len(keys))
        args = [x for k in keys for x in ('%' + k + '%', '%' + k + '%')]
        rows = c.execute(f'''SELECT sender, subject, body, received, imported_at FROM spacemail_inbox
            WHERE ({like}) AND sender NOT ILIKE '%%afaqtawiqs%%' ORDER BY imported_at DESC LIMIT 40''', args).fetchall()
    out, seen = [], set()
    for r in rows:
        own = _own(r['body'])
        if not own or AUTO.search(own[:400]) or 'postmaster' in str(r['sender']).lower():
            continue
        key = ' '.join(own.split())[:200]
        if key in seen:
            continue
        seen.add(key)
        asks = [name for name, rx in ASKS if re.search(rx, own, re.I)]
        out.append({'sender': r['sender'], 'subject': r['subject'], 'when': r['received'] or str(r['imported_at'])[:16],
                    'text': ' '.join(own.split())[:700], 'asks': asks})
        if len(out) >= limit:
            break
    return out


def text(bill, containers=()):
    rs = replies(bill, containers)
    if not rs:
        return f'لا يوجد رد من الوكيل الملاحي على {bill} في البريد الرسمي (غير الردود الآلية).'
    lines = [f'📨 ردود الوكيل على {bill} (الأحدث أولًا):']
    for r in rs:
        lines.append(f"• {r['when']} — {str(r['sender'])[:60]}\n  «{r['text'][:400]}»"
                     + (f"\n  المطلوب منا: {'، '.join(r['asks'])}" if r['asks'] else ''))
    asks = list(dict.fromkeys(a for r in rs[:1] for a in r['asks']))
    if asks:
        lines.append('➡️ آخر رد يطلب: ' + '، '.join(asks) + ' — لا تعيد نفس الطلب قبل توفيرها.')
    return '\n'.join(lines)
