"""How to register on the «سوق آفاق طويق» app, in Arabic, English and Urdu (owner, 7 Dec 2026: «اضف طريقة التسجيل بالعربي
والانجليزي والاردو»). A driver who asks «كيف طريقة التسجيل» gets these steps at once instead of a clarifying question."""
import re

from app.driver_app_invite import URL

REG = re.compile(r'تسجيل|التسجيل|اسجل|أسجل|سجل(?:ني|ت)?\b|سجّل|انضمام|register|registration|sign ?up|رجسٹر|رجسٹریشن|اندراج', re.I)
DRIVER = re.compile(r'سائق|سواق|سايق|سطح|صطح|كاصب|شاحن|تريل|براد|دينا|لوري|نقل|حمول|تطبيق|سوق|آفاق|افاق|driver|truck|app|ڈرائیور|گاڑی', re.I)
CUSTOMS = re.compile(r'سابر|فسح|سجل تجاري|السجل التجاري|منتج|بيان|جمرك|تخليص|saber|fasah|customs', re.I)

TEXT = f'''طريقة التسجيل في تطبيق «سوق آفاق طويق» للسائقين:
1. افتح الرابط: {URL}
2. اضغط «أنا سائق».
3. اختر الدولة واكتب رقم جوالك بدون رمز الدولة، والدور «سائق».
4. وافق على إرسال الرقم للتحقق واضغط «إرسال رمز التحقق».
5. اكتب الرمز اللي يوصلك برسالة SMS واضغط «تحقق ودخول».
6. أول مرة فقط: اكتب اسمك واضغط «إنشاء الحساب».
بعدها تشوف الحمولات المتاحة وصافي أجرك، وتوصلك عروضنا هنا على الواتساب كالعادة.

How to register on the «Afaq Tuwaiq Market» app (drivers):
1. Open: {URL}
2. Tap «I am a driver» (أنا سائق). You can switch the language to English at the top of the page.
3. Choose your country, enter your mobile number without the country code, and select the role «Driver».
4. Agree to send your number for verification, then tap «Send verification code».
5. Enter the code you receive by SMS and tap «Verify and sign in».
6. First time only: type your name and tap «Create account».

«سوق آفاق طویق» ایپ میں ڈرائیور رجسٹریشن کا طریقہ:
1. یہ لنک کھولیں: {URL}
2. «میں ڈرائیور ہوں» (أنا سائق) دبائیں۔ صفحے کے اوپر سے زبان «اردو» منتخب کر سکتے ہیں۔
3. اپنا ملک منتخب کریں، ملک کے کوڈ کے بغیر اپنا موبائل نمبر لکھیں، اور کردار «ڈرائیور» چنیں۔
4. تصدیق کے لیے نمبر بھیجنے کی منظوری دیں اور «تصدیقی کوڈ بھیجیں» دبائیں۔
5. SMS میں آنے والا کوڈ لکھیں اور «تصدیق کریں اور داخل ہوں» دبائیں۔
6. صرف پہلی بار: اپنا نام لکھیں اور «اکاؤنٹ بنائیں» دبائیں۔'''


def asks_signup(text):
    """A driver asking how to register: a registration word, short or with a driver/app word, and no customs topic."""
    t = str(text or '').strip()
    if not t or not REG.search(t) or CUSTOMS.search(t):
        return False
    return len(t) <= 60 or bool(DRIVER.search(t))
