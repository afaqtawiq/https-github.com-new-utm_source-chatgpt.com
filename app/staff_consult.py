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
        recent = c.execute('''SELECT id FROM staff_consults WHERE customer=%s AND status IN ('asked','unsent')
            AND created_at > now() - interval '12 hours' ORDER BY id DESC LIMIT 1''', (customer,)).fetchone()
        if recent:
            return None
        return c.execute('''INSERT INTO staff_consults(customer,question,context,staff_phone,status,created_at)
            VALUES(%s,%s,%s,%s,'asked',%s) RETURNING id''', (customer, question[:1500], context[:2500], SPECIALIST, utcnow())).fetchone()['id']


# Approved Meta template so the question reaches the specialist even outside the 24-hour window (owner, 8 Dec 2026).
# send() picks it when the message matches the body exactly; prefix afaaq_transport_ is the only one send() allows.
TEMPLATE = 'afaaq_transport_staff_consult_v1_ar'
TEMPLATE_BODY = ('طال عمرك 🙏 عميل يسأل عن إجراء يحتاج خبرتك، استشارة رقم {{1}}. العميل: {{2}}. سؤاله: {{3}}. '
                 'اكتب الرد على هذا الرقم بهذا الشكل: جواب {{4}}: الإجراء والمتطلبات، وأنا أوصله للعميل وأحفظه للمرات الجاية.')
SPEC = {'name': TEMPLATE, 'language': 'ar', 'category': 'UTILITY',
        'components': [{'type': 'body', 'text': TEMPLATE_BODY,
                        'example': {'body_text': [['12', '+966500000000', 'إجراءات استيراد الحطب عن طريق الدمام', '12']]}}]}


def _flat(text, limit):
    return ' '.join(str(text or '').replace('{', '(').replace('}', ')').split())[:limit] or '—'


def staff_message(cid, customer, question, context):
    asked = _flat(question, 500) + (' — ما نعرفه: ' + _flat(context, 400) if context else '')
    return (TEMPLATE_BODY.replace('{{1}}', str(cid)).replace('{{2}}', '+' + str(customer).lstrip('+'))
            .replace('{{3}}', asked).replace('{{4}}', str(cid)))


async def ensure_template():
    """Submit the template once; returns its status. Never raises."""
    try:
        from app import zernio_whatsapp as z
        async with z.client() as c:
            hit = next((t for t in await z.templates(c) if t.get('name') == TEMPLATE and t.get('language') == 'ar'), None)
            if hit:
                return str(hit.get('status') or '')
            r = await c.post(z.BASE + '/whatsapp/templates', json={'accountId': z.account_id(), **SPEC})
            print('STAFF_CONSULT_TEMPLATE', r.status_code, r.text[:200], flush=True)
            return 'SUBMITTED' if r.is_success else f'HTTP {r.status_code}'
    except Exception as exc:
        print('STAFF_CONSULT_TEMPLATE', type(exc).__name__, str(exc)[:160], flush=True)
        return ''


_RESEND = {'at': None}


async def resend_unsent():
    """Consults that could not reach the specialist go again once the template is approved (every 15 minutes)."""
    import datetime as _dt
    now = utcnow()
    if _RESEND['at'] and now - _RESEND['at'] < _dt.timedelta(minutes=15):
        return 0
    _RESEND['at'] = now
    from starlette.concurrency import run_in_threadpool

    def pending():
        with db() as c:
            init(c)
            return c.execute("""SELECT * FROM staff_consults WHERE status='unsent' AND created_at > now() - interval '3 days'
                ORDER BY id LIMIT 5""").fetchall()
    rows = await run_in_threadpool(pending)
    if not rows or await ensure_template() != 'APPROVED':
        return 0
    from app import zernio_whatsapp as z
    sent = 0
    for r in rows:
        try:
            await z.send(r['staff_phone'], staff_message(r['id'], r['customer'], r['question'], r['context']))
        except Exception as exc:
            print('STAFF_CONSULT_RESEND', type(exc).__name__, str(exc)[:120], flush=True)
            continue

        def mark(cid=r['id']):
            with db() as c:
                c.execute("UPDATE staff_consults SET status='asked' WHERE id=%s AND status='unsent'", (cid,))
        await run_in_threadpool(mark)
        sent += 1
    return sent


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

            def unsent():
                with db() as c:
                    c.execute("UPDATE staff_consults SET status='unsent' WHERE id=%s", (cid,))
            await run_in_threadpool(unsent)
            await ensure_template()
        from app.owner_briefing import deliver
        await deliver((f'❓ أرسلت لـ{SPECIALIST_NAME} استشارة رقم {cid}' if reached else
                       f'❓ ما قدرت أوصل لـ{SPECIALIST_NAME} على الواتساب الآن (خارج نافذة 24 ساعة) — بتوصله تلقائيًا أول ما يعتمد Meta قالب الاستشارة. أو جاوب أنت بـ «جواب {cid}: …»')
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
        if row['status'] == 'answered':  # unsent/asked both accept an answer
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
