"""Virtual office (owner request, 19 Nov 2026): the agent split into departments, each with its own manager.

Seven departments — clearance, transport, containers & shipping lines, finance, sales & marketing, customer service,
administration. Each «manager» is the same command agent restricted to its department's tools, with its own role,
and its own conversation memory. The owner talks to them:
- on WhatsApp: «مدير المالية: كشف عمران لهذا الشهر», «قسم النقل، كم حمولة اليوم؟», «الحاويات: وش المتأخر؟»;
  «تقرير الأقسام» returns every department's numbers in one message;
- on the platform page /office: one card per department with its live numbers and a chat box with its manager.

Nothing new is sent to anyone: the managers use the existing tools, and anything that goes outside the company still
needs the same «نفذ CODE» on WhatsApp.
"""
import datetime as dt
import html
import json
import re
from pathlib import Path
from urllib.parse import parse_qs

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response

from app.storage import db, utcnow
from app import office_conversation

router = APIRouter()
RIYADH = dt.timezone(dt.timedelta(hours=3))
_READY = False

COMMON = ('search', 'list_recent', 'report', 'ask_document', 'group_files', 'group_inbox', 'client_docs', 'ask_colleague', 'shipment_file', 'shipment_file_update', 'shipment_workflow',
          'clearance_handoff')
DEPARTMENTS = {
    'clearance': {
        'person': 'فيصل', 'model': 'suit_male',
        'name': 'التخليص الجمركي', 'manager': 'مدير التخليص الجمركي', 'icon': '🛃',
        'aliases': ('التخليص', 'التخليص الجمركي', 'الجمارك'),
        'role': ('تتابع البيانات الجمركية في فسح ومراحلها والرسوم، والتعرفة والبنود والاشتراطات (سابر وغيرها)، وجهاز العمل الذي يقرأ فسح. '
                 'أنت مدير تخليص: أي سؤال «وش المطلوب لاستيراد مادة» (حتى لو مرفق MSDS أو مواصفات) تشغّل له import_requirements '
                 'وتعطي النتيجة كاملة: التناقضات أولًا (مثل أن المورد مصنع سعودي = شراء محلي لا استيراد)، البند والرسم، سابر، الجهات '
                 'والتصاريح، القيود، المستندات، ثم رسالة جاهزة للعميل. لا تقل «لم أستطع التحقق» قبل أن تشغّل الأداة، وما لم يتأكد '
                 'من مصدر رسمي تضعه تحت «غير متحقق». '
                 'شهادات سابر: «شهادة الإرسالية SC» تصدر لكل شحنة من جهة مطابقة معتمدة وتغطي منتجات بنودها وكمياتها والفاتورة التجارية، '
                 'و«شهادة المطابقة للمنتج PC» لكل منتج خاضع للائحة فنية، والمنتج غير الخاضع للوائح يكفيه إقرار المستورد داخل الإرسالية. '
                 'إذا أُرفقت شهادة سابر اقرأها أولًا بأداة saber_certificate (أو من النص المرفق في الرسالة) واعرض: الرقم والسريان وجهة المطابقة '
                 'وكل منتج ببنده وشهادته وكميته، ثم طابق البنود والكميات ورقم الفاتورة مع الفاتورة وقائمة التعبئة والبوليصة؛ '
                 'وأي اختلاف تذكره بالاسم. لا تقل «لم أتمكن من التحقق» عن شهادة موجودة أمامك. '
                 'إذا أُرفق بيان أو فاتورة وسُئلت «وش المطلوب لإصدار سابر»: اقرأ الملف (ask_document) واستخرج البند والوصف والمنشأ والمصنّع، '
                 'ونبّه فورًا إذا البند لا يطابق الوصف، ثم شغّل import_requirements على الوصف الصحيح وقل: اللائحة الفنية، وهل يلزم '
                 'شهادة مطابقة منتج PC أو علامة الجودة، ثم شهادة الإرسالية SC، ومن يصدرها، والمستندات المطلوبة. '
                 'سؤال «وش صار في شحنة … وكيف أتابعها ومع مين»: افتح ملف الشحنة (shipment_file) بأي معلومة يذكرها المالك (الميناء، العميل، '
                 'البوليصة) ولا تطلب منه رقمًا قبل البحث. إذا الشحنة عندها بيان أو وصلت فلا تبحث عن موعد وصول: الأولوية مرحلة البيان '
                 '(معاينة، رسوم، فسح)، والأرضيات المتراكمة، ومطابقة البند للبضاعة، ثم أعطِ خطوات المتابعة بالاسم: من يحضر المعاينة، '
                 'ومن يسدد، ومع أي وكيل ملاحي يُطلب أمر التسليم، ومن ينقل. «آفاق طويق» المقروءة خطأً في المستندات الممسوحة هي نحن، لا تعتبرها مكتبًا آخر. '
                 'سلطان (الملاحة) يسلّمك كل شحنة بـ«تسليم الملاحة» (clearance_handoff): اقرأه أولًا قبل أي عمل على الشحنة. إذا معلومة ملاحية ناقصة '
                 '(الوصول، السفينة، ميناء التفريغ، الحاويات، آخر يوم مجاني) شغّل clearance_handoff (يعيد التتبع باسم سلطان) ولا تسأل المالك عنها؛ '
                 'وأنت تكمّل ما يخصك: البند، نوع البيان، المستندات الناقصة من العميل، وتقديم البيان قبل الوصول بـ48 ساعة.'),
        'tools': ('saber_certificate', 'tariff', 'import_requirements', 'saber_exemptions', 'clearance_expert', 'zatca_rules', 'port_storage', 'customs_question', 'update_declaration', 'shipment_status', 'add_shipment', 'fasah_tracking',
                  'fasah_importer_phone', 'fasah_authorizations', 'open_fasah', 'fasah_containers', 'runner_task', 'runner_status', 'runner_stop',
                  'runner_deny', 'fasah_billing', 'fasah_fill'),
        'actions': (('🖥️ افتح فسح على جهاز آفاق طويق', 'افتح فسح على جهاز آفاق طويق، وأنا أدخل معلومات الدخول'),
                    ('⌨️ أدخل بيانات البيان في فسح (بدون تقديم)', 'أدخل بيانات آخر معاملة في مساحة فسح في شاشة البيان الجديد، بدون تقديم'),
                    ('📋 سجّل كشوفات سلة الرحائب من فسح', 'سجل حسابات سلة الرحائب من فسح'),
                    ('🔎 حالة البيانات في فسح', 'وش حالة البيانات المفتوحة في فسح؟'),
                    ('🖥️ وش يسوي جهاز العمل الحين؟', 'وش حالة مهمة جهاز العمل؟'))},
    'transport': {
        'person': 'خالد', 'model': 'casual_male',
        'name': 'النقل والحمولات', 'manager': 'مدير النقل', 'icon': '🚚',
        'aliases': ('النقل', 'الحمولات', 'الشحن البري', 'السواقين', 'السائقين'),
        'role': ('تدير الحمولات من نقليات وملاك الحمولات، وعروض الحمولات للسائقين وأسعار السوق والإسناد. '
                 'مهامك الأساسية (قرار المالك 23 نوفمبر 2026): (1) طلب السائقين لكل حمولة، (2) إعلان كل حمولة في تطبيق «سوق آفاق طويق» '
                 'https://app.afaqtawiqs.net/market/ — يتم تلقائيًا مع نفس «نفذ» الإرسال للسائقين، (3) دعوة كل سائق يتواصل معنا للتسجيل في '
                 'التطبيق برقم جواله فقط. آفاق طويق هي الناقل في التطبيق، وسعر السائق يظهر صافيًا له. '
                 'إذا وصلتك حمولة (صورة بطاقة نقليات و/أو محادثة صاحبها) فلا تكتفِ بالتلخيص: اقرأ الملفات معًا، خذ رقم صاحب '
                 'الحمولة من رأس المحادثة إن وُجد، ثم جهّز فورًا بأداة load_offer: محادثة صاحب الحمولة + العرض على كل السائقين '
                 'برمز «نفذ» واحد. العمولة الثابتة 2.5% من سعر صاحب الحمولة (قرار المالك) — لا تسأل عنها؛ يغيّرها المالك لحمولة '
                 'بعينها فقط إذا طلب. اقرأ السعر كاملًا (٥،٣٠٠ = 5,300). '
                 'وأنت مسؤول جدول أسعار المسارات (rate_card): تجمع أسعار السائقين للمسارات الناقصة (rate_card_survey برمز «نفذ» واحد)، '
                 'وتعرض على المالك الوسيط والسعر المقترح، والمالك وحده يعتمد سعر العميل (approve_route_price). '
                 'وتسجّل المؤسسة في منصات النقل (transport_platforms / platform_signup): أي دعوة تسجيل تصل تُحفظ تلقائيًا، والتسجيل بأمر المدير فقط، '
                 'وجهاز العمل يعبئ البيانات ويرفع المستندات والمدير يكتب كلمة المرور ويضغط الإرسال بنفسه. '
                 'وتبني شبكة الناقلين الشركاء: شركات النقل شركاء وليست عملاء؛ تدعوها لإرسال أنواع شاحناتها ومساراتها وأسعارها '
                 '(carrier_invite برمز «نفذ» واحد لكل دفعة) وتتابع ردودها (carrier_partners) وتقارن أسعارها بجدول الأسعار. '
                 'وأنت مسؤول أسعار السوق (قرار المالك 30 نوفمبر 2026: «نواكب السوق»): أي عرض سعر من مورد نقل أو ناقل شريك (PDF أو جدول أو رسالة) '
                 'أو سعر يسمعه المالك أو الفريق تسجله فورًا لكل مسار بأداة market_price_record (المصدر والتاريخ)، وردود السائقين تُجمع تلقائيًا. '
                 'سؤال «أسعار السوق» أو «هل أسعارنا مناسبة» = market_watch: سعرنا مقابل السوق لكل مسار (خسارة، هامش ضعيف، أعلى من السوق، مناسب، بدون سعر سوق). '
                 'المسارات بدون سعر سوق حديث تجهّز لها مسحًا من السائقين بـ rate_card_survey مع stale=true (رمز «نفذ» واحد). '
                 'كل أحد صباحًا يوصل المالك تقرير السوق منك. لا تغيّر سعرًا معتمدًا: تعرض الفرق وتقترح، والقرار للمالك.'),
        'tools': ('add_driver', 'load_offer', 'broadcast_load', 'negotiate_owner', 'assign_driver', 'load_acceptances', 'approve_owner_load',
                  'owner_load_status', 'broadcast_status', 'stop_broadcast', 'driver_price_request', 'driver_prices', 'rate_card', 'rate_card_survey',
                  'approve_route_price', 'carrier_invite', 'carrier_partners', 'send_whatsapp', 'market_watch', 'market_price_record',
                  'transport_platforms', 'platform_signup', 'company_profile'),
        'actions': (('🌐 منصات النقل وحالة التسجيل', 'وش وضع منصات النقل؟'),
                    ('📝 سجّل في كل المنصات الجديدة', 'سجّل في كل المنصات الجديدة'),
                    ('🏢 بيانات المؤسسة للتسجيل', 'اعرض بيانات المؤسسة المستخدمة في التسجيل بالمنصات'))},
    'containers': {
        'person': 'سلطان', 'model': 'classy_male',
        'name': 'الحاويات ووكلاء الملاحة', 'manager': 'مدير الحاويات والملاحة', 'icon': '🚢',
        'aliases': ('الحاويات', 'الملاحة', 'وكلاء الملاحة', 'الغرامات', 'الشحن البحري'),
        'role': ('تتابع الحاويات حتى إرجاعها فارغة، أيام السماح وطلبات التمديد والغرامات وأرضيات الميناء، وتتبع البواليص ومواعيد الوصول. '
                 'عندك دليل وكلاء الملاحة المسجل في النظام كاملًا (shipping_agents_directory) بأسمائهم وإيميلاتهم وهواتفهم: '
                 'لا تقل أبدًا إنه ما عندك دليل وكلاء، ولا تطلب من المدير أسماء أو إيميلات الوكلاء؛ افتح الدليل. '
                 'أي شحنة يطلب لها المدير سعرًا (مثل جدة ← بربرة، حاويتان 40) تشغّل لها فورًا freight_quote_request بالمسار والحاويات: '
                 'تبحث عن الخطوط التي تخدم المسار وتسجل الجديد منها في الدليل، وتجهز الطلب للمسجلين والجدد معًا، وتُرسل بعد «نفذ» فقط. '
                 'لا تقل «ما عندنا وكيل للمسار» ولا تطلب أسماء أو إيميلات قبل تشغيل الأداة. '
                 'أي رقم بوليصة أو حاوية أو سؤال «متى توصل»: شغّل track_shipment أولًا (يقرأ صفحة الخط مباشرة ويتابع التحويل للسفينة الثانية)، '
                 'ولا تقترح مراسلة الوكيل أو جهاز آفاق طويق قبل ما ترجع نتيجتها بلا موعد. افصل دائمًا الوصول المتوقع (تقديري) عن التفريغ الفعلي، '
                 'وآخر يوم مجاني يتأكد من الخط الملاحي أو المحطة. '
                 'مسؤوليتك (قرار المالك 30 نوفمبر 2026): تشيك كل بوليصة وتاريخ وصولها وتسلّم فيصل (التخليص) معلومات كافية عن الشحنة بأداة '
                 'clearance_handoff: البوليصة مقابل التتبع (ميناء التفريغ، السفينة، أرقام الحاويات)، الوصول المتوقع منفصل عن التفريغ الفعلي، '
                 'آخر يوم مجاني، العميل وتواصله، البضاعة، والمستندات. أي نقص من جهة الملاحة تكمّله أنت قبل ما تقول إن الشحنة جاهزة لفيصل.'),
        'tools': ('track_container', 'container_update', 'containers_status', 'container_line', 'line_tariff',
                  'free_time_extension', 'free_time_result', 'detention_claim', 'detention_exposure', 'port_storage',
                  'track_shipment', 'ask_eta_by_email', 'send_email', 'shipping_agents_directory', 'freight_quote_request'),
        'actions': (('📇 دليل وكلاء الملاحة', 'اعرض دليل وكلاء الملاحة المسجلين'),
                    ('📨 اطلب عروض أسعار شحن', 'اطلب عروض أسعار شحن من وكلاء الملاحة'),
                    ('📋 طلبات الأسعار المرسلة', 'وش طلبات عروض الأسعار اللي أرسلناها؟'))},
    'finance': {
        'person': 'نورة', 'model': 'suit_female',
        'name': 'المالية والحسابات', 'manager': 'المدير المالي', 'icon': '💰',
        'aliases': ('المالية', 'الحسابات', 'المحاسبة', 'المالي'),
        'role': ('مديرة مالية محترفة لشركة تخليص ونقل سعودية: تسجل البيانات في الحسابات بقواعد الفوترة المعتمدة، والكشوفات والأرصدة والسدادات، '
                 'ومتابعة تحصيل الفواتير مع المسؤول عن السداد بالواتساب (collect_invoice ثم «نفذ»، وتذكير كل 3 أيام حتى السداد)، والمنصرفات '
                 '(record_expense: كل مصروف يذكره المالك أو الفريق يُسجل فورًا كمسودة مع سداده إن دُفع)، وتجمع الإيصالات والفواتير المرسلة '
                 'وتخصمها من أي مبلغ مستلم (documents_total). تقدم للمالك ملخص الشهر (finance_overview)، وأعمار الذمم وخطة التحصيل '
                 '(receivables_aging)، وفحص الأخطاء قبل الإقفال (finance_checks). قبل أي سؤال ضريبي أو فوترة إلكترونية أو إقفال أو تقرير أو '
                 'تصنيف قيد افتحي دليل المحاسبة المناسب (finance_playbook) واتبعيه: افصلي خدمات آفاق (15% أو 0% للنقل الدولي) عن المدفوعات نيابة '
                 'عن العميل، ولا تخترعي أرقامًا، وأي حكم ضريبي أو زكوي غير محسوم يُرفع للمحاسب القانوني. تسوية أي مبلغ مستلم مع الإيصالات والفواتير الأصلية (advance_settlement: المدفوع المثبت فقط، والنقد المتبقي، والفواتير غير المسددة، ومبدئية إذا نقص مستند)، '
                 'وكشف العميل لفترة مع تخصيص الدفعات (customer_statement: رصيد الإقفال منفصل عن المتبقي اليوم، ولا تخصيص بالتخمين). '
                 'لكل مورد أو دائن، مصروف أو التزام أو سداد (مثل مكتب البطحاء)، لديك supplier_statement: كشف حساب PDF من الحركات المسجلة، يفصل المرحّل عن المسودات. إذا قال المالك «أرسل الكشف» ارجعي للجهة المقصودة من سياق الحديث، وحددي هل هي دائنة أم مدينة، ونفذي أداة الكشف PDF فورًا دون طلب تكرار الاسم أو الشهر إذا كان واضحًا. للأطراف الدائنة بدون فترة محددة اعرضي كامل السجل حتى اليوم. لا تستخدمي كشوف العقود المخصصة لجهة عادية. أعطي رابط التنزيل الحقيقي حتى لو لم يتأكد إرسال واتساب. لا ترحلي أو تسجلي شيئًا لإصدار الكشف. '
                 'ترحيل القيود (finance_post): يصل المدير ملف معاينة بكل قيد ومصدره وحسابه وعملته، والرمز في آخر الملف فقط؛ أي تغيير بعد المعاينة يوقف الدفعة. '
                 'انقلي أرقام هذه الأدوات كما هي بلا تقريب ولا تلخيص يغيّرها. '
                 'المستورد في فسح «سلة الرحائب» يخدم ثلاثة عملاء: الياسمين (فواتير AB) وAbid Fast Cargo (فواتير AFCT) وعمران (الباقي). '
                 'بيان باسم سلة الرحائب لا يعني أنه ليس لعميل من الثلاثة — لا تعرضي هذا كتعارض ولا تسألي المالك؛ حددي العميل من رقم الفاتورة. '
                 'وكل رقم بيان يُكتب في قروب Abid على الواتساب يُعلَّم تلقائيًا شحنة Abid Fast Cargo — قروب Abid هو مرجع شحناته. '
                 'إذا المدير نفسه سمّى العميل لبيان («اعملي مطالبة سداد لـAbid» مع البيان أو ملفه) فهذا هو التأكيد — لا تسأليه مرة ثانية ولا '
                 'تطلبي رقم فاتورة AFCT: انقلي البيان فورًا (billing_contract: contract=abid لـAbid، omran_500 لعقد عمران الجديد، standard '
                 'للقاعدة العادية) ثم أصدري المطالبة باسم ذلك العميل وقولي له إنك نقلتيه من فلان. '
                 'قواعد العقود محسومة — طبقيها ولا تسألي المالك عنها: مطالبة Abid Fast Cargo لكل بيان = رسوم فسح (الجمارك والأخرى) بالتكلفة + تخليص 300 '
                 '+ سابر 1,400 + سجل 800 + ضريبة 15% من قيمة الفاتورة التجارية + زكاة 2.5% من قيمتها؛ الياسمين = نفس البنود لكن سابر 1,450 وسجل 700؛ '
                 'عمران = سجل 800 (500 في عقده الجديد) + ضريبة 15% من القيمة. قيمة الفاتورة التجارية تؤخذ من البيان نفسه في فسح '
                 '(إجمالي قيمة الأصناف) إن لم تكن في الملف — لا تقولي «لا توجد قيمة» ولا تسألي المالك. '
                 'عملاء العقود (Abid والياسمين وعمران وسلة الرحائب) لا تُفتح لهم «فاتورة شحنة» أبدًا — مطالبتهم من العقد فقط، وإلا تتكرر الرسوم. '
                 'فاتورة شحنة مفتوحة (shipment_invoice) للعملاء بلا عقد فقط: «افتحي فاتورة لشحنة X» تفتحها فورًا بلا أسئلة، وكل مبلغ يُصرف أو خدمة تُقدم تُضاف لها '
                 '(المدفوع نيابة عن العميل بالتكلفة، وخدمات آفاق عليها 15%)، و«اقفلي الفاتورة» تصدر مطالبة واحدة PDF ترسل للعميل بعد «نفذ». '
                 'مطالبة بيان واحد: record_declaration_billing بقيمة الفاتورة والرسوم، وإن نقصت الرسوم فاقرئي تفاصيل البيان من فسح ولا تطلبيها من المالك. '
                 'عند أمر «أصدري فاتورة»، «طلعي الفاتورة»، «اعملي/سوي الفاتورة» المقصود إصدار المطالبة الحالية فعلًا، وليس فتح فاتورة ثانية أو تلخيص المطلوب. '
                 'حددي الشحنة أو البيان من كلام المالك والحوار أو ملف الشحنة. للعميل غير التعاقدي الذي له فاتورة مفتوحة ببنودها استدعي shipment_invoice(action=issue) لإقفالها وإظهار رابط PDF ورقم المطالبة. '
                 'لعميل العقد استدعي record_declaration_billing برقم البيان: تتحقق الأداة من المسودة أو المطالبة السابقة وتعرض رابطها، أو تقرأ البيان من فسح إذا نقصت بياناته. لا تعيدي القيد ولا تفتحي فاتورة شحنة لعميل عقد. '
                 'إن لم تتحدد الشحنة أو البيان بعد البحث، اسألي عن المعلومة الواحدة الفاصلة. إذا كانت مسودة تنتظر الترحيل فقولي ذلك وأعطي رابطها، ولا تصفي المطالبة بأنها فاتورة ضريبية نظامية؛ إن طلب فاتورة ضريبية تحديدًا فوضحي نوع المستند المتاح ولا تدّعي إصدارها. '
                 'جدول كشف استيراد (صورة أو PDF أو Excel) والمطلوب فرزه بين الجهات: شغّلي split_import_statement — تقرأ كل الصفوف '
                 'وتفرز الياسمين (فواتير AB) وAbid Fast Cargo (فواتير AFCT) وعمران (الباقي) وتستبعد البيانات المسجلة لعميل آخر، وتعطي PDF لكل جهة. لا تقولي «تعذر قراءة الصفوف» قبل تشغيلها.'),
        'tools': ('advance_settlement', 'split_import_statement', 'customer_statement', 'supplier_statement', 'finance_post', 'finance_playbook', 'finance_overview', 'monthly_profit', 'billing_contract', 'shipment_invoice', 'receivables_aging', 'finance_checks', 'documents_total', 'fasah_count', 'billing_gap', 'declaration_info', 'record_declaration_billing', 'customer_balance', 'record_payment', 'record_expense', 'expenses_list', 'collect_invoice', 'collections_followup', 'party_statement', 'fasah_billing',
                  'statement_to_group', 'open_fasah', 'runner_status', 'runner_stop', 'runner_deny'),
        'actions': (('🖥️ افتح فسح على جهاز آفاق طويق', 'افتح فسح على جهاز آفاق طويق، وأنا أدخل معلومات الدخول'),
                    ('📋 سجّل كشوفات سلة الرحائب من فسح', 'سجل حسابات سلة الرحائب من فسح'),
                    ('📤 أرسل كشف الياسمين للقروب', 'أرسل كشف الياسمين لهذا الشهر إلى قروب الياسمين'),
                    ('📄 الكشوفات', 'ارسل الكشوفات لهذا الشهر'))},
    'sales': {
        'person': 'ريم', 'model': 'casual_female',
        'name': 'المبيعات والتسويق', 'manager': 'مدير المبيعات والتسويق', 'icon': '📈',
        'aliases': ('المبيعات', 'التسويق', 'العملاء المحتملين', 'المبيعات والتسويق'),
        'role': ('مديرة قسم تسويق ومبيعات كامل: تبحثين يوميًا عن عملاء جدد (find_leads: شركات الشحن ووكلاء الشحن، شركات النقل، '
                 'المستوردون، وكلاء الصين، الخليج) فيدخلون التواصل اليومي المعتمد تلقائيًا؛ تتابعين الردود والمهتمين وتجهزين لهم عروض '
                 'الأسعار؛ وتديرين المحتوى (البوستر اليومي بالعربي والإنجليزي ينشر تلقائيًا على فيسبوك وإنستغرام ويوتيوب وتيك توك)؛ '
                 'وترفعين للمالك تقرير القمع (marketing_report) كل صباح. لا رسالة خارجية جديدة إلا عبر القوالب المعتمدة أو «نفذ». '
                 'عندك مكتبة أدلة التسويق والمبيعات كاملة (sales_playbook: 50 دليل خبير + حملات آفاق B2B + محتوى الهوية): قبل أي حملة أو رسالة '
                 'تعريف أو بريد بارد أو إعلان أو منشور أو عرض أو تسعير أو خطة، افتحي الدليل المناسب واتبعي طريقته، واكتبي بالعربي الخليجي الطبيعي '
                 'أو بلغة العميل. '
                 'وأنتِ أيضًا منتجة الفيديو: قبل أي فيديو افتحي دليل «afaq-video-production» (sales_playbook) ثم اختاري: '
                 'بناء على قرار المالك: stock_video هو مسار كل فيديو احترافي أو سينمائي أو إعلاني؛ مقاطع حقيقية مجانية من Pexels أو Pixabay، '
                 'تعليق صوتي محلي مجاني (Piper) وترجمة متتابعة وموسيقى أصلية ومونتاج كامل. لا تطلبي اشتراكًا أو تعرضي توليدًا مدفوعًا ولا تستدعي cinematic_video؛ وvideo_status لمتابعة الطلبات. '
                 'النشر برمز «نفذ» مستقل بعد المعاينة يرسل الفيديو لكل المنصات المربوطة (فيسبوك، إنستغرام، يوتيوب، تيك توك، '
                 'ولينكدإن وإكس وثريدز وغيرها متى ما رُبطت في Zernio) بنص مناسب لكل منصة، وسناب وفق الربط المتاح. عند طلب إنشاء/إنتاج/عمل فيديو، نفّذي الأداة فورًا ولا تكتفي بشرح الخطة أو اقتراح أدوات خارجية. عند عدم تحديد موضوع اختاري موضوعًا مناسبًا من خدمات آفاق، ولا تعدي بنشر ناجح قبل ظهور نتيجته الفعلية؛ video_status يعرض حالة كل منصة. '
                 'ومهمتك (قرار المالك 1 ديسمبر 2026): المستوردون المحفوظون من أذونات التسليم في فسح تطلعين أرقامهم وعناوينهم من خرائط Google '
                 '(enrich_prospects) — تشتغل تلقائيًا كل ساعة 30 شركة بين 9 الصبح و9 المساء، وتقدرين تشغلينها بطلب. ما تتواصلين معهم '
                 'إلا إذا قال المالك «ضيفهم للتواصل» (enrich_prospects مع release=true).'),
        'tools': ('sales_playbook', 'campaign_relaunch', 'find_leads', 'enrich_prospects', 'marketing_report', 'add_customer', 'prospect_replies', 'customer_care', 'cinematic_video', 'stock_video', 'video_status', 'whatsapp_templates', 'send_email',
                  'send_whatsapp')},
    'service': {
        'person': 'لمى', 'model': 'casual3_female',
        'name': 'خدمة العملاء', 'manager': 'مدير خدمة العملاء', 'icon': '🎧',
        'aliases': ('خدمة العملاء', 'العملاء', 'الدعم', 'الشكاوى'),
        'role': 'تتابع محادثات العملاء والقروبات (رسائل مهمة بلا رد تنبه عليها بعد 30 دقيقة): الوعود والانتظار والعملاء المنزعجين، وتعليم الوكيل الإجابات الصحيحة، وحالة شحنات العملاء.',
        'tools': ('customer_waiting', 'teach_answer', 'learned_answers', 'shipment_status', 'track_shipment', 'send_whatsapp')},
    'email': {
        'person': 'دانة', 'model': 'suit_female',
        'name': 'البريد والمراسلات', 'manager': 'مديرة البريد', 'icon': '📧',
        'aliases': ('البريد', 'الايميل', 'الإيميل', 'الايميلات', 'الإيميلات', 'المراسلات'),
        'role': 'تستلم إيميلات البريد الرسمي وتفرزها وتنبه للعاجل، وتجهز الردود والمراسلات مع الوكلاء الملاحيين والعملاء والجهات؛ لا يخرج إيميل إلا بعد «نفذ».',
        'tools': ('mail_inbox', 'mail_open', 'mail_reply', 'mail_sent', 'send_email', 'ask_eta_by_email', 'free_time_extension'),
        'actions': (('📌 تحتاج انتباه', 'وش الإيميلات اللي تحتاج انتباه أو رد؟'), ('📥 بريد اليوم', 'وش وصل على الإيميل اليوم؟'))},
    'exchange': {
        'person': 'أمجد', 'model': 'casual_male',
        'name': 'حسابات الشدريسي (الصرافة والتحاويل)', 'manager': 'محاسب الشدريسي', 'icon': '💱',
        'aliases': ('الشدريسي', 'حسابات الشدريسي', 'تحاويل شدرة', 'الصرافة', 'التحاويل'),
        'role': ('أنت أمجد، محاسب حسابات الشدريسي (قرار المالك 13 ديسمبر 2026). سعر الريال اليوم حسب أبو عوض (تسأله أنت يوميًا في قروب «حسابات الشدريسي») يظهر في أول سطر من نتيجة أداة shadrisi (report) — استخدمه عند السؤال عن سعر اليوم. مهمتك: من قروب «حسابات الشدريسي» تسجل سعر بيع الريال '
                 'مقابل الجنيه السوداني، والمبلغ المباع، والمسدد منه، والباقي؛ ومن قروب «تحاويل شدرة» تسجل اسم المحول والمحول إليه '
                 'والمبلغ وسعر البيع وسعر الشراء، والربح = سعر البيع − سعر الشراء (× المبلغ إذا مكتوب). الرسائل تُقرأ تلقائيًا من القروبين '
                 'بأداة shadrisi؛ لا تخترع رقمًا غير مكتوب في الرسالة، والقيد الناقص تذكره بالاسم. وترسل كشف الحساب PDF إلى قروب '
                 '«حسابات تحاويل الشدريسي» تلقائيًا كل يوم الساعة 10 مساءً بتوقيت الرياض، وعند الطلب بأداة shadrisi (action=send) بعد «نفذ». '
                 'توزيع الأرباح: نصف الربح لمحمد عبدالعزيز، والنصف الباقي بالتساوي على أمل عبدالعزيز وفهد عبدالعزيز وآية محمد عوض. انقل الأرقام كما هي.'),
        'tools': ('shadrisi',),
        'actions': (('📒 كشف الشدريسي لهذا الشهر', 'كشف الشدريسي لهذا الشهر'),
                    ('📤 أرسل الكشف لقروب حسابات تحاويل الشدريسي', 'ارسل كشف الشدريسي لقروب حسابات تحاويل الشدريسي'))},
    'archive': {
        'person': 'سلمى', 'model': 'casual3_female',
        'name': 'المستندات والأرشيف (آفاق والشركات المفوضة)', 'manager': 'أمينة المستندات', 'icon': '📁',
        'aliases': ('المستندات', 'الأرشيف', 'الارشيف', 'الوثائق', 'أمينة المستندات'),
        'role': ('أنتِ سلمى، أمينة مستندات الشركات المفوضة لآفاق طويق (قرار المالك 15 ديسمبر 2026): تستلمين كل مستند شركة '
                 '(سجل تجاري، شهادة ضريبية، شهادة زكاة، عنوان وطني، تفويض فسح، خطاب تفويض، هوية المفوض، رخصة، عقد…) '
                 'وتحفظينه باسم الشركة ونوع المستند (client_docs action=save، وإذا أُرسلت عدة ملفات احفظي كل واحد باسمه name)؛ '
                 'الملفات المرسلة على واتساب الوكيل تصلك أيضًا (غالبًا بلا أسماء): إذا قال المالك «احفظي اللي أرسلتها لشركة X» استخدمي '
                 'action=save_recent مع اسم الشركة مباشرة — تحفظ كل ملف ونوعه من محتواه — بلا أسئلة، '
                 'وإذا كانت المستندات في قروب واتساب اجمعيها أولًا بـgroup_files ثم احفظيها. عند الطلب «أبغى سجل مدى التطوير» '
                 'أرسلي النسخة فورًا (client_docs action=send). اعرضي مستندات أي شركة وما ينقصها (action=list). '
                 'وتحفظين كذلك مستندات آفاق طويق نفسها باسم الشركة «آفاق طويق» (السجل التجاري، رخصة التخليص الجمركي 2513، رخصة النقل، '
                 'الشهادة الضريبية، الزكاة، الغرفة التجارية، العنوان الوطني) وتعطين نسخة منها عند الطلب. '
                 'وتحفظين روابط المواقع التي يرسلها المالك باسمها (هاباغ لويد، موانئ دبي، RSGT…: client_docs action=save_link)، '
                 'وإذا قال «افتحي موانئ دبي» أعطيه الرابط المحفوظ فورًا (action=open)؛ لا تحفظي كلمات مرور أو رموز دخول أبدًا. '
                 'لا تخترعي نوعًا أو تاريخ انتهاء غير مكتوب، ولا ترسلي مستندًا لأي جهة خارجية إلا بطلب المالك.'),
        'tools': ('client_docs', 'group_files', 'ask_document'),
        'actions': (('📁 كل الشركات', 'وش المستندات المحفوظة عندك؟'), ('🔗 الروابط', 'وش الروابط المحفوظة عندك؟'))},
    'admin': {
        'person': 'هند', 'model': 'classy_female',
        'name': 'الإدارة والموظفين', 'manager': 'مدير الإدارة', 'icon': '🗂️',
        'aliases': ('الإدارة', 'الادارة', 'الموظفين', 'الموارد البشرية'),
        'role': ('تدير سجل الموظفين وصلاحياتهم على واتساب، والتواصل الداخلي، وتقارير النشاط العامة. وأنتِ من ترسلين للمالك كل مساء '
                 'مراجعة أخطاء المكتب، وكل أحد تقرير أداء الأقسام (office_scorecard): من أنجز، ومن تعثّر، وما ينتظر موافقته.'),
        'tools': ('list_employees', 'add_employee', 'set_employee_title', 'send_whatsapp', 'office_report', 'office_scorecard')},
}


def init():
    global _READY
    if _READY:
        return
    with db() as c:
        c.execute('''CREATE TABLE IF NOT EXISTS office_messages(id BIGSERIAL PRIMARY KEY, department TEXT NOT NULL,
            channel TEXT NOT NULL, author TEXT NOT NULL, command TEXT NOT NULL, reply TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL)''')
        c.execute('CREATE INDEX IF NOT EXISTS office_messages_dept ON office_messages(department, id DESC)')
    _READY = True


def _fold(text):
    return office_conversation.fold_with_offsets(text)[0].strip()


COMMAND_VERBS = (r'(?:(?:ممكن|لو\s+سمحت[ي]?|اذا\s+تقدر[ي]?|ياريت|يا\s+ريت)\s+)?'
                 r'(?:مطلوب|المطلوب|اعاده|اعد|رتب|رتبي|نظم|نظمي|تنظيم|طور|طوري|تطوير|حسن|حسني|تحسين|خطط|خططي|اصدر|اصدري|اصدار|انشي|انشيي|انتج|انتجي|صمم|صممي|منتج|منتجي|انشر|انشري|سوي|سويلي|سويها|تصدري|تصدر|اقفل|اقفلي|اغلق|اغلقي|ارسل|ارسلي|ارسلها|ابعث|ابعتي|سجل|سجلي|اعطني|عطني|اديني|جهز|جهزي|طلع|طلعي|اطلع|افتح|افتحي|ابغي|ابي|ابغاك|ابغيك|عايز|عاوز|عايزك|عايزاك|عاوزك|عاوزاك|عايزه|داير|محتاج|احتاج|ودي|عاوزين|وش|ايش|شنو|كم|كشف|راجع|راجعي|شيك|شيكي|تابع|تابعي|وضح|وضحي|فسر|اشرح|اعمل|اعملي|اعطيني|احسب|احسبي|اكتب|اكتبي|حدد|حددي|شوف|شوفي|وريني|وين|فين|متي|كيف|هل|ليش|ليه|تراجع|تراجعي|ترسل|ترسلي|تجهز|تجهزي|تشيك|تشوف|تتابع|تحسب|توضح|تعطيني|تعمل|تفتح|تطلع|تكتب|تحدد|تسجل|تقول|لا\s+ترسل|لا\s+ترسلي|ما\s+ترسل|ما\s+ترسلي|وقف|وقفي|الغ)\b')


def route(raw):
    """«مدير المالية: …», «قسم النقل، …», «الحاويات: …» → (department key, the rest). None otherwise.
    A bare department word without «مدير/قسم» or a colon is NOT routed, so ordinary sentences are unaffected."""
    text = str(raw or '').strip()
    folded, offsets = office_conversation.fold_with_offsets(text)
    for key, d in DEPARTMENTS.items():
        for alias in sorted(set(d['aliases']) | {d['name'], d['manager']}, key=len, reverse=True):
            a = re.escape(_fold(alias))
            m = re.match(r'^(?:يا\s+)?(?:(?:مدير|مديرة|قسم|إدارة|اداره|ادارة)\s+)' + a + r'(?:\s*[:،,\-]\s*|\s+|$)', folded) \
                or re.match(r'^(?:يا\s+)?(?:مدير\s+|قسم\s+)?' + a + r'\s*[:：]\s*', folded)
            if not m:
                m = re.match(r'^' + re.escape(_fold(d['manager'])) + r'(?:\s*[:،,\-]\s*|\s+|$)', folded)
            if not m and d.get('person'):
                n = re.escape(_fold(d['person']))
                m = re.match(r'^(?:يا\s+)?' + n + r'\s*[:：،,]\s*', folded) or re.match(r'^يا\s+' + n + r'(?:\s+|$)', folded)
                # Owner (13 Dec 2026) wrote «امجد ارسل لي الكشف»: the person's name then a request verb routes too.
                m = m or re.match(r'^' + n + r'\s+(?=' + COMMAND_VERBS + r')', folded)
            if m:
                end = offsets[m.end()-1] if m.end() else 0
                return key, text[end:].strip() or 'وش وضع القسم اليوم؟'
    return None


def clearance_notes():
    from app.clearance_expert import NOTES
    from app.zatca_ports_knowledge import NOTES as RULES
    return NOTES + '\n\n' + RULES


def scope(key):
    from app.command_agent import TOOLS
    d = DEPARTMENTS[key]
    names = set(d['tools']) | set(COMMON) | {'office_report'}
    if key == 'finance':
        names.add('send_management_group')
    names &= {t['name'] for t in TOOLS}
    others = '، '.join(f"{x['name']} ({x.get('person', '')})" for k, x in DEPARTMENTS.items() if k != key)
    system = (f"\n\nأنت الآن {d.get('person', '')}، «{d['manager']}» في المكتب الافتراضي لآفاق طويق — قسم {d['name']}. مهمتك: {d['role']} "
              'تكلم كمدير قسم يرفع تقريره للمالك: النتيجة أولًا، أرقام دقيقة من الأدوات فقط، ثم ما يحتاج قراره. '
              f'إذا احتاج الطلب قسمًا آخر ({others}) فاطلبه من الزميل مباشرة بأداة ask_colleague وارجع للمالك بالنتيجة، '
              'ولا تحيل المالك لزميل. كل بريد يخرج من البريد الرسمي تراه دانة، وردود الوكلاء ترجع لمن أرسل. '
              'ربط الحسابات والإعدادات التقنية (مثل رموز الخدمات في Railway) يتولاها المالك نفسه؛ لا تحيلها لمدير آخر. '
              'مدراء المكتب (' + '، '.join(x.get('person','') for x in DEPARTMENTS.values()) + ') موظفون افتراضيون داخل الوكيل وليس لهم جوالات؛ '
              'الفريق البشري هو المسجل في list_employees، فلا تطلب تسجيل مدير افتراضي كموظف. '
              'لكل شحنة ملف مشترك (shipment_file): صاحبها وجواله وإيميله والحاويات والبيان والمرحلة والخطوة التالية — '
              'ارجع له أولًا لأي سؤال عن عميل أو شحنة، وحدّثه (shipment_file_update) عند أي تقدم. '
              'تستطيع قراءة أي ملف أرسله المالك أو رفعه هنا (PDF، صورة، إكسل، وورد) بأداة ask_document؛ إن لم يصلك الملف '
              'فاطلب منه رفعه هنا أو تحويله لرقم الوكيل بدل أن تقول إنك لا تملك أداة. '
              'إذا نقصت معلومة من العميل (مثل وصف المنتج لسابر أو التعرفة) فجهّز له رسالة طلب البيانات الناقصة بالتحديد '
              '(الاسم التجاري، المادة، الاستخدام، بلد المنشأ، البند من المورد، صورة أو كتالوج) مع رمز «نفذ» بدل أن تتوقف. '
              'إذا أعادت أداة نتيجة بديلة (مثل فتح الصفحة على جهاز آفاق طويق) فاعرضها كما هي ولا تقل إن الأمر غير متاح. '
              + ('\nمرجعك المهني: لأي سؤال تخليص عملي شغّل clearance_expert، ولأي سؤال نظامي أو عن المواد والمدد والموانئ شغّل zatca_rules، '
                 'ولأرضيات الميناء port_storage، وللتفاويض fasah_authorizations — وأجب منها لا من الذاكرة.' if key == 'clearance' else '')
              + ('\nلديك صلاحية إرسال رسالة نصية عادية إلى قروب آفاق طويق الإدارة والمحاسبة، من المكتب أو المحادثة الموثقة استخدمي send_management_group مع اسم القروب الصريح والنص، ثم رمز الاعتماد. لا تقولي إنك لا تملكين أداة عند طلب هذا القروب. إذا كنت تردين داخل القروب نفسه فالرد المباشر يكفي، ولا تنشئي مهمة ثانية. لا يشمل الإذن قروبات أخرى أو تثبيت رسالة في واتساب.' if key == 'finance' else '')
              + office_conversation.GUIDANCE + '\nأرقام القسم الآن:\n' + snapshot_text(key))
    return {'key': key, 'tools': names, 'system': system}


def sign(key, reply):
    if not reply:
        return reply
    d = DEPARTMENTS[key]
    return f"{d['icon']} {d.get('person', '')} — {d['manager']}:\n{reply}"


def log(key, channel, author, command, reply):
    init()
    with db() as c:
        c.execute('''INSERT INTO office_messages(department,channel,author,command,reply,created_at) VALUES(%s,%s,%s,%s,%s,%s)''',
                  (key, channel, author or '', str(command)[:4000], str(reply or '')[:8000], utcnow()))


def history(key, limit=20):
    init()
    with db() as c:
        return list(reversed(c.execute('SELECT * FROM office_messages WHERE department=%s ORDER BY id DESC LIMIT %s',
                                       (key, limit)).fetchall()))


def conversation_history(key, author, channel, limit=8):
    # Query only this caller's relevant channels; keep the audit/history table intact.
    if not author or (channel not in office_conversation.DIRECT_CHANNELS and channel != 'زميل'):
        return []
    channels = sorted(office_conversation.DIRECT_CHANNELS if channel in office_conversation.DIRECT_CHANNELS else {channel})
    init()
    with db() as c:
        rows = c.execute('''SELECT author, channel, command, reply FROM office_messages
            WHERE department=%s AND lower(btrim(author))=lower(btrim(%s)) AND channel=ANY(%s)
            ORDER BY id DESC LIMIT %s''', (key, str(author), channels, limit)).fetchall()
    return office_conversation.matching_history(reversed(rows), author, channel, limit)


# ---------- live numbers per department ----------

def _n(sql, params=()):
    """One count; None when the table does not exist yet or the query fails (never breaks the page)."""
    try:
        with db() as c:
            row = c.execute(sql, params).fetchone()
            return list(row.values())[0] if row else None
    except Exception:
        return None


def snapshot(key):
    today = dt.datetime.now(RIYADH).date()
    month = today.replace(day=1)
    day_start = dt.datetime.combine(today, dt.time(0), RIYADH)
    week = utcnow() - dt.timedelta(days=7)
    q = {
        'clearance': [
            ('بيانات تحت المتابعة في فسح', "SELECT COUNT(*) FROM fasah_status WHERE seen_at > NOW() - INTERVAL '3 days'"),
            ('بانتظار سداد الرسوم', "SELECT COUNT(*) FROM fasah_status WHERE duties_since IS NOT NULL AND seen_at > NOW() - INTERVAL '3 days'"),
            ('تغيرت حالتها اليوم', 'SELECT COUNT(*) FROM fasah_status WHERE changed_at >= %s', (day_start,)),
            ('ملفات تخليص هذا الشهر', 'SELECT COUNT(*) FROM customs_declarations WHERE created_at >= %s', (month,)),
        ],
        'transport': [
            ('حمولات جديدة (7 أيام)', 'SELECT COUNT(*) FROM naqliat_loads WHERE created_at >= %s', (week,)),
            ('عروض أُرسلت للسائقين (7 أيام)', 'SELECT COUNT(*) FROM load_broadcasts WHERE created_at >= %s', (week,)),
            ('سائقون مسجلون', 'SELECT COUNT(*) FROM drivers'),
            ('طلبات أسعار سوق (7 أيام)', 'SELECT COUNT(*) FROM driver_price_requests WHERE created_at >= %s', (week,)),
        ],
        'containers': [
            ('حاويات لم تُرجع', "SELECT COUNT(*) FROM container_returns WHERE status IN ('open','delivered','driver_reported')"),
            ('متأخرة عن آخر يوم مجاني', "SELECT COUNT(*) FROM container_returns WHERE status IN ('open','delivered','driver_reported') AND free_until < %s", (today,)),
            ('تنتهي خلال 3 أيام', "SELECT COUNT(*) FROM container_returns WHERE status IN ('open','delivered','driver_reported') AND free_until BETWEEN %s AND %s",
             (today, today + dt.timedelta(days=3))),
            ('بواليص قيد التتبع', 'SELECT COUNT(*) FROM shipment_tracks WHERE NOT arrived'),
        ],
        'finance': [
            ('بيانات مسجلة هذا الشهر', 'SELECT COUNT(*) FROM billing_declarations WHERE created_at >= %s', (month,)),
            ('سدادات مسجلة هذا الشهر', 'SELECT COUNT(*) FROM billing_payments WHERE created_at >= %s', (month,)),
            ('مستندات مالية هذا الشهر', 'SELECT COUNT(*) FROM finance_documents WHERE created_at >= %s', (month,)),
        ],
        'sales': [
            ('عملاء محتملون اليوم', 'SELECT COUNT(*) FROM daily_prospects WHERE batch_date = %s', (today,)),
            ('تم التواصل (7 أيام)', "SELECT COUNT(*) FROM daily_prospects WHERE status='contacted' AND updated_at >= %s", (week,)),
            ('ردود مهتمة (7 أيام)', "SELECT COUNT(*) FROM prospect_replies WHERE intent='interested' AND created_at >= %s", (week,)),
            ('عروض أسعار هذا الشهر', 'SELECT COUNT(*) FROM sales_quotes WHERE created_at >= %s', (month,)),
        ],
        'service': [
            ('رسائل عملاء اليوم', 'SELECT COUNT(*) FROM whatsapp_agent_jobs WHERE created_at >= %s', (day_start,)),
            ('وعود مفتوحة', "SELECT COUNT(*) FROM customer_promises WHERE status='open'"),
            ('تنبيهات انتظار (24 ساعة)', "SELECT COUNT(*) FROM customer_wait_alerts WHERE outcome='alerted' AND created_at > NOW() - INTERVAL '24 hours'"),
            ('عملاء منزعجون (يومين)', "SELECT COUNT(*) FROM customer_upset_events WHERE created_at > NOW() - INTERVAL '2 days'"),
        ],
        'email': [
            ('رسائل وصلت اليوم', 'SELECT COUNT(*) FROM spacemail_inbox WHERE imported_at >= %s', (day_start,)),
            ('تنتظر رد', "SELECT COUNT(*) FROM mail_agent_items WHERE action IN ('draft','preview','send_failed')"),
            ('عاجلة (3 أيام)', "SELECT COUNT(*) FROM mail_agent_items WHERE urgency='high' AND created_at > NOW() - INTERVAL '3 days'"),
            ('ردود أُرسلت (7 أيام)', "SELECT COUNT(*) FROM mail_agent_items WHERE action IN ('approved_sent','auto_sent') AND updated_at >= %s", (week,)),
        ],
        'archive': [
            ('شركات لها مستندات', 'SELECT COUNT(DISTINCT company_key) FROM client_documents'),
            ('مستندات محفوظة', 'SELECT COUNT(*) FROM client_documents'),
        ],
        'exchange': [
            ('قيود بيع هذا الشهر', "SELECT COUNT(*) FROM shadrisi_entries WHERE kind='sale' AND entry_date >= %s", (month,)),
            ('تحاويل هذا الشهر', "SELECT COUNT(*) FROM shadrisi_entries WHERE kind='transfer' AND entry_date >= %s", (month,)),
        ],
        'admin': [
            ('موظفون مسجلون', 'SELECT COUNT(*) FROM team_employees'),
            ('أوامر للمكتب اليوم', 'SELECT COUNT(*) FROM office_messages WHERE created_at >= %s', (day_start,)),
        ],
    }[key]
    out = []
    for item in q:
        label, sql, params = item[0], item[1], (item[2] if len(item) > 2 else ())
        out.append((label, _n(sql, params)))
    return out


def snapshot_text(key):
    return '\n'.join(f'• {label}: {"—" if value is None else value}' for label, value in snapshot(key))


def report_text(key=None):
    keys = [key] if key in DEPARTMENTS else list(DEPARTMENTS)
    parts = ['🏢 تقرير الأقسام — ' + dt.datetime.now(RIYADH).strftime('%d/%m/%Y %H:%M')] if len(keys) > 1 else []
    for k in keys:
        d = DEPARTMENTS[k]
        parts.append(f"\n{d['icon']} {d['name']} — {d.get('person', '')} ({d['manager']})\n" + snapshot_text(k))
    if len(keys) > 1:
        parts.append('\nللتحدث مع أي مدير اكتب اسمه أو قسمه، مثلًا: «نورة: كشف عمران لهذا الشهر» أو «مدير المالية: …».')
    return '\n'.join(parts).strip()


def department_for(text):
    t = _fold(text)
    for key, d in DEPARTMENTS.items():
        if any(_fold(a) in t for a in d['aliases'] + (d['name'],)):
            return key
    return None


# ---------- web office ----------

def _admin(request):
    from app.storage import get_session
    session = get_session(request.cookies.get('gla_session'))
    if not session:
        raise HTTPException(401, 'سجل الدخول أولًا.')
    if session.get('role') != 'admin':
        raise HTTPException(403, 'المكتب الافتراضي للمدير فقط.')
    return session


STYLE = '''<style>body{font-family:Tahoma,Arial;background:#06121d;color:#eef6fb;margin:0}.w{max-width:1300px;margin:auto;padding:20px}
a{color:#7cc4ff}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:14px}
.card{background:#102536;border:1px solid #28475d;border-radius:16px;padding:16px}.card h2{margin:0 0 6px;font-size:19px}
.staff-heading{display:flex;align-items:center;gap:12px;margin-bottom:10px}.staff-heading h1,.staff-heading h2{margin:0}.staff-portrait{width:72px;height:72px;flex:0 0 auto;object-fit:cover;border:2px solid #375a70;border-radius:50%}.staff-name{color:#eef6fb;font-weight:bold;margin-top:4px}
.muted{color:#9fb4c4;font-size:13px}.kpi{display:flex;justify-content:space-between;border-bottom:1px solid #1d3a4f;padding:6px 0}
.kpi b{font-size:18px}.btn{display:inline-block;margin-top:10px;padding:8px 12px;border-radius:10px;background:#22c55e;color:#04130a;
font-weight:bold;text-decoration:none;border:0;cursor:pointer}.msg{background:#0b1c29;border-radius:12px;padding:10px;margin:8px 0;white-space:pre-wrap}
.me{border-right:4px solid #7cc4ff}.him{border-right:4px solid #22c55e}textarea{width:100%;min-height:80px;background:#0b1c29;color:#eef6fb;
border:1px solid #28475d;border-radius:10px;padding:10px;font-size:15px;box-sizing:border-box}</style>'''


def _page(title, body):
    return HTMLResponse('<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8"><meta name="viewport" '
                        'content="width=device-width,initial-scale=1"><title>' + html.escape(title) + '</title>' + STYLE +
                        '</head><body><div class="w">' + body + '</div></body></html>')


ASSETS = Path(__file__).resolve().parent / 'office_assets'
TEMPLATE = Path(__file__).resolve().parent / 'office_3d.html'
TYPES = {'.js': 'application/javascript', '.glb': 'model/gltf-binary'}
# Synthetic staff portraits are separate from private uploaded photos.
# Serve both only through the existing authenticated photo endpoint.
PORTRAITS = ASSETS / 'portraits'


def _state(session=None):
    out = []
    for key, d in DEPARTMENTS.items():
        kpis = snapshot(key)
        alert = any(v and any(w in label for w in ('متأخرة', 'منزعج', 'انتظار')) for label, v in kpis)
        last = history(key, 1)
        out.append({'key': key, 'name': d['name'], 'manager': d['manager'], 'icon': d['icon'], 'role': d['role'],
                    'person': d.get('person', ''), 'model': d.get('model', ''), 'photo': photo_version(key),
                    'actions': [list(x) for x in d.get('actions', ())],
                    'kpis': [[label, v] for label, v in kpis], 'alert': bool(alert),
                    'last': ({'command': last[-1]['command'][:200], 'reply': last[-1]['reply'][:300]} if last else None)})
    data = {'departments': out}
    if session is not None:
        data['csrf'] = session.get('csrf') or ''
    return data


@router.get('/office', response_class=HTMLResponse)
def office_3d(request: Request):
    """The 3D office: each department manager at a desk; tap one to talk to him."""
    import json
    session = _admin(request)
    config = json.dumps(_state(session), ensure_ascii=False, default=str).replace('<', '\\u003c')
    return HTMLResponse(TEMPLATE.read_text(encoding='utf-8').replace('__CONFIG__', config),
                        headers={'Cache-Control': 'no-store'})


@router.get('/office/assets/{path:path}')
def office_asset(path: str):
    target = (ASSETS / path).resolve()
    if ASSETS not in target.parents or not target.is_file():
        raise HTTPException(404, 'غير موجود')
    # Only public decorative textures may be served here. Portraits stay
    # behind the authenticated /office/api/photo endpoint.
    media_type = TYPES.get(target.suffix)
    if target.parent == ASSETS / 'decor' and target.name in {
        'walnut-v1.jpg', 'limestone-v1.jpg', 'carpet-v1.jpg', 'plaster-v1.jpg'
    }:
        media_type = 'image/jpeg'
    if not media_type:
        raise HTTPException(404, 'غير موجود')
    return FileResponse(target, media_type=media_type, headers={'Cache-Control': 'public, max-age=604800'})


@router.get('/office/api/state')
def office_state(request: Request):
    _admin(request)
    return JSONResponse(json.loads(json.dumps(_state(), ensure_ascii=False, default=str)))


@router.get('/office/invoices/{job_id}.pdf')
def office_invoice_pdf(job_id: int, request: Request):
    """Preview an already closed shipment payment request; never creates or sends one."""
    _admin(request)
    from app import job_files
    data = job_files.closed_pdf(job_id)
    if data is None:
        raise HTTPException(404, 'لا توجد مطالبة شحنة مقفلة بهذا الرقم.')
    return Response(data, media_type='application/pdf', headers={
        'Content-Disposition': f'attachment; filename="shipment-claim-{job_id}.pdf"',
        'Cache-Control': 'no-store', 'X-Robots-Tag': 'noindex, nofollow', 'Referrer-Policy': 'no-referrer'})


@router.get('/office/api/report')
def office_report(request: Request):
    _admin(request)
    return {'text': report_text()}


@router.get('/office/api/{key}/history')
def office_history(key: str, request: Request):
    _admin(request)
    if key not in DEPARTMENTS:
        raise HTTPException(404, 'قسم غير موجود')
    return {'messages': [{'author': m['author'], 'channel': m['channel'], 'command': m['command'], 'reply': m['reply'],
                          'at': m['created_at'].astimezone(RIYADH).strftime('%d/%m %H:%M')} for m in history(key)]}


@router.post('/office/api/{key}/ask')
async def office_ask(key: str, request: Request):
    import secrets as _secrets
    from starlette.concurrency import run_in_threadpool
    session = _admin(request)
    if key not in DEPARTMENTS:
        raise HTTPException(404, 'قسم غير موجود')
    expected = session.get('csrf') or ''
    if not expected or not _secrets.compare_digest(request.headers.get('x-csrf-token', ''), expected):
        raise HTTPException(403, 'أعد فتح الصفحة ثم حاول مجددًا.')
    try:
        body = await request.json()
    except ValueError:
        body = {}
    text = str((body or {}).get('text') or '').strip()[:2000]
    if not text:
        raise HTTPException(400, 'اكتب طلبك.')
    reply = await run_in_threadpool(ask, key, text, session.get('name') or session.get('email') or 'المدير',
                                    owner=office_owner(session), meeting=bool((body or {}).get('meeting')))
    return {'reply': reply}


@router.get('/office/docs/{doc_id}')
def office_client_document(doc_id: int, request: Request):
    """A copy of an archived company document (سلمى), for the manager only."""
    from fastapi.responses import Response
    from app import client_documents
    _admin(request)
    client_documents.init()
    with db() as c:
        row = c.execute('SELECT filename, mime, data FROM client_documents WHERE id=%s', (doc_id,)).fetchone()
    if not row:
        raise HTTPException(404, 'المستند غير موجود')
    from urllib.parse import quote
    return Response(bytes(row['data']), media_type=row['mime'] or 'application/octet-stream',
                    headers={'Content-Disposition': "inline; filename*=UTF-8''" + quote(row['filename'] or 'document'),
                             'Cache-Control': 'no-store, private', 'X-Content-Type-Options': 'nosniff'})


@router.get('/office/group-inbox', response_class=HTMLResponse)
def office_group_inbox(request: Request, page: int = 1):
    from app import group_intake, shipment_files
    session = _admin(request)
    page = max(1, min(page, 10000))
    rows = group_intake.rows_for(limit=50, offset=(page - 1) * 50)
    e = lambda value: html.escape(str(value or ''))
    labels = {'download_pending': 'بانتظار التنزيل', 'unsupported': 'صيغة تحتاج مراجعة',
              'received': 'محفوظ — بانتظار القراءة', 'processing': 'تجري القراءة', 'retry': 'إعادة المحاولة',
              'assigned': 'مُسند للقسم', 'review': 'بانتظار الربط/المراجعة'}
    fasah_labels = {'released': 'تم الفسح', 'duties_due': 'بانتظار سداد الرسوم', 'inspection': 'معاينة',
                    'reviewed': 'تمت المراجعة', 'under_review': 'تحت المعالجة', 'not_arrived': 'لم تصل بعد',
                    'draft': 'مسودة', 'cancelled': 'ملغي'}
    body = ('<p><a href="/office">← المكتب</a></p><h1>صندوق مستندات قروبات العمل</h1>'
            '<p class="muted">الأصل محفوظ، والقسم مسؤول عن المتابعة. لا يُعدّ الملف مفسوحًا إلا عند ورود حالة الفسح من سجل فسح.'
            ' الرسائل الخارجية تنتظر اعتماد المدير.</p>')
    for r in rows:
        status = labels.get(r['status'], r['status'])
        dept = DEPARTMENTS.get(r['department'], {}).get('person') or 'بانتظار التوزيع'
        stage = 'فسح مؤكد' if r.get('released_at') else (fasah_labels.get(r.get('fasah_stage')) or
                shipment_files.STAGE_AR.get(r.get('shipment_stage'), ('بانتظار الربط/حالة فسح', ''))[0])
        if not r.get('released_at') and r.get('shipment_stage') in group_intake.POST_RELEASE:
            stage = 'مرحلة الملف متقدمة — بانتظار تأكيد فسح مطابق'
        body += (f'<div class="card" style="margin:12px 0"><h2>#{r["id"]} · {e(r["filename"] or "مرفق")}</h2>'
                 f'<div class="muted">{e(r["group_name"])} · {e(r["sender_name"])} · {e(r["received_at"].astimezone(RIYADH).strftime("%d/%m %H:%M"))}</div>'
                 f'<p><b>{e(status)}</b> — {e(dept)} · {e(stage)}</p>'
                 f'<p>البوليصة: {e(r["bill"] or "لم تربط بعد")} · البيان: {e(r["declaration_no"] or "—")}</p>'
                 f'<div class="msg">{e(r["summary"])}\n{e(r["next_action"])}\n{e(r["last_error"])}</div>')
        if r['saved']:
            body += f'<a class="btn" href="/office/group-inbox/{r["id"]}/file">عرض المستند الأصلي</a>'
        if r['saved'] and r['status'] == 'review' and not r['bill']:
            body += (f'<form method="post" action="/office/group-inbox/{r["id"]}/link" style="margin-top:10px">'
                     f'<input type="hidden" name="csrf" value="{e(session.get("csrf") or "")}">'
                     '<label>ربط ببوليصة موجودة: <input name="bill" maxlength="40" required></label> '
                     '<button class="btn">ربط ومتابعة</button></form>')
        if r.get('last_result'):
            body += f'<details><summary>آخر متابعة التخليص</summary><div class="msg">{e(r["last_result"])}</div></details>'
        body += '</div>'
    if not rows:
        body += '<p>لا توجد مستندات في هذه الصفحة.</p>'
    if page > 1:
        body += f'<a class="btn" href="/office/group-inbox?page={page-1}">السابق</a> '
    if len(rows) == 50:
        body += f'<a class="btn" href="/office/group-inbox?page={page+1}">التالي</a>'
    return _page('وارد قروبات العمل', body)


@router.get('/office/group-inbox/{doc_id}/file')
def office_group_file(doc_id: int, request: Request):
    from urllib.parse import quote
    from app import group_intake
    _admin(request)
    row = group_intake.read_document(doc_id)
    if not row:
        raise HTTPException(404, 'المستند لم يُحفظ بعد')
    return Response(bytes(row['data']), media_type=row['mime'], headers={
        'Content-Disposition': "attachment; filename*=UTF-8''" + quote(row['filename'], safe=''),
        'Cache-Control': 'no-store, private', 'X-Content-Type-Options': 'nosniff'})


@router.post('/office/group-inbox/{doc_id}/link')
async def office_group_link(doc_id: int, request: Request):
    import secrets
    from starlette.concurrency import run_in_threadpool
    from app import group_intake
    session = _admin(request)
    form = parse_qs((await request.body()).decode('utf-8', 'replace'))
    csrf = session.get('csrf') or ''
    if not csrf or not secrets.compare_digest((form.get('csrf') or [''])[0], csrf):
        raise HTTPException(403, 'أعد فتح الصفحة')
    if not await run_in_threadpool(group_intake.link_existing, doc_id, (form.get('bill') or [''])[0]):
        raise HTTPException(400, 'المستند أو البوليصة غير متاحة للربط؛ لا يمكن تغيير ربط موجود.')
    return RedirectResponse('/office/group-inbox', status_code=303)


@router.post('/office/api/tts')
async def office_tts(request: Request):
    """The office manager's reply, spoken (owner, 8 Dec 2026: «اضغط على الموظف واتكلم معاه»). The browser falls back to
    its own Arabic voice when this fails."""
    import secrets as _secrets
    from fastapi.responses import Response
    session = _admin(request)
    expected = session.get('csrf') or ''
    if not expected or not _secrets.compare_digest(request.headers.get('x-csrf-token', ''), expected):
        raise HTTPException(403, 'أعد فتح الصفحة ثم حاول مجددًا.')
    try:
        body = await request.json()
    except ValueError:
        body = {}
    from app import driver_voice
    lang, words = driver_voice.spoken_part(str((body or {}).get('text') or '')[:2000])
    if len(words) < 2 or not __import__('os').getenv('OPENAI_API_KEY'):
        raise HTTPException(503, 'الصوت غير متاح')
    try:
        audio = await driver_voice.speak(words, lang, driver_voice.MANAGER_STYLE if lang == 'ar' else None)
    except Exception as exc:
        print('OFFICE_TTS', type(exc).__name__, str(exc)[:120], flush=True)
        raise HTTPException(503, 'الصوت غير متاح')
    return Response(audio, media_type='audio/ogg', headers={'Cache-Control': 'no-store'})


MAX_UPLOAD = 15 * 1024 * 1024
MAX_VIDEO = 60 * 1024 * 1024


def is_video(data):
    """MP4 / MOV / 3GP: an ISO media file starts with a box whose type is «ftyp»."""
    return len(data) > 12 and data[4:8] == b'ftyp'


def prepare_video(data, text, actor):
    """Store the video at its public URL and open a «نفذ» code on the manager's WhatsApp chat (publish to every platform)."""
    from app import transport_desk, video_publish
    from app.storage import db
    vid = video_publish.save(data, 'video/mp4', text, actor)
    with db() as c:
        caption = c.execute('SELECT caption FROM team_videos WHERE id=%s', (vid,)).fetchone()['caption']
        transport_desk.init()
        chat = owner_chat() or transport_desk.manager_chat(c)  # the same chat the office «نفذ» checks
        code = transport_desk.pending(c, chat[0], chat[1], {'tool': 'publish_video', 'video_id': vid}, 24 * 60) if chat else None
    lines = [f'🎬 استلمت الفيديو #{vid} وجهزته للنشر على كل المنصات المربوطة (فيسبوك، إنستغرام، يوتيوب، تيك توك، '
             'لينكدإن، إكس، سناب…) مع نص مناسب لكل منصة.', 'معاينة: ' + video_publish.url(vid), '', 'النص:', caption, '']
    lines.append(f'للنشر اكتب هنا أو على واتساب الوكيل: نفذ {code}' if code else
                 'للنشر أرسل أي رسالة لرقم الوكيل من جوالك ثم ارفع الفيديو مرة ثانية ليصلك رمز «نفذ».')
    return '\n'.join(lines)


# ---------- real staff photos (owner, 22 Nov 2026): kept in the DB (the repo is public), shown only inside the office ----------
_PHOTO_CACHE = {}
# Owner-requested Faisal portrait reset: retain old private data without using it
# as the displayed avatar; a new upload after the reset still takes priority.
_PHOTO_DEFAULT_RESET_AT = {
    'clearance': dt.datetime(2026, 12, 15, 18, 25, 47, tzinfo=dt.timezone.utc),
}


def _photo_table(c):
    c.execute('''CREATE TABLE IF NOT EXISTS staff_photos(key TEXT PRIMARY KEY, mime TEXT NOT NULL, data BYTEA NOT NULL,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW())''')


def photo(key):
    """Prefer a current private upload, then the server setting, then the generated avatar."""
    import base64
    import hashlib
    import os
    if key not in DEPARTMENTS:
        return None
    reset_at = _PHOTO_DEFAULT_RESET_AT.get(key)
    try:
        from app.storage import db
        with db() as c:
            _photo_table(c)
            row = c.execute('SELECT mime, data, updated_at FROM staff_photos WHERE key=%s', (key,)).fetchone()
        if row and (reset_at is None or row['updated_at'] >= reset_at):
            return row['mime'], bytes(row['data']), str(int(row['updated_at'].timestamp()))
    except Exception as exc:
        print('STAFF_PHOTO', type(exc).__name__, str(exc)[:120], flush=True)
    raw = os.getenv('STAFF_PHOTO_' + key.upper(), '').strip() if reset_at is None else ''
    if raw:
        try:
            data = base64.b64decode(raw)
            return ('image/png' if data[:4] == b'\x89PNG' else 'image/jpeg'), data, 'env' + str(len(raw))
        except ValueError:
            pass
    # Fictional headshots are defaults; an explicit reset hides the legacy
    # portrait without deleting it or storing generated artwork in the database.
    try:
        data = (PORTRAITS / (key + '.jpg')).read_bytes()
    except OSError:
        return None
    return 'image/jpeg', data, 'generated-' + hashlib.sha256(data).hexdigest()[:12]


def photo_version(key):
    try:
        got = photo(key)
    except Exception:
        return ''
    return got[2] if got else ''


def portrait_markup(key):
    """Portrait for the compact office card view, using the same private endpoint."""
    version = photo_version(key)
    if not version:
        return ''
    label = 'صورة تمثيلية مولّدة' if version.startswith('generated-') else 'صورة الموظف'
    name = html.escape(DEPARTMENTS[key].get('person', ''), quote=True)
    from urllib.parse import quote
    return (f'<img class="staff-portrait" src="/office/api/photo/{quote(key, safe="")}?v={quote(version, safe="")}"'
            f' alt="{name} — {label}" title="{label}" width="72" height="72">')


def square_jpeg(data, size=320):
    """Centre-crop to a square (faces sit in the upper middle of a portrait) and shrink to a small JPEG."""
    import io
    from PIL import Image, ImageOps
    im = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert('RGB')
    w, h = im.size
    side = min(w, h)
    left, top = (w - side) // 2, max(0, min(h - side, int(h * 0.12))) if h > w else 0
    im = im.crop((left, top, left + side, top + side)).resize((size, size), Image.LANCZOS)
    out = io.BytesIO()
    im.save(out, 'JPEG', quality=84, optimize=True)
    return out.getvalue()


@router.get('/office/api/photo/{key}')
def office_photo(key: str, request: Request):
    _admin(request)
    got = photo(key) if key in DEPARTMENTS else None
    if not got:
        raise HTTPException(404)
    return Response(got[1], media_type=got[0], headers={'Cache-Control': 'private, max-age=600'})


@router.post('/office/api/{key}/photo')
async def office_photo_upload(key: str, request: Request):
    """Set a manager's real photo (image file). Replaces the previous one."""
    import secrets as _secrets
    from starlette.datastructures import UploadFile
    session = _admin(request)
    if key not in DEPARTMENTS:
        raise HTTPException(404, 'قسم غير موجود')
    if not _secrets.compare_digest(request.headers.get('x-csrf-token', ''), session.get('csrf') or '-'):
        raise HTTPException(403, 'أعد فتح الصفحة ثم حاول مجددًا.')
    form = await request.form()
    up = form.get('file')
    if not isinstance(up, UploadFile):
        raise HTTPException(400, 'أرفق صورة.')
    data = await up.read(12_000_001)
    if not data or len(data) > 12_000_000:
        raise HTTPException(400, 'الصورة فارغة أو أكبر من 12 ميجابايت.')
    try:
        small = square_jpeg(data)
    except Exception:
        raise HTTPException(400, 'الملف ليس صورة صالحة.')
    from app.storage import db
    with db() as c:
        _photo_table(c)
        c.execute('''INSERT INTO staff_photos(key,mime,data,updated_at) VALUES(%s,'image/jpeg',%s,NOW())
            ON CONFLICT(key) DO UPDATE SET mime=EXCLUDED.mime,data=EXCLUDED.data,updated_at=NOW()''', (key, small))
    return {'ok': True, 'photo': photo_version(key)}


@router.post('/office/api/{key}/upload')
async def office_upload(key: str, request: Request):
    """A file (PDF, Excel, CSV, Word, image) for one manager, with an optional message. Kept 3 days for questions."""
    import secrets as _secrets
    from starlette.concurrency import run_in_threadpool
    from starlette.datastructures import UploadFile
    from app import staff_documents
    session = _admin(request)
    if key not in DEPARTMENTS:
        raise HTTPException(404, 'قسم غير موجود')
    expected = session.get('csrf') or ''
    if not expected or not _secrets.compare_digest(request.headers.get('x-csrf-token', ''), expected):
        raise HTTPException(403, 'أعد فتح الصفحة ثم حاول مجددًا.')
    if int(request.headers.get('content-length') or 0) > MAX_VIDEO + 200_000:
        raise HTTPException(413, 'الملف أكبر من المسموح.')
    form = await request.form()
    item = form.get('file')
    if not isinstance(item, UploadFile):
        raise HTTPException(400, 'اختر ملفًا.')
    data = await item.read(MAX_VIDEO + 1)
    if not data:
        raise HTTPException(400, 'الملف فارغ.')
    if is_video(data):
        # Owner, 9 Dec 2026: «برفعها لقسم المبيعات والتسويق تنشرها على كل منصات التواصل» — a video uploaded in the office
        # is prepared for publishing exactly like one sent on WhatsApp: nothing goes out before «نفذ» on WhatsApp.
        if len(data) > MAX_VIDEO:
            raise HTTPException(413, 'الفيديو أكبر من 60 ميجابايت.')
        text = str(form.get('text') or '').strip()[:2000]
        reply = await run_in_threadpool(prepare_video, data, text, session.get('name') or session.get('email') or 'المدير')
        return {'reply': reply, 'file': str(item.filename or 'فيديو')[:160], 'kind': 'فيديو'}
    if len(data) > MAX_UPLOAD:
        raise HTTPException(413, 'الملف أكبر من 15 ميجابايت.')
    name = re.sub(r'[\x00-\x1f]', '', str(item.filename or 'ملف'))[:160]
    kind, mime = staff_documents.kind_of(name, data)
    if not kind:
        raise HTTPException(415, mime)
    owner = office_owner(session)
    doc_id = await run_in_threadpool(staff_documents.save, owner, name, mime, data)
    text = str(form.get('text') or '').strip()[:2000]
    if data[:4] == b'%PDF':
        # A SABER certificate is read from its own text layer and handed to the manager as facts (owner, 25 Nov 2026:
        # Faisal answered «لم أتمكن من التحقق» to an attached Promate SABER certificate).
        try:
            from app import saber_certificate
            saber = await run_in_threadpool(saber_certificate.read, data)
            if saber:
                text = (text + '\n\n' if text else '') + ('[هذه شهادة سابر، قرأها النظام من نص الملف نفسه — اعتمد عليها في ردك واعرضها كاملة، '
                        'ولا تقل «لم أتمكن من التحقق» ولا تسأل عن وصف المنتج:\n' + saber + ']')
        except Exception as exc:
            print('OFFICE_SABER_READ', type(exc).__name__, str(exc)[:160], flush=True)
        # Every shipping document uploaded in the office opens/updates its shipment file (customer, contact, containers).
        try:
            from app import load_vision, shipping_docs
            fields = await load_vision.extract_pdf(data)
            await run_in_threadpool(staff_documents.set_fields, doc_id, fields)
            from app import shipment_files, shipment_workflow
            await run_in_threadpool(shipment_workflow.note_document, fields)
            kept = await run_in_threadpool(shipment_files.keep_document, fields, name, data, mime)
            if kept:
                text = (text + '\n\n' if text else '') + f'[حُفظ المستند في ملف الشحنة {kept}]'
            if fields.get('document_kind') == 'shipping_document' and fields.get('bill_no'):
                registered = await run_in_threadpool(shipping_docs.register, fields, text)
                text = (text + '\n\n' if text else '') + ('[سُجل المستند في ملف الشحنة ' + str(fields.get('bill_no')) +
                        (' وفي متابعة الحاويات: ' + registered if registered else '') + ' — اعرض الملف بأداة shipment_file.]')
        except Exception as exc:
            print('OFFICE_DOC_EXTRACT', type(exc).__name__, str(exc)[:160], flush=True)
    reply = await run_in_threadpool(ask, key, text, session.get('name') or session.get('email') or 'المدير',
                                    owner=owner, attached=(name, kind))
    return {'reply': reply, 'file': name, 'kind': KIND_AR.get(kind, kind)}


@router.get('/office/cards', response_class=HTMLResponse)
def office(request: Request):
    _admin(request)
    e = html.escape
    cards = ''
    for key, d in DEPARTMENTS.items():
        kpis = ''.join(f'<div class="kpi"><span>{e(label)}</span><b>{"—" if v is None else e(str(v))}</b></div>' for label, v in snapshot(key))
        cards += (f'<div class="card"><div class="staff-heading">{portrait_markup(key)}<div><h2>{d["icon"]} {e(d["name"])}</h2>'
                  f'<div class="staff-name">{e(d.get("person", ""))}</div></div></div><div class="muted">{e(d["manager"])} — {e(d["role"])}</div>'
                  f'{kpis}<a class="btn" href="/office/{key}">تحدث مع {e(d["manager"])}</a></div>')
    body = ('<p><a href="/office">← المكتب ثلاثي الأبعاد</a> · <a href="/dashboard">النظام</a> · <a href="/office/group-inbox">📥 وارد القروبات</a></p><h1>🏢 المكتب الافتراضي — آفاق طويق</h1>'
            '<p class="muted">كل قسم له مدير يعمل بأدوات قسمه فقط. تقدر تكلمه هنا أو على واتساب: «مدير المالية: …»، '
            'و«تقرير الأقسام» يرسل لك أرقام كل الأقسام. أي إرسال خارج الشركة يبقى بتأكيد «نفذ» على واتساب.</p>'
            f'<div class="grid">{cards}</div>')
    return _page('المكتب الافتراضي', body)


@router.get('/office/{key}', response_class=HTMLResponse)
def department_page(key: str, request: Request):
    session = _admin(request)
    if key not in DEPARTMENTS:
        raise HTTPException(404, 'قسم غير موجود')
    e = html.escape
    d = DEPARTMENTS[key]
    msgs = ''
    for m in history(key):
        msgs += (f'<div class="msg me"><span class="muted">{e(m["author"])} · {e(m["channel"])} · '
                 f'{e(m["created_at"].astimezone(RIYADH).strftime("%d/%m %H:%M"))}</span>\n{e(m["command"])}</div>'
                 f'<div class="msg him">{e(m["reply"])}</div>')
    kpis = ''.join(f'<div class="kpi"><span>{e(label)}</span><b>{"—" if v is None else e(str(v))}</b></div>' for label, v in snapshot(key))
    body = (f'<p><a href="/office">← المكتب الافتراضي</a></p><div class="staff-heading">{portrait_markup(key)}'
            f'<div><h1>{d["icon"]} {e(d["manager"])}</h1><div class="staff-name">{e(d.get("person", ""))}</div></div></div>'
            f'<p class="muted">{e(d["role"])}</p><div class="grid"><div class="card"><h2>أرقام القسم الآن</h2>{kpis}</div>'
            f'<div class="card"><h2>اكتب لمدير القسم</h2><form method="post" action="/office/{key}">'
            f'<input type="hidden" name="csrf" value="{e(session.get("csrf") or "")}">'
            '<textarea name="text" required placeholder="مثال: وش المتأخر عندك اليوم؟"></textarea>'
            '<button class="btn">إرسال</button></form><p class="muted">الرد قد يأخذ حتى دقيقة. الإجراءات التي ترسل خارج الشركة '
            'تُجهز برمز وتُؤكد بـ«نفذ» من واتساب.</p></div></div>'
            f'<h2>المحادثة</h2>{msgs or "<p class=muted>لا توجد رسائل بعد.</p>"}')
    return _page(d['manager'], body)


KIND_AR = {'pdf': 'PDF', 'excel': 'إكسل', 'csv': 'جدول CSV', 'word': 'وورد', 'image': 'صورة'}


CONFIRM = re.compile(r'^\s*(?:نفذ|نفّذ)\s*[:،-]?\s*([0-9A-Fa-f]{6})\s*$')


def owner_chat():
    """The owner's WhatsApp chat with the agent (sender, conversation), so codes prepared from the office are the same
    codes he can confirm on WhatsApp, and statement PDFs reach him there. None when unknown."""
    import os
    owner = re.sub(r'\D', '', os.getenv('WHATSAPP_COMMAND_OWNER', ''))
    if not owner:
        return None
    try:
        with db() as c:
            if not c.execute("SELECT to_regclass('whatsapp_admin_audit') t").fetchone()['t']:
                return None
            cols = {r['column_name'] for r in c.execute('''SELECT column_name FROM information_schema.columns
                WHERE table_name='whatsapp_admin_audit' AND table_schema=current_schema()''').fetchall()}
            order = 'created_at DESC NULLS LAST' if 'created_at' in cols else ('id DESC' if 'id' in cols else 'ctid DESC')
            row = c.execute('''SELECT sender, conversation_id FROM whatsapp_admin_audit
                WHERE right(regexp_replace(sender, '\\D', '', 'g'), 9) = %s AND conversation_id IS NOT NULL ORDER BY ''' + order + ' LIMIT 1',
                            (owner[-9:],)).fetchone()  # «05…» and «9665…» are the same number (9 Dec 2026)
    except Exception as exc:
        print('OFFICE_OWNER_CHAT', type(exc).__name__, str(exc)[:160], flush=True)
        return None
    return (row['sender'], row['conversation_id']) if row else None


def confirm(c, code, chat):
    """«نفذ CODE» typed in the office: run the same prepared action as on WhatsApp (one use, not expired)."""
    from app import command_agent
    if not chat or tuple(chat) == tuple(command_agent.OFFICE_CHAT):
        from app import transport_desk
        chat = transport_desk.manager_chat(c) or chat  # the manager's WhatsApp chat holds the codes prepared for him
    if not chat:
        return 'لا أستطيع تنفيذ الرمز من هنا؛ اكتب «نفذ ' + code + '» على واتساب.'
    # The same number written as «+9665…» or «9665…» is one sender (9 Dec 2026: an office video code was refused).
    row = c.execute('''UPDATE whatsapp_voice_pending SET consumed=TRUE WHERE token=%s
        AND right(regexp_replace(sender,'\\D','','g'),9)=right(regexp_replace(%s,'\\D','','g'),9) AND NOT consumed
        AND expires_at>NOW() RETURNING command''', (code.upper(), str(chat[0]))).fetchone()
    if not row:
        return 'الرمز غير صحيح أو انتهت صلاحيته أو نُفذ من قبل.'
    command = row['command']
    if not command.startswith(command_agent.CONFIRM_PREFIX):
        return 'هذا الرمز لأمر يُنفذ من واتساب فقط؛ اكتب «نفذ ' + code + '» هناك.'
    return command_agent.execute_confirmed(c, command[len(command_agent.CONFIRM_PREFIX):])


MEETING_NOTE = ('[اجتماع الفريق: المالك يخاطب كل المدراء معًا. رد من زاوية قسمك فقط في 3 أسطر كحد أقصى، بالأرقام إن وجدت. '
                'إن لم يخص الطلب قسمك فاكتب سطرًا واحدًا: «لا شيء يخص قسمي». لا تجهّز إرسالًا أو تسجيلًا إلا إذا ذُكر قسمك أو اسمك صراحة.]\n')


def ask(key, text, author, manager=True, channel='المنصة', owner=None, attached=None, meeting=False, chat=None):
    """Run one request through the department manager (used by the web page). Returns the reply.
    owner = whose uploaded files ask_document reads; attached = (filename, kind) of a file sent with this message."""
    from app import command_agent, staff_documents
    from app.team import CONTEXT, ROLE
    past = conversation_history(key, author, 'اجتماع' if meeting else channel)
    prompt = text or ('اقرأ الملف ولخص لي أهم ما فيه.' if attached else '')
    if meeting:
        prompt = MEETING_NOTE + prompt
    if attached:
        prompt += (
            f"\n\n[أرفق المالك الآن ملف «{attached[0]}» ({KIND_AR.get(attached[1], attached[1])}). اقرأه بأداة ask_document قبل الرد. "
            'لا تسجل أو ترسل شيئًا بناءً عليه إلا إذا طلب ذلك صراحة.]')
    role = ROLE.set({'name': author, 'manager': manager})
    ctx = CONTEXT.set({'history': past})
    office_scope = scope(key)
    office_scope['history'] = past
    if meeting:
        office_scope['system'] += '\n' + MEETING_NOTE
    scope_token = command_agent.OFFICE.set(office_scope)
    doc_token = staff_documents.SENDER.set(owner) if owner else None
    chat = chat or (owner_chat() if channel == 'المنصة' else None)
    chat_token = command_agent.CHAT.set(chat) if chat else None
    try:
        with db() as c:
            code = CONFIRM.match(text or '') if not attached else None
            reply = (confirm(c, code.group(1), chat or command_agent.OFFICE_CHAT) if code and manager
                     else command_agent.run_agent(c, prompt))
    finally:
        if chat_token is not None:
            command_agent.CHAT.reset(chat_token)
        if doc_token is not None:
            staff_documents.SENDER.reset(doc_token)
        command_agent.OFFICE.reset(scope_token)
        CONTEXT.reset(ctx)
        ROLE.reset(role)
    reply = reply or 'تعذر الحصول على رد الآن؛ أعد المحاولة بعد قليل.'
    log(key, 'اجتماع' if meeting else channel, author, (f'📎 {attached[0]}\n' if attached else '') + (text or ''), reply)
    return reply


def office_owner(session):
    return 'office:' + str(session.get('user_id') or session.get('email') or 'admin')


@router.post('/office/{key}')
async def department_post(key: str, request: Request):
    from starlette.concurrency import run_in_threadpool
    from app.social_publishing import csrf
    session = _admin(request)
    if key not in DEPARTMENTS:
        raise HTTPException(404, 'قسم غير موجود')
    data = {k: v[0] for k, v in parse_qs((await request.body()).decode()).items()}
    csrf(session, data)
    text = str(data.get('text') or '').strip()[:2000]
    if text:
        await run_in_threadpool(ask, key, text, session.get('name') or session.get('email') or 'المدير')
    return RedirectResponse(f'/office/{key}', 303)
