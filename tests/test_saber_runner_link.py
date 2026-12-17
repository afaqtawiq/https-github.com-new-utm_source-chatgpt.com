"""No real accounts or network. Mocked screen, exact identity, approval, and server case gates."""
import datetime as dt
import importlib.util
import pathlib
import sys
import types
import unittest
from unittest.mock import Mock, patch
import os

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('saber_runner_under_test', ROOT/'desktop-runner'/'afaq_runner.py')
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)

TEXT = '''تسجيل الخروج
طلبات مطابقة الإرسالية
تفاصيل الطلب
رقم الطلب: REQ-1234
رقم الفاتورة: INV-777
رقم السجل التجاري: 1234567890
حالة الطلب: بانتظار إصدار الشهادة'''
PARAMS = {'case_id':1,'request_number':'REQ-1234','invoice_number':'INV-777','commercial_registration':'1234567890'}


class TestClient(unittest.TestCase):
    def task(self):
        obj = object.__new__(runner.Task)
        obj.params = dict(PARAMS)
        obj.poll = Mock()
        obj.step = Mock()
        obj.approval = Mock(return_value=True)
        obj.saber_report = Mock(side_effect=lambda lines, ok=True: ok)
        obj.blocked = []
        return obj

    def page(self, text=TEXT):
        page = Mock(url='https://saber.sa/Facility/Shipment/Details')
        page.locator.side_effect = lambda x: Mock(count=Mock(return_value=0)) if x!='body' else Mock(inner_text=Mock(return_value=text))
        wanted = Mock()
        wanted.count.return_value = 1
        wanted.is_visible.return_value = True
        wanted.is_enabled.return_value = True
        wanted.evaluate.return_value = {'tag':'BUTTON','action':'https://saber.sa/Facility/Shipment/Details','target':''}
        page.get_by_role.side_effect = lambda role, name, exact: wanted if name=='إصدار الشهادة' else Mock(count=Mock(return_value=0))
        return page, wanted

    def test_domains(self):
        for url in ('http://saber.sa','https://saber.sa.evil.test','https://evil.saber.sa','https://x@saber.sa','https://saber.sa:123'):
            self.assertFalse(runner.saber_url(url))
        self.assertTrue(runner.saber_url('https://iam.saber.sa/account/login'))
        self.assertFalse(runner.saber_url('https://iam.saber.sa/account/login', authenticated=True))
        self.assertTrue(runner.saber_url('https://saber.sa/Facility/Home', authenticated=True))

    def test_login_screen_is_not_connected(self):
        task=self.task(); page,_=self.page()
        page.url='https://iam.saber.sa/account/login'
        self.assertEqual(task.saber_text(page),'')
        page.locator.assert_not_called()

    def test_unique_labeled_values(self):
        self.assertTrue(runner.saber_has_anchor(TEXT, ('رقم الطلب',),'REQ-1234'))
        self.assertFalse(runner.saber_has_anchor(TEXT+'\nرقم الطلب: REQ-5678',('رقم الطلب',),'REQ-1234'))
        self.assertFalse(runner.saber_has_anchor(TEXT,('رقم الطلب',),'REQ-123'))
        self.assertFalse(runner.saber_has_anchor(TEXT,('رقم الفاتورة',),'REQ-1234'))

    def test_issue_needs_exact_request_and_all_anchors(self):
        task=self.task()
        for text in (TEXT.replace('REQ-1234','REQ-9999'),TEXT.replace('1234567890','9999999999'),
                     TEXT.replace('INV-777','INV-999'), TEXT.replace('بانتظار إصدار الشهادة','صادرة'),
                     TEXT+'\nرقم الطلب: REQ-2222'):
            page, button=self.page(text); task.saber_tab=Mock(return_value=page)
            self.assertFalse(task.do_saber_issue())
            button.click.assert_not_called()
        task.approval.assert_not_called()

    def test_denied_never_clicks(self):
        t=self.task(); page,button=self.page();t.saber_tab=Mock(return_value=page);t.approval.return_value=False
        self.assertFalse(t.do_saber_issue()); button.click.assert_not_called()

    def test_approved_click_once_not_cert_claim(self):
        t=self.task();page,button=self.page();t.saber_tab=Mock(return_value=page)
        self.assertTrue(t.do_saber_issue())
        t.approval.assert_called_once(); button.click.assert_called_once()
        self.assertIn('official_certificate_not_verified', t.saber_report.call_args.args[0])

    def test_changed_page_after_approval_no_click(self):
        t=self.task();page,button=self.page();t.saber_tab=Mock(return_value=page)
        def changed(*args): page.url='https://saber.sa/Other';return True
        t.approval.side_effect=changed
        self.assertFalse(t.do_saber_issue()); button.click.assert_not_called()

    def test_error_click_never_retried(self):
        t=self.task();page,button=self.page();t.saber_tab=Mock(return_value=page)
        button.click.side_effect=Exception('lost response')
        self.assertFalse(t.do_saber_issue());button.click.assert_called_once()

    def test_issue_rejects_external_form_action(self):
        t=self.task();page,button=self.page()
        button.evaluate.return_value={'tag':'BUTTON','action':'https://evil.example','target':''}
        self.assertIsNone(t.saber_issue_target(page))


class TestServer(unittest.TestCase):
    def test_case_binding_and_feature_gate(self):
        from app import agent_runner as ar
        case=dict(id=1,submission_type='shipment_certificate',status='approved',commercial_registration='1234567890',
                  invoice_number='INV-777',invoice_date=dt.date(2026,12,17),supplier_name='Test Supplier',
                  country_of_origin='Saudi Arabia')
        fake=types.ModuleType('app.saber_workflow');fake.readiness=Mock(return_value=(case,[],[]))
        with patch.dict(sys.modules,{'app.saber_workflow':fake}),patch.dict(os.environ,{'SABER_RUNNER_LIVE_ACTIONS':'0'}):
            self.assertEqual(ar.saber_params('saber_connect',{'url':'https://evil.example','password':'secret'},None),({},None))
            clean,err=ar.saber_params('saber_prepare',{'case_id':1,'invoice_number':'BAD','fields':{'password':'secret'}},None)
            self.assertIsNone(err);self.assertEqual(clean['invoice_number'],'INV-777');self.assertNotIn('password',clean['fields'])
            self.assertIsNotNone(ar.saber_params('saber_issue',{'case_id':1},None)[1])
            case.update(status='submitted',saber_request_number='REQ-1234')
            with patch.dict(os.environ,{'SABER_RUNNER_LIVE_ACTIONS':'1'}):
                clean,err=ar.saber_params('saber_issue',{'case_id':1,'request_number':'BAD'},None)
                self.assertIsNone(err);self.assertEqual(clean['request_number'],'REQ-1234')
                self.assertIsNotNone(ar.saber_params('saber_prepare',{'case_id':1},None)[1])

    def test_saber_allowlist_is_task_scoped(self):
        from app import agent_runner as ar
        with patch.object(ar,'domain_allowed',return_value=False):
            self.assertTrue(ar.task_domain_allowed('https://iam.saber.sa/account/login','saber_connect'))
            self.assertFalse(ar.task_domain_allowed('https://saber.sa/','fill_form'))
            self.assertFalse(ar.task_domain_allowed('https://evil.saber.sa/','saber_issue'))
            self.assertFalse(ar.task_domain_allowed('https://user:secret@saber.sa/','saber_connect'))

if __name__ == '__main__':
    unittest.main()

# Full simulated Chromium check runs in operational CI, where Chromium is installed.
def test_saber_prepare_and_issue_in_browser(tmp_path, monkeypatch):
    import pytest
    pw_sync = pytest.importorskip('playwright.sync_api')
    monkeypatch.setattr(runner, 'DOWNLOADS', tmp_path)
    class API:
        base='https://example.invalid'
        def __init__(self): self.posts=[]
        def post(self,path,body): self.posts.append((path,body)); return {'approval_id':1}
        def get(self,path): return {'stop':False,'approvals':{'1':'approved'}}
    with pw_sync.sync_playwright() as pw:
        try:
            browser=pw.chromium.launch(headless=True)
        except Exception as exc:
            pytest.skip('Chromium not installed: '+type(exc).__name__)
        ctx=browser.new_context()
        def serve(route):
            route.fulfill(status=200,content_type='text/html; charset=utf-8',body='''<!doctype html><html lang="ar">
            <body><nav>تسجيل الخروج</nav><h1>طلب مطابقة إرسالية</h1>
            <div>رقم السجل التجاري: 1234567890</div><h2>بيانات الفاتورة</h2>
            <form onsubmit="window.submitted=true;return false"><label for="inv">رقم الفاتورة</label><input id="inv">
            <label for="d">تاريخ الفاتورة</label><input id="d" type="date">
            <label for="s">اسم المورد</label><input id="s" value="TEST SUPPLIER">
            <button type="submit">إرسال</button></form>
            </body></html>''')
        ctx.route('https://saber.sa/**',serve)
        page=ctx.new_page();page.goto('https://saber.sa/Facility/Shipment/Invoice')
        api=API();t=runner.Task(api,{'id':1,'kind':'saber_prepare','params':dict(PARAMS,fields={
          'invoice_number':'INV-777','invoice_date':'2026-12-17','supplier_name':'TEST SUPPLIER'})},list(runner.SABER_HOSTS),ctx)
        assert t.run()
        assert page.locator('#inv').input_value()=='INV-777'
        assert page.locator('#d').input_value()=='2026-12-17'
        assert not page.evaluate('!!window.submitted')
        # Existing conflicting value must leave entire screen intact.
        page.locator('#inv').fill('WRONG')
        assert not t.run()
        assert page.locator('#inv').input_value()=='WRONG'
        # Issue is verified with mock request, not live action. No real network.
        page.set_content('<body>'+''.join('<div>'+line+'</div>' for line in TEXT.splitlines())+'<div><button type="button" onclick="window.issued=(window.issued||0)+1">إصدار الشهادة</button></div></body>')
        issue=runner.Task(api,{'id':2,'kind':'saber_issue','params':dict(PARAMS)},list(runner.SABER_HOSTS),ctx)
        assert issue.run()
        assert page.evaluate('window.issued')==1
        assert all(not body.get('screenshot_b64') for path,body in api.posts if path.endswith('/step'))
        browser.close()
