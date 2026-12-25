import os,html,urllib.parse,re
import httpx
from fastapi import APIRouter,Request,HTTPException
from fastapi.responses import HTMLResponse,RedirectResponse,FileResponse,JSONResponse
from app.storage import db,get_session,one,execute,utcnow,log,verify_password
router=APIRouter()
RETELL_API_KEY=os.getenv('RETELL_API_KEY','')
RETELL_AGENT_ID=os.getenv('RETELL_AGENT_ID','')
RETELL_FROM_NUMBER=os.getenv('RETELL_FROM_NUMBER','')
PHONE_CALLS_TEST_MODE=os.getenv('PHONE_CALLS_TEST_MODE','1')=='1'
TEST_PHONE_RECIPIENT=os.getenv('TEST_PHONE_RECIPIENT','')
RETELL_TRANSFER_SAFE=os.getenv('RETELL_TRANSFER_SAFE','0')=='1'
def init():
 with db() as c:
  c.execute('''CREATE TABLE IF NOT EXISTS phone_call_actions(id BIGSERIAL PRIMARY KEY,opportunity_id BIGINT NOT NULL REFERENCES opportunities(id) ON DELETE CASCADE,contact_id BIGINT REFERENCES sales_contacts(id) ON DELETE SET NULL,phone TEXT NOT NULL,objective TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'draft',approval_id BIGINT REFERENCES approvals(id) ON DELETE SET NULL,provider TEXT NOT NULL DEFAULT 'retell',provider_call_id TEXT,last_error TEXT,created_by BIGINT,approved_by BIGINT,created_at TIMESTAMPTZ NOT NULL,approved_at TIMESTAMPTZ,started_at TIMESTAMPTZ,updated_at TIMESTAMPTZ NOT NULL)''')
  c.execute("ALTER TABLE phone_call_actions ADD COLUMN IF NOT EXISTS authorization_evidence TEXT NOT NULL DEFAULT ''")
  c.execute("ALTER TABLE phone_call_actions ADD COLUMN IF NOT EXISTS language TEXT NOT NULL DEFAULT 'ar'")
  c.execute("""CREATE TABLE IF NOT EXISTS retell_phone_pilot_calls(request_key TEXT PRIMARY KEY,user_id BIGINT NOT NULL,sender_ending TEXT NOT NULL,recipient_ending TEXT NOT NULL,status TEXT NOT NULL,provider_call_id TEXT,last_error TEXT,created_at TIMESTAMPTZ NOT NULL,updated_at TIMESTAMPTZ NOT NULL)""")
init()
def e(v):return html.escape(str(v or ''))
def form(raw):return {k:v[0] for k,v in urllib.parse.parse_qs(raw.decode(),keep_blank_values=True).items()}
def normalize_phone(v):
 v=(v or '').strip()
 if v.startswith(' '):v='+'+v.lstrip()
 v=re.sub(r'[\s\-()]+','',v)
 if v.startswith('00'):v='+'+v[2:]
 return v
def sess(r):
 s=get_session(r.cookies.get('gla_session'))
 if not s:raise HTTPException(401)
 return s

@router.get('/static/retell-web-client.js',include_in_schema=False)
def retell_web_client_bundle():
 return FileResponse(os.path.join(os.path.dirname(__file__),'static','retell-web-client.js'),media_type='text/javascript',headers={'Cache-Control':'public, max-age=31536000, immutable'})

@router.get('/retell-web-test',response_class=HTMLResponse)
def web_test_page(r:Request):
 s=sess(r)
 return HTMLResponse(f'''<!doctype html><html lang="ar" dir="rtl"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>اختبار وكيل آفاق طويق</title><style>body{{font-family:Arial;background:#f4f7fb;color:#17202a;display:grid;place-items:center;min-height:90vh}}.box{{background:#fff;max-width:560px;width:90%;padding:28px;border-radius:18px;box-shadow:0 8px 30px #0002}}input,button{{box-sizing:border-box;width:100%;padding:13px;margin:7px 0;border-radius:9px;border:1px solid #ccd4df}}button{{background:#155eef;color:white;font-weight:bold;cursor:pointer}}button.stop{{background:#b42318}}#status{{padding:12px;background:#eef4ff;border-radius:9px;margin:10px 0}}#transcript{{white-space:pre-wrap;max-height:260px;overflow:auto}}</style><div class=box><h1>اختبار صوت ريم</h1><p>تحدث مباشرة مع الوكيل الصوتي عبر ميكروفون المتصفح، دون رقم هاتف. تحقق من تعريف ريم بصفتها مساعدة رقمية واختبر أسلوب الحديث.</p><input id=password type=password autocomplete=current-password placeholder="كلمة مرور الحساب"><button id=start disabled>بدء الاختبار الصوتي</button><button id=stop class=stop disabled>إنهاء المكالمة</button><div id=status>جارٍ تحميل مشغّل الصوت...</div><div id=transcript></div></div><script type=module>const start=document.querySelector('#start'),stop=document.querySelector('#stop'),status=document.querySelector('#status'),transcript=document.querySelector('#transcript');let client;try{{const sdk=await import('/static/retell-web-client.js?v=retell-v3-20261225');client=new sdk.RetellWebClient();status.textContent='جاهز — أدخل كلمة المرور ثم اضغط بدء الاختبار';start.disabled=false}}catch(e){{status.textContent='تعذر تحميل مشغّل Retell. حدّث الصفحة أو جرّب Chrome.'}}if(client){{client.on('call_started',()=>{{status.textContent='المكالمة متصلة — تحدث الآن';start.disabled=true;stop.disabled=false}});client.on('update',u=>{{transcript.textContent=(u.transcript||[]).map(x=>(x.role==='agent'?'الوكيل: ':'أنت: ')+x.content).join('\\n')}});client.on('call_ended',()=>{{status.textContent='انتهت المكالمة';start.disabled=false;stop.disabled=true}});client.on('error',e=>{{status.textContent='تعذر تشغيل المكالمة: '+String(e);start.disabled=false;stop.disabled=true;try{{client.stopCall()}}catch{{}}}});start.onclick=async()=>{{start.disabled=true;status.textContent='جارٍ الاتصال...';const body=new URLSearchParams({{csrf:'{e(s['csrf'])}',password:document.querySelector('#password').value}});try{{const response=await fetch('/retell-web-test/start',{{method:'POST',cache:'no-store',headers:{{'Content-Type':'application/x-www-form-urlencoded'}},body}});const data=await response.json();if(!response.ok){{status.textContent=data.detail||'فشل بدء الاختبار';start.disabled=false;return}}await client.startCall({{callId:data.call_id,accessToken:data.access_token,transport:data.transport,iceServers:data.ice_servers}})}}catch(e){{status.textContent='تعذر بدء الصوت. تأكد من السماح للميكروفون ثم حاول مجددًا';start.disabled=false}}}};stop.onclick=()=>client.stopCall()}}</script>''')

@router.post('/retell-web-test/start')
async def start_web_test(r:Request):
 s=sess(r);d=form(await r.body())
 if d.get('csrf')!=s['csrf']:raise HTTPException(403)
 import datetime
 since=utcnow()-datetime.timedelta(minutes=15);fails=one("SELECT COUNT(*) n FROM mfa_attempts WHERE user_id=? AND kind='web_call_password' AND success=0 AND created_at>=?",(s['user_id'],since))
 if int((fails or {}).get('n') or 0)>=5:raise HTTPException(429,'Too many password attempts; try again later')
 u=one('SELECT password_hash FROM users WHERE id=?',(s['user_id'],));password_ok=bool(u and verify_password(d.get('password',''),u['password_hash']))
 execute('INSERT INTO mfa_attempts(user_id,session_id,kind,success,ip_address,created_at) VALUES(?,?,?,?,?,?)',(s['user_id'],s['id'],'web_call_password',1 if password_ok else 0,r.client.host if r.client else None,utcnow()))
 if not password_ok:raise HTTPException(400,'Invalid account password')
 if not RETELL_API_KEY or not RETELL_AGENT_ID:raise HTTPException(503,'Retell web-call configuration incomplete')
 payload={'agent_id':RETELL_AGENT_ID,'agent_version':'latest','metadata':{'pilot_test':True,'initiated_by_user_id':s['user_id']},'retell_llm_dynamic_variables':{'call_objective':voice_objective('Authorized browser voice test; collect shipment requirements and offer a written quotation for human review.','ar')}}
 try:
  async with httpx.AsyncClient(timeout=15) as client:resp=await client.post('https://api.retellai.com/v3/create-web-call',headers={'Authorization':'Bearer '+RETELL_API_KEY,'Content-Type':'application/json'},json=payload)
  if resp.status_code>=300:
   try:detail=str((resp.json() or {}).get('message') or (resp.json() or {}).get('detail') or '')
   except Exception:detail=''
   raise HTTPException(502,('Retell HTTP '+str(resp.status_code)+((': '+detail) if detail else ''))[:500])
  data=resp.json();token=str(data.get('access_token') or '');cid=str(data.get('call_id') or '')
  transport=data.get('transport');ice_servers=data.get('ice_servers')
  if not token or not cid or not isinstance(transport,str) or not transport or not isinstance(ice_servers,list):raise HTTPException(502,'Retell did not return complete v3 web-call connection details')
  log(s['user_id'],'retell_web_test_started','retell_call',None,'Authorized Retell browser web call created: '+cid[:80])
  return JSONResponse({'access_token':token,'call_id':cid,'transport':transport,'ice_servers':ice_servers},headers={'Cache-Control':'no-store'})
 except HTTPException:raise
 except Exception:raise HTTPException(502,'Retell web-call request failed')
VOICE_LANGUAGES={'ar':'العربية (خليجية طبيعية)','en':'English','zh':'中文'}
def voice_objective(objective,language='ar'):
 # Per-call objectives are passed to the existing Retell agent, which must use
 # the call_objective dynamic variable. The provider voice/language still needs testing.
 preferred={'ar':'Arabic (natural Gulf Arabic)','en':'English','zh':'Mandarin Chinese'}.get(language,'Arabic')
 return ("You are Reem, Afaq Tuwaiq's AI voice assistant for sales. Introduce yourself as an AI assistant, not a human. "
         "Ask whether now is a suitable time and whether the customer agrees to discuss their shipment. Let them speak, "
         "use short natural responses and clarify shipment origin, destination, cargo, timing and preferred follow-up. "
         "If they decline or ask to stop, politely end the call. Do not invent prices, commitments, or request confidential documents. "
         "Preferred language: "+preferred+". Follow the customer's language if supported. Call objective: "+(objective or '')[:1500])


def _pilot_phone_ready():
 return (PHONE_CALLS_TEST_MODE and RETELL_TRANSFER_SAFE and bool(RETELL_API_KEY and RETELL_AGENT_ID)
         and bool(re.fullmatch(r'\+[1-9]\d{7,14}',normalize_phone(RETELL_FROM_NUMBER)))
         and bool(re.fullmatch(r'\+[1-9]\d{7,14}',normalize_phone(TEST_PHONE_RECIPIENT))))

@router.get('/retell-phone-test',response_class=HTMLResponse)
def retell_phone_test_page(r:Request):
 import uuid
 s=sess(r)
 if s.get('role')!='admin':raise HTTPException(403)
 ready=_pilot_phone_ready()
 sender=e(normalize_phone(RETELL_FROM_NUMBER)[-4:] or '—')
 recipient=e(normalize_phone(TEST_PHONE_RECIPIENT)[-4:] or '—')
 last=one('SELECT status,provider_call_id,last_error FROM retell_phone_pilot_calls WHERE user_id=? ORDER BY created_at DESC LIMIT 1',(s['user_id'],))
 statuses={'launching':'جارٍ إرسال الطلب','started':'تم قبول طلب المكالمة لدى Retell؛ انتظر رنين الهاتف','rejected':'لم يقبل مزود الاتصال الطلب','needs_review':'النتيجة غير مؤكدة؛ راجع سجل المكالمات قبل المحاولة مرة أخرى'}
 result=('<p class="notice">'+e(statuses.get(last['status'],last['status']))+(' — '+e(last['last_error']) if last.get('last_error') else '')+'</p>') if last else ''
 message='جاهز للاختبار الهاتفي' if ready else 'إعدادات الاتصال الهاتفي غير مكتملة؛ التنفيذ متوقف'
 disabled='' if ready else 'disabled'
 return HTMLResponse(f'''<!doctype html><html lang="ar" dir="rtl"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>اختبار اتصال ريم الهاتفي</title><style>body{{font-family:Arial,sans-serif;background:#f4f7fb;color:#17202a;margin:0;display:grid;place-items:center;min-height:95vh}}main{{background:white;width:min(88vw,520px);padding:24px;border-radius:16px;box-shadow:0 6px 28px #0001}}p{{line-height:1.7}}input[type=password],button{{box-sizing:border-box;width:100%;padding:15px;border-radius:9px;border:1px solid #b7c7db;margin:10px 0}}button{{background:#155eef;color:white;font-weight:bold;border:0;font-size:16px}}button:disabled{{opacity:.5}}.notice{{background:#eef4ff;padding:12px;border-radius:8px}}label{{display:flex;align-items:flex-start;gap:8px;line-height:1.7}}a{{color:#155eef}}</style><main><h1>اختبار اتصال ريم الهاتفي</h1><p>مكالمة واحدة على هاتف الإدارة المسجل، دون إنشاء فرصة مبيعات أو الاتصال بأي عميل.</p><p class="notice">{message}<br>خط الاتصال الصادر: <b dir="ltr">•••{sender}</b><br>هاتف الاختبار: <b dir="ltr">•••{recipient}</b></p>{result}<form method="post" action="/retell-phone-test/start" onsubmit="this.querySelector('button').disabled=true"><input type="hidden" name="csrf" value="{e(s['csrf'])}"><input type="hidden" name="request_key" value="{uuid.uuid4().hex}"><label><input type="checkbox" name="reviewed" value="yes" required>أوافق على إجراء مكالمة اختبار واحدة الآن على رقم هاتفي المسجل.</label><input name="password" type="password" required autocomplete="current-password" placeholder="كلمة مرور الحساب"><button {disabled}>اتصل بي الآن عبر ريم</button></form><p><a href="/phone-sales">مكالمات المبيعات</a> · <a href="/communications">سجل المكالمات</a></p></main></html>''',headers={'Cache-Control':'no-store'})

@router.post('/retell-phone-test/start')
async def start_retell_phone_test(r:Request):
 import datetime
 s=sess(r);d=form(await r.body())
 if s.get('role')!='admin' or d.get('csrf')!=s['csrf']:raise HTTPException(403)
 if d.get('reviewed')!='yes':raise HTTPException(400,'أكد موافقتك على المكالمة التجريبية')
 key=d.get('request_key','')
 if not re.fullmatch(r'[0-9a-f]{32}',key):raise HTTPException(400,'طلب اختبار غير صالح')
 if not _pilot_phone_ready():raise HTTPException(409,'الاتصال التجريبي غير جاهز أو وضع الاختبار متوقف')
 since=utcnow()-datetime.timedelta(minutes=15)
 fails=one("SELECT COUNT(*) n FROM mfa_attempts WHERE user_id=? AND kind='phone_execute_password' AND success=0 AND created_at>=?",(s['user_id'],since))
 if int((fails or {}).get('n') or 0)>=5:raise HTTPException(429,'محاولات كثيرة؛ حاول لاحقًا')
 u=one('SELECT password_hash FROM users WHERE id=?',(s['user_id'],))
 ok=bool(u and verify_password(d.get('password',''),u['password_hash']))
 execute('INSERT INTO mfa_attempts(user_id,session_id,kind,success,ip_address,created_at) VALUES(?,?,?,?,?,?)',(s['user_id'],s['id'],'phone_execute_password',1 if ok else 0,r.client.host if r.client else None,utcnow()))
 if not ok:raise HTTPException(400,'كلمة مرور الحساب غير صحيحة')
 from_num=normalize_phone(RETELL_FROM_NUMBER);to_num=normalize_phone(TEST_PHONE_RECIPIENT)
 now=utcnow()
 with db() as conn:
  conn.execute("SELECT pg_advisory_xact_lock(hashtext('reem_internal_phone_pilot'))")
  if conn.execute('SELECT request_key FROM retell_phone_pilot_calls WHERE request_key=%s',(key,)).fetchone():return RedirectResponse('/retell-phone-test',303)
  if conn.execute("SELECT request_key FROM retell_phone_pilot_calls WHERE status IN ('launching','started','needs_review') AND created_at>=%s LIMIT 1",(now-datetime.timedelta(minutes=5),)).fetchone():
   raise HTTPException(409,'يوجد اختبار حديث؛ راجع سجل المكالمات وانتظر خمس دقائق قبل الاختبار مجددًا')
  conn.execute("INSERT INTO retell_phone_pilot_calls(request_key,user_id,sender_ending,recipient_ending,status,created_at,updated_at) VALUES(%s,%s,%s,%s,'launching',%s,%s)",(key,s['user_id'],from_num[-4:],to_num[-4:],now,now))
 log(s['user_id'],'retell_phone_pilot_approved','retell_phone_pilot',None,'Administrator authorized one call to the configured personal test recipient')
 sent=False
 try:
  headers={'Authorization':'Bearer '+RETELL_API_KEY,'Content-Type':'application/json'}
  async with httpx.AsyncClient(timeout=20) as client:
   check=await client.get('https://api.retellai.com/get-phone-number/'+urllib.parse.quote(from_num,safe=''),headers=headers)
   if check.status_code!=200:
    execute("UPDATE retell_phone_pilot_calls SET status='rejected',last_error=?,updated_at=? WHERE request_key=?",('خط الاتصال الصادر غير متاح في Retell',utcnow(),key))
    return RedirectResponse('/retell-phone-test',303)
   payload={'from_number':from_num,'to_number':to_num,'idempotency_key':'reem-pilot-'+key,
            'override_agent_id':RETELL_AGENT_ID,'override_agent_version':'latest',
            'metadata':{'pilot_test':True,'admin_phone_test':True,'initiated_by_user_id':s['user_id'],'voice_name':'Reem'},
            'retell_llm_dynamic_variables':{'call_objective':voice_objective('Authorized phone test with the Afaq Tuwaiq administrator. Introduce yourself as Reem, an AI assistant. Explain this is an internal voice test. Ask whether they can hear you clearly. Do not transfer, make commitments or contact anyone else.','ar')}}
   sent=True
   resp=await client.post('https://api.retellai.com/v2/create-phone-call',headers=headers,json=payload)
  if resp.status_code>=300:
   state='needs_review' if resp.status_code>=500 else 'rejected'
   execute('UPDATE retell_phone_pilot_calls SET status=?,last_error=?,updated_at=? WHERE request_key=?',(state,'Retell HTTP '+str(resp.status_code),utcnow(),key))
   return RedirectResponse('/retell-phone-test',303)
  cid=str(resp.json().get('call_id') or '')
  if not cid:raise RuntimeError('No call identifier')
  execute("UPDATE retell_phone_pilot_calls SET status='started',provider_call_id=?,updated_at=? WHERE request_key=?",(cid,utcnow(),key))
  log(s['user_id'],'retell_phone_pilot_started','retell_call',None,'Provider accepted internal phone test '+cid[:80])
 except Exception:
  execute('UPDATE retell_phone_pilot_calls SET status=?,last_error=?,updated_at=? WHERE request_key=?',('needs_review' if sent else 'rejected','تعذر التأكد من طلب الاتصال',utcnow(),key))
 return RedirectResponse('/retell-phone-test',303)

def action_html(x,s):
 aid=str(x['id'])
 if x['status']=='draft':return f'<form method=post action=/phone-sales/{aid}/request-approval><input type=hidden name=csrf value="{e(s["csrf"])}"><button>طلب الموافقة</button></form>'
 if x['status']=='approval_requested' and s.get('role')=='admin':
  return (f'<form method=post action=/phone-sales/{aid}/approve-and-execute><input type=hidden name=csrf value="{e(s["csrf"])}">'
          '<label><input style="width:auto" type=checkbox name=reviewed value=yes required> راجعت الرقم والغرض وأوافق على بدء الاتصال</label>'
          '<input type=password name=password autocomplete=current-password placeholder="كلمة مرور الحساب" required>'
          '<button>اعتماد وتنفيذ المكالمة الآن</button></form>'
          f'<form method=post action=/phone-sales/{aid}/approve><input type=hidden name=csrf value="{e(s["csrf"])}"><button>اعتماد فقط (دون اتصال)</button></form>')
 if x['status'] in ('approved','failed') and x.get('approval_status')=='approved':return f'<form method=post action=/phone-sales/{aid}/execute><input type=hidden name=csrf value="{e(s["csrf"])}"><label><input style="width:auto" type=checkbox name=reviewed value=yes required> راجعت الرقم والغرض</label><input type=password name=password autocomplete=current-password placeholder="كلمة مرور الحساب" required><button>تأكيد كلمة المرور وتنفيذ Retell</button></form>'
 if x['status']=='needs_review':return 'تحتاج مطابقة مع سجل Retell قبل إعادة المحاولة؛ لا تكرر الاتصال تلقائيًا.'
 if x['status']=='launching':return 'جارٍ طلب الاتصال؛ لا تكرر الطلب.'
 return ''
@router.get('/phone-sales',response_class=HTMLResponse)
def page(r:Request,opportunity_id:int=0):
 s=sess(r)
 with db() as c:
  items=c.execute('''SELECT a.*,o.company_name,o.stage,c.name contact_name,c.verified,p.status approval_status FROM phone_call_actions a JOIN opportunities o ON o.id=a.opportunity_id LEFT JOIN sales_contacts c ON c.id=a.contact_id LEFT JOIN approvals p ON p.id=a.approval_id ORDER BY a.updated_at DESC LIMIT 100''').fetchall()
  opps=c.execute("SELECT id,company_name,stage FROM opportunities WHERE stage NOT IN ('won','lost') ORDER BY CASE WHEN id=%s THEN 0 ELSE 1 END,updated_at DESC LIMIT 100",(opportunity_id,)).fetchall()
  contact=c.execute("SELECT phone FROM sales_contacts WHERE opportunity_id=%s AND verified=1 AND COALESCE(phone,'')<>'' ORDER BY id LIMIT 1",(opportunity_id,)).fetchone() if opportunity_id else None
 rows=''.join(f"<tr><td>{e(x['company_name'])}</td><td>{e(x['contact_name'])}</td><td dir=ltr>{e(x['phone'])}</td><td>{e(x['objective'])}<br><small>اللغة: {e(VOICE_LANGUAGES.get(x['language'],x['language']))}</small><br><small>إذن الاتصال: {e(x['authorization_evidence'] or 'اختبار / لا يوجد إثبات')}</small></td><td>{e(x['status'])}</td><td>{action_html(x,s)}</td></tr>" for x in items)
 options=''.join(f"<option value={x['id']} {'selected' if x['id']==opportunity_id else ''}>{e(x['company_name'])} — {e(x['stage'])}</option>" for x in opps)
 suggested=normalize_phone(contact['phone']) if contact else ''
 default_phone=TEST_PHONE_RECIPIENT if PHONE_CALLS_TEST_MODE else suggested
 langs=''.join('<option value="'+k+'">'+e(v)+'</option>' for k,v in VOICE_LANGUAGES.items())
 pilot=('مفعّل' if PHONE_CALLS_TEST_MODE else 'متوقف');transfer=('آمن' if RETELL_TRANSFER_SAFE else 'غير مؤكد — التنفيذ محظور')
 return HTMLResponse(f'''<!doctype html><html lang="ar" dir="rtl"><meta charset="utf-8"><title>مكالمات المبيعات</title><style>body{{font-family:Arial;background:#f5f7fa;padding:28px}}.box{{background:white;padding:20px;border-radius:14px;margin-bottom:18px}}.status{{background:#eef7ff;padding:12px;border-radius:10px;margin:8px 0}}input,select,textarea,button{{padding:10px;margin:5px;width:100%;box-sizing:border-box}}table{{width:100%;border-collapse:collapse}}td,th{{padding:9px;border-bottom:1px solid #ddd}}button{{cursor:pointer}}</style><div class=box><h1>مكالمات المبيعات — Retell</h1><p>ريم — تجهيز وطلب اعتماد في خطوة واحدة، ثم اعتماد وتنفيذ بموافقة الإدارة وكلمة المرور. لا توجد مكالمة تلقائية.</p><p><a href="/retell-web-test">اختبار صوت ريم من المتصفح دون رقم هاتف</a> · <a href="/retell-phone-test">اختبار هاتف الإدارة</a> · <a href="/communications">نتائج المكالمات</a> · <a href="/api/v7/retell/status">فحص الربط دون اتصال</a> · <a href="/reem-work">العودة إلى دورة مبيعات ريم</a></p><div class=status>وضع الاختبار: {pilot} | رقم الاختبار المسموح: <span dir=ltr>{e(TEST_PHONE_RECIPIENT or 'غير مضبوط')}</span> | حالة تحويل المكالمة: {transfer}</div><form method=post action=/phone-sales/prepare accept-charset="UTF-8"><input type=hidden name=csrf value="{e(s['csrf'])}"><label>الفرصة</label><select name=opportunity_id required>{options}</select><label>رقم هاتف العميل المسجل</label><input name=phone type=tel dir=ltr autocomplete=tel value="{e(default_phone)}" placeholder="+9665XXXXXXXX" required><small>يجب أن يطابق جهة اتصال موثقة في CRM.</small><label>لغة المحادثة المطلوبة</label><select name=language>{langs}</select><label>هدف المكالمة</label><textarea name=objective maxlength=1500 required>متابعة طلب العميل، التعريف بخدمات آفاق طويق عند وجود موافقة، جمع متطلبات الشحنة دون تقديم أسعار أو التزامات.</textarea><label>دليل طلب الاتصال أو إذن العميل (إلزامي خارج الاختبار)</label><textarea name=authorization_evidence maxlength=1000 placeholder="مثال: مرجع طلب العميل للاتصال أو تاريخ موافقته"></textarea><button>تجهيز المكالمة وطلب الاعتماد</button></form></div><div class=box><table><tr><th>الشركة</th><th>جهة الاتصال</th><th>الهاتف</th><th>الهدف</th><th>الحالة</th><th>الإجراء</th></tr>{rows or '<tr><td colspan=6>لا توجد إجراءات بعد.</td></tr>'}</table></div></html>''')
@router.post('/phone-sales/prepare')
async def prepare(r:Request):
 s=sess(r);d=form(await r.body())
 if d.get('csrf')!=s['csrf']:raise HTTPException(403)
 try:oid=int(d.get('opportunity_id','0'))
 except:raise HTTPException(400,'Opportunity is required')
 phone=normalize_phone(d.get('phone'));objective=(d.get('objective') or '').strip()
 if not re.fullmatch(r'\+[1-9]\d{7,14}',phone or ''):raise HTTPException(400,'Phone must be E.164, for example +9665XXXXXXXX')
 if PHONE_CALLS_TEST_MODE and (not TEST_PHONE_RECIPIENT or phone!=normalize_phone(TEST_PHONE_RECIPIENT)):raise HTTPException(403,'Pilot mode permits only the configured test recipient')
 if not objective or len(objective)>1500:raise HTTPException(400,'Call objective is required and must be at most 1500 characters')
 language=d.get('language','ar');authorization=' '.join(d.get('authorization_evidence','').split())[:1000]
 if language not in VOICE_LANGUAGES:raise HTTPException(400,'Invalid language')
 if not PHONE_CALLS_TEST_MODE and len(authorization)<10:raise HTTPException(400,'يلزم دليل طلب الاتصال أو موافقة العميل قبل تجهيز المكالمة')
 contact=one('SELECT id,name,verified,phone FROM sales_contacts WHERE opportunity_id=? AND (phone=? OR REPLACE(REPLACE(REPLACE(REPLACE(phone,\' \',\'\'),\'-\',\'\'),\'(\',\'\'),\')\',\'\')=?)',(oid,phone,phone))
 if not contact or not contact.get('verified'):raise HTTPException(400,'Phone must match a verified CRM contact for this opportunity')
 now=utcnow()
 with db() as c:
  # No contact is called here. Keep the request and its consent evidence together.
  op=c.execute("SELECT stage FROM opportunities WHERE id=%s FOR UPDATE",(oid,)).fetchone()
  if not op or op['stage'] in ('won','lost'):raise HTTPException(409,'Opportunity closed')
  if c.execute("SELECT id FROM phone_call_actions WHERE opportunity_id=%s AND phone=%s AND status IN ('draft','approval_requested','approved','launching','needs_review') LIMIT 1",(oid,phone)).fetchone():
   raise HTTPException(409,'يوجد طلب مكالمة مفتوح لهذا الرقم بالفعل، راجعه من القائمة.')
  aid=c.execute('''INSERT INTO phone_call_actions(opportunity_id,contact_id,phone,objective,status,authorization_evidence,language,created_by,created_at,updated_at)
      VALUES(%s,%s,%s,%s,'approval_requested',%s,%s,%s,%s,%s) RETURNING id''',(oid,contact['id'],phone,objective,authorization,language,s['user_id'],now,now)).fetchone()['id']
  ap=c.execute("INSERT INTO approvals(kind,entity_type,entity_id,status,requested_by,created_at) VALUES('phone_call','phone_call_action',%s,'pending',%s,%s) RETURNING id",(aid,s['user_id'],now)).fetchone()['id']
  c.execute('UPDATE phone_call_actions SET approval_id=%s WHERE id=%s',(ap,aid))
 log(s['user_id'],'phone_call_approval_requested','phone_call_action',aid,'Retell call prepared and human approval requested; no external call')
 return RedirectResponse('/phone-sales',303)
@router.post('/phone-sales/{aid}/request-approval')
async def request_approval(aid:int,r:Request):
 s=sess(r);d=form(await r.body())
 if d.get('csrf')!=s['csrf']:raise HTTPException(403)
 a=one('SELECT * FROM phone_call_actions WHERE id=?',(aid,))
 if not a or a['status']!='draft':raise HTTPException(400)
 ap=execute('INSERT INTO approvals(kind,entity_type,entity_id,status,requested_by,created_at) VALUES(?,?,?,?,?,?)',('phone_call','phone_call_action',aid,'pending',s['user_id'],utcnow()))
 execute("UPDATE phone_call_actions SET status='approval_requested',approval_id=?,updated_at=? WHERE id=?",(ap,utcnow(),aid));log(s['user_id'],'phone_call_approval_requested','phone_call_action',aid,'Human approval requested');return RedirectResponse('/phone-sales',303)
@router.post('/phone-sales/{aid}/approve')
async def approve(aid:int,r:Request):
 s=sess(r);d=form(await r.body())
 if s.get('role')!='admin' or d.get('csrf')!=s['csrf']:raise HTTPException(403)
 now=utcnow()
 with db() as c:
  a=c.execute("SELECT * FROM phone_call_actions WHERE id=%s FOR UPDATE",(aid,)).fetchone()
  if not a or a['status']!='approval_requested':raise HTTPException(409,'طلب الاعتماد تغير')
  ap=c.execute("UPDATE approvals SET status='approved',decided_by=%s,decided_at=%s WHERE id=%s AND status='pending' RETURNING id",(s['user_id'],now,a['approval_id'])).fetchone()
  if not ap:raise HTTPException(409,'طلب الاعتماد تغير')
  c.execute("UPDATE phone_call_actions SET status='approved',approved_by=%s,approved_at=%s,updated_at=%s WHERE id=%s",(s['user_id'],now,now,aid))
 log(s['user_id'],'phone_call_approved','phone_call_action',aid,'Human approval; no call launched')
 return RedirectResponse('/phone-sales',303)
@router.post('/phone-sales/{aid}/execute')
async def execute_call(aid:int,r:Request):
 s=sess(r);d=form(await r.body())
 if d.get('csrf')!=s['csrf']:raise HTTPException(403)
 return await launch_call(aid,r,s,d,approve_now=False)

@router.post('/phone-sales/{aid}/approve-and-execute')
async def approve_and_execute(aid:int,r:Request):
 s=sess(r);d=form(await r.body())
 if s.get('role')!='admin' or d.get('csrf')!=s['csrf']:raise HTTPException(403)
 return await launch_call(aid,r,s,d,approve_now=True)

async def launch_call(aid,r,s,d,approve_now=False):
 # A single explicit administrator action can approve and launch, but never
 # skips the password or recipient authorization checks. No automatic calls.
 if d.get('reviewed')!='yes':raise HTTPException(400,'أكد مراجعة الرقم والغرض والموافقة على الاتصال')
 import datetime
 if approve_now and s.get('role')!='admin':raise HTTPException(403)
 since=utcnow()-datetime.timedelta(minutes=15)
 fails=one("SELECT COUNT(*) n FROM mfa_attempts WHERE user_id=? AND kind='phone_execute_password' AND success=0 AND created_at>=?",(s['user_id'],since))
 if int((fails or {}).get('n') or 0)>=5:raise HTTPException(429,'Too many password attempts; try again later')
 u=one('SELECT password_hash FROM users WHERE id=?',(s['user_id'],))
 password_ok=bool(u and verify_password(d.get('password',''),u['password_hash']))
 execute('INSERT INTO mfa_attempts(user_id,session_id,kind,success,ip_address,created_at) VALUES(?,?,?,?,?,?)',(s['user_id'],s['id'],'phone_execute_password',1 if password_ok else 0,r.client.host if r.client else None,utcnow()))
 if not password_ok:raise HTTPException(400,'Invalid account password')
 if not RETELL_TRANSFER_SAFE:raise HTTPException(409,'Retell transfer destination must be disabled or replaced with an authorized number before a real call')
 if not RETELL_API_KEY or not RETELL_AGENT_ID or not RETELL_FROM_NUMBER:raise HTTPException(503,'Retell outbound configuration incomplete')
 # Atomically claim the exact approved recipient and prevent duplicate launches,
 # even when the user double-clicks or a request times out.
 with db() as c:
  a=c.execute('SELECT a.*,p.status approval_status FROM phone_call_actions a LEFT JOIN approvals p ON p.id=a.approval_id WHERE a.id=%s FOR UPDATE OF a',(aid,)).fetchone()
  if not a:raise HTTPException(404)
  if approve_now:
   if a['status']!='approval_requested' or a.get('approval_status')!='pending':raise HTTPException(409,'يجب أن يكون طلب الاعتماد معلقًا')
  elif a['status'] not in ('approved','failed') or a.get('approval_status')!='approved':
   raise HTTPException(403,'Approved human authorization required')
  if PHONE_CALLS_TEST_MODE and (not TEST_PHONE_RECIPIENT or normalize_phone(a['phone'])!=normalize_phone(TEST_PHONE_RECIPIENT)):
   raise HTTPException(403,'Pilot mode permits only the configured test recipient')
  if not PHONE_CALLS_TEST_MODE and len((a.get('authorization_evidence') or '').strip())<10:
   raise HTTPException(403,'لا يوجد دليل إذن العميل بالاتصال؛ جهّز طلبًا جديدًا بالمرجع الصحيح.')
  contact=c.execute('SELECT id,verified,phone FROM sales_contacts WHERE opportunity_id=%s AND id=%s',(a['opportunity_id'],a['contact_id'])).fetchone()
  op=c.execute('SELECT stage FROM opportunities WHERE id=%s',(a['opportunity_id'],)).fetchone()
  if not op or op['stage'] in ('won','lost') or not contact or not contact['verified'] or normalize_phone(contact['phone'])!=normalize_phone(a['phone']):
   raise HTTPException(409,'The opportunity or verified contact is no longer eligible')
  if c.execute("SELECT 1 FROM reem_market_leads WHERE opportunity_id=%s AND stage='stop' LIMIT 1",(a['opportunity_id'],)).fetchone():
   raise HTTPException(409,'تم إيقاف التواصل مع هذه الجهة')
  if not PHONE_CALLS_TEST_MODE and c.execute("SELECT to_regclass('marketing_suppressions') t").fetchone()['t']:
   if c.execute("SELECT 1 FROM marketing_suppressions WHERE channel IN ('phone','call','whatsapp') AND regexp_replace(recipient,'[^0-9]','','g')=%s LIMIT 1",(re.sub(r'\D','',a['phone']),)).fetchone():
    raise HTTPException(409,'رقم الهاتف في قائمة عدم التواصل')
  now=utcnow()
  if approve_now:
   approved=c.execute("UPDATE approvals SET status='approved',decided_by=%s,decided_at=%s WHERE id=%s AND status='pending' RETURNING id",(s['user_id'],now,a['approval_id'])).fetchone()
   if not approved:raise HTTPException(409,'طلب الاعتماد تغير')
   c.execute("UPDATE phone_call_actions SET approved_by=%s,approved_at=%s WHERE id=%s",(s['user_id'],now,aid))
  c.execute("UPDATE phone_call_actions SET status='launching',last_error=NULL,updated_at=%s WHERE id=%s",(now,aid))
 sent_to_provider=False
 try:
  headers={'Authorization':'Bearer '+RETELL_API_KEY,'Content-Type':'application/json'}
  async with httpx.AsyncClient(timeout=15) as client:
   from_number=RETELL_FROM_NUMBER
   number_check=await client.get('https://api.retellai.com/get-phone-number/'+urllib.parse.quote(from_number,safe=''),headers=headers)
   if number_check.status_code!=200:
    raise HTTPException(409,'رقم آفاق طويق الصادر لم يجتز الفحص في Retell؛ يلزم تصحيح الرقم قبل الاتصال.')
   payload={'from_number':from_number,'to_number':a['phone'],'override_agent_id':RETELL_AGENT_ID,
            'metadata':{'opportunity_id':a['opportunity_id'],'phone_call_action_id':aid,'pilot_test':PHONE_CALLS_TEST_MODE,'department':'sales','voice_name':'Reem'},
            'retell_llm_dynamic_variables':{'call_objective':voice_objective(a['objective'],a.get('language') or 'ar')}}
   sent_to_provider=True
   resp=await client.post('https://api.retellai.com/v2/create-phone-call',headers=headers,json=payload)
  if resp.status_code>=300:
   status='needs_review' if resp.status_code>=500 else 'approved'
   execute("UPDATE phone_call_actions SET status=?,last_error=?,updated_at=? WHERE id=? AND status='launching'",(status,'Retell HTTP '+str(resp.status_code),utcnow(),aid))
   raise HTTPException(502,'Retell HTTP '+str(resp.status_code))
  cid=str(resp.json().get('call_id') or '')
  if not cid:
   raise RuntimeError('Unconfirmed provider call id')
  execute("UPDATE phone_call_actions SET status='started',provider_call_id=?,started_at=?,updated_at=? WHERE id=? AND status='launching'",(cid,utcnow(),utcnow(),aid))
  log(s['user_id'],'phone_call_started','phone_call_action',aid,'Approved Reem Retell voice call started')
  return RedirectResponse('/phone-sales',303)
 except HTTPException:
  if not sent_to_provider:
   execute("UPDATE phone_call_actions SET status='approved',last_error='Sender verification incomplete',updated_at=? WHERE id=? AND status='launching'",(utcnow(),aid))
  raise
 except Exception:
  status='needs_review' if sent_to_provider else 'approved'
  execute("UPDATE phone_call_actions SET status=?,last_error=?,updated_at=? WHERE id=? AND status='launching'",(status,'Retell request not confirmed',utcnow(),aid))
  raise HTTPException(502,'Retell request not confirmed; review the call history before retrying')
@router.get('/api/v7/phone-sales')
def api(r:Request):
 sess(r)
 with db() as c:items=c.execute('SELECT id,opportunity_id,contact_id,objective,status,approval_id,provider,provider_call_id,last_error,created_at,approved_at,started_at,updated_at FROM phone_call_actions ORDER BY updated_at DESC LIMIT 100').fetchall()
 return {'items':[dict(x) for x in items],'automatic_external_calls':False,'pilot_test_mode':PHONE_CALLS_TEST_MODE,'test_recipient_configured':bool(TEST_PHONE_RECIPIENT),'retell_transfer_safe':RETELL_TRANSFER_SAFE}
