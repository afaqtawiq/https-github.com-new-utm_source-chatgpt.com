"""بريد الموانئ والمحطات عند سلطان (قرار المالك 23 ديسمبر 2026).

«دور من في المكتب متابعة مواني دبي والبحر الاحمر والمواني وفواتيرها وسدادتها ومتابعة التمديد… عشان نربطو بالجيميل»
→ سلطان. رسائل الموانئ تصل إلى afaqtawiq@gmail.com وتُحوَّل تلقائيًا (فلتر Gmail يضبطه المالك) إلى البريد الرسمي
info@afaqtawiqs.net الذي يُزامَن كل دقيقة؛ هنا نقرأ منه رسائل الموانئ فقط. رسائل رموز التحقق لا تُعرض أبدًا:
الدخول للبوابات يتم من المالك نفسه.
"""
import re

PORT_SENDERS = re.compile(r'(dpworld|rsgt|redseagateway|red\s*sea\s*gateway|mawani|saudiports|jeddah.?port|'
                          r'kapl|kingabdullahport|sgp\.com\.sa|ksa.?terminal|fasah)', re.I)
PORT_WORDS = re.compile(r'(DP\s*World|RSGT|Red Sea Gateway|Gate\s*Pass|بوابة الخروج|موانئ دبي|البحر الأحمر|'
                        r'invoice|فاتورة|storage|تخزين|demurrage|detention|free\s*time|تمديد)', re.I)
OTP = re.compile(r'(verification code|one[- ]time|OTP|رمز التحقق|رمز التفعيل|security code|login code|كلمة المرور)', re.I)


def is_port(sender, subject):
    return bool(PORT_SENDERS.search(sender or '') or (PORT_SENDERS.search(subject or '') and PORT_WORDS.search(subject or '')))


def is_code(subject, body):
    return bool(OTP.search(subject or '') or OTP.search((body or '')[:400]))


def inbox(c, days=14, query='', limit=15):
    from app.mail_desk import mailbox_user
    uid = mailbox_user(c)
    if not uid:
        return 'البريد الرسمي غير متصل بالمنصة.'
    days = max(1, min(int(days or 14), 60))
    rows = c.execute("""SELECT id, sender, subject, body, received, imported_at FROM spacemail_inbox
                        WHERE user_id=%s AND imported_at > now() - (%s || ' days')::interval ORDER BY id DESC LIMIT 400""",
                     (uid, str(days))).fetchall()
    q = str(query or '').strip().lower()
    out = []
    for r in rows:
        if not is_port(r['sender'], r['subject']) or is_code(r['subject'], r['body']):
            continue
        text = ((r['subject'] or '') + ' ' + (r['body'] or '')).lower()
        if q and q not in text:
            continue
        snippet = re.sub(r'\s+', ' ', (r['body'] or ''))[:160]
        out.append(f"#{r['id']} · {r['received'] or r['imported_at']} · {r['sender']}\n   {r['subject'] or '(بدون عنوان)'} — {snippet}")
        if len(out) >= max(1, min(int(limit or 15), 30)):
            break
    if not out:
        return (f'لا توجد رسائل من الموانئ/المحطات في البريد خلال {days} يومًا'
                + (f' تطابق «{query}»' if q else '')
                + '. تأكد أن تحويل رسائل الموانئ من afaqtawiq@gmail.com إلى info@afaqtawiqs.net مفعّل في Gmail.')
    return f'📨 رسائل الموانئ والمحطات ({len(out)}) — لفتح رسالة: «افتح الرسالة #رقم»:\n' + '\n'.join(out)
