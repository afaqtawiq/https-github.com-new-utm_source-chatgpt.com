"""Reem's market-qualified sales queue. Google Places is a display-only discovery
surface; this worker uses independently researched and verified official sites.
No marketing send, call, quote, or buyer-intent assertion is made here.
"""
import asyncio
import datetime as dt
import html
import hashlib
import json
import os
import re
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from app.storage import db, utcnow
from app.reem_maps import COUNTRIES, SECTORS, CHINA, CHINA_SECTORS

router = APIRouter()
PATH = '/reem-work'
RIYADH = dt.timezone(dt.timedelta(hours=3))
ROUTES = [(CHINA, s) for s in CHINA_SECTORS] + [(c, s) for c in COUNTRIES for s in SECTORS]
TARGETS = dict(zip(SECTORS, ('road freight and trucking carriers', 'transport and freight logistics companies',
                            'commercial importers and wholesale trading businesses', 'exporters and export trading companies')))
TARGETS.update(dict(zip(CHINA_SECTORS, ('freight forwarders and international shipping companies',
                                        'exporters and export trading companies'))))
COUNTRY_EN = dict(zip((CHINA,) + COUNTRIES, ('China', 'Saudi Arabia', 'United Arab Emirates', 'Kuwait', 'Qatar', 'Bahrain', 'Oman')))
# The two China sectors recur between groups of GCC paths; no route is dropped.
ROTATION = list(ROUTES[:2])
for idx in range(2, len(ROUTES), 4):
    ROTATION.extend(ROUTES[idx:idx + 4])
    ROTATION.append(ROUTES[((idx - 2) // 4) % 2])
STAGES = {'review': 'تأهيل للمراجعة', 'contacted': 'تم التواصل (مسجل يدويًا)', 'interested': 'مهتم',
          'meeting': 'موعد متابعة', 'won': 'تمت الصفقة', 'lost': 'لم تتم', 'stop': 'إيقاف التواصل'}
OPEN = ('review', 'contacted', 'interested', 'meeting')
FORBIDDEN = ('google.com', 'googleapis.com', 'g.page', 'goo.gl', 'google.cn', 'maps.app.goo.gl', 'bing.com', 'facebook.com',
             'linkedin.com', 'alibaba.com', 'made-in-china.com', 'instagram.com', 'yelp.com')
DIAL = dict(zip((CHINA,) + COUNTRIES, ('86','966','971','965','974','973','968')))
COUNTRY_TERMS = {CHINA: ('china','中国','深圳','上海','广州','ningbo','shenzhen','shanghai','guangzhou','tianjin','qingdao','hong kong','الصين'),
  'السعودية': ('saudi','ksa','السعودية','الرياض','جدة','riyadh','jeddah','dammam'),
  'الإمارات': ('uae','emirates','dubai','abu dhabi','sharjah','الإمارات','دبي','أبوظبي'),
  'الكويت': ('kuwait','الكويت'), 'قطر': ('qatar','doha','قطر','الدوحة'),
  'البحرين': ('bahrain','manama','البحرين','المنامة'), 'عُمان': ('oman','muscat','عمان','عُمان','مسقط')}
SERVICE_TERMS = ('freight', 'logistic', 'shipping', 'transport', 'trucking', 'import', 'export', 'trading', 'wholesale',
                 'شحن', 'نقل', 'لوجست', 'استيراد', 'تصدير', 'تجارة', 'توريد', '货运', '物流', '运输', '进出口', '出口', '贸易')
PHONE = re.compile(r'(?:\+|00)?\d(?:[\s().-]*\d){8,14}')
BATCH_LIMIT = 15


def init():
    with db() as c:
        c.execute('''CREATE TABLE IF NOT EXISTS reem_research_jobs(
            id BIGSERIAL PRIMARY KEY, day DATE NOT NULL, kind TEXT NOT NULL, country TEXT NOT NULL,
            sector TEXT NOT NULL, area TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'queued',
            found INTEGER NOT NULL DEFAULT 0, verified INTEGER NOT NULL DEFAULT 0, added INTEGER NOT NULL DEFAULT 0,
            duplicates INTEGER NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMPTZ NOT NULL, started_at TIMESTAMPTZ, finished_at TIMESTAMPTZ)''')
        c.execute('''CREATE UNIQUE INDEX IF NOT EXISTS reem_one_daily_job ON reem_research_jobs(day) WHERE kind='daily' ''')
        c.execute('''CREATE TABLE IF NOT EXISTS reem_market_leads(
            id BIGSERIAL PRIMARY KEY, account_id BIGINT NOT NULL REFERENCES accounts(id), job_id BIGINT NOT NULL REFERENCES reem_research_jobs(id),
            identity_key TEXT NOT NULL UNIQUE, company_name TEXT NOT NULL, country TEXT NOT NULL, sector TEXT NOT NULL,
            website TEXT NOT NULL, source_url TEXT NOT NULL, email TEXT NOT NULL DEFAULT '', phone TEXT NOT NULL DEFAULT '',
            score INTEGER NOT NULL, stage TEXT NOT NULL DEFAULT 'review', opportunity_id BIGINT REFERENCES opportunities(id), next_due DATE, next_kind TEXT NOT NULL DEFAULT 'review',
            note TEXT NOT NULL DEFAULT '', email_draft_id BIGINT, created_at TIMESTAMPTZ NOT NULL, updated_at TIMESTAMPTZ NOT NULL)''')
        c.execute('ALTER TABLE reem_market_leads ADD COLUMN IF NOT EXISTS opportunity_id BIGINT REFERENCES opportunities(id)')
        c.execute("ALTER TABLE reem_market_leads ADD COLUMN IF NOT EXISTS proposal_kind TEXT NOT NULL DEFAULT ''")
        c.execute("ALTER TABLE reem_market_leads ADD COLUMN IF NOT EXISTS proposal_subject TEXT NOT NULL DEFAULT ''")
        c.execute("ALTER TABLE reem_market_leads ADD COLUMN IF NOT EXISTS proposal_body TEXT NOT NULL DEFAULT ''")
        c.execute('ALTER TABLE reem_market_leads ADD COLUMN IF NOT EXISTS proposal_prepared_at TIMESTAMPTZ')
        c.execute('''CREATE TABLE IF NOT EXISTS reem_outreach_batches(
            id BIGSERIAL PRIMARY KEY, approved_by BIGINT NOT NULL REFERENCES users(id),
            created_at TIMESTAMPTZ NOT NULL)''')
        c.execute('''CREATE TABLE IF NOT EXISTS reem_outreach_batch_items(
            id BIGSERIAL PRIMARY KEY, batch_id BIGINT NOT NULL REFERENCES reem_outreach_batches(id),
            lead_id BIGINT NOT NULL REFERENCES reem_market_leads(id), approved_digest TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'queued', last_error TEXT NOT NULL DEFAULT '',
            message_id BIGINT, created_at TIMESTAMPTZ NOT NULL, started_at TIMESTAMPTZ, finished_at TIMESTAMPTZ,
            UNIQUE(batch_id,lead_id))''')
        c.execute("CREATE UNIQUE INDEX IF NOT EXISTS reem_one_active_batch_item ON reem_outreach_batch_items(lead_id) WHERE status IN ('queued','running','drafted','needs_review')")


def e(v):
    return html.escape(str(v if v is not None else ''), quote=True)


def norm(v):
    from app.opportunity_quality import normalize
    return ' '.join(normalize(str(v or '')).split())


def digits(v):
    d = re.sub(r'\D', '', str(v or ''))
    if d.startswith('00'):
        d = d[2:]
    return d if 9 <= len(d) <= 15 else ''


def site_host(url):
    from app.prospect_outreach import host
    h = host(url)
    if 'google.' in h or any(h == blocked or h.endswith('.' + blocked) for blocked in FORBIDDEN):
        raise ValueError('Not an independent company site')
    return h


def qualify(item, country, sector, fetch=None):
    """Keep only identity, public business contacts and a relevant activity seen on the official site.
    The market/sector is the research target, not demonstrated buying intent.
    """
    if fetch is None:
        from app.discovery import fetch_public
        fetch = fetch_public
    from app.public_contacts import published_emails
    from app.prospect_outreach import SHARED_MAIL_DOMAINS
    name = ' '.join(str(item.get('company') or '').split())[:200]
    if len(name) < 4 or len(name) > 200:
        return None
    website = str(item.get('website') or '').strip()[:500]
    source = str(item.get('source') or '').strip()[:500]
    try:
        owner_host = site_host(website)
        if site_host(source) != owner_host:
            return None
        page = fetch(source)
        if site_host(page['url']) != owner_host:
            return None
        text = html.unescape(str(page.get('title') or '') + ' ' + str(page.get('request_text') or ''))
        # The exact legal/trading name must be present, not just a similar directory listing.
        if not re.search(r'(?<!\w)' + re.escape(norm(name)) + r'(?!\w)', norm(text)):
            return None
        market_text = text.lower()
        if not any(word.lower() in market_text for word in SERVICE_TERMS) or not any(word.lower() in market_text for word in COUNTRY_TERMS[country]):
            home = fetch(website) if website != source else page
            if site_host(home['url']) != owner_host:
                return None
            market_text += ' ' + str(home.get('title') or '').lower() + ' ' + str(home.get('request_text') or '').lower()
        if not any(word.lower() in market_text for word in SERVICE_TERMS) or not any(word.lower() in market_text for word in COUNTRY_TERMS[country]):
            return None
        published = set(published_emails(text))
        published.update(str(v).lower() for v in page.get('public_contact_emails', []))
        email = str(item.get('email') or '').strip().lower()[:120]
        if email not in published or not re.fullmatch(r'[^@\s]+@[^@\s]+\.[a-z]{2,}', email):
            email = ''
        if email:
            d = email.rsplit('@', 1)[1]
            if d not in SHARED_MAIL_DOMAINS and owner_host != d and not owner_host.endswith('.' + d):
                email = ''
        phone = digits(item.get('phone'))
        phones = {digits(p.group(0)) for p in PHONE.finditer(text)}
        if phone not in phones or not phone.startswith(DIAL[country]):
            phone = ''
        if not email and not phone:
            return None
        if country == CHINA and not email:
            return None
        score = min(100, 60 + (15 if email else 0) + (15 if phone else 0) + (10 if country == CHINA else 0))
        return dict(company_name=name, country=country, sector=sector, website=website, source_url=page['url'],
                    email=email, phone=phone, score=score, identity_key=owner_host + '|' + norm(name))
    except Exception:
        return None



def proposal_for(lead):
    """A suggested commercial category and neutral introduction; no claim of buying intent."""
    sector = lead['sector']
    china = lead['country'] == CHINA
    partner = sector in (SECTORS[0], SECTORS[1], CHINA_SECTORS[0])
    kind = ('شريك شحن دولي محتمل' if china else 'شريك نقل ولوجستيات محتمل') if partner else (
        'مستورد محتمل' if sector == SECTORS[2] else 'مصدّر محتمل')
    if china:
        subject = 'Saudi and GCC logistics coordination — Afaq Tuwaiq'
        opening = ('If your team coordinates international freight to Saudi Arabia or the GCC, we would welcome an introduction to explore local logistics cooperation.'
                   if partner else 'If your company exports goods to Saudi Arabia or the GCC, we would welcome an introduction to explore whether our local services could assist your shipments.')
        body = ('Hello,\n\nWe are Afaq Tuwaiq, a Saudi customs clearance and land transportation company. '
                + opening + ' This is an introduction, not an assumption that you have a current shipment or commitment. '
                'Please let us know if you prefer not to receive further messages.\n\nAfaq Tuwaiq')
    else:
        subject = 'التعاون اللوجستي في السعودية والخليج — آفاق طويق'
        opening = ('يسعدنا بحث إمكانية التعاون في تنسيق النقل والشحن والخدمات اللوجستية في السعودية والخليج.'
                   if partner else 'إذا كانت لديكم شحنات واردة أو صادرة إلى السعودية والخليج، يسعدنا بحث إمكانية تقديم الخدمات المناسبة.')
        body = ('السلام عليكم،\n\nمعكم آفاق طويق للتخليص الجمركي والنقل البري. ' + opening +
                ' هذه رسالة تعريفية ولا تفترض وجود طلب أو اتفاق قائم. إذا لم ترغبوا في التواصل مستقبلًا يرجى إبلاغنا بذلك.\n\nآفاق طويق')
    return kind, subject, body


def prepare_previews():
    """Fill the internal review queue from already independently verified leads, without touching email."""
    with db() as c:
        rows = c.execute("""SELECT * FROM reem_market_leads
            WHERE stage='review' AND email<>'' AND email_draft_id IS NULL AND proposal_prepared_at IS NULL
            ORDER BY CASE WHEN country='الصين' THEN 0 ELSE 1 END,score DESC,id LIMIT 100 FOR UPDATE SKIP LOCKED""").fetchall()
        for l in rows:
            kind, subject, body = proposal_for(l)
            c.execute("""UPDATE reem_market_leads SET proposal_kind=%s,proposal_subject=%s,proposal_body=%s,
                proposal_prepared_at=%s WHERE id=%s""",(kind,subject,body,utcnow(),l['id']))
    return len(rows)


def proposal_digest(l):
    # Freeze precisely what the administrator sees and approves, including source and destination.
    fields = ('id','company_name','country','sector','score','stage','email','source_url',
              'identity_key','proposal_kind','proposal_subject','proposal_body')
    snapshot = {k:l.get(k) for k in fields}
    return hashlib.sha256(json.dumps(snapshot,ensure_ascii=False,sort_keys=True,default=str).encode()).hexdigest()


def batch_candidates(c, limit=BATCH_LIMIT):
    # No initial introduction to withdrawn leads or recipients already present in outreach records.
    return c.execute("""SELECT l.*,COUNT(*) OVER() AS total_ready FROM reem_market_leads l
        WHERE l.stage='review' AND l.email<>'' AND l.email_draft_id IS NULL
        AND l.proposal_prepared_at IS NOT NULL
        AND NOT EXISTS (SELECT 1 FROM reem_outreach_batch_items i WHERE i.lead_id=l.id)
        AND NOT EXISTS (SELECT 1 FROM marketing_suppressions s WHERE s.channel='email' AND LOWER(s.recipient)=LOWER(l.email))
        AND NOT EXISTS (SELECT 1 FROM sales_prospects p WHERE LOWER(p.recipient)=LOWER(l.email))
        AND NOT EXISTS (SELECT 1 FROM outbound_messages m WHERE m.channel='email' AND LOWER(m.recipient)=LOWER(l.email) AND m.status<>'rejected')
        AND NOT EXISTS (SELECT 1 FROM customer_campaign_recipients q WHERE q.channel='email' AND LOWER(q.recipient)=LOWER(l.email))
        ORDER BY CASE WHEN l.country='الصين' THEN 0 ELSE 1 END,l.score DESC,l.next_due NULLS LAST,l.id LIMIT %s""",(limit,)).fetchall()


def claim_batch_item():
    with db() as c:
        c.execute('SELECT pg_advisory_xact_lock(73002983)')
        # A process interrupted after creating a draft but before recording it is reviewed, never blindly retried.
        c.execute("""UPDATE reem_outreach_batch_items SET status='needs_review',last_error='انقطع التنفيذ؛ راجع سجل البريد قبل إعادة المحاولة',finished_at=%s
            WHERE status='running' AND started_at < NOW()-INTERVAL '10 minutes'""",(utcnow(),))
        return c.execute("""UPDATE reem_outreach_batch_items SET status='running',started_at=%s WHERE id=(
            SELECT id FROM reem_outreach_batch_items WHERE status='queued'
            ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED) RETURNING *""",(utcnow(),)).fetchone()


def run_batch_item(item):
    from app.prospect_outreach import create_draft
    mid = None
    try:
        with db() as c:
            l = c.execute('SELECT * FROM reem_market_leads WHERE id=%s',(item['lead_id'],)).fetchone()
            actor = c.execute("""SELECT u.id AS user_id,u.role FROM reem_outreach_batches b
                JOIN users u ON u.id=b.approved_by WHERE b.id=%s""",(item['batch_id'],)).fetchone()
        if not actor or actor['role']!='admin':
            raise HTTPException(403,'صلاحية صاحب الاعتماد لم تعد متاحة')
        if not l or l['stage']!='review' or l['email_draft_id'] or proposal_digest(l)!=item['approved_digest']:
            raise HTTPException(409,'تغيرت بيانات الشركة بعد الاعتماد؛ لم تُنشأ مسودة جديدة')
        # Approval authorizes only creation of the internal draft. This function rechecks the source,
        # mailbox owner permissions, CRM relationship, duplicate and suppression guards itself.
        mid = create_draft(dict(company_name=l['company_name'],identity_name=l['company_name'],
            recipient=l['email'],source_url=l['source_url'],subject=l['proposal_subject'],body=l['proposal_body'],
            official_source_confirmed='yes',confidence='exact_legal'),actor)
        with db() as c:
            current = c.execute('SELECT * FROM reem_market_leads WHERE id=%s FOR UPDATE',(item['lead_id'],)).fetchone()
            if not current or current['stage']!='review' or current['email_draft_id'] or proposal_digest(current)!=item['approved_digest']:
                # If contact was stopped or the record changed while rechecking the independent source, withdraw this new draft.
                c.execute("UPDATE sales_prospects SET status='withdrawn',updated_at=%s WHERE id=(SELECT prospect_id FROM outbound_messages WHERE id=%s)",(utcnow(),mid))
                c.execute("UPDATE outbound_messages SET status='rejected',updated_at=%s WHERE id=%s AND status='draft'",(utcnow(),mid))
                c.execute("UPDATE reem_outreach_batch_items SET status='blocked',last_error=%s,message_id=%s,finished_at=%s WHERE id=%s",
                          ('تغيرت حالة الشركة؛ سُحبت المسودة قبل الإرسال',mid,utcnow(),item['id']))
                return
            c.execute("UPDATE reem_market_leads SET email_draft_id=%s,updated_at=%s WHERE id=%s",(mid,utcnow(),item['lead_id']))
            c.execute("UPDATE reem_outreach_batch_items SET status='drafted',message_id=%s,last_error='',finished_at=%s WHERE id=%s",(mid,utcnow(),item['id']))
    except Exception as exc:
        # When the source/authorization blocks creation, keep the reason for the administrator.
        # If creation may have happened, do not try again automatically.
        status = 'needs_review' if mid else 'blocked'
        if isinstance(exc,HTTPException):
            error = str(exc.detail)[:240]
        else:
            error = 'تعذر تجهيز المسودة: '+type(exc).__name__
            # A non-HTTP database or process failure might happen after insertion.
            status = 'needs_review'
        with db() as c:
            c.execute('UPDATE reem_outreach_batch_items SET status=%s,last_error=%s,message_id=%s,finished_at=%s WHERE id=%s',
                      (status,error,mid,utcnow(),item['id']))


def enqueue(country, sector, area='', kind='manual'):
    if (country, sector) not in ROUTES:
        raise ValueError('اختر دولة وقطاعًا واحدًا من المسارات.')
    area = ' '.join(str(area or '').split())[:80]
    day = dt.datetime.now(RIYADH).date()
    with db() as c:
        c.execute('SELECT pg_advisory_xact_lock(73002980)')
        if kind == 'daily':
            old = c.execute("SELECT id FROM reem_research_jobs WHERE day=%s AND kind='daily'", (day,)).fetchone()
            if old:
                return old['id']
        else:
            old = c.execute('''SELECT id FROM reem_research_jobs WHERE day=%s AND country=%s AND sector=%s AND area=%s
                               AND status IN ('queued','running','completed') ORDER BY id DESC LIMIT 1''',
                            (day, country, sector, area)).fetchone()
            if old:
                return old['id']
            total = c.execute("SELECT COUNT(*) n FROM reem_research_jobs WHERE day=%s AND kind='manual'", (day,)).fetchone()['n']
            if total >= 2:
                raise ValueError('الحد اليومي لطلبات البحث الإضافية اثنان؛ يستمر البحث اليومي تلقائياً.')
        return c.execute('''INSERT INTO reem_research_jobs(day,kind,country,sector,area,created_at)
                            VALUES(%s,%s,%s,%s,%s,%s) RETURNING id''',
                         (day, kind, country, sector, area, utcnow())).fetchone()['id']


def schedule_daily():
    if os.getenv('LEAD_FINDER', '1') != '1' or dt.datetime.now(RIYADH).hour < 7:
        return
    with db() as c:
        n = c.execute("SELECT COUNT(*) n FROM reem_research_jobs WHERE kind='daily'").fetchone()['n']
    country, sector = ROTATION[n % len(ROTATION)]
    enqueue(country, sector, kind='daily')


def claim():
    with db() as c:
        c.execute('SELECT pg_advisory_xact_lock(73002982)')
        c.execute("UPDATE reem_research_jobs SET status='failed',error='انقطع البحث قبل اكتماله',finished_at=%s WHERE status='running' AND started_at < NOW()-INTERVAL '20 minutes'", (utcnow(),))
        return c.execute('''UPDATE reem_research_jobs SET status='running',started_at=%s WHERE id=(
               SELECT id FROM reem_research_jobs WHERE status='queued' AND
               NOT EXISTS(SELECT 1 FROM reem_research_jobs WHERE status='running')
               ORDER BY CASE WHEN country='الصين' THEN 0 ELSE 1 END,id LIMIT 1 FOR UPDATE SKIP LOCKED) RETURNING *''',
                         (utcnow(),)).fetchone()


def save_lead(job, lead):
    # Hold new accounts out of existing bulk outreach. Contacts live in the
    # reviewed market queue until explicit action; no automatic enrollment.
    now = utcnow()
    with db() as c:
        c.execute('SELECT pg_advisory_xact_lock(73002981)')
        dup = c.execute('''SELECT 1 FROM reem_market_leads WHERE identity_key=%s OR
            LOWER(company_name)=LOWER(%s) OR (email<>'' AND email=%s) OR (phone<>'' AND phone=%s)
            UNION ALL SELECT 1 FROM accounts WHERE LOWER(name)=LOWER(%s) OR
            (COALESCE(email,'')<>'' AND LOWER(email)=%s) OR (COALESCE(phone,'')<>'' AND phone=%s)
            UNION ALL SELECT 1 FROM customer_directory WHERE LOWER(company_name)=LOWER(%s) OR
            (COALESCE(email,'')<>'' AND LOWER(email)=%s) OR (COALESCE(phone,'')<>'' AND phone=%s) LIMIT 1''',
            (lead['identity_key'], lead['company_name'], lead['email'], lead['phone'],
             lead['company_name'], lead['email'], lead['phone'], lead['company_name'], lead['email'], lead['phone'])).fetchone()
        if dup:
            return False
        aid = c.execute('''INSERT INTO accounts(name,country,domain,status,notes,created_at,updated_at)
            VALUES(%s,%s,%s,'reem_review',%s,%s,%s) RETURNING id''',
            (lead['company_name'], lead['country'], lead['website'],
             'ريم: جهة محتملة من موقع رسمي مستقل، للتأهيل فقط. سجل التواصل في مركز ريم: ' + lead['source_url'], now, now)).fetchone()['id']
        kind, subject, body = proposal_for(lead) if lead['email'] else ('','','')
        c.execute('''INSERT INTO reem_market_leads(account_id,job_id,identity_key,company_name,country,sector,website,source_url,email,phone,
                   score,next_due,created_at,updated_at,proposal_kind,proposal_subject,proposal_body,proposal_prepared_at)
                   VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)''',
            (aid, job['id'], lead['identity_key'], lead['company_name'], lead['country'], lead['sector'], lead['website'],
             lead['source_url'], lead['email'], lead['phone'], lead['score'], dt.datetime.now(RIYADH).date() + dt.timedelta(days=1), now, now,
             kind,subject,body,now if lead['email'] else None))
        return True


def run_job(job):
    from app import marketing_desk, transport_desk
    found = verified = added = duplicates = 0
    error = ''
    try:
        target = TARGETS[job['sector']] + ' in ' + COUNTRY_EN[job['country']] + ' potentially serving trade with Saudi Arabia and GCC'
        count = min(15, max(3, marketing_desk.DAILY_LEADS)) if job['kind'] == 'daily' else 5
        items = transport_desk.run_async(lambda: marketing_desk._research('china' if job['country'] == CHINA else 'forwarder',
            job['area'], count, [], target_override=target), timeout=380)
        if items is None:
            raise TimeoutError('Research timed out')
        found = len(items)
        for item in items[:count]:
            lead = qualify(item, job['country'], job['sector'])
            if lead:
                verified += 1
                if save_lead(job, lead):
                    added += 1
                else:
                    duplicates += 1
    except Exception as exc:
        error = 'تعذر إكمال البحث: ' + type(exc).__name__
    with db() as c:
        c.execute('''UPDATE reem_research_jobs SET status=%s,found=%s,verified=%s,added=%s,duplicates=%s,error=%s,finished_at=%s
                  WHERE id=%s''', ('failed' if error else 'completed', found, verified, added, duplicates, error, utcnow(), job['id']))


def register_worker(app):
    @app.on_event('startup')
    async def start():
        async def loop():
            await asyncio.sleep(12)
            while True:
                try:
                    await run_in_threadpool(schedule_daily)
                    job = await run_in_threadpool(claim)
                    if job:
                        await run_in_threadpool(run_job, job)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    print('REEM_MARKET_WORKER', type(exc).__name__, flush=True)
                await asyncio.sleep(30)
        app.state.reem_market_worker = asyncio.create_task(loop())

        async def outreach_loop():
            await asyncio.sleep(3)
            while True:
                try:
                    await run_in_threadpool(prepare_previews)
                    # Independent queue: a long market research request never blocks approved drafts.
                    for _ in range(5):
                        item = await run_in_threadpool(claim_batch_item)
                        if not item:
                            break
                        await run_in_threadpool(run_batch_item,item)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    print('REEM_OUTREACH_DRAFT_WORKER',type(exc).__name__,flush=True)
                await asyncio.sleep(10)
        app.state.reem_outreach_worker = asyncio.create_task(outreach_loop())


def report(days=1):
    with db() as c:
        now = dt.datetime.now(RIYADH).date()
        jobs = c.execute('''SELECT COUNT(*) n,COALESCE(SUM(found),0) found,COALESCE(SUM(verified),0) verified,
                            COALESCE(SUM(added),0) added FROM reem_research_jobs WHERE day >= %s''',
                         (now - dt.timedelta(days=max(1, int(days)) - 1),)).fetchone()
        by_stage = {r['stage']: r['n'] for r in c.execute('SELECT stage,COUNT(*) n FROM reem_market_leads GROUP BY stage').fetchall()}
        due = c.execute("SELECT COUNT(*) n FROM reem_market_leads WHERE stage IN ('review','contacted','interested','meeting') AND next_due<=%s", (now,)).fetchone()['n']
    return (f"رادار ريم — {jobs['n']} دورة، {jobs['found']} مرشحًا مستقلاً، {jobs['verified']} موثقًا، {jobs['added']} جديدًا. "
            f"بانتظار المراجعة {by_stage.get('review',0)}، مهتمون {by_stage.get('interested',0)}، متابعة مستحقة {due}، "
            f"صفقات مسجلة {by_stage.get('won',0)}. https://gulf-logistics-ai-v7-production.up.railway.app/reem-work")


def admin(request):
    from app.carrier_tracking_api import _admin
    return _admin(request)


def work_link(country='', sector='', area=''):
    return PATH + '?' + urlencode({'country': country, 'sector': sector, 'area': area})


def render(session, country='', sector='', area='', note=''):
    from app.social_content import page
    from app.social_publishing import hidden_csrf
    prepare_previews()
    with db() as c:
        candidates = batch_candidates(c,1)
        n_ready = candidates[0]['total_ready'] if candidates else 0
        active_batch = c.execute("SELECT COUNT(*) n FROM reem_outreach_batch_items WHERE status IN ('queued','running')").fetchone()['n']
        jobs = c.execute('SELECT * FROM reem_research_jobs ORDER BY id DESC LIMIT 20').fetchall()
        leads = c.execute('SELECT * FROM reem_market_leads ORDER BY CASE WHEN stage IN (\'review\',\'contacted\',\'interested\',\'meeting\') THEN 0 ELSE 1 END, next_due NULLS LAST,score DESC,id DESC LIMIT 150').fetchall()
    scope = (country, sector) if (country, sector) in ROUTES else ROUTES[0]
    choices = ''.join('<option value="' + str(i) + '"' + (' selected' if p == scope else '') + '>' + e(p[0] + ' — ' + p[1]) + '</option>' for i,p in enumerate(ROUTES))
    csrf = hidden_csrf(session)
    stage_name = {'queued':'بانتظار التنفيذ','running':'بحث جارٍ','completed':'مكتمل','failed':'تعذر'}
    body = ('<style>.reem-cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:12px}'
            '.reem-lead{border:1px solid #3b6177;padding:14px;border-radius:12px;min-width:0;overflow-wrap:anywhere}'
            '.reem-link{color:#bbe5ff}.reem-actions{display:flex;flex-wrap:wrap;gap:8px;margin:8px 0}.reem-actions a{font-size:14px}</style>'
            '<div class="hero"><a class="reem-link" href="/office/sales">← مكتب ريم</a><h1>ريم — دورة المبيعات والتأهيل</h1>'
            '<p>البحث اليومي في الصين ودول الخليج · تأهيل من المواقع الرسمية · عملاء محتملون ومتابعات ومراجعة التواصل</p></div>'
            '<div class="card"><h2>دفعة ريم الجاهزة للاعتماد</h2><p>ريم تجهّز التصنيف والنص من الشركات التي تحققت منها. '
            'جاهزة للاعتماد: <b>' + e(n_ready) + '</b> · قيد تجهيز المسودات: ' + e(active_batch) + '</p>'
            '<a class="btn" href="/reem-work/batch">مراجعة واعتماد دفعة ريم</a><p class="muted">اعتماد واحد للدفعة لإنشاء مسودات داخلية فقط؛ لا إرسال تلقائي.</p></div>'
            '<div class="card"><p>' + e(report(1)) + '</p><div class="reem-actions"><a class="btn" href="/reem-maps">رادار Google Maps</a> '
            '<a class="btn" href="/accounts">CRM العملاء</a><a class="btn" href="/sales-center">الفرص والمبيعات</a>'
            '<a class="btn" href="/sales-prospects">التواصل بالبريد</a><a class="btn" href="/sales-today">متابعات المبيعات</a>'
            '<a class="btn" href="/sales-performance">تقارير المبيعات</a><a class="btn" href="/phone-sales">المكالمات المعتمدة</a><a class="btn" href="/customer-followup">متابعة العملاء</a></div>'
            '<p>يُبحث تلقائيًا عن مسار يوميًا وفق أولوية الصين ودورة تغطي 26 مسارًا. يتم التحقق من هوية الشركة وبيانات أعمالها في موقعها المستقل؛ '
            'النتيجة ليست طلب شراء مثبتًا. لا تُحفظ بيانات خرائط Google ولا تُرسل رسائل أو تُجرى مكالمات تلقائيًا من هذه اللوحة.</p>'
            '<form method="post" action="' + PATH + '/research">' + csrf + '<label>السوق والقطاع<select name="route">' + choices + '</select></label>'
            '<label>مدينة / منطقة (اختياري)<input name="area" maxlength="80" value="' + e(area) + '"></label>'
            '<button class="btn">ابدأ التأهيل من المصادر المستقلة</button></form><p class="muted">حتى طلبين إضافيين يوميًا (قد تُحسب تكلفة البحث). النتائج تظهر بعد اكتمال الدورة.</p></div>')
    if note:
        body += '<div class="card" role="status">' + e(note) + '</div>'
    body += '<div class="card"><h2>سجل دورات البحث</h2><p><a class="reem-link" href="/reem-work">تحديث حالة البحث</a></p>'
    for j in jobs:
        body += '<p>' + e(j['day']) + ' · ' + e(j['country']) + ' · ' + e(j['sector']) + ' · <b>' + e(stage_name.get(j['status'], j['status'])) + '</b> · مستقل ' + e(j['found']) + ' / موثق ' + e(j['verified']) + ' / جديد ' + e(j['added']) + (' · '+e(j['error']) if j['error'] else '') + '</p>'
    if not jobs:
        body += '<p>لم تبدأ دورة بعد.</p>'
    body += '</div><div class="card"><h2>العملاء المؤهلون والمتابعات</h2><div class="reem-cards">'
    for l in leads:
        lid = str(l['id'])
        st = ''.join('<option value="' + k + '"' + (' selected' if k==l['stage'] else '') + '>' + e(v) + '</option>' for k,v in STAGES.items())
        kinds = ''.join('<option value="' + k + '"' + (' selected' if k==l['next_kind'] else '') + '>' + v + '</option>'
                        for k,v in [('review','مراجعة التأهيل'),('call','اتصال'),('whatsapp','واتساب'),('email','البريد'),('meeting','موعد'),('follow_up','متابعة')])
        body += ('<div class="reem-lead"><h3>' + e(l['company_name']) + '</h3><p>' + e(l['country'] + ' · ' + l['sector']) +
                 ' · أولوية ' + e(l['score']) + '/100</p><p><a class="reem-link" href="' + e(l['source_url']) +
                 '" target="_blank" rel="noopener noreferrer">مصدر التحقق الرسمي</a></p><p dir="ltr">' + e(l['email']) + ' ' + e('+'+l['phone'] if l['phone'] else '') + '</p>'
                 '<p>الحالة: ' + e(STAGES[l['stage']]) + '</p>')
        if l['stage'] not in ('stop','lost','won'):
            if l['email_draft_id']:
                body += '<p><a class="btn" href="/outbound/' + str(l['email_draft_id']) + '">مراجعة مسودة البريد</a></p>'
            elif l['email']:
                body += ('<form method="post" action="' + PATH + '/' + lid + '/email">' + csrf +
                         '<label><input type="checkbox" name="confirmed" value="yes" required> راجعت المصدر والهوية وصلاحية التواصل</label>'
                         '<button class="btn">تحقق وجهّز مسودة بريد للإدارة</button></form>')
            if l['phone']:
                body += '<p class="muted">هاتف أعمال منشور، وليس إثباتًا للموافقة على واتساب؛ تحقق من الإذن قبل التواصل.</p>'
        if l['opportunity_id']:
            body += '<p><a class="btn" href="/sales-workspace/' + str(l['opportunity_id']) + '">ملف الفرصة والمواعيد</a> <a class="btn" href="/phone-sales?opportunity_id=' + str(l['opportunity_id']) + '">تجهيز اتصال صوتي بواسطة ريم</a></p>'
        elif l['stage'] in ('interested','meeting'):
            body += ('<form method="post" action="' + PATH + '/' + lid + '/opportunity">' + csrf +
                     '<label>طلب الخدمة الفعلي الوارد من العميل<textarea name="request_evidence" required minlength="12" maxlength="1500"></textarea></label>'
                     '<label><input type="checkbox" name="confirmed" value="yes" required> استلمنا هذا الطلب فعليًا</label>'
                     '<button class="btn">تسجيل فرصة مبيعات فعلية</button></form>')
        body += ('<form method="post" action="' + PATH + '/' + lid + '/followup">' + csrf +
                 '<label>الحالة<select name="stage">' + st + '</select></label><label>الإجراء التالي<select name="kind">' + kinds +
                 '</select></label><label>موعد المتابعة<input type="date" name="due" value="' + e(l['next_due']) +
                 '"></label><label>ملاحظات<textarea name="note" maxlength="1000">' + e(l['note']) +
                 '</textarea></label><button class="btn">حفظ المتابعة</button></form></div>')
    if not leads:
        body += '<p>ستظهر هنا الشركات التي أمكن التحقق منها، لا تُختلق بيانات عند عدم العثور على نتائج.</p>'
    body += '</div></div>'
    return HTMLResponse(page(body), headers={'Cache-Control':'no-store','Referrer-Policy':'no-referrer'})


@router.get(PATH, response_class=HTMLResponse)
def home(request: Request, country: str = '', sector: str = '', area: str = '', notice: str = ''):
    return render(admin(request), country, sector, area, notice[:150])


async def checked(request):
    session = admin(request)
    from app.social_publishing import csrf
    data = await request.form()
    csrf(session, data)
    return session, data


@router.post(PATH + '/research')
async def research(request: Request):
    session, data = await checked(request)
    try:
        idx = int(data.get('route', '-1'))
        if idx < 0 or idx >= len(ROUTES):
            raise ValueError('اختر مسارًا صحيحًا.')
        country, sector = ROUTES[idx]
        jid = await run_in_threadpool(enqueue, country, sector, data.get('area',''))
    except ValueError as exc:
        return render(session, note=str(exc))
    return RedirectResponse(PATH + '?' + urlencode({'notice':f'تم تسجيل دورة البحث رقم {jid}. تابع حالتها في السجل.'}), 303)



@router.get(PATH + '/batch', response_class=HTMLResponse)
def batch_page(request: Request, notice: str = ''):
    session = admin(request)
    prepare_previews()
    from app.social_content import page
    from app.social_publishing import hidden_csrf
    from app.spacemail import connection
    from app.prospect_outreach import require_owner
    owner_ok = True
    try:
        require_owner(session)
    except HTTPException:
        owner_ok = False
    selected = connection(session['user_id']) if owner_ok else None
    mailbox_ok = bool(selected and selected.get('status')=='connected')
    with db() as c:
        ready = batch_candidates(c)
        history = c.execute("""SELECT i.*,b.approved_by,l.company_name,l.country FROM reem_outreach_batch_items i
            JOIN reem_outreach_batches b ON b.id=i.batch_id JOIN reem_market_leads l ON l.id=i.lead_id
            ORDER BY i.id DESC LIMIT 100""").fetchall()
        phone_only = c.execute("SELECT COUNT(*) n FROM reem_market_leads WHERE stage='review' AND email='' AND phone<>''").fetchone()['n']
    total = ready[0]['total_ready'] if ready else 0
    states = {'queued':'بانتظار تجهيز المسودة','running':'إعادة التحقق من المصدر','drafted':'مسودة جاهزة للمراجعة',
              'blocked':'لم تُجهّز — راجع السبب','needs_review':'تحتاج مراجعة قبل أي إعادة'}
    out = ('<style>.reem-batch-item{border:1px solid #42627a;border-radius:14px;padding:14px;margin:10px 0;overflow-wrap:anywhere}'
           '.reem-batch-item p{margin:7px 0}.reem-batch-item summary{cursor:pointer;color:#bfeaff}'
           '.reem-batch-item pre{white-space:pre-wrap;font-family:inherit;line-height:1.6}'
           '.reem-batch-item input[type=checkbox],.reem-confirm input[type=checkbox]{width:auto;min-width:18px;min-height:18px;display:inline-block;margin-inline-end:8px}'
           '.reem-batch-item a{color:#bfeaff}.reem-history{border-bottom:1px solid #365568;padding:10px 0}</style>'
           '<div class="hero"><a href="/reem-work">← دورة مبيعات ريم</a><h1>ريم — اعتماد دفعات التواصل</h1>'
           '<p>ريم جهزت تصنيفًا تجاريًا ومسودة تعريفية من بيانات الشركات المتحقق منها. راجع المجموعة واعتمد الشركات المختارة مرة واحدة.</p></div>'
           '<div class="card"><h2>الدفعة الجاهزة للاعتماد ('+e(total)+')</h2>'
           '<p>المراجعة المجمّعة تعرض حتى '+str(BATCH_LIMIT)+' شركة بحسب أولوية الصين ثم الدرجة. '
           'تُراجع الهوية والبريد مرة أخرى قبل إنشاء كل مسودة، ولا يُرسل أي بريد أو اتصال تلقائيًا.</p>'
           '<p>جهات لديها هاتف فقط للمراجعة المنفصلة: '+e(phone_only)+'</p>')
    if notice:
        out += '<p role="status">'+e(notice[:180])+'</p>'
    if not mailbox_ok:
        out += '<p class="muted">البريد الرسمي غير متصل أو لا توجد صلاحية مالك البريد. يمكنك مراجعة المقترحات، لكن تجهيز مسودات البريد ينتظر استكمال الربط.</p>'
    if ready:
        out += '<form method="post" action="'+PATH+'/batch/approve">'+hidden_csrf(session)
        for l in ready:
            out += ('<div class="reem-batch-item"><label><input type="checkbox" name="selection" value="'+str(l['id'])+':'+proposal_digest(l)+'" checked>'
                    '<b>'+e(l['company_name'])+'</b></label><p>'+e(l['country']+' · '+l['sector'])+' · '+e(l['score'])+'/100</p>'
                    '<p>تصنيف ريم: '+e(l['proposal_kind'])+' — لا يثبت وجود طلب</p>'
                    '<p dir="ltr">'+e(l['email'])+'</p><p><a href="'+e(l['source_url'])+'" rel="noopener noreferrer" target="_blank">مصدر التحقق الرسمي</a></p>'
                    '<details><summary>عرض نص مسودة التواصل</summary><p><b>'+e(l['proposal_subject'])+'</b></p>'
                    '<pre dir="'+('ltr' if l['country']==CHINA else 'rtl')+'">'+e(l['proposal_body'])+'</pre></details></div>')
        out += ('<label class="reem-confirm"><input type="checkbox" name="confirmed" value="yes" required>راجعت الشركات المختارة ومصادرها وأوافق على تجهيز مسودات البريد الداخلية لهذه الدفعة فقط.</label>'
                '<button class="btn" '+('' if mailbox_ok else 'disabled')+'>اعتماد الدفعة وتجهيز المسودات</button></form>')
    else:
        out += '<p>لا توجد شركات جديدة جاهزة لاعتماد دفعة الآن. تُجهّز المقترحات تلقائيًا من نتائج البحث المؤهلة التالية.</p>'
    out += '</div><div class="card"><h2>سجل الدفعات والمسودات</h2><p><a class="btn" href="'+PATH+'/batch">تحديث حالة الدفعات</a></p>'
    if not history:
        out += '<p>لم تُعتمد أي دفعة حتى الآن.</p>'
    for i in history:
        out += ('<div class="reem-history"><b>'+e(i['company_name'])+'</b> · '+e(i['country'])+
                '<p>دفعة '+e(i['batch_id'])+' · '+e(states.get(i['status'],i['status']))+'</p>')
        if i.get('last_error'):
            out += '<p class="muted">'+e(i['last_error'])+'</p>'
        if i['status']=='drafted' and i['message_id'] and i['approved_by']==session['user_id']:
            out += '<a class="btn" href="/outbound/'+str(i['message_id'])+'">مراجعة المسودة قبل الإرسال</a>'
        out += '</div>'
    return HTMLResponse(page(out+'</div>'),headers={'Cache-Control':'no-store','Referrer-Policy':'no-referrer'})


@router.post(PATH + '/batch/approve')
async def approve_batch(request: Request):
    session, data = await checked(request)
    if data.get('confirmed')!='yes':
        raise HTTPException(400,'أكد اعتماد الدفعة لتجهيز المسودات الداخلية فقط')
    from app.prospect_outreach import require_owner
    from app.spacemail import connection
    require_owner(session)
    selected_mailbox=connection(session['user_id'])
    if not selected_mailbox or selected_mailbox.get('status')!='connected':
        raise HTTPException(409,'البريد الرسمي غير متصل')
    selections={}
    for value in data.getlist('selection'):
        m=re.fullmatch(r'([1-9]\d*):([0-9a-f]{64})',str(value))
        if not m or int(m.group(1)) in selections:
            raise HTTPException(400,'اختيار دفعة غير صالح')
        selections[int(m.group(1))]=m.group(2)
    if not selections or len(selections)>BATCH_LIMIT:
        raise HTTPException(400,'اختر بين شركة واحدة و'+str(BATCH_LIMIT)+' شركة')
    now=utcnow()
    with db() as c:
        c.execute('SELECT pg_advisory_xact_lock(73002984)')
        # The exact visible selection is frozen. Do not dynamically add recipients or change text after approval.
        for lid,digest in selections.items():
            l=c.execute('SELECT * FROM reem_market_leads WHERE id=%s FOR UPDATE',(lid,)).fetchone()
            if not l or l['stage']!='review' or not l['email'] or l['email_draft_id'] or not l['proposal_prepared_at'] or proposal_digest(l)!=digest:
                raise HTTPException(409,'تغيرت بيانات إحدى الشركات؛ حدّث صفحة الدفعة وراجع القائمة')
            if c.execute('SELECT 1 FROM reem_outreach_batch_items WHERE lead_id=%s LIMIT 1',(lid,)).fetchone():
                raise HTTPException(409,'توجد دفعة سابقة لإحدى الشركات؛ حدّث صفحة الدفعة')
        bid=c.execute('INSERT INTO reem_outreach_batches(approved_by,created_at) VALUES(%s,%s) RETURNING id',
                      (session['user_id'],now)).fetchone()['id']
        for lid,digest in selections.items():
            c.execute('INSERT INTO reem_outreach_batch_items(batch_id,lead_id,approved_digest,created_at) VALUES(%s,%s,%s,%s)',
                      (bid,lid,digest,now))
        c.execute('INSERT INTO activity(user_id,action,entity_type,entity_id,summary,created_at) VALUES(%s,%s,%s,%s,%s,%s)',
                  (session['user_id'],'reem_batch_draft_approval','reem_outreach_batch',bid,
                   'Approved '+str(len(selections))+' internal introductions; no send authorization',now))
    return RedirectResponse(PATH+'/batch?'+urlencode({'notice':f'اعتمدت الدفعة رقم {bid} ({len(selections)} شركة). ريم تعيد التحقق وتجهز المسودات دون إرسال.'}),303)


@router.post(PATH + '/{lid}/followup')
async def followup(lid: int, request: Request):
    session, data = await checked(request)
    stage = str(data.get('stage',''))
    kind = str(data.get('kind',''))
    if stage not in STAGES or kind not in ('review','call','whatsapp','email','meeting','follow_up'):
        raise HTTPException(400, 'حالة غير صالحة')
    try:
        due = dt.date.fromisoformat(data['due']) if data.get('due') else None
    except ValueError:
        raise HTTPException(400,'تاريخ غير صالح')
    with db() as c:
        row = c.execute('SELECT * FROM reem_market_leads WHERE id=%s FOR UPDATE',(lid,)).fetchone()
        if not row:
            raise HTTPException(404)
        # An opted-out lead stays suppressed; no automatic re-opening.
        if row['stage'] == 'stop' and stage != 'stop':
            raise HTTPException(409,'تم إيقاف التواصل سابقاً')
        if stage in ('stop','lost','won'):
            due = None
        if stage == 'stop' and row['email_draft_id']:
            c.execute("UPDATE sales_prospects SET status='withdrawn',updated_at=%s WHERE id=(SELECT prospect_id FROM outbound_messages WHERE id=%s)", (utcnow(),row['email_draft_id']))
        c.execute('UPDATE reem_market_leads SET stage=%s,next_due=%s,next_kind=%s,note=%s,updated_at=%s WHERE id=%s',
                  (stage,due,kind,str(data.get('note',''))[:1000],utcnow(),lid))
        c.execute('INSERT INTO activity(user_id,action,entity_type,entity_id,summary,created_at) VALUES(%s,%s,%s,%s,%s,%s)',
                  (session['user_id'],'reem_followup','reem_market_lead',lid,stage+' / '+kind,utcnow()))
    return RedirectResponse(PATH,303)


@router.post(PATH + '/{lid}/email')
async def draft_email(lid: int, request: Request):
    session,data = await checked(request)
    if data.get('confirmed') != 'yes':
        raise HTTPException(400,'أكد مراجعة المصدر وصلاحية التواصل أولاً.')
    with db() as c:
        l = c.execute('SELECT * FROM reem_market_leads WHERE id=%s',(lid,)).fetchone()
    if not l or l['stage'] in ('stop','lost','won') or not l['email']:
        raise HTTPException(409,'لا توجد جهة بريد متاحة للمراجعة.')
    if l['email_draft_id']:
        return RedirectResponse('/outbound/'+str(l['email_draft_id']),303)
    with db() as c:
        queued = c.execute("SELECT 1 FROM reem_outreach_batch_items WHERE lead_id=%s AND status IN ('queued','running','needs_review')",(lid,)).fetchone()
    if queued:
        return RedirectResponse(PATH+'/batch',303)
    from app.prospect_outreach import create_draft
    if l['country'] == CHINA:
        subject = 'Saudi and GCC logistics coordination — Afaq Tuwaiq'
        body = ('Hello,\n\nWe are Afaq Tuwaiq, a Saudi customs clearance and land transportation company. '
                'If your team handles shipments to Saudi Arabia or the GCC, we would welcome an introduction to discuss '
                'whether our local services could be useful. No obligation. Please let us know if you prefer not to receive further messages.\n\nAfaq Tuwaiq')
    else:
        subject = 'التعاون اللوجستي في السعودية والخليج — آفاق طويق'
        body = ('السلام عليكم،\n\nمعكم آفاق طويق للتخليص الجمركي والنقل البري. إذا كان لدى فريقكم اهتمام بتنسيق '
                'الشحنات إلى السعودية والخليج، يسعدنا بحث إمكانية التعاون وتحديد الخدمات المناسبة. '
                'إذا لم ترغبوا في التواصل مستقبلًا يرجى إبلاغنا بذلك.\n\nآفاق طويق')
    mid = await run_in_threadpool(create_draft, dict(company_name=l['company_name'],identity_name=l['company_name'],
        recipient=l['email'],source_url=l['source_url'],subject=subject,body=body,
        official_source_confirmed='yes',confidence='exact_legal'), session)
    with db() as c:
        c.execute('UPDATE reem_market_leads SET email_draft_id=%s,updated_at=%s WHERE id=%s',(mid,utcnow(),lid))
    return RedirectResponse('/outbound/'+str(mid),303)


@router.post(PATH + '/{lid}/opportunity')
async def promote(lid: int, request: Request):
    session, data = await checked(request)
    evidence = ' '.join(str(data.get('request_evidence') or '').split())[:1500]
    if data.get('confirmed') != 'yes' or len(evidence) < 12:
        raise HTTPException(400, 'يلزم تسجيل طلب خدمة فعلي.')
    now = utcnow()
    with db() as c:
        l = c.execute('SELECT * FROM reem_market_leads WHERE id=%s FOR UPDATE', (lid,)).fetchone()
        if not l or l['stage'] not in ('interested','meeting'):
            raise HTTPException(409, 'الجهة ليست في مرحلة اهتمام موثق.')
        if l['opportunity_id']:
            oid = l['opportunity_id']
        else:
            oid = c.execute('''INSERT INTO opportunities(account_id,company_name,source_url,signal,score,stage,estimated_value,currency,owner,created_at,updated_at)
                VALUES(%s,%s,%s,%s,%s,'new',0,'SAR','ريم',%s,%s) RETURNING id''',
                (l['account_id'],l['company_name'],'internal://reem/lead/'+str(lid),'طلب وارد سجله المدير: '+evidence,l['score'],now,now)).fetchone()['id']
            c.execute('''INSERT INTO sales_contacts(opportunity_id,name,job_title,email,phone,source_url,verified,notes,created_at,updated_at)
                VALUES(%s,%s,'جهة أعمال منشورة',%s,%s,%s,1,'المصدر الرسمي المستقل؛ لا يدل على إذن تسويق',%s,%s)''',
                (oid,l['company_name'],l['email'],'+'+l['phone'] if l['phone'] else '',l['source_url'],now,now))
            due = dt.datetime.combine(l['next_due'] or (dt.datetime.now(RIYADH).date()+dt.timedelta(days=1)),dt.time(10),tzinfo=RIYADH)
            c.execute('''INSERT INTO sales_followups(opportunity_id,kind,due_at,status,notes,created_by,created_at)
                VALUES(%s,'follow_up',%s,'open',%s,%s,%s)''',(oid,due,'مراجعة طلب العميل وتحديد نطاق الخدمة',session['user_id'],now))
            c.execute('UPDATE reem_market_leads SET opportunity_id=%s,updated_at=%s WHERE id=%s',(oid,now,lid))
            c.execute('INSERT INTO activity(user_id,action,entity_type,entity_id,summary,created_at) VALUES(%s,%s,%s,%s,%s,%s)',
                      (session['user_id'],'reem_promote','opportunity',oid,'Manager-attested incoming request; review required',now))
    return RedirectResponse('/sales-workspace/'+str(oid),303)
