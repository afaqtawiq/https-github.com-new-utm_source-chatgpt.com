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
import datetime as dt
import json

from app.storage import db

KINDS = {'application/pdf', 'image/jpeg', 'image/png', 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'}


OPEN = ('queued', 'running', 'stopping')
REUSE_MINUTES = 20  # a finished collection of the same group is given back instead of opening a new one


def _table(c):
    c.execute('''CREATE TABLE IF NOT EXISTS group_file_requests(task_id BIGINT PRIMARY KEY, resume_json TEXT NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW())''')
    # 30 Dec 2026 (هند، سلمى، دانة): group_files answered only «جهاز العمل يفتح القروب…» 6–8 times in a row and nobody
    # could see what happened to a task. The outcome is now kept with the request so it can be asked for again.
    c.execute('ALTER TABLE group_file_requests ADD COLUMN IF NOT EXISTS result TEXT')
    c.execute('ALTER TABLE group_file_requests ADD COLUMN IF NOT EXISTS files_json TEXT')
    c.execute('ALTER TABLE group_file_requests ADD COLUMN IF NOT EXISTS finished_at TIMESTAMPTZ')
    c.execute('ALTER TABLE group_file_requests ADD COLUMN IF NOT EXISTS group_name TEXT')


def _minutes(when):
    if not when:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=dt.timezone.utc)
    return max(0, int((dt.datetime.now(dt.timezone.utc) - when).total_seconds() // 60))


def _save(tid, result, names=None):
    try:
        with db() as c:
            _table(c)
            c.execute('''UPDATE group_file_requests SET result=%s, files_json=%s, finished_at=NOW() WHERE task_id=%s''',
                      (str(result or '')[:6000], json.dumps(list(names or []), ensure_ascii=False), tid))
    except Exception as exc:
        print('GROUP_FILES_SAVE', tid, type(exc).__name__, str(exc)[:120], flush=True)


def status(tid):
    """What happened to a group_files task: waiting / running / finished with which files and which answer / failed why."""
    try:
        tid = int(str(tid).strip().lstrip('#'))
    except Exception:
        return 'اكتب رقم المهمة كما ظهر في رد group_files، مثل 10432.'
    with db() as c:
        _table(c)
        ask = c.execute('SELECT * FROM group_file_requests WHERE task_id=%s', (tid,)).fetchone()
        task = c.execute('SELECT id,status,params_json,created_at,started_at,finished_at,result_json FROM runner_tasks WHERE id=%s',
                         (tid,)).fetchone() if ask else None
        if not ask or not task:
            return f'المهمة #{tid} ليست مهمة جمع ملفات قروب (group_files).'
        steps = c.execute('SELECT ok,text FROM runner_steps WHERE task_id=%s ORDER BY id', (tid,)).fetchall()
        seen = c.execute('SELECT MAX(last_seen) s FROM runner_devices WHERE enabled').fetchone()['s'] \
            if c.execute("SELECT to_regclass('runner_devices') t").fetchone()['t'] else None
    group = (json.loads(task['params_json'] or '{}').get('groups') or [''])[0]
    state = task['status']
    head = f'📥 مهمة #{tid} — قروب «{group}»: '
    if state == 'queued':
        waited, last = _minutes(task['created_at']), _minutes(seen)
        text = head + f'بالانتظار منذ {waited} دقيقة؛ جهاز العمل لم يستلمها بعد.'
        if last is None or last > 5:
            text += (' ⚠️ جهاز العمل غير متصل' + (f' (آخر اتصال قبل {last} دقيقة)' if last is not None else '') +
                     ' — لن تصل الملفات قبل أن يعود. اطلب من المرسل إرسال الملف هنا مباشرة.')
        return text
    if state in ('running', 'stopping'):
        text = head + f'قيد التنفيذ منذ {_minutes(task["started_at"]) or 0} دقيقة.'
        if steps:
            text += '\nآخر خطوة: ' + ('✅ ' if steps[-1]['ok'] else '❌ ') + str(steps[-1]['text'])[:200]
        return text + '\nلا تفتح مهمة جديدة لنفس القروب؛ اسأل عن حالتها بعد دقائق.'
    errors = [str(s['text'])[:200] for s in steps if not s['ok']][-3:]
    if ask.get('result'):
        names = json.loads(ask.get('files_json') or '[]')
        text = head + ('انتهت ✅' if state == 'done' else 'انتهت دون نجاح ❌')
        if names:
            text += '\nالملفات المحفوظة (اقرأها بـ ask_document، name = اسم الملف): ' + '، '.join(names)
        elif state == 'done':
            text += '\nلم يُنزَّل أي ملف من القروب.'
        if errors:
            text += '\nأخطاء جهاز العمل: ' + ' | '.join(errors)
        return text + '\nالنتيجة التي أُرسلت:\n' + str(ask['result'])[:2500]
    if state == 'done':
        return head + 'قرأها جهاز العمل وما زال القسم يكمل الطلب بالملفات؛ اسأل بعد دقيقة.'
    why = str(json.loads(task.get('result_json') or '{}').get('error') or '') if task.get('result_json') else ''
    return head + 'فشلت ❌ ' + (why or ' | '.join(errors) or 'سبب غير معروف')


def start(group, request, key='finance', author='المدير', owner=None, chat=None, task=None):
    from app import agent_runner
    if task:
        return status(task)
    group = ' '.join(str(group or '').split())[:60]
    if len(group) < 3:
        return 'اكتب اسم القروب كما يظهر في واتساب، مثل: مدى التطوير.'
    agent_runner.init()
    with db() as c:
        _table(c)
        # 30 Dec 2026: the same request opened task after task (10432, 10444, 10475…) while the first one still waited.
        # A collection of the same group that is still open — or finished a few minutes ago — is reported, not repeated.
        last = c.execute('''SELECT r.task_id, t.status, r.result, r.finished_at FROM group_file_requests r
            JOIN runner_tasks t ON t.id=r.task_id
            WHERE t.kind='wa_group_read' AND t.params_json::jsonb->'groups'->>0=%s
              AND (t.status IN ('queued','running','stopping') OR (r.result IS NOT NULL AND r.finished_at>NOW()-make_interval(mins => %s)))
            ORDER BY r.task_id DESC LIMIT 1''', (group, REUSE_MINUTES)).fetchone()
    if last:
        prefix = ('ℹ️ لم أفتح مهمة جديدة: ' if last['status'] in OPEN else
                  f'ℹ️ جُمعت ملفات هذا القروب قبل {_minutes(last["finished_at"]) or 0} دقيقة، وهذه نتيجتها (لم أفتح مهمة جديدة):\n')
        return prefix + status(last['task_id'])
    tid, error = agent_runner.create_task('wa_group_read', {'groups': [group], 'collect': True}, str(author or 'تلقائي')[:80])
    if not tid:
        return 'تعذر: ' + str(error)
    resume = {'key': key, 'text': str(request or '')[:1500], 'author': str(author or '')[:80],
              'owner': owner, 'chat': list(chat) if chat else None}
    with db() as c:  # who asked and what to finish stays on the server (the work computer gets only the group name)
        c.execute('INSERT INTO group_file_requests(task_id,resume_json,group_name) VALUES(%s,%s,%s)',
                  (tid, json.dumps(resume, ensure_ascii=False), group))
    return (f'📥 جهاز العمل يفتح الآن «{group}» في واتساب الوكيل ويقرأ آخر رسائله ويجمع ملفاته — قراءة فقط '
            f'بدون كتابة في القروب (مهمة #{tid}). أول ما توصل الملفات أكمل طلبك وأرد عليك هنا وعلى واتساب. '
            f'للمتابعة استدعِ group_files بـ task={tid} بدل فتح مهمة جديدة.')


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
    """The read finished: keep the files for the requester, then run the original request again with them.

    It never ends silently (30 Dec 2026): an error here reports a clear failure to the requester instead."""
    try:
        return _after(tid)
    except Exception as exc:
        print('GROUP_FILES_AFTER', tid, type(exc).__name__, str(exc)[:160], flush=True)
        return failed(tid, f'تعذر إكمال الطلب بعد قراءة القروب ({type(exc).__name__})')


def _after(tid):
    from app import owner_briefing, staff_documents, virtual_office
    with db() as c:
        task = c.execute('SELECT params_json FROM runner_tasks WHERE id=%s', (tid,)).fetchone()
        ask = c.execute("SELECT resume_json FROM group_file_requests WHERE task_id=%s", (tid,)).fetchone() \
            if c.execute("SELECT to_regclass('group_file_requests') t").fetchone()['t'] else None
        files = c.execute('''SELECT name, mime, data FROM runner_files WHERE task_id=%s AND mime<>'text/plain' ORDER BY id''',
                          (tid,)).fetchall()
        raw = c.execute('''SELECT data FROM runner_files WHERE task_id=%s AND mime='text/plain' ORDER BY id DESC LIMIT 1''', (tid,)).fetchone()
        errors = [str(s['text'])[:200] for s in c.execute('SELECT ok,text FROM runner_steps WHERE task_id=%s ORDER BY id',
                                                           (tid,)).fetchall() if not s['ok']][-3:]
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
        reply = (f'⚠️ ما لقيت ملفات أقدر أنزلها من قروب «{group}» في آخر رسائله (مهمة #{tid}). تأكد أن القروب مفتوح في واتساب '
                 'الوكيل على جهاز العمل، أو أرسل لي الملفات هنا مباشرة.' + ('\nأخطاء جهاز العمل: ' + ' | '.join(errors) if errors else ''))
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
        else:  # 30 Dec 2026: the file showed in the messages but never arrived, and the department asked the group again and again
            got = sum(1 for f in files if f['mime'] in KINDS)
            prompt += ((f'\n\n[نزّل جهاز العمل {got} ملف من «{group}» لكن تعذر حفظها لك (مهمة #{tid})' if got else
                        f'\n\n[قرأ جهاز العمل الرسائل لكن لم يُنزَّل أي ملف من «{group}» (مهمة #{tid})')
                       + (' — أخطاء التنزيل: ' + ' | '.join(errors) if errors else '') +
                       '. لا تستدعِ group_files مرة أخرى لنفس القروب؛ قل بوضوح أي ملف لم يصل واطلب إرساله هنا مباشرة. '
                       'لا تحفظ ولا تستنتج بيانات مستند لم تقرأه.]')
        prompt += '\n[نفّذ الطلب كاملًا بما وصلك: لخص المطلوب والمتابعات، وسجل ما يخص قسمك. لا ترسل شيئًا لأي عميل.]'
        chat = tuple(resume['chat']) if resume.get('chat') else None
        archive_args = {'source_ids': tuple(source_ids)} if resume.get('key') == 'archive' else {}
        reply = virtual_office.ask(resume.get('key') or 'finance', prompt, resume.get('author') or 'المدير', owner=owner, chat=chat, **archive_args)
    _save(tid, reply, names)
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
    _save(tid, reply)
    try:
        virtual_office.log(resume.get('key') or 'finance', 'المنصة', resume.get('author') or '', '📥 ' + group, reply)
    except Exception as exc:
        print('GROUP_FILES_LOG', type(exc).__name__, str(exc)[:120], flush=True)
    try:
        from app.transport_desk import run_async
        run_async(lambda: owner_briefing.deliver(reply), timeout=60)
    except Exception as exc:
        print('GROUP_FILES_DELIVER', type(exc).__name__, str(exc)[:120], flush=True)
    print('GROUP_FILES_FAILED', tid, group, reason[:120], flush=True)
    return reply

