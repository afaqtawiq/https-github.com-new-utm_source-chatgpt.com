"""Hot leads reach the manager at once (owner, 8 Dec 2026: «الوكيل ما يعرف يتفاوض ويكسب العملاء»).

After a natural customer reply: a customer below the price floor («[[للإدارة: …]]» from the model) is sent to the manager
immediately; a customer asking for a price/quote (understanding intent) is announced once per 6 hours with what he
wants, what he gave and the agent's reply, so the manager can step in while the customer is warm."""
import datetime as dt

from app.storage import db, utcnow

HOT = {'transport_quote', 'clearance_quote', 'import_without_record', 'price_objection'}


def _init(c):
    c.execute('''CREATE TABLE IF NOT EXISTS sales_hot_alerts(sender TEXT PRIMARY KEY, last_at TIMESTAMPTZ NOT NULL)''')


def _claim(sender, hours=6):
    with db() as c:
        _init(c)
        row = c.execute('SELECT last_at FROM sales_hot_alerts WHERE sender=%s FOR UPDATE', (sender,)).fetchone()
        if row and utcnow() - row['last_at'] < dt.timedelta(hours=hours):
            return False
        c.execute('''INSERT INTO sales_hot_alerts(sender,last_at) VALUES(%s,%s)
            ON CONFLICT(sender) DO UPDATE SET last_at=EXCLUDED.last_at''', (sender, utcnow()))
        return True


def notice(sender, reading, escalation, answer):
    phone = '+' + str(sender).lstrip('+')
    if escalation:
        return (f'💬 العميل {phone} يطلب سعرًا أقل من الحد الأدنى — يحتاج قرارك:\n{escalation}\n'
                f'الوكيل قال له إن الإدارة ترد خلال ساعة. ردّ عليه بنفسك من الجوال (يتوقف الوكيل تلقائيًا).')
    if not reading or str(reading.get('intent')) not in HOT:
        return None
    return (f"🔥 فرصة الآن: {phone}\n• المطلوب: {str(reading.get('wants'))[:200]}\n"
            f"• أعطانا: {str(reading.get('given') or '—')[:200]}\n• الناقص: {str(reading.get('missing') or '—')[:150]}\n"
            f"• رد الوكيل: {str(answer or '')[:300]}")


async def after_reply(sender, answer):
    """Never raises."""
    try:
        from starlette.concurrency import run_in_threadpool
        from app import whatsapp_natural as n
        from app.owner_briefing import deliver
        reading, escalation = n.LAST_READING.get(), n.ESCALATION.get()
        asked = n.CONSULT.get()
        if asked:
            from app import staff_consult
            given = str((reading or {}).get('given') or '')
            await staff_consult.open_consult(sender, asked, given)
        text = notice(sender, reading, escalation, answer)
        if not text:
            return None
        if not escalation and not await run_in_threadpool(_claim, str(sender)):
            return None
        await deliver(text, urgent=True)
        return text
    except Exception as exc:
        print('SALES_ALERT', type(exc).__name__, str(exc)[:120], flush=True)
        return None
