"""تسويق وكالة الشدريسي للسفر والسياحة — انتقل من وكيل شواهد إلى أمجد في وكيل آفاق (قرار المالك 23 ديسمبر 2026:
«نقل التسويق لامجد»، والنشر التلقائي مستمر).

بوستران يوميًا (13:40 و21:40 بتوقيت الرياض) على صفحة فيسبوك Shawahid Alhadaf وحساب إنستغرام المربوطين في حساب Zernio
الخاص بالوكالة، موجّهة للسودانيين داخل السودان وفي المهجر. البوستر يُرسم هنا بخط عربي سليم (بدون توليد صور)، بدون أسعار
ولا وعود بمواعيد أو قبول تأشيرات.

يعمل فقط مع SHADRISI_POSTER=1 وENABLE_EXTERNAL_ACTIONS=1 ومفتاح SHADRISI_ZERNIO_API_KEY (يضيفه المالك بنفسه في Railway).
كل خانة تُحجز قبل أي اتصال بالمزوّد ولا تُعاد أبدًا: لا نشر مكرر حتى لو تعطل الخادم في منتصف النشر.
شغّل SHADRISI_POSTER=1 فقط بعد إيقاف النشر في وكيل شواهد، حتى لا تُنشر البوسترات من الجهتين.
"""
import asyncio
import datetime as dt
import io
import json
import os

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response
from PIL import Image, ImageDraw
from starlette.concurrency import run_in_threadpool

from app.daily_poster import GOLD, GOLD2, MUTED, NAVY, RAQM, base_url, decor, font, gradient, put
from app.social_zernio import RIYADH, PublishingError, identifier, provider_request
from app.storage import db, one, utcnow

router = APIRouter()
SLOTS = ((13, 40), (21, 40))
PHONE = '+249 961 047 266'
EMAIL = 'Shedrec8@gmail.com'
NAME = 'وكالة الشدريسي للسفر والسياحة'
TAGLINE = 'وكالتك السودانية أينما كنت'
TAGS = '#السودان #السودانيين_في_الخارج #سفر #عمرة #تأشيرات #وكالة_الشدريسي'
ANGLES = [
    {'head': 'تذاكر طيران', 'sub': 'من وإلى السودان بأنسب المسارات',
     'points': ['نبحث لك عن المسار الأنسب', 'حجز للأفراد والعائلات', 'متابعة معك حتى موعد الرحلة']},
    {'head': 'زيارة الأهل', 'sub': 'نرتّب رحلتك للسودان كاملة',
     'points': ['تذكرة الطيران', 'ترتيب السفر للعائلة كلها', 'متابعة قبل السفر وأثناءه']},
    {'head': 'العمرة', 'sub': 'للسودانيين المقيمين في السعودية والخليج',
     'points': ['ترتيب الرحلة والسكن', 'خدمة شخصية من البداية للنهاية', 'برامج للأفراد والعائلات']},
    {'head': 'التأشيرات', 'sub': 'لحاملي الجواز السوداني',
     'points': ['نجهّز ملفك بالمستندات المطلوبة', 'نتابع الطلب معك خطوة بخطوة', 'نوضّح الاشتراطات قبل التقديم']},
    {'head': 'لمّ شمل الأسرة', 'sub': 'زيارة الوالدين والأهل لبلد إقامتك',
     'points': ['ترتيب الزيارة العائلية', 'تجهيز المستندات', 'حجز التذاكر والمتابعة']},
    {'head': 'تأمين السفر', 'sub': 'يحميك ويحمي أسرتك أثناء الرحلة',
     'points': ['تأمين للأفراد والعائلات', 'مناسب للزيارة والسياحة', 'إصدار سريع قبل السفر']},
    {'head': 'باقات سياحية', 'sub': 'للسودانيين في الخليج وأوروبا',
     'points': ['برامج عائلية', 'طيران وسكن وتنقلات', 'تنسيق كامل للرحلة']},
    {'head': 'سفر العلاج والدراسة', 'sub': 'سكن قريب من المستشفيات والجامعات',
     'points': ['حجز فنادق مناسبة', 'تذاكر الطيران', 'متابعة شخصية طوال الرحلة']},
    {'head': 'سفر الطلاب', 'sub': 'للدراسة في الخارج',
     'points': ['تذاكر الطيران', 'ترتيب السكن', 'تجهيز ملف التأشيرة']},
    {'head': 'الحج والعمرة', 'sub': 'بخدمة شخصية من البداية للنهاية',
     'points': ['ترتيب الرحلة كاملة', 'متابعة قبل السفر وأثناءه', 'برامج تناسب الأسرة']},
    {'head': 'رحلات الصيف والعيد', 'sub': 'احجز بدري',
     'points': ['خيارات أكثر عند الحجز المبكر', 'رحلات للأهل والعائلة', 'نرتّب لك كل التفاصيل']},
    {'head': 'متابعة شخصية', 'sub': 'قبل السفر وأثناءه',
     'points': ['تواصل مباشر معنا', 'حلول لأي تغيير في الرحلة', TAGLINE]},
]


def enabled():
    return (os.getenv('SHADRISI_POSTER', '0') == '1' and os.getenv('ENABLE_EXTERNAL_ACTIONS', '0') == '1'
            and bool(os.getenv('SHADRISI_ZERNIO_API_KEY', '').strip()))


def angle_for(day, slot):
    return ANGLES[(day.toordinal() * len(SLOTS) + slot) % len(ANGLES)]


def caption(angle):
    lines = [f'✈️ {NAME} | {angle["head"]}', angle['sub'], '']
    lines += ['✔️ ' + p for p in angle['points']]
    lines += ['', 'اطلب عرض سعر مجاني وتواصل معنا:', f'📞 واتساب/اتصال: {PHONE}', f'✉️ {EMAIL}', '', TAGLINE, '', TAGS]
    return '\n'.join(lines)


def render(angle, size=(1080, 1080)):
    w, h = size
    img = decor(gradient(w, h))
    d = ImageDraw.Draw(img, 'RGBA')
    m = 70
    d.rounded_rectangle([m, 46, w - m, 176], radius=30, fill=(4, 14, 24, 220), outline=GOLD, width=3)
    put(d, NAME, (w // 2, 96), w - 2 * m - 60, 56, 'white')
    put(d, TAGLINE, (w // 2, 148), w - 2 * m - 60, 30, GOLD2, black=False)
    put(d, angle['head'], (w - m, 300), w - 2 * m, 104, 'white', anchor='rm')
    put(d, angle['sub'], (w - m, 400), w - 2 * m, 44, MUTED, anchor='rm', black=False)
    d.rectangle([w - m - 160, 452, w - m, 458], fill=GOLD)
    for i, point in enumerate(angle['points']):
        y = 530 + i * 96
        d.ellipse([w - m - 50, y - 25, w - m, y + 25], fill=GOLD)
        d.line([(w - m - 37, y), (w - m - 28, y + 10), (w - m - 13, y - 10)], fill=NAVY, width=6, joint='curve')
        put(d, point, (w - m - 72, y), w - 2 * m - 90, 42, 'white', anchor='rm', black=False)
    top = h - 226
    d.rounded_rectangle([m - 10, top, w - m + 10, h - 40], radius=30, fill=(4, 14, 24, 235), outline=GOLD, width=3)
    put(d, 'للحجز والاستفسار — واتساب / اتصال', (w // 2, top + 42), w - 2 * m - 60, 32, MUTED, black=False)
    ltr = {'direction': 'ltr'} if RAQM else {}  # the number must read left to right inside an Arabic poster
    d.text((w // 2, top + 100), PHONE, font=font(54, True), fill=GOLD2, anchor='mm', **ltr)
    d.text((w // 2, top + 156), EMAIL, font=font(34, False), fill='white', anchor='mm', **ltr)
    out = io.BytesIO()
    img.convert('RGB').save(out, 'JPEG', quality=92)
    return out.getvalue()


def init():
    with db() as c:
        c.execute('''CREATE TABLE IF NOT EXISTS shadrisi_posters(
            day DATE NOT NULL, slot INT NOT NULL, head TEXT NOT NULL, caption TEXT NOT NULL, image BYTEA,
            status TEXT NOT NULL, results_json TEXT NOT NULL DEFAULT '{}', created_at TIMESTAMPTZ NOT NULL,
            updated_at TIMESTAMPTZ NOT NULL, PRIMARY KEY(day, slot))''')


def media_url(day, slot):
    return f'{base_url()}/media/shadrisi-poster/{day.isoformat()}-{slot}.jpg'


@router.get('/media/shadrisi-poster/{name}')
def public_media(name: str):
    stem, _, ext = name.partition('.')
    day_s, _, slot_s = stem.rpartition('-')
    try:
        day, slot = dt.date.fromisoformat(day_s), int(slot_s)
    except ValueError:
        raise HTTPException(404)
    if ext != 'jpg':
        raise HTTPException(404)
    row = one('SELECT image FROM shadrisi_posters WHERE day=? AND slot=?', (day, slot))
    if not row or not row['image']:
        raise HTTPException(404)
    return Response(bytes(row['image']), media_type='image/jpeg', headers={'Cache-Control': 'public, max-age=86400'})


def due_slots(now=None):
    now = (now or dt.datetime.now(dt.timezone.utc)).astimezone(RIYADH)
    mins = now.hour * 60 + now.minute
    # Only within 3 hours of the slot: a late start or restart never fires a backlog of posters at once.
    return [(now.date(), i) for i, (hh, mm) in enumerate(SLOTS) if 0 <= mins - (hh * 60 + mm) < 180]


def claim(day, slot, angle, text):
    with db() as c:
        return bool(c.execute('''INSERT INTO shadrisi_posters(day,slot,head,caption,status,created_at,updated_at)
            VALUES(%s,%s,%s,%s,'rendering',%s,%s) ON CONFLICT DO NOTHING RETURNING day''',
            (day, slot, angle['head'], text, utcnow(), utcnow())).fetchone())


def accounts(key):
    """The agency's active Facebook page and Instagram account in its own Zernio workspace."""
    data = provider_request(key, 'GET', '/accounts')
    found = {}
    for a in data.get('accounts') or []:
        if isinstance(a, dict) and a.get('isActive') is True and a.get('platform') in ('facebook', 'instagram'):
            found.setdefault(a['platform'], identifier(a.get('_id')))
    if 'facebook' not in found:
        raise PublishingError('صفحة فيسبوك الوكالة غير متصلة في حساب Zernio الخاص بها.')
    return found


def publish(key, image_url, text, day, slot):
    acc = accounts(key)
    platforms = [{'platform': p, 'accountId': acc[p]} for p in ('facebook', 'instagram') if p in acc]
    payload = {'content': text[:2200], 'mediaItems': [{'type': 'image', 'url': image_url}], 'platforms': platforms,
               'publishNow': True, 'timezone': 'Asia/Riyadh', 'metadata': {'shadrisiPoster': f'{day.isoformat()}-{slot}'}}
    data = provider_request(key, 'POST', '/posts', payload=payload, request_id=f'shadrisi-{day.isoformat()}-{slot}')
    post = data.get('post') if isinstance(data.get('post'), dict) else data
    return {'status': 'published', 'post_id': str(post.get('_id') or post.get('id') or ''),
            'platforms': [p['platform'] for p in platforms]}


def run_slot(day, slot):
    angle = angle_for(day, slot)
    text = caption(angle)
    if not claim(day, slot, angle, text):
        return None
    image = render(angle)
    with db() as c:
        c.execute("UPDATE shadrisi_posters SET image=%s,status='publishing',updated_at=%s WHERE day=%s AND slot=%s",
                  (image, utcnow(), day, slot))
    try:
        result = publish(os.getenv('SHADRISI_ZERNIO_API_KEY', '').strip(), media_url(day, slot), text, day, slot)
        status = 'done'
    except Exception as exc:
        result, status = {'status': 'failed', 'error': str(exc)[:300]}, 'failed'
    with db() as c:
        c.execute('UPDATE shadrisi_posters SET status=%s,results_json=%s,updated_at=%s WHERE day=%s AND slot=%s',
                  (status, json.dumps(result, ensure_ascii=False), utcnow(), day, slot))
    return {'day': day.isoformat(), 'slot': slot, 'head': angle['head'], 'status': status}


def tick():
    init()
    return [r for r in (run_slot(d, s) for d, s in due_slots()) if r]


def status_text(limit=6):
    init()
    rows = []
    try:
        with db() as c:
            rows = c.execute('SELECT day,slot,head,status,results_json FROM shadrisi_posters ORDER BY day DESC, slot DESC LIMIT %s',
                             (limit,)).fetchall()
    except Exception:
        rows = []
    head = ('📣 تسويق الوكالة: بوستران يوميًا 13:40 و21:40 على فيسبوك وإنستغرام — '
            + ('مفعّل.' if enabled() else 'غير مفعّل بعد (يلزم مفتاح Zernio الخاص بالوكالة وتفعيل SHADRISI_POSTER بعد إيقاف النشر في شواهد).'))
    if not rows:
        return head + '\nلم يُنشر أي بوستر من وكيل آفاق بعد.'
    out = [head]
    for r in rows:
        err = json.loads(r['results_json'] or '{}').get('error', '')
        out.append(f'- {r["day"]} ({SLOTS[r["slot"]][0]}:{SLOTS[r["slot"]][1]:02d}) {r["head"]}: '
                   + {'done': 'نُشر', 'failed': 'فشل', 'publishing': 'قيد النشر', 'rendering': 'قيد التجهيز'}.get(r['status'], r['status'])
                   + (f' — {err}' if err else ''))
    return '\n'.join(out)


def register_worker(app):
    async def loop():
        await asyncio.sleep(120)
        while True:
            if enabled():
                try:
                    for r in await run_in_threadpool(tick):
                        print('SHADRISI_POSTER', r, flush=True)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    print('SHADRISI_POSTER_ERROR', type(exc).__name__, str(exc)[:200], flush=True)
            await asyncio.sleep(300)

    @app.on_event('startup')
    async def start():
        app.state.shadrisi_poster_worker = asyncio.create_task(loop())
