"""Reem's interactive geographic market research. No Maps content is saved to CRM
or sent to the language model; the administrator explicitly runs each lookup.
"""
import os
from html import escape
from urllib.parse import urlencode, urlsplit

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

router = APIRouter()
PATH = '/reem-maps'
ORIGIN = 'https://gulf-logistics-ai-v7-production.up.railway.app'
SECTORS = ('مستوردي مواد البناء والسيراميك', 'مستوردي المواد الغذائية', 'تجار الجملة والموزعون',
           'المصانع', 'شركات الشحن الدولي', 'شركات النقل البري', 'المستودعات')
CITIES = ('الرياض', 'جدة', 'الدمام', 'الخبر', 'الجبيل', 'مكة', 'المدينة', 'القصيم', 'أبها')


def clean(value, maximum=100):
    return ' '.join(str(value or '').split())[:maximum]


def query_text(sector, area):
    return ' '.join(filter(None, (clean(sector), clean(area))))


def maps_url(query, place_id=''):
    params = {'api': 1, 'query': query}
    if place_id:
        params['query_place_id'] = place_id
    return 'https://www.google.com/maps/search/?' + urlencode(params)


def research_link(sector='', area=''):
    sector, area = clean(sector) or SECTORS[0], clean(area) or 'الرياض، السعودية'
    link = ORIGIN + PATH + '?' + urlencode({'sector': sector, 'area': area})
    return ('📍 رادار ريم الجغرافي — ' + sector + ' | ' + area +
            '\nافتحي صفحة البحث لتعرضي نتائج Google Maps الحية (إن كان المفتاح مربوطًا):\n' + link +
            '\nرابط Google Maps المباشر:\n' + maps_url(query_text(sector, area)) +
            '\nهذه معاينة بحث وليست قائمة عملاء تم تسجيلها. التحقق من الموقع الرسمي والتواصل المعتمد مسار مستقل.')


def configured_key():
    key = os.getenv('GOOGLE_MAPS_API_KEY', '').strip()
    if key:
        return key
    from app import carrier_tracking_api
    return ((carrier_tracking_api._conn('GOOGLE_MAPS') or {}).get('key') or '').strip()


def search_places(key, query):
    # Fixed Google endpoint, no alternate URL, no automatic pagination or retries.
    with httpx.Client(timeout=20, follow_redirects=False) as client:
        response = client.post('https://places.googleapis.com/v1/places:searchText',
            headers={'X-Goog-Api-Key': key, 'X-Goog-FieldMask':
                     'places.id,places.displayName,places.formattedAddress,places.websiteUri,places.businessStatus'},
            json={'textQuery': query, 'languageCode': 'ar', 'pageSize': 10})
        if response.status_code != 200:
            raise ValueError('تعذر اتصال Places API (HTTP ' + str(response.status_code) + ')')
        return [p for p in response.json().get('places', [])[:10]
                if isinstance(p, dict) and p.get('id') and p.get('businessStatus') != 'CLOSED_PERMANENTLY']


def website_url(value):
    try:
        p = urlsplit(str(value or ''))
        if p.scheme in ('https', 'http') and p.hostname and not p.username and not p.password:
            return str(value)
    except ValueError:
        pass
    return ''


def render(session, sector='', area='', results=None, note=''):
    from app.social_content import page
    from app.social_publishing import hidden_csrf
    sector = clean(sector) or SECTORS[0]
    area = clean(area) or 'الرياض، السعودية'
    e = lambda value: escape(str(value or ''), quote=True)
    try:
        enabled = bool(configured_key())
    except Exception:
        enabled = False
    suggestions = ''.join('<option value="' + e(s) + '"></option>' for s in SECTORS)
    cities = ''.join('<option value="' + e(c) + '"></option>' for c in CITIES)
    body = ('<div class="hero"><a href="/office">← المكتب الافتراضي</a><h1>ريم — رادار Google Maps</h1>'
            '<p>استكشف منشآت جديدة حسب النشاط والمدينة، ثم تحقق من بياناتها من موقع الشركة الرسمي قبل التأهيل.</p></div>'
            '<div class="card"><p>' + ('✅ مفتاح Places محفوظ؛ يلزم نجاح الطلب للتأكد من الاتصال.' if enabled else
            '⚠️ لم يتم ربط مفتاح Places بعد. البحث المباشر في خرائط Google متاح. '
            '<a href="/settings/tracking">إعداد مفتاح Google Maps المشفر</a>') + '</p>'
            '<form method="post" action="' + PATH + '">' + hidden_csrf(session) +
            '<label>القطاع أو النشاط<input name="sector" list="reem-sectors" maxlength="100" value="' + e(sector) +
            '" required><datalist id="reem-sectors">' + suggestions + '</datalist></label>'
            '<label>المدينة أو الحي والدولة<input name="area" list="reem-cities" maxlength="100" value="' + e(area) +
            '" required><datalist id="reem-cities">' + cities + '</datalist></label>'
            '<button class="btn" ' + ('' if enabled else 'disabled') +
            '>عرض حتى 10 نتائج حية عبر Places API</button> '
            '<button class="btn" name="mode" value="direct">فتح البحث في Google Maps</button></form>'
            '<p class="muted">الطلب البرمجي قد يُحسب ضمن فاتورة Google. لا تُحفظ نتائج الخرائط كقائمة عملاء ولا يُرسل أي تواصل.</p></div>')
    if note:
        body += '<div class="card" role="status">' + e(note) + '</div>'
    if results is not None:
        body += '<div class="card"><h2>نتائج البحث الحية</h2><p translate="no">Google Maps</p><p>النتائج المعروضة: ' + str(len(results)) + '</p>'
        for p in results:
            name = (p.get('displayName') or {}).get('text') or 'منشأة'
            url = e(maps_url(name, p['id']))
            site = website_url(p.get('websiteUri'))
            body += ('<div style="padding:12px 0;border-bottom:1px solid var(--line)"><b>' + e(name) +
                     '</b><p>' + e(p.get('formattedAddress')) + '</p><a href="' + url +
                     '" target="_blank" rel="noopener noreferrer">عرض في Google Maps</a>' +
                     (' · <a href="' + e(site) + '" target="_blank" rel="noopener noreferrer">موقع الشركة</a>' if site else '') + '</div>')
        body += '</div>'
    return HTMLResponse(page(body), headers={'Cache-Control':'no-store', 'Referrer-Policy':'no-referrer'})


@router.get(PATH, response_class=HTMLResponse)
def get_page(request: Request, sector: str = '', area: str = ''):
    from app.carrier_tracking_api import _admin
    return render(_admin(request), sector, area)


@router.post(PATH, response_class=HTMLResponse)
async def post_search(request: Request):
    from app.carrier_tracking_api import _admin
    from app.social_publishing import csrf
    session = _admin(request)
    form = await request.form()
    csrf(session, form)
    sector, area = clean(form.get('sector')), clean(form.get('area'))
    if not sector or not area:
        return render(session, sector, area, note='حدد النشاط والمنطقة قبل البحث.')
    if form.get('mode') == 'direct':
        return RedirectResponse(maps_url(query_text(sector, area)), status_code=303, headers={'Referrer-Policy':'no-referrer'})
    try:
        key = await run_in_threadpool(configured_key)
        if not key:
            return render(session, sector, area, note='اربط المفتاح أولًا أو استخدم البحث المباشر.')
        results = await run_in_threadpool(search_places, key, query_text(sector, area))
    except ValueError as exc:
        return render(session, sector, area, note=str(exc) if str(exc).startswith('تعذر اتصال Places API') else 'تعذر قراءة نتائج Google.')
    except Exception:
        return render(session, sector, area, note='تعذر الاتصال الآن؛ استخدم رابط البحث المباشر.')
    return render(session, sector, area, results=results)
