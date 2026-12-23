"""هند — مديرة المكتب: صاحبة كل ما يرد على واتساب الوكيل (…5873) — قرار المالك 23 ديسمبر 2026:
«اي شي يرد للواتساب ٧٣ يخص الشغل ... الان في مديرة هي المسؤولة عن كل ما يرد علي الواتساب وتوزيعو علي الموظفين
وتنفيذ المهمة والعودة لنا بالنتيجة».

التوزيع يبقى كما هو (office_inbox / group_dispatch يحددان القسم ويشغّلان موظفه)، ثم يمر الناتج على هند: تتأكد أن كل
موظف نفّذ فعلًا، تدفع من لم يكمل عبر ask_colleague، ترفع لكلود ما يحتاج تعديلًا (claude_request)، وتكتب للمالك
النتيجة في سطور قصيرة. رموز «نفذ» تُنقل كما هي حرفيًا. لا تُرسل هند شيئًا لعميل أو قروب."""
import re

NAME = 'هند — مديرة المكتب'
AUTHOR = 'هند مديرة المكتب (واتساب ٧٣)'
CODE = re.compile(r'نفذ\s+[A-F0-9]{6}')

PROMPT = ('وصل على واتساب الوكيل (…5873) ما يلي، ووزعته على الموظفين وهذه ردودهم:\n\n{work}\n\n'
          'أنتِ المسؤولة عن هذا الطلب حتى نهايته. تأكدي أن كل موظف نفّذ المطلوب فعلًا بأدواته (لا وعود). '
          'إن ناقص شيء فاطلبيه من الموظف المختص بـ ask_colleague الآن. وإن احتاج تعديلًا في أدوات المكتب فارفعيه بـ claude_request. '
          'ثم اكتبي للمالك تقريرًا قصيرًا: ماذا وصل، من نفّذ، النتيجة، وما ينتظر موافقته. '
          'انقلي كل رمز «نفذ XXXXXX» حرفيًا كما هو، ولا تخترعي رمزًا. لا ترسلي أي شيء لعميل أو قروب.')


def supervise(work):
    """Hind's checked report on one dispatched item; falls back to the departments' own notes."""
    import os
    work = str(work or '').strip()
    if not work or os.getenv('OFFICE_MANAGER_REVIEW', '1') == '0':
        return work
    try:
        from app import virtual_office
        report = str(virtual_office.ask('admin', PROMPT.format(work=work[:5000]), AUTHOR, manager=True,
                                        channel='واتساب الوكيل', chat=virtual_office.owner_chat()) or '').strip()
    except Exception as exc:
        print('OFFICE_MANAGER', type(exc).__name__, str(exc)[:120], flush=True)
        return work
    if not report:
        return work
    lost = [c for c in CODE.findall(work) if c not in report]  # an approval code must never disappear
    if lost:
        report += '\n' + '\n'.join(lost)
    return report
