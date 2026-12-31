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
import re

from app.storage import db

KINDS = {'application/pdf', 'image/jpeg', 'image/png', 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'}


def file_key(name):
    """A file name folded for matching: WhatsApp turns «No.» into «No_», drops or adds spaces, keeps or loses the extension."""
    base = re.sub(r'\.(pdf|xlsx?|csv|docx?|jpe?g|png)$', '', str(name or '').strip(), flags=re.I)
    return re.sub(r'[^0-9a-z\u0600-\u06ff]', '', base.casefold())


def wanted_files(files):
    """The file names the requester named (list or text with one name per line / comma), cleaned and bounded."""
    if isinstance(files, str):
        files = re.split(r'[\n،,؛;]+', files)
    out = []
    for f in files or []:
        f = ' '.join(str(f or '').split())[:120]
        if len(file_key(f)) >= 4 and f not in out:
            out.append(f)
    return out[:10]


def matches(name, wanted):
    """True when the downloaded file `name` is the named file `wanted` (folded equality, or one contains the other)."""
    a, b = file_key(name), file_key(wanted)
    if not a or not b:
        return False
    return a == b or (min(len(a), len(b)) >= 8 and (a in b or b in a))


def _pending(group, files):
    """An open collection of the same group (and same named files) started in the last 30 minutes: (task_id, status)."""
    with db() as c:
        rows = c.execute('''SELECT id, status, params_json FROM runner_tasks WHERE kind='wa_group_read' AND status IN ('queued','running')
            AND created_at > NOW() - INTERVAL '30 minutes' ORDER BY id DESC LIMIT 20''').fetchall()
    for r in rows:
        try:
            p = json.loads(r['params_json'] or '{}')
        except Exception:
            continue
        if p.get('collect') and p.get('groups') == [group] and sorted(p.get('files') or []) == sorted(files):
            return r['id'], r['status']
    return None, None


def start(group, request, key='finance', author='المدير', owner=None, chat=None, files=None):
    from app import agent_runner
    group = ' '.join(str(group or '').split())[:60]
    if len(group) < 3:
        return 'اكتب اسم القروب كما يظهر في واتساب، مثل: مدى التطوير.'
    files = wanted_files(files)
    # Lama, 27 Dec 2026: the same request was called 9 times — each call queued a new read and answered only «جاري الفتح».
    tid, status = _pending(group, files)
    if tid:
        return (f'⏳ نفس الطلب شغال الآن على جهاز العمل (مهمة #{tid} — ' + ('في الانتظار' if status == 'queued' else 'قيد التنفيذ') +
                '). لا تكرر الطلب: أول ما يخلص يوصلك الرد هنا وعلى واتساب، ولو فشل يوصلك السبب.')
    params = {'groups': [group], 'collect': True}
    if files:
        params['files'] = files
    tid, error = agent_runner.create_task('wa_group_read', params, str(author or 'تلقائي')[:80])
    if not tid:
        return 'تعذر: ' + str(error)
    resume = {'key': key, 'text': str(request or '')[:1500], 'author': str(author or '')[:80],
              'owner': owner, 'chat': list(chat) if chat else None, 'files': files}
    with db() as c:  # who asked and what to finish stays on the server (the work computer gets only the group name)
        c.execute('''CREATE TABLE IF NOT EXISTS group_file_requests(task_id BIGINT PRIMARY KEY, resume_json TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW())''')
        c.execute('INSERT INTO group_file_requests(task_id,resume_json) VALUES(%s,%s)', (tid, json.dumps(resume, ensure_ascii=False)))
    named = ('، ويبحث بالاسم عن: ' + '، '.join(f'«{f}»' for f in files)) if files else ' ويجمع ملفاته'
    return (f'📥 جهاز العمل يفتح الآن «{group}» في واتساب الوكيل ويقرأ آخر رسائله{named} — قراءة فقط '
            f'بدون كتابة في القروب (مهمة #{tid}). أول ما توصل الملفات أكمل طلبك وأرد عليك هنا وعلى واتساب. لا تكرر الطلب.')


def _messages(raw, group, limit=40):
    """Owner (15 Dec 2026): «كل الشغل على الواتساب — خليهم عندهم صلاحية متابعة الواتساب»: the department also reads the text."""
    try:
        groups = json.loads(bytes(raw['data']).decode('utf-8')) if raw else []
    except Exception:
        return ''
    g = str(group or '').lower()
    lines = []
    for item in groups if isinstance(groups, list) else []:
        name = str(item.get('group') or '')
        if g and g not in name.lower() and name.lower() not in g and len(groups) > 1:
            continue
        for m in (item.get('messages') or [])[-limit:]:
            if not isinstance(m, dict):
                continue
            who = 'نحن' if m.get('mine') or str(m.get('id') or '').startswith('true_') else ''
            meta = str(m.get('meta') or '').strip()
            text = ' '.join(str(m.get('text') or ('[رسالة صوتية]' if m.get('voice') else '[مرفق]' if m.get('media') else '')).split())
            if text:
                lines.append(f'- {meta} {who}: {text[:400]}'.replace('  ', ' '))
    return '\n'.join(lines[-limit:])


def after(tid):
    """The read finished: keep the files for the requester, then run the original request again with them."""
    from app import owner_briefing, staff_documents, virtual_office
    with db() as c:
        task = c.execute('SELECT params_json FROM runner_tasks WHERE id=%s', (tid,)).fetchone()
        ask = c.execute("SELECT resume_json FROM group_file_requests WHERE task_id=%s", (tid,)).fetchone() \
            if c.execute("SELECT to_regclass('group_file_requests') t").fetchone()['t'] else None
        files = c.execute('''SELECT name, mime, data FROM runner_files WHERE task_id=%s AND mime<>'text/plain' ORDER BY id''',
                          (tid,)).fetchall()
        raw = c.execute('''SELECT data FROM runner_files WHERE task_id=%s AND mime='text/plain' ORDER BY id DESC LIMIT 1''', (tid,)).fetchone()
    params = json.loads((task or {}).get('params_json') or '{}')
    resume = json.loads(ask['resume_json']) if ask else {}
    group = (params.get('groups') or [''])[0]
    owner = resume.get('owner')
    wanted = wanted_files(resume.get('files') or params.get('files'))
    names, source_ids, other = [], [], []
    if wanted:  # Lama, 27 Dec 2026: named files only — never finish the request with other files of the group
        other = [f['name'] for f in files if not any(matches(f['name'], w) for w in wanted)]
        files = [f for f in files if any(matches(f['name'], w) for w in wanted)]
    for f in files:
        if f['mime'] in KINDS and owner:
            doc_id = staff_documents.save(owner, f['name'], f['mime'], bytes(f['data']), **({'preserve': True} if resume.get('key') == 'archive' else {}))
            if doc_id:
                names.append(f['name'])
                if resume.get('key') == 'archive':
                    from app import client_documents
                    client_documents.stage(staff_documents.by_id(doc_id))
                    source_ids.append(doc_id)
    chat_text = _messages(raw, group)
    missing = [w for w in wanted if not any(matches(n, w) for n in names)]
    if wanted and not names:
        reply = (f'⚠️ ما لقيت في قروب «{group}» الملفات المطلوبة بالاسم: ' + '، '.join(f'«{w}»' for w in wanted) +
                 '. ما اعتمدت أي ملف آخر من القروب' + (f' (وصلت ملفات بأسماء مختلفة: {"، ".join(other[:5])})' if other else '') +
                 '. غالبًا الملفات أقدم من آخر رسائل القروب أو اسمها في واتساب مختلف — أعد توجيهها للقروب أو أرسلها هنا مباشرة.')
        virtual_office.log(resume.get('key') or 'finance', 'المنصة', resume.get('author') or '', '📥 ' + group, reply)
    elif not names and not chat_text:
        reply = (f'⚠️ ما لقيت ملفات أقدر أنزلها من قروب «{group}» في آخر رسائله. تأكد أن القروب مفتوح في واتساب الوكيل على جهاز '
                 'العمل، أو أرسل لي الملفات هنا مباشرة.')
        virtual_office.log(resume.get('key') or 'finance', 'المنصة', resume.get('author') or '', '📥 ' + group, reply)
    else:
        prompt = str(resume.get('text') or '')
        if chat_text:
            prompt += f'\n\n[آخر رسائل «{group}» في واتساب الوكيل كما قرأها جهاز العمل (الأقدم أولًا):\n{chat_text}\n]'
        if source_ids:
            prompt += '\n[مستندات القروب الحالية بأرقام الاستلام: ' + '، '.join(map(str,source_ids)) + '. استخدم client_docs لهذه الأرقام فقط.]'
        elif names:
            prompt += (f'\n\n[جمع جهاز العمل من «{group}» هذه الملفات وحفظها كأنك أرسلتها الآن: ' + '، '.join(names) +
                       '. اقرأها بـ ask_document (name = اسم الملف) وdocuments_total.]')
        if missing:
            prompt += ('\n[لم توجد في القروب هذه الملفات المطلوبة بالاسم: ' + '، '.join(missing) +
                       ' — اذكر ذلك صراحة ولا تستبدلها بملف آخر.]')
        prompt += '\n[نفّذ الطلب كاملًا بما وصلك: لخص المطلوب والمتابعات، وسجل ما يخص قسمك. لا ترسل شيئًا لأي عميل.]'
        chat = tuple(resume['chat']) if resume.get('chat') else None
        archive_args = {'source_ids': tuple(source_ids)} if resume.get('key') == 'archive' else {}
        reply = virtual_office.ask(resume.get('key') or 'finance', prompt, resume.get('author') or 'المدير', owner=owner, chat=chat, **archive_args)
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

