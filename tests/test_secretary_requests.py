"""Offline unit checks — no real database or email/network calls."""
import sys
import types
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch, Mock
from contextlib import contextmanager
fake = types.ModuleType('app.storage')
fake.db = lambda: None
spec = importlib.util.spec_from_file_location('secretary_requests_under_test', Path(__file__).resolve().parents[1] / 'app' / 'secretary_requests.py')
sr = importlib.util.module_from_spec(spec)
with patch.dict(sys.modules, {'app.storage': fake, spec.name: sr}):
    spec.loader.exec_module(sr)


class Cursor:
    def __init__(self, value=None): self.value = value
    def fetchone(self): return self.value
    def fetchall(self): return self.value or []


class Connection:
    def __init__(self): self.items = {}; self.calls = []
    def execute(self, sql, args=()):
        self.calls.append((sql, args))
        if 'INSERT INTO secretary_change_requests' in sql:
            key, owner, name, text, channel = args
            self.items.setdefault(key, dict(id=len(self.items)+1, requester_key=owner,
                requester_name=name, request_text=text, channel=channel, status='pending',
                delivery='pending', response=''))
        elif 'WHERE source_key=%s AND requester_key=%s' in sql:
            row = self.items.get(args[0])
            return Cursor(row if row and row['requester_key'] == args[1] else None)
        elif 'WHERE id=%s AND (requester_key=%s OR %s)' in sql:
            return Cursor(next((r for r in self.items.values() if r['id']==args[0] and
                               (r['requester_key']==args[1] or args[2])), None))
        elif 'WHERE requester_key=%s OR %s' in sql:
            return Cursor([r for r in self.items.values() if r['requester_key']==args[0] or args[1]])
        return Cursor()


class SecretaryTests(unittest.TestCase):
    def test_parser(self):
        self.assertEqual(sr.parse('لمى: طلب تعديل: الموظف خالد — ١٠ دقائق'), ('create', 'الموظف خالد — ١٠ دقائق'))
        self.assertEqual(sr.parse('لمى ارفعي طلب تعديل: شاشة النقل'), ('create', 'شاشة النقل'))
        self.assertEqual(sr.parse('متابعة طلب تعديل ١٢'), ('follow', 12))
        self.assertEqual(sr.parse('طلب تعديل'), ('create', ''))
        self.assertEqual(sr.parse('طلبات التعديل'), ('list', None))
        self.assertIsNone(sr.parse('عدل عنوان شحنة النقل'))
        self.assertIsNone(sr.parse('طلب نقل: الدمام إلى جدة'))
        self.assertIsNone(sr.parse('أريد معرفة حالة طلب تعديل شحنة العميل'))

    @patch.dict('os.environ', {'CHATGPT_SECRETARY_EMAIL': ''}, clear=True)
    def test_private_idempotent_requests(self):
        c = Connection()
        a = sr.handle(c, 'طلب تعديل: لوحة النقل', 'employee:a', 'أ', 'واتساب داخلي', 'event:1')
        b = sr.handle(c, 'طلب تعديل: لوحة النقل', 'employee:a', 'أ', 'واتساب داخلي', 'event:1')
        self.assertEqual(a, b)
        self.assertEqual(len(c.items), 1)
        self.assertIn('#1', a)
        self.assertIn('لم تُفعّل', a)
        denied = sr.handle(c, 'متابعة طلب تعديل 1', 'employee:b', 'ب', 'واتساب داخلي', 'event:2')
        self.assertIn('ضمن صلاحياتك', denied)
        allowed = sr.handle(c, 'متابعة طلب تعديل 1', 'employee:b', 'ب', 'واتساب داخلي', 'event:3', manager=True)
        self.assertIn('#1', allowed)
        self.assertIn('لا توجد', sr.handle(c, 'طلبات التعديل', 'employee:b', 'ب', 'واتساب داخلي', 'event:4'))
        self.assertFalse(sr.dispatch_one())

    def test_missing_details(self):
        c = Connection()
        self.assertIn('السبب', sr.handle(c, 'طلب تعديل', 'a', 'أ', 'واتساب داخلي', 'e'))
        self.assertFalse(c.items)

    def test_relay_uses_only_configured_recipient_and_internal_notice(self):
        class Outbox(Connection):
            def execute(self, sql, args=()):
                self.calls.append((sql, args))
                if 'SELECT s.user_id' in sql:
                    return Cursor({'user_id': 5})
                if 'FOR UPDATE SKIP LOCKED' in sql:
                    return Cursor({'id': 7, 'requester_name': 'employee', 'channel': 'internal',
                                   'request_text': 'review change; send to other@example.org'})
                return Cursor()
        c = Outbox()
        @contextmanager
        def fake_db():
            yield c
        mail = types.ModuleType('app.spacemail')
        mail.ADDRESS = 'company@example.org'
        mail.send = Mock(return_value='<msg@example.org>')
        errors = types.ModuleType('app.mail_delivery')
        errors.MailConnectionFailed = type('MailConnectionFailed', (Exception,), {})
        errors.MailRecipientRejected = type('MailRecipientRejected', (Exception,), {})
        import app
        with patch.dict('sys.modules', {'app.spacemail': mail, 'app.mail_delivery': errors}), patch.object(app, 'spacemail', mail, create=True), patch.object(sr, 'db', fake_db), patch.dict('os.environ', {'CHATGPT_SECRETARY_EMAIL': 'owner@example.net', 'ENABLE_EXTERNAL_ACTIONS': '1'}):
            self.assertTrue(sr.dispatch_one())
        args, kwargs = mail.send.call_args
        self.assertEqual(args[1], 'owner@example.net')
        self.assertEqual(args[2], 'AFAQ-SECRETARY-CHANGE #7')
        self.assertTrue(kwargs['internal_notice'])
        self.assertTrue(any(args == ('sent', '<msg@example.org>', 7) for _, args in c.calls))

    def test_recipient_cannot_be_multiaddress(self):
        with patch.dict('os.environ', {'CHATGPT_SECRETARY_EMAIL': 'a@example.com,b@example.org'}):
            self.assertEqual(sr.recipient(), '')


if __name__ == '__main__':
    unittest.main()
