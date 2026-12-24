"""Campaign persistence, MIME content, gates and non-duplication in disposable CI DB."""
import asyncio
import os
import secrets
import sys
from pathlib import Path
from urllib.parse import urlsplit, urlencode, quote
from email import policy
from unittest.mock import MagicMock, patch

sys.path.insert(0,str(Path(__file__).parents[1]))
url=os.environ['AFAAQ_TEST_DATABASE_URL']
assert urlsplit(url).hostname in {'localhost','127.0.0.1'} and urlsplit(url).path=='/afaaq_test'
import psycopg
schema='marketing_test_'+secrets.token_hex(5)
with psycopg.connect(url,autocommit=True) as conn:
    conn.execute('CREATE SCHEMA '+schema)
password=secrets.token_urlsafe(24)
os.environ.update(DATABASE_URL=url+'?'+urlencode({'options':'-c search_path='+schema},quote_via=quote),
    DISCOVERY_AUTO_ENABLED='0',ENABLE_EXTERNAL_ACTIONS='0',ADMIN_EMAIL='marketing@example.invalid',
    ADMIN_PASSWORD=password,BROWSER_COOKIE_SECURE='0')
from fastapi.testclient import TestClient
from app.bootstrap import app
from app.storage import execute,one,rows,get_session,utcnow,db
from app import customer_marketing as m
from app import spacemail, campaign_cadence
from app.marketing_content import EMAIL,WEBSITE,PHONE
from app.zernio_whatsapp import WhatsAppBlocked,template_parameters

client=TestClient(app,base_url='http://testserver',headers={'origin':'http://testserver'})
assert client.get('/customer-campaigns').status_code==401
assert client.get(m.PDF_PATH).content.startswith(b'%PDF')
assert client.get(m.ART_PATH).headers['content-type']=='image/jpeg'
assert client.post('/login',data={'email':'marketing@example.invalid','password':password}).status_code==200
session=get_session(client.cookies.get('gla_session'));csrf=session['csrf']
for name,email,phone in [('Fixture A','fixture-a@example.com','+966500000021'),('Fixture B','fixture-b@example.com','+971500000022'),('Duplicate','FIXTURE-A@example.com','+966500000021')]:
    execute('INSERT INTO accounts(name,email,phone,status,created_at,updated_at) VALUES(?,?,?,?,?,?)',(name,email,phone,'lead',utcnow(),utcnow()))
assert client.post('/customer-campaigns/prepare',data={}).status_code==403
response=client.post('/customer-campaigns/prepare',data={'csrf':csrf},follow_redirects=False)
assert response.status_code==303,response.text
cid=int(response.headers['location'].rsplit('/',1)[1])
assert m.prepare(session['user_id'])==cid
campaign=one('SELECT * FROM customer_campaigns WHERE id=?',(cid,))
recipients=rows('SELECT * FROM customer_campaign_recipients WHERE campaign_id=?',(cid,))
assert len(recipients)==4
assert all(r['sources'] for r in recipients)
assert client.get('/customer-campaigns/'+str(cid)).status_code==200
assert EMAIL in client.get(f'/customer-campaigns/{cid}/preview').text
assert template_parameters(m.template_spec(campaign),campaign['plain_template'].replace('__UNSUBSCRIBE__','https://example.com/unsub'))==['https://example.com/unsub']
sendpath=f'/customer-campaigns/{cid}/send/email'
assert client.post(sendpath,data={'csrf':csrf,'confirmed':'yes'}).status_code==428
assert client.post('/customer-campaigns/schedule',data={'csrf':csrf,'enabled':'1','confirmed':'yes'}).status_code==428
calls=[]
def provider(*args,**kwargs):
    calls.append((args,kwargs));return 'ci-'+str(len(calls))
os.environ['ENABLE_EXTERNAL_ACTIONS']='1'
with patch('app.bootstrap.mfa_state',return_value={'mfa_enabled':1}),patch('app.bootstrap.recent_stepup',return_value=True),patch.object(m,'mailbox_connection',return_value={'status':'connected'}),patch.object(m,'official_send',provider):
    assert client.post(sendpath,data={'csrf':csrf}).status_code==400
    response=client.post(sendpath,data={'csrf':csrf,'confirmed':'yes'})
    assert response.status_code==200,response.text
    assert len(calls)==2
    assert client.post(sendpath,data={'csrf':csrf,'confirmed':'yes'}).status_code==409
    asyncio.run(m.deliver(cid,'email',session['user_id']))
    assert len(calls)==2
    assert calls[0][0][4][2].startswith(b'%PDF')
    assert all(v in calls[0][1]['html_body'] for v in (EMAIL,WEBSITE,PHONE))
    async def blocked(*args):raise WhatsAppBlocked('PENDING')
    with patch.object(m,'approved_template',blocked),patch.object(m.wa,'send',side_effect=AssertionError('Must not send unapproved template')):
        assert client.post(f'/customer-campaigns/{cid}/send/whatsapp',data={'csrf':csrf,'confirmed':'yes'}).status_code==200
        assert one("SELECT status FROM customer_campaign_channels WHERE campaign_id=? AND channel='whatsapp'",(cid,))['status']=='waiting_template'

# GET unsubscribe must never mutate, including mail security link scans.
wa_recipient=next(r for r in recipients if r['channel']=='whatsapp')
path='/marketing/unsubscribe/'+wa_recipient['unsubscribe_token']
assert client.get(path).status_code==200
assert not rows('SELECT * FROM marketing_suppressions')
assert client.post(path).status_code==200
assert one('SELECT status FROM customer_campaign_recipients WHERE id=?',(wa_recipient['id'],))['status']=='suppressed'
execute("UPDATE customer_campaign_channels SET status='sending' WHERE campaign_id=? AND channel='whatsapp'",(cid,))
attempts=[]
async def uncertain(*args,**kwargs):attempts.append(args);raise TimeoutError()
with patch.object(m.wa,'send',uncertain):
    asyncio.run(m.deliver(cid,'whatsapp',session['user_id']))
    execute("UPDATE customer_campaign_channels SET status='sending' WHERE campaign_id=? AND channel='whatsapp'",(cid,))
    asyncio.run(m.deliver(cid,'whatsapp',session['user_id']))
assert len(attempts)==1
assert one("SELECT COUNT(*) n FROM customer_campaign_recipients WHERE status='uncertain'")['n']==1

# Inspect the real MIME builder without connecting to an external mail server.
class SMTP:
    def send_message(self,msg):self.message=msg;return {}
    def close(self):pass
smtp=SMTP()
sent_imap = MagicMock()
sent_imap.list.return_value = ('OK', [b'(\\HasNoChildren \\Sent) "." "Sent"'])
sent_imap.append.return_value = ('OK', [b''])
with patch.object(spacemail,'password',return_value='fixture'), \
     patch.object(spacemail,'smtp_login',return_value=smtp), \
     patch.object(spacemail.imaplib,'IMAP4_SSL',return_value=sent_imap) as sent_connection:
    mid=spacemail.send(session['user_id'],'fixture@example.com','Subject','Plain',('brochure.pdf','application/pdf',m.PDF.read_bytes()),html_body='<b>Brochure</b>')
assert mid and smtp.message['From']==EMAIL
sent_connection.assert_called_once()
sent_imap.login.assert_called_once()
sent_imap.append.assert_called_once()
folder, flags, _, archived = sent_imap.append.call_args.args
assert folder == '"Sent"' and flags == '(\\Seen)' and archived == smtp.message.as_bytes(policy=policy.SMTP)
sent_imap.logout.assert_called_once()
assert smtp.message.get_body(preferencelist=('html',)).get_content().strip()=='<b>Brochure</b>'
assert next(smtp.message.iter_attachments()).get_content().startswith(b'%PDF')
# Recurring approval is MFA protected; daily runs use durable, unique day keys.
from datetime import datetime
from zoneinfo import ZoneInfo
schedule_path='/customer-campaigns/schedule'
daily_calls=[]
def daily_email(*args,**kwargs):daily_calls.append(('email',args[1]));return 'daily-email-'+str(len(daily_calls))
async def daily_wa(recipient,*args,**kwargs):
    daily_calls.append(('whatsapp',recipient));return {'messages':[{'id':'daily-wa-'+str(len(daily_calls))}]}
async def ready(*args):return True
date1=datetime(2070,1,2,9,0,tzinfo=ZoneInfo('Asia/Riyadh'))
clock=[date1]
with patch.object(m,'utcnow',side_effect=lambda:clock[0]),patch.object(campaign_cadence,'utcnow',side_effect=lambda:clock[0]),patch('app.bootstrap.mfa_state',return_value={'mfa_enabled':1}),patch('app.bootstrap.recent_stepup',return_value=True),patch('app.mfa_stepup.mfa_state',return_value={'mfa_enabled':1}),patch.object(m,'mailbox_connection',return_value={'status':'connected'}),patch.object(m,'official_send',daily_email),patch.object(m.wa,'send',daily_wa),patch.object(m,'approved_template',ready):
    assert client.post(schedule_path,data={'csrf':csrf,'enabled':'1'}).status_code==400
    assert client.post(schedule_path,data={'csrf':csrf,'enabled':'1','confirmed':'yes'}).status_code==200
    asyncio.run(m.daily_tick(date1.replace(hour=8)))
    assert not daily_calls
    async def parallel_tick():await asyncio.gather(m.daily_tick(date1),m.daily_tick(date1))
    asyncio.run(parallel_tick())
    assert len(daily_calls)==2,daily_calls  # Two email follow-ups; opted-out and uncertain WhatsApp excluded.
    asyncio.run(m.daily_tick(date1.replace(hour=12)))
    assert len(daily_calls)==2
    execute('INSERT INTO accounts(name,email,phone,status,created_at,updated_at) VALUES(?,?,?,?,?,?)',('New daily company','new@example.com','','lead',utcnow(),utcnow()))
    clock[0]=date1.replace(day=3)
    asyncio.run(m.daily_tick(clock[0]))
    assert len(daily_calls)==3  # the newly registered company joins the next day.
    assert len(rows('SELECT id FROM customer_campaigns WHERE campaign_key LIKE ?',('%2070-01-%',)))==2
    assert client.post(schedule_path,data={'csrf':csrf,'enabled':'0'}).status_code==200
    asyncio.run(m.daily_tick(date1.replace(day=4)))
    assert len(daily_calls)==3
    assert client.post(schedule_path,data={'csrf':csrf,'enabled':'1','confirmed':'yes'}).status_code==200
    with patch.object(m,'content_digest',return_value='changed-artwork'):
        asyncio.run(m.daily_tick(date1.replace(day=4)))
    assert not one('SELECT enabled FROM customer_campaign_schedule WHERE id=1')['enabled']
    assert len(daily_calls)==3
from app.mail_delivery import MailRecipientRejected, MailConnectionFailed
import smtplib
from email.utils import format_datetime
with patch.object(spacemail,'password',return_value='fixture'),patch.object(spacemail,'smtp_login',side_effect=TimeoutError('private')):
    try:spacemail.send(session['user_id'],'fixture@example.com','Subject','Plain')
    except MailConnectionFailed as exc:assert 'private' not in str(exc)
    else:raise AssertionError('connection failure must be classified')
with patch.object(spacemail,'password',return_value='fixture'),patch.object(spacemail,'smtp_login',return_value=smtp),patch.object(smtp,'send_message',side_effect=smtplib.SMTPRecipientsRefused({'fixture@example.com':(550,b'private response')})):
    try:spacemail.send(session['user_id'],'fixture@example.com','Subject','Plain')
    except MailRecipientRejected as exc:assert exc.permanent and 'private' not in str(exc)
    else:raise AssertionError('recipient rejection must be classified')
for i in range(3):
    execute('INSERT INTO accounts(name,email,status,created_at,updated_at) VALUES(?,?,?,?,?)',(f'Repair fixture {i}',f'repair-{i}@example.com','lead',utcnow(),utcnow()))
repair_cid=m.prepare(session['user_id'],date1.replace(day=5).date())
execute("UPDATE customer_campaign_channels SET status='sending' WHERE campaign_id=? AND channel='email'",(repair_cid,))
repair_calls=[]
def recipient_failure(*args,**kwargs):
    repair_calls.append(args[1])
    if len(repair_calls)==1:raise MailRecipientRejected(550)
    return 'repair-'+str(len(repair_calls))
with patch.object(m,'official_send',recipient_failure):asyncio.run(m.deliver(repair_cid,'email',session['user_id']))
assert len(repair_calls)==3
assert one("SELECT COUNT(*) n FROM customer_campaign_recipients WHERE campaign_id=? AND status='sent'",(repair_cid,))['n']==2
assert one("SELECT COUNT(*) n FROM marketing_suppressions WHERE channel='email' AND recipient=?",(repair_calls[0],))['n']==1
assert one("SELECT status FROM customer_campaign_channels WHERE campaign_id=? AND channel='email'",(repair_cid,))['status']=='completed_with_issues'
notice_recipient=repair_calls[1]
execute('''INSERT INTO spacemail_inbox(user_id,uidvalidity,uid,sender,subject,body,received,imported_at)
    VALUES(?,?,?,?,?,?,?,?)''',(session['user_id'],'repair',1,'mailer-daemon@bounces.jellyfish.systems',
    'Delivery Status Notification (Failure)',
    'Delivery to the following recipient failed permanently: '+notice_recipient+'\nNo MX server found',
    format_datetime(utcnow().replace(microsecond=0)+__import__('datetime').timedelta(seconds=2)),utcnow()))
m.reconcile_bounces(session['user_id']);m.reconcile_bounces(session['user_id'])
assert one("SELECT status FROM customer_campaign_recipients WHERE campaign_id=? AND recipient=?",(repair_cid,notice_recipient))['status']=='bounced'
assert one("SELECT COUNT(*) n FROM marketing_suppressions WHERE channel='email' AND recipient=?",(notice_recipient,))['n']==1
print('PASS: recipient refusal continues batch; pre-send failures classified; bounces reconciled and permanently failed addresses suppressed without resending.')
print('PASS: daily Riyadh schedule, MFA approval, same-day non-duplication, parallel workers, next-day new recipients only, bounded follow-up, stop control, approved artwork fingerprint.')
print('PASS: customer roster deduplication, public PDF, immutable approval, MFA, HTML+PDF MIME, template gate, unsubscribe, receipts, uncertain-send non-retry.')
with psycopg.connect(url,autocommit=True) as conn:conn.execute('DROP SCHEMA '+schema+' CASCADE')
