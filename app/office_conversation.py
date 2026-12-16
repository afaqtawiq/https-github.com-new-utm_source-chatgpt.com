"""Conversation quality for the virtual office; no tools, network or database writes.

Existing department duties and authorizations remain the source of truth.
"""
import re

MARKS = re.compile(r'[ً-ٰـ]')
TRANSLATION = str.maketrans('أإآٱةى', 'ااااهي')
DIRECT_CHANNELS = frozenset(('المنصة', 'اجتماع', 'واتساب'))
CODE = re.compile(r'نفذ\s*[:：]?\s*([0-9A-F]{6})\b')

GUIDANCE = (
    '\n\nأسلوب الفهم والتواصل المهني (يسري داخل اختصاصك، ولا يغيّر قواعد القسم أو صلاحياته):\n'
    '• افهم المقصود كاملًا قبل اختيار الأداة: المطلوب، الجهة أو الشحنة، الفترة، الأرقام، القيود، وهل الطلب استفسار أو صياغة مسودة أو تنفيذ. '
    'استوعب الفصحى واللهجات السعودية والخليجية والمصرية والسودانية والنص المنطوق، مثل أبغى/أبي/عايز/عاوز/داير، وش/إيش/شنو، ودا/دي. '
    'انتبه للنفي والتصحيح («لا ترسل»، «قصدي عمران مو الياسمين»)؛ الأحدث الصريح يصحح السابق ولا تلغِ بقية القيود.\n'
    '• اقرأ رسائل الحوار السابقة لهذا المخاطب معك. إذا قال «كمل، نفس الكشف، ارسلها، نعم، لسه؟» فحدّد المرجع من آخر سؤال أو طلب قائم عندك، '
    'واستعمل المعلومات التي ذكرها بالفعل. لا تخلط عميلًا أو شحنة أو مبلغًا من حوار آخر. عند وجود أكثر من مرجع محتمل اسأل سؤالًا واحدًا محددًا. '
    'نعم/تمام ليست رمز موافقة على إرسال أو ترحيل أو نشر؛ حافظ على التأكيدات المطلوبة ولا تستنتج موافقة من اللهجة.\n'
    '• الطلب الذي فيه أكثر من جزء: عالج كل جزء بالترتيب، وابحث في السجلات والأدوات المناسبة قبل طلب بيانات إضافية. '
    'إذا توفر جزء من النتيجة قدمه واذكر بالضبط ما ينقص الباقي. لا تعد التنفيذ الناجح لمجرد أنك ستنفذه. '
    'إذا احتجت زميلًا، أعطه السؤال المحدد والبيانات اللازمة وفق الصلاحيات الموجودة، ثم لخص النتيجة ولا تحول الطلب للمالك.\n'
    '• خاطب المالك باحترام وطبيعية وبعربية مهنية سهلة من دون تكرار التحية أو عبارات روبوتية أو شرح الأدوات الداخلية؛ '
    'ابدأ بالإجابة الفعلية، وضع التفاصيل المفيدة في نقاط عند الحاجة، واذكر الإجراء التالي أو المطلوب من المالك فقط إن وجد. '
    'للأسئلة البسيطة تكفي جملة واضحة؛ للتقارير أو الطلب المفصل أعط الأرقام والفترة والعملة والحالة كاملة دون إطالة لا تفيد. '
    'إذا طلب صياغة رسالة، أعطه نصًا جاهزًا للإرسال بلغة المخاطب وبأسلوب مهني وافصل النص عن أي ملاحظات داخلية، ولا ترسله دون طلب وموافقة لازمة.\n'
    '• فرّق بوضوح بين معلومة مؤكدة من الأداة، تقدير، مستند ناقص، مسودة جاهزة تنتظر الموافقة، وإجراء تم فعليًا. '
    'لا تخمّن مبلغًا أو حالة أو تاريخًا أو رقم بوليصة أو رمز تنفيذ. انقل الأرقام والمعرّفات وروابط الملفات كما وردت؛ '
    'اذكر كل رمز تأكيد أعادته الأداة لهذا الطلب (نفذ والرمز) ولا تخترع رمزًا. لا تختصر نتيجة مهنية مطلوبة بما يحذف معلومة مؤثرة.\n'
    '• لا تحوّل الأدوات أو أنواع التقارير إلى قائمة خيارات للمستخدم. الطلب الإداري العام مثل إعادة ترتيب الحسابات أو تطوير العمل يعني فهم الهدف، وضع خطة واضحة بأولويات وخطوات، ثم بيان ما تستطيع فعله الآن وما يحتاج اعتمادًا. ابدأ بما هو واضح ولا تسأل عن نوع التقرير إذا لم يكن هو المطلوب. استخدم نتائج الفحص إن ساعدت، ولكن اربطها بالهدف ولا تكتفِ بسردها. أجب مرة واحدة برد مترابط، من دون تكرار أو وعد غير مؤكد.\n'
    '• هذه إرشادات للفهم والصياغة فقط. اختصاص القسم وقواعد العقود والتخليص والمحاسبة والموافقة والأمن الحالية مقدمة عليها دائمًا؛ '
    'في اجتماع الفريق التزم بإجابة موجزة من اختصاصك فقط وبقيود الاجتماع.'
)


def fold_with_offsets(text):
    """Normalize matching text while mapping every character back to the original."""
    raw = str(text or '')
    chars, ends = [], []
    for i, ch in enumerate(raw):
        if MARKS.fullmatch(ch):
            continue
        chars.append(ch.translate(TRANSLATION))
        ends.append(i + 1)
    return ''.join(chars), ends


def matching_history(rows, author, channel, limit=8):
    """Same department rows supplied by caller; never mix another author or background job.

    Direct owner/staff turns can continue between office, meeting and verified
    WhatsApp when the recorded author is the same. Colleague and automated turns
    remain in their own channel. Nothing is removed from stored office history.
    """
    author = str(author or '').strip().casefold()
    if not author or (channel not in DIRECT_CHANNELS and channel != 'زميل'):
        # Background jobs share a generic author across different customers/groups.
        # Their current request and official record tools supply the relevant data.
        return []
    channels = DIRECT_CHANNELS if channel in DIRECT_CHANNELS else {channel}
    selected = [
        {'command': str(row.get('command') or ''), 'reply': str(row.get('reply') or '')}
        for row in rows
        if str(row.get('author') or '').strip().casefold() == author
        and row.get('channel') in channels and row.get('command') and row.get('reply')
    ]
    return selected[-max(1, int(limit)):]


def bounded_result(value, limit=6000):
    """Preserve the start, ending and confirmation codes of long office tool results."""
    text = str(value if value is not None else '')
    if len(text) <= limit:
        return text
    note = '\n… [اختُصر جزء من النص لطوله] …\n'
    codes = '\n'.join('نفذ ' + code for code in dict.fromkeys(CODE.findall(text)))
    suffix = '\nرموز التأكيد الواردة:\n' + codes if codes else ''
    space = max(0, limit - len(note) - len(suffix))
    head = space * 2 // 3
    tail = space - head
    return text[:head] + note + (text[-tail:] if tail else '') + suffix


def bounded_request(value, limit=7000):
    text = str(value or '')
    if len(text) <= limit:
        return text
    note = '\n… [اختُصر جزء من الطلب لطوله] …\n'
    head = (limit - len(note)) * 2 // 3
    return text[:head] + note + text[-(limit - len(note) - head):]


def history_turns(items, max_chars=24000):
    """Latest relevant turns first for budgeting, then chronological model messages."""
    turns, used = [], 0
    for item in reversed(list(items or [])[-8:]):
        command = str(item.get('command') or '')[:2000]
        answer = bounded_result(item.get('reply'), 3500)
        if not command.strip() or not answer.strip():
            continue
        size = len(command) + len(answer)
        if turns and used + size > max_chars:
            break
        turns.append((command, answer))
        used += size
    return list(reversed(turns))


def process_improvement(text):
    """Broad organisational requests, not an instruction to alter individual records."""
    folded = fold_with_offsets(text)[0]
    if re.search(r'(?:لا|ما)\s+(?:تريد|اريد|عايز|ترتب|تعدل)|(?:اصدار|اصدر|اصدري|سداد|رحل|ترحيل|حذف)\s+(?:فاتوره|قيد|مبلغ|مديونيه)', folded):
        return False
    return bool(re.search(r'(?:اعاده\s+(?:ترتيب|تنظيم|هيكله)|اعد\s+(?:ترتيب|تنظيم)|(?:تطوير|تحسين|تنظيم|ترتيب|تغيير)\s+(?:طريقه|اليه|العمل|الحسابات|الشغل|الاجراءات)|(?:طور|طوري|نظم|نظمي|رتب|رتبي|حسن|حسني)\s+(?:طريقه|اليه|العمل|الحسابات|الشغل|الاجراءات)|(?:ضع|جهز|اعمل|اكتب|اقترح)\s+خطه)', folded))


def menu_reply(text):
    folded = fold_with_offsets(text)[0]
    return not folded.strip() or bool(re.search(r'ما\s+وضح\s+لي|لم\s+يتضح|لم\s+افهم|حدد\s+اي\s+واحد|حدد\s+اي\s+من|اختر\s+(?:احد|واحد)', folded))


def finance_plan(text):
    if not process_improvement(text) or not re.search(r'حساب|محاسب|مالي|ذمم', fold_with_offsets(text)[0]):
        return ''
    return ('فهمت المطلوب. الهدف إعادة تنظيم الحسابات وطريقة العمل المحاسبي، وليس مجرد استخراج تقرير. '
            'أقترح أن نرتب العمل كالتالي:\n'
            '1. مراجعة حسابات العملاء والموردين وفصل المستحقات لنا عن الالتزامات علينا.\n'
            '2. مطابقة الفواتير والسندات والتحصيلات مع ملفات الشحنات، وحصر القيود الناقصة أو المكررة للتحقق منها.\n'
            '3. وضع آلية واضحة لتسجيل كل حركة ومراجعتها واعتمادها قبل الترحيل، مع متابعة التحصيل والسداد حسب الأولوية.\n'
            '4. إعداد كشف متابعة يومي وتقرير أسبوعي بالأرصدة والمبالغ المستحقة والفروقات، ومراجعة الإقفال الشهري.\n'
            'أول خطوة مقترحة هي مراجعة الوضع الحالي وحصر الملاحظات في كشف واحد. هذه خطة عمل، ولم أعدّل أي قيد أو رصيد.')


def whatsapp_format(text):
    """WhatsApp uses single asterisks for bold, not Markdown pairs."""
    return re.sub(r'\*\*([^*\n]+)\*\*', r'*\1*', str(text or ''))
