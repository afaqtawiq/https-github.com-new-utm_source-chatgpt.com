"""Owner (30 Nov 2026): «عايز خالد يجمع أسعار السوق عشان نقدر نواكب السوق».

Khaled keeps the market price of every lane we sell or plan to sell, from three sources:
- drivers' answers to price requests (driver_price_quotes, already collected by the price surveys);
- offers from transport suppliers and partner carriers (e.g. a supplier's quotation PDF) — recorded per lane with
  market_price_record, with the supplier, the date and the source;
- prices the owner or the team hear in the market (same tool, kind «owner»).

market_watch compares our approved customer price with the market cost on each lane: loss, thin margin, far above the
market, fine, or no recent market price (the lanes to survey next). Every Sunday Khaled sends the owner this report
once, with the stale lanes ready for one survey («نفذ» stays with the owner). Prices are never changed automatically.
"""
import datetime as dt
import statistics

from app.storage import db, utcnow

RIYADH = dt.timezone(dt.timedelta(hours=3))
DRIVER_DAYS = 45
OFFER_DAYS = 120
STALE_DAYS = 30
THIN = 100
HIGH = 1.35
KINDS = {'supplier': 'عرض مورد نقل', 'carrier': 'رد ناقل شريك', 'driver': 'سعر سائق', 'owner': 'سعر سمعه المالك/الفريق'}
CARGO = 'حاوية 40 قدم على سطحة حتى 27 طن'
_READY = False


def init():
    global _READY
    if _READY:
        return
    with db() as c:
        c.execute('''CREATE TABLE IF NOT EXISTS market_prices(id BIGSERIAL PRIMARY KEY, origin TEXT NOT NULL, destination TEXT NOT NULL,
            price NUMERIC(12,2) NOT NULL CHECK(price>0), currency TEXT NOT NULL DEFAULT 'SAR', vehicle TEXT NOT NULL DEFAULT '',
            kind TEXT NOT NULL, source TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '', observed_on DATE NOT NULL,
            created_by TEXT NOT NULL DEFAULT '', created_at TIMESTAMPTZ NOT NULL,
            UNIQUE(origin, destination, kind, source, observed_on, price))''')
        c.execute('''CREATE TABLE IF NOT EXISTS market_watch_reports(week TEXT PRIMARY KEY, sent_at TIMESTAMPTZ NOT NULL)''')
    _READY = True


def _clean(v, n=120):
    return ' '.join(str(v or '').split())[:n]


def record(origin, destination, price, source='', kind='supplier', observed_on=None, note='', vehicle='', actor=''):
    """Keep one market price for a lane. Returns a short line."""
    init()
    origin, destination = _clean(origin, 80), _clean(destination, 80)
    try:
        price = float(str(price).replace(',', '').replace('٬', ''))
    except (TypeError, ValueError):
        return f'❌ {origin} ← {destination}: السعر غير واضح'
    if not origin or not destination:
        return '❌ حدد المسار: من وين إلى وين'
    if not 100 <= price <= 100000:
        return f'❌ {origin} ← {destination}: {price:,.0f} خارج النطاق المعقول'
    kind = kind if kind in KINDS else 'supplier'
    day = observed_on
    if not isinstance(day, dt.date):
        try:
            day = dt.date.fromisoformat(str(observed_on)[:10])
        except ValueError:
            day = dt.datetime.now(RIYADH).date()
    with db() as c:
        row = c.execute('''INSERT INTO market_prices(origin,destination,price,vehicle,kind,source,note,observed_on,created_by,created_at)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING id''',
                        (origin, destination, price, _clean(vehicle, 60), kind, _clean(source, 120), _clean(note, 300), day, actor, utcnow())).fetchone()
    return (f"{'✅' if row else '↩️ مسجل مسبقًا:'} {origin} ← {destination}: {price:,.0f} ريال — {KINDS[kind]}"
            + (f' ({_clean(source, 60)})' if source else '') + f' بتاريخ {day.strftime("%d/%m/%Y")}')


def lanes():
    """[(label, origin, destination, our_price or None, cargo)] — the approved lanes, then the lanes being priced."""
    from app import rate_card
    from app.prospect_replies import price_table
    _, routes = price_table()
    out = []
    for name, price in routes.items():
        o, d = rate_card.split_label(name)
        out.append((name, o, d, price, CARGO))
    for lane in rate_card.LANES:
        if not any(rate_card._same_lane(n, lane['origin'], lane['destination']) for n, *_ in out):
            out.append((rate_card.label(lane['origin'], lane['destination']), lane['origin'], lane['destination'], None, lane['cargo']))
    return out


def evidence(origin, destination, now=None):
    """Market prices for one lane: drivers (median of the last 45 days) and the latest offer of each supplier/carrier."""
    from app import rate_card
    init()
    now = now or utcnow()
    drivers = rate_card.market(origin, destination, DRIVER_DAYS)
    with db() as c:
        rows = c.execute('SELECT * FROM market_prices WHERE observed_on >= %s ORDER BY observed_on DESC, id DESC',
                         ((now - dt.timedelta(days=OFFER_DAYS)).date(),)).fetchall()
    offers, seen = [], set()
    for r in rows:
        if rate_card._side_match(r['origin'], origin) and rate_card._side_match(r['destination'], destination):
            key = (r['kind'], r['source'] or r['id'])
            if key not in seen:
                seen.add(key)
                offers.append(r)
    last = max([r['observed_on'] for r in offers], default=None)
    fresh = bool(drivers) or bool(last and last >= (now - dt.timedelta(days=STALE_DAYS)).date())
    cost_points = [float(r['price']) for r in offers]
    if drivers:
        cost_points.append(statistics.median(drivers))
    return {'drivers': drivers, 'offers': offers, 'cost': min(cost_points) if cost_points else None, 'fresh': fresh}


def verdict(ours, cost):
    if cost is None:
        return '⚪', 'ما عندنا سعر سوق'
    if ours is None:
        from app.rate_card import suggested
        return '🔵', f'غير مسعّر عندنا — المقترح للعميل {suggested(cost):,} ريال'
    margin = ours - cost
    if margin < 0:
        return '🔴', f'خسارة {abs(margin):,.0f} ريال في النقلة'
    if margin < THIN:
        return '🟠', f'هامش ضعيف {margin:,.0f} ريال'
    if ours > cost * HIGH:
        return '🟡', f'أعلى من السوق بـ{(ours / cost - 1) * 100:.0f}% — قد نخسر العميل'
    return '🟢', f'هامش {margin:,.0f} ريال'


def report(now=None):
    """(text, stale_lanes) — our price against the market on every lane."""
    now = now or utcnow()
    lines = ['📊 أسعار السوق مقابل أسعارنا (نقلة حتى 27 طن) — خالد', '']
    stale, rows = [], []
    for name, o, d, ours, cargo in lanes():
        ev = evidence(o, d, now)
        icon, why = verdict(ours, ev['cost'])
        src = []
        if ev['drivers']:
            src.append(f"السائقون {len(ev['drivers'])} سعر، الوسيط {statistics.median(ev['drivers']):,.0f}")
        for r in ev['offers'][:3]:
            src.append(f"{r['source'] or KINDS.get(r['kind'], '')} {float(r['price']):,.0f} ({r['observed_on'].strftime('%d/%m')})")
        rows.append((('🔴', '🟠', '🟡', '🔵', '🟢', '⚪').index(icon), icon, name, ours, ev['cost'], why, src))
        if not ev['fresh']:
            stale.append({'origin': o, 'destination': d, 'cargo': cargo})
    rows.sort(key=lambda r: r[0])
    for _, icon, name, ours, cost, why, src in rows:
        lines.append(f"{icon} {name}: سعرنا {f'{ours:,}' if ours else '—'}"
                     + (f' | السوق {cost:,.0f}' if cost else '') + f' — {why}')
        if src:
            lines.append('   ' + ' • '.join(src))
    counts = {k: sum(1 for r in rows if r[1] == k) for k in ('🔴', '🟠', '🟡', '🟢', '⚪')}
    lines += ['', f"الخلاصة: 🔴 خسارة {counts['🔴']} • 🟠 هامش ضعيف {counts['🟠']} • 🟡 أعلى من السوق {counts['🟡']} • "
                  f"🟢 مناسب {counts['🟢']} • ⚪ بدون سعر سوق {counts['⚪']}"]
    if stale:
        lines.append(f'🔎 {len(stale)} مسار بدون سعر سوق حديث (أكثر من {STALE_DAYS} يوم). لجمع أسعارها من السائقين قل لخالد: '
                     '«امسح أسعار المسارات القديمة» — رمز «نفذ» واحد.')
    lines.append('تغيير أي سعر معتمد بقرارك فقط.')
    return '\n'.join(lines), stale


def weekly_text(now=None):
    text, _ = report(now)
    return text


def _claim(week):
    init()
    with db() as c:
        return bool(c.execute('INSERT INTO market_watch_reports(week,sent_at) VALUES(%s,%s) ON CONFLICT DO NOTHING RETURNING week',
                              (week, utcnow())).fetchone())


def register_worker(app):
    import asyncio
    from starlette.concurrency import run_in_threadpool

    async def loop():
        await asyncio.sleep(150)
        while True:
            try:
                now = dt.datetime.now(RIYADH)
                if now.weekday() == 6 and (now.hour, now.minute) >= (9, 15):  # Sunday morning
                    week = now.strftime('%G-W%V')
                    text = await run_in_threadpool(weekly_text)
                    if await run_in_threadpool(_claim, week):
                        from app.owner_briefing import deliver
                        await deliver(text)
                        from app import virtual_office
                        await run_in_threadpool(virtual_office.log, 'transport', 'تقرير أسعار السوق', 'خالد', 'تقرير أسعار السوق الأسبوعي', text)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                print('MARKET_WATCH', type(exc).__name__, str(exc)[:160], flush=True)
            await asyncio.sleep(900)

    @app.on_event('startup')
    async def start():
        app.state.market_watch = asyncio.create_task(loop())

