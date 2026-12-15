"""Collect the files of a WhatsApp group for a department, then finish the request with them.

Owner, 15 Dec 2026 (to نورة): «في مجموعة مدى التطوير على الواتساب جمعي لي البيان الجمركي وفاتورة الوكيل والسداد وافتحي فاتورة
وسجلي فيه كل الفواتير والمدفوعات». She answered she cannot see other groups. Now:
1. group_files(group, request) → the work computer opens the group in WhatsApp Web (agent number), reads its latest messages
   and downloads their files (PDF/Excel/pictures) — read-only, nothing is written in the group;
2. the files are kept as files the requester sent (staff_documents), so ask_document / documents_total / shipment_invoice read
   them as usual;
3. the same department is asked again with the original request and the list of files, and its answer goes to the
   requester (office chat history + the owner's WhatsApp).
"""
import json

from app.storage import db

KINDS = {'application/pdf', 'image/jpeg', 'image/png', 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'}


def start(group, request, key='finance', author='المدير', owner=None, chat=None):
    from app import agent_runner
    group = ' '.join(str(group or '').split())[:60]
    if len(group) < 3:
        return 'اكتب اسم القروب كما يظهر في واتساب، مثل: مدى التطوير.'
    tid, error = agent_runner.create_task('wa_group_read', {'groups': [group], 'collect': True}, str(author or 'تلقائي')[:80])
    if not tid:
        return 'تعذر: ' + str(error)
    resume = {'key': key, 'text': str(request or '')[:1500], 'author': str(author or '')[:80],
              'owner': owner, 'chat': list(chat) if chat else None}
    with db() as c:  # who asked and what to finish stays on the server (the work computer gets only the group name)
        c.execute('''CREATE TABLE IF NOT EXISTS group_file_requests(task_id BIGINT PRIMARY KEY, resume_json TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW())''')
        c.execute('INSERT INTO group_file_requests(task_id,resume_json) VALUES(%s,%s)', (tid, json.dumps(resume, ensure_ascii=False)))
    return (f'📥 جهاز العمل يفتح الآن قروب «{group}» في واتساب الوكيل ويجمع ملفاته (البيانات والفواتير والإيصالات) — قراءة فقط '
            f'بدون كتابة في القروب (مهمة #{tid}). أول ما توصل الملفات أكمل طلبك وأرد عليك هنا وعلى واتساب.')


def after(tid):
    """The read finished: keep the files for the requester, then run the original request again with them."""
    from app import owner_briefing, staff_documents, virtual_office
    with db() as c:
        task = c.execute('SELECT params_json FROM runner_tasks WHERE id=%s', (tid,)).fetchone()
        ask = c.execute("SELECT resume_json FROM group_file_requests WHERE task_id=%s", (tid,)).fetchone() \
            if c.execute("SELECT to_regclass('group_file_requests') t").fetchone()['t'] else None
        files = c.execute('''SELECT name, mime, data FROM runner_files WHERE task_id=%s AND mime<>'text/plain' ORDER BY id''',
                          (tid,)).fetchall()
    params = json.loads((task or {}).get('params_json') or '{}')
    resume = json.loads(ask['resume_json']) if ask else {}
    group = (params.get('groups') or [''])[0]
    owner = resume.get('owner')
    names = []
    for f in files:
        if f['mime'] in KINDS and owner:
            staff_documents.save(owner, f['name'], f['mime'], bytes(f['data']))
            names.append(f['name'])
    if not names:
        reply = (f'⚠️ ما لقيت ملفات أقدر أنزلها من قروب «{group}» في آخر رسائله. تأكد أن القروب مفتوح في واتساب الوكيل على جهاز '
                 'العمل، أو أرسل لي الملفات هنا مباشرة.')
        virtual_office.log(resume.get('key') or 'finance', 'المنصة', resume.get('author') or '', '📥 ' + group, reply)
    else:
        prompt = (str(resume.get('text') or '') + f'\n\n[جمع جهاز العمل من قروب «{group}» في واتساب هذه الملفات وحفظها كأنك '
                  'أرسلتها الآن: ' + '، '.join(names) + '. اقرأها بـ ask_document (name = اسم الملف) وdocuments_total، ثم نفّذ الطلب '
                  'كاملًا بها. لا ترسل شيئًا لأي عميل.]')
        chat = tuple(resume['chat']) if resume.get('chat') else None
        reply = virtual_office.ask(resume.get('key') or 'finance', prompt, resume.get('author') or 'المدير', owner=owner, chat=chat)
    try:
        from app.transport_desk import run_async
        run_async(lambda: owner_briefing.deliver(reply), timeout=60)
    except Exception as exc:
        print('GROUP_FILES_DELIVER', type(exc).__name__, str(exc)[:120], flush=True)
    print('GROUP_FILES', tid, group, len(names), flush=True)
    return reply


def failed(tid, error=''):
    """The work computer could not open the group or read it: tell the requester at once, with what to do."""
    from app import owner_briefing, virtual_office
    with db() as c:
        task = c.execute('SELECT params_json FROM runner_tasks WHERE id=%s', (tid,)).fetchone()
        ask = c.execute("SELECT resume_json FROM group_file_requests WHERE task_id=%s", (tid,)).fetchone() \
            if c.execute("SELECT to_regclass('group_file_requests') t").fetchone()['t'] else None
    group = (json.loads((task or {}).get('params_json') or '{}').get('groups') or [''])[0]
    resume = json.loads(ask['resume_json']) if ask else {}
    reason = str(error or '').strip()[:200] or 'سبب غير معروف'
    reply = (f'⚠️ ما قدرت أجمع ملفات قروب «{group}» (مهمة #{tid}): {reason}\n'
             'إذا اسم القروب في واتساب الوكيل مختلف، اكتب لي اسمه كما يظهر بالضبط؛ أو أرسل لي الملفات هنا مباشرة.')
    virtual_office.log(resume.get('key') or 'finance', 'المنصة', resume.get('author') or '', '📥 ' + group, reply)
    try:
        from app.transport_desk import run_async
        run_async(lambda: owner_briefing.deliver(reply), timeout=60)
    except Exception as exc:
        print('GROUP_FILES_DELIVER', type(exc).__name__, str(exc)[:120], flush=True)
    print('GROUP_FILES_FAILED', tid, group, reason[:120], flush=True)
    return reply
