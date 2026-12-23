"""وكالة الشدريسي للسفر والسياحة — what أمجد (مدير مجموعة الشدريسي) reads about the agency.

Owner decision 22-23 Dec 2026: «امجد بتعين مدير مجموعة الشدريسي… مهمة ادارة وتشغيل وكالة الشدريسي للسفر والسياحة».
The agency runs in its own system (SHOD AI dashboard, AppDeploy). This module only READS its summary feed
(SHADRISI_TRAVEL_FEED_URL, a keyed read-only endpoint). No bookings, payments or customer messages from here."""
import os

import httpx

ENV = 'SHADRISI_TRAVEL_FEED_URL'
NOT_LINKED = ('نظام وكالة الشدريسي للسفر غير مربوط بالمنصة بعد (رابط الملخص غير مضبوط)؛ '
              'لا توجد عندي أرقام للوكالة الآن، فلا تذكر أي رقم عنها.')


def fetch(url=None, client=None):
    url = url if url is not None else os.getenv(ENV, '').strip()
    if not url:
        return None, NOT_LINKED
    try:
        if client is None:
            with httpx.Client(timeout=20) as c:
                r = c.get(url)
        else:
            r = client.get(url)
        if r.status_code != 200:
            return None, f'تعذر قراءة ملخص وكالة الشدريسي (HTTP {r.status_code})؛ لا تذكر أرقامًا عن الوكالة.'
        return r.json(), None
    except (httpx.HTTPError, ValueError):
        return None, 'تعذر الوصول إلى نظام وكالة الشدريسي الآن؛ لا تذكر أرقامًا عن الوكالة.'


def _n(v):
    try:
        v = float(v or 0)
    except (TypeError, ValueError):
        return '0'
    return f'{v:,.0f}' if v == int(v) else f'{v:,.2f}'


def summary_text(feed):
    k = feed.get('kpis') or {}
    c = feed.get('counts') or {}
    out = ['✈️ وكالة الشدريسي للسفر والسياحة — ملخص (' + str(feed.get('asOf', ''))[:16].replace('T', ' ') + ' UTC)',
           f"• حجوزات مفتوحة (استفسار/عرض سعر): {k.get('openBookings', 0)} · مؤكدة/صادرة: {k.get('confirmed', 0)}",
           f"• إيراد الشهر: {_n(k.get('revenueMonth'))} ر.س · ربح الشهر: {_n(k.get('profitMonth'))} ر.س",
           f"• مستحقات على العملاء: {_n(k.get('receivables'))} ر.س · مستحق للموردين: {_n(k.get('supplierPayable'))} ر.س",
           f"• طلبات جديدة من صفحة الوكالة: {k.get('newInquiries', 0)} · مسافرون خلال 14 يومًا: {k.get('departing14', 0)}",
           f"• في النظام: {c.get('bookings', 0)} حجز · {c.get('customers', 0)} عميل · {c.get('packages', 0)} باقة · {c.get('suppliers', 0)} مورد"]
    alerts = feed.get('alerts') or []
    out.append('تنبيهات: ' + ('؛ '.join(alerts[:8]) if alerts else 'لا توجد'))
    for b in (feed.get('bookings') or [])[:10]:
        out.append(f"- {b.get('ref')} · {b.get('type')} · {b.get('status')} · {b.get('customer')} · سفر {b.get('departDate') or '—'}"
                   f" · السعر {_n(b.get('price'))} · المدفوع {_n(b.get('paid'))} · المتبقي {_n(b.get('remaining'))}")
    visits = feed.get('familyVisits') or []
    if visits:
        out.append('زيارات عائلية مسجلة: ' + '؛ '.join(f"{v.get('date')} ربح {_n(v.get('profit'))}" for v in visits[:5]))
    rep = feed.get('reports') or {}
    if rep.get('pending'):
        out.append(f"تقارير الوكالة اليومية العالقة دون إرسال: {rep.get('pending')} (آخر حالة: {rep.get('lastStatus') or '—'}).")
    if not c.get('bookings') and not c.get('customers'):
        out.append('ملاحظة: لا توجد حجوزات ولا عملاء مسجلون في نظام الوكالة حتى الآن.')
    return '\n'.join(out)


def report():
    feed, err = fetch()
    return err if err else summary_text(feed)
