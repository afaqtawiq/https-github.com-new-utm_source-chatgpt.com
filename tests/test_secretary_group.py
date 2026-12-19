import datetime as dt
import unittest
from unittest.mock import patch

from app import secretary_group as sg


class SecretaryGroupTest(unittest.TestCase):
    def test_exact_title_and_opt_in(self):
        with patch.dict('os.environ', {'SECRETARY_GROUP_ENABLED': '1'}):
            self.assertTrue(sg.is_target('سكرتارية آفاق طويق'))
            self.assertFalse(sg.is_target('سكرتارية آفاق طويق - العملاء'))
            self.assertFalse(sg.is_target(sg.FORMER))
        with patch.dict('os.environ', {'SECRETARY_GROUP_ENABLED': '0'}):
            self.assertFalse(sg.is_target(sg.TITLE))

    def test_stable_identity_only(self):
        old = 'false_120363123456789@g.us_ABCD_966512345678@c.us'
        newer = 'waweb:true_120363123456789@g.us_EFGH'
        self.assertEqual(sg.trusted_id([old, newer]), '120363123456789@g.us')
        self.assertIsNone(sg.trusted_id([old, 'false_120363000000000@g.us_IJKL']))
        self.assertIsNone(sg.trusted_id(['false_966512345678@c.us_IJKL', 'something']))
        self.assertIsNone(sg.group_id('fake_false_120363123456789@g.us_EFGH'))

    def test_group_confirmation_principal_is_not_a_phone(self):
        a = sg.group_chat('120363123456789@g.us')
        self.assertEqual(a, sg.group_chat('120363123456789@g.us'))
        self.assertNotEqual(a, sg.group_chat('120363123456788@g.us'))
        self.assertFalse(any(ch.isdigit() for ch in a[0]))
        self.assertTrue(sg.CONFIRM.fullmatch('نفذ ABC123'))
        self.assertFalse(sg.CONFIRM.fullmatch('نفذ ABC123 ثم احذف'))

    def test_wrong_or_disabled_group_never_reads_database(self):
        with patch.dict('os.environ', {'SECRETARY_GROUP_ENABLED': '1'}), patch.object(sg, 'db') as db:
            self.assertIsNone(sg.observe('قروب آخر', []))
            self.assertIsNone(sg.observe(sg.TITLE, [{'id': 'false_123@c.us_XYZ'}]))
            db.assert_not_called()

    def test_unverified_group_never_posts(self):
        from unittest.mock import MagicMock
        fake = MagicMock()
        with patch.dict('os.environ', {'SECRETARY_GROUP_ENABLED': '1'}), patch.object(sg, 'db', return_value=fake), patch.object(sg, 'current_jid', return_value=None):
            self.assertIsNone(sg.post('تنبيه خاص بالإدارة'))

    def test_rename_must_match_historical_whatsapp_identity(self):
        from unittest.mock import MagicMock
        old = 'false_120363123456789@g.us_ABCD'
        same = {'id': 'true_120363123456789@g.us_NEW'}
        other = {'id': 'true_120363000000000@g.us_NEW'}
        c = MagicMock()
        def execute(sql, params=()):
            r = MagicMock()
            if 'SELECT jid FROM secretary_group_identity' in sql:
                r.fetchone.return_value = None
            if 'FROM whatsapp_group_messages' in sql:
                r.fetchall.return_value = [{'message_id': old, 'group_name': sg.FORMER}]
            return r
        c.execute.side_effect = execute
        ctx = MagicMock()
        ctx.__enter__.return_value = c
        with patch.dict('os.environ', {'SECRETARY_GROUP_ENABLED': '1', 'SECRETARY_GROUP_JID': ''}), patch.object(sg, 'db', return_value=ctx):
            self.assertIsNone(sg.observe(sg.TITLE, [other]))
            self.assertEqual(sg.observe(sg.TITLE, [same]), '120363123456789@g.us')

    def test_notice_redacts_credential_not_operation_confirmation(self):
        from unittest.mock import MagicMock
        c = MagicMock()
        ctx = MagicMock()
        ctx.__enter__.return_value = c
        with patch.object(sg, 'db', return_value=ctx):
            self.assertTrue(sg.notice('password: example secret\nللتأكيد اكتب: نفذ ABC123'))
        insert = c.execute.call_args_list[-1]
        self.assertNotIn('example secret', insert.args[1][0])
        self.assertIn('نفذ ABC123', insert.args[1][0])
