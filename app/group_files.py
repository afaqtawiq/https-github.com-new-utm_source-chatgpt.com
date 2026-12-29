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


QUEUED_LIMIT_MIN = 20   # a collection nobody picked up in 20 minutes: the work computer is off or busy
RUNNING_LIMIT_MIN = 15  # a read of one group never takes this long: the work computer is stuck on a file


def sweep():
    """Lama, 29 Dec 2026 (request #12): «Abid fast / Afaq twiq» was asked 7 times (#9455…#9477) and every answer was only
    «جاري الفتح» — a picture without caption kept the read open, the task was later closed as stale without telling
    anyone, so the department asked again and again. A collection that waits or runs too long is now failed here, ONCE
    (atomic UPDATE … RETURNING), and the requester gets the reason at once."""
    with db() as c:
        rows = c.execute(f"""UPDATE runner_tasks SET status='failed', finished_at=NOW(),
            result_json=CASE WHEN status='queued'
                THEN '{{"error":"جهاز العمل لم يستلم المهمة خلال {QUEUED_LIMIT_MIN} دقيقة (مطفأ أو مشغول)"}}'
                ELSE '{{"error":"توقفت القراءة على جهاز العمل أكثر من {RUNNING_LIMIT_MIN} دقيقة (غالبًا عند تنزيل صورة أو ملف)"}}' END
            WHERE kind='wa_group_read' AND params_json LIKE '%%"collect": true%%' AND (
                (status='queued' AND created_at < NOW() - make_interval(mins => %s)) OR
                (status IN ('running','stopping') AND started_at < NOW() - make_interval(mins => %s)))
            RETURNING id, result_json""", (QUEUED_LIMIT_MIN, RUNNING_LIMIT_MIN)).fetchall()
    out = []
    for r in rows:
        try:
            why = json.loads(r['result_json'] or '{}').get('error') or ''
        except Exception:
            why = ''
        failed(r['id'], why)
        out.append(r['id'])
    return out


def pending(group):
    """An open collection of the same group (queued or running): (task_id, status) — so a repeat never queues a new read."""
    with db() as c:
        rows = c.execute('''SELECT id, status, params_json FROM runner_tasks WHERE kind='wa_group_read'
            AND status IN ('queued','running') ORDER BY id DESC LIMIT 30''').fetchall()
    for r in rows:
        try:
            p = json.loads(r['params_json'] or '{}')
        except Exception:
            continue
        if p.get('collect') and [str(g) for g in p.get('groups') or []] == [group]:
            return r['id'], r['status']
    return None, None


def start(group, request, key='finance', author='المدير', owner=None, chat=None):
    from app import agent_runner
    group = ' '.join(str(group or '').split())[:60]
    if len(group) < 3:
        return 'اكتب اسم القروب كما يظهر في واتساب، مثل: مدى التطوير.'
    try:  # a stuck earlier collection is reported (with its reason) before anything new is queued
        sweep()
    except Exception as exc:
        print('GROUP_FILES_SWEEP', type(exc).__name__, str(exc)[:120], flush=True)
    busy, status = pending(group)
    if busy:
        return (f'⏳ قراءة قروب «{group}» شغالة الآن على جهاز العمل (مهمة #{busy} — ' +
                ('بالانتظار' if status == 'queued' else 'قيد التنفيذ') +
                '). لا تكرر الطلب: أول ما تخلص يوصلك الرد هنا وعلى واتساب، ولو تعطلت يوصلك السبب خلال دقائق.')
    tid, error = agent_runner.create_task('wa_group_read', {'groups': [group], 'collect': True}, str(author or 'تلقائي')[:80])
    if not tid:
        return 'تعذر: ' + str(error)
    resume = {'key': key, 'text': str(request or '')[:1500], 'author': str(author or '')[:80],
              'owner': owner, 'chat': list(chat) if chat else None}
    with db() as c:  # who asked and what to finish stays on the server (the work computer gets only the group name)
        c.execute('''CREATE TABLE IF NOT EXISTS group_file_requests(task_id BIGINT PRIMARY KEY, resume_json TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW())''')
        c.execute('INSERT INTO group_file_requests(task_id,resume_json) VALUES(%s,%s)', (tid, json.dumps(resume, ensure_ascii=False)))
    return (f'📥 جهاز العمل يفتح الآن «{group}» في واتساب الوكيل ويقرأ آخر رسائله ويجمع ملفاته — قراءة فقط '
            f'بدون كتابة في القروب (مهمة #{tid}). أول ما توصل الملفات أكمل طلبك وأرد عليك هنا وعلى واتساب.')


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
            text = ' '.join(str(m.get('text') or ('[رسالة صوتية]' if m.get('voice') else
                                                  (f'[صورة بلا نص — الملف {m["file"]}]' if m.get('file') else '[مرفق]')
                                                  if m.get('media') else '')).split())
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
    names, source_ids = [], []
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
    if not names and not chat_text:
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

