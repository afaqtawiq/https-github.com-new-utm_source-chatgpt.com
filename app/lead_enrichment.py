"""Owner (1 Dec 2026): «كيف نجمع أرقام وعناوين الشركات دي؟ خلّي مهمة المبيعات والتسويق يطلعهم من قوقل ماب».

Reem (sales) finds the phone, address, website and map link of each potential customer that has no contact yet
(e.g. the importers kept from FASAH delivery orders) on Google Maps (Places API). When the Places key is not set, the
saved Firecrawl key searches the web instead. A match must carry the company's name; otherwise nothing is written.
Every company searched is marked so it is not searched twice. Internal records only: nobody is contacted. Companies from
FASAH stay out of the daily outreach (status «fasah_hold») until the owner releases them.
"""
import datetime as dt
import difflib
import json
import os
import re
import urllib.error
import urllib.request

from app.storage import db, utcnow

RIYADH = dt.timezone(dt.timedelta(hours=3))
HOLD = 'fasah_hold'
MARK = 'بحث الموقع الرسمي المستقل'
OLD_MARK = 'بحث خرائط Google'
FASAH_NOTE = 'أذونات التسليم بفسح'
LEGAL = r'(شركة شخص واحد|شخص واحد|مساهمة مقفلة|مساهمه مقفله|مساهمة عامة|مساهمة مدرجة|المحدودة|المحدوده|المحدود|قابضة|فرع شركة.*)'


def core(name):
    s = re.sub(LEGAL, ' ', str(name or ''))
    s = re.sub(r'^(شركة|مؤسسة|مصنع شركة|مصنع|الشركة)\s+', '', s.strip())
    return ' '.join(s.replace('-', ' ').split())


def _fold(s):
    s = re.sub(r'[ًٌٍَُِّْـ]', '', str(s or '')).lower()
    s = s.translate(str.maketrans('أإآىةؤئ', 'اااهيوي'))
    return re.sub(r'\b(ال)', '', s)


def similar(a, b):
    a, b = _fold(core(a)), _fold(core(b))
    if not a or not b:
        return 0.0
    if a in b or b in a:
        return 1.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def phone(v):
    d = re.sub(r'\D', '', str(v or ''))
    if d.startswith('00'):
        d = d[2:]
    if d.startswith('0') and len(d) in (9, 10):
        d = '966' + d[1:]
    return d if 11 <= len(d) <= 13 else ''


def places(query):
    key = os.getenv('GOOGLE_MAPS_API_KEY', '').strip()
    if not key:  # the key the owner pasted on /settings/tracking (encrypted)
        from app import carrier_tracking_api
        conn = carrier_tracking_api._conn('GOOGLE_MAPS')
        key = (conn or {}).get('key', '')
    if not key:
        return None
    body = json.dumps({'textQuery': query, 'languageCode': 'ar', 'regionCode': 'sa', 'pageSize': 3}).encode()
    req = urllib.request.Request('https://places.googleapis.com/v1/places:searchText', data=body, method='POST', headers={
        'Content-Type': 'application/json', 'X-Goog-Api-Key': key,
        'X-Goog-FieldMask': 'places.displayName,places.formattedAddress,places.nationalPhoneNumber,places.internationalPhoneNumber,'
                            'places.websiteUri,places.googleMapsUri,places.businessStatus'})
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            got = json.loads(r.read().decode()).get('places', [])
    except urllib.error.HTTPError as exc:
        raise RuntimeError('Google Places ' + str(exc.code)) from exc
    return [{'name': (p.get('displayName') or {}).get('text') or '', 'address': p.get('formattedAddress') or '',
             'phone': p.get('internationalPhoneNumber') or p.get('nationalPhoneNumber') or '', 'website': p.get('websiteUri') or '',
             'map': p.get('googleMapsUri') or '', 'source': 'خرائط Google'} for p in got]


def web(query):
    """Fallback without a Places key: Firecrawl web search (the key saved on the tracking keys page)."""
    from app import carrier_tracking_api
    conn = carrier_tracking_api._conn('FIRECRAWL')
    if not conn:
        return None
    import httpx
    import time
    time.sleep(2)
    r = httpx.post('https://api.firecrawl.dev/v2/search', json={'query': query + ' رقم الهاتف العنوان', 'limit': 5, 'country': 'SA'},
                   headers={'Authorization': 'Bearer ' + conn['key']}, timeout=60)
    if r.status_code == 429:
        time.sleep(20)
        r = httpx.post('https://api.firecrawl.dev/v2/search', json={'query': query + ' رقم الهاتف العنوان', 'limit': 5, 'country': 'SA'},
                       headers={'Authorization': 'Bearer ' + conn['key']}, timeout=60)
    if r.status_code in (401, 402, 403):
        raise RuntimeError('Firecrawl ' + str(r.status_code))
    r.raise_for_status()
    data = r.json().get('data') or {}
    items = data.get('web') if isinstance(data, dict) else data
    out = []
    for it in items or []:
        text = ' '.join(str(it.get(k) or '') for k in ('title', 'description', 'markdown'))
        m = re.search(r'(?:\+?966|0)\s?\d{1,2}[\s-]?\d{3}[\s-]?\d{4}', text)
        out.append({'name': it.get('title') or '', 'address': '', 'phone': m.group() if m else '', 'website': it.get('url') or '',
                    'map': '', 'source': 'بحث الويب'})
    return out


def find(name):
    # The Places API is for interactive discovery and connection tests only.
    # Never copy its business content into accounts (including legacy FASAH accounts).
    from app.reem_workflow import qualify
    q = core(name) + ' السعودية الموقع الرسمي'
    got = web(q)
    if got is None:
        raise RuntimeError('لا يوجد مفتاح بحث الويب المستقل على الخادم')
    for hit in sorted(got, key=lambda p: similar(name, p['name']), reverse=True):
        if similar(name, hit['name']) < 0.6:
            continue
        verified = qualify({'company': name, 'website': hit['website'], 'source': hit['website'],
                            'phone': hit['phone'], 'email': ''}, 'السعودية', 'شركات الاستيراد')
        if verified:
            return {'name': verified['company_name'], 'phone': verified['phone'], 'website': verified['website'],
                    'address': '', 'map': '', 'source': 'موقع الشركة الرسمي المستقل'}
    return None


def pending(limit):
    with db() as c:
        return c.execute('''SELECT * FROM accounts WHERE COALESCE(phone,'')='' AND COALESCE(notes,'') LIKE %s
            AND COALESCE(notes,'') NOT LIKE %s AND COALESCE(notes,'') NOT LIKE %s ORDER BY id LIMIT %s''', ('%' + FASAH_NOTE + '%', '%' + MARK + '%', '%' + OLD_MARK + '%', limit)).fetchall()


def run(limit=30, actor='ريم'):
    """Search up to `limit` companies; returns a short Arabic report."""
    rows = pending(limit)
    if not rows:
        return 'كل العملاء المحتملين من فسح تم بحثهم.'
    found, missed, errors = [], [], []
    today = dt.datetime.now(RIYADH).strftime('%d/%m')
    for r in rows:
        try:
            hit = find(r['name'])
        except Exception as exc:
            errors.append(str(exc)[:80])
            if len(errors) >= 3:
                break
            continue
        with db() as c:
            if hit:
                tel = phone(hit['phone'])
                note = (f"{MARK} {today} ({hit['source']}): {hit['name']}" + (f" | العنوان: {hit['address']}" if hit['address'] else '')
                        + (f" | الخريطة: {hit['map']}" if hit['map'] else ''))
                c.execute('''UPDATE accounts SET phone=COALESCE(NULLIF(%s,''),phone), domain=COALESCE(NULLIF(domain,''),NULLIF(%s,'')),
                    country=COALESCE(NULLIF(%s,''),country), status=%s, notes=notes||%s, updated_at=%s WHERE id=%s''',
                          (tel, hit['website'][:200], hit['address'][:200], HOLD, '\n' + note, utcnow(), r['id']))
                found.append((r['name'], tel, hit['address']))
            else:
                c.execute('UPDATE accounts SET status=%s, notes=notes||%s, updated_at=%s WHERE id=%s',
                          (HOLD, f'\n{MARK} {today}: لم يُعثر على الشركة', utcnow(), r['id']))
                missed.append(r['name'])
    left = len(pending(10000))
    lines = [f'📍 تحقق الموقع الرسمي — {len(rows)} شركة: وُجد {len(found)} (منها برقم {sum(1 for f in found if f[1])})، '
             f'لم يوجد {len(missed)}' + (f'، تعذر {len(errors)}' if errors else '')]
    for n, t, a in found[:15]:
        lines.append(f"• {n}: {('+' + t) if t else 'بدون رقم'}" + (f' — {a[:60]}' if a else ''))
    if errors:
        lines.append('⚠️ ' + errors[0])
    lines.append(f'باقي {left} شركة للبحث. ما تواصلت مع أحد؛ الشركات محفوظة خارج التواصل اليومي لين يأذن المالك.')
    return '\n'.join(lines)


def release(actor=''):
    """Owner's go: FASAH companies with a phone join the daily outreach (status lead)."""
    with db() as c:
        n = c.execute("UPDATE accounts SET status='lead', updated_at=%s WHERE status=%s AND COALESCE(phone,'')<>'' RETURNING id",
                      (utcnow(), HOLD)).fetchall()
    return f'✅ {len(n)} شركة برقم دخلت التواصل اليومي المعتمد (بالقوالب المعتمدة فقط).'


def register_worker(app):
    import asyncio
    from starlette.concurrency import run_in_threadpool

    async def loop():
        await asyncio.sleep(240)
        while True:
            try:
                now = dt.datetime.now(RIYADH)
                if 9 <= now.hour < 21 and pending(1):
                    text = await run_in_threadpool(run, 30)
                    print('LEAD_ENRICH', text.split('\n')[0], '| official_web',
                          '|', ' / '.join(x for x in text.split('\n') if x.startswith('⚠️'))[:200], flush=True)
                    from app import virtual_office
                    await run_in_threadpool(virtual_office.log, 'sales', 'المواقع الرسمية', 'ريم', 'تحقق من بيانات العملاء المحتملين', text)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                print('LEAD_ENRICH_ERROR', type(exc).__name__, str(exc)[:160], flush=True)
            await asyncio.sleep(3600)

    @app.on_event('startup')
    async def start():
        app.state.lead_enrichment = asyncio.create_task(loop())
