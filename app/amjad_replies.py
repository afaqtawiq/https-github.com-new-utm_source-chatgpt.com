"""أمجد answers in the transfers accounts group (owner, 15 Dec 2026): «اجعل امجد يرد على الرسائل في قروب حسابات تحاويل شدرة،
الكتابة بالكتابة والصوتي بالصوتي، وواتساب مفتوح عنده».

Every WhatsApp Web read (every ~10 minutes) hands over the latest messages of that group. A message that is new, recent,
not ours and asks something أمجد can answer (a balance, a transfer, the rate, the statement, recording an operation) gets
one short answer from أمجد in the same group: text for text, a voice note for a voice note (transcribed, answered, spoken).
Chit-chat and messages to other people get nothing. At most REPLY_PER_HOUR answers an hour; never twice to one message.
Group members are not managers: أمجد's tools stay read-only for them (recording and sending remain the manager's).
"""
import base64
import datetime as dt
import json
import os
import re

from app.storage import db, utcnow

REPLY_GROUPS = ('حسابات تحاويل',)
REPLY_PER_HOUR = int(os.getenv('AMJAD_REPLIES_PER_HOUR', '12'))
MAX_AGE = dt.timedelta(minutes=40)
US = re.compile(r'افاق|آفاق|afaq|أمجد|امجد', re.I)
PROMPT = """رسالة جديدة في قروب واتساب «{group}» من «{who}»{voice}:
«{text}»

أنت أمجد، محاسب حسابات الشدريسي، وترد في القروب نفسه. رد فقط إذا الرسالة موجهة لك أو تسأل عن شيء من حسابات الشدريسي
(رصيد الجنيه، حوالة، سعر الريال اليوم، الكشف، مبيعات أو سداد عميل، أو تطلب تسجيل عملية). وإذا ذُكر اسمك (أمجد) أو كانت
سؤالًا عن الحسابات فرد دائمًا ولا تكتب SKIP. إذا كانت سلامًا عابرًا أو كلامًا بين
الأعضاء أو لا تحتاج ردًا منك فاكتب كلمة SKIP فقط. ردك يُرسل كما هو في القروب: قصير (سطر إلى ثلاثة)، بالعامية المهذبة، الأرقام
من أداة shadrisi فقط بلا تخمين، ولا تذكر توزيع الأرباح بين الشركاء إلا إذا سُئلت عنه صراحة. إذا طلب تسجيل عملية فقل إنها
ستُسجل تلقائيًا من رسالته إذا كانت كاملة، أو اذكر الناقص منها."""


def init():
    with db() as c:
        c.execute('''CREATE TABLE IF NOT EXISTS amjad_group_replies(message_id TEXT PRIMARY KEY, group_name TEXT NOT NULL,
            sender TEXT NOT NULL DEFAULT '', asked TEXT NOT NULL DEFAULT '', voice BOOLEAN NOT NULL DEFAULT FALSE,
            reply TEXT NOT NULL DEFAULT '', status TEXT NOT NULL, task_id BIGINT, created_at TIMESTAMPTZ NOT NULL)''')


def is_reply_group(name):
    return any(k in str(name or '') for k in REPLY_GROUPS)


def candidates(name, messages, seen, parse_meta, now=None, voice_retry_at=None):
    """The messages أمجد may answer: the last 5 of the group, new to us, not ours, recent, with words or a voice note."""
    now = now or dt.datetime.now(dt.timezone.utc)
    out = []
    for m in [m for m in messages if isinstance(m, dict)][-5:]:
        mid = 'waweb:' + str(m.get('id') or '')[:200]
        if not m.get('id') or m.get('mine') or str(m.get('id')).startswith('true_'):
            continue  # «true_…» ids are our own outgoing messages in WhatsApp Web
        # A general read can store a voice message before its audio is
        # captured. Retry only a demonstrably recent voice with actual bytes;
        # the separate amjad_group_replies ledger still prevents double replies.
        if mid in seen:
            if not m.get('voice') or not m.get('audio') or not voice_retry_at:
                continue
            retry_at = voice_retry_at(m.get('meta'))
            if (retry_at is None or not retry_at.tzinfo or
                    not -dt.timedelta(minutes=2) <= now - retry_at <= MAX_AGE):
                continue
        at, who = parse_meta(m.get('meta'))
        if US.search(str(who or '')):
            continue
        if m.get('meta') and now - at.astimezone(dt.timezone.utc) > MAX_AGE:
            continue
        text = str(m.get('text') or '').strip()
        if m.get('voice') and not m.get('audio'):
            print('AMJAD_VOICE_NO_AUDIO', mid[-24:], flush=True)
            continue
        if not text and not m.get('audio'):
            continue
        out.append({'id': mid, 'who': who or '', 'text': text, 'audio': m.get('audio') or '', 'voice': bool(m.get('voice'))})
    return out


def transcribe(audio_b64):
    import httpx
    data = base64.b64decode(audio_b64)
    eleven, key = os.getenv('ELEVENLABS_API_KEY', ''), os.getenv('OPENAI_API_KEY', '')
    audio = ('voice.wav', data, 'audio/wav') if data[:4] == b'RIFF' and data[8:12] == b'WAVE' else ('voice.ogg', data, 'audio/ogg')
    with httpx.Client(timeout=60) as client:
        if eleven:
            r = client.post('https://api.elevenlabs.io/v1/speech-to-text', headers={'xi-api-key': eleven},
                            data={'model_id': os.getenv('ELEVENLABS_STT_MODEL', 'scribe_v1')}, files={'file': audio})
        elif key:
            r = client.post('https://api.openai.com/v1/audio/transcriptions', headers={'Authorization': 'Bearer ' + key},
                            data={'model': 'gpt-4o-mini-transcribe', 'response_format': 'json'}, files={'file': audio})
        else:
            return ''
        r.raise_for_status()
        return str(r.json().get('text') or '').strip()[:2000]


def speak(text):
    from app import driver_voice
    from app.transport_desk import run_async
    lang, words = driver_voice.spoken_part(text)
    if len(words) < 2:
        return None
    return run_async(lambda: driver_voice.speak(words, lang, driver_voice.MANAGER_STYLE if lang == 'ar' else None), timeout=90)


def _answer(group, who, text, voice):
    from app import virtual_office
    prompt = PROMPT.format(group=group, who=who or 'عضو في القروب', voice=' (رسالة صوتية، هذا نصها)' if voice else '',
                           text=text[:1500])
    return str(virtual_office.ask('exchange', prompt, who or 'عضو القروب', manager=False, channel='قروب واتساب') or '').strip()


def handle(group, items):
    """Answer the new messages of the group (called after a WhatsApp Web read)."""
    from app import agent_runner
    if not items:
        return 0
    init()
    done = 0
    for it in items:
        with db() as c:
            if c.execute('SELECT 1 FROM amjad_group_replies WHERE message_id=%s', (it['id'],)).fetchone():
                continue
            hour = c.execute("""SELECT COUNT(*) n FROM amjad_group_replies WHERE status='sent' AND created_at > NOW() - INTERVAL '1 hour'""").fetchone()['n']
            c.execute('''INSERT INTO amjad_group_replies(message_id,group_name,sender,asked,voice,status,created_at)
                VALUES(%s,%s,%s,%s,%s,'working',%s)''', (it['id'], group[:200], it['who'][:120], it['text'][:2000], bool(it['audio']), utcnow()))
        status, reply, tid = 'skipped', '', None
        try:
            text = it['text']
            if it['audio']:
                text = transcribe(it['audio']) or text
            if not text:
                status = 'no_text'
            elif hour >= REPLY_PER_HOUR:
                status = 'rate_limited'
            else:
                reply = _answer(group, it['who'], text, bool(it['audio']))
                if reply and not re.match(r'^\W*SKIP\b', reply, re.I) and 'SKIP' != reply.strip().upper():
                    reply = re.sub(r'^💱?\s*أمجد\s*[—-]\s*[^:\n]*:\s*', '', reply).strip()[:1500]
                    audio = speak(reply) if it['audio'] else None
                    params = {'group': group, 'text': reply, 'purpose': 'amjad'}
                    if audio:
                        params['audio_b64'] = base64.b64encode(audio).decode()
                    tid, err = agent_runner.create_task('wa_group_post', params, 'أمجد')
                    status = 'sent' if tid else 'post_failed:' + str(err)[:60]
                    done += bool(tid)
        except Exception as exc:
            status = 'error:' + type(exc).__name__
            print('AMJAD_REPLY_ERROR', type(exc).__name__, str(exc)[:160], flush=True)
        with db() as c:
            c.execute('UPDATE amjad_group_replies SET status=%s, reply=%s, task_id=%s WHERE message_id=%s',
                      (status[:40], reply[:2000], tid, it['id']))
        print('AMJAD_REPLY', group[:30], status, 'voice' if it['audio'] else 'text', '«' + it['text'][:50].replace('\n', ' ') + '»',
              ('→ ' + reply[:60].replace('\n', ' ')) if reply else '', flush=True)
    return done
