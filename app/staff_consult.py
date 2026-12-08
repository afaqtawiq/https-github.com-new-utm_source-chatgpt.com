"""Ask the specialist colleague (owner, 8 Dec 2026: «الوكيل ما يعرف الإجراء المطلوب على استيراد الحطب — خلّه يتواصل مع رامي
محمد أحمد موظف المنافذ البرية»).

When the agent cannot confirm a procedure (an unverified SABER result, or the model marks [[للمختص: …]]), it tells the
customer it is checking with the specialist, and sends the question to the specialist on WhatsApp. The specialist
answers with «جواب <رقم>: …»; the answer is relayed to the customer, kept as approved knowledge for later questions,
and the manager is told. If the specialist cannot be reached on WhatsApp, the manager gets the question instead.
"""
import os
import re

from app.storage import db, utcnow

SPECIALIST = os.getenv('CONSULT_SPECIALIST_PHONE', '+966507150680')       # رامي محمد أحمد — المنافذ البرية
SPECIALIST_NAME = os.getenv('CONSULT_SPECIALIST_NAME', 'رامي')
ANSWER = re.compile(r'^\s*(?:جواب|الجواب|رد)\s*#?\s*(?:C|ج)?\s*(\d{1,6})\s*[:：\-–—]?\s*(.+)$', re.S | re.I)

CUSTOMER_AR = 'سؤال في محله 👍 أتأكد لك الآن من زميلنا المختص بالإجراءات وأرد عليك اليوم بالمطلوب بالضبط.'
CUSTOMER_EN = 'Good question 👍 I am confirming the exact requirements with our procedures specialist and will get back to you today.'


def init(c):
    c.execute('''CREATE TABLE IF NOT EXISTS staff_consults(id BIGSERIAL PRIMARY KEY, customer TEXT NOT NULL,
        question TEXT NOT NULL, context TEXT NOT NULL DEFAULT '', staff_phone TEXT NOT NULL, status TEXT NOT NULL,
        answer TEXT, created_at TIMESTAMPTZ NOT NULL, answered_at TIMESTAMPTZ)''')


def customer_line(question):
    return CUSTOMER_EN if re.search(r'[A-Za-z]{4,}', str(question)) and not re.search(r'[؀-ۿ]', str(question)) else CUSTOMER_AR


def _open_row(customer, question, context):
    with db() as c:
        init(c)
        recent = c.execute('''SELECT id FROM staff_consults WHERE customer=%s AND status='asked'
            AND created_at > now() - interval '12 hours' ORDER BY id DESC LIMIT 1''', (customer,)).fetchone()
        if recent:
            return None
        return c.execute('''INSERT INTO staff_consults(customer,question,context,staff_phone,status,created_at)
            VALUES(%s,%s,%s,%s,'asked',%s) RETURNING id''', (customer, question[:1500], context[:2500], SPECIALIST, utcnow())).fetchone()['id']


def staff_message(cid, customer, question, context):
    return (f'طال عمرك يا {SPECIALIST_NAME} 🙏 عميل يسأل عن إجراء أحتاج خبرتك فيه (استشارة رقم {cid}):\n'
            f'• العميل: +{str(customer).lstrip("+")}\n• سؤاله: {question[:600]}\n'
            + (f'• ما نعرفه من المحادثة: {context[:700]}\n' if context else '')
            + f'\nاكتب الرد هنا بهذا الشكل:\nجواب {cid}: الإجراء والمتطلبات (الجهة، الشهادات، الرسوم إن وجدت)\n'
              'وأنا أوصله للعميل وأحفظه للمرات الجاية.')


async def open_consult(customer, question, context=''):
    """Never raises. Returns the consult id or None."""
    from starlette.concurrency import run_in_threadpool
    try:
        cid = await run_in_threadpool(_open_row, str(customer), str(question), str(context or ''))
        if not cid:
            return None
        text = staff_message(cid, customer, str(question), str(context or ''))
        from app import zernio_whatsapp as z
        reached = False
        try:
            await z.send(SPECIALIST, text)
            reached = True
        except Exception as exc:
            print('STAFF_CONSULT_SEND', type(exc).__name__, str(exc)[:120], flush=True)
        from app.owner_briefing import deliver
        await deliver((f'❓ أرسلت لـ{SPECIALIST_NAME} استشارة رقم {cid}' if reached else
                       f'❓ ما قدرت أوصل لـ{SPECIALIST_NAME} على الواتساب (خارج نافذة 24 ساعة). أرسل له أو جاوب أنت بـ «جواب {cid}: …»')
                      + f'\nالعميل +{str(customer).lstrip("+")} يسأل: {str(question)[:300]}', urgent=not reached)
        return cid
    except Exception as exc:
        print('STAFF_CONSULT', type(exc).__name__, str(exc)[:160], flush=True)
        return None


def _answer_row(cid, answer, by):
    with db() as c:
        init(c)
        row = c.execute("SELECT * FROM staff_consults WHERE id=%s FOR UPDATE", (cid,)).fetchone()
        if not row:
            return None, 'ما لقيت استشارة بهذا الرقم.'
        if row['status'] == 'answered':
            return None, f'الاستشارة {cid} انرد عليها من قبل.'
        c.execute("UPDATE staff_consults SET status='answered', answer=%s, answered_at=%s WHERE id=%s",
                  (answer[:2500], utcnow(), cid))
        return dict(row), None


async def take_answer(text, sender):
    """A staff «جواب <id>: …» message. Returns a reply for the staff member, or None when the text is not an answer."""
    m = ANSWER.match(str(text or ''))
    if not m:
        return None
    from starlette.concurrency import run_in_threadpool
    cid, answer = int(m.group(1)), m.group(2).strip()
    row, problem = await run_in_threadpool(_answer_row, cid, answer, sender)
    if problem:
        return problem
    from app import zernio_whatsapp as z
    english = customer_line(row['question']) == CUSTOMER_EN
    msg = (f'Regarding your question ({row["question"][:120]}): our specialist confirms:\n{answer}\n\nShall we start? Send the invoice and B/L.'
           if english else
           f'بخصوص سؤالك ({row["question"][:120]}): أكد لنا زميلنا المختص:\n{answer}\n\nنبدأ؟ أرسل الفاتورة والبوليصة ونجهز لك كل شيء.')
    try:
        await z.send('+' + str(row['customer']).lstrip('+'), msg)
        sent = 'ووصلته للعميل'
    except Exception as exc:
        print('STAFF_CONSULT_RELAY', type(exc).__name__, str(exc)[:120], flush=True)
        sent = 'لكن ما قدرت أوصله للعميل الآن (خارج نافذة 24 ساعة) — يحتاج تواصل مباشر'
    try:
        from app.owner_briefing import deliver
        await deliver(f'✅ جواب الاستشارة {cid} من {SPECIALIST_NAME}: {answer[:400]}\n{sent}.')
    except Exception:
        pass
    return f'الله يعطيك العافية 🙏 استلمت جواب الاستشارة {cid} {sent}، وحفظته للمرات الجاية.'


def knowledge(limit=25):
    """Answered consults, as approved knowledge for the customer prompt."""
    try:
        with db() as c:
            init(c)
            rows = c.execute('''SELECT question, answer, answered_at FROM staff_consults WHERE status='answered'
                ORDER BY answered_at DESC LIMIT %s''', (limit,)).fetchall()
    except Exception:
        return ''
    if not rows:
        return ''
    return ('\n\nإجابات معتمدة من مختص المنافذ في آفاق (استخدمها حرفيًا عند نفس السؤال):\n'
            + '\n'.join(f'- س: {r["question"][:200]}\n  ج: {r["answer"][:500]} ({str(r["answered_at"])[:10]})' for r in rows))
