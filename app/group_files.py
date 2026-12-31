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


RUNNING = ('queued', 'running', 'stopping')
REUSE_MINUTES = 15  # a read that finished this recently is reused for a colleague's request instead of opening the group again


def _key(group):
    return ' '.join(str(group or '').replace('«', ' ').replace('»', ' ').split()).lower()


def _tables(c):
    c.execute('''CREATE TABLE IF NOT EXISTS group_file_requests(task_id BIGINT PRIMARY KEY, resume_json TEXT NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW())''')
    # هند، 25 ديسمبر 2026: four colleagues opened four reads of the same group in minutes (#6538 #6546 #6548 #6550).
    # A later request for a group already being read joins that read here and is finished with the same files.
    c.execute('''CREATE TABLE IF NOT EXISTS group_file_followers(id BIGSERIAL PRIMARY KEY, task_id BIGINT NOT NULL,
        resume_json TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW())''')


def _reads(c, group, minutes=60):
    """The collection reads of this group in the last hour, newest first."""
    rows = c.execute("""SELECT id, status, created_by, created_at, started_at, finished_at, params_json FROM runner_tasks
        WHERE kind='wa_group_read' AND params_json::jsonb->>'collect'='true' AND created_at>NOW()-make_interval(mins => %s)
        ORDER BY id DESC LIMIT 50""", (minutes,)).fetchall()
    key = _key(group)
    return [r for r in rows if _key((json.loads(r['params_json'] or '{}').get('groups') or [''])[0]) == key]


def _ago(c, when):
    if not when:
        return ''
    minutes = int(c.execute('SELECT EXTRACT(EPOCH FROM NOW()-%s::timestamptz)/60 m', (when,)).fetchone()['m'] or 0)
    return 'الآن' if minutes < 1 else f'قبل {minutes} دقيقة'


STATES = {'queued': 'بانتظار جهاز العمل', 'running': 'جاري القراءة على جهاز العمل', 'stopping': 'جاري الإيقاف',
          'done': 'انتهت', 'failed': 'تعذرت', 'stopped': 'أوقفت'}


def start(group, request, key='finance', author='المدير', owner=None, chat=None):
    from app import agent_runner
    group = ' '.join(str(group or '').split())[:60]
    if len(group) < 3:
        return 'اكتب اسم القروب كما يظهر في واتساب، مثل: مدى التطوير.'
    resume = {'key': key, 'text': str(request or '')[:1500], 'author': str(author or '')[:80],
              'owner': owner, 'chat': list(chat) if chat else None}
    agent_runner.init()
    reuse = None
    with db() as c:  # one read per group at a time: the lock makes two colleagues asking together see each other
        _tables(c)
        c.execute('SELECT pg_advisory_xact_lock(hashtext(%s))', ('group_files|' + _key(group),))
        reads = _reads(c, group, 30)
        live = next((r for r in reads if r['status'] in RUNNING), None)
        if live:
            tid = live['id']
            asked = [json.loads(r['resume_json']) for r in c.execute(
                '''SELECT resume_json FROM group_file_requests WHERE task_id=%s UNION ALL
                   SELECT resume_json FROM group_file_followers WHERE task_id=%s''', (tid, tid)).fetchall()]
            same = any(a.get('author') == resume['author'] and a.get('text') == resume['text'] for a in asked)
            if not same:
                c.execute('INSERT INTO group_file_followers(task_id,resume_json) VALUES(%s,%s)',
                          (tid, json.dumps(resume, ensure_ascii=False)))
            return (f'⏳ «{group}» تُقرأ الآن فعلًا (مهمة #{tid} — {STATES.get(live["status"], live["status"])}، طلبها '
                    f'{live["created_by"] or "زميل"} {_ago(c, live["created_at"])}). لم أفتح قراءة جديدة؛ '
                    + ('طلبك مسجل عليها من قبل' if same else 'ضممت طلبك إليها') +
                    f' وسيصلك الرد مع نتيجتها. للاستعلام: group_files بـ status = {tid}.')
        recent = next((r for r in reads if r['status'] == 'done' and r['finished_at'] and
                       c.execute('SELECT %s::timestamptz>NOW()-make_interval(mins => %s) ok', (r['finished_at'], REUSE_MINUTES)).fetchone()['ok']), None)
        if recent:
            reuse = (recent['id'], _ago(c, recent['finished_at']))
        else:
            tid, error = agent_runner.create_task('wa_group_read', {'groups': [group], 'collect': True}, str(author or 'تلقائي')[:80])
            if not tid:
                return 'تعذر: ' + str(error)
            # who asked and what to finish stays on the server (the work computer gets only the group name)
            c.execute('INSERT INTO group_file_requests(task_id,resume_json) VALUES(%s,%s) ON CONFLICT (task_id) DO NOTHING',
                      (tid, json.dumps(resume, ensure_ascii=False)))
    if reuse:
        import threading
        threading.Thread(target=_finish_from, args=(reuse[0], resume), daemon=True).start()
        return (f'📂 «{group}» قُرئت {reuse[1]} (مهمة #{reuse[0]})؛ لن أفتحها مرة ثانية — أكمل طلبك الآن من نفس القراءة '
                'وأرد عليك هنا وعلى واتساب.')
    return (f'📥 جهاز العمل يفتح الآن «{group}» في واتساب الوكيل ويقرأ آخر رسائله ويجمع ملفاته — قراءة فقط '
            f'بدون كتابة في القروب (مهمة #{tid}). أول ما توصل الملفات أكمل طلبك وأرد عليك هنا وعلى واتساب. '
            f'أي زميل يطلب نفس القروب الآن ينضم لهذه المهمة بدل فتح قراءة جديدة؛ للاستعلام: group_files بـ status = {tid}.')


def status(ref):
    """Where a group read stands, by its task number or by the group name — so a colleague does not open it again."""
    ref = str(ref or '').strip().lstrip('#')
    with db() as c:
        _tables(c)
        if ref.isdigit():
            rows = c.execute("""SELECT id, status, created_by, created_at, started_at, finished_at, params_json, result_json
                FROM runner_tasks WHERE id=%s AND kind='wa_group_read' AND params_json::jsonb->>'collect'='true'""", (int(ref),)).fetchall()
        else:
            rows = _reads(c, ref, 24 * 60)[:1]
            if rows:
                rows = c.execute('''SELECT id, status, created_by, created_at, started_at, finished_at, params_json, result_json
                    FROM runner_tasks WHERE id=%s''', (rows[0]['id'],)).fetchall()
        if not rows:
            return f'لا توجد قراءة قروب برقم/اسم «{ref}» خلال آخر 24 ساعة. يمكنك طلبها بـ group_files.'
        r = rows[0]
        tid = r['id']
        group = (json.loads(r['params_json'] or '{}').get('groups') or [''])[0]
        files = c.execute("SELECT COUNT(*) n FROM runner_files WHERE task_id=%s AND mime<>'text/plain'", (tid,)).fetchone()['n']
        joined = c.execute('SELECT resume_json FROM group_file_followers WHERE task_id=%s ORDER BY id', (tid,)).fetchall()
        who = [json.loads(j['resume_json']).get('author') or '' for j in joined]
        line = (f'مهمة #{tid} — «{group}»: {STATES.get(r["status"], r["status"])}. طلبها {r["created_by"] or "زميل"} '
                f'{_ago(c, r["created_at"])}')
        if r['finished_at']:
            line += f'، وانتهت {_ago(c, r["finished_at"])}'
        if r['status'] == 'done':
            line += f'، ملفات منزلة: {files}'
        if r['status'] == 'failed':
            err = str(json.loads(r['result_json'] or '{}').get('error') or '')[:150]
            line += '، السبب: ' + (err or 'غير معروف')
        if who:
            line += '. منضمون لها: ' + '، '.join(w for w in who if w)
        if r['status'] in RUNNING:
            line += '. لا تفتح قراءة جديدة؛ الرد يصل لكل من طلبها.'
        return line + '.'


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


def _deliver(reply):
    from app import owner_briefing
    try:
        from app.transport_desk import run_async
        run_async(lambda: owner_briefing.deliver(reply), timeout=60)
    except Exception as exc:
        print('GROUP_FILES_DELIVER', type(exc).__name__, str(exc)[:120], flush=True)


def _load(tid):
    with db() as c:
        _tables(c)
        task = c.execute('SELECT params_json FROM runner_tasks WHERE id=%s', (tid,)).fetchone()
        ask = c.execute('SELECT resume_json FROM group_file_requests WHERE task_id=%s', (tid,)).fetchone()
        followers = c.execute('SELECT resume_json FROM group_file_followers WHERE task_id=%s ORDER BY id', (tid,)).fetchall()
        files = c.execute('''SELECT name, mime, data FROM runner_files WHERE task_id=%s AND mime<>'text/plain' ORDER BY id''',
                          (tid,)).fetchall()
        raw = c.execute('''SELECT data FROM runner_files WHERE task_id=%s AND mime='text/plain' ORDER BY id DESC LIMIT 1''', (tid,)).fetchone()
    params = json.loads((task or {}).get('params_json') or '{}')
    group = (params.get('groups') or [''])[0]
    resume = json.loads(ask['resume_json']) if ask else {}
    return group, resume, [json.loads(f['resume_json']) for f in followers], files, raw


def _finish(tid, group, resume, files, raw):
    """Finish one requester's request with what the read brought (files kept for that requester)."""
    from app import staff_documents, virtual_office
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
        reply = (f'⚠️ ما لقيت ملفات أقدر أنزلها من قروب «{group}» في آخر رسائله (مهمة #{tid}). تأكد أن القروب مفتوح في واتساب الوكيل على جهاز '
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
        prompt += (f'\n[هذه نتيجة قراءة القروب (مهمة #{tid}) — لا تستدعِ group_files لنفس القروب مرة أخرى لهذا الطلب. '
                   'نفّذ الطلب كاملًا بما وصلك: لخص المطلوب والمتابعات، وسجل ما يخص قسمك. لا ترسل شيئًا لأي عميل.]')
        chat = tuple(resume['chat']) if resume.get('chat') else None
        archive_args = {'source_ids': tuple(source_ids)} if resume.get('key') == 'archive' else {}
        reply = virtual_office.ask(resume.get('key') or 'finance', prompt, resume.get('author') or 'المدير', owner=owner, chat=chat, **archive_args)
    _deliver(reply)
    return reply


def _finish_from(tid, resume):
    """A colleague asked for a group that was read a few minutes ago: answer from that read, no new one."""
    try:
        group, _, _, files, raw = _load(tid)
        return _finish(tid, group, resume, files, raw)
    except Exception as exc:
        print('GROUP_FILES_REUSE', tid, type(exc).__name__, str(exc)[:120], flush=True)


def after(tid):
    """The read finished: keep the files for each requester, then run each original request again with them."""
    group, resume, followers, files, raw = _load(tid)
    reply = _finish(tid, group, resume, files, raw)
    for follower in followers:  # colleagues who asked for the same group while it was being read
        try:
            _finish(tid, group, follower, files, raw)
        except Exception as exc:
            print('GROUP_FILES_FOLLOWER', tid, type(exc).__name__, str(exc)[:120], flush=True)
    print('GROUP_FILES', tid, group, len(files), 'followers', len(followers), flush=True)
    return reply


def failed(tid, error=''):
    """The work computer could not open the group or read it: tell every requester at once, with what to do."""
    from app import virtual_office
    group, resume, followers, _, _ = _load(tid)
    reason = str(error or '').strip()[:200] or 'سبب غير معروف'
    reply = (f'⚠️ ما قدرت أجمع ملفات قروب «{group}» (مهمة #{tid}): {reason}\n'
             'إذا اسم القروب في واتساب الوكيل مختلف، اكتب لي اسمه كما يظهر بالضبط؛ أو أرسل لي الملفات هنا مباشرة.')
    for who in [resume] + followers:
        virtual_office.log(who.get('key') or 'finance', 'المنصة', who.get('author') or '', '📥 ' + group, reply)
    _deliver(reply)
    print('GROUP_FILES_FAILED', tid, group, reason[:120], flush=True)
    return reply
