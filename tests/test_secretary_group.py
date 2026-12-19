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
