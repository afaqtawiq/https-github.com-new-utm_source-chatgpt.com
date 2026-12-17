"""Sara's internal SABER workbench over the existing saber_cases records.

No portal submission, payment, certificate issuance or approval is performed here.
Only a verified manager may use the workbench; drafts need a real source reference.
"""
import datetime as dt
import hashlib
import re

STATES = {'draft': 'مسودة', 'pending_approval': 'بانتظار الاعتماد', 'approved': 'معتمد للتقديم',
          'submitted': 'مقدم', 'under_review': 'قيد المراجعة', 'issued': 'صادر', 'rejected': 'مرفوض',
          'cancelled': 'ملغى'}
TYPES = {'shipment_certificate': 'شهادة إرسالية', 'product_certificate': 'شهادة مطابقة منتج', 'both': 'الاثنتان'}


def clean(value, maximum=200):
    return re.sub(r'\s+', ' ', str(value or '')).strip()[:maximum]


def workbench(c, args, *, manager, actor_id=None):
    if not manager:
        return 'متابعة ملفات سابر الداخلية للمدير الموثق فقط.'
    action = args.get('action') or 'list'
    if action == 'prepare':
        return prepare(c, args, actor_id)
    if action in ('show', 'issue_plan'):
        case_id = args.get('case_id')
        if isinstance(case_id, bool) or not isinstance(case_id, int) or case_id < 1:
            return 'حدد رقم ملف سابر الصحيح من قائمة الطلبات.'
        return show(c, case_id, issue_plan=action == 'issue_plan')
    if action != 'list':
        return 'الإجراء غير مدعوم.'
    records = c.execute("""SELECT id,case_reference,importer_name,invoice_number,status,due_at,certificate_number
        FROM saber_cases WHERE status NOT IN ('issued','cancelled') ORDER BY due_at NULLS LAST,id DESC LIMIT 25""").fetchall()
    if not records:
        return 'لا توجد ملفات سابر نشطة مسجلة. /saber'
    return 'طلبات سابر النشطة (حتى 25 طلبًا):\n' + '\n'.join(
        f'#{r["id"]} {r["case_reference"]} | {r.get("importer_name") or "المستورد غير محدد"} | '
        f'فاتورة {r.get("invoice_number") or "غير محددة"} | {STATES.get(r["status"],r["status"])} | '
        f'الموعد: {r["due_at"].date() if hasattr(r["due_at"], "date") else r["due_at"] or "غير محدد"} | /saber/{r["id"]}'
        for r in records)


def show(c, case_id, *, issue_plan=False):
    from app.saber_workflow import readiness
    case, products, missing = readiness(case_id, connection=c)
    if not case:
        return 'ملف سابر غير موجود.'
    followups = c.execute('SELECT title,due_at,status FROM saber_followups WHERE case_id=%s AND status=%s ORDER BY due_at NULLS LAST LIMIT 20',
                          (case_id,'open')).fetchall()
    docs = c.execute('SELECT id,document_type,filename FROM saber_documents WHERE case_id=%s ORDER BY id LIMIT 40',
                     (case_id,)).fetchall()
    lines = [f'ملف #{case_id} {case["case_reference"]} | {STATES.get(case["status"],case["status"])}',
             f'النوع: {TYPES.get(case.get("submission_type"),"غير محدد")} | المستورد: {case.get("importer_name") or "غير محدد"}',
             f'الفاتورة: {case.get("invoice_number") or "غير محددة"} | الشهادة المسجلة: {case.get("certificate_number") or "لا توجد"}',
             f'المنتجات: {len(products)} | المستندات: {len(docs)} | /saber/{case_id}']
    lines += [f'مستند #{r["id"]}: {r["document_type"]} — {r["filename"]}' for r in docs]
    lines += ['نواقص التجهيز المسجلة: ' + ('، '.join(missing) if missing else 'لا توجد نواقص آلية؛ يلزم التحقق من المطابقة والاعتماد.')]
    lines += [f'متابعة: {r["title"]} — {r["due_at"] or "دون موعد"}' for r in followups]
    lines.append('لا يعتبر اكتمال المسودة إصدارًا لشهادة أو اعتمادًا رسميًا. تحقق من الوثيقة ورقم الفاتورة قبل التسليم لفيصل.')
    if issue_plan:
        lines.extend(issuance_steps(case, missing))
    return '\n'.join(lines)


def issuance_steps(case, missing):
    steps = [
        'خطة الإصدار الرسمية — https://saber.sa/',
        '١. استكمال بيانات المستورد والفاتورة والمورد والمنشأ والمنتجات والبنود والكميات؛ التحقق من تطابقها مع الوثائق.',
        '٢. تسجيل المنتجات وتحديد اللوائح الفنية من المنصة. للمنتج الخاضع: استكمال مسار مطابقة المنتج مع جهة المطابقة المعتمدة وتقاريرها؛ أو استخدام شهادة مطابقة سارية مثبتة. لمسار الإقرار الذاتي: التحقق من أهلية المنتج قبل استخدامه.',
        '٣. لشهادة الإرسالية: اختيار المنتجات المسجلة والمطابقة، إدخال الفاتورة والكميات وبيانات الشحنة، ومراجعة المتطلبات التي تطلبها المنصة.',
        '٤. الحصول على اعتماد المالك للطلب والرسوم؛ المستخدم المخول وحده يقدم الطلب في سابر ويتابع مراجعة الجهة ويعتمد السداد حسب فاتورة المنصة. لا تسجل حالة مقدم قبل وجود رقم طلب حقيقي.',
        '٥. بعد الإصدار الرسمي: تنزيل الوثيقة، التحقق من رقمها وسريانها في سابر ومطابقة الفاتورة والبنود والكميات، ثم تسجيل الرقم والوثيقة في الملف وتسليمها لفيصل للتخليص.',
        'دليل الهيئة: https://www.saso.gov.sa/ar/eservices/pages/details.aspx?serviceid=397',
    ]
    status = case.get('status')
    if status in ('cancelled', 'rejected'):
        next_step = 'الطلب مرفوض/ملغى؛ لا تقدميه من جديد قبل مراجعة القرار.'
    elif status == 'issued':
        next_step = 'الحالة صادرة في السجل الداخلي، وليست تحققًا مستقلًا من المنصة. تحققي من الشهادة الأصلية والرقم والسريان قبل تسليمها.'
    elif status in ('submitted', 'under_review'):
        next_step = 'تابعي الطلب المسجل في المنصة مع المستخدم المخول؛ لا تعيدي تقديمه أو تسدديه.'
    elif missing:
        next_step = 'أوقفي التقديم؛ استكملي النواقص أولًا: ' + '، '.join(missing)
    elif status == 'approved':
        next_step = 'معتمد داخليًا؛ ينتقل للمخول بالتقديم عبر المنصة الرسمية، بعد التحقق من المتطلبات والرسوم.'
    else:
        next_step = 'راجعي الملف واطلبي اعتماد المالك في /saber؛ لا يوجد اعتماد رسمي بعد.'
    return steps + ['الخطوة الآن: ' + next_step]


def source_document(c, source):
    # Only exact references from actual office intake; preserve the original PDF
    # in the case, without inferring document type or trusting a model-supplied URL.
    match = re.fullmatch(r'sd:([1-9]\d*)', source)
    if match:
        return c.execute('SELECT filename,data FROM staff_documents WHERE id=%s', (int(match[1]),)).fetchone()
    match = re.fullmatch(r'rf:([1-9]\d*):([^\n]+)', source)
    if match:
        return c.execute('SELECT name AS filename,data FROM runner_files WHERE task_id=%s AND name=%s ORDER BY id DESC LIMIT 1',
                         (int(match[1]), match[2])).fetchone()
    return None


def prepare(c, args, actor_id):
    ref = clean(args.get('case_reference')).upper()
    invoice = clean(args.get('invoice_number'))
    importer = clean(args.get('importer_name'))
    source = clean(args.get('source_reference'))
    kind = args.get('submission_type')
    if not (4 <= len(ref) <= 100 and re.fullmatch(r'[\w./-]+', ref) and invoice and importer and source and kind in TYPES):
        return 'لم أنشئ مسودة: يلزم مرجع ملف محدد، رقم الفاتورة، اسم المستورد، مرجع المستند الحقيقي ونوع الشهادة.'
    if not actor_id:
        return 'لم أنشئ مسودة: هوية الاعتماد الداخلي غير متوفرة.'
    document = source_document(c, source)
    data = bytes(document['data']) if document and document.get('data') else b''
    if not data.startswith(b'%PDF') or len(data)>15*1024*1024:
        return 'لم أنشئ مسودة: مرجع المستند غير موجود أو ليس PDF صالحًا بالحجم المقبول؛ ارفعيه إلى ملف سابر.'
    # A transaction-level lock prevents repeated intake of one invoice for the same
    # importer and certificate type from opening competing drafts.
    c.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (importer.casefold()+'|'+invoice.casefold()+'|'+kind,))
    old = c.execute("""SELECT id,case_reference,importer_name,invoice_number,submission_type
        FROM saber_cases WHERE case_reference=%s OR
        (lower(trim(importer_name))=lower(%s) AND lower(trim(invoice_number))=lower(%s) AND submission_type=%s)
        ORDER BY id LIMIT 1""", (ref,importer,invoice,kind)).fetchone()
    if old:
        if (clean(old.get('importer_name')).casefold()!=importer.casefold() or
            clean(old.get('invoice_number')).casefold()!=invoice.casefold() or old.get('submission_type')!=kind):
            return f'المرجع موجود ببيانات مختلفة؛ راجع الملف #{old["id"]} في /saber/{old["id"]}؛ لم أعدله.'
        return f'الملف محفوظ مسبقًا #{old["id"]}؛ لم أكرر المسودة. /saber/{old["id"]}'
    date = None
    if args.get('invoice_date'):
        try:
            date = dt.date.fromisoformat(str(args['invoice_date']))
        except ValueError:
            return 'تاريخ الفاتورة غير صالح؛ لم أنشئ مسودة.'
    now = dt.datetime.now(dt.timezone.utc)
    notes = 'مرجع المستند الأصلي: '+source+'\nأعدته سارة للمراجعة؛ لم يُقدّم رسميًا.'
    case = c.execute("""INSERT INTO saber_cases(case_reference,importer_name,invoice_number,invoice_date,
        commercial_registration,supplier_name,country_of_origin,submission_type,regulatory_route,status,notes,
        created_by,created_at,updated_at,due_at)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,'unknown','draft',%s,%s,%s,%s,%s)
        ON CONFLICT(case_reference) DO NOTHING RETURNING id""",
        (ref,importer,invoice,date,clean(args.get('commercial_registration')),clean(args.get('supplier_name')),
         clean(args.get('country_of_origin')),kind,notes,actor_id,now,now,now+dt.timedelta(days=3))).fetchone()
    if not case:
        return 'المرجع أصبح مستخدمًا؛ افتح قائمة الملفات ولا تعاود الإنشاء.'
    c.execute('''INSERT INTO saber_documents(case_id,document_type,filename,media_type,file_size,file_sha256,
        content,extraction_status,created_by,created_at) VALUES(%s,'other',%s,'application/pdf',%s,%s,%s,'needs_review',%s,%s)''',
        (case['id'],clean(document.get('filename') or 'document.pdf'),len(data),hashlib.sha256(data).hexdigest(),data,actor_id,now))
    return f'جهزت مسودة ملف سابر #{case["id"]} وحفظت أصل المستند (بانتظار تصنيفه ومراجعته) من المرجع {source}. /saber/{case["id"]} — لم تُصدر أو تُقدم شهادة؛ أكمل المنتجات والمستندات من صفحة الملف ثم راجع الاعتماد.'
