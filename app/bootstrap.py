import os
from fastapi.responses import JSONResponse,RedirectResponse
from app.zernio_whatsapp import router as zernio_whatsapp_router
from app.whatsapp_inbox import router as whatsapp_inbox_router
from app.main import app
from app.zernio_receiver import router as zernio_receiver_router
from app.verification import router as verification_router
from app.intelligence_ui import router as intelligence_router
from app.sales_copilot import router as sales_copilot_router
from app.outbound import router as outbound_router
from app.gmail_oauth import router as gmail_oauth_router
from app.revenue_sales import router as revenue_sales_router
from app.sales_workspace import router as sales_workspace_router
from app.followup_automation import router as followup_automation_router
from app.inbound_sales import router as inbound_sales_router
from app.inbound_actions import router as inbound_actions_router
from app.quote_builder import router as quote_builder_router
from app.quote_pricing import router as quote_pricing_router
from app.quote_workflow import router as quote_workflow_router
from app.operations_control import router as operations_control_router
from app.control_tower import router as control_tower_router
from app.ceo_command import router as ceo_command_router
from app.customer360 import router as customer360_router
from app.customer_followup import router as customer_followup_router
from app.customer_success import router as customer_success_router
from app.revenue_growth import router as revenue_growth_router
from app.management_autopilot import router as management_autopilot_router
from app.security_governance import router as security_governance_router,csrf_guard
from app.team_rbac import router as team_rbac_router
from app.identity_hardening import router as identity_hardening_router
from app.fine_permissions import router as fine_permissions_router,has_permission
from app.mfa_stepup import router as mfa_stepup_router,mfa_state,recent_stepup
from app import mfa_schema_compat
from app import mfa_recovery  # initialize MFA attempt storage; recovery routes stay disabled
from app.security_operations import router as security_operations_router
from app.incident_response import router as incident_response_router
from app.retell_integration import router as retell_integration_router
from app.phone_sales import router as phone_sales_router
from app.crm_contacts import router as crm_contacts_router
from app.data_import import router as data_import_router
from app.drivers_management import router as drivers_management_router
from app.whatsapp_integration import router as whatsapp_integration_router
from app.command_assistant import router as command_assistant_router
from app.naqliat_connector import router as naqliat_connector_router
from app.freight_workflow import router as freight_workflow_router
from app.shipping_agents import router as shipping_agents_router
from app.saber_workflow import router as saber_workflow_router
from app.social_content import router as social_content_router
from app.social_publishing import router as social_publishing_router
from app.media_settings import router as media_settings_router
from app.runway_settings import router as runway_settings_router
from app.runway_studio import router as runway_studio_router,register_worker as register_runway_worker
from app.media_studio import router as media_studio_router,register_worker as register_media_worker
from app.advert_studio import router as advert_studio_router,register_worker as register_advert_worker
from app.production_monitor import router as production_monitor_router,register_worker as register_monitor_worker
from app.readiness import router as readiness_router
from app.storage import get_session,one,execute,utcnow
ROLE_PREFIX={'admin':None,'sales':('/operations','/control-tower','/security','/soc','/incidents','/team','/permissions'),'customs':('/sales-center','/sales-copilot','/outbound','/quotes','/quote-workflow','/revenue-growth','/customer-success','/security','/soc','/incidents','/team','/permissions','/phone-sales','/crm/contacts'),'transport':('/sales-center','/sales-copilot','/outbound','/quotes','/quote-workflow','/revenue-growth','/customer-success','/security','/soc','/incidents','/team','/permissions','/phone-sales','/crm/contacts'),'finance':('/operations','/control-tower','/outbound','/sales-inbox','/security','/soc','/incidents','/team','/permissions','/phone-sales','/crm/contacts'),'viewer':()}
SENSITIVE=[('manage_media','POST','/runway-studio/','/run'),('manage_media','POST','/settings/runway',''),('manage_media','POST','/media-studio/','/run'),('manage_media','POST','/settings/media',''),('manage_social','POST','/settings/social',''),('publish_social','POST','/content-center/','/schedule'),('send_email','POST','/outbound/','/send'),('send_email','POST','/mail-agent/','/send'),('send_email','POST','/declarations/','/send'),('send_email','POST','/mail-agent/settings',''),('send_email','POST','/shipping-agent-messages/','/send'),('send_whatsapp','POST','/commands/broadcast/','/send'),('make_phone_call','POST','/freight-workflow/','/contact-owner'),('approve_quote','POST','/quotes/','/approve-commercial'),('approve_pricing','POST','/quotes/','/approve-pricing'),('accept_quote','POST','/quotes/','/accept'),('manage_gmail','POST','/settings/email',''),('manage_users','POST','/team/',''),('edit_operations','POST','/operations/',''),('edit_operations','POST','/control-tower/','')]
def role_allowed(request,s):
 if not s:return True
 role=s.get('role','viewer');path=request.url.path
 if role=='admin':return True
 if role=='viewer':return request.method in ('GET','HEAD','OPTIONS') and path not in ('/security','/soc','/incidents','/team','/permissions') and not path.startswith('/auth/google')
 return not any(path==p or path.startswith(p+'/') for p in ROLE_PREFIX.get(role,()))
def sensitive_permission(request):
 path=request.url.path
 if request.method=='POST' and path in ('/whatsapp-assistant/settings','/whatsapp-assistant/accept','/whatsapp-inbox/takeover'):return 'send_whatsapp'
 if request.method=='POST' and path.startswith('/whatsapp-inbox/drafts/') and path.endswith('/send'):return 'send_whatsapp'
 if request.method=='POST' and path.startswith('/customer-campaigns/'):
  if path.endswith('/send/email') or path=='/customer-campaigns/schedule':return 'send_email'
  if path.endswith('/send/whatsapp') or path.endswith('/template'):return 'send_whatsapp'
 if request.method=='POST' and path=='/settings/whatsapp/channel/templates':return 'send_whatsapp'
 if request.method=='POST' and path.startswith('/commands/broadcast/') and (path.endswith('/refresh-preview') or '/recovery/' in path):
  return 'send_whatsapp'
 if request.method=='POST' and path.startswith('/freight-workflow/') and path.endswith(('/test-owner-inquiry','/owner-delivery/reconcile')):
  return 'send_whatsapp'
 if request.method=='POST' and path.startswith('/freight-workflow/') and path.endswith('/contact-owner'):
  return 'send_whatsapp' if os.getenv('FREIGHT_OWNER_CONTACT_CHANNEL','retell').lower()=='whatsapp' else 'make_phone_call'
 if request.method=='POST' and path.startswith('/tracking-updates/') and path.endswith('/send'):return 'send_whatsapp'
 if request.method=='POST' and (path=='/production-monitor/settings' or (path.startswith('/production-monitor/') and path.endswith('/send-support'))):return 'send_email'
 if request.method=='POST' and path.startswith('/advert-studio/') and path.endswith('/run'):return 'manage_media'
 for perm,method,prefix,suffix in SENSITIVE:
  if request.method==method and path.startswith(prefix) and (not suffix or path.endswith(suffix)):return perm
 return None
@app.middleware('http')
async def enterprise_security_guard(request,call_next):
 if request.url.path not in ('/webhooks/retell','/webhooks/whatsapp','/webhooks/twilio/whatsapp','/webhooks/zernio') and not csrf_guard(request):
  code=429 if request.url.path=='/login' else 403;return JSONResponse({'detail':'Too many login requests' if code==429 else 'Cross-site mutation blocked'},status_code=code)
 sess=get_session(request.cookies.get('gla_session'))
 if sess:
  u=one('SELECT is_active,must_change_password FROM users WHERE id=?',(sess['user_id'],))
  if not u or not u.get('is_active',1):execute('DELETE FROM sessions WHERE id=?',(sess['id'],));return RedirectResponse('/login',303)
  execute('UPDATE sessions SET last_seen_at=? WHERE id=?',(utcnow(),sess['id']))
  if u.get('must_change_password') and not (request.url.path.startswith('/identity') or request.url.path.startswith('/mfa') or request.url.path in ('/logout','/api/v50/health')):return RedirectResponse('/identity',303)
 if not role_allowed(request,sess):return JSONResponse({'detail':'Role does not permit this action'},status_code=403)
 perm=sensitive_permission(request)
 if perm and sess:
  if not has_permission(sess,perm):return JSONResponse({'detail':'Permission does not permit this action','permission':perm},status_code=403)
  m=mfa_state(sess['user_id'])
  if not m or not m.get('mfa_enabled'):return JSONResponse({'detail':'MFA enrollment required for this sensitive action','mfa_setup':'/mfa','permission':perm},status_code=428)
  from app.manual_email_policy import is_manual_outbound_send,official_manual_send_without_stepup
  official_send=False
  if perm=='send_email' and is_manual_outbound_send(request.method,request.url.path):
   from app.gmail_oauth import connection
   official_send=official_manual_send_without_stepup(request.method,request.url.path,connection(sess['user_id']))
  if not recent_stepup(sess['id']) and not official_send:return JSONResponse({'detail':'Recent MFA step-up required','step_up':'/mfa/step-up?next='+(request.url.path.rsplit('/',2)[0] if request.url.path.endswith('/owner-delivery/reconcile') else request.url.path.rsplit('/',1)[0] if request.url.path in ('/settings/social/refresh','/settings/runway/check') or '/recovery/' in request.url.path or request.url.path.endswith(('/contact-owner','/test-owner-inquiry','/refresh-preview')) or (request.url.path.startswith('/runway-studio/') and request.url.path.endswith('/run')) or (request.url.path.startswith('/whatsapp-inbox/drafts/') and request.url.path.endswith('/send')) or request.url.path in ('/whatsapp-assistant/settings','/whatsapp-assistant/accept') else '/settings/whatsapp/channel' if request.url.path=='/settings/whatsapp/channel/templates' else request.url.path),'permission':perm},status_code=428)
 from app.live_activity import tracked_request
 response=await tracked_request(request,call_next,sess);response.headers['X-Content-Type-Options']='nosniff';response.headers['X-Frame-Options']='DENY';response.headers['Referrer-Policy']='no-referrer' if request.url.path=='/customer-followup' or request.url.path.startswith('/api/v7/customer-followup') else 'same-origin';response.headers['Permissions-Policy']='camera=(), microphone=(self), geolocation=()' if request.url.path in ('/retell-web-test','/commands') or request.url.path.startswith('/office') else 'camera=(), microphone=(), geolocation=()';return response
for r in (verification_router,intelligence_router,sales_copilot_router,outbound_router,gmail_oauth_router,revenue_sales_router,sales_workspace_router,followup_automation_router,inbound_sales_router,inbound_actions_router,quote_builder_router,quote_pricing_router,quote_workflow_router,operations_control_router,control_tower_router,ceo_command_router,customer360_router,customer_success_router,revenue_growth_router,management_autopilot_router,security_governance_router,team_rbac_router,identity_hardening_router,fine_permissions_router,mfa_stepup_router,security_operations_router,incident_response_router,retell_integration_router,phone_sales_router,crm_contacts_router):app.include_router(r)
app.include_router(data_import_router)
app.include_router(customer_followup_router)
app.include_router(drivers_management_router)
from app.carrier_directory import router as carrier_directory_router, init_storage as init_carrier_storage
init_carrier_storage()
app.include_router(carrier_directory_router)
app.include_router(whatsapp_integration_router)
app.include_router(zernio_whatsapp_router)
app.include_router(whatsapp_inbox_router)
app.include_router(command_assistant_router)
app.include_router(naqliat_connector_router)
app.include_router(freight_workflow_router)
from app.broadcast_recovery import router as broadcast_recovery_router, init_storage as init_recovery_storage
init_recovery_storage()
app.include_router(broadcast_recovery_router)
app.include_router(shipping_agents_router)
app.include_router(saber_workflow_router)
app.include_router(social_content_router)
app.include_router(social_publishing_router)
app.include_router(media_settings_router)
from app.carrier_tracking_api import router as carrier_tracking_router
app.include_router(carrier_tracking_router)
app.include_router(runway_settings_router)
app.include_router(runway_studio_router)
register_runway_worker(app)
app.include_router(media_studio_router)
register_media_worker(app)
app.include_router(advert_studio_router)
register_advert_worker(app)
app.include_router(production_monitor_router)
register_monitor_worker(app)

app.include_router(zernio_receiver_router)
from app.zernio_receiver import register_worker as register_zernio_jobs
register_zernio_jobs(app)
from app.office_scorecard import register_worker as register_office_review
register_office_review(app)
from app.clearance_handoff import register_worker as register_clearance_handoff
register_clearance_handoff(app)
from app.market_watch import register_worker as register_market_watch
register_market_watch(app)
from app.social_publishing import register_follow_up as register_video_follow_up
register_video_follow_up(app)
from app.lead_enrichment import register_worker as register_lead_enrichment
register_lead_enrichment(app)
app.include_router(readiness_router)

from app.spacemail import router as spacemail_router, register_worker as register_spacemail_worker
app.include_router(spacemail_router)
from app.portal_accounts import router as portal_accounts_router  # owner 31 Dec 2026: the office signs in to portals itself
app.include_router(portal_accounts_router)
register_spacemail_worker(app)

from app.agent_operations import router as agent_operations_router
app.include_router(agent_operations_router)

from app.official_replies import router as official_replies_router, register_worker as register_official_replies_worker
app.include_router(official_replies_router)
register_official_replies_worker(app)

from app.customer_marketing import router as customer_marketing_router, register_worker as register_customer_marketing_worker
app.include_router(customer_marketing_router)
register_customer_marketing_worker(app)

from app import publication_reports


# Internal document preparation; deliberately no Fasah connector or worker.
from app.fasah_workspace import router as fasah_workspace_router
app.include_router(fasah_workspace_router)

# Manual, separately verified prospect introductions. No worker or scheduler.
from app.prospect_outreach import router as prospect_outreach_router
app.include_router(prospect_outreach_router)
from app.daily_prospects import router as daily_prospects_router, init as init_daily_prospects
init_daily_prospects()
app.include_router(daily_prospects_router)
from app.mail_agent import router as mail_agent_router, register_worker as register_mail_agent_worker, init as init_mail_agent
init_mail_agent()
app.include_router(mail_agent_router)
register_mail_agent_worker(app)
from app.employees import init as init_employees
init_employees()
from app.declarations import router as declarations_router, init as init_declarations
init_declarations()
app.include_router(declarations_router)

# Manual operational subledger; no financial import, bank connector or background worker.
from app.finance_schema import init_storage as init_finance_storage
init_finance_storage()
from app.finance_workspace import router as finance_workspace_router
app.include_router(finance_workspace_router)
from app import finance_files, finance_seed
finance_files.init_storage()
app.include_router(finance_files.router)
from app import import_split
app.include_router(import_split.router)
finance_seed.register_worker(app)

from app.whatsapp_agent import router as whatsapp_agent_router, register_worker as register_whatsapp_agent_worker
app.include_router(whatsapp_agent_router)
register_whatsapp_agent_worker(app)
from app.whatsapp_takeover_control import register as register_whatsapp_takeover
register_whatsapp_takeover(app)
from app import auto_handoff
auto_handoff.install()

from app.whatsapp_document_review import router as whatsapp_document_review_router
from app.whatsapp_outgoing_diagnostic import router as whatsapp_outgoing_diagnostic_router
app.include_router(whatsapp_document_review_router)
app.include_router(whatsapp_outgoing_diagnostic_router)

from app.comment_responder import router as comment_router, register_worker as register_comment_worker
app.include_router(comment_router)
register_comment_worker(app)
from app.comment_autoreply import register_worker as register_auto_comment_worker
register_auto_comment_worker(app)

# Additive company-only archive; disabled until reviewed migration/activation.
from app import company_documents
if company_documents.ENABLED:
 company_documents.init_storage()
app.include_router(company_documents.router)

# Direct Meta (Facebook Page + Instagram) connection and the owner-authorised daily poster.
from app.meta_connect import router as meta_connect_router, init as init_meta_connect
init_meta_connect()
app.include_router(meta_connect_router)
from app.daily_poster import router as daily_poster_router, init as init_daily_poster, register_worker as register_daily_poster_worker
init_daily_poster()
app.include_router(daily_poster_router)
register_daily_poster_worker(app)
# Independent English morning edition; activation does not change the Arabic worker.
from app import claude_requests
claude_requests.init()
app.include_router(claude_requests.router)
from app import shadrisi_marketing
shadrisi_marketing.init()
app.include_router(shadrisi_marketing.router)
shadrisi_marketing.register_worker(app)

from app import daily_poster_english
daily_poster_english.init()
app.include_router(daily_poster_english.router)
daily_poster_english.register_worker(app)
from app.billing_rules import router as billing_rules_router, init as init_billing_rules
init_billing_rules()
app.include_router(billing_rules_router)
from app.owner_briefing import register_worker as register_owner_briefing, init as init_owner_briefing
init_owner_briefing()
register_owner_briefing(app)
from app.collections_desk import router as collections_router
app.include_router(collections_router)
from app.load_broadcast import init as init_load_broadcast
init_load_broadcast()
from app.owner_negotiation import init as init_owner_negotiation
init_owner_negotiation()
from app.transport_desk import init as init_transport_desk, register_worker as register_transport_desk, router as transport_desk_router
init_transport_desk()
register_transport_desk(app)
app.include_router(transport_desk_router)
from app.container_returns import router as container_returns_router, register_worker as register_container_returns, init as init_container_returns
init_container_returns()
register_container_returns(app)
app.include_router(container_returns_router)
from app.line_desk import router as line_desk_router, register_worker as register_line_desk, init as init_line_desk
init_line_desk()
from app.fasah_containers import init as init_fasah_containers
init_fasah_containers()
register_line_desk(app)
app.include_router(line_desk_router)
from app.video_publish import router as video_publish_router, init as init_video_publish
init_video_publish()
app.include_router(video_publish_router)
from app.agent_runner import router as agent_runner_router, init as init_agent_runner, register_worker as register_runner_watch
init_agent_runner()
register_runner_watch(app)
app.include_router(agent_runner_router)
from app.fasah_tracking import register_worker as register_fasah_tracking, init as init_fasah_tracking
init_fasah_tracking()
register_fasah_tracking(app)
from app.prospect_replies import register_worker as register_prospect_replies
register_prospect_replies(app)
from app.customer_care import register_worker as register_customer_care
register_customer_care(app)
from app.driver_quotes import register_worker as register_driver_quotes
register_driver_quotes(app)
from app.carrier_partners import register_worker as register_carrier_partners
register_carrier_partners(app)
from app.invoice_collection import register_worker as register_invoice_collection
register_invoice_collection(app)
from app.daily_statements import register_worker as register_daily_statements
register_daily_statements(app)
from app.shadrisi_exchange import register_worker as register_shadrisi
register_shadrisi(app)
from app.shadra_ledger import register_worker as register_shadra_ledger
register_shadra_ledger(app)
from app.marketing_desk import register_worker as register_marketing_desk
register_marketing_desk(app)
from app.ops_watch import register_worker as register_ops_watch
register_ops_watch(app)
from app.do_chain import register_worker as register_do_chain
register_do_chain(app)
from app.payment_papers import register_worker as register_payment_papers
register_payment_papers(app)
from app.prospect_followups import register_worker as register_prospect_followups
register_prospect_followups(app)
from app.campaign_relaunch import register_worker as register_campaign_relaunch
register_campaign_relaunch(app)
from app.wa_follow import register_worker as register_wa_follow
register_wa_follow(app)
from app.price_calculator import router as price_calculator_router, init as init_price_calculator
init_price_calculator()
app.include_router(price_calculator_router)
from app.fasah_docs import router as fasah_docs_router, init as init_fasah_docs
init_fasah_docs()
app.include_router(fasah_docs_router)
from app.precheck import router as precheck_router, init as init_precheck
init_precheck()
app.include_router(precheck_router)
from app.agent_learning import register_worker as register_agent_learning
register_agent_learning(app)
from app.no_wait import register_worker as register_no_wait
register_no_wait(app)
from app.shipment_tracking import register_worker as register_shipment_tracking
register_shipment_tracking(app)
from app.documents_index import router as documents_index_router
app.include_router(documents_index_router)  # before /office/{key}
from app.virtual_office import router as virtual_office_router
app.include_router(virtual_office_router)
from app.reem_maps import router as reem_maps_router
app.include_router(reem_maps_router)
from app import reem_workflow
reem_workflow.init()
app.include_router(reem_workflow.router)
reem_workflow.register_worker(app)
from app import secretary_requests
app.include_router(secretary_requests.router)
secretary_requests.register_worker(app)
from app import stock_video
stock_video.init()
stock_video.resume_interrupted()
from app import video_director
video_director.init()
video_director.register_worker()


def _shipment_backfill():
    import time
    time.sleep(60)
    try:
        from app import shipment_files
        print('SHIPMENT_BACKFILL', shipment_files.backfill(), flush=True)
    except Exception as exc:
        print('SHIPMENT_BACKFILL_FAILED', type(exc).__name__, str(exc)[:160], flush=True)
    try:  # official mail of the last 14 days into the shipment files it names (every desk reads it)
        from app import shipment_activity
        shipment_activity.backfill()
        from app import line_mail  # line emails of the last days that nobody answered (owner, 5 Dec 2026)
        line_mail.backfill()
        from app import group_documents  # group PDFs of the last 2 days that were never read
        group_documents.backfill()
    except Exception as exc:
        print('SHIPMENT_ACTIVITY_BACKFILL_FAILED', type(exc).__name__, str(exc)[:160], flush=True)


import threading as _threading
_threading.Thread(target=_shipment_backfill, daemon=True).start()
from app import clearance_card
clearance_card.install()
app.include_router(clearance_card.router)
