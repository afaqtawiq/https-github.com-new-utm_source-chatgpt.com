import os
os.environ.setdefault('DATABASE_URL', 'postgresql://x@localhost/x')
from app import standing_approval as sa, office_autopilot as op


class C:
    def __init__(self, phones=()):
        self.phones = phones

    def execute(self, sql, args=()):
        self.sql = sql
        return self

    def fetchall(self):
        return [{'p': p} for p in self.phones] if 'driver_phone' in self.sql else []


def test_line_requests_go_out():
    assert sa.allowed(C(), {'tool': 'line_email', 'to': 'saudiarabia@service.hlag.com', 'subject': 'D/O request', 'body': 'Kindly issue the D/O'})
    assert sa.allowed(C(), {'tool': 'send_email', 'to': 'doc4.jed@trident-freight.com', 'subject': 'Follow-up D/O', 'body': 'Please advise'})
    assert sa.allowed(C(), {'tool': 'agent_email_send', 'kind': 'extension', 'id': 3})


def test_owner_still_decides():
    assert not sa.allowed(C(), {'tool': 'send_email', 'to': 'client@gmail.com', 'subject': 'x', 'body': 'hello there'})
    assert not sa.allowed(C(), {'tool': 'line_email', 'to': 'a@hlag.com', 'subject': 'Quotation', 'body': 'our price is'})
    assert not sa.allowed(C(), {'tool': 'agent_email_send', 'kind': 'claim', 'id': 3})
    assert not sa.allowed(C(), {'tool': 'send_email', 'to': 'x@hlag.com.evil.io', 'subject': 's', 'body': 'b'})
    assert not sa.allowed(C(), {'tool': 'shipment_step', 'step': 'submit'})


def test_carrier_whatsapp_only_for_known_carriers(monkeypatch):
    from app import manager_actions
    monkeypatch.setattr(manager_actions, 'resolve', lambda to: (str(to).lstrip('+'), str(to)))
    assert sa.allowed(C(['966537445032']), {'tool': 'send_whatsapp', 'to': '+966537445032', 'text': 'رجّع الحاوية لساحة انقله'})
    assert not sa.allowed(C(['966537445032']), {'tool': 'send_whatsapp', 'to': '+966500000000', 'text': 'مرحبا'})


def test_ack_text_has_no_price_and_names_the_bill():
    t = op.ack_text([{'bill_no': 'HLCUSGN2611RDBI4', 'container_numbers': ['UETU6737234']}])
    assert 'HLCUSGN2611RDBI4' in t and 'UETU6737234' in t and not sa.MONEY.search(t)
    assert op.INTERNAL.search('سكرتارية آفاق طويق') and not op.INTERNAL.search('ميناء جدة مكتب آفاق طويق للتخليص مواقيد')


def test_code_line_replaced_after_auto_send():
    from app import command_agent as ca
    tok = ca.AUTO_SENT.set({'A1B2C3': '✅ أُرسل الآن بموافقة المالك الدائمة (طلب/متابعة مع الخط الملاحي): ok'})
    try:
        out = ca.standing_rewrite('📧 جاهز إلى a@hlag.com\nالنص: x\n\nللإرسال اكتب: نفذ A1B2C3')
    finally:
        ca.AUTO_SENT.reset(tok)
    assert 'A1B2C3' not in out and '✅ أُرسل الآن' in out and 'جاهز إلى' in out
