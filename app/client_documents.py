"""Archive of the documents of Afaq Tuwaiq itself and of the companies that authorized Afaq (owner, 15 Dec 2026):
«مطلوب واحد من موظفين المكتب يجمع المستندات عندو ويسجلها: أسماء المستندات مثلًا سجل تجاري مدى التطوير، في حالة طلبنا منه
المستند يزودنا بنسخة منه — يستلم القسم كامل، يحفظ مستندات الشركات المفوضة عندنا».

سلمى (أمينة المستندات) keeps each file under its company and its document type (سجل تجاري، شهادة ضريبية، عنوان وطني، تفويض فسح…).
A file comes from what the team member sent her on WhatsApp / uploaded in the office (staff_documents), or from a WhatsApp group
through group_files. On request she sends a copy: a PDF in the same WhatsApp chat, or a download link in the office.
A newer copy becomes current; exact archived copies may be deleted through the manager-approved office_archive_delete flow.
"""
import hashlib
import io
import re

from app.storage import db, utcnow

TYPES = (
    ('customs_license', 'رخصة التخليص الجمركي', r'رخص\S*\s*(ال)?تخليص|مخلص|customs\s*(broker|licen)'),
    ('transport_license', 'رخصة النقل', r'رخص\S*\s*(ال)?نقل|نقل\s*بري|transport\s*licen'),
    ('commercial_registration', 'السجل التجاري', r'سجل\s*تجار|السجل|commercial\s*reg|\bCR\b'),
    ('vat_certificate', 'شهادة ضريبة القيمة المضافة', r'ضريب|vat|tax'),
    ('zakat_certificate', 'شهادة الزكاة', r'زكا'),
    ('national_address', 'العنوان الوطني', r'عنوان\s*وطني|العنوان|national\s*address'),
    ('chamber_certificate', 'شهادة الغرفة التجارية', r'غرف'),
    ('fasah_authorization', 'تفويض فسح', r'تفويض|توكيل|authori[sz]'),
    ('authorization_letter', 'خطاب تفويض', r'خطاب'),
    ('id_copy', 'هوية/إقامة المفوض', r'هوي|اقام|إقام|جواز|\bid\b'),
    ('municipal_license', 'رخصة البلدية', r'بلدي'),
    ('import_license', 'رخصة/سجل مستورد', r'مستورد|استيراد|import'),
    ('saber_account', 'حساب سابر', r'سابر|saber'),
    ('contract', 'عقد', r'عقد|contract'),
    ('sfda_license', 'رخصة الغذاء والدواء', r'غذاء|غذائي|sfda|food'),
    ('bank_letter', 'خطاب بنكي/آيبان', r'بنك|ايبان|آيبان|iban'),
)
LABEL = {k: v for k, v, _ in TYPES}


def init():
    with db() as c:
        c.execute('''CREATE TABLE IF NOT EXISTS client_documents(id BIGSERIAL PRIMARY KEY, company TEXT NOT NULL,
            company_key TEXT NOT NULL, doc_type TEXT NOT NULL, title TEXT NOT NULL, filename TEXT NOT NULL, mime TEXT NOT NULL,
            data BYTEA NOT NULL, sha256 TEXT NOT NULL, expires_on DATE, note TEXT NOT NULL DEFAULT '', added_by TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMPTZ NOT NULL, UNIQUE(company_key, sha256))''')
        c.execute('CREATE INDEX IF NOT EXISTS client_documents_company ON client_documents(company_key, doc_type, id DESC)')


def key_of(company):
    t = re.sub(r'[ًٌٍَُِّْـ]', '', str(company or '')).translate(str.maketrans('ىةأإآ', 'يهااا')).lower()
    t = re.sub(r'\b(شركة|شركه|مؤسسة|مؤسسه|مصنع|company|co|ltd|est)\b', ' ', t)
    words = [w[2:] if w.startswith('ال') and len(w) > 4 else w for w in re.findall(r'[\w]+', t)]
    return ' '.join(words)


def type_of(text):
    text = str(text or '')
    if text in LABEL:
        return text
    for k, _, pattern in TYPES:
        if re.search(pattern, text, re.I):
            return k
    return 'other'


def _find_company(c, company):
    """The archived spelling of the company («مدي التطوير» = «مدى التطوير للتجارة»)."""
    key = key_of(company)
    if not key:
        return None
    rows = c.execute('SELECT DISTINCT company, company_key FROM client_documents').fetchall()
    for r in rows:
        if r['company_key'] == key:
            return r
    hits = [r for r in rows if key in r['company_key'] or r['company_key'] in key]
    return hits[0] if len(hits) == 1 else None


def _senders(owner):
    """Owner, 15 Dec 2026: «مستندات سلة الرحايب ارسلتها في واتساب الوكيل ما وصلت سلمى» — the office (office:<id>) and the
    owner's WhatsApp chat with the agent are the same person: both inboxes are read."""
    import os
    out = [str(owner or '')]
    me = re.sub(r'\D', '', os.getenv('WHATSAPP_COMMAND_OWNER', ''))
    digits = re.sub(r'\D', '', str(owner or ''))
    if me and (str(owner or '').startswith('office:') or digits.endswith(me[-9:])):
        out += [me, 'office:%']
    return [x for x in out if x]


def recent(owner, hours=72, limit=30):
    """Files sent lately, newest first. Owner, 15 Dec 2026: «لا من قروب ولا حتى واتساب المكتب ما وصلها ولا مستند» —
    for the manager (office or his WhatsApp) every file ANY team member sent to the agent counts, whoever's number it
    came from; a team member sees his own files."""
    from app import staff_documents
    staff_documents.init()
    whos = _senders(owner)
    manager = 'office:%' in whos or str(owner or '').startswith('office:')
    with db() as c:
        if manager:
            return [dict(r) for r in c.execute('''SELECT id, sender, filename, mime, data, created_at FROM staff_documents
                WHERE created_at > NOW() - make_interval(hours => %s) ORDER BY id DESC LIMIT %s''', (int(hours), int(limit))).fetchall()]
        norm = [staff_documents._sender(w) for w in whos if '%' not in w]
        return [dict(r) for r in c.execute('''SELECT id, sender, filename, mime, data, created_at FROM staff_documents
            WHERE sender = ANY(%s) AND created_at > NOW() - make_interval(hours => %s) ORDER BY id DESC LIMIT %s''',
                                           (norm, int(hours), int(limit))).fetchall()]


def inbox_text(owner):
    rows = recent(owner)
    if not rows:
        return 'ما وصلني منك أي ملف في آخر 3 أيام (لا على واتساب الوكيل ولا في المكتب).'
    return ('📥 الملفات اللي وصلتني منك (آخر 3 أيام) — احفظ كل واحد باسمه:\n' +
            '\n'.join(f'• {r["filename"] or "ملف بدون اسم"} ({r["created_at"]:%d/%m %H:%M}' +
                      (f'، من …{str(r["sender"])[-4:]}' if not str(r["sender"]).startswith('office:') else '، من المكتب') + ')'
                      for r in rows))


def save(owner, company, doc_type, name=None, expires=None, note='', actor=''):
    company = ' '.join(str(company or '').split())[:120]
    if len(company) < 2:
        raise ValueError('اكتب اسم الشركة صاحبة المستند.')
    rows = recent(owner) if owner else []
    row = None
    if name:
        key = re.sub(r'\s+', '', str(name)).casefold()
        row = next((r for r in rows if key and key in re.sub(r'\s+', '', r['filename'] or '').casefold()), None)
    else:
        row = rows[0] if rows else None
    if not row:
        raise ValueError('ما لقيت ملفًا مرسلًا لي. أرسل المستند (PDF أو صورة) ثم اكتب: احفظيه سجل تجاري لشركة …')
    kind = type_of(doc_type)
    title = LABEL.get(kind) or (' '.join(str(doc_type or '').split())[:60] or 'مستند')
    data = bytes(row['data'])
    info, found_expiry = details(row)
    expires = expires or found_expiry
    note = (str(note or '') + ' ' + info).strip()
    init()
    with db() as c:
        same = _find_company(c, company)
        if same:
            company = same['company']
        ck = key_of(company)
        new = c.execute('''INSERT INTO client_documents(company,company_key,doc_type,title,filename,mime,data,sha256,expires_on,note,added_by,created_at)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(company_key,sha256) DO NOTHING RETURNING id''',
                        (company, ck, kind, title, row['filename'] or 'document', row['mime'] or '', data,
                         hashlib.sha256(data).hexdigest(), expires or None, str(note or '')[:600], str(actor or '')[:80],
                         utcnow())).fetchone()
        count = c.execute('SELECT COUNT(DISTINCT doc_type) n FROM client_documents WHERE company_key=%s', (ck,)).fetchone()['n']
    if not new:
        return f'📁 «{title}» لـ{company} محفوظ عندي من قبل (نفس الملف).'
    return (f'📁 حفظت «{title}» لـ{company} (ملف {row["filename"] or "-"}' + (f'، ينتهي {expires}' if expires else '') +
            f') — رقم {new["id"]}. عندي لهذه الشركة الآن {count} نوع مستند.' + (f'\nالتفاصيل: {info}' if info else ''))


def list_text(company=None):
    init()
    with db() as c:
        if company:
            same = _find_company(c, company)
            if not same:
                return f'ما عندي مستندات محفوظة لـ«{company}». أرسل لي مستنداتهم وأحفظها.'
            rows = c.execute('''SELECT DISTINCT ON (doc_type) id, company, title, filename, expires_on, note, created_at FROM client_documents
                WHERE company_key=%s ORDER BY doc_type, id DESC''', (same['company_key'],)).fetchall()
            lines = [f'📁 مستندات {same["company"]}:']
            for r in rows:
                exp = f' — ينتهي {r["expires_on"]}' if r['expires_on'] else ''
                lines.append(f'• {r["title"]} (رقم {r["id"]}){exp}' + (f'\n   {r["note"]}' if r['note'] and 'النوع' in r['note'] else ''))
            have = {r['title'] for r in rows}
            ours = bool(re.search(r'افاق|آفاق|afaq', same['company'], re.I))  # Afaq's own file (owner, 15 Dec 2026)
            need = (('commercial_registration', 'vat_certificate', 'zakat_certificate', 'national_address', 'customs_license',
                     'transport_license', 'chamber_certificate') if ours else
                    ('commercial_registration', 'vat_certificate', 'national_address', 'fasah_authorization'))
            missing = [LABEL[k] for k in need if LABEL[k] not in have]
            if missing:
                lines.append('ناقص: ' + '، '.join(missing))
            return '\n'.join(lines)
        rows = c.execute('''SELECT company, COUNT(DISTINCT doc_type) n, MAX(created_at) last FROM client_documents
            GROUP BY company ORDER BY company''').fetchall()
    if not rows:
        return 'الأرشيف فاضي للحين — أرسل لي مستندات الشركات المفوضة (سجل تجاري، ضريبي، عنوان وطني، تفويض) وأحفظها باسم كل شركة.'
    return '📁 أرشيف مستندات الشركات المفوضة:\n' + '\n'.join(f'• {r["company"]}: {r["n"]} نوع مستند' for r in rows)


def find(company, doc_type):
    init()
    with db() as c:
        same = _find_company(c, company)
        if not same:
            return None
        kind = type_of(doc_type)
        row = c.execute('''SELECT * FROM client_documents WHERE company_key=%s AND (doc_type=%s OR title=%s) ORDER BY id DESC LIMIT 1''',
                        (same['company_key'], kind, str(doc_type or ''))).fetchone()
    return dict(row) if row else None


def as_pdf(row):
    data, mime = bytes(row['data']), str(row['mime'] or '')
    if data.startswith(b'%PDF'):
        return data
    if mime.startswith('image/') or data[:3] == b'\xff\xd8\xff' or data[:4] == b'\x89PNG':
        from PIL import Image
        out = io.BytesIO()
        Image.open(io.BytesIO(data)).convert('RGB').save(out, 'PDF', resolution=150)
        return out.getvalue()
    return None


def send(company, doc_type, chat):
    """A copy of the document: as a PDF in this WhatsApp chat, or a link in the office."""
    row = find(company, doc_type)
    if not row:
        return (f'ما عندي «{LABEL.get(type_of(doc_type), doc_type)}» لـ«{company}». ' + list_text(company))
    caption = f'📁 {row["title"]} — {row["company"]}'
    if not chat or chat[0] == 'office':
        return f'{caption}\nحمّله من هنا: /office/docs/{row["id"]}'
    content = as_pdf(row)
    if not content:
        return f'{caption}\nالملف ليس PDF أو صورة؛ حمّله من المكتب: /office/docs/{row["id"]}'
    import secrets
    from app import zernio_whatsapp as z
    from app.transport_desk import run_async
    key = 'wa-document-' + hashlib.sha256(content + str(chat[1]).encode() + secrets.token_bytes(8)).hexdigest()
    safe = re.sub(r'[^\w\- ]', '', f'{row["title"]} {row["company"]}').strip()[:80] or 'document'

    async def go():
        with z.dispatch_guard(lambda: None):
            return await z.send_document(chat[0], content, safe + '.pdf', caption[:1000], expected_account=z.account_id(),
                                         expected_conversation=str(chat[1]), idempotency_key=key)
    try:
        result = run_async(go, timeout=90)
    except Exception as exc:
        return f'{caption}\nتعذر إرساله هنا ({type(exc).__name__}) — حمّله من المكتب: /office/docs/{row["id"]}'
    if isinstance(result, dict) and result.get('status') in ('sent', 'accepted', 'public_link_warning'):
        return f'✅ أرسلت لك نسخة على واتساب: {caption}\n(ومن المكتب: /office/docs/{row["id"]})'
    return f'{caption}\nما تأكد الإرسال — حمّله من المكتب: /office/docs/{row["id"]}'


# ---------- saved website links (owner, 15 Dec 2026: «تحفظ روابط المواقع زي هاباغ لويد وموانئ دبي… لما أقول لها افتحي») ----------
SECRETY = re.compile(r'(pass(word)?|pwd|token|otp|secret|session|api[_-]?key)=', re.I)


def init_links():
    with db() as c:
        c.execute('''CREATE TABLE IF NOT EXISTS saved_links(id BIGSERIAL PRIMARY KEY, name TEXT NOT NULL, name_key TEXT NOT NULL,
            url TEXT NOT NULL UNIQUE, note TEXT NOT NULL DEFAULT '', added_by TEXT NOT NULL DEFAULT '', created_at TIMESTAMPTZ NOT NULL)''')


def _url(value):
    m = re.search(r'https?://[^\s<>"\']+', str(value or ''))
    if not m:
        m = re.search(r'\b(?:www\.)?[a-z0-9-]+(?:\.[a-z0-9-]+)+(?:/[^\s<>"\']*)?', str(value or ''), re.I)
        return ('https://' + m.group(0)) if m else ''
    return m.group(0).rstrip('.,،)')


def save_link(name, url, note='', actor=''):
    url = _url(url)
    if not url:
        raise ValueError('أرسل الرابط كاملًا، مثل: https://www.hapag-lloyd.com')
    if SECRETY.search(url):
        raise ValueError('الرابط فيه كلمة مرور أو رمز دخول؛ ما أحفظ بيانات الدخول — أرسل رابط الصفحة بدونها.')
    name = ' '.join(str(name or '').split())[:80] or re.sub(r'^https?://(www\.)?', '', url).split('/')[0]
    init_links()
    with db() as c:
        row = c.execute('''INSERT INTO saved_links(name,name_key,url,note,added_by,created_at) VALUES(%s,%s,%s,%s,%s,%s)
            ON CONFLICT(url) DO UPDATE SET name=EXCLUDED.name, name_key=EXCLUDED.name_key, note=EXCLUDED.note RETURNING id''',
                        (name, key_of(name), url, str(note or '')[:200], str(actor or '')[:80], utcnow())).fetchone()
    return f'🔗 حفظت رابط «{name}» (رقم {row["id"]}): {url}\nقل «افتحي {name}» وأعطيك الرابط.'


def links_text():
    init_links()
    with db() as c:
        rows = c.execute('SELECT id, name, url FROM saved_links ORDER BY name').fetchall()
    if not rows:
        return 'ما عندي روابط محفوظة للحين — أرسل لي رابط الموقع واسمه (مثل: هاباغ لويد https://…) وأحفظه.'
    return '🔗 الروابط المحفوظة:\n' + '\n'.join(f'• {r["name"]}: {r["url"]}' for r in rows)


def open_link(name):
    init_links()
    key = key_of(name)
    with db() as c:
        rows = c.execute('SELECT name, name_key, url FROM saved_links ORDER BY id DESC').fetchall()
    words = set(key.split())
    best = [r for r in rows if r['name_key'] == key] or [r for r in rows if key and (key in r['name_key'] or r['name_key'] in key)] \
        or [r for r in rows if words & set(r['name_key'].split())] \
        or [r for r in rows if key.replace(' ', '') and key.replace(' ', '') in r['url'].lower().replace('-', '')]
    if not best:
        return f'ما عندي رابط باسم «{name}». ' + links_text()
    if len(best) > 1 and len({r['url'] for r in best}) > 1:
        return 'عندي أكثر من رابط قريب:\n' + '\n'.join(f'• {r["name"]}: {r["url"]}' for r in best[:6])
    return f'🔗 {best[0]["name"]} — اضغط لفتحه:\n{best[0]["url"]}'


# ---------- save everything just sent, classified from the file itself (owner, 15 Dec 2026: WhatsApp files arrive unnamed) ----------
CONTENT = (
    ('vat_certificate', r'ضريبة\s*القيمة\s*المضافة|VAT\s*Registration|Value\s*Added\s*Tax'),
    ('national_address', r'إثبات\s*عنوان|اثبات\s*عنوان|العنوان\s*الوطني|National\s*Address'),
    ('sfda_license', r'رخصة\s*منشأة\s*غذائية|الغذاء\s*والدواء|Food\s*(and|&)\s*Drug|Food\s*Establishment'),
    ('customs_license', r'رخصة\s*(مزاولة\s*)?(مهنة\s*)?التخليص|Customs\s*Broker'),
    ('transport_license', r'رخصة\s*(نقل|النقل)|هيئة\s*النقل|Transport\s*General\s*Authority'),
    ('zakat_certificate', r'شهادة\s*(ال)?زكاة|Zakat\s*Certificate'),
    ('chamber_certificate', r'الغرفة\s*التجارية|Chamber\s*of\s*Commerce'),
    ('fasah_authorization', r'تفويض|Authori[sz]ation'),
    ('commercial_registration', r'السجل\s*التجاري|سجل\s*تجاري|Commercial\s*Regist'),
)


def _pdf_text(data):
    import subprocess
    import tempfile
    if not data.startswith(b'%PDF'):
        return ''
    with tempfile.NamedTemporaryFile(suffix='.pdf') as f:
        f.write(data)
        f.flush()
        try:
            return subprocess.run(['pdftotext', '-l', '2', '-enc', 'UTF-8', f.name, '-'], capture_output=True, text=True,
                                  timeout=30).stdout[:20000]
        except Exception:
            return ''


def classify(row):
    """The document type from its own content (text layer), then its name; AI reading only when both say nothing."""
    text = _pdf_text(bytes(row['data'])) + ' ' + str(row.get('filename') or '')
    for kind, pattern in CONTENT:
        if re.search(pattern, text, re.I):
            return kind
    if str(row.get('filename') or '').strip():
        kind = type_of(row['filename'])
        if kind != 'other':
            return kind
    answer = _read(row, 'ما نوع هذا المستند الرسمي؟ أجب بكلمتين فقط من: سجل تجاري، شهادة ضريبة، شهادة زكاة، '
                        'عنوان وطني، رخصة الغذاء والدواء، رخصة تخليص، رخصة نقل، غرفة تجارية، تفويض، هوية، عقد، أخرى.')
    return type_of(re.sub(r'^📄[^\n]*\n?', '', answer)) if answer else 'other'


def save_recent(owner, company, minutes=180, actor=''):
    """Every file sent in the last `minutes` and not archived yet → under `company`, each by its detected type."""
    company = ' '.join(str(company or '').split())[:120]
    if len(company) < 2:
        raise ValueError('اكتب اسم الشركة صاحبة المستندات.')
    init()
    rows = [r for r in recent(owner, hours=max(1, int(minutes) // 60 + 1)) if
            (r['created_at'] is None or True)]
    import datetime as _dt
    cutoff = utcnow() - _dt.timedelta(minutes=int(minutes))
    rows = [r for r in rows if r['created_at'] >= cutoff]
    if not rows:
        return f'ما وصلني أي ملف في آخر {minutes} دقيقة. أرسل المستندات على واتساب الوكيل أو ارفعها هنا بالمشبك.'
    out, seen = [], set()
    with db() as c:
        same = _find_company(c, company)
        if same:
            company = same['company']
        ck = key_of(company)
        for r in reversed(rows):  # oldest first
            data = bytes(r['data'])
            digest = hashlib.sha256(data).hexdigest()
            if digest in seen:
                continue
            seen.add(digest)
            if c.execute('SELECT 1 FROM client_documents WHERE company_key=%s AND sha256=%s', (ck, digest)).fetchone():
                out.append(f'• (محفوظ من قبل) {r["filename"] or "ملف"}')
                continue
            kind = classify(r)
            title = LABEL.get(kind, 'مستند')
            fname = r['filename'] or f'{title} - {company}.pdf'
            info, expiry = details(r)
            row = c.execute('''INSERT INTO client_documents(company,company_key,doc_type,title,filename,mime,data,sha256,expires_on,note,added_by,created_at)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(company_key,sha256) DO NOTHING RETURNING id''',
                            (company, ck, kind, title, fname, r['mime'] or '', data, digest, expiry, info or 'حُفظ من آخر الملفات المرسلة',
                             str(actor or '')[:80], utcnow())).fetchone()
            if row:
                out.append(f'• {title} (رقم {row["id"]})' + (f'\n   {info}' if info else ''))
    return f'📁 حفظت لـ{company} {sum(1 for x in out if "محفوظ من قبل" not in x)} مستند:\n' + '\n'.join(out) + '\n\n' + list_text(company)


DETAILS_Q = ('اقرأ هذا المستند الرسمي واكتب سطرًا واحدًا فقط بهذا الشكل بالضبط (اكتب - لما لا يوجد): '
             'النوع: … | المنشأة: … | الرقم: … | الإصدار: YYYY-MM-DD | الانتهاء: YYYY-MM-DD | ملاحظة: …')


def _read(row, question):
    import asyncio
    from app import staff_documents
    from app.transport_desk import run_async
    try:
        return str(run_async(lambda: staff_documents.answer(row, question), timeout=120) or '')
    except Exception:
        try:
            return str(asyncio.run(staff_documents.answer(row, question)) or '')
        except Exception as exc:
            print('CLIENT_DOC_READ', type(exc).__name__, str(exc)[:120], flush=True)
            return ''


def details(row):
    """(details line, expiry date or None) read from the document itself (owner: «لازم يحفظ المستند ويعرف تفاصيله»)."""
    text = _read(row, DETAILS_Q)
    line = next((ln.strip() for ln in text.splitlines() if 'النوع' in ln or 'الرقم' in ln), text.strip().splitlines()[-1] if text.strip() else '')
    line = re.sub(r'^📄.*?:\s*', '', line)[:500]
    m = re.search(r'الانتهاء\s*:\s*(\d{4}-\d{2}-\d{2})', line)
    return line, (m.group(1) if m else None)
