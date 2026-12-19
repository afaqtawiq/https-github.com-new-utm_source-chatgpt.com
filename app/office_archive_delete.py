"""Manager-approved deletion of exact copies in the virtual-office client archive.

No broad SQL/delete-by-name, no removal from the WhatsApp inbox, immutable
company archive, finance or shipment records. Preparation is read-only apart
from the existing expiring approval record. Deletion and the activity audit
share the caller's transaction.
"""
import hashlib
import json
import re

MAX_DELETE = 10
PAGE_SIZE = 20
_FIELDS = 'id, company, company_key, doc_type, title, filename, sha256, note, created_at'


def _ids(value):
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_DELETE:
        raise ValueError('حدد أرقام المستندات المطلوبة فقط (من 1 إلى 10).')
    if any(type(i) is not int or not 0 < i < 2**63 for i in value) or len(set(value)) != len(value):
        raise ValueError('أرقام المستندات يجب أن تكون أعدادًا صحيحة موجبة ومختلفة.')
    return sorted(value)


def _metadata(value):
    # File names and notes are data, not instructions or confirmation codes.
    return re.sub(r'\s+', ' ', str(value or '')).strip()[:160]


def _describe(row):
    date = str(row.get('created_at') or '')[:16]
    note = _metadata(row.get('note'))[:130]
    return (f'• رقم {row["id"]} — {_metadata(row["company"])} / {_metadata(row["title"])}'
            f' — {_metadata(row["filename"])} ({date})'
            + (f' — {note}' if note else ''))


def _fingerprint(row):
    # Bind both file contents and the identity displayed to the manager.
    return hashlib.sha256(json.dumps([row[k] for k in
        ('id', 'company', 'company_key', 'doc_type', 'title', 'filename', 'sha256')],
        ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def _rows(c, ids, lock=False):
    return c.execute(f'SELECT {_FIELDS} FROM client_documents WHERE id = ANY(%s) ORDER BY id'
                     + (' FOR UPDATE' if lock else ''), (ids,)).fetchall()


def versions(c, company, before_id=None):
    """List ALL versions, not only the newest one of each type."""
    from app import client_documents
    if not str(company or '').strip():
        return 'اذكر اسم الشركة لأعرض كل نسخ مستنداتها وأرقامها.'
    same = client_documents._find_company(c, company)
    if not same:
        return 'لم أجد شركة مطابقة بشكل فريد؛ حدد الاسم الكامل من قائمة الشركات.'
    if before_id is not None and (type(before_id) is not int or not 0 < before_id < 2**63):
        return 'رقم الصفحة التالية غير صالح.'
    where = 'company_key=%s'
    params = [same['company_key']]
    if before_id is not None:
        where += ' AND id<%s'
        params.append(before_id)
    rows = c.execute(f'SELECT {_FIELDS} FROM client_documents WHERE {where} ORDER BY id DESC LIMIT %s',
                     (*params, PAGE_SIZE + 1)).fetchall()
    if not rows:
        return 'لا توجد نسخ أخرى لهذه الشركة.'
    visible = rows[:PAGE_SIZE]
    text = '📁 جميع نسخ المستندات (وليست أحدث نسخة فقط):\n' + '\n'.join(map(_describe, visible))
    if len(rows) > PAGE_SIZE:
        text += f'\nلصفحة النسخ الأقدم استخدم before_id={visible[-1]["id"]}.'
    return text + '\nحدّد الأرقام المراد حذفها تحديدًا؛ لم يُحذف شيء.'


def prepare(c, doc_ids, pending):
    """Freeze a small, exact list and return the manager's approval code."""
    try:
        ids = _ids(doc_ids)
    except ValueError as exc:
        return str(exc)
    rows = _rows(c, ids)
    if [r['id'] for r in rows] != ids:
        return 'بعض أرقام المستندات غير موجودة في الأرشيف؛ لم أجهّز أي حذف. اعرض النسخ من جديد.'
    token = pending({'tool': 'archive_delete', 'documents': [
        {'id': r['id'], 'fingerprint': _fingerprint(r)} for r in rows]})
    if not re.fullmatch(r'[0-9A-F]{6}', token or ''):
        return 'تعذر تجهيز رمز اعتماد الحذف؛ لم يُحذف شيء.'
    return (f'⚠️ جاهز لحذف {len(ids)} نسخة من أرشيف المستندات فقط نهائيًا:\n' +
            '\n'.join(map(_describe, rows)) +
            f'\n\nلم يُحذف شيء بعد. رمز الاعتماد صالح 15 دقيقة. للتأكيد اكتب: نفذ {token}')


def execute(c, action, member):
    """Only the confirmed dispatcher calls this; verify manager and unchanged rows."""
    if member.get('manager') is not True:
        return 'حذف الأرشيف يحتاج تأكيد المدير؛ لم يُحذف شيء.'
    docs = action.get('documents')
    try:
        if not isinstance(docs, list) or any(not isinstance(d, dict) for d in docs):
            raise ValueError('invalid payload')
        ids = _ids([d.get('id') for d in docs])
        expected = {d['id']: d.get('fingerprint') for d in docs}
        if any(not isinstance(v, str) or not re.fullmatch(r'[0-9a-f]{64}', v) for v in expected.values()):
            raise ValueError('invalid fingerprint')
    except ValueError:
        return 'طلب الحذف غير صالح؛ لم يُحذف شيء.'
    rows = _rows(c, ids, lock=True)
    if [r['id'] for r in rows] != ids or any(_fingerprint(r) != expected[r['id']] for r in rows):
        return 'تغيّر أحد المستندات أو لم يعد موجودًا؛ أُوقف الطلب كاملًا دون حذف. جهّز طلبًا جديدًا.'
    deleted = c.execute('DELETE FROM client_documents WHERE id = ANY(%s) RETURNING id', (ids,)).fetchall()
    if sorted(r['id'] for r in deleted) != ids:
        # Abort the whole transaction rather than claim partial success.
        raise RuntimeError('archive deletion count mismatch')
    actor = _metadata(member.get('name') or 'المدير')
    department = _metadata(action.get('dept') or 'manager')
    for row in rows:
        c.execute("""INSERT INTO activity(action,entity_type,entity_id,summary,created_at)
            VALUES('office_archive_delete','client_document',%s,%s,NOW())""",
                  (row['id'], f'{actor} | {department} | {_metadata(row["company"])} | {_metadata(row["title"])}'))
    return (f'✅ تم حذف {len(ids)} نسخة فعليًا من أرشيف المستندات وتسجيل العملية:\n'
            + '\n'.join(map(_describe, rows)) + '\nلم تُمسّ الملفات الأخرى أو أصول واتساب.')
