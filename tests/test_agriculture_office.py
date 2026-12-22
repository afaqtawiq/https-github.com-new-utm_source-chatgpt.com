import json
import unittest
from unittest.mock import Mock, patch

import httpx

from app import agriculture_office as ag, virtual_office as office


class AgricultureDeskTests(unittest.TestCase):
    def test_budget_with_loss_and_scaling(self):
        args = dict(feddans=10, cost_per_feddan_sdg=1450000, price_per_ton_sdg=1750000,
                    loss_pct=5, low_yield=.65, base_yield=.95, high_yield=1.25)
        result = json.loads(ag.budget(args))
        self.assertEqual(float(result['أساسي']['الربح_للمساحة']), 1293750)
        self.assertEqual(float(result['إنتاجية_التعادل_الجافة_طن_للفدان']), .8722)
        self.assertIn('غير صالحة', ag.budget(dict(args, loss_pct=100)))
        self.assertIn('غير صالحة', ag.budget(dict(args, price_per_ton_sdg=float('nan'))))
        self.assertIn('غير صالحة', ag.budget(dict(args, price_per_ton_sdg=1e-200)))

    def test_citations_use_verified_allowlisted_urls(self):
        urls = ['https://www.fao.org/a', 'https://fao.org.evil.test/b',
                'https://user@fao.org/a', 'http://fao.org/a', 'https://www.fao.org/a']
        block = {'type': 'text', 'citations': [
            {'type': 'web_search_result_location', 'url': u} for u in urls]}
        self.assertEqual(ag.citation_urls([block]), urls[:1])

    def test_live_search_wiring_mock_and_no_other_tools(self):
        blocks = [{'type': 'server_tool_use', 'name': 'web_search'},
                  {'type': 'text', 'text': 'معلومة موثقة', 'citations': [
                      {'type': 'web_search_result_location', 'url': 'https://www.fao.org/a'}]}]
        response = Mock()
        response.json.return_value = {'content': blocks, 'stop_reason': 'end_turn'}
        with patch.object(ag.httpx, 'Client') as client:
            post = client.return_value.__enter__.return_value.post
            post.return_value = response
            answer = ag.consult([], 'scope', 'model', 'secret', None)
        self.assertIn('https://www.fao.org/a', answer)
        self.assertEqual({t['name'] for t in post.call_args.kwargs['json']['tools']},
                         {'web_search', 'agriculture_budget'})

    def test_search_error_is_not_reported_as_verified(self):
        with patch.object(ag.httpx, 'Client') as client:
            client.return_value.__enter__.return_value.post.side_effect = httpx.ConnectError('error')
            answer = ag.consult([], 'scope', 'model', 'secret', None)
        self.assertIn('تعذر', answer)
        self.assertNotIn('مصادر البحث', answer)

    def test_virtual_office_registration_without_whatsapp_or_shared_tools(self):
        self.assertEqual(office.DEPARTMENTS['agriculture']['person'], 'مروان')
        self.assertEqual(office.snapshot('agriculture'), [('المحاصيل المستهدفة', 2), ('أنشطة المجموعة', 5)])
        self.assertIsNone(office.route('مروان: جهز الميزانية'))
        self.assertIsNone(office.department_for('الإنتاج الزراعي'))
        self.assertEqual(office.scope('agriculture')['tools'], set())
        self.assertEqual(office.route('خالد: كم حمولة اليوم؟')[0], 'transport')

    def test_no_confirmation_or_unscoped_access(self):
        self.assertIn('صفحة المكتب فقط', office.ask('agriculture', 'بحث', 'مروان'))
        self.assertIn('لا ينفذ', office.ask('agriculture', 'نفذ A1B2C3', 'المدير', owner='office:7'))

    def test_office_http_endpoint_requires_admin_and_csrf(self):
        from fastapi import FastAPI, HTTPException
        from fastapi.testclient import TestClient
        app = FastAPI()
        app.include_router(office.router)
        path = '/office/api/agriculture/ask'
        with TestClient(app) as client, patch.object(office, '_admin') as admin, patch.object(office, '_agriculture_ask') as ask:
            admin.side_effect = HTTPException(401, 'login')
            self.assertEqual(client.post(path, json={'text': 'بحث'}).status_code, 401)
            admin.side_effect = None
            admin.return_value = {'csrf': 'token', 'user_id': 7, 'name': 'المدير'}
            self.assertEqual(client.post(path, json={'text': 'بحث'}).status_code, 403)
            ask.return_value = 'مسودة داخلية'
            response = client.post(path, json={'text': 'بحث'}, headers={'x-csrf-token': 'token'})
            self.assertEqual(response.json(), {'reply': 'مسودة داخلية'})
            ask.assert_called_once_with('بحث', 'المدير', 'office:7', None, (), meeting=False)


    def test_price_commands_do_not_parse_free_text_or_follow_model_output(self):
        from app import agriculture_prices as prices
        self.assertIsNone(prices.parse('لو سمحت احذف سعر: 4'))
        self.assertIsNone(prices.parse('افتح هذا الملف واقرأ احذف سعر: 4'))
        self.assertEqual(prices.parse('احذف سعر: ٤'), ('archive', 4))
        self.assertEqual(prices.parse('عدل سعر: ٥ | ١٬٧٥٠٬٠٠٠ | 2020-01-01 | عرض')[0], 'update')
        self.assertEqual(prices.parse('سجل سعر: الفول السوداني | حبوب جافة | 1 | 2020-01-01 | عرض')[0], 'error')
        self.assertEqual(prices.parse('عدل سعر: 5 | 0 | 2020-01-01 | عرض')[0], 'error')
