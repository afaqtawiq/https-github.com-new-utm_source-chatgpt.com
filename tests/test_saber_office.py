"""Offline SABER intake, safe preparation, routing, and issuance checklist."""
import unittest
import os
from unittest.mock import Mock, patch

from app import saber_office as so


class TestSaberWorkbench(unittest.TestCase):
    def setUp(self):
        self.c = Mock()
        self.args = dict(action='prepare', case_reference='SAB-001', importer_name='شركة اختبار',
                         invoice_number='INV-001', submission_type='shipment_certificate',
                         source_reference='sd:17')
        self.doc = dict(filename='invoice.pdf', data=b'%PDF-fake test')
        self.c.execute.return_value.fetchone.side_effect = [self.doc, None, dict(id=42)]

    def test_unverified_user_never_reads_or_writes(self):
        self.assertIn('الموثق', so.workbench(self.c, self.args, manager=False))
        self.c.execute.assert_not_called()

    def test_missing_invoice_does_not_create(self):
        self.args.pop('invoice_number')
        self.assertIn('لم أنشئ', so.workbench(self.c, self.args, manager=True, actor_id=1))
        self.c.execute.assert_not_called()

    def test_fake_reference_does_not_create(self):
        self.args['source_reference'] = 'https://example.com/file.pdf'
        self.assertIn('لم أنشئ', so.workbench(self.c, self.args, manager=True, actor_id=1))
        self.c.execute.assert_not_called()

    def test_reference_not_found(self):
        self.c.execute.return_value.fetchone.side_effect = [None]
        self.assertIn('لم أنشئ', so.workbench(self.c, self.args, manager=True, actor_id=1))
        self.assertEqual(self.c.execute.call_count, 1)

    def test_real_source_draft_only_and_original_saved(self):
        out = so.workbench(self.c, self.args, manager=True, actor_id=1)
        self.assertIn('/saber/42', out)
        self.assertIn('لم تُصدر', out)
        self.assertIn(" 'draft'".strip(), self.c.execute.call_args_list[-2].args[0])
        self.assertIn('INSERT INTO saber_documents', self.c.execute.call_args_list[-1].args[0])
        self.assertIn(self.doc['data'], self.c.execute.call_args_list[-1].args[1])
        sql = '\n'.join(x.args[0] for x in self.c.execute.call_args_list)
        self.assertNotIn("status='issued'", sql)
        self.assertNotIn('UPDATE saber_cases', sql)

    def test_duplicate_document_no_new_draft(self):
        self.c.execute.return_value.fetchone.side_effect = [self.doc, dict(id=12, case_reference='SAB-001',
            importer_name=self.args['importer_name'], invoice_number='INV-001', submission_type='shipment_certificate')]
        self.assertIn('لم أكرر', so.workbench(self.c, self.args, manager=True, actor_id=1))
        self.assertFalse(any('INSERT' in x.args[0] for x in self.c.execute.call_args_list))

    def test_issuance_checklist(self):
        plan = '\n'.join(so.issuance_steps(dict(status='draft'), ['الفاتورة التجارية']))
        self.assertIn('أوقفي التقديم', plan)
        self.assertIn('جهة المطابقة', plan)
        self.assertIn('المستخدم المخول', plan)
        self.assertIn('https://saber.sa/', plan)
        issued = '\n'.join(so.issuance_steps(dict(status='issued'), []))
        self.assertIn('ليست تحققًا مستقلًا', issued)

    def test_approved_still_needs_authorized_user(self):
        plan = '\n'.join(so.issuance_steps(dict(status='approved'), []))
        self.assertIn('معتمد داخليًا', plan)


class TestSaberRouting(unittest.TestCase):
    def test_certificate_goes_to_sara_and_other_requests_stay_with_departments(self):
        from app import group_dispatch as gd
        with patch.dict(os.environ, {'ANTHROPIC_API_KEY': ''}):
            self.assertEqual(gd.classify('اصدار شهادة سابر', []), 'saber')
            self.assertEqual(gd.classify('', [{'document_kind': 'saber_certificate'}]), 'saber')
            self.assertEqual(gd.classify('سداد رسوم سابر', []), 'finance')
            self.assertEqual(gd.classify('إدخال البيان في فسح', [{'document_kind': 'saber_certificate'}]), 'clearance')
            self.assertEqual(gd.classify('طلب نقل شحنة', []), 'transport')
            self.assertEqual(gd.classify('كشف حساب', []), 'finance')

    def test_mixed_team_bundle_keeps_shipping_and_clearance(self):
        from app.office_inbox import dispatch_departments
        cert = {'document_kind': 'saber_certificate'}
        bill = {'file': 'bill of lading.pdf', 'container': 'TEST001'}
        self.assertEqual(dispatch_departments('saber', True, '', [cert, bill]),
                         ['containers', 'saber', 'clearance'])
        self.assertEqual(dispatch_departments('clearance', True, '', [bill]), ['containers','clearance'])
        self.assertEqual(dispatch_departments('saber', True, '', [cert]), ['saber'])
        self.assertEqual(dispatch_departments('finance', True, 'سداد', [cert, bill]), ['finance'])

    def test_staff_address_matches(self):
        from app import virtual_office as vo
        self.assertEqual(vo.route('سارة: جهزي شهادة سابر')[0], 'saber')
        self.assertEqual(vo.route('سارة اصدري شهادة سابر')[0], 'saber')
        self.assertEqual(vo.route('فيصل: تابع الفسح')[0], 'clearance')
        self.assertEqual(vo.route('نورة: كشف حساب')[0], 'finance')


if __name__ == '__main__':
    unittest.main()
