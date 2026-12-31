"""Standing approval (owner, 31 Dec 2026 — «اوافق علي هذا التقسيم»): the office sends these WITHOUT a «نفذ» code so it
does real work from 2027:

  • requests and follow-ups to shipping lines / their agents (D/O, arrival date, empty-return extension, reminders);
  • requests to carriers/drivers we already work with, and forwarding them the line's return approval;
  • the receipt acknowledgement to the customer's own group (office_autopilot.ack).

Still behind the owner's code: prices and invoices to customers, any payment, submitting a FASAH declaration,
claims/disputes, staff changes, and anything not listed here. A message carrying money words is never auto-sent.
"""
import os
import re

MONEY = re.compile(r'\b(?:quot(?:e|ation)|price|tariff|rate\s+of|discount|iban|swift|bank\s+account|we\s+will\s+pay|transfer\s+(?:the\s+)?amount)\b|'
                   r'عرض\s*سعر|تسعير|السعر|خصم|آيبان|ايبان|حساب\s*بنكي|سنحول|نحول\s*لكم|تحويل\s*مبلغ', re.I)
SECRET = re.compile(r'password|passcode|otp|كلمة\s*(?:ال)?(?:مرور|سر)|رمز\s*(?:ال)?تحقق', re.I)
LINE_DOMAIN = re.compile(r'@(?:[\w-]+\.)*(?:hlag\.com|hapag-lloyd\.com|msc\.com|maersk\.com|cma-cgm\.com|coscon\.com|cosco\.com|'
                         r'one-line\.com|evergreen-line\.com|evergreen-marine\.com|oocl\.com|zim\.com|hmm21\.com|yangming\.com|'
                         r'pilship\.com|trident-freight\.com|bahri\.sa|gulftainer\.com)$', re.I)
LINE_EMAIL_KINDS = ('extension', 'reminder')  # agent_email_send kinds; «claim» stays with the owner


def enabled():
    return os.getenv('STANDING_APPROVAL', '1') == '1'


def _text(action):
    return ' '.join(str(action.get(k) or '') for k in ('subject', 'body', 'text'))


def carrier_numbers(c):
    """WhatsApp numbers of carriers/drivers already on our files."""
    nums = set()
    for sql in ("SELECT driver_phone p FROM container_returns WHERE driver_phone IS NOT NULL",
                "SELECT whatsapp_phone p FROM drivers WHERE whatsapp_phone IS NOT NULL"):
        try:
            c.execute('SAVEPOINT standing_carriers')
            for r in c.execute(sql).fetchall():
                d = re.sub(r'\D', '', str(r['p'] or ''))
                if len(d) >= 9:
                    nums.add(d[-9:])
            c.execute('RELEASE SAVEPOINT standing_carriers')
        except Exception:
            c.execute('ROLLBACK TO SAVEPOINT standing_carriers')
    return nums


def allowed(c, action):
    """The reason this action may go out now under the owner's standing approval, or '' when it needs his code."""
    if not enabled() or not isinstance(action, dict):
        return ''
    tool = action.get('tool')
    text = _text(action)
    if MONEY.search(text) or SECRET.search(text):
        return ''
    if tool == 'line_email':
        return 'طلب/متابعة مع الخط الملاحي'  # line_email only accepts addresses in the shipping-agents directory
    if tool == 'send_email' and LINE_DOMAIN.search(str(action.get('to') or '').strip()):
        return 'طلب/متابعة مع الخط الملاحي'
    if tool == 'agent_email_send' and action.get('kind') in LINE_EMAIL_KINDS:
        return 'طلب تمديد/تذكير للخط الملاحي'
    if tool == 'send_whatsapp':
        from app.manager_actions import resolve
        number, _ = resolve(action.get('to'))
        d = re.sub(r'\D', '', str(number or ''))
        if len(d) >= 9 and d[-9:] in carrier_numbers(c):
            return 'طلب للناقل'
    return ''
