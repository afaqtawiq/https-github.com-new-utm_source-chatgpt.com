"""send_whatsapp to a WhatsApp GROUP by its name (طلبا لمى #14 و#19، 30 Dec 2026).

لمى tried to answer «افاق طويق لوجستيك» (EIR of TEMU8961695) with send_whatsapp: the tool knows phone numbers and team
names only, so no «نفذ» code came out, while group_files had just read the same group by that name.

Now, when the recipient is not a number or a team member:
1. the name is matched (Arabic spelling folded, then contained / close spelling) against the groups the agent has
   already seen — a name that matches no known group, or more than one, prepares nothing and lists the candidates;
2. the management group and the secretariat group keep their own guarded tools and are refused here;
3. the message (and optionally one PDF the requester sent, by its file name) is prepared under a confirmation code —
   NOTHING is sent until the manager answers «نفذ <الرمز>» on WhatsApp, like every message leaving the company;
4. on «نفذ» the work computer writes it in that exact group from WhatsApp Web (`wa_group_post`, purpose
   `client_group`, `exact_group`): the runner refuses when the open chat's header is not exactly that name, and a
   failed post goes back to the owner as a short note — never re-sent privately to anyone.
"""
import difflib
import re

from app.storage import db

PURPOSE = 'client_group'
TASHKEEL = re.compile(r'[\u064b-\u0652\u0640]')


def fold(text):
    t = TASHKEEL.sub('', str(text or ''))
    t = re.sub(r'[إأآٱا]', 'ا', t)
    t = t.replace('ة', 'ه').replace('ى', 'ي').replace('ؤ', 'و').replace('ئ', 'ي')
    t = re.sub(r'[^\w\s]', ' ', t.casefold())
    return ' '.join(t.split())


def _reserved(name):
    """Groups that already have their own guarded path (and must never get a free-text post from here)."""
    from app import mgmt_group, secretary_group
    f = fold(name)
    return mgmt_group.is_mgmt(name) or f == fold(mgmt_group.GROUP_TITLE) or f == fold(secretary_group.TITLE)


def known_groups(c, days=60):
    names = set()
    queries = (
        "SELECT DISTINCT group_name n FROM whatsapp_group_messages WHERE group_name<>'' AND received_at>NOW()-make_interval(days => %s)",
        "SELECT DISTINCT name n FROM whatsapp_group_poll WHERE name<>''",
    )
    for q in queries:
        table = q.split(' FROM ')[1].split()[0]
        if not c.execute('SELECT to_regclass(%s) t', (table,)).fetchone()['t']:
            continue
        rows = c.execute(q, (days,) if '%s' in q else ()).fetchall()
        names.update(str(r['n']).strip() for r in rows if str(r['n'] or '').strip())
    return sorted(names)


def match(wanted, names):
    """Exactly one group for the name the employee typed, else the candidates (never a guess)."""
    w = fold(re.sub(r'^\s*(?:قروب|مجموعة|جروب|group)\s+', '', str(wanted or ''), flags=re.I))
    if len(w) < 3:
        return None, []
    folded = {n: fold(n) for n in names}
    exact = [n for n, f in folded.items() if f == w]
    if len(exact) == 1:
        return exact[0], exact
    inside = [n for n, f in folded.items() if w in f or (len(f) >= 4 and f in w)]
    if len(inside) == 1:
        return inside[0], inside
    if inside:
        return None, sorted(inside)[:6]
    close = [n for n, f in folded.items() if difflib.SequenceMatcher(None, w, f).ratio() >= 0.85]
    if len(close) == 1:
        return close[0], close
    return None, sorted(close)[:6]


def prepare(c, to, text, file_name, sender, make_code):
    """Returns (handled, reply). handled=False means «to» is not a group either — the caller answers as before."""
    names = known_groups(c)
    group, candidates = match(to, names)
    if not group:
        if candidates:
            return True, ('في أكثر من قروب بهذا الاسم، حدد واحدًا بالاسم الكامل: ' + '، '.join(f'«{n}»' for n in candidates)
                          + '. لم يُجهز أي إرسال.')
        return False, ''
    if _reserved(group):
        return True, (f'«{group}» له أداته الخاصة (قروب الإدارة: send_management_group؛ قروب السكرتارية: التنبيهات الآلية). '
                      'لم يُجهز إرسال من هنا.')
    action = {'tool': 'send_whatsapp_group', 'group': group, 'text': text}
    attached = ''
    if file_name:
        from app import staff_documents
        doc = staff_documents.latest(sender, file_name) if sender else None
        if not doc or doc.get('mime') != 'application/pdf':
            return True, f'ما لقيت ملف PDF باسم «{file_name}» من الملفات التي أرسلتها خلال الأيام الأخيرة. لم يُجهز أي إرسال.'
        action['doc_id'] = doc['id']
        attached = f"\n📎 ومعها الملف: {doc['filename']}"
    token = make_code(action)
    return True, (f'جاهزة للإرسال في قروب واتساب «{group}» من جهاز العمل (واتساب ويب):\n«{text}»{attached}\n'
                  f'⚠️ إرسال خارج الشركة — لا يُرسل إلا بعد «نفذ {token}» من المدير. رمز التأكيد: {token}')


def execute(action):
    """After «نفذ»: hand the post to the work computer (file first, then the text)."""
    from app import agent_runner, mgmt_group
    group = str(action.get('group') or '').strip()
    text = str(action.get('text') or '').strip()
    if not group or _reserved(group) or (not text and not action.get('doc_id')):
        return 'القروب أو النص غير صالح؛ لم يُرسل شيء.'
    if not mgmt_group.runner_online():
        return f'جهاز العمل غير متصل الآن، فلم يُرسل شيء في «{group}». شغّل «جهاز آفاق طويق» ثم أعد الطلب.'
    ids = []
    if action.get('doc_id'):
        import base64
        from app import staff_documents
        doc = staff_documents.by_id(action['doc_id'])
        if not doc or doc.get('mime') != 'application/pdf':
            return 'الملف المرفق لم يعد متاحًا؛ لم يُرسل شيء.'
        tid, error = agent_runner.create_task('wa_group_post', {
            'group': group, 'text': '', 'purpose': PURPOSE, 'exact_group': True,
            'file_b64': base64.b64encode(bytes(doc['data'])).decode(), 'file_name': doc['filename']}, 'إرسال قروب عميل')
        if not tid:
            return 'تعذر تجهيز إرسال الملف: ' + str(error)
        ids.append(tid)
    if text:
        tid, error = agent_runner.create_task('wa_group_post', {'group': group, 'text': text, 'purpose': PURPOSE,
                                                                'exact_group': True}, 'إرسال قروب عميل')
        if not tid:
            return 'تعذر تجهيز إرسال الرسالة: ' + str(error) + ('' if not ids else f' (الملف جُهز في المهمة #{ids[0]})')
        ids.append(tid)
    return (f'📤 جهاز العمل يرسل الآن في قروب «{group}» (مهمة ' + '، '.join('#' + str(i) for i in ids) + '). '
            'إذا تعذر الإرسال يصلك تنبيه، ولا يُعاد الإرسال لأي أحد بشكل خاص.')


def post_failed(tid, error=''):
    from app import owner_briefing
    import asyncio
    import json
    with db() as c:
        task = c.execute('SELECT params_json FROM runner_tasks WHERE id=%s', (tid,)).fetchone()
    group = json.loads((task or {}).get('params_json') or '{}').get('group') or ''
    reason = str(error or '').strip()[:200] or 'سبب غير معروف'
    text = (f'⚠️ لم يُرسل في قروب «{group}» (مهمة #{tid}): {reason}\n'
            'لم يُعد الإرسال لأي أحد. تحقق بأداة whatsapp_status ثم جهّز الرسالة من جديد.')
    try:
        asyncio.run(owner_briefing.deliver(text))
    except Exception as exc:
        print('CLIENT_GROUP_POST_FAILED_DELIVER', type(exc).__name__, str(exc)[:120], flush=True)
    print('CLIENT_GROUP_POST_FAILED', tid, reason[:120], flush=True)
