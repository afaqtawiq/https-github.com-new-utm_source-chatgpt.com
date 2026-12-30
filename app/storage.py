import os, re, hashlib, hmac, secrets, datetime
from contextlib import contextmanager
import psycopg
from psycopg.rows import dict_row
DATABASE_URL=os.getenv('DATABASE_URL','')
if not DATABASE_URL: raise RuntimeError('DATABASE_URL is required for production shared storage')
OFFICIAL_DISCOVERY_SOURCES=[('ZATCA Tenders & Procurement','https://www.zatca.gov.sa/ar/AboutUs/Pages/Procurement-and-Tenders.aspx','web'),('ZATCA Procurement Plan 2026','https://zatca.gov.sa/ar/MediaCenter/Elan/Pages/Procurement-and-Tenders-for-the-Fiscal-Year-2026.aspx','web')]
_ADD_COLUMN=re.compile(r'\s*ALTER\s+TABLE\s+([a-z_0-9.]+)\s+ADD\s+COLUMN\s+IF\s+NOT\s+EXISTS\s+([a-z_0-9]+)\b([^;]*);?\s*',re.I)
_ADD_INDEX=re.compile(r'\s*CREATE\s+(?:UNIQUE\s+)?INDEX\s+IF\s+NOT\s+EXISTS\s+([a-z_0-9]+)\s+ON\s+([a-z_0-9.]+)\b[^;]*;?\s*',re.I)
class _Connection(psycopg.Connection):
 # 30 Dec 2026: three deployments failed. Every start repeats «ADD COLUMN IF NOT EXISTS» for columns that have existed for
 # months, and Postgres takes the table's exclusive lock BEFORE it looks: one long read transaction in the running copy (a
 # shipment being researched on the web) kept the new copy waiting until its health check failed, and froze that table for
 # everyone. What already exists is now recognised without any lock; only a really missing column or index runs the statement.
 def execute(self,query,params=None,**kw):
  if params is None and isinstance(query,str) and 'IF NOT EXISTS' in query.upper():
   m=_ADD_COLUMN.fullmatch(query)
   if m and not re.search(r'\bADD\s+(COLUMN|CONSTRAINT)\b',m.group(3),re.I):
    done=super().execute("SELECT 1 FROM pg_attribute WHERE attrelid=to_regclass(%s) AND attname=%s AND attnum>0 AND NOT attisdropped",(m.group(1).lower(),m.group(2).lower()))
    if done.fetchone():return done
   m=_ADD_INDEX.fullmatch(query)
   if m:
    done=super().execute("SELECT 1 FROM pg_index WHERE indexrelid=to_regclass(%s) AND indrelid=to_regclass(%s)",(m.group(1).lower(),m.group(2).lower()))
    if done.fetchone():return done
  return super().execute(query,params,**kw)
def utcnow(): return datetime.datetime.now(datetime.timezone.utc)
@contextmanager
def db():
 # A transaction left open while code waits on the network once held the WhatsApp settings lock for hours and
 # every incoming message failed (6 Dec 2026). Postgres now ends any transaction idle for more than 5 minutes.
 with _Connection.connect(DATABASE_URL,row_factory=dict_row,autocommit=False) as c:
  c.execute('SET idle_in_transaction_session_timeout=%d'%int(os.getenv('DB_IDLE_TX_TIMEOUT_MS','300000')))
  try:yield c;c.commit()
  except Exception:c.rollback();raise
def hash_password(password,salt=None):
 salt=salt or secrets.token_bytes(16);dk=hashlib.pbkdf2_hmac('sha256',password.encode(),salt,210000);return salt.hex()+':'+dk.hex()
def verify_password(password,stored):
 try:
  sh,dh=stored.split(':',1);salt=bytes.fromhex(sh);got=hashlib.pbkdf2_hmac('sha256',password.encode(),salt,210000).hex();return hmac.compare_digest(got,dh)
 except Exception:return False
def init_db(admin_email,admin_password):
 ddl=[
 '''CREATE TABLE IF NOT EXISTS users(id BIGSERIAL PRIMARY KEY,email TEXT UNIQUE NOT NULL,name TEXT NOT NULL,password_hash TEXT NOT NULL,role TEXT NOT NULL DEFAULT 'admin',created_at TIMESTAMPTZ NOT NULL)''','''CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY,user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,csrf TEXT NOT NULL,expires_at TIMESTAMPTZ NOT NULL,created_at TIMESTAMPTZ NOT NULL)''','''CREATE TABLE IF NOT EXISTS accounts(id BIGSERIAL PRIMARY KEY,name TEXT NOT NULL,country TEXT,domain TEXT,status TEXT NOT NULL DEFAULT 'lead',notes TEXT,created_at TIMESTAMPTZ NOT NULL,updated_at TIMESTAMPTZ NOT NULL)''','''CREATE TABLE IF NOT EXISTS opportunities(id BIGSERIAL PRIMARY KEY,account_id BIGINT REFERENCES accounts(id) ON DELETE SET NULL,company_name TEXT NOT NULL,source_url TEXT,signal TEXT,score INTEGER NOT NULL DEFAULT 0,stage TEXT NOT NULL DEFAULT 'new',estimated_value DOUBLE PRECISION NOT NULL DEFAULT 0,currency TEXT NOT NULL DEFAULT 'SAR',owner TEXT,created_at TIMESTAMPTZ NOT NULL,updated_at TIMESTAMPTZ NOT NULL)''','''CREATE TABLE IF NOT EXISTS opportunity_intelligence(id BIGSERIAL PRIMARY KEY,opportunity_id BIGINT UNIQUE NOT NULL REFERENCES opportunities(id) ON DELETE CASCADE,priority TEXT NOT NULL,intent TEXT NOT NULL,services TEXT,evidence TEXT,next_action TEXT,proposal_draft TEXT,follow_up_status TEXT NOT NULL DEFAULT 'draft',generated_at TIMESTAMPTZ NOT NULL,updated_at TIMESTAMPTZ NOT NULL)''','''CREATE TABLE IF NOT EXISTS shipments(id BIGSERIAL PRIMARY KEY,account_id BIGINT REFERENCES accounts(id) ON DELETE SET NULL,reference TEXT UNIQUE NOT NULL,service_type TEXT NOT NULL,origin TEXT,destination TEXT,status TEXT NOT NULL DEFAULT 'new',revenue DOUBLE PRECISION NOT NULL DEFAULT 0,cost DOUBLE PRECISION NOT NULL DEFAULT 0,currency TEXT NOT NULL DEFAULT 'SAR',created_at TIMESTAMPTZ NOT NULL,updated_at TIMESTAMPTZ NOT NULL)''','''CREATE TABLE IF NOT EXISTS approvals(id BIGSERIAL PRIMARY KEY,kind TEXT NOT NULL,entity_type TEXT NOT NULL,entity_id BIGINT NOT NULL,status TEXT NOT NULL DEFAULT 'pending',requested_by BIGINT,decided_by BIGINT,notes TEXT,created_at TIMESTAMPTZ NOT NULL,decided_at TIMESTAMPTZ)''','''CREATE TABLE IF NOT EXISTS outbound_messages(id BIGSERIAL PRIMARY KEY,opportunity_id BIGINT REFERENCES opportunities(id) ON DELETE CASCADE,channel TEXT NOT NULL DEFAULT 'email',recipient TEXT,subject TEXT,body TEXT NOT NULL,proposal_text TEXT,status TEXT NOT NULL DEFAULT 'draft',approval_id BIGINT REFERENCES approvals(id) ON DELETE SET NULL,provider TEXT,provider_message_id TEXT,last_error TEXT,created_by BIGINT,approved_by BIGINT,created_at TIMESTAMPTZ NOT NULL,approved_at TIMESTAMPTZ,sent_at TIMESTAMPTZ,updated_at TIMESTAMPTZ NOT NULL)''','''CREATE TABLE IF NOT EXISTS activity(id BIGSERIAL PRIMARY KEY,user_id BIGINT,action TEXT NOT NULL,entity_type TEXT,entity_id BIGINT,summary TEXT,created_at TIMESTAMPTZ NOT NULL)''','''CREATE TABLE IF NOT EXISTS source_watches(id BIGSERIAL PRIMARY KEY,name TEXT NOT NULL,url TEXT UNIQUE NOT NULL,source_type TEXT NOT NULL DEFAULT 'web',enabled INTEGER NOT NULL DEFAULT 1,last_status TEXT,last_checked_at TIMESTAMPTZ,created_at TIMESTAMPTZ NOT NULL)''','''CREATE TABLE IF NOT EXISTS discovered_signals(id BIGSERIAL PRIMARY KEY,source_watch_id BIGINT REFERENCES source_watches(id) ON DELETE SET NULL,title TEXT,url TEXT UNIQUE NOT NULL,company_name TEXT,excerpt TEXT,score INTEGER NOT NULL DEFAULT 0,matched_terms TEXT,status TEXT NOT NULL DEFAULT 'new',opportunity_id BIGINT REFERENCES opportunities(id) ON DELETE SET NULL,discovered_at TIMESTAMPTZ NOT NULL)''','''CREATE TABLE IF NOT EXISTS email_connections(id BIGSERIAL PRIMARY KEY,user_id BIGINT UNIQUE NOT NULL REFERENCES users(id) ON DELETE CASCADE,provider TEXT NOT NULL,sender_email TEXT,refresh_token_enc TEXT NOT NULL,scope TEXT,status TEXT NOT NULL DEFAULT 'connected',connected_at TIMESTAMPTZ NOT NULL,updated_at TIMESTAMPTZ NOT NULL)''','''CREATE TABLE IF NOT EXISTS sales_contacts(id BIGSERIAL PRIMARY KEY,opportunity_id BIGINT NOT NULL REFERENCES opportunities(id) ON DELETE CASCADE,name TEXT,job_title TEXT,email TEXT,phone TEXT,source_url TEXT,verified INTEGER NOT NULL DEFAULT 0,notes TEXT,created_at TIMESTAMPTZ NOT NULL,updated_at TIMESTAMPTZ NOT NULL)''','''CREATE TABLE IF NOT EXISTS sales_followups(id BIGSERIAL PRIMARY KEY,opportunity_id BIGINT NOT NULL REFERENCES opportunities(id) ON DELETE CASCADE,kind TEXT NOT NULL DEFAULT 'follow_up',due_at TIMESTAMPTZ NOT NULL,status TEXT NOT NULL DEFAULT 'open',notes TEXT,created_by BIGINT,created_at TIMESTAMPTZ NOT NULL,completed_at TIMESTAMPTZ)''','''CREATE TABLE IF NOT EXISTS sales_outcomes(id BIGSERIAL PRIMARY KEY,opportunity_id BIGINT UNIQUE NOT NULL REFERENCES opportunities(id) ON DELETE CASCADE,outcome TEXT NOT NULL,reason TEXT,realized_value DOUBLE PRECISION NOT NULL DEFAULT 0,currency TEXT NOT NULL DEFAULT 'SAR',recorded_by BIGINT,recorded_at TIMESTAMPTZ NOT NULL)''','''CREATE TABLE IF NOT EXISTS inbound_replies(id BIGSERIAL PRIMARY KEY,gmail_message_id TEXT UNIQUE NOT NULL,gmail_thread_id TEXT,opportunity_id BIGINT REFERENCES opportunities(id) ON DELETE SET NULL,matched_outbound_id BIGINT REFERENCES outbound_messages(id) ON DELETE SET NULL,sender TEXT,subject TEXT,snippet TEXT,body_text TEXT,classification TEXT NOT NULL DEFAULT 'unclassified',confidence INTEGER NOT NULL DEFAULT 0,status TEXT NOT NULL DEFAULT 'new',received_at TIMESTAMPTZ,created_at TIMESTAMPTZ NOT NULL,updated_at TIMESTAMPTZ NOT NULL)''','''CREATE TABLE IF NOT EXISTS sales_response_actions(id BIGSERIAL PRIMARY KEY,inbound_reply_id BIGINT UNIQUE NOT NULL REFERENCES inbound_replies(id) ON DELETE CASCADE,opportunity_id BIGINT NOT NULL REFERENCES opportunities(id) ON DELETE CASCADE,action_type TEXT NOT NULL,requirements TEXT,suggested_response TEXT,proposal_notes TEXT,outbound_message_id BIGINT REFERENCES outbound_messages(id) ON DELETE SET NULL,status TEXT NOT NULL DEFAULT 'prepared',created_by BIGINT,created_at TIMESTAMPTZ NOT NULL,updated_at TIMESTAMPTZ NOT NULL)''','''CREATE TABLE IF NOT EXISTS sales_quotes(id BIGSERIAL PRIMARY KEY,opportunity_id BIGINT NOT NULL REFERENCES opportunities(id) ON DELETE CASCADE,response_action_id BIGINT REFERENCES sales_response_actions(id) ON DELETE SET NULL,quote_number TEXT UNIQUE NOT NULL,status TEXT NOT NULL DEFAULT 'draft',service_type TEXT NOT NULL,origin TEXT,destination TEXT,cargo_description TEXT,quantity TEXT,currency TEXT NOT NULL DEFAULT 'SAR',base_cost DOUBLE PRECISION NOT NULL DEFAULT 0,margin_percent DOUBLE PRECISION NOT NULL DEFAULT 0,sell_price DOUBLE PRECISION NOT NULL DEFAULT 0,valid_until DATE,assumptions TEXT,exclusions TEXT,created_by BIGINT,created_at TIMESTAMPTZ NOT NULL,updated_at TIMESTAMPTZ NOT NULL)''','''CREATE TABLE IF NOT EXISTS shipment_operations(id BIGSERIAL PRIMARY KEY,shipment_id BIGINT UNIQUE NOT NULL REFERENCES shipments(id) ON DELETE CASCADE,stage TEXT NOT NULL DEFAULT 'new',customs_port TEXT,carrier TEXT,driver_name TEXT,driver_phone TEXT,vehicle_plate TEXT,eta TIMESTAMPTZ,actual_cost DOUBLE PRECISION NOT NULL DEFAULT 0,notes TEXT,updated_by BIGINT,created_at TIMESTAMPTZ NOT NULL,updated_at TIMESTAMPTZ NOT NULL)''','''CREATE TABLE IF NOT EXISTS shipment_documents(id BIGSERIAL PRIMARY KEY,shipment_id BIGINT NOT NULL REFERENCES shipments(id) ON DELETE CASCADE,document_type TEXT NOT NULL,document_ref TEXT,status TEXT NOT NULL DEFAULT 'received',notes TEXT,created_by BIGINT,created_at TIMESTAMPTZ NOT NULL)''',
 '''CREATE TABLE IF NOT EXISTS shipment_events(id BIGSERIAL PRIMARY KEY,shipment_id BIGINT NOT NULL REFERENCES shipments(id) ON DELETE CASCADE,event_type TEXT NOT NULL,summary TEXT,stage TEXT,happened_at TIMESTAMPTZ NOT NULL,created_by BIGINT)''',
 '''CREATE TABLE IF NOT EXISTS operations_tasks(id BIGSERIAL PRIMARY KEY,shipment_id BIGINT NOT NULL REFERENCES shipments(id) ON DELETE CASCADE,title TEXT NOT NULL,owner TEXT,due_at TIMESTAMPTZ NOT NULL,status TEXT NOT NULL DEFAULT 'open',notes TEXT,created_by BIGINT,created_at TIMESTAMPTZ NOT NULL,completed_at TIMESTAMPTZ)''',
 '''CREATE TABLE IF NOT EXISTS shipment_exceptions(id BIGSERIAL PRIMARY KEY,shipment_id BIGINT NOT NULL REFERENCES shipments(id) ON DELETE CASCADE,kind TEXT NOT NULL,severity TEXT NOT NULL DEFAULT 'medium',status TEXT NOT NULL DEFAULT 'open',summary TEXT,created_at TIMESTAMPTZ NOT NULL,updated_at TIMESTAMPTZ NOT NULL,resolved_by BIGINT,resolved_at TIMESTAMPTZ)''']
 with db() as c:
  for sql in ddl:c.execute(sql)
  c.execute("ALTER TABLE shipments ADD COLUMN IF NOT EXISTS is_test BOOLEAN NOT NULL DEFAULT FALSE")
  c.execute("CREATE OR REPLACE VIEW business_shipments AS SELECT * FROM shipments WHERE NOT is_test")
  c.execute("ALTER TABLE accounts ADD COLUMN IF NOT EXISTS phone TEXT")
  c.execute("ALTER TABLE accounts ADD COLUMN IF NOT EXISTS email TEXT")
  row=c.execute('SELECT id FROM users WHERE email=%s',(admin_email,)).fetchone()
  if not row:c.execute('INSERT INTO users(email,name,password_hash,role,created_at) VALUES(%s,%s,%s,%s,%s)',(admin_email,'Afaaq Tuwaiq Admin',hash_password(admin_password),'admin',utcnow()))
  for name,url,source_type in OFFICIAL_DISCOVERY_SOURCES:c.execute('''INSERT INTO source_watches(name,url,source_type,enabled,last_status,last_checked_at,created_at) VALUES(%s,%s,%s,1,'seeded',NULL,%s) ON CONFLICT(url) DO UPDATE SET name=EXCLUDED.name,source_type=EXCLUDED.source_type,enabled=1''',(name,url,source_type,utcnow()))
def cleanup_sessions():
 with db() as c:c.execute('DELETE FROM sessions WHERE expires_at<%s',(utcnow(),))
def create_session(user_id,hours=12):
 sid=secrets.token_urlsafe(32);csrf=secrets.token_urlsafe(24);exp=utcnow()+datetime.timedelta(hours=hours)
 with db() as c:c.execute('INSERT INTO sessions(id,user_id,csrf,expires_at,created_at) VALUES(%s,%s,%s,%s,%s)',(sid,user_id,csrf,exp,utcnow()))
 return sid,csrf,exp.isoformat()
def get_session(sid):
 if not sid:return None
 with db() as c:
  r=c.execute('SELECT s.*,u.email,u.name,u.role FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.id=%s AND s.expires_at>%s',(sid,utcnow())).fetchone();return dict(r) if r else None
def delete_session(sid):
 with db() as c:c.execute('DELETE FROM sessions WHERE id=%s',(sid,))
def authenticate(email,password):
 with db() as c:
  r=c.execute('SELECT * FROM users WHERE email=%s',(email,)).fetchone();return dict(r) if r and verify_password(password,r['password_hash']) else None
def _sql(sql):return sql.replace('?', '%s')
def rows(sql,args=()):
 with db() as c:return [dict(r) for r in c.execute(_sql(sql),args).fetchall()]
def one(sql,args=()):
 with db() as c:r=c.execute(_sql(sql),args).fetchone();return dict(r) if r else None
def execute(sql,args=()):
 sql=_sql(sql)
 with db() as c:
  if sql.lstrip().upper().startswith('INSERT INTO') and ' RETURNING ' not in sql.upper():
   cur=c.execute(sql+' RETURNING id',args);r=cur.fetchone();return r['id'] if r else None
  c.execute(sql,args);return None
def log(user_id,action,entity_type=None,entity_id=None,summary=''):execute('INSERT INTO activity(user_id,action,entity_type,entity_id,summary,created_at) VALUES(?,?,?,?,?,?)',(user_id,action,entity_type,entity_id,summary,utcnow()))
