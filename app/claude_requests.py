"""طلبات التعديل إلى كلود (قرار المالك 23 ديسمبر 2026).

«عايز مديرة المكتب هي التي ترفع طلب التعديل من الموظفين في افاق طويق الي كلود»
هند (الإدارة) ترفع طلبات الموظفين — تعديل أداة، نقص صلاحية، خطأ متكرر، مهمة يعجز عنها القسم —
إلى قائمة يقرأها كلود من مهمة مجدولة عبر رابط محمي بمفتاح CLAUDE_QUEUE_KEY، وينفذها ويكتب النتيجة.
لا شيء هنا يرسل لعميل أو يغيّر الوكيل؛ التعديل نفسه يصل المالك PR ولا يُدمج إلا بموافقته."""
import hmac
import os

from fastapi import APIRouter, HTTPException, Request

from app.storage import db, utcnow

router = APIRouter()
STATUSES = ('open', 'in_progress', 'needs_owner', 'done', 'rejected')
STATUS_AR = {'open': 'جديد', 'in_progress': 'قيد التنفيذ', 'needs_owner': 'ينتظر المالك', 'done': 'تم', 'rejected': 'مرفوض'}
URGENCY = ('عادي', 'عاجل')


def init():
    with db() as c:
        c.execute('''CREATE TABLE IF NOT EXISTS claude_requests(id BIGSERIAL PRIMARY KEY, department TEXT NOT NULL DEFAULT '',
            employee TEXT NOT NULL DEFAULT '', title TEXT NOT NULL, details TEXT NOT NULL DEFAULT '', urgency TEXT NOT NULL DEFAULT 'عادي',
            status TEXT NOT NULL DEFAULT 'open', result TEXT NOT NULL DEFAULT '', raised_by TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMPTZ NOT NULL, updated_at TIMESTAMPTZ NOT NULL)''')


def create(title, details='', department='', employee='', urgency='عادي', raised_by='هند'):
    title = ' '.join(str(title or '').split())[:200]
    if not title:
        return None
    urgency = urgency if urgency in URGENCY else 'عادي'
    now = utcnow()
    with db() as c:
        row = c.execute('''INSERT INTO claude_requests(department, employee, title, details, urgency, raised_by, created_at, updated_at)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id''',
                        (str(department or '')[:80], str(employee or '')[:80], title, str(details or '')[:4000], urgency,
                         str(raised_by or '')[:80], now, now)).fetchone()
    return row['id']


def rows(statuses=None, limit=30):
    statuses = tuple(statuses or STATUSES)
    with db() as c:
        return c.execute('''SELECT * FROM claude_requests WHERE status = ANY(%s)
            ORDER BY (urgency='عاجل') DESC, id LIMIT %s''', (list(statuses), limit)).fetchall()


def update(rid, status=None, result=None):
    if status and status not in STATUSES:
        return False
    with db() as c:
        row = c.execute('''UPDATE claude_requests SET status=COALESCE(%s, status), result=COALESCE(%s, result), updated_at=%s
            WHERE id=%s RETURNING id''', (status, None if result is None else str(result)[:4000], utcnow(), int(rid))).fetchone()
    return bool(row)


def text(statuses=None):
    items = rows(statuses)
    if not items:
        return 'ما فيه طلبات مرفوعة لكلود.'
    out = ['🤖 طلبات التعديل المرفوعة لكلود:']
    for r in items:
        who = ' — '.join(x for x in (r['department'], r['employee']) if x)
        line = f"#{r['id']} [{STATUS_AR.get(r['status'], r['status'])}{' · عاجل' if r['urgency'] == 'عاجل' else ''}] {r['title']}"
        out.append(line + (f' ({who})' if who else ''))
        if r['result']:
            out.append('   ↳ ' + r['result'][:300])
    return '\n'.join(out)


def _key_ok(request: Request, write=False):
    """The queue key, or the owner's logged-in office session (with its CSRF token for writes)."""
    key = os.getenv('CLAUDE_QUEUE_KEY', '')
    got = request.headers.get('x-claude-key', '')
    if key and got and hmac.compare_digest(key, got):
        return
    try:
        from app.virtual_office import _admin
        session = _admin(request)
    except Exception:
        raise HTTPException(403, 'forbidden')
    if write:
        expected = (session or {}).get('csrf') or ''
        if not expected or not hmac.compare_digest(request.headers.get('x-csrf-token', ''), expected):
            raise HTTPException(403, 'forbidden')


@router.get('/api/claude-queue')
def queue(request: Request):
    _key_ok(request)
    return {'requests': [{k: (v.isoformat() if hasattr(v, 'isoformat') else v) for k, v in dict(r).items()}
                         for r in rows(('open', 'in_progress'))]}


@router.post('/api/claude-queue/{rid}')
async def queue_update(rid: int, request: Request):
    _key_ok(request, write=True)
    body = await request.json()
    if not update(rid, body.get('status'), body.get('result')):
        raise HTTPException(400, 'bad request')
    return {'ok': True}
