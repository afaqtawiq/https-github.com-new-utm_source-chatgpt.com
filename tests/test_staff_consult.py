import asyncio

from app import staff_consult as sc
from app import whatsapp_natural as n


def test_answer_pattern():
    m = sc.ANSWER.match('جواب 12: الحطب يحتاج فسح وزارة البيئة')
    assert m and m.group(1) == '12' and 'وزارة البيئة' in m.group(2)
    assert sc.ANSWER.match('رد #7 - تمام')
    assert not sc.ANSWER.match('نفذ 1234')


def test_marker_stripped_and_kept():
    n.CONSULT.set(None)
    out = n.take_escalation('أتأكد لك من زميلنا المختص.\n[[للمختص: إجراءات استيراد حطب 3 حاويات منفذ الدمام]]')
    assert '[[' not in out and 'حطب' in n.CONSULT.get()


def test_customer_line_language():
    assert sc.customer_line('Do you need SABER for firewood?') == sc.CUSTOMER_EN
    assert sc.customer_line('الحطب يحتاج سابر؟') == sc.CUSTOMER_AR


def test_consult_flow(monkeypatch):
    sent = []

    async def fake_send(to, text, **k):
        sent.append((to, text))

    async def fake_deliver(text, urgent=False):
        sent.append(('owner', text))
    from app import owner_briefing, zernio_whatsapp
    monkeypatch.setattr(zernio_whatsapp, 'send', fake_send)
    monkeypatch.setattr(owner_briefing, 'deliver', fake_deliver)
    cid = asyncio.run(sc.open_consult('+966573943569', 'إجراءات استيراد الحطب', '3 حاويات للدمام'))
    assert cid and sent[0][0] == sc.SPECIALIST and f'جواب {cid}:' in sent[0][1]
    assert asyncio.run(sc.open_consult('+966573943569', 'سؤال ثاني', '')) is None  # one open consult per customer
    reply = asyncio.run(sc.take_answer(f'جواب {cid}: يحتاج إذن استيراد من وزارة البيئة', sc.SPECIALIST))
    assert 'استلمت' in reply
    assert any(to == '+966573943569' and 'وزارة البيئة' in t for to, t in sent)
    assert 'وزارة البيئة' in sc.knowledge()


def test_unavailable_saber_retries_without_lookup(monkeypatch):
    calls = []

    async def fake(question, history=(), no_saber=False):
        calls.append(no_saber)
        return n._RETRY_WITHOUT_SABER if not no_saber else 'مستحضرات التجميل تحتاج تسجيل في هيئة الغذاء والدواء.'
    monkeypatch.setattr(n, '_reply', fake)
    import asyncio
    assert 'الغذاء والدواء' in asyncio.run(n.reply('عندي حاوية منتجات تجميل من الصين ما المطلوب'))
    assert calls == [False, True]


def test_consult_only_when_second_pass_fails(monkeypatch):
    async def fake(question, history=(), no_saber=False):
        return n._RETRY_WITHOUT_SABER
    monkeypatch.setattr(n, '_reply', fake)
    import asyncio
    async def run():
        n.CONSULT.set(None)
        return await n.reply('حطب'), n.CONSULT.get()
    assert asyncio.run(run()) == (sc.CUSTOMER_AR, 'حطب')
