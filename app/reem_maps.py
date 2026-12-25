"""Reem's interactive GCC market research. Maps results are displayed on demand,
not persisted in CRM or sent to the language model. No automatic bulk requests.
"""
import os
from html import escape
from urllib.parse import urlencode, urlsplit

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from starlette.concurrency import run_in_threadpool

router = APIRouter()
PATH = '/reem-maps'
ORIGIN = 'https://gulf-logistics-ai-v7-production.up.railway.app'
COUNTRIES = ('السعودية', 'الإمارات', 'الكويت', 'قطر', 'البحرين', 'عُمان')
SECTORS = ('شركات الشحن البري', 'شركات النقل والخدمات اللوجستية',
           'شركات الاستيراد', 'شركات التصدير')
COUNTRY_ALIASES = {'السعودية': ('السعودية', 'saudi arabia', 'ksa'),
                   'الإمارات': ('الإمارات', 'الامارات', 'uae', 'united arab emirates'),
                   'الكويت': ('الكويت', 'kuwait'), 'قطر': ('قطر', 'qatar'),
                   'البحرين': ('البحرين', 'bahrain'), 'عُمان': ('عُمان', 'عمان', 'oman')}
ALL_VALUES = {'all', 'الكل', 'كل الدول', 'كل القطاعات', 'جميع القطاعات', 'كل دول الخليج',
              'دول الخليج', 'الخليج', 'مجلس التعاون', 'دول مجلس التعاون', 'جميع دول الخليج', 'gcc'}


def clean(value, maximum=100):
    return ' '.join(str(value or '').split())[:maximum]


def options(sector='', country='', area=''):
    sector, country, area = clean(sector), clean(country), clean(area)
    if (sector.lower() in ALL_VALUES or sector in ('جميع الأنشطة', 'كل الأنشطة') or
        all(term in sector for term in ('الشحن', 'النقل', 'الاستيراد', 'التصدير'))):
        sector = ''
    if country.lower() in ALL_VALUES:
        country = ''
    if area.lower() in ALL_VALUES:
        area = ''
    # Retain compatibility with old office links that supplied a location as "area".
    country_in = country or area
    matches = [c for c, names in COUNTRY_ALIASES.items()
               if any(n in country_in.lower() for n in names)]
    country = matches[0] if len(matches) == 1 else ''
    if area and (area == country or area.lower() in COUNTRY_ALIASES.get(country, ())):
        area = ''
    return sector, country, area


def query_text(sector, country, area=''):
    return ' '.join(filter(None, (clean(sector), clean(area), clean(country))))


def search_queries(sector='', country='', area=''):
    sector, country, area = options(sector, country, area)
    return [(c, s, query_text(s, c, area))
            for c in ((country,) if country else COUNTRIES)
            for s in ((sector,) if sector else SECTORS)]


def maps_url(query, place_id=''):
    params = {'api': 1, 'query': query}
    if place_id:
        params['query_place_id'] = place_id
    return 'https://www.google.com/maps/search/?' + urlencode(params)


def research_link(sector='', area='', country=''):
    sector, country, area = options(sector, country, area)
    link = ORIGIN + PATH + '?' + urlencode({'sector': sector, 'country': country, 'area': area})
    queries = search_queries(sector, country, area)
    output = ('📍 رادار ريم لدول الخليج — ' + (sector or 'الشحن البري والنقل والاستيراد والتصدير') +
              ' | ' + (country or 'دول مجلس التعاون الست') + ((' — ' + area) if area else '') +
              '\n' + str(len(queries)) + ' مسارات بحث جاهزة؛ افتح الرادار واختر أي مسار حتى دون مفتاح Places:\n' + link)
    if len(queries) == 1:
        output += '\nرابط Google Maps المباشر:\n' + maps_url(queries[0][2])
    return output + '\nهذه مسارات اكتشاف وليست قائمة شاملة أو عملاء مسجلين. يلزم التحقق المستقل قبل التأهيل.'


def configured_key():
    key = os.getenv('GOOGLE_MAPS_API_KEY', '').strip()
    if key:
        return key
    from app import carrier_tracking_api
    return ((carrier_tracking_api._conn('GOOGLE_MAPS') or {}).get('key') or '').strip()


def search_places(key, query):
    # One request per explicit administrator click; not an automated crawl.
    with httpx.Client(timeout=20, follow_redirects=False) as client:
        response = client.post('https://places.googleapis.com/v1/places:searchText',
            headers={'X-Goog-Api-Key': key, 'X-Goog-FieldMask':
                     'places.id,places.displayName,places.formattedAddress,places.websiteUri,places.businessStatus'},
            json={'textQuery': query, 'languageCode': 'ar', 'pageSize': 20})
        if response.status_code != 200:
            raise ValueError('تعذر اتصال Places API (HTTP ' + str(response.status_code) + ')')
        return [p for p in response.json().get('places', [])[:20]
                if isinstance(p, dict) and p.get('id') and p.get('businessStatus') != 'CLOSED_PERMANENTLY']


def website_url(value):
    try:
        p = urlsplit(str(value or ''))
        if p.scheme in ('https', 'http') and p.hostname and not p.username and not p.password:
            return str(value)
    except ValueError:
        pass
    return ''


def render(session, sector='', country='', area='', results=None, note='', result_query=''):
    from app.social_content import page
    from app.social_publishing import hidden_csrf
    sector, country, area = options(sector, country, area)
    e = lambda value: escape(str(value or ''), quote=True)
    try:
        enabled = bool(configured_key())
    except Exception:
        enabled = False
    selected = lambda value, current: ' selected' if value == current else ''
    countries = '<option value="">جميع دول الخليج (6)</option>' + ''.join(
        '<option value="' + e(c) + '"' + selected(c, country) + '>' + e(c) + '</option>' for c in COUNTRIES)
    sectors = '<option value="">جميع القطاعات (4)</option>' + ''.join(
        '<option value="' + e(s) + '"' + selected(s, sector) + '>' + e(s) + '</option>'
        for s in SECTORS + ((sector,) if sector and sector not in SECTORS else ()))
    queries = search_queries(sector, country, area)
    css = ('<style>.reem-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(250px,1fr));gap:12px}'
           '.reem-country{border:1px solid #3b6177;border-radius:14px;padding:16px;min-width:0}'
           '.reem-scope{color:#d1e6f4}.reem-filter{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:12px;align-items:end}'
           '.reem-row{padding:12px 0;border-top:1px solid #345064}.reem-row p{margin:0 0 8px;font-weight:600}'
           '.reem-row .btn{display:inline-block;margin:3px 0;padding:8px 12px;font-size:14px;white-space:normal}'
           '.reem-row form{display:inline;margin:0}.reem-map-link{color:#c9e8ff;text-decoration:underline}'
           '.reem-row button:disabled{opacity:.55;cursor:not-allowed}.reem-row:focus-within{outline-offset:3px}'
           '@media(max-width:480px){.reem-grid,.reem-filter{grid-template-columns:1fr}}</style>')
    body = (css + '<div class="hero"><a class="reem-map-link" href="/office">← المكتب الافتراضي</a>'
            '<h1>ريم — رادار أسواق الخليج</h1><p>الشحن البري والنقل والخدمات اللوجستية والاستيراد والتصدير.</p>'
            '<p class="reem-scope"><b>' + str(len(set(q[0] for q in queries))) + ' دول</b> · <b>' +
            str(len(queries)) + ' مسار بحث جغرافي</b></p></div>'
            '<div class="card"><p>' + ('✅ مفتاح Places محفوظ. اطلب النتائج الحية لكل مسار عند الحاجة.' if enabled else
            '⚠️ مفتاح Places غير مربوط. جميع روابط البحث المباشر في Google Maps تعمل دون مفتاح. '
            '<a class="reem-map-link" href="/settings/tracking">إعداد المفتاح</a>') + '</p>'
            '<form method="get" action="' + PATH + '"><div class="reem-filter">'
            '<label>الدولة (اختياري)<select name="country">' + countries + '</select></label>'
            '<label>القطاع (اختياري)<select name="sector">' + sectors + '</select></label>'
            '<label>مدينة أو حي (اختياري)<input name="area" maxlength="100" value="' + e(area) +
            '" placeholder="اتركه فارغًا للبحث على مستوى الدولة"></label>'
            '<button class="btn">تطبيق التصفية</button></div></form>'
            '<p><a class="reem-map-link" href="' + PATH + '">عرض جميع دول الخليج والقطاعات</a></p>'
            '<p class="muted">النتائج الحية: حتى 20 منشأة لكل طلب صريح (قد يكون مدفوعًا). '
            'الروابط المباشرة تفتح نتائج الخرائط المتاحة بدون هذا الحد البرمجي. لا يوجد ضمان لشمول جميع الشركات.</p></div>')
    if note:
        body += '<div class="card" role="status">' + e(note) + '</div>'
    if results is not None:
        body += '<div class="card"><h2>نتائج البحث الحية — ' + e(result_query) + '</h2><p translate="no">Google Maps</p><p>النتائج المعروضة: ' + str(len(results)) + '</p>'
        for p in results:
            name = (p.get('displayName') or {}).get('text') or 'منشأة'
            url = e(maps_url(name, p['id']))
            site = website_url(p.get('websiteUri'))
            body += ('<div class="reem-row"><b>' + e(name) + '</b><p>' + e(p.get('formattedAddress')) +
                     '</p><a class="reem-map-link" href="' + url + '" target="_blank" rel="noopener noreferrer">عرض في Google Maps</a>' +
                     (' · <a class="reem-map-link" href="' + e(site) + '" target="_blank" rel="noopener noreferrer">موقع الشركة</a>' if site else '') + '</div>')
        body += '</div>'
    body += '<div class="card"><h2>مسارات البحث حسب الدولة</h2><div class="reem-grid">'
    for c in dict.fromkeys(q[0] for q in queries):
        body += '<section class="reem-country"><h3>' + e(c) + '</h3>'
        for _, s, q in (x for x in queries if x[0] == c):
            body += ('<div class="reem-row"><p>' + e(s) + '</p><a class="btn" href="' + e(maps_url(q)) +
                     '" target="_blank" rel="noopener noreferrer">فتح في Google Maps</a>')
            if enabled:
                body += (' <form method="post" action="' + PATH + '">' + hidden_csrf(session) +
                         '<input type="hidden" name="country" value="' + e(c) + '">'
                         '<input type="hidden" name="sector" value="' + e(s) + '">'
                         '<input type="hidden" name="area" value="' + e(area) + '">'
                         '<button class="btn">نتائج حية</button></form>')
            body += '</div>'
        body += '</section>'
    body += ('</div><p class="muted">راجع المواقع الرسمية للشركات للتحقق قبل التأهيل. لا يخزن الرادار محتوى خرائط Google '
             'في دليل العملاء ولا يرسل رسائل تلقائية.</p></div>')
    return HTMLResponse(page(body), headers={'Cache-Control':'no-store', 'Referrer-Policy':'no-referrer'})


@router.get(PATH, response_class=HTMLResponse)
def get_page(request: Request, sector: str = '', country: str = '', area: str = ''):
    from app.carrier_tracking_api import _admin
    return render(_admin(request), sector, country, area)


@router.post(PATH, response_class=HTMLResponse)
async def post_search(request: Request):
    from app.carrier_tracking_api import _admin
    from app.social_publishing import csrf
    session = _admin(request)
    form = await request.form()
    csrf(session, form)
    sector, country, area = options(form.get('sector'), form.get('country'), form.get('area'))
    queries = search_queries(sector, country, area)
    if len(queries) != 1:
        return render(session, sector, country, area, note='اختر مسارًا واحدًا لطلب النتائج الحية.')
    q = queries[0][2]
    if form.get('mode') == 'direct':
        return RedirectResponse(maps_url(q), status_code=303, headers={'Referrer-Policy':'no-referrer'})
    try:
        key = await run_in_threadpool(configured_key)
        if not key:
            return render(session, sector, country, area, note='اربط المفتاح أولًا أو استخدم رابط البحث المباشر.')
        results = await run_in_threadpool(search_places, key, q)
    except ValueError as exc:
        return render(session, sector, country, area, note=str(exc) if str(exc).startswith('تعذر اتصال Places API') else 'تعذر قراءة نتائج Google.')
    except Exception:
        return render(session, sector, country, area, note='تعذر الاتصال الآن؛ استخدم رابط البحث المباشر.')
    return render(session, sector, country, area, results=results, result_query=q)
