"""Afaq Tuwaiq work-computer runner.

Runs on a dedicated work computer and opens its OWN browser profile, where you sign in to sites yourself.
It never types passwords/OTP codes and never stores them, never exports cookies, and only opens allowlisted sites.

Security:
- The device token is kept in Windows Credential Manager (keyring), never in a file or in the code.
  `python afaq_runner.py --reset` removes it; rotate/revoke it from /agent-runner.
- Every navigation, redirect, popup and download is checked against the allowlist; anything else is blocked and
  stops the task.
- Stop works during execution: the runner polls the server and aborts in-flight requests.
- Submitting forms, paying, deleting or sending data waits for the manager's approval of that single action.
- No screenshots of sign-in pages or pages showing a password field.
"""
import argparse
import base64
import csv
import hashlib
import io
import json
import os
import pathlib
import re
import subprocess
import sys
import threading
import time
import unicodedata
from urllib.parse import urlparse

import requests

SERVICE = 'AfaqTuwaiqRunner'
HOME = pathlib.Path(os.getenv('APPDATA') or pathlib.Path.home() / '.config') / 'AfaqRunner'
CONFIG = HOME / 'config.json'
PROFILE = pathlib.Path(os.getenv('LOCALAPPDATA') or pathlib.Path.home() / '.local' / 'share') / 'AfaqRunner' / 'browser-profile'
DOWNLOADS = pathlib.Path(os.getenv('AFAQ_RUNNER_DOWNLOADS') or pathlib.Path.home() / 'Documents' / 'AfaqRunner')
FASAH = 'https://fasah.zatca.gov.sa/ar/broker/2.0/'
SENSITIVE = re.compile(r'(دفع|سداد|ادفع|حذف|احذف|إلغاء|الغاء|إرسال|ارسال|اعتماد|تأكيد|تاكيد|submit|pay|delete|remove|confirm|send|save)', re.I)
SECRET_FIELD = re.compile(r'(password|passwd|otp|رمز|كلمة|cvv|card|iban|ايبان|بطاقة)', re.I)


SABER_LOGIN = 'https://saber.sa/Account/Login?user_type=5'
SABER_HOSTS = ('saber.sa', 'www.saber.sa', 'iam.saber.sa')
SABER_UI_MARKERS = ('طلب مطابقة إرسالية جديد', 'طلبات مطابقة الإرسالية', 'طلب مطابقة إرسالية',
    'طلبات مضافة مسبقاً', 'المنتجات المضافة', 'طلب شهادة مطابقة منتج', 'تفاصيل الطلب', 'تفاصيل طلب')
SABER_FIELDS = {
    'invoice_number': ('رقم الفاتورة', 'Invoice Number'),
    'invoice_date': ('تاريخ الفاتورة', 'Invoice Date'),
    'supplier_name': ('اسم المورد', 'Supplier Name'),
    'country_of_origin': ('بلد المنشأ', 'Country of Origin'),
}
SABER_ISSUE_LABELS = ('إصدار الشهادة', 'إصدار شهادة الإرسالية')


PORT_MANUAL = {
    'dpworld': ('https://www.dpworld.sa/Account/Login', ('www.dpworld.sa', 'dpworld.sa')),
    'rsgt': ('https://portal.rsgt.com/', ('portal.rsgt.com',)),
    'mawani': ('https://mawani.gov.sa/customerportal', ('mawani.gov.sa', 'www.mawani.gov.sa')),
}
PORT_MANUAL_LABELS = ('Generate Invoice', 'Issue Invoice', 'Get Invoice', 'إصدار الفاتورة', 'إنشاء فاتورة', 'إصدار فاتورة')
PORT_INVOICE_NUMBER = re.compile(r'(?:Invoice\s*(?:No\.?|Number|#)|رقم\s*الفاتورة)\s*[:：]?\s+([A-Z0-9][A-Z0-9/-]{3,39})', re.I)


def port_url(url, portal=None):
    try:
        p = urlparse(str(url or ''))
        hosts = PORT_MANUAL[portal][1] if portal else tuple(h for _, pair in PORT_MANUAL.values() for h in pair)
        return p.scheme == 'https' and p.hostname in hosts and not p.username and not p.password and p.port in (None, 443)
    except (ValueError, KeyError, TypeError):
        return False


def port_has_ref(text, ref):
    return bool(re.fullmatch(r'[A-Z0-9][A-Z0-9/-]{4,39}', ref) and re.search(r'(?<![A-Z0-9/-])' + re.escape(ref) + r'(?![A-Z0-9/-])', text, re.I))


def port_invoice_numbers(text, ref):
    return {m.group(1).upper() for m in PORT_INVOICE_NUMBER.finditer(text)
            if re.search(r'\d', m.group(1)) and m.group(1).upper() != ref}


def saber_url(url, authenticated=False, blank=False):
    if blank and url == 'about:blank':
        return True
    try:
        p = urlparse(str(url or ''))
        hosts = SABER_HOSTS[:2] if authenticated else SABER_HOSTS
        return p.scheme == 'https' and p.hostname in hosts and not p.username and not p.password and p.port in (None,443) and (
            not authenticated or not re.search(r'(login|signin|auth|otp|register)', p.path, re.I))
    except ValueError:
        return False


def saber_normalize(text):
    t = unicodedata.normalize('NFKC', str(text or ''))
    t = re.sub(r'[\u064b-\u065f\u0670\u0640]', '', t)
    t = t.translate(str.maketrans('أإآى', 'اااي'))
    return re.sub(r'\s+', ' ', t).strip().lower()


def saber_has_anchor(text, labels, expected):
    """An exact, unique labeled identity, not a number merely somewhere in a request list."""
    expected = saber_normalize(expected)
    if not expected:
        return False
    norm = saber_normalize(text)
    opts = '|'.join(re.escape(saber_normalize(x)) for x in sorted(labels, key=len, reverse=True))
    matches = list(re.finditer(r'(?<![\w])(?:'+opts+r')\s*[:：]?\s*', norm))
    if len(matches) != 1:
        return False
    rest = norm[matches[0].end():]
    return bool(re.match(re.escape(expected)+r'(?![\w/-])', rest))


class Stop(Exception):
    pass


# ---------- configuration and token (secure storage) ----------

def load_server():
    if CONFIG.exists():
        return json.loads(CONFIG.read_text(encoding='utf-8'))['server']
    HOME.mkdir(parents=True, exist_ok=True)
    server = input('رابط نظام آفاق طويق [https://gulf-logistics-ai-v7-production.up.railway.app]: ').strip() or \
        'https://gulf-logistics-ai-v7-production.up.railway.app'
    CONFIG.write_text(json.dumps({'server': server.rstrip('/')}), encoding='utf-8')
    return server.rstrip('/')


def load_token(store=None):
    import keyring
    store = store or keyring
    token = store.get_password(SERVICE, 'device-token')
    if not token:
        import getpass
        token = getpass.getpass('رمز الجهاز من صفحة /agent-runner (لن يظهر أثناء الكتابة): ').strip()
        store.set_password(SERVICE, 'device-token', token)
    return token


def reset_token(store=None):
    import keyring
    store = store or keyring
    try:
        store.delete_password(SERVICE, 'device-token')
    except Exception:
        pass


class Api:
    def __init__(self, base, token):
        self.base, self.headers = base.rstrip('/'), {'X-Runner-Token': token, 'X-Afaq-Secretary-Group': '1', 'X-Afaq-Secretary-Anchor': '1', 'X-Afaq-Secretary-Clean': '1', 'X-Afaq-Secretary-History': '1', 'X-Afaq-Runner-Rev': '2027-01-02a'}

    def _send(self, method, path, payload, timeout, tries):
        # The system can answer slowly while it reads a declaration: wait longer and try again instead of failing the task.
        last = None
        for attempt in range(tries):
            try:
                r = requests.request(method, self.base + path, json=payload, headers=self.headers, timeout=timeout)
                r.raise_for_status()
                return r.json()
            except (requests.Timeout, requests.ConnectionError) as exc:
                last = exc
                time.sleep(3 + 4 * attempt)
        raise last

    def post(self, path, payload=None):
        # «claim» is not repeated here (a lost answer could leave a claimed task behind); the main loop asks again.
        return self._send('POST', path, payload or {}, 90, 1 if path.endswith('/claim') else 3)

    def get(self, path):
        return self._send('GET', path, None, 60, 3)


# ---------- checks ----------

def allowed(url, domains, loopback=False):
    p = urlparse(str(url or ''))
    host = (p.hostname or '').lower()
    if p.scheme in ('about', 'data', 'blob') or url in ('about:blank', ''):
        return True
    schemes = ('https', 'http') if loopback and host == '127.0.0.1' else ('https',)
    return p.scheme in schemes and any(host == d or host.endswith('.' + d) for d in domains)


def verify(path):
    """True only if the saved file exists, is non-empty and opens as its type."""
    data = pathlib.Path(path).read_bytes()
    if not data:
        return False
    name = str(path).lower()
    if name.endswith('.pdf'):
        return data.startswith(b'%PDF') and b'%%EOF' in data[-2048:]
    if name.endswith('.xlsx'):
        import zipfile
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                return z.testzip() is None and '[Content_Types].xml' in z.namelist()
        except zipfile.BadZipFile:
            return False
    if name.endswith('.csv'):
        try:
            return len(list(csv.reader(io.StringIO(data.decode('utf-8-sig'))))) > 1
        except UnicodeDecodeError:
            return False
    if name.endswith('.txt'):
        try:
            return bool(data.decode('utf-8').strip())
        except UnicodeDecodeError:
            return False
    if name.endswith('.jpg'):
        return data.startswith(b'\xff\xd8\xff')
    if name.endswith('.png'):
        return data.startswith(b'\x89PNG')
    return False


MIME = {'.pdf': 'application/pdf', '.csv': 'text/csv', '.txt': 'text/plain', '.png': 'image/png', '.jpg': 'image/jpeg',
        '.xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'}


# ---------- task execution ----------

class Task:
    def __init__(self, api, task, domains, context, loopback=False):
        self.api, self.id, self.kind, self.params = api, task['id'], task['kind'], task['params']
        self.domains, self.context, self.loopback = domains, context, loopback
        self.dir = DOWNLOADS / f'task-{self.id}'
        self.dir.mkdir(parents=True, exist_ok=True)
        self.stopped = threading.Event()
        self.keep = set()
        self.blocked = []
        self.last_poll = 0
        self.active = False
        self.saber_targets, self.saber_guards, self.preserved_saber = set(), [], set()
        self.preserved_ports = set()

    # control
    def poll(self, force=False):
        _BEAT[0] = time.time()
        if self.stopped.is_set():
            raise Stop()
        if force or time.time() - self.last_poll > 2:
            self.last_poll = time.time()
            if self.api.get(f'/api/runner/tasks/{self.id}/control').get('stop'):
                self.stopped.set()
                raise Stop()

    def wait(self, page, seconds):
        end = time.time() + seconds
        while time.time() < end:
            self.poll()
            if self.blocked:
                raise ValueError('حاول الموقع فتح عنوان غير مسموح؛ أوقفت المهمة.')
            page.wait_for_timeout(500)

    # guards (installed on the browser context)
    def on_route(self, route):
        req = route.request
        try:
            if req.frame.page in getattr(self, 'preserved_ports', set()):
                return route.continue_()  # manual owner sign-in in an independently kept port tab
            if req.frame.page in self.preserved_saber:
                return route.continue_()  # user-owned SABER tab during unrelated work
        except Exception:
            pass
        if self.stopped.is_set():
            return route.abort()
        # Only top-level page navigations are restricted; embedded frames of an allowed site (sign-in widgets,
        # accessibility tools) must load or the site itself breaks.
        top = False
        try:
            top = req.is_navigation_request() and req.frame.parent_frame is None
        except Exception:
            top = req.is_navigation_request()
        if top and not allowed(req.url, self.domains, self.loopback):
            self.blocked.append(req.url)
            return route.abort('blockedbyclient')
        return route.continue_()

    def on_page(self, page):
        def check(*_):
            if not self.active:
                return
            if not allowed(page.url, self.domains, self.loopback):
                self.blocked.append(page.url)
                try:
                    page.close()
                except Exception:
                    pass
        page.on('framenavigated', lambda frame: check() if frame == page.main_frame else None)
        page.on('download', self.on_download)

    def on_download(self, download):
        if not self.active:
            return
        if not allowed(download.url, self.domains, self.loopback):
            self.blocked.append(download.url)
            download.cancel()

    def safe_for_screenshot(self, page):
        if re.search(r'(login|signin|auth|otp)', page.url, re.I):
            return False
        try:
            return page.locator('input[type=password]:visible').count() == 0
        except Exception:
            return False

    def step(self, text, ok=True, page=None):
        _BEAT[0] = time.time()
        shot = None
        if page is not None and self.safe_for_screenshot(page):
            try:
                shot = base64.b64encode(page.screenshot(full_page=False, type='png')).decode()
            except Exception:
                shot = None
        print(('✓ ' if ok else '✗ ') + text, flush=True)
        r = self.api.post(f'/api/runner/tasks/{self.id}/step', {'text': text, 'ok': ok, 'screenshot_b64': shot,
                                                               'url': page.url if page is not None else ''})
        if r.get('stop'):
            self.stopped.set()
            raise Stop()

    def approval(self, action, detail, page=None):
        """Ask the manager for ONE sensitive action and wait (max 15 minutes). Returns True only if approved."""
        self.step('بانتظار موافقتك على: ' + action, page=page)
        aid = str(self.api.post(f'/api/runner/tasks/{self.id}/approval', {'action': action, 'detail': detail})['approval_id'])
        end = time.time() + 15 * 60
        while time.time() < end:
            state = self.api.get(f'/api/runner/tasks/{self.id}/control')
            if state.get('stop'):
                self.stopped.set()
                raise Stop()
            decision = state.get('approvals', {}).get(aid)
            if decision in ('approved', 'denied'):
                self.step(('تمت الموافقة على: ' if decision == 'approved' else 'رُفض: ') + action, decision == 'approved')
                return decision == 'approved'
            time.sleep(3)
        return False

    def upload(self, path, source_url=''):
        data = pathlib.Path(path).read_bytes()
        ok = verify(path)
        mime = MIME.get(pathlib.Path(path).suffix.lower(), 'application/octet-stream')
        self.api.post(f'/api/runner/tasks/{self.id}/file', {'name': pathlib.Path(path).name, 'mime': mime, 'verified': ok,
                                                           'sha256': hashlib.sha256(data).hexdigest(), 'source_url': source_url,
                                                           'data_b64': base64.b64encode(data).decode()})
        self.step(f'حُفظ {pathlib.Path(path).name} ({len(data):,} بايت) — ' + ('تم التحقق أنه يفتح' if ok else 'فشل التحقق: الملف لا يفتح'), ok)
        return ok

    def open(self, url):
        if not allowed(url, self.domains, self.loopback):
            raise ValueError('موقع غير مسموح: ' + url)
        page = self.context.new_page()
        page.goto(url, wait_until='domcontentloaded', timeout=60000)
        if self.blocked or not allowed(page.url, self.domains, self.loopback):
            raise ValueError('حاول الموقع التحويل إلى عنوان غير مسموح؛ أوقفت المهمة.')
        return page

    def run(self):
        if self.kind == 'port_manual':
            return self.do_port_manual()  # independently guard only the selected port tab
        if self.kind.startswith('saber_'):
            # No global task routing; the SABER tab is independently guarded and kept open for manual login.
            self.active = True
            try:
                return getattr(self, 'do_' + self.kind)()
            finally:
                self.active = False
                for page, guard, popup in self.saber_guards:
                    try:
                        page.remove_listener('popup', popup)
                        page.unroute('**/*', guard)
                    except Exception:
                        pass
        self.active = True
        self.preserved_saber = {p for p in self.context.pages if saber_url(p.url)}
        self.preserved_ports = {p for p in self.context.pages if port_url(p.url)}
        self.context.route('**/*', self.on_route)
        self.context.on('page', self.on_page)
        try:
            return getattr(self, 'do_' + self.kind)()
        finally:
            self.active = False
            for p in list(self.context.pages)[1:]:
                if p in self.keep or p in self.preserved_saber or p in self.preserved_ports or 'web.whatsapp.com' in (p.url or ''):
                    continue
                try:
                    p.close()
                except Exception:
                    pass
            try:
                self.context.remove_listener('page', self.on_page)
                self.context.unroute('**/*')
            except Exception:
                pass

    # ---------- Temporary port desk: manual sign-in and one selected visible record ----------
    def port_report(self, text, ok=True):
        path = self.dir / 'port-result.txt'
        path.write_text(text, encoding='utf-8')
        return bool(self.upload(path) and ok)  # no URL, screenshot, cookies or authentication data

    def port_record(self, page, portal, ref):
        if not port_url(page.url, portal) or not self.safe_for_screenshot(page):
            raise ValueError('سجّل الدخول بنفسك وافتح السجل المطلوب على البوابة الرسمية.')
        # Read only a unique visible row, not the body, login page or another customer's rows.
        rows = page.locator('tr, [role=row]')
        if rows.count() > 300:
            raise ValueError('ضيّق القائمة إلى السجل المطلوب أولًا.')
        found = []
        for row in rows.all():
            if row.is_visible():
                text = row.inner_text(timeout=2000).strip()
                if port_has_ref(text, ref):
                    found.append((row, text))
        if len(found) != 1 or len(found[0][1]) > 3000:
            raise ValueError('لم أجد سجلًا واحدًا ظاهرًا يطابق المرجع؛ افتح نتيجة البحث المحددة وأعد القراءة.')
        row, text = found[0]
        if re.search(r'password|passcode|\bOTP\b|CVV|كلمة المرور|رمز التحقق|رقم البطاقة', text, re.I):
            raise ValueError('السجل يتضمن حقولًا حساسة؛ لا يمكن قراءته.')
        return row, text

    def port_issue_button(self, row, label):
        if label not in PORT_MANUAL_LABELS or SENSITIVE.search(label):
            raise ValueError('زر غير مسموح: الإصدار المستقل فقط دون الدفع.')
        buttons = row.locator('button')
        matches = [b for b in buttons.all() if b.is_visible() and b.is_enabled()
                   and b.inner_text(timeout=1000).strip() == label]
        if len(matches) != 1:
            raise ValueError('لم يظهر زر إصدار مستقل واحد في السجل؛ لن أضغط على رابط أو زر غير متحقق.')
        return matches[0]

    def do_port_manual(self):
        portal, mode = self.params.get('portal'), self.params.get('mode')
        if portal not in PORT_MANUAL or mode not in ('open', 'read', 'issue'):
            return self.port_report('طلب البوابة غير صالح.', False)
        ref = str(self.params.get('reference') or '')
        if mode != 'open' and not re.fullmatch(r'[A-Z0-9][A-Z0-9/-]{4,39}', ref):
            return self.port_report('مرجع السجل غير صالح.', False)
        pages = [p for p in self.context.pages if not p.is_closed() and port_url(p.url, portal)]
        if len(pages) > 1:
            return self.port_report('اترك تبويبًا واحدًا فقط للبوابة المطلوبة.', False)
        if not pages and mode != 'open':
            return self.port_report('افتح البوابة من سلطان على جهاز العمل وسجّل الدخول يدويًا ثم افتح السجل.', False)
        page = pages[0] if pages else self.context.new_page()
        def guard(route):
            req = route.request
            if self.stopped.is_set():
                return route.abort()
            if req.is_navigation_request() and not port_url(req.url, portal):
                self.blocked.append('انتقال خارج البوابة الرسمية')
                return route.abort('blockedbyclient')
            return route.continue_()
        def popup(other):
            self.blocked.append('نافذة إضافية تحتاج مراجعة يدوية')
            try:
                other.close()
            except Exception:
                pass
        clicked = False
        self.keep.add(page)
        page.route('**/*', guard)
        page.on('popup', popup)
        try:
            self.poll(force=True)
            if mode == 'open':
                if not pages:
                    page.goto(PORT_MANUAL[portal][0], wait_until='domcontentloaded', timeout=60000)
                if self.blocked or not port_url(page.url, portal):
                    return self.port_report('تعذر فتح البوابة الرسمية؛ افتحها يدويًا في متصفح جهاز العمل.', False)
                page.bring_to_front()
                self.step('فتحت تبويب البوابة على جهاز العمل؛ سجّل الدخول بنفسك واتركه مفتوحًا.')
                return self.port_report('تم فتح التبويب فقط. لا دليل بعد على تسجيل الدخول أو وضع الحاوية أو الفاتورة.')
            row, before = self.port_record(page, portal, ref)
            # Only unambiguous, separate native invoice buttons are listed. Navigation tabs and combined pay buttons are not.
            labels = []
            for label in PORT_MANUAL_LABELS:
                try:
                    self.port_issue_button(row, label)
                    labels.append(label)
                except ValueError:
                    pass
            proof = 'البوابة: ' + portal + '\nالمرجع: ' + ref + '\nالسجل الظاهر:\n' + before
            if mode == 'read':
                self.step('قُرئ سجل واحد مطابق للمرجع دون تنفيذ إجراء.')
                return self.port_report(proof + '\nأزرار إصدار منفصلة مرئية (إن وجدت): ' + (' | '.join(labels) or 'غير مثبتة'))
            label = self.params.get('button')
            if label not in labels or port_invoice_numbers(before, ref):
                return self.port_report(proof + '\nأوقفت الإصدار: لا يوجد زر منفصل واضح أو توجد فاتورة بالفعل. راجعها دون تكرار.', False)
            old_url = page.url  # held locally only; never exported
            if not self.approval('إصدار فاتورة فقط (بدون سداد)', portal + ' / ' + ref + ' / ' + label):
                return self.port_report('لم تصدر فاتورة: لم تصل موافقة المالك على الإصدار.', False)
            row, now = self.port_record(page, portal, ref)
            if self.blocked or page.url != old_url or now != before:
                return self.port_report('تغيّرت الشاشة بعد الموافقة؛ لم أضغط الإصدار. راجع السجل يدويًا.', False)
            button = self.port_issue_button(row, label)
            self.poll(force=True)
            clicked = True  # even an exception may have sent the request; never retry
            button.click(timeout=5000)
            self.wait(page, 3)
            _, after = self.port_record(page, portal, ref)
            new_invoices = port_invoice_numbers(after, ref) - port_invoice_numbers(before, ref)
            if not self.blocked and after != before and len(new_invoices) == 1:
                self.step('ظهر رقم فاتورة جديد في السجل المطابق بعد موافقة المالك؛ لم تُنفّذ عملية سداد.')
                return self.port_report('البوابة: ' + portal + '\nالمرجع: ' + ref + '\nرقم الفاتورة الظاهر: ' + next(iter(new_invoices)) + '\nالسجل بعد الإصدار:\n' + after)
            return self.port_report('جرت محاولة إصدار واحدة بعد الموافقة؛ لم يثبت ظهور رقم فاتورة جديد. لا تكررها وافحص الموقع يدويًا.', False)
        except Stop:
            raise
        except ValueError as exc:
            # Our messages contain no URL or credentials; third-party exceptions must not be copied.
            safe = {'سجّل الدخول بنفسك وافتح السجل المطلوب على البوابة الرسمية.',
                    'ضيّق القائمة إلى السجل المطلوب أولًا.',
                    'لم أجد سجلًا واحدًا ظاهرًا يطابق المرجع؛ افتح نتيجة البحث المحددة وأعد القراءة.',
                    'السجل يتضمن حقولًا حساسة؛ لا يمكن قراءته.',
                    'زر غير مسموح: الإصدار المستقل فقط دون الدفع.',
                    'لم يظهر زر إصدار مستقل واحد في السجل؛ لن أضغط على رابط أو زر غير متحقق.'}
            message = 'تعذر استكمال فحص البوابة؛ راجع التبويب يدويًا.'
            if clicked:
                message = 'حالة الإصدار غير مؤكدة بعد محاولة واحدة؛ لا تكررها قبل مراجعة البوابة.'
            elif str(exc) in safe:
                message = str(exc)
            return self.port_report(message, False)
        except Exception:
            return self.port_report('حالة الإصدار غير مؤكدة؛ لا تكررها.' if clicked else 'تعذر فحص البوابة؛ راجع التبويب يدويًا.', False)
        finally:
            try:
                page.remove_listener('popup', popup)
                page.unroute('**/*', guard)
            except Exception:
                pass

    # ---------- SABER: fixed official host, manual sign-in, case-bound actions ----------
    def saber_report(self, lines, ok=True):
        path = self.dir / 'saber-result.txt'
        path.write_text('\n'.join(lines), encoding='utf-8')
        saved = self.upload(path)  # Never transmit an authentication URL, screenshot, cookie, raw DOM or credentials.
        return bool(ok and saved)

    def saber_attach(self, page):
        # Route only the selected SABER tab. Other tabs (Fasah/WA) continue unchanged.
        if page in self.saber_targets:
            return
        self.keep.add(page)
        self.saber_targets.add(page)
        def guard(route):
            req = route.request
            if self.stopped.is_set():
                return route.abort()
            if req.is_navigation_request() and not saber_url(req.url, blank=True):
                self.blocked.append('SABER navigation refused')
                return route.abort('blockedbyclient')
            return route.continue_()
        def popup(opened):
            self.blocked.append('SABER popup requires manual review')
            try:
                opened.close()
            except Exception:
                pass
        page.route('**/*', guard)
        page.on('popup', popup)
        self.saber_guards.append((page, guard, popup))

    def saber_tab(self, connect=False):
        pages = [p for p in self.context.pages if not p.is_closed() and saber_url(p.url)]
        if len(pages) > 1:
            raise ValueError('أغلق تبويبات سابر الإضافية واترك تبويب الطلب المقصود فقط.')
        if pages:
            page = pages[0]
            self.saber_attach(page)
        elif connect:
            page = self.context.new_page()
            self.saber_attach(page)
            page.goto(SABER_LOGIN, wait_until='domcontentloaded', timeout=60000)
            if not saber_url(page.url) or self.blocked:
                raise ValueError('لم يكتمل فتح عنوان سابر الرسمي.')
        else:
            return None
        page.bring_to_front()
        return page

    @staticmethod
    def saber_text(page):
        # The DOM is read locally for identity checks, never returned or uploaded wholesale.
        if not saber_url(page.url, authenticated=True):
            return ''
        try:
            if page.locator('input[type=password]:visible, input[autocomplete="one-time-code"]:visible').count():
                return ''
            text = page.locator('body').inner_text(timeout=5000)
        except Exception:
            return ''
        norm = saber_normalize(text)
        # Positive evidence from the official account dashboard, not simply absence of password boxes.
        if not re.search(r'تسجيل الخروج|تسجيل خروج|log\s*out|sign\s*out', norm, re.I):
            return ''
        if not any(saber_normalize(x) in norm for x in SABER_UI_MARKERS):
            return ''
        return text

    def do_saber_connect(self):
        page = self.saber_tab(connect=True)
        self.poll(force=True)
        if self.saber_text(page):
            self.step('ظهر حساب سابر المفتوح على الجهاز؛ لم أكتب أي بيانات.')
            return self.saber_report(['session=authenticated_screen_detected', 'فتح حساب سابر — لم يقدم أي طلب.'])
        self.step('فُتح عنوان سابر. سجّل الدخول بنفسك على الكمبيوتر ثم اطلب فحص الاتصال؛ لم يتم تسجيل الدخول آليًا.')
        return self.saber_report(['session=manual_login_required', 'أدخل بيانات الدخول مباشرة في متصفح جهاز العمل.'])

    def do_saber_inspect(self):
        page = self.saber_tab()
        text = self.saber_text(page) if page else ''
        if not text:
            self.step('لم تثبت جلسة سابر المصادق عليها؛ افتح حساب المنشأة واترك تبويبه مفتوحًا.', False)
            return self.saber_report(['session=not_verified'], False)
        markers = [x for x in SABER_UI_MARKERS if saber_normalize(x) in saber_normalize(text)]
        lines = ['session=authenticated_screen_detected', 'الأقسام المعروفة الظاهرة: ' + ' | '.join(markers)]
        for key, labels in SABER_FIELDS.items():
            if any(page.get_by_label(label, exact=True).count() == 1 for label in labels):
                lines.append('خانة معروفة: ' + key)
        for label in SABER_ISSUE_LABELS:
            if page.get_by_role('button', name=label, exact=True).count() == 1:
                lines.append('زر معروف: ' + label)
        self.step('تم فحص الشاشة الموثقة لسابر — قراءة فقط؛ لم أقرأ قيم الخانات أو أرسل طلبًا.')
        return self.saber_report(lines)

    def do_saber_prepare(self):
        page = self.saber_tab()
        text = self.saber_text(page) if page else ''
        norm = saber_normalize(text)
        if not text or not saber_has_anchor(text, ('رقم السجل التجاري', 'السجل التجاري', 'Commercial Registration No'), self.params.get('commercial_registration')):
            self.step('لم أتحقق من سجل المستورد في الشاشة المفتوحة؛ لا تعبئة.', False)
            return self.saber_report(['prepare=blocked_importer'], False)
        if not (re.search(r'مطابقة (?:ال)?ارسالية', norm) and ('بيانات الفاتورة' in norm or 'اضافة فاتورة' in norm)):
            self.step('افتح شاشة فاتورة طلب مطابقة إرسالية للمستورد الصحيح؛ لم أعبئ أي شيء.', False)
            return self.saber_report(['prepare=wrong_screen'], False)
        fields = self.params.get('fields') or {}
        found = []
        for key, labels in SABER_FIELDS.items():
            value = str(fields.get(key) or '')
            if not value:
                continue
            # Different translated aliases may resolve to the same node; use the first exact unique label.
            loc = None
            for label in labels:
                candidate = page.get_by_label(label, exact=True)
                if candidate.count() > 1:
                    self.step('خانة غير فريدة في سابر؛ لم أغيّر أي قيمة.', False)
                    return self.saber_report(['prepare=ambiguous_label'], False)
                if candidate.count() == 1:
                    loc = candidate
                    break
            if loc is None or not loc.is_visible():
                continue
            typ = (loc.get_attribute('type') or 'text').lower()
            if loc.evaluate('(e) => e.tagName') != 'INPUT' or typ not in ('text', 'number', 'date') or not loc.is_editable():
                continue
            old = loc.input_value()
            if old and old != value:
                self.step('هناك قيمة مختلفة في خانة موجودة؛ لم أغيّر بياناتها أو أقدم الطلب.', False)
                return self.saber_report(['prepare=existing_value_conflict'], False)
            found.append((key, loc, value, old))
        if not any(key == 'invoice_number' for key, *_ in found):
            self.step('لم أجد خانة رقم الفاتورة الفريدة؛ توقفت قبل التعبئة.', False)
            return self.saber_report(['prepare=missing_invoice_field'], False)
        start = page.url
        lines = ['prepare=filled_fields_only', 'case=' + str(self.params['case_id'])]
        for key, loc, value, old in found:
            self.poll(force=True)
            if page.url != start or self.blocked or loc.input_value() not in ('', value):
                return self.saber_report(['prepare=screen_changed; review any fields already filled'], False)
            if not old: loc.fill(value)
            if loc.input_value() != value:
                return self.saber_report(['prepare=field_readback_mismatch; manual review required'], False)
            lines.append('تم التحقق من الخانة: ' + key)
        self.step('تمت تعبئة الحقول المعروفة وقراءتها ثانيةً. لم أرفع مستندًا أو أضغط حفظًا أو إرسالًا.')
        return self.saber_report(lines)

    def saber_issue_target(self, page):
        text = self.saber_text(page)
        norm = saber_normalize(text)
        # A list of several requests is never an acceptable action surface.
        if not text or not ('تفاصيل الطلب' in norm or 'تفاصيل طلب' in norm) or not re.search(r'مطابقة (?:ال)?ارسالية', norm):
            return None
        if not saber_has_anchor(text, ('حالة الطلب', 'Status'), 'بانتظار إصدار الشهادة'):
            return None
        for key, labels in (
            ('request_number', ('رقم الطلب', 'Request Number')),
            ('invoice_number', ('رقم الفاتورة', 'Invoice Number')),
            ('commercial_registration', ('رقم السجل التجاري', 'السجل التجاري', 'Commercial Registration No'))):
            if not saber_has_anchor(text, labels, self.params.get(key)):
                return None
        matches = []
        for label in SABER_ISSUE_LABELS:
            loc = page.get_by_role('button', name=label, exact=True)
            if loc.count() == 1 and loc.is_visible() and loc.is_enabled():
                info = loc.evaluate('(e) => ({tag:e.tagName,action:e.form?.action || e.getAttribute("formaction") || "",target:e.formTarget || e.form?.target || ""})')
                if info.get('tag') not in ('BUTTON','INPUT') or (info.get('action') and not saber_url(info['action'], authenticated=True)) or info.get('target') not in ('', '_self'):
                    return None
                matches.append(loc)
            elif loc.count() > 1:
                return None
        return matches[0] if len(matches) == 1 else None

    def do_saber_issue(self):
        page = self.saber_tab()
        target = self.saber_issue_target(page) if page else None
        if target is None:
            self.step('تعذر تثبيت شاشة إصدار طلب الإرسالية أو رقمه/الفاتورة/السجل/حالته؛ لم أضغط أي زر.', False)
            return self.saber_report(['issue=blocked_unverified_screen'], False)
        start = page.url
        detail = ('ملف سابر #' + str(self.params['case_id']) + '، الطلب ' + self.params['request_number']
                  + ' — إصدار واحد دون سداد.')
        if not self.approval('إصدار شهادة إرسالية سابر', detail):
            return self.saber_report(['issue=approval_denied'], False)
        self.poll(force=True)
        target = self.saber_issue_target(page) if page.url == start and not self.blocked else None
        if target is None:
            self.step('تغيرت الشاشة أثناء الموافقة؛ لم أضغط إصدارًا.', False)
            return self.saber_report(['issue=screen_changed'], False)
        # The documented issuance button is the only permitted click; no save/send/pay,
        # no repeat and no assertion of issuance based on a click.
        try:
            target.click(timeout=10000)
        except Exception:
            self.step('نتيجة الضغط غير مؤكدة؛ راجع الطلب في سابر. لن أكرر المحاولة.', False)
            return self.saber_report(['issue=outcome_unknown; reconcile before any retry'], False)
        if self.blocked:
            self.step('فتح الإصدار مسارًا يحتاج مراجعة يدوية؛ لم أكرر الضغط أو أسدد.', False)
            return self.saber_report(['issue=outcome_unknown; blocked navigation; reconcile'], False)
        self.step('ضغطت زر إصدار الشهادة مرة واحدة بعد الموافقة. تحقق من نتيجة المنصة أو فاتورة السداد؛ لم أسجل شهادة صادرة.')
        return self.saber_report(['issue=single_approved_click', 'official_certificate_not_verified', 'no_payment_or_repeat'])

    # kinds
    def do_download_test(self):
        url = self.api.base + '/agent-runner/test-file.pdf'
        self.step('بدأت التجربة: تنزيل ملف تجريبي من النظام')
        self.poll(force=True)
        r = self.context.request.get(url, timeout=60000)
        path = self.dir / 'afaq-runner-test.pdf'
        path.write_bytes(r.body())
        return self.upload(path)

    def do_download_file(self):
        url = self.params['url']
        if not allowed(url, self.domains, self.loopback):
            raise ValueError('موقع غير مسموح')
        self.poll(force=True)
        r = self.context.request.get(url, timeout=120000, max_redirects=0)
        if 300 <= r.status < 400:
            target = r.headers.get('location', '')
            if not allowed(target, self.domains, self.loopback):
                raise ValueError('التنزيل يحول إلى عنوان غير مسموح؛ أوقفت.')
            r = self.context.request.get(target, timeout=120000, max_redirects=0)
        name = re.sub(r'[^\w.\-]', '_', pathlib.Path(urlparse(url).path).name or 'download')
        path = self.dir / name
        path.write_bytes(r.body())
        self.step(f'نزل الملف ({len(r.body()):,} بايت)')
        return self.upload(path, url)

    CONSENT_DECLINE = ('Reject all', 'Reject All', 'Reject', 'Decline', 'Decline all', 'Allow selection', 'Allow necessary',
                       'Only necessary', 'Necessary only', 'Use necessary cookies only', 'Continue without accepting',
                       'رفض الكل', 'رفض', 'الضرورية فقط')
    TRACK_WORDS = re.compile(r'(vessel arrival|arrives|arrival|eta|estimated time|discharg|وصول|التفريغ)', re.I)

    def dismiss_consent(self, page):
        """Close a cookie banner choosing the privacy-preserving option (never «accept all» on our own)."""
        for name in self.CONSENT_DECLINE:
            for loc in (page.get_by_role('button', name=name, exact=True), page.get_by_text(name, exact=True)):
                try:
                    if loc.count() and loc.first.is_visible():
                        loc.first.click(timeout=4000)
                        self.wait(page, 2)
                        return name
                except Stop:
                    raise
                except Exception:
                    continue
        return None

    def do_wa_group_post(self):
        """Write the office's message in the management group from WhatsApp Web (owner, 9 Dec 2026). The WhatsApp Web
        session is the one the owner signed in by scanning the QR code in this Chrome window; nothing else is touched."""
        group, text = str(self.params.get('group') or 'المحاسبة'), str(self.params.get('text') or '').strip()
        audio = str(self.params.get('audio_b64') or '')
        doc = str(self.params.get('file_b64') or '')
        if not text and not audio and not doc:
            raise ValueError('لا يوجد نص للإرسال.')
        page = next((p for p in self.context.pages if 'web.whatsapp.com' in (p.url or '')), None)
        if page is None:
            page = self.open('https://web.whatsapp.com/')
        else:
            page.bring_to_front()
        for _ in range(40):
            self.poll()
            if page.locator('#pane-side').count():
                break
            self.wait(page, 1.5)
        else:
            raise ValueError('واتساب ويب غير مسجّل الدخول على جهاز العمل: امسح رمز QR من جوال رقم الوكيل في نافذة كروم الخاصة بالبرنامج.')
        # 14 Dec 2026: open the chat by its NAME (a message preview carrying the group's name opened the wrong chat).
        if not self.wa_open_chat(page, group):
            self.wa_type_search(page, group)
            self.wait(page, 2.5)
            if not self.wa_open_chat(page, group):
                raise ValueError('ما لقيت قروب «' + group + '» في واتساب ويب.')
        expected = str(self.params.get('expected_group_jid') or '')
        if expected:
            # Match stable WhatsApp group identity in the actual open chat, not a title or preview.
            header = page.locator('#main header').first.inner_text(timeout=5000).split('\n')[0].strip()
            seen = {m.group(1) for item in page.evaluate(self.WA_READ_JS) or []
                    if (m := re.fullmatch(r'(?:true|false)_(\d+(?:-\d+)?@g\.us)_[^_]+(?:_.*)?', str(item.get('id') or '')))}
            if header != group or seen != {expected}:
                raise ValueError('لم يتم التحقق من هوية قروب السكرتارية على واتساب؛ لم تُرسل رسالة.')
        anchor = str(self.params.get('expected_group_anchor') or '')
        anchor_view = set()
        if anchor:
            proof, anchor_view = self.wa_find_history_anchor(page, group, anchor)
            if not proof or not anchor_view:
                raise ValueError('رسالة ربط السكرتارية غير موجودة في القروب المفتوح؛ لم تُرسل رسالة.')
        secretary = bool(expected or anchor) and self.params.get('purpose') == 'secretary_group'
        if secretary:
            # Do not send, overwrite, or erase an operator's existing WhatsApp draft.
            composer = page.locator('#main footer div[contenteditable="true"]').last
            draft = self.wa_draft_text(composer.inner_text(timeout=5000), composer.evaluate(self.WA_PLACEHOLDER_JS))
            if draft or composer.locator('img,video,audio,[data-icon="document"]').count():
                raise ValueError('مسودة موجودة في قروب السكرتارية؛ لم تُرسل أو تُحذف. أفرغ خانة الكتابة أولًا.'
                                 + (f' (النص الموجود: «{draft[:40]}»)' if draft else ''))
        if doc:  # owner, 16 Dec 2026: أمجد sends the statement as a PDF only — no text
            self.wa_send_file(page, doc, str(self.params.get('file_name') or 'statement.pdf'))
            self.step('📎 أرسلت ملف الكشف PDF في القروب')
            return True
        if audio:  # أمجد's voice answer (owner, 15 Dec 2026: «الصوتي بالصوتي»)
            self.wa_send_audio(page, audio)
            self.step('🎙️ أرسلت رد أمجد الصوتي في القروب')
            return True
        box = page.locator('#main footer div[contenteditable="true"]').last
        self.wa_focus_composer(page, box)
        lines = self.wa_plain_lines(text)
        for i, line in enumerate(lines):
            if line:
                page.keyboard.insert_text(line)
            if i < len(lines) - 1:
                page.keyboard.press('Shift+Enter')
        self.wait(page, 0.8)
        if secretary:
            if self.wa_normalize(box.inner_text(timeout=5000)) not in self.wa_expected(lines):
                # Our own unsent text must not stay behind: it blocked every later post as «مسودة موجودة» (25 Dec 2026).
                self.wa_clear_own_draft(page, box)
                raise ValueError('نص خانة الكتابة لا يطابق رسالة السكرتارية؛ لم أضغط إرسال، ومسحت النص الذي كتبته.')
            header = page.locator('#main header').first.inner_text(timeout=5000).split('\n')[0].strip()
            if header != group or (anchor and not (anchor_view & self.wa_view_keys(page.evaluate(self.WA_ROWS_JS) or []))):
                raise ValueError('تغير القروب قبل الإرسال؛ لم أضغط إرسال.')
        before = {r['id'] for r in page.evaluate(self.WA_ROWS_JS) or []}
        page.keyboard.press('Enter')
        expanded = set()
        for _ in range(6):
            self.wait(page, 2)
            rows = page.evaluate(self.WA_ROWS_JS) or []
            if self.wa_posted(lines, before, rows):
                break
            # The visible prefix is only a hint for finding Read more, not
            # proof of delivery. Expand only a new outgoing text candidate.
            for mid in self.wa_collapsed_candidates(lines, before, rows):
                if mid not in expanded:
                    expanded.add(mid)
                    page.evaluate(self.WA_ROWS_JS, [mid])
        else:
            # An expansion in the last poll may already have exposed the body.
            final_rows = page.evaluate(self.WA_ROWS_JS) or []
            if not self.wa_posted(lines, before, final_rows):
                if secretary:
                    candidates = self.wa_new_outgoing(before, final_rows)
                    expected = self.wa_expected(lines)
                    exact = sum(self.wa_normalize(r.get('text')) in expected for r in final_rows
                                if r.get('id') not in before)
                    self.step('WA_CONFIRM_DIAG new_rows=%d outgoing=%d exact_text=%d collapsed=%d' % (
                        sum(r.get('id') not in before for r in final_rows), len(candidates), exact,
                        sum(bool(r.get('collapsed')) for r in candidates)), False)
                raise ValueError('كتبت الرسالة لكن تعذّر تأكيد ظهورها في القروب؛ تحقّق قبل إعادة الإرسال.')
        if secretary and anchor:
            # Owner 25 Dec 2026: the confirmed post itself becomes the next proof (found only after the previous proof
            # was found in this same open chat), so the proof never drifts out of reach.
            mine = [r for r in self.wa_new_own(before, page.evaluate(self.WA_ROWS_JS) or [])
                    if not r.get('collapsed') and self.wa_normalize(r.get('text')) in self.wa_expected(lines)]
            if len(mine) == 1:
                body = ' '.join(str(mine[0].get('text') or '').split())
                self.result_data = {'reanchor': 'anchor:' + hashlib.sha256(str(mine[0]['id']).encode()).hexdigest()
                                    + ':' + hashlib.sha256(body.encode()).hexdigest(), 'previous': anchor}
        self.step('✍️ كتبت رسالة المكتب في القروب')
        return True

    WA_ROWS_JS = r"""(requestedIds) => {
      // Playwright may pass null, not undefined, for a missing Python arg.
      // Only an explicit array of nonempty string ids can request a click.
      const expandIds = new Set(Array.isArray(requestedIds)
        ? requestedIds.filter(id => typeof id === 'string' && id.trim()) : []);
      const main = document.querySelector('#main');
      if (!main) return [];
        const excluded = 'header, footer, [contenteditable="true"], .quoted-message, [data-testid*="quoted"], [data-testid*="reply-context"], ' +
                       '[data-testid*="reply-preview"], [data-testid="reply-message"], [data-testid="msg-time"], ' +
                       '[data-testid="msg-meta"], [data-testid*="reaction"], [data-testid*="link-preview"]';
      const visible = el => !el.hidden && getComputedStyle(el).display !== 'none' &&
        getComputedStyle(el).visibility !== 'hidden' && el.getClientRects().length > 0;
      const rows = [...main.querySelectorAll('[data-id]')].filter(r =>
        !r.closest(excluded) && !r.parentElement.closest('#main [data-id]'));
      const describe = row => {
        const id = row.getAttribute('data-id');
        const owned = el => el.closest('[data-id]') === row && !el.closest(excluded);
        const has = cls => {
          for (let el = row; el && el !== main; el = el.parentElement)
            if (el.classList.contains(cls)) return true;
          return [...row.querySelectorAll('.' + cls)].some(owned);
        };
        // Direction must be positive evidence, not the absence of message-in.
        // A contradictory WhatsApp data-id prefix is also a reason to reject.
        // 22 Dec 2026: newer WhatsApp Web dropped the message-out class, so every secretary post was reported
        // unconfirmed (WA_CONFIRM_DIAG outgoing=0 exact_text=1). The data-id's own fromMe flag (true_) is
        // positive evidence too, the same one WA_OUT_IDS_JS already accepts.
        // 25 Dec 2026: posts were sent (✓✓ in the group) but still unconfirmed (outgoing=0): the delivery ticks are
        // drawn only on the sender's own bubbles, so they are positive evidence too.
        const ticks = [...row.querySelectorAll('[data-icon^="msg-check"], [data-icon^="msg-dblcheck"], [data-icon="msg-time"], ' +
                                              '[data-icon^="status-check"], [data-icon^="status-dblcheck"], [data-icon="status-time"]')]
          .some(owned);
        const outgoing = !!id.trim() && (has('message-out') || id.startsWith('true_') || ticks) && !has('message-in') &&
          !id.startsWith('false_');
        const moreMarker = '[data-testid="read-more"], [data-testid="read-more-button"], .read-more';
        const more = [...row.querySelectorAll('button, [role="button"], ' + moreMarker)]
          .filter(el => owned(el) && !el.closest('a[href]') && (el.matches(moreMarker) ||
            /^(read more|قراءة المزيد|اقرأ المزيد|إقرأ المزيد|عرض المزيد|المزيد)$/i.test(
              (el.innerText || el.getAttribute('aria-label') || '').replace(/[\u200e\u200f\u061c]/g, '').trim())));
        const emojiOf = el => {
          const value = el.getAttribute('data-plain-text') || el.getAttribute('alt') || '';
          // A generic image's descriptive alt (e.g. "invoice") isn't message text.
          return /[\p{Extended_Pictographic}\p{Regional_Indicator}\u20e3]/u.test(value) ? value : '';
        };
        let bodies = [...row.querySelectorAll('.selectable-text, [data-testid="msg-text"]')].filter(owned);
        // Emoji-only bubbles may use an image directly in the message's
        // copyable body. Do not fall back to row.innerText (sender/time/quote).
        if (!bodies.length) bodies = [...row.querySelectorAll('[data-pre-plain-text]')].filter(el =>
          owned(el) && [...el.querySelectorAll('img')].some(img => owned(img) && emojiOf(img)));
        // Some large emoji bubbles have no selectable/copyable wrapper.
        // Only explicitly marked emoji images qualify; not arbitrary image alt text.
        const jumbo = !bodies.length;
        if (jumbo) bodies = [...row.querySelectorAll('img.emoji, img[data-emoji]')]
          .filter(el => owned(el) && !el.closest('button, [role="button"]'));
        bodies = bodies.filter(el => !bodies.some(other => other !== el && other.contains(el)));
        let complete = true;
        const read = node => {
          if (node.nodeType === Node.TEXT_NODE) return node.nodeValue;
          if (node.nodeType !== Node.ELEMENT_NODE || !owned(node) || more.some(el => el.contains(node))) return '';
          if (node.hidden || getComputedStyle(node).display === 'none' || getComputedStyle(node).visibility === 'hidden') return '';
          if (node.tagName === 'IMG') {
            const emoji = emojiOf(node);
            if (!emoji) complete = false; // an unlabelled image is not a match
            return emoji || '';
          }
          if (node.tagName === 'BR') return '\n';
          const text = [...node.childNodes].map(read).join('');
          return ['DIV', 'P'].includes(node.tagName) ? '\n' + text + '\n' : text;
        };
        const text = bodies.map(read).join(jumbo ? '' : '\n').trim();
        const incoming = has('message-in') || id.startsWith('false_');
        return {id, outgoing, incoming, text: complete ? text : '', collapsed: more.length > 0, more};
      };
      const described = rows.map(describe);
      if (expandIds.size) {
        for (const id of expandIds) {
          const matches = described.filter(r => r.id === id);
          if (matches.length === 1 && matches[0].outgoing && matches[0].more.length === 1 &&
              visible(matches[0].more[0]))
            matches[0].more[0].click();
        }
        // Callers must obtain a fresh snapshot after expansion.
        return [];
      }
      return described.map(({more, ...row}) => row);
    }"""

    @staticmethod
    def wa_anchor_matches(anchor, rows):
        match = re.fullmatch(r'anchor:([0-9a-f]{64}):([0-9a-f]{64})', str(anchor))
        if not match:
            return False
        matching = [r for r in rows if r.get('id') and
                    hashlib.sha256(str(r['id']).encode()).hexdigest() == match[1]]
        if len(matching) != 1 or matching[0].get('collapsed'):
            return False
        text = str(matching[0].get('text') or '')
        # 25 Dec 2026: the proof moves to the office's own latest post, hashed in the normalized form.
        return match[2] in (hashlib.sha256(text.strip().encode()).hexdigest(),
                            hashlib.sha256(' '.join(text.split()).encode()).hexdigest())

    WA_HISTORY_SCROLL_JS = r"""(direction) => {
      const main = document.querySelector('#main');
      if (!main) return false;
      const row = [...main.querySelectorAll('[data-id]')].find(r => !r.closest('header,footer'));
      if (!row) return false;
      // Scroll the actual message-list ancestor, never the sidebar or another chat.
      const candidates = [];
      for (let e = row.parentElement; e && e !== main.parentElement; e = e.parentElement) {
        const style = getComputedStyle(e);
        if (e.scrollHeight > e.clientHeight + 2 && /auto|scroll/.test(style.overflowY)) candidates.push(e);
      }
      const sc = candidates[0];
      if (!sc) return false;
      if (direction === 'bottom') sc.scrollTop = sc.scrollHeight;
      else sc.scrollTop -= Math.max(300, sc.clientHeight * .85);
      return true;
    }"""

    @staticmethod
    def wa_view_keys(rows):
        # Exact ID and content of actual top-level message bubbles, not names or previews.
        return {(str(r['id']), hashlib.sha256(str(r.get('text') or '').strip().encode()).hexdigest())
                for r in rows if r.get('id') and str(r.get('text') or '').strip() and not r.get('collapsed')}

    @staticmethod
    def wa_plain_lines(text):
        """25 Dec 2026: WhatsApp Web turns typed «1. » and «- » line starts into its own numbered/bulleted lists
        («2. 2. …», «• - …»), so the box never matched the message. Write those markers in a form it leaves alone."""
        out = []
        for line in str(text or '').split('\n'):
            line = re.sub(r'^(\s*)(\d{1,3})\.\s', r'\1\2) ', line)
            line = re.sub(r'^(\s*)[-*•]\s', r'\1– ', line)
            out.append(line)
        return out

    def wa_clear_own_draft(self, page, box):
        try:
            box.focus(timeout=3000)
            if box.evaluate('el => el === document.activeElement || el.contains(document.activeElement)'):
                page.keyboard.press('Control+A')
                page.keyboard.press('Delete')
        except Stop:
            raise
        except Exception:
            pass

    def wa_focus_composer(self, page, box):
        """25 Dec 2026: the first secretary post after the proof fix stopped at «Locator.click: Timeout 8000ms» — something
        (the scroll-to-bottom arrow, a banner) covered the message box. Focus it directly, and type only when it really has
        the focus, so the text can never land in another field."""
        try:
            box.click(timeout=8000)
            return
        except Stop:
            raise
        except Exception:
            pass
        # No Escape here: in WhatsApp Web it closes the open chat.
        box.focus(timeout=5000)
        if not box.evaluate('el => el === document.activeElement || el.contains(document.activeElement)'):
            raise ValueError('خانة الكتابة في القروب مغطاة ولم تأخذ التركيز؛ لم تُكتب رسالة.')

    def wa_find_history_anchor(self, page, group, anchor):
        """Locate the pinned proof by scrolling only within the already-open group.

        Restore the newest view and check overlap with the original newest view;
        never trust a different chat based on its name alone.
        """
        def header():
            return page.locator('#main header').first.inner_text(timeout=5000).split('\n')[0].strip()
        if header() != group:
            return None, set()
        rows = page.evaluate(self.WA_ROWS_JS) or []
        initial = self.wa_view_keys(rows)
        def proof_row(visible):
            if not self.wa_anchor_matches(anchor, visible):
                return None
            id_hash = anchor.split(':')[1]
            return next({'id':r['id'], 'text':r['text']} for r in visible
                        if hashlib.sha256(str(r.get('id') or '').encode()).hexdigest() == id_hash)
        found = proof_row(rows)
        if found:
            return found, initial
        if not initial:
            return None, set()
        moved = False
        try:
            # 25 Dec 2026: 14 pages lost the proof after one busy day (every secretary post failed for 2 days).
            for _ in range(60):
                if header() != group:
                    return None, set()
                if not page.evaluate(self.WA_HISTORY_SCROLL_JS, 'older'):
                    break
                moved = True
                self.wait(page, 1.1)
                found = proof_row(page.evaluate(self.WA_ROWS_JS) or [])
                if found:
                    break
        finally:
            if moved and header() == group:
                page.evaluate(self.WA_HISTORY_SCROLL_JS, 'bottom')
                self.wait(page, 1.0)
        if not found or header() != group:
            return None, set()
        # The current chat must still display at least one exact original recent message.
        latest = self.wa_view_keys(page.evaluate(self.WA_ROWS_JS) or [])
        return (found, latest) if initial & latest else (None, set())

    def wa_secretary_rows(self, page, name, messages):
        # Only the target group; use actual text of top-level bubbles, not quoted previews.
        if ' '.join(name.translate(str.maketrans('أإآة', 'اااه')).split()) != 'سكرتاريه افاق طويق':
            return messages, False
        header = page.locator('#main header').first.inner_text(timeout=5000).split('\n')[0].strip()
        if header != name:
            return [], False
        strict_rows = page.evaluate(self.WA_ROWS_JS) or []
        by_id = {}
        duplicates = set()
        for row in strict_rows:
            mid = row.get('id')
            if mid in by_id:
                duplicates.add(mid)
            elif mid and not row.get('collapsed'):
                by_id[mid] = row
        picked = []
        for m in messages:
            mid = m.get('id')
            if mid in by_id and mid not in duplicates:
                picked.append({**m, 'text': by_id[mid]['text']})
        return picked, True

    WA_SEARCH = '#side div[contenteditable="true"], #side input[type="text"], #side input[role="textbox"]'
    # The focused element must be the chat-list search box itself, never inside the open chat (#main) or its footer.
    WA_SEARCH_FOCUS_JS = """e => { const a = document.activeElement;
        return !!a && (a === e || e.contains(a)) && !a.closest('#main') && !a.closest('footer'); }"""

    def wa_type_search(self, page, text):
        """22 Dec 2026: the group name was being typed into the open chat's message box (secretariat group) whenever the
        search box did not take the focus. Type only after proving the focus is in the chat-list search box."""
        box = page.locator(self.WA_SEARCH).first
        box.click(timeout=8000)
        if not box.evaluate(self.WA_SEARCH_FOCUS_JS):
            page.keyboard.press('Escape')
            raise ValueError('خانة البحث في واتساب ويب ما أخذت التركيز؛ ما كتبت شيئًا حتى لا يُكتب في محادثة مفتوحة.')
        page.keyboard.press('Control+A')
        page.keyboard.insert_text(text)

    # 22 Dec 2026: an empty WhatsApp composer can render its own placeholder inside the editable box; that is not a draft.
    WA_PLACEHOLDER_JS = """e => [e.getAttribute('aria-placeholder'), e.getAttribute('data-placeholder'), e.getAttribute('aria-label'),
        e.getAttribute('title'), ...[...e.querySelectorAll('[data-placeholder],[aria-placeholder]')].map(x => x.getAttribute('data-placeholder') || x.getAttribute('aria-placeholder')),
        ...[...(e.parentElement ? e.parentElement.children : [])].filter(x => x !== e && !x.isContentEditable).map(x => x.innerText)].filter(Boolean)"""
    WA_PLACEHOLDERS = ('اكتب رسالة', 'اكتب رسالة…', 'كتابة رسالة', 'type a message', 'type a message…', 'message')

    @classmethod
    def wa_draft_text(cls, text, placeholders=()):
        """The operator's real draft in the composer, or '' when it is empty or shows only a placeholder."""
        value = cls.wa_normalize(text)
        if not value:
            return ''
        folded = value.casefold()
        known = {cls.wa_normalize(p).casefold() for p in (placeholders or ()) if cls.wa_normalize(p)}
        if folded in known or folded in cls.WA_PLACEHOLDERS:
            return ''
        return value

    @staticmethod
    def wa_normalize(text):
        # Keep punctuation, numbers, emoji (including skin tones and ZWJ).
        # Ignore layout whitespace, bidi controls and emoji presentation selectors.
        text = unicodedata.normalize('NFC', str(text or ''))
        text = re.sub(r'[\u061c\u200b\u200e\u200f\u202a-\u202e\u2066-\u2069\ufeff\ufe0e\ufe0f]', '', text)
        return ' '.join(text.split())

    @classmethod
    def wa_expected(cls, lines):
        raw = '\n'.join(lines)
        # WhatsApp renders paired formatting marks instead of displaying them.
        # Never strip all non-alphanumerics: e.g. 👍 != 👎 and 1.5 != 15.
        rendered = raw
        for mark in ('```', '*', '_', '~', '`'):
            delim = re.escape(mark)
            rendered = re.sub(r'(?<!\w)' + delim + r'(?!\s)(.+?)(?<!\s)' + delim + r'(?!\w)',
                              lambda m: m[1] if m[1].strip('*_~` ') else m[0], rendered,
                              flags=re.S if mark == '```' else 0)
        return {cls.wa_normalize(raw), cls.wa_normalize(rendered)} - {''}

    @staticmethod
    def wa_new_outgoing(before, rows):
        # Missing, repeated or previously seen ids cannot prove a new send.
        counts = {}
        for row in rows:
            mid = row.get('id')
            if isinstance(mid, str) and mid.strip():
                counts[mid] = counts.get(mid, 0) + 1
        return [r for r in rows if isinstance(r.get('id'), str) and counts.get(r['id']) == 1
                and r['id'] not in before and r.get('outgoing') is True]

    @staticmethod
    def wa_new_own(before, rows):
        """25 Dec 2026: WhatsApp Web no longer marks own bubbles (no message-out, no true_ id, ticks not found) —
        posts reached the group but stayed «unconfirmed». A new bubble that is not marked incoming counts as ours."""
        counts = {}
        for row in rows:
            mid = row.get('id')
            if isinstance(mid, str) and mid.strip():
                counts[mid] = counts.get(mid, 0) + 1
        return [r for r in rows if isinstance(r.get('id'), str) and counts.get(r['id']) == 1 and r['id'] not in before
                and (r.get('outgoing') is True or r.get('incoming') is False)]

    @classmethod
    def wa_posted(cls, lines, before, rows):
        """A new own bubble with the matching body (or, for a long message WhatsApp shortens, its first 60+ characters)."""
        expected = cls.wa_expected(lines)
        for r in cls.wa_new_own(before, rows):
            body = cls.wa_normalize(r.get('text'))
            if not r.get('collapsed') and body in expected:
                return True
            head = body.rstrip('…').removesuffix('...').rstrip()
            if len(head) >= 60 and any(e.startswith(head) for e in expected):
                return True
        return False

    @classmethod
    def wa_collapsed_candidates(cls, lines, before, rows):
        expected = cls.wa_expected(lines)
        candidates = []
        for row in cls.wa_new_outgoing(before, rows):
            if not row.get('collapsed'):
                continue
            prefix = cls.wa_normalize(row.get('text')).rstrip('…').removesuffix('...').rstrip()
            if prefix and any(text.startswith(prefix) for text in expected):
                candidates.append(row['id'])
        return candidates

    WA_READ_JS = """() => {
      const out = [];
      for (const row of document.querySelectorAll('#main [data-id]')) {
        // A file or picture without a caption has no «[time, date] sender:» line — keep it with an empty meta.
        const meta = row.querySelector('[data-pre-plain-text]');
        let text = Array.from(row.querySelectorAll('span.selectable-text')).map(s => s.innerText).join('\\n').trim();
        // 14 Dec 2026: a declaration arrives as «475005.pdf» with no caption — the file name is the message.
        const FILE = /[^\\n\\/]{1,120}\\.(pdf|xlsx?|docx?|jpe?g|png)\\b/i;
        const files = new Set();
        for (const el of row.querySelectorAll('[title]')) { const m = (el.getAttribute('title') || '').match(FILE); if (m) files.add(m[0].trim()); }
        for (const line of (row.innerText || '').split('\\n')) { const m = line.match(FILE); if (m) files.add(m[0].trim()); }
        if (files.size) text = (text ? text + '\\n' : '') + Array.from(files).filter(f => !text.includes(f)).join('\\n');
        text = text.trim();
        const media = (files.size || row.querySelector('img[src^="blob:"], [data-icon="audio-play"], [data-icon^="document"]')) ? 1 : 0;
        const isVoice = row.querySelector('[data-icon*="audio"], [data-icon*="ptt"], [role="slider"], [aria-label*="صوت"], [aria-label*="Voice"], [aria-label*="voice"], audio');
        if (!text && !media && !isVoice) continue;
        if (!meta && !media && !isVoice) continue;
        // 15 Dec 2026: voice notes were not seen at all (no caption, no «[time] sender:» line) — any player sign counts.
        const voice = row.querySelector('[data-icon*="audio"], [data-icon*="ptt"], [role="slider"], [aria-label*="صوت"], [aria-label*="Voice"], [aria-label*="voice"], audio') ? 1 : 0;
        const mine = (row.closest('.message-out') || row.querySelector('.message-out')) ? 1 : 0;
        out.push({id: row.getAttribute('data-id'), meta: meta ? meta.getAttribute('data-pre-plain-text') : '', text, media: (media || voice) ? 1 : 0, voice, mine});
      }
      return out;
    }"""

    def wa_open_chat(self, page, group):
        """Open the chat whose NAME holds «group» and return that name. Owner, 14 Dec 2026: the last-message preview
        («📒 أمجد — كشف حسابات الشدريسي…» in the owner's chat) also carries a title, so a preview match opened the wrong
        chat. Previews are skipped, and the open chat's header must show the group's name."""
        spans = page.locator('#pane-side span[title*="' + group + '"]')
        for i in range(min(spans.count(), 8)):
            span = spans.nth(i)
            try:  # 30 Dec 2026: the chat list re-rendered between count and read; 30 s timeout failed the whole post
                name = (span.get_attribute('title', timeout=3000) or '').strip()
            except Stop:
                raise
            except Exception:
                continue
            if not name or len(name) > 80 or '—' in name or '\n' in name:
                continue
            try:  # 14 Dec 2026: a row out of view timed out the click and failed the whole read
                span.scroll_into_view_if_needed(timeout=4000)
                span.click(timeout=8000)
            except Exception:
                continue
            self.wait(page, 3)
            header = page.locator('#main header').first
            shown = header.inner_text(timeout=5000) if header.count() else ''
            if group in shown.split('\n')[0] or name in shown:
                return name
        return ''

    def login_wait(self):
        """15 Dec 2026: automatic FASAH rounds waited 10 minutes for a sign-in nobody was doing, and أمجد's WhatsApp
        replies queued behind them. A task you asked for waits 10 minutes; an automatic one waits one minute."""
        return 60 if (self.params.get('auto') or self.params.get('track')) else 10 * 60

    WA_UNREAD_JS = """() => {
      // Owner, 29 Dec 2026: «أي شي يرد لواتساب الوكيل المكتب يتعامل معاه كعمل» — the team reads the chats on the phone, so
      // the unread badge is gone before the office looks. Every group row is returned with its last-activity line; the
      // runner reads the groups whose line changed since its last look (and any still showing a badge).
      const rows = [...document.querySelectorAll('#pane-side [role="listitem"], #pane-side [role="row"]')];
      const out = [];
      for (const r of rows) {
        const badge = [...r.querySelectorAll('[aria-label]')].some(e => /غير مقروءة|unread/i.test(e.getAttribute('aria-label') || ''));
        const t = r.querySelector('span[title]');
        const name = t ? t.getAttribute('title') : '';
        // a group preview names the sender before the text («أحمد: ...»); a one-to-one chat is the agent's own job
        const prev = [...r.querySelectorAll('span[title]')].slice(1).map(e => e.getAttribute('title') || '').join(' ');
        const group = r.querySelector('[data-icon*="default-group"], [data-icon*="group"]') || /^[^:]{1,40}:\\s/.test(prev) || /^[^:]{1,40}:\\s/.test(r.innerText.split('\\n').slice(1).join(' '));
        if (name && group) out.push({name: name, unread: badge, sig: (r.innerText || '').replace(/\\s+/g, ' ').slice(0, 300)});
      }
      return out.slice(0, 40);
    }"""

    def wa_active_groups(self, rows):
        """Groups with new activity since the last look: a badge, or a changed last-message line (time/preview).
        The first look on a computer only records the lines (no flood of old chats); at most 6 groups per round."""
        state_path = self.dir.parent / 'wa_seen.json'
        try:
            seen = json.loads(state_path.read_text(encoding='utf-8'))
        except Exception:
            seen = None
        first = not isinstance(seen, dict)
        seen = {} if first else seen
        picked = []
        for row in rows:
            if isinstance(row, str):
                row = {'name': row, 'unread': True, 'sig': ''}
            name = str(row.get('name') or '')[:60]
            if not name.strip():
                continue
            sig = str(row.get('sig') or '')
            changed = (not first) and seen.get(name) != sig
            if (row.get('unread') or changed) and len(picked) < 6:
                picked.append(name)
                seen[name] = sig
            elif first or name not in seen or not changed:
                seen[name] = sig
        try:
            state_path.write_text(json.dumps(seen, ensure_ascii=False), encoding='utf-8')
        except Exception:
            pass
        return picked

    def do_wa_group_read(self):
        """Read the latest messages of named WhatsApp groups from WhatsApp Web, read-only (owner, 13 Dec 2026: أمجد
        «لازم يقرا القروبات عشان يقدر يجمع المعلومات»). Nothing is typed in a group; only the group is opened."""
        groups = [str(g)[:60] for g in (self.params.get('groups') or []) if str(g).strip()][:6]
        if not groups and not self.params.get('unread'):
            raise ValueError('لا توجد قروبات للقراءة.')
        page = next((p for p in self.context.pages if 'web.whatsapp.com' in (p.url or '')), None)
        if page is None:
            page = self.open('https://web.whatsapp.com/')
        else:
            page.bring_to_front()
        for _ in range(40):
            self.poll()
            if page.locator('#pane-side').count():
                break
            self.wait(page, 1.5)
        else:
            raise ValueError('واتساب ويب غير مسجّل الدخول على جهاز العمل: امسح رمز QR من جوال رقم الوكيل في نافذة كروم الخاصة بالبرنامج.')
        result = []
        import re as _re
        if self.params.get('unread'):  # owner 15 Dec 2026: all the work is on WhatsApp — follow every group with new messages
            groups = self.wa_active_groups(page.evaluate(self.WA_UNREAD_JS) or [])
            if not groups:
                path = self.dir / 'wa_groups.txt'
                path.write_text('[]', encoding='utf-8')
                return self.upload(path)
        for group in groups:
            # «مدي التطوير» typed for «مدى التطوير»: try the common Arabic spelling variants of the name too.
            variants = list(dict.fromkeys([group, _re.sub(r'ي(?=\s|$)', 'ى', group), group.replace('ى', 'ي'),
                                           _re.sub(r'ه(?=\s|$)', 'ة', group), group.replace('ة', 'ه')]))
            name = ''
            for v in variants:
                name = self.wa_open_chat(page, v)
                if name:
                    break
            if not name:
                try:
                    for v in variants:  # 15 Dec 2026: «مدى» typed, the group is «مدي» — search each spelling
                        self.wa_type_search(page, v)
                        self.wait(page, 2.5)
                        name = next((n for n in (self.wa_open_chat(page, w) for w in variants) if n), '')
                        if name:
                            break
                except Exception:  # one group that can't be found never stops the others
                    name = ''
            if not name:
                self.step('ما لقيت قروب «' + group + '» في واتساب ويب', False)
                continue
            msgs = page.evaluate(self.WA_READ_JS) or []
            msgs, verified_secretariat = self.wa_secretary_rows(page, name, msgs)
            history_anchor = str(self.params.get('expected_group_anchor') or '')
            proof = None
            if verified_secretariat and history_anchor:
                proof, current_view = self.wa_find_history_anchor(page, name, history_anchor)
                if proof and current_view:
                    # Re-read the current bottom after searching; include only the original proof
                    # from history, not old conversation contents or other historical commands.
                    msgs, verified_secretariat = self.wa_secretary_rows(page, name, page.evaluate(self.WA_READ_JS) or [])
                    if not verified_secretariat or not (current_view & self.wa_view_keys(page.evaluate(self.WA_ROWS_JS) or [])):
                        proof = None
                        msgs, verified_secretariat = [], False
            # Owner, 14 Dec 2026: transfer receipts arrive as pictures — a picture of each recent image message goes
            # with the read so the server can read the receipt (amount, recipient, date).
            import base64
            for m in [m for m in msgs[-60:] if m.get('media')][-6:]:
                try:
                    row = page.locator('#main [data-id="' + str(m['id']).replace('"', '') + '"]').first
                    if row.count() and row.locator('img[src^="blob:"]').count():
                        row.scroll_into_view_if_needed(timeout=4000)
                        m['shot'] = base64.b64encode(row.screenshot(type='jpeg', quality=70, timeout=8000)).decode()
                except Exception:
                    pass
            if self.params.get('collect'):
                self.wa_collect_files(page, name, msgs[-40:])
            elif self.params.get('docs'):  # wa_follow: only the new messages' documents (owner, 16 Dec 2026)
                self.wa_collect_files(page, name, msgs[-8:], limit=4)
            if any(v in name for v in (self.params.get('voice_groups') or [])):
                self.wa_fetch_voices(page, name, msgs[-5:])
            picked = msgs[-60:]
            if proof and not any(m.get('id') == proof['id'] for m in picked):
                picked = [proof] + picked[-59:]
            result.append({'group': name, 'messages': picked, 'secretary_verified_rows': verified_secretariat})
            try:  # clear a search typed for this group, so the next group is looked up in the full chat list
                box = page.locator(self.WA_SEARCH).first
                if box.count() and (box.inner_text(timeout=2000) if box.get_attribute('contenteditable') else box.input_value(timeout=2000)).strip():
                    box.click(timeout=3000)
                    if box.evaluate(self.WA_SEARCH_FOCUS_JS):  # never select-all/erase in a chat's message box
                        page.keyboard.press('Control+A')
                        page.keyboard.press('Backspace')
                    self.wait(page, 1)
            except Exception:
                pass
            self.step('📖 قرأت ' + str(len(msgs[-60:])) + ' رسالة من قروب «' + name + '»')
        if not result:
            raise ValueError('ما لقيت أي قروب من القروبات المطلوبة في واتساب ويب.')
        path = self.dir / 'wa_groups.txt'
        path.write_text(json.dumps(result, ensure_ascii=False), encoding='utf-8')
        return self.upload(path)

    BLOB_JS = """async (id) => {
        const row = document.querySelector('#main [data-id="' + id + '"]');
        const img = row && Array.from(row.querySelectorAll('img[src^="blob:"]')).sort((a, b) => (b.naturalWidth || 0) - (a.naturalWidth || 0))[0];
        if (!img) return null;
        const blob = await (await fetch(img.src)).blob();
        const buf = new Uint8Array(await blob.arrayBuffer());
        let bin = ''; for (let i = 0; i < buf.length; i += 0x8000) bin += String.fromCharCode.apply(null, buf.subarray(i, i + 0x8000));
        return {type: blob.type, b64: btoa(bin)};
    }"""

    BLOB_PAGE_JS = """async () => {
        const blob = await (await fetch(location.href)).blob();
        const buf = new Uint8Array(await blob.arrayBuffer());
        let bin = ''; for (let i = 0; i < buf.length; i += 0x8000) bin += String.fromCharCode.apply(null, buf.subarray(i, i + 0x8000));
        return btoa(bin);
    }"""

    def wa_fetch_document(self, page, row, fname):
        """The bytes of one document message. 15 Dec 2026: WhatsApp Web opens a PDF in a NEW TAB (blob:) instead of
        downloading it, so a download wait timed out on every file. Now: fetch the file into WhatsApp (arrow), open it,
        and take it from a real download, from the new tab's blob, or from the preview's own download button."""
        import base64
        downloads = []

        def on_download(d):
            # A plain function: Playwright tags handlers with an attribute, which a builtin like list.append cannot
            # take (30 Dec 2026: every Mawaqid group file failed with "'builtin_function_or_method' object has no
            # attribute '_pw_impl_instance_'").
            downloads.append(d)
        page.on('download', on_download)
        before = set(self.context.pages)
        try:
            arrow = row.locator('[data-icon="audio-download"], [data-icon="media-download"], [data-icon="download"]').first
            if arrow.count():
                arrow.click(timeout=6000)
                self.wait(page, 4)
            if not downloads:
                target = row.get_by_text(fname, exact=False).first
                if not target.count():
                    target = row.locator('[data-icon^="document"], [title$=".pdf"], [title$=".xlsx"]').first
                target.click(timeout=6000)
            for i in range(40):
                if downloads:
                    tmp = self.dir / ('dl-' + str(len(list(self.dir.iterdir()))))
                    downloads[0].save_as(tmp)
                    return tmp.read_bytes()
                new = [x for x in self.context.pages if x not in before]
                if new:
                    tab = new[0]
                    try:
                        tab.wait_for_load_state('domcontentloaded', timeout=15000)
                        if str(tab.url).startswith('blob:'):
                            return base64.b64decode(tab.evaluate(self.BLOB_PAGE_JS))
                    finally:
                        tab.close()
                        page.bring_to_front()
                    return None
                if i == 6:  # an in-page preview: press its download button
                    btn = page.locator('[role="dialog"] [data-icon="download"], div[data-animate-modal-body] [data-icon="download"], '
                                       'span[data-icon="download"]').last
                    if btn.count():
                        try:
                            btn.click(timeout=4000)
                        except Exception:
                            pass
                page.wait_for_timeout(500)
            return None
        finally:
            try:
                page.remove_listener('download', on_download)
            except Exception:
                pass
            try:
                page.keyboard.press('Escape')
            except Exception:
                pass

    # There is deliberately no global play()/createObjectURL() hook. A capture
    # owns exactly one audio element and one message row for its entire lifetime.
    BLOB_HOOK_JS = """({id, token}) => {
        const sessions = window.__afaqVoiceCaptures ||= new Map();
        const rows = () => Array.from(document.querySelectorAll('#main [data-id]'));
        const matches = rows().filter(r => r.getAttribute('data-id') === id);
        if (matches.length !== 1 || sessions.has(token)) return 'unbound';
        const row = matches[0];
        const owner = el => el.closest('[data-id]');
        const controls = r => Array.from(r.querySelectorAll('[aria-controls]'))
            .filter(el => owner(el) === r);
        const refers = (el, key) => (el.getAttribute('aria-controls') || '').split(/\\s+/).includes(key);
        // A detached audio is usable only with a unique, explicit aria-controls
        // link from this row. A shared or unmarked player is NOT evidence.
        const resolve = () => {
            const current = rows().filter(r => r.getAttribute('data-id') === id);
            if (!row.isConnected || current.length !== 1 || current[0] !== row) return null;
            const candidates = new Set(Array.from(row.querySelectorAll('audio')).filter(a => owner(a) === row));
            for (const control of controls(row)) {
                for (const key of (control.getAttribute('aria-controls') || '').split(/\\s+/).filter(Boolean)) {
                    const els = document.querySelectorAll('#' + CSS.escape(key));
                    if (els.length === 1 && els[0] instanceof HTMLAudioElement &&
                        (!owner(els[0]) || owner(els[0]) === row)) candidates.add(els[0]);
                }
            }
            if (candidates.size !== 1) return null;
            const audio = [...candidates][0];
            if (audio.id && rows().some(r => r !== row && controls(r).some(c => refers(c, audio.id)))) return null;
            return audio;
        };
        const audio = resolve();
        if (!audio || [...sessions.values()].some(s => s.audio === audio)) return 'unbound';
        const valid = () => resolve() === audio;
        // currentSrc can lag behind resource selection, including after src
        // is removed or a child <source> is replaced. Require a declaration
        // on this exact element; never treat an orphaned currentSrc as proof.
        const declarations = () => {
            if (audio.srcObject) return [];
            if (audio.getAttribute('src') !== null)
                return audio.getAttribute('src') ? [audio.src] : [];
            return Array.from(audio.querySelectorAll('source'))
                .filter(el => el.parentElement === audio && el.getAttribute('src'))
                .map(el => el.src);
        };
        const source = () => {
            const declared = declarations();
            const selected = audio.currentSrc || '';
            if (selected) return declared.includes(selected) ? selected : '';
            // With child <source> elements the browser must select one first.
            return audio.getAttribute('src') && declared.length === 1 ? declared[0] : '';
        };
        const initial = declarations();
        const session = {id, audio, valid, source, declarations, initial, started: false,
            pinned: source() || (initial.length === 1 ? initial[0] : ''), captured: '',
            abort: new AbortController()};
        session.close = () => {
            sessions.delete(token);
            session.abort.abort();
            clearTimeout(session.expiry);
            // Recheck ownership/source at the final commit boundary, not just
            // when fetch resolves. A vanished/expired session cannot commit.
            let restored = true;
            try {
                if (session.captured && (!valid() || source() !== session.captured)) restored = false;
            } catch (e) { restored = false; }
            if (!session.started) return restored;
            const before = session.before;
            const attempt = fn => { try { fn(); } catch (e) { restored = false; } };
            // If reassigned, do not pause/seek somebody else's playback.
            // Always undo the mute applied by this capture.
            try {
                if ((valid() || !audio.isConnected) &&
                    (!session.pinned || declarations().includes(session.pinned))) {
                    attempt(() => { if (before.paused) audio.pause(); });
                    attempt(() => { if (audio.currentTime !== before.time) audio.currentTime = before.time; });
                    attempt(() => { if (audio.volume !== before.volume) audio.volume = before.volume; });
                    attempt(() => { if (audio.playbackRate !== before.rate) audio.playbackRate = before.rate; });
                    if (audio.paused !== before.paused || Math.abs(audio.currentTime - before.time) > 0.05 ||
                        audio.volume !== before.volume || audio.playbackRate !== before.rate) restored = false;
                } else {
                    restored = false;
                }
            } catch (e) {
                restored = false;
            } finally {
                attempt(() => { audio.muted = before.muted; });
                if (audio.muted !== before.muted) restored = false;
            }
            return restored;
        };
        sessions.set(token, session);
        // Watchdog also restores the player if the runner disconnects.
        session.expiry = setTimeout(session.close, 15000);
        // Prefer an already assigned source; do not interrupt an existing
        // playback, even when another message is playing at the same time.
        if (audio.currentSrc || audio.srcObject || initial.length || !audio.paused) return 'ready';
        // PR #492 left a permanent prototype hook in already-open tabs. Its
        // original function is not recoverable; do not invoke it again.
        if (window.__afaqHook2) return 'legacy';
        // Do not start a lazy player while another media element is playing:
        // the site's own click handler might pause that other player.
        if ([...sessions.values()].some(s => s !== session && s.started) ||
            Array.from(document.querySelectorAll('audio,video')).some(a => a !== audio && !a.paused && !a.ended))
            return 'busy';
        const selector = '[data-icon="play"], [data-icon$="-play"], [aria-label="Play" i], ' +
            '[aria-label^="Play " i], [aria-label="تشغيل"], [aria-label^="تشغيل "]';
        const buttons = new Set(Array.from(row.querySelectorAll(selector))
            .filter(el => owner(el) === row)
            .map(el => el.closest('button,[role="button"]') || el)
            .filter(el => owner(el) === row));
        if (buttons.size !== 1 || !valid() || row.querySelectorAll('video').length) return 'unbound';
        const button = [...buttons][0];
        const linked = button.getAttribute('aria-controls');
        if (linked && (!audio.id || linked.trim() !== audio.id)) return 'unbound';
        session.before = {muted: audio.muted, time: audio.currentTime, paused: audio.paused,
            volume: audio.volume, rate: audio.playbackRate};
        session.started = true;
        audio.muted = true;
        // Only the uniquely identified message's play control is clicked.
        // No footer, keyboard, or send action is involved.
        button.click();
        return 'ready';
    }"""
    LAST_BLOB_JS = """async (token) => {
        const session = window.__afaqVoiceCaptures?.get(token);
        if (!session || !session.valid()) return {status: 'unbound'};
        if (session.pinned && !session.declarations().includes(session.pinned)) return {status: 'unbound'};
        const src = session.source();
        if (!src) return {status: 'pending'};
        if ((session.pinned && session.pinned !== src) ||
            (session.initial.length && !session.initial.includes(src))) return {status: 'unbound'};
        session.pinned = src;
        // Local object URLs only: no network request for a remote media URL.
        if (!src.startsWith('blob:')) return {status: 'invalid'};
        const controller = new AbortController();
        const cancel = () => controller.abort();
        session.abort.signal.addEventListener('abort', cancel, {once: true});
        const timer = setTimeout(cancel, 2000);
        try {
            const response = await fetch(src, {signal: controller.signal});
            if (!response.ok) return {status: 'invalid'};
            const blob = await response.blob();
            const mime = blob.type.split(';')[0].trim().toLowerCase();
            // Enforce the existing base64 payload bound BEFORE allocation.
            if (!blob.size || Math.ceil(blob.size / 3) * 4 >= 5600000) return {status: 'invalid'};
            const ogg = ['application/ogg', 'audio/ogg', 'audio/opus'].includes(mime);
            const wav = ['audio/wav', 'audio/wave', 'audio/x-wav', 'audio/vnd.wave'].includes(mime);
            // Supported voice containers only. A Blob's MIME is caller-
            // supplied metadata, so an arbitrary audio/* label is not proof.
            if (!ogg && !wav) return {status: 'invalid'};
            const buf = new Uint8Array(await blob.arrayBuffer());
            const ascii = (i, n) => String.fromCharCode(...buf.subarray(i, i + n));
            const view = new DataView(buf.buffer, buf.byteOffset, buf.byteLength);
            if (ogg) {
                // Check every logical stream's BOS packet, not merely the
                // first page (an audio+video multiplex must be refused).
                const streams = new Set();
                for (let pos = 0; pos < buf.length;) {
                    if (pos + 27 > buf.length || ascii(pos, 4) !== 'OggS' || buf[pos + 4] !== 0)
                        return {status: 'invalid'};
                    const count = buf[pos + 26], offset = pos + 27 + count;
                    if (offset > buf.length) return {status: 'invalid'};
                    let size = 0;
                    for (let i = pos + 27; i < offset; i++) size += buf[i];
                    if (offset + size > buf.length) return {status: 'invalid'};
                    const serial = view.getUint32(pos + 14, true);
                    if (buf[pos + 5] & 2) {
                        const first = count ? buf[pos + 27] : 0;
                        if (streams.has(serial) || (buf[pos + 5] & 1) ||
                            !((first >= 19 && ascii(offset, 8) === 'OpusHead') ||
                              (first >= 30 && buf[offset] === 1 && ascii(offset + 1, 6) === 'vorbis')))
                            return {status: 'invalid'};
                        streams.add(serial);
                    } else if (!streams.has(serial)) return {status: 'invalid'};
                    pos = offset + size;
                }
                if (!streams.size) return {status: 'invalid'};
            } else {
                // Validate RIFF/WAVE structure and nonempty audio data.
                if (buf.length < 12 || ascii(0, 4) !== 'RIFF' || ascii(8, 4) !== 'WAVE' ||
                    view.getUint32(4, true) !== buf.length - 8) return {status: 'invalid'};
                let format = false, samples = false;
                for (let pos = 12; pos < buf.length;) {
                    if (pos + 8 > buf.length) return {status: 'invalid'};
                    const size = view.getUint32(pos + 4, true), end = pos + 8 + size;
                    if (end + (size % 2) > buf.length) return {status: 'invalid'};
                    if (ascii(pos, 4) === 'fmt ' && size >= 16) {
                        const codec = view.getUint16(pos + 8, true);
                        format = (codec === 1 || codec === 3) && view.getUint16(pos + 10, true) > 0 &&
                            view.getUint32(pos + 12, true) > 0 && view.getUint16(pos + 20, true) > 0;
                    } else if (ascii(pos, 4) === 'data' && size > 0) samples = true;
                    pos = end + (size % 2);
                }
                if (!format || !samples) return {status: 'invalid'};
            }
            // A player can be recycled or switch source during fetch.
            if (session.abort.signal.aborted || !session.valid() || session.source() !== src ||
                window.__afaqVoiceCaptures?.get(token) !== session) return {status: 'unbound'};
            let bin = '';
            for (let i = 0; i < buf.length; i += 0x8000)
                bin += String.fromCharCode.apply(null, buf.subarray(i, i + 0x8000));
            session.captured = src;
            return {status: 'ok', id: session.id, audio: btoa(bin)};
        } catch (e) {
            return {status: 'invalid'};
        } finally {
            clearTimeout(timer);
            session.abort.signal.removeEventListener('abort', cancel);
        }
    }"""
    VOICE_CLEANUP_JS = """(token) => {
        const session = window.__afaqVoiceCaptures?.get(token);
        return session ? session.close() : null;
    }"""

    @staticmethod
    def wa_voice_download_valid(data):
        """Validate an Ogg voice container, including every logical stream."""
        if not data or ((len(data) + 2) // 3) * 4 >= 5_600_000:
            return False
        streams, pos = set(), 0
        while pos < len(data):
            if pos + 27 > len(data) or data[pos:pos + 4] != b'OggS' or data[pos + 4] != 0:
                return False
            count = data[pos + 26]
            offset = pos + 27 + count
            if offset > len(data):
                return False
            sizes = data[pos + 27:offset]
            end = offset + sum(sizes)
            if end > len(data):
                return False
            serial = int.from_bytes(data[pos + 14:pos + 18], 'little')
            flags = data[pos + 5]
            if flags & 2:
                first = sizes[0] if sizes else 0
                if serial in streams or flags & 1 or not (
                        (first >= 19 and data[offset:offset + 8] == b'OpusHead') or
                        (first >= 30 and data[offset:offset + 7] == b'\x01vorbis')):
                    return False
                streams.add(serial)
            elif serial not in streams:
                return False
            pos = end
        return bool(streams)

    def wa_download_voice(self, page, mid):
        """Fallback for a shared/detached player: download ONLY via this row's menu.

        An ambiguous row, menu, or download is not proof of ownership. Never
        play a shared audio element, click the footer, or inspect a global blob.
        """
        import tempfile
        if not re.fullmatch(r'false_[^\s"\\]+@g\.us_[^\s"\\]+', mid) or len(mid) > 200:
            return None
        row = page.locator('#main [data-id=' + json.dumps(mid, ensure_ascii=False) + ']')
        if row.count() != 1:
            return None
        opened = False
        try:
            self.poll()
            row.scroll_into_view_if_needed(timeout=4000)
            row.hover(timeout=4000)
            label = re.compile(r'^(?:Context menu|قائمة السياق)$', re.I)
            trigger = row.get_by_role('button', name=label)
            if trigger.count() == 0:
                trigger = row.locator('[data-icon="down-context"]:visible, [data-icon="ic-chevron-down-menu"]:visible')
            if trigger.count() != 1 or not trigger.is_visible() or not trigger.evaluate(
                    "(el, id) => el.closest('[data-id]')?.getAttribute('data-id') === id && "
                    "!el.closest('[data-testid*=\"quoted\"], [data-testid*=\"reply\"]')", mid):
                return None
            download = re.compile(r'^(?:Download|تنزيل)$', re.I)
            item = page.get_by_role('menuitem', name=download).or_(page.get_by_role('button', name=download))
            if item.count() != 0:  # somebody else's menu or a pre-existing download control
                return None
            opened = True
            trigger.click(timeout=4000)
            for _ in range(8):
                self.poll()
                if item.count():
                    break
                self.wait(page, 0.25)
            if (row.count() != 1 or item.count() != 1 or not item.is_visible() or
                    not item.evaluate("el => !el.closest('#main footer, [data-id]')")):
                return None
            # The event belongs to this newly opened row menu. Never take a
            # global player blob; accept a complete bounded voice container.
            with page.expect_download(timeout=7000) as event:
                item.click(timeout=4000)
            self.poll()
            with tempfile.TemporaryDirectory(dir=self.dir) as tmp:
                path = pathlib.Path(tmp) / 'voice.ogg'
                event.value.save_as(path)
                if path.stat().st_size > 4 * 1024 * 1024:
                    return None
                data = path.read_bytes()
            self.poll()
            if self.wa_voice_download_valid(data):
                return base64.b64encode(data).decode('ascii')
            return None
        finally:
            if opened:
                # Escape dismisses the menu; no send or playback action.
                page.keyboard.press('Escape')

    def wa_fetch_voices(self, page, group, msgs, limit=3):
        """Capture only a provably message-owned audio source. Never send a message."""
        import uuid
        got = 0
        for m in [m for m in msgs if m.get('voice') and not m.get('mine') and not str(m.get('id') or '').startswith('true_')][::-1]:
            if got >= limit:
                break
            mid = str(m.get('id') or '')
            if not mid:
                continue
            token = uuid.uuid4().hex
            data, try_download = None, False
            try:
                self.poll()
                mode = page.evaluate(self.BLOB_HOOK_JS, {'id': mid, 'token': token})
                if mode == 'legacy':
                    self.step('حدّث صفحة واتساب ويب لإزالة ملتقط الصوت القديم', False)
                    continue
                if mode != 'ready':
                    self.step('مشغّل الصوت غير متاح (' + str(mode)[:30] + ') من «' + group + '»', False)
                    try_download = mode == 'unbound'
                else:
                    for i in range(16):
                        if i:
                            self.wait(page, 0.5)
                        result = page.evaluate(self.LAST_BLOB_JS, token) or {}
                        self.poll()
                        if result.get('status') == 'ok':
                            if result.get('id') == mid:
                                data = result.get('audio')
                            break
                        if result.get('status') != 'pending':
                            break
            except Stop:
                raise
            except Exception as exc:
                self.step('ما نزلت رسالة صوتية من «' + group + '»: ' + type(exc).__name__, False)
            finally:
                # Runs even after click/fetch failure, timeout, or manager stop.
                try:
                    restored = page.evaluate(self.VOICE_CLEANUP_JS, token)
                    if restored is False or (data is not None and restored is not True):
                        data, try_download = None, False
                        self.step('تعذّرت استعادة حالة مشغّل الصوت بالكامل', False)
                except Exception:
                    data, try_download = None, False
                    self.step('تعذّرت استعادة حالة مشغّل الصوت بالكامل', False)
            if try_download:
                try:
                    data = self.wa_download_voice(page, mid)
                    self.step('تنزيل صوت الرسالة من قائمتها في «' + group + '»', bool(data))
                except Stop:
                    raise
                except Exception as exc:
                    self.step('تعذّر تنزيل الصوت من قائمة الرسالة: ' + type(exc).__name__, False)
            if isinstance(data, str) and 0 < len(data) < 5_600_000:
                m['audio'] = data
                got += 1
            else:
                self.step('ما التقطت صوت الرسالة من «' + group + '»', False)
        if got:
            self.step('🎙️ التقطت ' + str(got) + ' رسالة صوتية من «' + group + '»')

    # Audio confirmation is independent of text matching; keep its legacy snapshot.
    WA_AUDIO_ROWS_JS = """() => Array.from(document.querySelectorAll('#main [data-id]'))
      .map(r => ({id: r.getAttribute('data-id'), text: r.innerText || ''}))"""

    WA_OUT_IDS_JS = """() => [...document.querySelectorAll('#main [data-id]')]
      .filter(r => { const id = r.getAttribute('data-id') || '';
        if (!id.trim() || id.startsWith('false_') || r.closest('footer')) return false;
        return id.startsWith('true_') || r.classList.contains('message-out') || !!r.querySelector('.message-out')
          || !!r.closest('.message-out'); })
      .map(r => r.getAttribute('data-id'))"""

    WA_NEW_FILE_JS = """([before, stem]) => {
      const seen = new Set(before || []);
      return [...document.querySelectorAll('#main [data-id]')].some(r => {
        const id = r.getAttribute('data-id') || '';
        if (!id || seen.has(id) || id.startsWith('false_') || r.closest('footer') || r.closest('.message-in')
            || r.querySelector('.message-in')) return false;
        return (r.innerText || '').includes(stem); }); }"""

    # The send button of the file preview. 23 and 30 Dec 2026: the fixed list of names matched nothing visible and no statement
    # reached the group. Now by meaning: an icon, an svg title or a label that says «send», outside the chat list and messages.
    WA_PREVIEW_SEND_JS = r"""(token) => {
      document.querySelectorAll('[data-afaq-send]').forEach(e => e.removeAttribute('data-afaq-send'));
      const skip = '#pane-side, #side, header, [data-id], [contenteditable="true"]';
      const shown = e => { const r = e.getBoundingClientRect(), s = getComputedStyle(e);
        return r.width > 4 && r.height > 4 && s.visibility !== 'hidden' && s.display !== 'none'; };
      const icon = v => /(^|[-_])send([-_]|$)/i.test(v || '');
      const label = v => /^(إرسال|ارسال|أرسل|send)(?=$|[\s\d(])/i.test((v || '').replace(/[\u200e\u200f]/g, '').trim());
      const hits = [];
      for (const e of document.querySelectorAll('[data-icon], [aria-label], svg title')) {
        if (e.closest(skip)) continue;
        const ok = e.tagName.toLowerCase() === 'title' ? icon(e.textContent)
          : icon(e.getAttribute('data-icon')) || label(e.getAttribute('aria-label'));
        if (!ok) continue;
        const b = e.closest('button, [role="button"]') || (e.tagName.toLowerCase() === 'title' ? e.closest('svg') : e);
        if (!b || !shown(b) || b.disabled || b.getAttribute('aria-disabled') === 'true') continue;
        hits.push({b, footer: !!b.closest('#main footer'), y: b.getBoundingClientRect().bottom});
      }
      hits.sort((p, q) => (p.footer - q.footer) || (q.y - p.y));
      if (!hits.length) return false;
      hits[0].b.setAttribute('data-afaq-send', token);
      return true; }"""

    # The preview shows the file's name outside the chat list and the messages.
    WA_PREVIEW_OPEN_JS = """(stem) => [...document.querySelectorAll('span, div, p')].some(e => !e.children.length
      && (e.textContent || '').includes(stem) && !e.closest('#pane-side, #side, [data-id], [contenteditable="true"]')
      && e.getBoundingClientRect().height > 0)"""

    # Names of the visible controls only (no message, contact or chat text), so a failure says what the page offered.
    WA_CONTROLS_JS = """() => [...new Set([...document.querySelectorAll('[data-icon], svg title')]
      .filter(e => !e.closest('#pane-side, #side, header, [data-id]'))
      .map(e => (e.getAttribute('data-icon') || e.textContent || '').trim()).filter(v => /^[a-z0-9_-]{2,40}$/i.test(v)))].slice(0, 25)"""

    def wa_press_preview_send(self, page, stem):
        """Press the preview's send button, waiting up to 20 s for it; Enter when the preview is open without a known button."""
        import uuid
        token = uuid.uuid4().hex
        for _ in range(20):
            if page.evaluate(self.WA_PREVIEW_SEND_JS, token):
                page.locator('[data-afaq-send="' + token + '"]').first.click(timeout=10000)
                return
            self.wait(page, 1)
        if page.evaluate(self.WA_PREVIEW_OPEN_JS, stem):
            self.step('زر الإرسال غير معروف في معاينة الملف؛ أرسلت بمفتاح Enter. عناصر الصفحة: '
                      + '، '.join(page.evaluate(self.WA_CONTROLS_JS) or [])[:300])
            page.keyboard.press('Enter')
            return
        raise ValueError('ما ظهر زر الإرسال في معاينة الملف؛ ما أُرسل الكشف. عناصر الصفحة: '
                         + '، '.join(page.evaluate(self.WA_CONTROLS_JS) or [])[:300])

    def wa_send_file(self, page, b64, name):
        """Send a document (the statement PDF) in the open chat, with no caption — nothing else is clicked.
        16 Dec 2026: WhatsApp Web no longer keeps a document input in the page; «مستند» in the attach menu opens the
        browser's file chooser, so the PDF is handed to that chooser."""
        import base64
        path = self.dir / (name if name.lower().endswith('.pdf') else name + '.pdf')
        path.write_bytes(base64.b64decode(b64))
        before = set(page.evaluate(self.WA_OUT_IDS_JS) or [])
        sent = False
        try:
            plus = page.locator('#main footer [data-icon="plus"], #main footer [data-icon="plus-rounded"], #main footer '
                                '[data-icon="attach-menu-plus"], #main footer [data-icon="clip"], #main footer [title="إرفاق"], '
                                '#main footer [aria-label="إرفاق"], #main footer [aria-label="Attach"]').first
            plus.click(timeout=8000)
            self.wait(page, 1.2)
            if not self.wa_attach_document(page, str(path)):
                raise ValueError('ما لقيت خانة إرفاق المستند في واتساب ويب')
            self.wait(page, 3)
            self.wa_press_preview_send(page, path.stem)
            sent = True
        finally:
            if not sent:  # an attach menu or preview left open made the next group reads fail
                for _ in range(2):
                    try:
                        page.keyboard.press('Escape')
                        page.wait_for_timeout(400)
                    except Exception:
                        break
                try:  # closing a preview can ask «discard the file?»; left open it covered the page for every later task
                    discard = page.get_by_role('button', name=re.compile(r'^\s*(تجاهل|حذف المحدد|Discard)\s*$', re.I))
                    if discard.count() and discard.first.is_visible():
                        discard.first.click(timeout=3000)
                except Exception:
                    pass
        stem = path.stem
        for _ in range(15):
            self.wait(page, 2)
            if set(page.evaluate(self.WA_OUT_IDS_JS) or []) - before:
                return True
            # The outgoing class is gone in newer WhatsApp Web: a NEW bubble that is not incoming and shows this file's name.
            if page.evaluate(self.WA_NEW_FILE_JS, [list(before), stem]):
                return True
        raise ValueError('أرفقت ملف الكشف لكن ما ظهر في القروب')

    def wa_attach_document(self, page, path):
        """Give the file to the attach menu's document entry only (never photos/stickers). True when handed over."""
        from playwright.sync_api import TimeoutError as PlaywrightTimeout

        def document_input():
            inputs = page.locator('input[type="file"]')
            for i in range(inputs.count()):
                try:  # an input can vanish while the attach menu redraws (30 Dec 2026)
                    accept = inputs.nth(i).get_attribute('accept', timeout=3000) or ''
                except Stop:
                    raise
                except Exception:
                    continue
                if accept in ('', '*', '*/*'):
                    return inputs.nth(i)
            return None
        target = document_input()
        if target is None:
            item = page.get_by_text(re.compile(r'^\s*(المستندات|المستند|مستندات|مستند|Documents?)\s*$', re.I))
            entry = next((item.nth(i) for i in range(min(item.count(), 40)) if item.nth(i).is_visible()
                          and not item.nth(i).evaluate("e => !!e.closest('[data-id], #pane-side, header')")), None)
            if entry is None:
                return False
            try:
                with page.expect_file_chooser(timeout=8000) as chosen:
                    entry.click(timeout=8000)
                chosen.value.set_files(path)
                return True
            except PlaywrightTimeout:
                target = document_input()
        if target is None:
            return False
        target.set_input_files(path)
        return True

    def wa_send_audio(self, page, audio_b64):
        """Send a voice reply (OGG) in the open chat as an attached audio file — nothing else is clicked."""
        import base64
        path = self.dir / 'amjad-reply.ogg'
        path.write_bytes(base64.b64decode(audio_b64))
        plus = page.locator('#main footer [data-icon="plus"], #main footer [data-icon="plus-rounded"], #main footer '
                            '[data-icon="attach-menu-plus"], #main footer [data-icon="clip"], #main footer [title="إرفاق"], '
                            '#main footer [aria-label="إرفاق"], #main footer [aria-label="Attach"]').first
        plus.click(timeout=8000)
        self.wait(page, 1.2)
        inputs = page.locator('input[type="file"]')
        target = None
        for i in range(inputs.count()):
            accept = inputs.nth(i).get_attribute('accept') or ''
            if accept in ('', '*') or 'audio' in accept:
                target = inputs.nth(i)
                break
        if target is None:
            raise ValueError('ما لقيت خانة إرفاق الملف في واتساب ويب')
        target.set_input_files(str(path))
        self.wait(page, 2.5)
        before = {r['id'] for r in page.evaluate(self.WA_AUDIO_ROWS_JS) or []}
        send = page.locator('[data-icon="send"], [aria-label="إرسال"], [aria-label="Send"]').last
        send.click(timeout=10000)
        for _ in range(8):
            self.wait(page, 2)
            rows = page.evaluate(self.WA_AUDIO_ROWS_JS) or []
            if any(r.get('id') not in before for r in rows):
                return True
        raise ValueError('أرفقت الصوت لكن ما ظهر في القروب')

    def wa_collect_files(self, page, group, msgs, limit=15):
        """Owner, 15 Dec 2026 (to نورة): «في مجموعة مدى التطوير جمعي لي البيان الجمركي وفاتورة الوكيل والسداد». The files of
        the group's latest messages (PDF/Excel documents and pictures) are downloaded and sent to the server. Read-only: a
        document is clicked only to download it; nothing is typed or sent in the group."""
        import base64
        import re as _re
        got = 0
        for m in [m for m in msgs if m.get('media')][::-1]:
            if got >= limit:
                break
            mid = str(m.get('id') or '').replace('"', '')
            row = page.locator('#main [data-id="' + mid + '"]').first
            try:
                if not row.count():
                    continue
                row.scroll_into_view_if_needed(timeout=4000)
                fname = next((ln.strip() for ln in str(m.get('text') or '').splitlines()
                              if _re.search(r'\.(pdf|xlsx)$', ln.strip(), _re.I)), '')
                if fname:
                    safe = _re.sub(r'[^\w.\-؀-ۿ ]', '_', fname)[:100]
                    path = self.dir / safe
                    data = self.wa_fetch_document(page, row, fname)
                    if not data:
                        self.step('ما نزل «' + fname + '» من «' + group + '»', False)
                        continue
                    path.write_bytes(data)
                    page.keyboard.press('Escape')
                elif row.locator('img[src^="blob:"]').count():
                    blob = page.evaluate(self.BLOB_JS, mid)
                    if not blob or not blob.get('b64'):
                        continue
                    ext = '.png' if 'png' in str(blob.get('type')) else '.jpg'
                    path = self.dir / ('wa-' + _re.sub(r'\W', '', mid)[-16:] + ext)
                    path.write_bytes(base64.b64decode(blob['b64']))
                else:
                    continue
                if self.upload(path):
                    m['file'] = path.name
                    got += 1
            except Exception as exc:  # one file that will not download never stops the others
                # 30 Dec 2026: Mawaqid's new shipment documents failed with a bare «AttributeError» and nobody could
                # tell why; the message and the failing line now go with it.
                import traceback as _tb
                where = ''
                try:
                    fr = _tb.extract_tb(exc.__traceback__)[-1]
                    where = f' @{fr.name}:{fr.lineno}'
                except Exception:
                    pass
                self.step('تعذر تنزيل ملف من «' + group + '»: ' + type(exc).__name__ + ': ' + str(exc)[:160] + where, False)
                try:
                    page.keyboard.press('Escape')
                except Exception:
                    pass
        self.step('📎 جمعت ' + str(got) + ' ملف من قروب «' + group + '»')

    def do_read_page(self):
        page = self.open(self.params['url'])
        tracking = self.params.get('purpose') == 'tracking'
        ref = str(self.params.get('ref') or '')
        # Shipping-line tracking pages draw their results with scripts: wait until the text stops growing (max 'wait' s),
        # and for tracking until the reference and an arrival line show.
        limit, size = max(3, min(int(self.params.get('wait') or 3), 75 if tracking else 45)), -1
        self.wait(page, 4)
        closed = self.dismiss_consent(page)
        if closed:
            self.step('أغلقت نافذة الكوكيز («' + closed + '»)')
        found = False
        for _ in range(max(1, (limit - 4) // 3)):
            self.poll()
            try:
                text = page.inner_text('body') or ''
            except Exception:
                text = ''
            if tracking and (not ref or ref in text) and self.TRACK_WORDS.search(text) and len(text) > 400:
                found = True
                self.wait(page, 3)  # let the remaining events finish drawing
                break
            if not tracking and len(text) == size and len(text) > 400:
                break
            if tracking and len(text) == size and len(text) > 400 and _ % 4 == 3:
                try:
                    page.mouse.wheel(0, 1500)  # some pages draw the events lazily
                except Exception:
                    pass
            size = len(text)
            self.wait(page, 3)
        self.step('فتحت الصفحة: ' + (page.title() or page.url)
                  + ('' if not tracking else (' — ظهرت بيانات التتبع' if found else ' — لم تظهر بيانات الوصول بعد؛ حفظت ما ظهر')), page=page)
        text = page.inner_text('body').strip()
        if not text:
            self.step('الصفحة لا تحتوي نصًا يمكن حفظه', False)
            return False
        path = self.dir / 'page.txt'
        path.write_text(text, encoding='utf-8')
        return self.upload(path, page.url)

    FORM_JS = """() => {
      const vis = e => { const r = e.getBoundingClientRect(); const s = getComputedStyle(e);
        return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
      const clean = t => (t || '').trim().replace(/\\s+/g, ' ').slice(0, 80);
      const lab = e => { let t = '';
        if (e.id) { const l = document.querySelector('label[for="' + CSS.escape(e.id) + '"]'); if (l) t = l.innerText; }
        if (!t && e.closest('label')) t = e.closest('label').innerText;
        if (!t) t = e.getAttribute('aria-label') || e.getAttribute('placeholder') || e.getAttribute('title') || '';
        let p = e.parentElement;
        for (let i = 0; i < 4 && p && !t; i++) {
          const c = [...p.querySelectorAll('label,span,div,td,th')].find(x => x.children.length === 0 && !x.contains(e)
                     && x.innerText && x.innerText.trim().length < 60);
          if (c) t = c.innerText; p = p.parentElement; }
        return clean(t); };
      const fields = [];
      document.querySelectorAll('input,select,textarea,[role=combobox],[contenteditable=true]').forEach(e => {
        if (!vis(e)) return;
        const type = e.tagName === 'SELECT' ? 'select' : (e.getAttribute('type') || e.tagName.toLowerCase());
        if (['hidden', 'password', 'submit', 'button', 'image'].includes(type)) return;
        const f = {label: lab(e), type, name: e.name || '', id: e.id || '',
                   required: !!e.required || e.getAttribute('aria-required') === 'true', locked: !!e.disabled || !!e.readOnly};
        if (e.tagName === 'SELECT') f.options = [...e.options].slice(0, 25).map(x => clean(x.text)).filter(Boolean);
        fields.push(f); });
      const buttons = [...document.querySelectorAll('button,[role=button],input[type=submit],a.btn')].filter(vis)
        .map(b => clean(b.innerText || b.value)).filter(t => t && t.length < 40).slice(0, 50);
      const heads = [...document.querySelectorAll('h1,h2,h3,h4,h5,legend,[role=tab],.card-header,.panel-heading,.nav-link')]
        .filter(vis).map(h => clean(h.innerText)).filter(Boolean).slice(0, 50);
      return {title: document.title, fields: fields.slice(0, 250), buttons, heads}; }"""

    def do_inspect_form(self):
        """Describe the FASAH screen the manager already opened (e.g. «بيان جديد») WITHOUT navigating, clicking or typing:
        every visible field (label, type, name, required, drop-down options), buttons, section headings and a screenshot.
        Field values are never read. Used to build draft filling later (submitting always stays with the manager)."""
        pages = [p for p in self.context.pages if allowed(p.url, self.domains, self.loopback) and 'zatca' in p.url]
        if not pages:
            self.step('ما لقيت صفحة فسح مفتوحة في متصفح الجهاز. افتح شاشة «بيان جديد» ثم أعد الطلب.', False)
            return False
        page = pages[-1]
        self.keep.add(page)
        if not self.safe_for_screenshot(page):
            self.step('الصفحة المفتوحة صفحة دخول؛ سجّل الدخول وافتح «بيان جديد» ثم أعد الطلب.', False)
            return False
        lines = ['الصفحة: ' + (page.title() or '') + ' — ' + page.url.split('?')[0]]
        total = 0
        for frame in page.frames:
            try:
                info = frame.evaluate(self.FORM_JS)
            except Exception:
                continue
            if not info.get('fields') and not info.get('buttons'):
                continue
            lines.append('')
            lines.append('== إطار: ' + (frame.url.split('?')[0] or 'الرئيسي'))
            if info.get('heads'):
                lines.append('الأقسام: ' + ' | '.join(info['heads']))
            for f in info.get('fields', []):
                total += 1
                lines.append(f"- {f['label'] or '(بدون عنوان)'} | نوع {f['type']} | name={f['name']} id={f['id']}"
                             + (' | إلزامي' if f.get('required') else '') + (' | مقفل' if f.get('locked') else '')
                             + (' | خيارات: ' + '، '.join(f['options']) if f.get('options') else ''))
            if info.get('buttons'):
                lines.append('الأزرار: ' + ' | '.join(info['buttons']))
        self.step(f'قرأت هيكل الشاشة المفتوحة: {total} خانة — بدون تعبئة أو ضغط', total > 0, page=page)
        path = self.dir / 'fasah-form.txt'
        path.write_text('\n'.join(lines), encoding='utf-8')
        return self.upload(path, page.url)

    FILL_SCAN_JS = """() => {
      const vis = e => { const r = e.getBoundingClientRect(); const s = getComputedStyle(e);
        return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
      const clean = t => (t || '').trim().replace(/\\s+/g, ' ').slice(0, 80);
      const lab = e => { let t = '';
        if (e.id) { const l = document.querySelector('label[for="' + CSS.escape(e.id) + '"]'); if (l) t = l.innerText; }
        if (!t && e.closest('label')) t = e.closest('label').innerText;
        if (!t) t = e.getAttribute('aria-label') || '';
        let p = e.parentElement;
        for (let i = 0; i < 4 && p && !t; i++) {
          // A label beside the field inside the same group (the common «form-group» layout), before any leaf text.
          const l = [...p.querySelectorAll('label')].find(x => !x.contains(e) && x.innerText && x.innerText.trim().length < 60);
          const c = l || [...p.querySelectorAll('span,div,td,th')].find(x => x.children.length === 0 && !x.contains(e)
                     && x.innerText && x.innerText.trim().length < 60);
          if (c) t = c.innerText; p = p.parentElement; }
        if (!t) t = e.getAttribute('title') || e.getAttribute('placeholder') || '';
        return clean(t).replace(/\\s*\\*\\s*$/, ''); };
      const out = []; let n = 0;
      document.querySelectorAll('input,select,textarea,[role=combobox]').forEach(e => {
        if (!vis(e)) return;
        const tag = e.tagName.toLowerCase();
        const type = tag === 'select' ? 'select' : (e.getAttribute('role') === 'combobox' && tag !== 'input' ? 'combobox'
                     : (e.getAttribute('type') || tag).toLowerCase());
        if (['hidden', 'password', 'submit', 'button', 'image', 'reset', 'file', 'checkbox', 'radio'].includes(type)) return;
        const key = 'afaq-' + (n++);
        e.setAttribute('data-afaq-fill', key);
        const f = {key, label: lab(e), type, tag, combo: e.getAttribute('role') === 'combobox' || !!e.closest('ng-select,mat-select,.select2,.p-dropdown'),
                   locked: !!e.disabled || !!e.readOnly, filled: tag === 'select' ? e.selectedIndex > 0 : !!(e.value || '').trim()};
        if (tag === 'select') f.options = [...e.options].map(x => clean(x.text)).filter(Boolean).slice(0, 300);
        out.push(f); });
      return out; }"""

    @staticmethod
    def _fold(text):
        text = re.sub('[إأآ]', 'ا', str(text or '').lower()).replace('ة', 'ه').replace('ى', 'ي')
        return re.sub(r'[^\w\u0600-\u06ff]+', ' ', text).strip()

    def _match(self, label, synonyms):
        """2 = the field label equals a synonym, 1 = contains one, 0 = no match."""
        lab = self._fold(label)
        if not lab:
            return 0
        best = 0
        for word in synonyms:
            w = self._fold(word)
            if w and lab == w:
                return 2
            if w and (w in lab.split(' ') or (len(w) > 4 and w in lab)):
                best = 1
        return best

    FASAH_ITEMS_JS = r'''() => {
 if (window.__fx) return true;
 const S = ms => new Promise(r => setTimeout(r, ms));
 const fx = {};
 fx.md = () => { const ds = [...document.querySelectorAll('[role=dialog]')].filter(d => d.getClientRects().length && d.querySelector('#addMultiItems')); return ds[ds.length - 1] || null; };
 fx.closeEdits = async () => { for (let z = 0; z < 8; z++) { const ds = [...document.querySelectorAll('[role=dialog]')].filter(d => d.getClientRects().length && !d.querySelector('#addMultiItems')); if (!ds.length) break; const c = ds[ds.length - 1].querySelector('button.close'); if (c) c.click(); await S(900); } };
 fx.closeAlert = (txt) => { const el = [...document.querySelectorAll('.modal-content')].filter(m => m.getClientRects().length && !m.querySelector('table') && (!txt || m.innerText.includes(txt))); el.forEach(m => { const b = [...m.querySelectorAll('button')].find(x => x.innerText.trim() === 'إغلاق'); if (b) b.click(); }); return el.map(m => m.innerText.replace(/\s+/g, ' ').slice(0, 300)).join(' ## '); };
 fx.cap = [];
 if (!window.__fxHook) { window.__fxHook = 1; const o = XMLHttpRequest.prototype.open, s = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function (m, u) { this.__fxu = m + ' ' + u; return o.apply(this, arguments); };
  XMLHttpRequest.prototype.send = function () { const x = this; this.addEventListener('loadend', () => { if (/uploads/.test(x.__fxu)) fx.cap.push(x.__fxu.split('?')[0] + ' ' + x.status + ' ' + String(x.responseText).slice(0, 300)); }); return s.apply(this, arguments); }; }
 fx.authed = async () => { try { return (await fetch('/api/user/isAuthenticated', { credentials: 'include' })).status !== 401; } catch (e) { return true; } };
 fx.build = async (rows) => {
  const u = new Uint8Array(await (await fetch('/_broker/_controls/multiItemsExcelSheet/multiItemsExcelSheetImport.xlsm')).arrayBuffer());
  const dv = new DataView(u.buffer); let eocd = u.length - 22; while (dv.getUint32(eocd, true) !== 0x06054b50) eocd--;
  const n = dv.getUint16(eocd + 10, true); let off = dv.getUint32(eocd + 16, true); const ents = [];
  for (let i = 0; i < n; i++) { const e = { method: dv.getUint16(off + 10, true), time: dv.getUint16(off + 12, true), date: dv.getUint16(off + 14, true), crc: dv.getUint32(off + 16, true), cs: dv.getUint32(off + 20, true), us: dv.getUint32(off + 24, true) };
   const nl = dv.getUint16(off + 28, true), el = dv.getUint16(off + 30, true), cl = dv.getUint16(off + 32, true), lho = dv.getUint32(off + 42, true);
   e.nameB = u.slice(off + 46, off + 46 + nl); e.name = new TextDecoder().decode(e.nameB);
   const lnl = dv.getUint16(lho + 26, true), lel = dv.getUint16(lho + 28, true); e.data = u.slice(lho + 30 + lnl + lel, lho + 30 + lnl + lel + e.cs); ents.push(e); off += 46 + nl + el + cl; }
  const s1 = ents.find(e => e.name === 'xl/worksheets/sheet1.xml');
  let sh = new TextDecoder().decode(await new Response(new Blob([s1.data]).stream().pipeThrough(new DecompressionStream('deflate-raw'))).arrayBuffer());
  if (!fx.countries) { fx.countries = {};
   const unz = async name => { const e = ents.find(x => x.name === name); if (!e) return ''; return e.method === 0 ? new TextDecoder().decode(e.data) : new TextDecoder().decode(await new Response(new Blob([e.data]).stream().pipeThrough(new DecompressionStream('deflate-raw'))).arrayBuffer()); };
   const ss = [...(await unz('xl/sharedStrings.xml')).matchAll(/<si>([\s\S]*?)<\/si>/g)].map(m => m[1].replace(/<[^>]+>/g, ''));
   const sh2 = await unz('xl/worksheets/sheet2.xml');
   for (const r of sh2.matchAll(/<row [^>]*>([\s\S]*?)<\/row>/g)) { const cells = [...r[1].matchAll(/<c r="([A-Z]+)\d+"([^>]*?)(?:\/>|>([\s\S]*?)<\/c>)/g)].map(m => { const v = (m[3] || '').match(/<v>([^<]*)<\/v>/); return v ? (/t="s"/.test(m[2]) ? ss[+v[1]] : v[1]) : ''; });
    if (/^\d+$/.test(cells[0] || '')) { fx.countries[String(cells[2] || '').trim().toUpperCase()] = +cells[0]; fx.countries[String(cells[3] || '').trim().toUpperCase()] = +cells[0]; fx.countries[String(cells[1] || '').trim()] = +cells[0]; } } }
  const code = o => /^\d+$/.test(String(o)) ? +o : (fx.countries[String(o || '').trim().toUpperCase()] || fx.countries[String(o || '').trim()] || 0);
  const bad = rows.filter(d => !code(d.o)); if (bad.length) throw new Error('بلد منشأ غير معروف في نموذج فسح: ' + bad.map(d => d.o || '؟').join('، '));
  const esc = s => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  const Sx = (r, v) => `<c r="${r}" t="inlineStr"><is><t>${esc(v)}</t></is></c>`, N = (r, v) => `<c r="${r}"><v>${v}</v></c>`;
  let xml = ''; rows.forEach((d, j) => { const i = j + 2; xml += `<row r="${i}">` + N('A' + i, d.inv || 1) + N('B' + i, code(d.o)) + Sx('C' + i, d.h) + Sx('D' + i, d.d) + N('E' + i, d.g) + N('F' + i, d.nw || d.g) + N('G' + i, d.c) + N('H' + i, d.v) + N('I' + i, 1) + N('N' + i, d.buy || 120) + N('S' + i, d.q) + N('T' + i, 7) + N('U' + i, d.q) + '</row>'; });
  const m = sh.match(/<sheetData>([\s\S]*?)<\/sheetData>/); sh = sh.replace(m[0], '<sheetData>' + m[1] + xml + '</sheetData>').replace('<dimension ref="A1:AB1"/>', '<dimension ref="A1:AB' + (rows.length + 1) + '"/>');
  const T = new Uint32Array(256); for (let q = 0; q < 256; q++) { let c = q; for (let k = 0; k < 8; k++) c = c & 1 ? 0xEDB88320 ^ (c >>> 1) : c >>> 1; T[q] = c >>> 0; }
  const crc = b => { let c = 0xFFFFFFFF; for (let i = 0; i < b.length; i++) c = T[(c ^ b[i]) & 255] ^ (c >>> 8); return (c ^ 0xFFFFFFFF) >>> 0; };
  const parts = [], cds = []; let pos = 0;
  for (const e of ents) { let data = e.data, meth = e.method, c = e.crc, cs = e.cs, us = e.us; if (e === s1) { data = new TextEncoder().encode(sh); meth = 0; c = crc(data); cs = us = data.length; }
   const nl = e.nameB.length; const lh = new Uint8Array(30 + nl), ld = new DataView(lh.buffer); ld.setUint32(0, 0x04034b50, true); ld.setUint16(4, 20, true); ld.setUint16(8, meth, true); ld.setUint16(10, e.time, true); ld.setUint16(12, e.date, true); ld.setUint32(14, c, true); ld.setUint32(18, cs, true); ld.setUint32(22, us, true); ld.setUint16(26, nl, true); lh.set(e.nameB, 30);
   const ch = new Uint8Array(46 + nl), cd = new DataView(ch.buffer); cd.setUint32(0, 0x02014b50, true); cd.setUint16(4, 20, true); cd.setUint16(6, 20, true); cd.setUint16(10, meth, true); cd.setUint16(12, e.time, true); cd.setUint16(14, e.date, true); cd.setUint32(16, c, true); cd.setUint32(20, cs, true); cd.setUint32(24, us, true); cd.setUint16(28, nl, true); cd.setUint32(42, pos, true); ch.set(e.nameB, 46);
   parts.push(lh, data); cds.push(ch); pos += lh.length + data.length; }
  const cdSize = cds.reduce((a, b) => a + b.length, 0); const E = new Uint8Array(22), ed = new DataView(E.buffer); ed.setUint32(0, 0x06054b50, true); ed.setUint16(8, n, true); ed.setUint16(10, n, true); ed.setUint32(12, cdSize, true); ed.setUint32(16, pos, true);
  return new Blob([...parts, ...cds, E], { type: 'application/vnd.ms-excel.sheet.macroEnabled.12' });
 };
 fx.doItem = async (k, items, done, cfg) => {
  let vm = null; document.querySelectorAll('[role=dialog] *').forEach(el => { const v = el.__vue__; if (!vm && v && v.$data && 'itemTemp' in v.$data) vm = v; });
  if (!vm) return 'novm';
  const ds = [...document.querySelectorAll('[role=dialog]')].filter(d => d.getClientRects().length); const top = ds[ds.length - 1]; const it = vm.$data.itemTemp;
  const labIn = re => { const lab = [...top.querySelectorAll('label')].find(l => re.test(l.innerText)); if (!lab) return null; let p = lab.parentElement; for (let i = 0; i < 3 && p; i++) { if (p.querySelector('input,.vs__dropdown-toggle')) return p; p = p.parentElement; } return null; };
  const btn = t => [...top.querySelectorAll('button')].find(x => x.innerText.trim() === t);
  let otext = 'no-saber';
  if (cfg.saber) {  // SABER-exempt goods (e.g. charcoal, owner 21 Dec 2026) skip the SABER link entirely
  const g = labIn(/رقم شهادة سابر/); const inp = g && g.querySelector('input');
  if (inp && inp.value !== cfg.saber) { const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set; setter.call(inp, cfg.saber); inp.dispatchEvent(new Event('input', { bubbles: true })); inp.dispatchEvent(new Event('change', { bubbles: true })); }
  await S(300);
  if (btn('حفظ الرقم')) btn('حفظ الرقم').click(); await S(1000);
  if (btn('إسترجاع معلومات الشحنة')) btn('إسترجاع معلومات الشحنة').click();
  let opts = []; for (let i = 0; i < 20; i++) { await S(500); const sg = labIn(/رقم صنف سابر/); const tg = sg && sg.querySelector('.vs__dropdown-toggle'); if (tg) { tg.dispatchEvent(new MouseEvent('mousedown', { bubbles: true })); await S(250); opts = [...sg.querySelectorAll('.vs__dropdown-option')]; if (opts.length) break; } }
  if (!opts.length) return 'noopts';
  const me = items[k]; const raw = me.i;
  const adj = raw - done.filter(q => items[q] && items[q].h === me.h && items[q].i < raw).length;
  const fits = o => o && o.innerText.trim().endsWith(' - ' + me.q);
  // Owner (Dec 2026): the quantity is the INVOICE quantity, even when the SABER balance differs (one certificate for
  // several shipments); «خزنها على كمية شهادة سابر» (qty_mode saber) keeps the SABER balance when it is smaller.
  let idx = fits(opts[adj]) ? adj : (fits(opts[raw]) ? raw : (opts[adj] ? adj : (opts[raw] ? raw : -1)));
  if (idx < 0) return 'noopt ' + opts.length + ' vs #' + adj;
  const o = opts[idx]; otext = o.innerText.trim();
  o.dispatchEvent(new MouseEvent('mousedown', { bubbles: true })); o.click(); await S(900);
  const bal = parseFloat((otext.match(/-\s*([\d.]+)\s*$/) || [])[1]);
  let q = me.q; if (cfg.qty_mode === 'saber' && bal > 0 && bal < q) q = bal;
  it.itemQunitity = q; it.internationalQuantity = q;
  }
  if (cfg.storage) it.warehouseLocationInfo = { locationURL: cfg.storage };
  if (cfg.desc) it.goodsDesc = cfg.desc;
  const cbs = [...top.querySelectorAll('input[type=checkbox]')]; for (const c of cbs.slice(-2)) { if (!c.checked) c.click(); } await S(300);
  if (vm.$data.show && vm.$data.show.unitInvoiceCostField) it.unitInvCost = String(Math.round(it.itemValue * 1000 / it.itemQunitity) / 1000);
  vm.$data.item = it;
  [...top.querySelectorAll('button')].filter(x => x.innerText.trim() === 'حفظ').pop().click();
  for (let i = 0; i < 10; i++) { await S(600); if (!document.body.contains(top) || !top.getClientRects().length) return 'ok ' + otext; }
  return 'notclosed ' + otext;
 };
 fx.batch = async (from, to, items, done, cfg) => {
  const L = [];
  if (!(await fx.authed())) return { ok: false, log: ['session'], committed: [] };
  await fx.closeEdits();
  if (!fx.md()) { const b = [...document.querySelectorAll('main button')].find(x => x.innerText.trim() === 'إضافة أصناف متعددة' && x.getClientRects().length); if (!b) return { ok: false, log: ['nostep3'], committed: [] }; b.click(); await S(3500); }
  [...document.querySelectorAll('[id=fileupload]')].filter(e => !fx.md().contains(e)).forEach(e => e.remove());
  const blob = await fx.build(items.slice(from, to)); const d = fx.md(); const inp = d.querySelector('#fileupload');
  const f = new File([blob], 'items_' + (from + 1) + '-' + to + '.xlsm', { type: blob.type }); const dt = new DataTransfer(); dt.items.add(f); inp.files = dt.files; inp.dispatchEvent(new Event('change', { bubbles: true })); await S(1500);
  [...d.querySelectorAll('button')].filter(x => x.innerText.trim() === 'حفظ')[0].click();
  for (let i = 0; i < 40; i++) { await S(1500); if (document.body.innerText.includes('تم رفع الملف بنجاح')) break; const a = fx.closeAlert(); if (a && !a.includes('تم رفع')) return { ok: false, log: ['upload: ' + a], committed: [] }; }
  fx.closeAlert('تم رفع'); await S(2500);
  const rowsNow = () => [...fx.md().querySelectorAll('table tbody tr')].map(r => [parseInt(r.innerText.trim()), /مقبول/.test(r.innerText)]).filter(x => !isNaN(x[0]));
  const first = rowsNow(); if (!first.length) return { ok: false, log: ['norows'], committed: [] };
  const base = first[0][0] - 1;  // the draft's serial of the first uploaded row, minus one
  const skip = [];
  for (let g = 0; g < 16; g++) {
   const rows = [...fx.md().querySelectorAll('table tbody tr')];
   const r = rows.find(r => /يتطلب التعديل/.test(r.innerText) && !skip.includes(parseInt(r.innerText.trim())));
   if (!r) break;
   const seq = parseInt(r.innerText.trim()); const k = from + (seq - base) - 1;
   r.querySelector('button,a').click(); await S(2500);
   let res; try { res = await fx.doItem(k, items, done, cfg); } catch (e) { res = 'err ' + e.message; }
   L.push((k + 1) + ':' + res.slice(0, 40)); if (!/^ok/.test(res)) skip.push(seq);
   await fx.closeEdits(); await S(3500);
  }
  await S(3000);
  const st = rowsNow(); if (!st.length || st.some(x => !x[1])) return { ok: false, log: L.concat(['notall ' + JSON.stringify(st)]), committed: [] };
  const dd = fx.md(); const att = [...dd.querySelectorAll('input[type=checkbox]')].pop(); if (!att.checked) att.click();
  let mv = null; [dd, ...dd.querySelectorAll('*')].forEach(e => { let v = e.__vue__; while (v && !mv) { if (typeof v.saveAllMultiItems === 'function') mv = v; v = v.$parent; } });
  if (!mv) return { ok: false, log: L.concat(['nosave']), committed: [] };
  const n0 = fx.cap.length; mv.saveAllMultiItems(mv);
  for (let i = 0; i < 90; i++) { await S(2000); const bt = fx.cap.slice(n0).find(c => /batch/.test(c)); if (bt) { if (/ 200 /.test(bt)) { await S(3000); fx.closeAlert(); const ks = []; for (let q = from; q < to; q++) ks.push(q); return { ok: true, log: L, committed: ks }; } return { ok: false, log: L.concat(['commit ' + bt.slice(0, 200)]), committed: [] }; } }
  return { ok: false, log: L.concat(['timeout']), committed: [] };
 };
 window.__fx = fx; return true;
}
'''

    FASAH_STEP3_JS = r"""async () => {
      const S = ms => new Promise(r => setTimeout(r, ms));
      const btn = () => [...document.querySelectorAll('main button')].find(x => x.innerText.trim() === 'إضافة أصناف متعددة' && x.getClientRects().length);
      if (btn()) return true;
      const s3 = [...document.querySelectorAll('main *')].find(e => e.childElementCount === 0 && e.textContent.trim() === 'الفواتير و الأصناف');
      if (s3) { s3.click(); await S(4500); }
      if (!btn() && document.querySelector('main') && document.querySelector('main').innerText.includes('إدخال وتأكيد بيانات حركة المركبات')) {
        const go = [...document.querySelectorAll('main button')].find(x => x.innerText.trim() === 'حفظ و استمرار' && x.getClientRects().length);
        if (go) { go.click(); await S(6000); }
      }
      return !!btn();
    }"""

    def fasah_enter_items(self, page, items, cfg, start=0):
        """Items 10 at a time through FASAH's multi-items Excel; every batch is saved into the draft."""
        page.evaluate(self.FASAH_ITEMS_JS)
        done = list(range(0, start))
        result = {'total': len(items), 'start': start, 'saved': start, 'stopped': ''}
        for f in range(start, len(items), 10):
            self.poll()
            t = min(f + 10, len(items))
            res = page.evaluate('([f, t, items, done, cfg]) => window.__fx.batch(f, t, items, done, cfg)', [f, t, items, done, cfg]) or {}
            if res.get('ok'):
                done += res.get('committed') or []
                result['saved'] = t
                self.step(f'✅ حفظت الأصناف {f + 1}–{t} من {len(items)} في البيان', page=page)
                continue
            log = ' | '.join(str(x) for x in (res.get('log') or []))[:600]
            if 'session' in log:
                result['stopped'] = 'انتهت جلسة فسح'
                self.step(f'⏸ انتهت جلسة فسح بعد حفظ {result["saved"]} صنف. سجّل الدخول وافتح البيان ثم قل «كمّل الأصناف من {result["saved"] + 1}».', False)
            else:
                result['stopped'] = log
                self.step(f'توقفت في الأصناف {f + 1}–{t}: {log}', False, page=page)
            break
        return result

    def do_fasah_items(self):
        """Owner (16 Dec 2026): «أهّل فيصل لإدخال البيانات في فسح». The items of the declaration draft the broker opened
        (signed in, «الفواتير و الأصناف», invoice saved) are entered 10 at a time through FASAH's own multi-items Excel,
        each linked to its SABER product, with the storage location and the item attestations, and every batch is saved
        into the draft. Never clicks «تقديم», never pays, never touches the declaration header or the invoice."""
        pages = [p for p in self.context.pages if 'fasah.zatca.gov.sa' in (p.url or '')]
        if not pages:
            self.step('ما لقيت فسح مفتوح في متصفح الجهاز. سجّل دخول فسح وافتح البيان على «الفواتير و الأصناف» ثم أعد الطلب.', False)
            return False
        page = pages[-1]
        self.keep.add(page)
        page.bring_to_front()
        if '/login' in page.url or not self.safe_for_screenshot(page):
            self.step('فسح على صفحة الدخول؛ سجّل الدخول وافتح البيان على «الفواتير و الأصناف» ثم أعد الطلب.', False)
            return False
        if not page.evaluate(self.FASAH_STEP3_JS):
            self.step('البيان المفتوح ليس على «الفواتير و الأصناف» (أو الفاتورة غير محفوظة). افتح البيان واحفظ الفاتورة ثم أعد الطلب.', False, page=page)
            return False
        page.evaluate(self.FASAH_ITEMS_JS)
        items = list(self.params.get('items') or [])
        start = int(self.params.get('start') or 0)
        cfg = {'saber': str(self.params.get('saber') or ''), 'storage': str(self.params.get('storage') or ''),
               'desc': str(self.params.get('desc') or '')}
        result = self.fasah_enter_items(page, items, cfg, start)
        path = self.dir / 'fasah_items.txt'
        path.write_text(json.dumps(result, ensure_ascii=False), encoding='utf-8')
        self.upload(path)
        return result['saved'] >= len(items)


    FASAH_DECL_JS = r"""() => {
      if (window.__fd) return true;
      const vis = e => !!(e && e.getClientRects().length);
      const fd = {};
      fd.modal = () => { const m = [...document.querySelectorAll('.modal')].filter(vis); return m[m.length - 1] || null; };
      fd.root = (inModal) => (inModal ? fd.modal() : document.querySelector('main')) || document;
      fd.mark = (el, key) => { if (!el) return ''; el.setAttribute('data-afq', key); return key; };
      fd.byPh = (ph, inModal, key) => fd.mark([...fd.root(inModal).querySelectorAll('input,textarea')].find(i => vis(i) && (i.placeholder || '').trim() === ph), key);
      fd.near = (label, inModal, key) => {
        const l = [...fd.root(inModal).querySelectorAll('label')].find(x => vis(x) && x.innerText.replace('*', '').trim() === label);
        let p = l; for (let k = 0; p && k < 5; k++) { p = p.parentElement; const i = p && [...p.querySelectorAll('input,textarea')].find(vis); if (i) return fd.mark(i, key); }
        return '';
      };
      fd.results = () => [...document.querySelectorAll('li.autocomplete-result')].filter(vis).map(l => l.textContent.trim());
      fd.pick = (text) => { const l = [...document.querySelectorAll('li.autocomplete-result')].filter(vis).find(x => x.textContent.trim() === text); if (l) { l.dispatchEvent(new MouseEvent('mousedown', {bubbles: true})); l.click(); } return !!l; };
      fd.options = () => [...document.querySelectorAll('[role=option]')].filter(vis).map(o => o.textContent.trim());
      fd.text = () => (document.querySelector('main') || document.body).innerText;
      fd.radio = (label, inModal) => { const l = [...fd.root(inModal).querySelectorAll('label')].find(x => vis(x) && x.innerText.trim() === label); if (!l) return false; const i = l.querySelector('input') || document.getElementById(l.htmlFor); (i || l).click(); return true; };
      fd.btn = (name, inModal, key) => fd.mark([...fd.root(inModal).querySelectorAll('button')].filter(vis).find(b => b.innerText.trim() === name), key);
      fd.rowBtn = (rowText, name, key) => { const r = [...document.querySelectorAll('main tr')].filter(vis).find(t => t.innerText.includes(rowText)); return fd.mark(r && [...r.querySelectorAll('button')].find(b => vis(b) && b.innerText.trim() === name), key); };
      fd.day = (d) => { const m = fd.modal(); const c = m && [...m.querySelectorAll('span,div,td,button')].find(e => e.childElementCount === 0 && vis(e) && e.textContent.trim() === String(d)); if (c) c.click(); return !!c; };
      fd.files = () => { const m = fd.modal(); return m ? [...m.querySelectorAll('table tbody tr')].map(r => r.innerText.replace(/\s+/g, ' ').trim()) : []; };
      fd.fileInput = (key) => { const m = fd.modal(); return fd.mark(m && m.querySelector('input[type=file]'), key); };
      fd.tab = (name) => { const t = [...document.querySelectorAll('main [role=tab], main .nav-link, main button, main a')].find(e => vis(e) && e.innerText.trim() === name); if (t) t.click(); return !!t; };
      fd.rows = () => { const m = fd.modal(); return m ? [...m.querySelectorAll('table tbody tr')].filter(vis).map(r => r.innerText.replace(/\s+/g, ' ').trim()).filter(t => t && !/لا يوجد بيانات/.test(t)) : []; };
      fd.checkRows = () => { const m = fd.modal(); let n = 0; if (m) [...m.querySelectorAll('table tbody tr')].filter(vis).forEach(r => { const c = r.querySelector('input[type=checkbox],input[type=radio]'); if (c && !c.checked) { c.click(); n++; } else if (c) n++; }); return n; };
      fd.modalBtns = () => { const m = fd.modal(); return m ? [...m.querySelectorAll('button')].filter(vis).map(b => b.innerText.trim()).filter(Boolean) : []; };
      fd.option = (pred) => { const m = fd.modal() || document; const o = [...m.querySelectorAll('.vs__dropdown-option, [role=option], li.autocomplete-result')].filter(vis); const hit = o.find(x => pred(x.textContent.trim())); if (hit) { hit.dispatchEvent(new MouseEvent('mousedown', {bubbles: true})); hit.click(); } return hit ? hit.textContent.trim() : null; };
      fd.optionTexts = () => { const m = fd.modal() || document; return [...m.querySelectorAll('.vs__dropdown-option, [role=option], li.autocomplete-result')].filter(vis).map(x => x.textContent.trim()); };
      fd.nearRe = (re, inModal, key) => {
        const rx = new RegExp(re); const l = [...fd.root(inModal).querySelectorAll('label')].find(x => vis(x) && rx.test(x.innerText));
        let p = l; for (let k = 0; p && k < 5; k++) { p = p.parentElement; const i = p && [...p.querySelectorAll('input,textarea')].find(i => vis(i) && i.type !== 'checkbox' && i.type !== 'radio'); if (i) return fd.mark(i, key); }
        return '';
      };
      fd.radioIn = (label) => { const m = fd.modal(); const l = m && [...m.querySelectorAll('label')].find(x => vis(x) && x.innerText.trim() === label); if (!l) return false; const i = l.querySelector('input') || document.getElementById(l.htmlFor) || (l.parentElement && l.parentElement.querySelector('input[type=radio]')); (i || l).click(); return true; };
      fd.setVal = (a) => { const el = document.querySelector('[data-afq="' + a[0] + '"]'); if (!el) return false; let p = Object.getPrototypeOf(el), d; while (p && !(d = Object.getOwnPropertyDescriptor(p, 'value'))) p = Object.getPrototypeOf(p); d.set.call(el, a[1]); el.dispatchEvent(new Event('input', {bubbles: true})); el.dispatchEvent(new Event('change', {bubbles: true})); el.dispatchEvent(new Event('blur', {bubbles: true})); return el.value === a[1]; };
      fd.checkRow = (text) => { const m = fd.modal(); const r = m && [...m.querySelectorAll('table tbody tr')].filter(vis).find(t => t.innerText.replace(/\s+/g, '').includes(text)); const c = r && r.querySelector('input[type=checkbox],input[type=radio]'); if (c && !c.checked) c.click(); return !!c; };
      fd.count = (re) => { const m = (fd.text().match(new RegExp(re)) || [])[1]; return m ? +m : -1; };
      window.__fd = fd; return true;
    }"""

    def fd(self, page, expr, arg=None):
        page.evaluate(self.FASAH_DECL_JS)
        return page.evaluate(f'(a) => window.__fd.{expr}', arg)

    def fd_type(self, page, key, text, clear=True):
        loc = page.locator(f'[data-afq="{key}"]').first
        loc.click(timeout=8000)
        if clear:
            loc.press('Control+A')
            loc.press('Backspace')
        loc.press_sequentially(str(text), delay=60)
        self.wait(page, 2.5)

    def fd_autocomplete(self, page, key, query, choose):
        """Type into a FASAH search box and pick the result chosen by `choose(list_of_texts)`."""
        self.fd_type(page, key, query)
        res = []
        for _ in range(6):
            res = self.fd(page, 'results()') or []
            if res:
                break
            self.wait(page, 1.5)
        pick = choose(res) if res else None
        if not pick or not self.fd(page, 'pick(a)', pick):
            raise ValueError(f'ما لقيت «{query}» في قائمة فسح' + (f' (المعروض: {" | ".join(res[:6])})' if res else ''))
        self.wait(page, 2)
        return pick

    def fd_option(self, page, key, name):
        page.locator(f'[data-afq="{key}"]').first.click(timeout=8000)
        self.wait(page, 1.5)
        opt = page.get_by_role('option', name=name, exact=True)
        if not opt.count():
            raise ValueError(f'الخيار «{name}» غير موجود (المتاح: {" | ".join(self.fd(page, "options()") or [])})')
        opt.first.click(timeout=8000)
        self.wait(page, 1.5)

    def fd_click(self, page, name, in_modal=False):
        key = 'b' + str(int(time.time() * 1000))
        if not self.fd(page, 'btn(a[0], a[1], a[2])', [name, in_modal, key]):
            return False
        page.locator(f'[data-afq="{key}"]').first.click(timeout=8000)
        self.wait(page, 3)
        return True

    def fd_confirm(self, page):
        for _ in range(3):
            yes = page.get_by_role('button', name='نعم', exact=True)
            if yes.count() and yes.first.is_visible():
                yes.first.click(timeout=6000)
                self.wait(page, 2)
                return True
            self.wait(page, 1)
        return False

    def fd_attach(self, page, att):
        """One document into the open «الوثائق المرفقة» dialog: type, number, date, notes, file, «حفظ»."""
        self.fd(page, 'byPh(a[0], true, a[1])', ['النوع', 'atype'])
        self.fd_option(page, 'atype', att['type'])
        if self.fd(page, 'byPh(a[0], true, a[1])', ['رقم الوثيقة', 'anum']) or self.fd(page, 'near(a[0], true, a[1])', ['رقم الوثيقة', 'anum']):
            self.fd_type(page, 'anum', att['number'])
        if self.fd(page, 'byPh(a[0], true, a[1])', ['تاريخ الوثيقة', 'adate']):
            page.locator('[data-afq="adate"]').first.click(timeout=8000)
            self.wait(page, 1.5)
            self.fd(page, 'day(a)', int(time.strftime('%d')))
            self.wait(page, 1)
        if att.get('notes') and self.fd(page, 'byPh(a[0], true, a[1])', ['ملاحظات', 'anote']):
            self.fd_type(page, 'anote', att['notes'])
        path = self.dir / att['name']
        path.write_bytes(base64.b64decode(att['b64']))
        if not self.fd(page, 'fileInput(a)', 'afile'):
            raise ValueError('ما لقيت خانة رفع الملف في نافذة المرفقات')
        page.locator('[data-afq="afile"]').first.set_input_files(str(path))
        self.wait(page, 4)
        for _ in range(3):
            self.fd_click(page, 'حفظ', True)
            self.wait(page, 3)
            if any(att['name'] in r for r in (self.fd(page, 'files()') or [])):
                return True
        raise ValueError(f'لم يُحفظ المرفق {att["name"]}')

    def fd_transport(self, page, tr):
        """Step 2 «تفاصيل بوليصة الشحن»: link the delivery order (air: DO + 6-digit customs manifest + year, e.g. KKIA
        3145305 = DO 95859783 / manifest 198543 / 2026) or the B/L (sea: carrier + number + date, or manifest + year)."""
        mode = tr.get('mode') or 'none'
        if mode == 'none':
            return 'خطوة البوليصة: بدون ربط' + (' (لاحقًا)' if tr.get('later') else ' (بري)')
        if mode == 'do':
            self.fd(page, 'tab(a)', 'إذن التسليم')
            self.wait(page, 2)
            if not (self.fd_click(page, 'إضافة أذن تسليم') or self.fd_click(page, 'إضافة إذن تسليم')):
                raise ValueError('ما لقيت زر «إضافة إذن تسليم»')
            self.wait(page, 2.5)
            self.fd(page, 'radioIn(a)', 'أذونات التسليم الفرعية' if tr.get('sub') else 'أذونات التسليم الرئيسية')
            self.wait(page, 1.5)
            for ph, key, val in (('رقم إذن التسليم', 'dono', tr['do']), ('رقم مانيفست الجمارك', 'doman', tr['manifest']),
                                 ('سنة ميلادية', 'doyear', tr.get('year') or time.strftime('%Y'))):
                if not self.fd(page, 'byPh(a[0], true, a[1])', [ph, key]):
                    raise ValueError(f'ما لقيت خانة «{ph}» في نافذة إذن التسليم')
                self.fd_type(page, key, val)
            self.fd_click(page, 'البحث', True)
            self.wait(page, 6)
            rows = self.fd(page, 'rows()') or []
            if not rows:
                raise ValueError(f'فسح ما لقى إذن التسليم {tr["do"]} بالمانيفست {tr["manifest"]}/{tr.get("year")} — رقم المانيفست '
                                 'هو رقم مانيفست الجمارك المكتوب على إذن التسليم (ليس مرجع سال). المسودة محفوظة.')
            self.fd(page, 'checkRows()')
            label = f'إذن التسليم {tr["do"]} (مانيفست {tr["manifest"]})'
        else:
            self.fd(page, 'tab(a)', 'بوليصة الشحن')
            self.wait(page, 2)
            if not self.fd_click(page, 'إضافة بوليصة شحن'):
                raise ValueError('ما لقيت زر «إضافة بوليصة شحن»')
            self.wait(page, 2.5)
            carrier = tr.get('carrier') or ''
            if carrier and self.fd(page, 'byPh(a[0], true, a[1])', ['اسم شركة النقل', 'bcar']):
                code = re.sub(r'\D', '', carrier)
                name = re.sub(r'[\d\s-]+', ' ', carrier).strip()
                self.fd_type(page, 'bcar', code or name)
                pick = None
                for _ in range(6):
                    page.evaluate(self.FASAH_DECL_JS)
                    pick = page.evaluate('([c, n]) => window.__fd.option(t => (c && t.startsWith(c + " - ")) || (!c && n && t.includes(n)))', [code, name])
                    if pick:
                        break
                    self.wait(page, 1.5)
                if not pick:
                    raise ValueError(f'ما لقيت شركة النقل «{carrier}» في فسح (المعروض: {" | ".join((self.fd(page, "optionTexts()") or [])[:6])})')
                self.wait(page, 1.5)
            if tr.get('manifest'):
                for rx, key, val in (('رقم المانيفست', 'bman', tr['manifest']), ('سنة المانيفست', 'byear', tr.get('year') or time.strftime('%Y'))):
                    if not self.fd(page, 'nearRe(a[0], true, a[1])', [rx, key]):
                        raise ValueError(f'ما لقيت خانة «{rx}» في نافذة البوليصة')
                    self.fd_type(page, key, val)
            else:
                if not self.fd(page, 'byPh(a[0], true, a[1])', ['رقم بوليصة الشحن', 'bno']):
                    raise ValueError('ما لقيت خانة رقم البوليصة')
                self.fd_type(page, 'bno', tr['bill'])
                if not self.fd(page, 'byPh(a[0], true, a[1])', ['تاريخ بوليصة الشحن', 'bdate']) or not self.fd(page, 'setVal(a)', ['bdate', tr['date']]):
                    raise ValueError('ما قدرت أكتب تاريخ البوليصة')
                self.wait(page, 1)
            self.fd_click(page, 'البحث', True)
            self.wait(page, 6)
            rows = self.fd(page, 'rows()') or []
            if not rows:
                raise ValueError('فسح ما لقى البوليصة ' + (tr.get('bill') or '') + (f' بالمانيفست {tr["manifest"]}' if tr.get('manifest') else f' بتاريخ {tr.get("date")}')
                                 + ' — تأكد من شركة النقل والتاريخ (تاريخ البوليصة نفسه). المسودة محفوظة.')
            if not (tr.get('bill') and self.fd(page, 'checkRow(a)', tr['bill'])):
                self.fd(page, 'checkRows()')
            label = 'البوليصة ' + (tr.get('bill') or rows[0][:40])
        btns = self.fd(page, 'modalBtns()') or []
        save = next((b for b in btns if b in ('حفظ البوالص المختارة', 'حفظ المختار', 'حفظ')), None) or next((b for b in btns if b.startswith('حفظ')), None)
        if not save:
            raise ValueError(f'ظهرت النتيجة ({rows[0][:80]}) لكن ما لقيت زر الحفظ: ' + ' | '.join(btns))
        self.fd_click(page, save, True)
        self.fd_confirm(page)
        self.wait(page, 3)
        if self.fd(page, 'modal() ? true : false') and (self.fd(page, 'rows()') or []):
            self.fd_close_modal(page)
        text = self.fd(page, 'text()') or ''
        key = tr.get('do') if mode == 'do' else (tr.get('bill') or '')
        if key and key not in re.sub(r'\s+', '', text):
            raise ValueError(f'ما ظهر {label} في جدول الخطوة الثانية بعد الحفظ — راجعه في المسودة.')
        self.step('✅ ربطت ' + label, page=page)
        return 'ربط ' + label

    def fd_close_modal(self, page):
        if not self.fd_click(page, 'إغلاق', True):
            page.keyboard.press('Escape')
        self.wait(page, 2)

    def do_fasah_declaration(self):
        """Owner (16 Dec 2026): «برمج فيصل … مافي شي يرجع فيه لاحد». A NEW import declaration is created on the work
        computer from Faisal's entry sheet: page 1 (customs, type, payment, importing country, the newest broker
        authorization of the importer), the transport step left as is, the invoice (type, number, currency, total,
        exporter), the items from the SABER certificate, and the documents archived where they belong (the invoice on
        its invoice row, the bill of lading on page 1). Everything stays a DRAFT: «تقديم» is never clicked, nothing is
        paid. The owner signs in himself."""
        P = self.params
        page = self.fasah_list('import')
        self.keep.add(page)
        out = {'draft': '', 'done': [], 'stopped': ''}
        try:
            if not self.click_text(page, ('إنشاء بيان جديد',)):
                raise ValueError('ما لقيت زر «إنشاء بيان جديد»')
            self.wait(page, 2)
            # Two cards: «إنشاء بيان جديد» (regular) and «إنشاء بيان مناطق إيداع»: the regular card's arrow button.
            page.evaluate("""() => { const c = [...document.querySelectorAll('main div')].filter(d => d.getClientRects().length
                && d.innerText.trim().startsWith('إنشاء بيان جديد') && !d.innerText.includes('مناطق') && d.querySelector('button, a.btn'));
                const card = c[c.length - 1]; if (card) card.querySelector('button, a.btn').click(); }""")  # 29 Dec 2026: the arrow is now <a class=btn>
            self.wait(page, 8)
            # page 1
            if not self.fd(page, 'byPh(a[0], false, a[1])', ['رمز الجمرك', 'customs']):
                raise ValueError('ما فتحت شاشة البيان الجديد')
            code = str(P['customs'])
            if code.isdigit():
                self.fd_autocomplete(page, 'customs', code, lambda r: next((x for x in r if x.startswith(code + ' - ')), None))
            else:  # an office given by name (owner, 25 Dec 2026: any port, not only the three saved codes)
                fold = lambda t: re.sub(r'[\sةه]', '', t).replace('أ', 'ا').replace('إ', 'ا')
                self.fd_autocomplete(page, 'customs', code, lambda r: next((x for x in r if fold(code) in fold(x)), None))
            self.fd(page, 'radio(a, false)', 'بيان إستيراد')
            self.wait(page, 1)
            self.fd(page, 'radio(a, false)', 'تحصيل بنكي')
            self.wait(page, 1.5)
            if self.fd(page, 'near(a[0], false, a[1])', ['الدولة المستوردة', 'country']):
                self.fd_option(page, 'country', 'السعودية')
            self.fd(page, 'near(a[0], false, a[1])', ['تفويض المخلص', 'auth'])
            importer = P['importer']
            def newest(rows):
                own = [(int(m.group(1)), x) for x in rows for m in [re.match(r'^(\d+)\s*-\s*(.+)$', x)]
                       if m and m.group(2).strip() == importer]
                if P.get('auth'):
                    own = [o for o in own if str(o[0]) == str(P['auth'])]
                return max(own)[1] if own else None
            chosen = self.fd_autocomplete(page, 'auth', importer, newest)
            self.fd_confirm(page)
            out['done'].append('الصفحة الأولى — ' + chosen)
            self.fd_click(page, 'حفظ و استمرار')
            self.wait(page, 4)
            m = re.search(r'رقمك المرجعي هو:\s*(\d{10,})', self.fd(page, 'text()') or '')
            out['draft'] = m.group(1) if m else ''
            if not out['draft']:
                raise ValueError('لم تُحفظ الصفحة الأولى (لا يوجد رقم مسودة): ' + (self.fd(page, 'text()') or '')[:300])
            self.step(f'✅ الصفحة الأولى محفوظة — مسودة {out["draft"]}', page=page)
            # transport step (owner, 25 Dec 2026): air → delivery order + customs manifest, sea → the B/L, land → as is
            out['done'].append(self.fd_transport(page, P.get('transport') or {'mode': 'none'}))
            self.fd_click(page, 'حفظ و استمرار')
            self.wait(page, 5)
            if self.fd(page, 'text()') and 'يرجى إضافة بوليصة شحن أو إذن تسليم' in (self.fd(page, 'text()') or ''):
                raise ValueError('فسح يطلب بوليصة شحن أو إذن تسليم قبل الفواتير — المسودة محفوظة؛ أعطني بيانات الربط وأكمّل.')
            # invoice
            inv = P['invoice']
            if not self.fd_click(page, 'إضافة فاتورة'):
                raise ValueError('ما لقيت «إضافة فاتورة»')
            self.wait(page, 2)
            self.fd(page, 'radio(a, true)', inv['type'])
            self.wait(page, 1)
            self.fd(page, 'byPh(a[0], true, a[1])', ['رقم الفاتورة', 'inum'])
            self.fd_type(page, 'inum', inv['number'])
            self.fd(page, 'byPh(a[0], true, a[1])', ['التكلفة الإجمالية', 'itotal'])
            self.fd_type(page, 'itotal', inv['total'])
            self.fd(page, 'byPh(a[0], true, a[1])', ['العملة', 'icur'])
            cur = inv['currency']
            self.fd_autocomplete(page, 'icur', cur, lambda r: next((x for x in r if x.startswith(cur + ' ')), None))
            self.fd(page, 'byPh(a[0], true, a[1])', ['الشركة المصدّرة', 'iexp'])
            exp = inv['exporter']
            def exporter(rows):
                exact = [x for x in rows if x.strip() == exp.strip()]
                return (exact or [x for x in rows if exp.strip() in x] or [None])[0]
            ex_name = self.fd_autocomplete(page, 'iexp', exp, exporter)
            for k, rx, lbl in (('freight', 'الشحن|النقل', 'الشحن'), ('insurance', 'التأمين', 'التأمين')):
                if not inv.get(k):
                    continue
                if self.fd(page, 'nearRe(a[0], true, a[1])', [rx, 'i' + k]):
                    self.fd_type(page, 'i' + k, inv[k])
                    out['done'].append(f'{lbl} {inv[k]} {cur} على الفاتورة')
                else:
                    out.setdefault('warn', []).append(f'ما لقيت خانة {lbl} في نافذة الفاتورة — {lbl} {inv[k]} {cur} يحتاج إدخال يدوي')
                    self.step(f'⚠️ ما لقيت خانة {lbl} في نافذة الفاتورة — أدخل {inv[k]} {cur} يدويًا', False, page=page)
            self.fd_click(page, 'حفظ', True)
            self.fd_confirm(page)  # «لم يتم إضافة تفاصيل الصفقة» → نعم
            self.wait(page, 3)
            if inv['number'] not in (self.fd(page, 'text()') or ''):
                raise ValueError('لم تُحفظ الفاتورة')
            out['done'].append(f'الفاتورة {inv["number"]} {inv["type"]} {inv["total"]} {cur} — {ex_name}')
            self.step(f'✅ الفاتورة محفوظة ({ex_name})', page=page)
            # items
            items = P.get('items') or []
            if items:
                if not page.evaluate(self.FASAH_STEP3_JS):
                    raise ValueError('شاشة الأصناف غير جاهزة')
                cfg = {'saber': P.get('saber') or '', 'storage': P.get('storage') or '', 'desc': P.get('desc') or '',
                       'qty_mode': P.get('qty_mode') or 'invoice'}
                res = self.fasah_enter_items(page, items, cfg, 0)
                out['done'].append(f'الأصناف {res["saved"]} من {res["total"]}')
                if res['saved'] < len(items):
                    raise ValueError('توقف إدخال الأصناف: ' + (res.get('stopped') or ''))
            # attachments: invoice on its row, then the bill of lading on page 1
            for att in [a for a in P.get('attachments') or [] if a['where'] == 'invoice']:
                key = 'rowattach'
                if not self.fd(page, 'rowBtn(a[0], a[1], a[2])', [inv['number'], 'إرفاق الملف', key]):
                    raise ValueError('ما لقيت «إرفاق الملف» في سطر الفاتورة')
                page.locator(f'[data-afq="{key}"]').first.click(timeout=8000)
                self.wait(page, 3)
                self.fd_attach(page, att)
                self.fd_close_modal(page)
                out['done'].append('مرفق الفاتورة ' + att['name'])
            page1 = [a for a in P.get('attachments') or [] if a['where'] == 'page1']
            if page1:
                for _ in range(2):
                    self.fd_click(page, 'السابق')
                    self.wait(page, 3)
                for att in page1:
                    if not self.fd_click(page, 'إرفاق الملف'):
                        raise ValueError('ما لقيت «إرفاق الملف» في الصفحة الأولى')
                    self.fd_attach(page, att)
                    self.fd_close_modal(page)
                    out['done'].append('مرفق الصفحة الأولى ' + att['name'])
            self.step('✅ البيان جاهز كمسودة ' + out['draft'] + ' — لم أضغط «تقديم»؛ التقديم قرار المالك.', page=page)
        except Stop:
            raise
        except Exception as e:
            out['stopped'] = str(e)[:500]
            self.step('⏸ ' + out['stopped'], False, page=page)
        path = self.dir / 'fasah_declaration.txt'
        path.write_text(json.dumps(out, ensure_ascii=False), encoding='utf-8')
        self.upload(path)
        return not out['stopped']

    def do_fasah_fill(self):
        """Type the prepared declaration values into the FASAH screen the manager ALREADY opened and signed into.
        Owner (26 Nov 2026): «الوكيل يدخل البيانات في فسح بدون تقديم البيان».
        Hard limits: never navigates, never clicks any button or link, never presses Enter, never touches a field that
        already has a value, a locked field, a password/OTP field or a drop-down it cannot match exactly. Each value is
        read back after typing. Submitting/approving/paying stays entirely with the broker in FASAH."""
        pages = [p for p in self.context.pages if allowed(p.url, self.domains, self.loopback) and 'zatca' in p.url]
        if not pages:
            self.step('ما لقيت صفحة فسح مفتوحة في متصفح الجهاز. افتح شاشة «بيان جديد» وسجّل دخولك ثم أعد الطلب.', False)
            return False
        page = pages[-1]
        self.keep.add(page)
        if not self.safe_for_screenshot(page):
            self.step('الصفحة المفتوحة صفحة دخول؛ سجّل الدخول وافتح «بيان جديد» ثم أعد الطلب.', False)
            return False
        start_url = page.url
        wanted = [f for f in (self.params.get('fields') or []) if str(f.get('value') or '').strip()]
        scanned = []
        for frame in page.frames:
            try:
                for f in frame.evaluate(self.FILL_SCAN_JS):
                    scanned.append((frame, f))
            except Exception:
                continue
        if not scanned:
            self.step('الشاشة المفتوحة لا تحتوي خانات إدخال ظاهرة. افتح شاشة «بيان جديد» ثم أعد الطلب.', False, page=page)
            return False
        used, report = set(), []
        for want in wanted:
            self.poll()
            label_ar, value = str(want.get('label') or want.get('key') or ''), str(want['value'])[:500]
            synonyms = [label_ar] + [str(x) for x in want.get('synonyms') or []]
            ranked = sorted(((self._match(f['label'], synonyms), i) for i, (_, f) in enumerate(scanned) if i not in used),
                            reverse=True)
            ranked = [r for r in ranked if r[0] > 0]
            if not ranked:
                report.append(('لم أجد خانتها', label_ar, value))
                continue
            if len(ranked) > 1 and ranked[0][0] == ranked[1][0]:
                report.append(('أكثر من خانة محتملة — لم أعبئها', label_ar, value))
                continue
            index = ranked[0][1]
            frame, f = scanned[index]
            used.add(index)
            if SECRET_FIELD.search(f['label']) or SECRET_FIELD.search(label_ar):
                report.append(('خانة حساسة — لا أعبئها', label_ar, value))
                continue
            if f['locked']:
                report.append(('الخانة مقفلة في فسح', label_ar, value))
                continue
            if f['filled']:
                report.append(('فيها قيمة مسبقًا — لم أغيّرها', label_ar, value))
                continue
            if f['combo'] or f['type'] == 'combobox':
                report.append(('قائمة اختيار — اخترها يدويًا', label_ar, value))
                continue
            box = frame.locator(f'[data-afaq-fill="{f["key"]}"]').first
            typed = value
            try:
                if f['type'] == 'select':
                    fv = self._fold(value)
                    exact = [o for o in f.get('options') or [] if self._fold(o) == fv]
                    if len(exact) != 1:
                        report.append(('القائمة لا تحتوي خيارًا مطابقًا تمامًا — اخترها يدويًا', label_ar, value))
                        continue
                    box.select_option(label=exact[0])
                    typed = exact[0]
                    ok = True
                else:
                    if f['type'] == 'number':
                        typed = re.sub(r'[^\d.]', '', value.replace(',', '').replace('٬', '').replace('٫', '.'))
                    box.fill(typed)  # fill() types the value only: no Enter, no click on any button
                    got = box.input_value()
                    ok = got.strip() == typed.strip()
            except Exception as exc:
                report.append(('تعذر الإدخال: ' + type(exc).__name__, label_ar, value))
                continue
            if page.url != start_url or self.blocked:
                raise ValueError('تغيّرت صفحة فسح أثناء الإدخال؛ أوقفت المهمة دون أي ضغط.')
            report.append(('✅ أُدخلت' if ok else 'أُدخلت لكن فسح غيّر القيمة — راجعها', label_ar, typed))
        filled = sum(1 for r in report if r[0].startswith('✅'))
        lines = ['إدخال بيانات البيان في فسح — المعاملة: ' + str(self.params.get('case_title') or self.params.get('case_id') or ''),
                 'لم أضغط أي زر ولم أقدّم البيان. راجع كل خانة ثم قدّم بنفسك.', '']
        if self.params.get('movement'):
            lines.append('نوع البيان: ' + str(self.params['movement']))
        lines += [f'- {label}: {value} — {state}' for state, label, value in report]
        items = self.params.get('items') or []
        if items:
            lines += ['', 'بنود الفاتورة (تُدخل يدويًا في جدول البنود):']
            lines += [f"{n}. {it.get('description') or ''} | الكمية {it.get('quantity') or '—'} | القيمة {it.get('value') or '—'}"
                      f" | المنشأ {it.get('origin') or '—'} | البند {it.get('code') or 'غير محسوم'}" for n, it in enumerate(items, 1)]
        lines += ['', 'هيكل الشاشة (للتحسين لاحقًا — بدون قيم):']
        lines += [f"- {f['label'] or '(بدون عنوان)'} | {f['type']}" + (' | قائمة' if f['combo'] else '') + (' | مقفل' if f['locked'] else '')
                  for _, f in scanned[:250]]
        path = self.dir / 'fasah-fill-report.txt'
        path.write_text('\n'.join(lines), encoding='utf-8')
        self.step(f'أدخلت {filled} من {len(wanted)} خانة في شاشة فسح — بدون ضغط أي زر أو تقديم. الباقي في التقرير.',
                  filled > 0, page=page)
        return self.upload(path, page.url) and filled > 0

    FILE_SCAN_JS = """() => {
      const clean = t => (t || '').trim().replace(/\\s+/g, ' ').slice(0, 80);
      const out = []; let n = 0;
      document.querySelectorAll('input[type=file]').forEach(e => {
        let t = '';
        if (e.id) { const l = document.querySelector('label[for="' + CSS.escape(e.id) + '"]'); if (l) t = l.innerText; }
        let p = e.parentElement;
        for (let i = 0; i < 4 && p && !t; i++) {
          const l = p.querySelector('label'); if (l && !l.contains(e)) t = l.innerText;
          if (!t) { const c = p.querySelector('[class*=title],[class*=label]'); if (c && !c.contains(e)) t = c.innerText; }
          p = p.parentElement; }
        const key = 'afaq-file-' + (n++);
        e.setAttribute('data-afaq-file', key);
        out.push({key, label: clean(t || e.getAttribute('aria-label') || e.name || ''), accept: e.accept || '',
                  filled: !!(e.files && e.files.length)}); });
      return out; }"""

    def do_platform_signup(self):
        """Owner (26 Nov 2026): «عايز خالد يسجل في المنصات». Opens the transport platform's registration page, types the
        company details and attaches the company documents from the archive. Never types a password, never ticks a
        declaration, never clicks any button or link: the manager types the password and submits in this window."""
        page = self.open(self.params['url'])
        self.keep.add(page)
        self.wait(page, 3)
        scanned = [(f, x) for f in page.frames for x in self._scan(f)]
        company = [w for want in self.params.get('fields') or [] if want.get('key') not in ('username', 'email', 'phone')
                   for w in [str(want.get('label') or '')] + [str(x) for x in want.get('synonyms') or []]]
        if not any(self._match(x['label'], company) for _, x in scanned):
            # A sign-in page: go to its «register» link on the same allowed site by address (no click).
            href = page.evaluate("""() => { const a = [...document.querySelectorAll('a[href]')].find(x =>
                /إنشاء حساب|انشاء حساب|حساب جديد|تسجيل جديد|^\\s*تسجيل\\s*$|register|sign ?up|create account/i.test(x.innerText || '')
                && !/الدخول|دخول|log ?in|sign ?in/i.test(x.innerText || ''));
                return a ? a.href : ''; }""")
            if href and allowed(href, self.domains, self.loopback):
                page.goto(href, wait_until='domcontentloaded', timeout=60000)
                self.wait(page, 3)
                scanned = [(f, x) for f in page.frames for x in self._scan(f)]
        start_url = page.url
        report, used = [], set()
        for want in self.params.get('fields') or []:
            self.poll()
            label, value = str(want.get('label') or ''), str(want.get('value') or '')
            synonyms = [label] + [str(x) for x in want.get('synonyms') or []]
            ranked = sorted(((self._match(x['label'], synonyms), i) for i, (_, x) in enumerate(scanned) if i not in used), reverse=True)
            ranked = [r for r in ranked if r[0] > 0]
            if not ranked:
                report.append(('لا توجد خانة له في هذه المنصة', label, value))
                continue
            if len(ranked) > 1 and ranked[0][0] == ranked[1][0]:
                report.append(('أكثر من خانة محتملة — لم أعبئها', label, value))
                continue
            frame, field = scanned[ranked[0][1]]
            used.add(ranked[0][1])
            if SECRET_FIELD.search(field['label']) or field['type'] == 'password':
                report.append(('خانة سرية — لا أعبئها', label, value))
                continue
            if field['locked'] or field['filled'] or field['combo'] or field['type'] in ('select', 'combobox'):
                report.append(('قائمة أو خانة معبأة/مقفلة — راجعها بنفسك', label, value))
                continue
            box = frame.locator(f'[data-afaq-fill="{field["key"]}"]').first
            try:
                box.fill(value)  # typing only: no Enter, no click
                ok = box.input_value().strip() == value.strip()
            except Exception as exc:
                report.append(('تعذر الإدخال: ' + type(exc).__name__, label, value))
                continue
            report.append(('✅ أُدخلت' if ok else 'أُدخلت لكن المنصة غيّرتها — راجعها', label, value))
        files = [(f, x) for f in page.frames for x in self._files(f)]
        attached = set()
        for doc in self.params.get('documents') or []:
            self.poll()
            synonyms = [str(x) for x in doc.get('synonyms') or []]
            ranked = sorted(((self._match(x['label'], synonyms), i) for i, (_, x) in enumerate(files) if i not in attached), reverse=True)
            ranked = [r for r in ranked if r[0] > 0]
            title = synonyms[0] if synonyms else str(doc.get('label') or '')
            if not ranked:
                report.append(('لا توجد خانة رفع له في هذه المنصة', title, doc.get('label') or ''))
                continue
            frame, slot = files[ranked[0][1]]
            attached.add(ranked[0][1])
            if slot['filled']:
                report.append(('مرفق مسبقًا — لم أغيّره', title, doc.get('label') or ''))
                continue
            got = self.api.get(f"/api/runner/tasks/{self.id}/document/{doc['doc_id']}")
            data = base64.b64decode(got['data_b64'])
            if hashlib.sha256(data).hexdigest() != got.get('sha256'):
                raise ValueError('ملف المستند لم يصل سليمًا؛ أوقفت المهمة.')
            frame.locator(f'[data-afaq-file="{slot["key"]}"]').first.set_input_files(
                files=[{'name': got['name'], 'mimeType': got['mime'], 'buffer': data}])
            size = len(data) / 1024 / 1024
            report.append(('✅ أُرفق' + (f' (حجمه {size:.1f} ميجابايت — إن رفضته المنصة فصغّره)' if size > 2 else ''), title, got['name']))
        if page.url != start_url or self.blocked:
            raise ValueError('تغيّرت صفحة المنصة أثناء التعبئة؛ أوقفت المهمة دون أي ضغط.')
        filled = sum(1 for r in report if r[0].startswith('✅'))
        lines = ['التسجيل في منصة: ' + str(self.params.get('platform') or page.url),
                 'لم أكتب كلمة المرور، ولم أضع علامة الإقرار، ولم أضغط أي زر.', '',
                 'المطلوب منك في نافذة جهاز العمل:', '1) اكتب كلمة المرور وتأكيدها (احفظها عندك).',
                 '2) راجع البيانات واضغط «متابعة» إن وُجدت.', '3) تأكد من المستندات المرفقة، وضع علامة الإقرار إن كانت البيانات صحيحة.',
                 '4) اضغط «إرسال طلب التسجيل» بنفسك، ثم اكتب للوكيل: «تم التسجيل في ' + str(self.params.get('platform') or '') + '».', '']
        lines += [f'- {label}: {value} — {state}' for state, label, value in report]
        lines += ['', 'هيكل الصفحة (بدون قيم):'] + [f"- {x['label'] or '(بدون عنوان)'} | {x['type']}" for _, x in scanned[:120]]
        lines += [f"- رفع: {x['label'] or '(بدون عنوان)'}" for _, x in files[:20]]
        path = self.dir / 'platform-signup-report.txt'
        path.write_text('\n'.join(lines), encoding='utf-8')
        self.step(f'عبأت {filled} من بيانات التسجيل والمستندات — بدون كلمة مرور وبدون إرسال. أكمل أنت في نافذة جهاز العمل.',
                  filled > 0, page=page)
        return self.upload(path, page.url) and filled > 0

    def _scan(self, frame):
        try:
            return frame.evaluate(self.FILL_SCAN_JS)
        except Exception:
            return []

    def _files(self, frame):
        try:
            return frame.evaluate(self.FILE_SCAN_JS)
        except Exception:
            return []

    def do_fill_form(self):
        page = self.open(self.params['url'])
        self.wait(page, 2)
        for field in self.params.get('fields') or []:
            label, value = str(field.get('label') or ''), str(field.get('value') or '')
            if SECRET_FIELD.search(label):
                raise ValueError('لا أعبئ كلمات المرور أو رموز التحقق أو بيانات البطاقات.')
            box = page.get_by_label(label, exact=False).first
            if (box.get_attribute('type') or '').lower() == 'password':
                raise ValueError('الحقل حقل كلمة مرور؛ لا أعبئه.')
            box.fill(value)
            self.poll()
        self.step('عبأت الحقول (' + str(len(self.params.get('fields') or [])) + ') — لم أرسل شيئًا بعد', page=page)
        submit = str(self.params.get('submit_label') or '')
        if not submit:
            return True
        detail = 'النموذج: ' + page.url + '\n' + '\n'.join(f"{f.get('label')}: {f.get('value')}" for f in self.params.get('fields') or [])
        if not self.approval('الضغط على «' + submit + '»', detail, page=page):
            self.step('لم أرسل النموذج (بدون موافقة)', False)
            return False
        page.get_by_role('button', name=submit).first.click()
        self.wait(page, 3)
        self.step('أُرسل النموذج بعد موافقتك', page=page)
        return True

    def fasah_list(self, which):
        """Open FASAH (reusing the signed-in window) and show the import/export declaration list."""
        label = 'بيان التصدير' if which == 'export' else 'بيان الاستيراد'
        # Reuse an open FASAH window: closing it can end the FASAH session.
        page = next((p for p in self.context.pages if 'fasah.zatca.gov.sa' in p.url and not p.is_closed()), None)
        if page is None:
            page = self.open(FASAH)
        else:
            page.bring_to_front()
        self.keep.add(page)
        asked = False
        end = time.time() + self.login_wait()  # time for you to sign in yourself in this window
        start = time.time()
        while time.time() < end:
            self.wait(page, 3)
            self.fasah_unstick(page, start)
            if '/login' in page.url:
                if not asked:
                    self.step('فسح يطلب تسجيل الدخول: سجّل دخولك بنفسك في نافذة الجهاز (لن أكتب كلمة المرور أو الرمز). أنتظرك 10 دقائق.', False)
                    asked = True
                continue
            if page.get_by_text(label, exact=True).count():
                break
        else:
            raise ValueError('لم يكتمل تسجيل الدخول في فسح خلال ' + ('دقيقة (مهمة تلقائية)' if self.login_wait() < 600 else '10 دقائق'))
        try:
            decline = page.get_by_role('button', name='رفض', exact=True)
            if decline.count() and decline.first.is_visible():
                decline.first.click(timeout=5000)
        except Exception:
            pass
        for attempt in range(10):  # the home page keeps loading for a while after sign-in
            self.poll()
            try:
                if attempt in (3, 6):
                    # Left on a details window or another screen by the previous task: close it and reload FASAH home.
                    for name in ('إغلاق', 'اغلاق'):
                        close = page.get_by_text(name, exact=True)
                        if close.count() and close.first.is_visible():
                            close.first.click(timeout=5000)
                    page.keyboard.press('Escape')
                    page.goto(FASAH, wait_until='domcontentloaded', timeout=60000)
                    self.wait(page, 5)
                link = page.get_by_role('link', name=label, exact=True)
                if not (link.count() and link.first.is_visible()):
                    menu = page.get_by_text('البيان الجمركي و الفسح', exact=True)
                    if menu.count():
                        menu.first.click(timeout=8000)
                        self.wait(page, 2)
                link = page.get_by_role('link', name=label, exact=True)
                if link.count() and link.first.is_visible():
                    link.first.click(timeout=8000)
                    self.wait(page, 5)
                if self.list_rows(page):
                    self.step('فتحت قائمة ' + label, page=page)
                    return page
            except Stop:
                raise
            except Exception:
                pass
            self.wait(page, 4)
        raise ValueError('لم أجد قائمة «' + label + '» في فسح بعد الدخول')

    @staticmethod
    def list_rows(page):
        text = page.locator('main').inner_text()
        rows = []
        for part in re.split(r'\n(?=\d{14}\b)', text):
            m = re.match(r'^(\d{14})\s+(?:(\d{3,8})\s+)?(?:(\d{2}/\d{2}/\d{4})\s+)?(.*)$', ' '.join(part.split()))
            if m:
                details = re.sub(r'\s*(إظهار التفاصيل|تتبع مراحل البيان).*$', '', m.group(4))
                rows.append([m.group(1), m.group(2) or '', m.group(3) or '', details[:300]])
        return rows

    def filter_party(self, page, name, which):
        """FASAH filter panel: importer/exporter name (read-only filtering)."""
        page.get_by_text('تصفية', exact=True).first.click(timeout=8000)
        self.wait(page, 2)
        box = None
        for label in (('اسم المصدّر', 'اسم المصدر') if which == 'export' else ('اسم المستورد',)):
            for loc in (page.get_by_placeholder(label), page.get_by_role('textbox', name=label), page.get_by_label(label)):
                if loc.count():
                    box = loc.first
                    break
            if box is not None:
                break
        if box is None:
            # The export list has no name filter: read the pages and filter by name here instead.
            try:
                page.keyboard.press('Escape')
            except Exception:
                pass
            self.step('لا توجد خانة تصفية بالاسم في هذه القائمة؛ سأقرأ الصفحات وأصفّي بالاسم')
            return False
        box.fill(name)
        page.get_by_role('button', name='تطبيق الاختيارات').first.click(timeout=8000)
        self.wait(page, 5)
        self.step('صفّيت القائمة على: ' + name, page=page)
        return True

    def next_page(self, page, number):
        before = (self.list_rows(page) or [[None]])[0][0]
        target = page.locator('ul.pagination, nav, .pagination').get_by_text(str(number), exact=True)
        if not target.count():
            target = page.get_by_role('button', name=str(number), exact=True)
        if not target.count():
            return False
        target.last.click(timeout=8000)
        for _ in range(10):
            self.wait(page, 1.5)
            rows = self.list_rows(page)
            if rows and rows[0][0] != before:
                return True
        return False

    def collect(self, page, since=None, pages=3):
        rows, seen = [], set()
        for number in range(1, max(1, min(int(pages or 3), 20)) + 1):
            if number > 1 and not self.next_page(page, number):
                break
            fresh = [r for r in self.list_rows(page) if r[0] not in seen]
            seen.update(r[0] for r in fresh)
            rows += fresh
            if since and fresh:
                dates = [time.strptime(r[2], '%d/%m/%Y') for r in fresh if r[2]]
                if dates and min(dates) < time.strptime(since, '%Y-%m-%d'):
                    break
        if since:
            rows = [r for r in rows if not r[2] or time.strptime(r[2], '%d/%m/%Y') >= time.strptime(since, '%Y-%m-%d')]
        return rows

    def do_fasah_declarations(self):
        which = self.params.get('which', 'import')
        page = self.fasah_list(which)
        party = self.params.get('party')
        filtered = self.filter_party(page, party, which) if party else True
        rows = self.collect(page, self.params.get('since'), self.params.get('pages', 3) if filtered else 20)
        if party and not filtered:
            rows = [r for r in rows if party in r[3]]
        path = self.dir / f'fasah-{which}.csv'
        with open(path, 'w', newline='', encoding='utf-8-sig') as f:
            w = csv.writer(f)
            w.writerow(['رقم المرجع', 'رقم البيان', 'التاريخ', 'التفاصيل'])
            w.writerows(rows)
        self.step(f'قرأت {len(rows)} بيان (قراءة فقط)')
        return self.upload(path, page.url)

    AUTH_MENUS = ('التفاويض', 'تفويض المخلص', 'التفويضات')
    AUTH_LISTS = ('قائمة التفاويض', 'التفاويض المستلمة', 'التفاويض الواردة', 'استعراض التفاويض', 'تفاويض المخلص', 'إدارة التفاويض')

    def fasah_signed_in(self):
        """The signed-in FASAH window (the owner signs in himself; never a password or code from here)."""
        page = next((p for p in self.context.pages if 'fasah.zatca.gov.sa' in p.url and not p.is_closed()), None)
        if page is None:
            page = self.open(FASAH)
        else:
            page.bring_to_front()
        self.keep.add(page)
        asked = False
        end = time.time() + self.login_wait()
        start = time.time()
        while time.time() < end:
            self.wait(page, 3)
            self.fasah_unstick(page, start)
            if '/login' in page.url:
                if not asked:
                    self.step('فسح يطلب تسجيل الدخول: سجّل دخولك بنفسك في نافذة الجهاز (لن أكتب كلمة المرور أو الرمز). أنتظرك 10 دقائق.', False)
                    asked = True
                continue
            if page.get_by_text('البيان الجمركي و الفسح', exact=True).count() or page.get_by_text('التفاويض').count():
                return page
        raise ValueError('لم يكتمل تسجيل الدخول في فسح خلال ' + ('دقيقة (مهمة تلقائية)' if self.login_wait() < 600 else '10 دقائق'))

    def fasah_unstick(self, page, start):
        """15 Dec 2026: with the session expired, the broker page spins forever (isAuthenticated → 401) instead of going
        to the sign-in page, so the window never showed a login and every FASAH task failed. After 15 s of an empty
        page, the site root is opened: it goes to /ar/login/1.0/ where you sign in yourself."""
        try:
            if time.time() - start < 15 or '/login' in page.url or getattr(page, '_afaq_unstuck', False):
                return
            if not (page.evaluate("() => (document.body && document.body.innerText || '').trim().length") or 0):
                page._afaq_unstuck = True
                page.goto('https://fasah.zatca.gov.sa/', wait_until='domcontentloaded', timeout=60000)
                page.bring_to_front()
        except Exception:
            pass

    def click_text(self, page, names):
        for name in names:
            for loc in (page.get_by_role('link', name=name, exact=True), page.get_by_role('button', name=name, exact=True),
                        page.get_by_text(name, exact=True)):
                try:
                    for i in range(min(loc.count(), 4)):
                        if loc.nth(i).is_visible():
                            loc.nth(i).click(timeout=8000)
                            self.wait(page, 4)
                            return name
                except Stop:
                    raise
                except Exception:
                    continue
        return None

    AUTH_SHOW = ('عرض التفاويض', 'عرض', 'بحث')
    AUTH_PORTS = ('جدة', 'الرياض', 'الدمام')       # Afaq's ports; params «ports» overrides

    def port_picker(self, page):
        """FASAH shows the authorizations only after choosing a port (المنفذ) and pressing «عرض التفاويض»
        (ZATCA user guide). Returns (kind, locator, [option texts]) or None."""
        sel = page.locator('select')
        for i in range(min(sel.count(), 8)):
            try:
                opts = [o.strip() for o in sel.nth(i).locator('option').all_inner_texts() if o.strip()]
            except Exception:
                continue
            if any(re.search(r'ميناء|منفذ|مطار|جمرك|جدة|الدمام|الرياض', o) for o in opts):
                return 'native', sel.nth(i), opts
        for name in ('اختر المنفذ', 'المنفذ', 'اختيار المنفذ', 'اختر'):
            for loc in (page.get_by_role('combobox'), page.get_by_text(name, exact=True)):
                try:
                    if not loc.count() or not loc.first.is_visible():
                        continue
                    loc.first.click(timeout=6000)
                    self.wait(page, 2)
                    opts = [o.strip() for o in page.get_by_role('option').all_inner_texts() if o.strip()]
                    if not opts:
                        opts = [o.strip() for o in page.locator('li, .ng-option, mat-option').all_inner_texts()
                                if re.search(r'ميناء|منفذ|مطار|جمرك', o)]
                    page.keyboard.press('Escape')
                    if opts:
                        return 'custom', loc.first, opts
                except Stop:
                    raise
                except Exception:
                    continue
        return None

    def choose_port(self, page, picker, label):
        kind, loc, _ = picker
        if kind == 'native':
            loc.select_option(label=label, timeout=8000)
        else:
            loc.click(timeout=6000)
            self.wait(page, 1.5)
            opt = page.get_by_role('option', name=label, exact=True)
            (opt if opt.count() else page.get_by_text(label, exact=True)).first.click(timeout=6000)
        self.wait(page, 1.5)

    def read_pages(self, page, limit):
        body = page.locator('main') if page.locator('main').count() else page.locator('body')
        texts = [body.first.inner_text()]
        for number in range(2, max(2, min(limit, 30)) + 1):
            target = page.locator('ul.pagination, nav, .pagination').get_by_text(str(number), exact=True)
            if not target.count():
                break
            before = texts[-1][:300]
            target.last.click(timeout=8000)
            now = before
            for _ in range(8):
                self.wait(page, 1.5)
                now = body.first.inner_text()
                if now[:300] != before:
                    break
            texts.append(now)
        return texts

    def do_fasah_authorizations(self):
        """Read-only: the broker authorizations (importer, number, start/end, status) of each port Afaq works in."""
        page = self.fasah_signed_in()
        try:
            decline = page.get_by_role('button', name='رفض', exact=True)
            if decline.count() and decline.first.is_visible():
                decline.first.click(timeout=5000)
        except Exception:
            pass
        opened, picker = None, None
        for attempt in range(4):
            self.poll()
            menu = self.click_text(page, self.AUTH_MENUS)
            sub = self.click_text(page, self.AUTH_LISTS) or (self.click_text(page, ('التفاويض',)) if menu else None)
            opened = sub or menu
            picker = self.port_picker(page)
            if picker or (opened and re.search(r'\d{2}/\d{2}/\d{4}|\d{4}-\d{2}-\d{2}', page.locator('body').inner_text())):
                break
            if attempt == 1:
                page.goto(FASAH, wait_until='domcontentloaded', timeout=60000)
                self.wait(page, 5)
        limit = int(self.params.get('pages') or 10)
        texts = []
        if picker:
            options = picker[2]
            every = [o for o in options if re.search(r'الكل|جميع', o)]
            wanted = [w for w in (self.params.get('ports') or self.AUTH_PORTS)]
            ports = every[:1] or [o for o in options if any(w in o for w in wanted)] or \
                [o for o in options if not re.search(r'اختر|^-', o)][:12]
            self.step('صفحة التفاويض: أختار المنفذ ثم «عرض التفاويض» — ' + '، '.join(ports), page=page)
            for label in ports:
                self.poll()
                try:
                    self.choose_port(page, picker, label)
                    self.click_text(page, self.AUTH_SHOW)
                    self.wait(page, 4)
                    texts += ['المنفذ: ' + label + '\n' + t for t in self.read_pages(page, limit)]
                    self.step('قرأت تفاويض ' + label + ' (قراءة فقط)', page=page)
                except Stop:
                    raise
                except Exception as exc:
                    self.step('تعذر عرض تفاويض ' + label + ': ' + str(exc)[:80], False, page=page)
                picker = self.port_picker(page) or picker
        elif opened:
            texts = self.read_pages(page, limit)
            self.step('فتحت ' + opened + ' في فسح (قراءة فقط)', page=page)
        path = self.dir / 'fasah-authorizations.txt'
        found = bool(texts) and bool(re.search(r'\d{2}/\d{2}/\d{4}|\d{4}-\d{2}-\d{2}', '\n'.join(texts)))
        if not found:
            links = [t.strip() for t in page.locator('a, button').all_inner_texts() if t.strip()][:150]
            texts.append('\n[لم تظهر تواريخ تفاويض — الروابط والأزرار الظاهرة]\n' + '\n'.join(links))
        path.write_text(('\n\n----- صفحة -----\n\n'.join(texts)).strip(), encoding='utf-8')
        if not found:
            self.step('لم تظهر قائمة التفاويض (حفظت ما ظهر في الصفحة للمراجعة)', False, page=page)
            self.upload(path, page.url)
            raise ValueError('لم تظهر قائمة التفاويض في فسح بعد اختيار المنفذ؛ حفظت ما ظهر في الصفحة للمراجعة')
        self.step(f'قرأت {len(texts)} صفحة من التفاويض (قراءة فقط)')
        return self.upload(path, page.url)

    DETAIL_SECTIONS = ('معلومات البيان الأساسية', 'الفواتير', 'تفاصيل فاتورة البيان الجمركي',
                       'الفواتير المصدرة على البيان الجمركي من جميع الجهات', 'الأصناف')

    DETAIL_MARKERS = ('تفاصيل الطلب', 'ملخص الطلب', 'معلومات البيان الأساسية')

    def details_open(self, page, url, size):
        """The details screen is up: one of its titles shows, the address changed, or the page grew a lot."""
        try:
            for title in self.DETAIL_MARKERS:
                found = page.get_by_text(title, exact=True)
                if any(found.nth(i).is_visible() for i in range(min(found.count(), 5))):
                    return True
            return page.url.split('#')[0] != url.split('#')[0] or len(page.locator('body').inner_text()) > size + 400
        except Exception:
            return False

    def open_details(self, page, row, number):
        """Click «إظهار التفاصيل» of one row (read-only). Some rows keep it inside the row's actions menu.
        FASAH can take a long time to draw the details, so wait for it instead of clicking again (a second
        click or Escape on a slow screen used to close the very window that was loading)."""
        target = row.get_by_text('إظهار التفاصيل')
        url, clicked = page.url, False
        try:
            size = len(page.locator('body').inner_text())
        except Exception:
            size = 0
        for attempt in range(4):
            try:
                row.scroll_into_view_if_needed(timeout=5000)
                if attempt == 1:  # hidden inside the row menu: open the menu first
                    for toggle in (row.get_by_text('الإجراءات', exact=True), row.locator('[aria-haspopup], .dropdown-toggle, [data-toggle="dropdown"]')):
                        if toggle.count():
                            toggle.first.click(timeout=4000)
                            self.wait(page, 1)
                            break
                if attempt == 3:  # still hidden: fire the same click on the element itself
                    target.first.dispatch_event('click')
                else:
                    target.first.click(timeout=8000)
                clicked = True
            except Stop:
                raise
            except Exception:
                if self.details_open(page, url, size):
                    return
                if not clicked:
                    page.keyboard.press('Escape')
                self.wait(page, 2)
                continue
            for _ in range(10):  # up to ~20 seconds for a slow FASAH screen
                self.wait(page, 2)
                if self.details_open(page, url, size):
                    return
        if clicked:
            return  # the click went through but no known title showed: read what is on the screen
        try:
            seen = ' '.join(row.inner_text().split())[:200] + ' | ' + row.inner_html()[:500]
        except Exception:
            seen = ''
        raise ValueError('تعذر فتح تفاصيل البيان ' + number + ': ' + seen)

    def expand_details(self, page):
        """The details screen shows collapsed sections; open the invoice sections so their text can be read (read-only).
        Only these exact section titles are clicked — never «تقديم الطلب», «إلغاء البيان» or «إنشاء نسخة»."""
        before = len(page.locator('body').inner_text())
        scope = page  # stay inside the details window: the site menu may have links with the same words
        for css in ('[role="dialog"]', '.modal-content', '.modal', 'main'):
            box = page.locator(css).filter(has_text='معلومات البيان الأساسية')
            if box.count():
                scope = box.last
                break
        for title in self.DETAIL_SECTIONS:
            try:
                head = scope.get_by_text(title, exact=True)
                if head.count() and head.first.is_visible():
                    head.first.click(timeout=5000)
                    self.wait(page, 2)
            except Stop:
                raise
            except Exception:
                continue
        return len(page.locator('body').inner_text()) - before

    def do_fasah_details(self):
        """Open ONE declaration's details and save its text (read-only), for billing."""
        which, number = self.params.get('which', 'import'), str(self.params.get('number') or '')
        if not re.fullmatch(r'\d{3,8}', number):
            raise ValueError('رقم البيان غير صالح')
        page = self.fasah_list(which)
        if self.params.get('party'):
            self.filter_party(page, self.params['party'], which)
        for p in range(1, 31):
            if p > 1 and not self.next_page(page, p):
                break
            row = page.locator('tr', has_text=number)
            if row.count():
                self.open_details(page, row.last, number)  # .last = the innermost row when tables are nested
                tab = page.get_by_text('تفاصيل الطلب', exact=True)
                if tab.count():
                    tab.first.click(timeout=8000)
                    self.wait(page, 4)
                grown = self.expand_details(page)
                text = page.locator('body').inner_text()
                self.step(f'فتحت تفاصيل البيان {number} وأقسام الفواتير (+{max(grown, 0)} حرف)', page=page)
                close = page.get_by_text('إغلاق', exact=True)
                if close.count():
                    close.first.click(timeout=5000)
                path = self.dir / f'fasah-{number}.txt'
                path.write_text(text, encoding='utf-8')
                return self.upload(path, page.url)
        raise ValueError('لم أجد البيان ' + number + ' في القائمة')


    def do_fasah_copy(self):
        """Owner rule (Dec 2026, Mawaqid): «انسخ البيان السابق». Opens ONE earlier import declaration and clicks its
        «إنشاء نسخة» → «نعم»: FASAH makes a new DRAFT with the same page 1. Never clicks «تقديم» or «إلغاء البيان»."""
        number = str(self.params.get('number') or '')
        page = self.fasah_list('import')
        self.keep.add(page)
        row = self.find_row(page, number, 'import')
        self.open_details(page, row, number)
        self.wait(page, 2)
        btn = page.get_by_role('button', name='إنشاء نسخة', exact=True)
        if not btn.count():
            btn = page.get_by_text('إنشاء نسخة', exact=True)
        if not btn.count():
            raise ValueError('ما لقيت زر «إنشاء نسخة» في تفاصيل البيان ' + number)
        before = set(re.findall(r'\b(20\d{12})\b', page.locator('body').inner_text()))
        btn.first.click(timeout=8000)
        self.wait(page, 3)
        self.fd_confirm(page)
        new = ''
        for _ in range(10):
            self.wait(page, 2)
            text = page.locator('body').inner_text()
            m = re.search(r'رقمك المرجعي هو:\s*(\d{10,})', text)
            fresh = [x for x in re.findall(r'\b(20\d{12})\b', text) if x not in before]
            new = (m.group(1) if m else '') or (fresh[0] if fresh else '')
            if new:
                break
        out = {'source': number, 'draft': new}
        self.step(('✅ نسخت البيان ' + number + ' — المسودة الجديدة ' + new) if new else
                  ('⚠️ ضغطت «إنشاء نسخة» للبيان ' + number + ' لكن ما قرأت رقم المسودة الجديدة — شوفها في أعلى القائمة'), bool(new), page=page)
        path = self.dir / 'fasah_copy.txt'
        path.write_text(json.dumps(out, ensure_ascii=False), encoding='utf-8')
        self.upload(path)
        return bool(new)

    DO_CHECK_AREAS = ('محطة موانئ دبي جدة', 'محطة بوابة البحر الأحمر رقم 1')
    DO_CHECK_JS = r"""async ({number, area}) => {
      const S = ms => new Promise(r => setTimeout(r, ms));
      const vis = e => e && e.getClientRects().length;
      const modals = () => [...document.querySelectorAll('.modal.show,[role=dialog]')].filter(vis);
      const closeAll = async () => { for (const m of modals().reverse()) { const b = [...m.querySelectorAll('button')].find(b => ['إغلاق','اغلاق'].includes(b.innerText.trim())); if (b) { b.click(); await S(700); } } };
      const pick = async (label, text) => {
        const l = [...document.querySelectorAll('main label')].find(x => vis(x) && x.innerText.replace('*','').trim() === label);
        if (!l) return false;
        let p = l, vs = null; for (let k = 0; k < 5 && p && !vs; k++) { p = p.parentElement; vs = p && p.querySelector('.v-select'); }
        if (!vs) return false;
        if (!vs.classList.contains('vs--open')) { vs.querySelector('.vs__dropdown-toggle').dispatchEvent(new MouseEvent('mousedown', {bubbles: true})); await S(1300); }
        const o = [...vs.querySelectorAll('.vs__dropdown-option')].find(e => e.innerText.trim() === text);
        if (!o) { const s = vs.querySelector('.vs__search'); s && s.blur(); return false; }
        o.dispatchEvent(new MouseEvent('mousedown', {bubbles: true})); o.click(); await S(1300); return true;
      };
      await closeAll();
      const nb = [...document.querySelectorAll('main button')].find(b => vis(b) && b.innerText.trim() === 'حجز موعد شاحنة جديد');
      if (!nb) return {result: 'error', text: 'ما لقيت زر «حجز موعد شاحنة جديد»'};
      nb.click(); await S(5000);
      // «حدد المنفذ»: the port is chosen once per session (Jeddah Islamic Port)
      const pm = modals().find(m => /حدد المنفذ/.test(m.innerText));
      if (pm) {
        const vs = pm.querySelector('.v-select');
        vs.querySelector('.vs__dropdown-toggle').dispatchEvent(new MouseEvent('mousedown', {bubbles: true})); await S(2000);
        const o = [...vs.querySelectorAll('.vs__dropdown-option')].find(e => /جده الاسلامي|جدة الإسلامي/.test(e.innerText));
        if (!o) return {result: 'error', text: 'ما لقيت جمرك ميناء جدة في «حدد المنفذ»'};
        o.dispatchEvent(new MouseEvent('mousedown', {bubbles: true})); o.click(); await S(3000);
        await closeAll();
        const nb2 = [...document.querySelectorAll('main button')].find(b => vis(b) && b.innerText.trim() === 'حجز موعد شاحنة جديد');
        if (nb2) { nb2.click(); await S(5000); }
      }
      await closeAll();
      if (!await pick('الغرض', 'استيراد')) return {result: 'error', text: 'ما قدرت أختار «الغرض: استيراد»'};
      await S(2500);
      if (!await pick('المنطقة', area)) return {result: 'error', text: 'ما قدرت أختار المنطقة ' + area};
      await S(1000);
      await pick('الشحنة', 'حاويات');
      await pick('نقطة الإنطلاق', 'داخل المدينة');
      await S(800);
      const l = [...document.querySelectorAll('main label')].find(x => vis(x) && x.innerText.trim() === 'رقم البيان الجمركي');
      let p = l, inp = null; for (let k = 0; l && k < 5 && !inp; k++) { p = p.parentElement; inp = p.querySelector('input'); }
      if (!inp) return {result: 'error', text: 'ما لقيت خانة رقم البيان'};
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(inp, number);
      inp.dispatchEvent(new Event('input', {bubbles: true})); await S(500);
      [...document.querySelectorAll('main button')].find(b => vis(b) && b.innerText.trim() === 'بحث').click();
      for (let i = 0; i < 20; i++) {
        await S(1500);
        const slots = [...document.querySelectorAll('main table tbody tr')].filter(r => vis(r) && /SAR/.test(r.innerText));
        if (slots.length) return {result: 'linked', text: slots.slice(0, 3).map(r => r.innerText.replace(/\s+/g, ' ').trim()).join(' | ')};
        const m = modals().map(m => m.innerText.replace(/\s+/g, ' ').trim()).find(t => /تنبيه|لا يوجد|خطأ/.test(t));
        if (m) { await closeAll(); return {result: /إذن تسليم/.test(m) ? 'no_do' : 'other', text: m.slice(0, 200)}; }
      }
      return {result: 'other', text: 'ما ظهرت مواعيد ولا رسالة خلال 30 ثانية'};
    }"""

    ODEX = 'https://online.odexglobal.com'
    ODEX_ROWS_JS = """() => {
        const tables = [...document.querySelectorAll('table')];
        for (const t of tables) {
            const head = [...t.querySelectorAll('thead th, tr:first-child th')].map(x => x.innerText.replace(/\\s+/g, ' ').trim());
            if (!head.some(h => /Invoice Number/i.test(h))) continue;
            const idx = n => head.findIndex(h => new RegExp(n, 'i').test(h));
            const out = [];
            for (const tr of t.querySelectorAll('tbody tr')) {
                const td = [...tr.querySelectorAll('td')].map(x => x.innerText.replace(/\\s+/g, ' ').trim());
                if (td.length < 5) continue;
                const g = n => { const i = idx(n); return i >= 0 ? (td[i] || '') : ''; };
                out.push({number: g('Invoice Number'), bill: g('BL Number'), type: g('Invoice Type'), currency: g('CCY'),
                          amount: g('Amount'), paid: g('^Paid'), due: g('Due Date'), date: g('Invoice Date'),
                          customer: g('Customer'), sadad: g('SADAD'), confirmed: g('Confirmed')});
            }
            return out;
        }
        return [];
    }"""

    def odex_sign_in(self, page):
        """Owner 31 Dec 2026: the office signs in to ODeX itself with the account he saved in /settings/portals.
        The password goes only into ODeX's own password box; it is never logged, screenshotted or stored here."""
        if '/auth/login' not in page.url:
            return True
        creds = self.api.get(f'/api/runner/tasks/{self.id}/portal-login')
        user = page.locator('input[name="username"]').first
        pwd = page.locator('input[name="password"]').first
        user.fill(str(creds.get('username') or ''), timeout=15000)
        pwd.fill(str(creds.get('password') or ''), timeout=15000)
        creds = None
        page.locator('button[type="submit"]').first.click(timeout=15000)
        for _ in range(30):
            page.wait_for_timeout(1000)
            if '/auth/login' not in page.url:
                return True
            if page.locator('input[autocomplete="one-time-code"], input[name*="otp" i], input[placeholder*="OTP" i]').count():
                raise ValueError('تعذر الدخول: ODeX طلب رمز تحقق — يلزم دخول يدوي مرة')
            if page.locator('iframe[src*="captcha"], .g-recaptcha, [class*="captcha" i]').count():
                raise ValueError('تعذر الدخول: ODeX طلب التحقق «لست روبوت» — يلزم دخول يدوي مرة')
        raise ValueError('تعذر الدخول إلى ODeX بالحساب المحفوظ (تحقق من البريد وكلمة المرور في /settings/portals)')

    def do_odex_invoices(self):
        """سلطان (owner, 31 Dec 2026): sign in to ODeX, release each open bill's invoices («Get Invoice») and read the
        Invoice Dashboard (number, B/L, type, amount, paid, SADAD). Nothing is paid here — the owner pays."""
        bills = [str(b) for b in (self.params.get('bills') or [])][:15]
        page = next((p for p in self.context.pages if 'odexglobal.com' in (p.url or '') and not p.is_closed()), None)
        if page is None:
            page = self.open(self.ODEX + '/app')
        else:
            page.goto(self.ODEX + '/app', wait_until='domcontentloaded', timeout=60000)
        self.keep.add(page)
        self.wait(page, 5)
        self.odex_sign_in(page)
        self.step('دخلت ODeX ✅', True)
        page.goto(self.ODEX + '/payment', wait_until='domcontentloaded', timeout=60000)
        self.wait(page, 6)
        for bill in bills:
            self.poll()
            try:
                page.get_by_role('button', name='Get Invoice').first.click(timeout=10000)
                self.wait(page, 2)
                box = page.locator('[role="dialog"] input, .modal input').first
                box.fill(bill, timeout=8000)
                box.press('Enter')
                self.wait(page, 4)
                pick = page.locator('[role="dialog"] tbody tr input[type="checkbox"], .modal tbody tr input[type="checkbox"]')
                if pick.count():
                    for i in range(min(pick.count(), 10)):
                        try:
                            pick.nth(i).check(timeout=3000)
                        except Exception:
                            pass
                    page.locator('[role="dialog"] button, .modal button').filter(has_text='Get Invoice').last.click(timeout=8000)
                    self.wait(page, 5)
                    self.step(f'طلبت فاتورة البوليصة {bill} على ODeX', True)
                else:
                    self.step(f'البوليصة {bill}: لا توجد فاتورة جديدة للإصدار الآن', True)
                page.keyboard.press('Escape')
            except Stop:
                raise
            except Exception as exc:
                self.step(f'البوليصة {bill}: تعذر «Get Invoice» ({type(exc).__name__})', False)
                try:
                    page.keyboard.press('Escape')
                except Exception:
                    pass
        page.goto(self.ODEX + '/payment', wait_until='domcontentloaded', timeout=60000)
        self.wait(page, 8)
        rows = page.evaluate(self.ODEX_ROWS_JS) or []
        if bills:
            wanted = set(bills)
            rows = [r for r in rows if str(r.get('bill') or '').replace(' ', '').upper() in wanted] or rows[:20]
        self.step(f'قرأت {len(rows)} فاتورة من لوحة الفواتير', True)
        path = self.dir / 'odex_invoices.json'
        path.write_text(json.dumps(rows[:40], ensure_ascii=False), encoding='utf-8')
        return self.upload(path)

    def do_fasah_do_check(self):
        """سلطان (owner, 26 Dec 2026): «تأخير إذن التسليم تقصير مباشر — المفروض يتابع الفاتورة والسداد وربط الإذن».
        READ-ONLY proof that a delivery order is linked: on «حجز موعد شاحنة جديد» the declaration search lists slots only when
        FASAH has the D/O; otherwise it says «لا يوجد إذن تسليم للبوليصة المختارة». No slot is chosen, nothing is submitted."""
        numbers = [str(n) for n in (self.params.get('numbers') or [])][:15]
        page = self.fasah_signed_in()
        out = []
        for number in numbers:
            self.poll()
            row = {'number': number, 'result': 'error', 'terminal': '', 'text': ''}
            for area in self.DO_CHECK_AREAS:
                self.click_text(page, ('النقل و المنافذ',))
                if not self.click_text(page, ('الموانئ البحرية والميناء الجاف و جسر الملك فهد',)):
                    page.goto(FASAH, wait_until='domcontentloaded', timeout=60000)
                    self.wait(page, 6)
                    self.click_text(page, ('النقل و المنافذ',))
                    self.click_text(page, ('الموانئ البحرية والميناء الجاف و جسر الملك فهد',))
                self.wait(page, 4)
                try:
                    got = page.evaluate(self.DO_CHECK_JS, {'number': number, 'area': area}) or {}
                except Stop:
                    raise
                except Exception as exc:
                    got = {'result': 'error', 'text': str(exc)[:160]}
                if got.get('result') == 'linked':
                    row = {'number': number, 'result': 'linked', 'terminal': area, 'text': got.get('text', '')}
                    break
                if got.get('result') == 'no_do':
                    row = {'number': number, 'result': 'no_do', 'terminal': '', 'text': got.get('text', '')}
                    continue  # the same answer at both terminals: the D/O is not in FASAH
                if row['result'] != 'no_do':
                    row = {'number': number, 'result': got.get('result') or 'error', 'terminal': area, 'text': got.get('text', '')}
            out.append(row)
            mark = {'linked': '✅ مربوط', 'no_do': '❌ لا يوجد إذن تسليم'}.get(row['result'], '⚠️ ' + row['text'][:80])
            self.step(f'البيان {number}: {mark}' + (f' ({row["terminal"]})' if row['result'] == 'linked' else ''), row['result'] in ('linked', 'no_do'), page=page)
        path = self.dir / 'fasah_do_check.json'
        path.write_text(json.dumps(out, ensure_ascii=False), encoding='utf-8')
        return self.upload(path)

    def find_row(self, page, number, which):
        if self.params.get('party'):
            self.filter_party(page, self.params['party'], which)
        for p in range(1, 31):
            if p > 1 and not self.next_page(page, p):
                break
            row = page.locator('tr', has_text=number)
            if row.count():
                return row.first
        raise ValueError('لم أجد البيان ' + number + ' في القائمة')

    def do_fasah_release_notice(self):
        """Download the customs release notice (إشعار الفسح) PDF of ONE released declaration — read-only."""
        which, number = self.params.get('which', 'import'), str(self.params.get('number') or '')
        if not re.fullmatch(r'\d{3,8}', number):
            raise ValueError('رقم البيان غير صالح')
        page = self.fasah_list(which)
        row = self.find_row(page, number, which)
        if self.params.get('doc') == 'declaration':  # print the customs declaration itself (owner, 22 Nov 2026)
            labels = re.compile(r'(طباعة البيان|طباعة بيان|البيان الجمركي|عرض البيان|طباعة)')
        else:
            labels = re.compile(r'(طباعة إشعار الفسح|إشعار الفسح|اشعار الفسح|طباعة الإشعار|طباعة)')
        target = row.get_by_text(labels)
        if not target.count():
            row.get_by_text('إظهار التفاصيل').first.click(timeout=8000)
            self.wait(page, 4)
            target = page.get_by_role('button', name=labels)
            if not target.count():
                target = page.get_by_text(labels)
        if not target.count():
            self.step('لم أجد زر إشعار الفسح للبيان ' + number, False, page=page)
            raise ValueError('زر إشعار الفسح غير ظاهر (قد لا يكون البيان مفسوحًا بعد)')
        path = self.dir / (f'declaration-{number}.pdf' if self.params.get('doc') == 'declaration' else f'release-{number}.pdf')
        before = set(self.context.pages)
        try:
            with page.expect_download(timeout=45000) as info:
                target.first.click(timeout=8000)
            info.value.save_as(path)
        except Exception:
            # Some screens open the PDF in a new tab instead of downloading it: fetch that URL in the same session.
            pdf_url = None
            for other in self.context.pages:
                if other not in before and allowed(other.url, self.domains, self.loopback):
                    other.wait_for_load_state('domcontentloaded', timeout=30000)
                    pdf_url = other.url
                    break
            if not pdf_url:
                self.step('لم يبدأ تنزيل إشعار الفسح', False, page=page)
                raise ValueError('لم يبدأ تنزيل إشعار الفسح')
            body = self.context.request.get(pdf_url, timeout=60000).body()
            if not body.startswith(b'%PDF'):
                raise ValueError('الصفحة المفتوحة ليست ملف PDF')
            path.write_bytes(body)
        self.step('نزّلت إشعار الفسح للبيان ' + number)
        return self.upload(path, page.url)


SESSION_FILE = PROFILE.parent / 'fasah-session.json'
_last_refresh = [0.0]


def open_whatsapp(context):
    """Owner (14 Dec 2026): «أي صفحة تفتحها في جهاز العمل تنتقل لفسح، ما تلقى فرصة تربط واتساب». So WhatsApp Web gets
    its own tab next to FASAH at start (the FASAH tab is never touched), for the agent number's QR and the group reads."""
    try:
        if not any('web.whatsapp.com' in (p.url or '') for p in context.pages if not p.is_closed()):
            context.new_page().goto('https://web.whatsapp.com/', wait_until='domcontentloaded', timeout=60000)
            print('فتحت واتساب ويب في تبويب منفصل — امسح الرمز من جوال رقم الوكيل إن طُلب.', flush=True)
    except Exception as exc:
        print('تعذر فتح واتساب ويب:', str(exc)[:100], flush=True)


def keep_fasah_alive(context):
    """Owner (23-24 Nov 2026): FASAH signs out when idle; any activity keeps the session. Every call moves the mouse
    and taps Shift on the FASAH window (no click, nothing that changes anything); every 4 minutes it also makes one
    read-only request to the page it is on, so the server session is extended too, not only the screen timer."""
    refresh = time.time() - _last_refresh[0] > 240
    for page in list(context.pages):
        try:
            if page.is_closed() or 'fasah.zatca.gov.sa' not in page.url or '/login' in page.url:
                continue
            page.mouse.move(400 + int(time.time()) % 50, 300)
            page.mouse.move(420, 320 + int(time.time()) % 40)
            page.keyboard.press('Shift')
            page.evaluate("window.dispatchEvent(new Event('mousemove')); document.dispatchEvent(new Event('keydown'))")
            if refresh:
                page.evaluate("fetch(location.href, {credentials: 'include', cache: 'no-store'}).then(r => r.status).catch(() => 0)")
        except Exception:
            continue
    if refresh:
        _last_refresh[0] = time.time()


def save_fasah_session(context):
    """Before the browser closes (relaunch or self-update): keep FASAH cookies and session storage for the restart,
    so the owner does not have to sign in again. Stored only in this computer's profile folder."""
    try:
        state = {'saved': time.time(), 'cookies': [c for c in context.cookies() if 'zatca.gov.sa' in c.get('domain', '')],
                 'session': {}}
        for page in list(context.pages):
            if not page.is_closed() and 'fasah.zatca.gov.sa' in page.url and '/login' not in page.url:
                state['session'] = page.evaluate('JSON.stringify(Object.assign({}, sessionStorage))')
                state['url'] = page.url
                break
        SESSION_FILE.write_text(json.dumps(state), encoding='utf-8')
    except Exception as exc:
        print('تعذر حفظ جلسة فسح:', str(exc)[:100], flush=True)


def restore_fasah_session(context, max_age=1800):
    """After a restart: put the saved FASAH session back (only if saved in the last 30 minutes) and reopen FASAH."""
    try:
        state = json.loads(SESSION_FILE.read_text(encoding='utf-8'))
        if time.time() - float(state.get('saved', 0)) > max_age or not state.get('cookies'):
            return False
        context.add_cookies(state['cookies'])
        session = state.get('session') or '{}'
        context.add_init_script("""(() => { if (!location.host.includes('fasah.zatca.gov.sa')) return;
            try { const s = %s; for (const k in s) if (sessionStorage.getItem(k) === null) sessionStorage.setItem(k, s[k]); } catch (e) {} })();"""
                                % session)
        page = context.pages[0] if context.pages else context.new_page()
        page.goto(state.get('url') or 'https://fasah.zatca.gov.sa/', wait_until='domcontentloaded', timeout=60000)
        print('أعدت جلسة فسح بعد إعادة التشغيل.' if '/login' not in page.url else 'فسح يطلب تسجيل الدخول بعد إعادة التشغيل.', flush=True)
        return '/login' not in page.url
    except FileNotFoundError:
        return False
    except Exception as exc:
        print('تعذر استعادة جلسة فسح:', str(exc)[:100], flush=True)
        return False
    finally:
        try:
            SESSION_FILE.unlink()
        except Exception:
            pass


CDP_PORT = int(os.getenv('AFAQ_RUNNER_CDP_PORT') or 9333)
CHROME_PROFILE = PROFILE.parent / 'chrome-profile'


def find_chrome():
    """The normal Google Chrome installed on this computer (not Playwright's test browser)."""
    roots = [os.getenv('PROGRAMFILES'), os.getenv('PROGRAMFILES(X86)'), os.getenv('LOCALAPPDATA')]
    for root in roots:
        if root:
            path = pathlib.Path(root) / 'Google' / 'Chrome' / 'Application' / 'chrome.exe'
            if path.exists():
                return str(path)
    return None


def cdp_ready():
    try:
        return requests.get(f'http://127.0.0.1:{CDP_PORT}/json/version', timeout=2).ok
    except Exception:
        return False


def start_chrome():
    """FASAH's reCAPTCHA rejects a browser driven by automation (sign-in failed from 28 Nov 2026). So the runner opens
    the owner's normal Chrome with its own separate profile, the owner signs in there himself, and the runner only
    attaches to it (local port 127.0.0.1 only). The window stays open across runner restarts and self-updates, so the
    FASAH session is kept without saving cookies anywhere."""
    if cdp_ready():
        return True
    chrome = find_chrome()
    if not chrome:
        return False
    import subprocess
    CHROME_PROFILE.mkdir(parents=True, exist_ok=True)
    subprocess.Popen([chrome, f'--remote-debugging-port={CDP_PORT}', '--remote-debugging-address=127.0.0.1',
                      f'--user-data-dir={CHROME_PROFILE}', '--no-first-run', '--no-default-browser-check', FASAH],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(40):
        if cdp_ready():
            print('فُتح متصفح كروم العادي لفسح. سجّل الدخول فيه بنفسك مرة واحدة؛ يبقى مفتوحًا ولا يُغلق مع البرنامج.', flush=True)
            return True
        time.sleep(0.5)
    return False


def close_frozen_whatsapp():
    """30 Dec 2026: the WhatsApp Web tab froze at 10:02. Every restart attached to the same Chrome and hung on the same tab,
    so no group was read for hours. Chrome's own local address closes the tab without the page's help; the next start opens a
    new one. The FASAH tab and both sign-ins stay."""
    base, closed = f'http://127.0.0.1:{CDP_PORT}/json', 0
    try:
        for tab in requests.get(base + '/list', timeout=5).json():
            if tab.get('type') == 'page' and urlparse(tab.get('url') or '').hostname == 'web.whatsapp.com':
                closed += requests.get(base + '/close/' + str(tab['id']), timeout=5).ok
    except Exception as exc:
        print('Runner watchdog: could not close the WhatsApp tab:', type(exc).__name__, flush=True)
    return closed


RESTART_AFTER_UPDATE = 75
WATCHDOG_RESTART = 76
_BEAT = [time.time()]


def start_watchdog(limit=6 * 60):
    """Owner, 29 Dec 2026: the work computer went silent twice (15:57 and 19:03) — the loop hung in a browser call with no
    timeout, nothing was read from WhatsApp for hours. When the loop and the running task have not moved for 6 minutes
    (every wait of a task reports progress), the frozen WhatsApp tab is closed, the worker exits and the supervisor (start.cmd) starts it again."""
    import threading

    def watch():
        while True:
            time.sleep(30)
            if time.time() - _BEAT[0] > limit:
                print('Runner watchdog: no progress for ' + str(limit // 60) + ' minutes; restarting the worker.', flush=True)
                close_frozen_whatsapp()
                os._exit(WATCHDOG_RESTART)
    threading.Thread(target=watch, daemon=True).start()
SUPERVISED = 'AFAQ_RUNNER_SUPERVISED'


def supervise_windows_runner():
    """Keep start.cmd waiting on a stable parent, including across updates.

    Windows os.execv can return control to cmd while its replacement process
    starts (cmd then reaches PAUSE). A child exit code is a reliable handshake.
    The parent never claims tasks or controls the browser.
    """
    env = dict(os.environ)
    env[SUPERVISED] = '1'
    args = [sys.executable, os.path.abspath(__file__)] + sys.argv[1:]
    crashes = 0
    while True:
        began = time.monotonic()
        try:
            child = subprocess.Popen(args, env=env)
        except OSError as exc:
            print('Runner could not start:', type(exc).__name__, flush=True)
            return 1
        try:
            code = child.wait()
        except KeyboardInterrupt:
            # Console Ctrl+C is delivered to both processes; let the child exit cleanly.
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.terminate()
                child.wait()
            return 0
        if code == 0:
            return 0
        if code in (RESTART_AFTER_UPDATE, WATCHDOG_RESTART):
            print('Runner supervisor: restarting worker (' + ('update' if code == RESTART_AFTER_UPDATE else 'watchdog') + ').', flush=True)
            crashes = 0
            continue
        # A Windows control-C exit (including signed representation) is intentional.
        if code in (0xC000013A, -1073741510, 130):
            return 0
        crashes = 1 if time.monotonic() - began > 120 else crashes + 1
        if crashes >= 5:
            print('Runner stopped after repeated startup errors; inspect this window.', flush=True)
            return code
        print('Runner supervisor: worker exited; restarting in 10 seconds.', flush=True)
        time.sleep(10)


def self_update(api):
    """While idle: fetch the latest runner from the system; if it changed and compiles, replace this file and restart."""
    try:
        r = requests.get(api.base + '/agent-runner/client/afaq_runner.py', timeout=30)
        r.raise_for_status()
        new = r.content
        here = os.path.abspath(__file__)
        with open(here, 'rb') as f:
            if f.read() == new or b'def main()' not in new:
                return False
        compile(new, 'afaq_runner.py', 'exec')
        with open(here + '.new', 'wb') as f:
            f.write(new)
        os.replace(here + '.new', here)
        print('حُدّث برنامج الجهاز تلقائيًا؛ يعاد تشغيله الآن (قد يطلب فسح تسجيل الدخول مرة أخرى).', flush=True)
        return True
    except Exception as exc:
        print('تعذر فحص التحديث:', str(exc)[:100], flush=True)
        return False


def run_one(api, got, context):
    task = Task(api, got['task'], got.get('allowed_domains') or [], context, got.get('allow_http_loopback', False))
    status, result = 'failed', {}
    try:
        status = 'done' if task.run() else 'failed'
        if status == 'done' and isinstance(getattr(task, 'result_data', None), dict):
            result = dict(task.result_data)
    except Stop:
        status, result = 'stopped', {'note': 'أوقفت'}
    except Exception as exc:
        msg = 'تعذر إكمال مهمة سابر؛ راجع الشاشة على الجهاز دون إعادة تلقائية.' if task.kind.startswith('saber_') else str(exc)[:300]
        result = {'error': msg}
        try:
            task.step('توقفت المهمة: ' + msg[:200], False)
        except Exception:
            pass
    try:
        return api.post(f'/api/runner/tasks/{task.id}/finish', {'status': status, 'result': result})['status']
    except (requests.RequestException, ValueError) as exc:
        # 17 Dec 2026: only HTTPError was caught, so a network drop while finishing a task ended the whole program.
        print('تعذر تسجيل نهاية المهمة:', str(exc)[:120], flush=True)
        return status


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--reset', action='store_true', help='remove the stored device token')
    parser.add_argument('--once', action='store_true', help='run at most one task then exit (testing)')
    parser.add_argument('--headless', action='store_true')
    args = parser.parse_args()
    if args.reset:
        reset_token()
        print('حُذف رمز الجهاز من خزنة ويندوز.')
        return
    api = Api(load_server(), os.getenv('AFAQ_RUNNER_TOKEN_FOR_TESTS') or load_token())
    PROFILE.mkdir(parents=True, exist_ok=True)
    from playwright.sync_api import sync_playwright
    print('جهاز آفاق طويق يعمل. للإيقاف الكامل: Ctrl+C', flush=True)
    with sync_playwright() as pw:
        kwargs = dict(user_data_dir=str(PROFILE), headless=args.headless, accept_downloads=True, locale='ar-SA', chromium_sandbox=True)

        cdp = {'browser': None}

        def launch():
            if not args.headless and os.getenv('AFAQ_RUNNER_AUTOMATED') != '1' and start_chrome():
                try:
                    browser = pw.chromium.connect_over_cdp(f'http://127.0.0.1:{CDP_PORT}')
                    cdp['browser'] = browser
                    ctx = browser.contexts[0] if browser.contexts else browser.new_context()
                    if not any('fasah.zatca.gov.sa' in p.url for p in ctx.pages):
                        (ctx.pages[0] if ctx.pages else ctx.new_page()).goto(FASAH, wait_until='domcontentloaded', timeout=60000)
                    open_whatsapp(ctx)
                    return ctx
                except Exception as exc:
                    print('تعذر الاتصال بكروم العادي؛ أستخدم المتصفح الآلي:', str(exc)[:100], flush=True)
            cdp['browser'] = None
            try:
                return pw.chromium.launch_persistent_context(channel='chrome', **kwargs)
            except Exception:
                return pw.chromium.launch_persistent_context(**kwargs)

        def shut(ctx):
            # Attached to the normal Chrome: only disconnect, the window and the FASAH session stay.
            if cdp['browser'] is not None:
                cdp['browser'].close()
                cdp['browser'] = None
            else:
                save_fasah_session(ctx)
                ctx.close()

        def alive(ctx):
            # The browser window can be closed by hand (or by a second copy of this program): then EVERY task failed
            # with «Target page, context or browser has been closed» (owner, 23 Nov 2026). Check before each task.
            if cdp['browser'] is not None:  # attached Chrome: no probe tab flashing in the owner's window
                try:
                    return cdp['browser'].is_connected() and bool(ctx.pages) and cdp_ready()
                except Exception:
                    return False
            try:
                probe = ctx.new_page()
                probe.close()
                return True
            except Exception:
                return False
        if os.getenv(SUPERVISED) == '1':
            start_watchdog()  # before attaching: that can hang on a frozen tab too
        context = launch()
        if cdp['browser'] is None:
            restore_fasah_session(context)
            open_whatsapp(context)
        last_check = last_ping = time.time()
        while True:
            _BEAT[0] = time.time()
            try:
                got = api.post('/api/runner/claim')
            except Exception as exc:
                print('تعذر الاتصال بالنظام:', str(exc)[:120], flush=True)
                time.sleep(30)
                continue
            if got.get('task'):
                if not alive(context):
                    print('نافذة المتصفح مغلقة — أعيد فتحها (قد يطلب فسح تسجيل الدخول).', flush=True)
                    try:
                        shut(context)
                    except Exception:
                        pass
                    try:
                        context = launch()
                        if cdp['browser'] is None:
                            restore_fasah_session(context)
                    except Exception as exc:  # run_one below reports the task as failed; the next one tries again
                        print('تعذر فتح المتصفح:', str(exc)[:120], flush=True)
                print('انتهت المهمة:', run_one(api, got, context), flush=True)
                # 25 Dec 2026: a queue that never empties must not block updates forever.
                if time.time() - last_check > 15 * 60:
                    last_check = time.time()
                    if self_update(api):
                        try:
                            shut(context)
                        except Exception as exc:
                            print('Runner: browser cleanup before restart:', type(exc).__name__, flush=True)
                        if os.name == 'nt' and os.getenv(SUPERVISED) == '1':
                            return RESTART_AFTER_UPDATE
                        os.execv(sys.executable, [sys.executable, os.path.abspath(__file__)] + sys.argv[1:])
                if time.time() - last_ping > 50:  # long task runs: keep FASAH alive between tasks too
                    last_ping = time.time()
                    keep_fasah_alive(context)
                if args.once:
                    break
            elif args.once:
                break
            else:
                if time.time() - last_ping > 50:
                    last_ping = time.time()
                    keep_fasah_alive(context)
                if time.time() - last_check > 15 * 60:
                    last_check = time.time()
                    if self_update(api):
                        try:
                            shut(context)
                        except Exception as exc:
                            print('Runner: browser cleanup before restart:', type(exc).__name__, flush=True)
                        if os.name == 'nt' and os.getenv(SUPERVISED) == '1':
                            return RESTART_AFTER_UPDATE
                        os.execv(sys.executable, [sys.executable, os.path.abspath(__file__)] + sys.argv[1:])
                time.sleep(10)
        shut(context)


if __name__ == '__main__':
    try:
        # Keep the desktop shortcut alive while the worker restarts on Windows.
        if (os.name == 'nt' and os.getenv(SUPERVISED) != '1'
                and os.getenv('AFAQ_RUNNER_AUTOMATED') != '1'
                and not any(arg in sys.argv for arg in ('--reset', '--once', '--headless'))):
            sys.exit(supervise_windows_runner())
        sys.exit(main() or 0)
    except KeyboardInterrupt:
        sys.exit(0)
