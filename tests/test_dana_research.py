"""Offline regression tests: no provider calls, no DB, no email sends."""
import ast
import contextvars
import os
import re
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from app import dana_research, office_conversation

ROOT = Path(__file__).resolve().parents[1]
MAIL_TOOLS = ('mail_inbox', 'mail_open', 'mail_reply', 'mail_sent', 'send_email',
              'ask_eta_by_email', 'free_time_extension')


def ast_module(path, names, namespace):
    tree = ast.parse((ROOT / path).read_text())
    selected = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in names:
            selected.append(node)
        elif isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id in names for t in node.targets):
            selected.append(node)
    exec(compile(ast.Module(body=selected, type_ignores=[]), str(path), 'exec'), namespace)
    return namespace


class DanaOfficeTest(unittest.TestCase):
    def setUp(self):
        self.office = ast_module('app/virtual_office.py',
            {'DEPARTMENTS', 'COMMON', 'COMMAND_VERBS', 'route', '_fold', 'department_for'},
            {'office_conversation': office_conversation, 're': re})
        self.scope = contextvars.ContextVar('test_scope', default=None)
        self.member = {'manager': True}
        self.cmd = ast_module('app/command_agent.py',
            {'TOOLS', 'scoped_tools', 'tool_dana_research', 'dana_research_requested'},
            {'OFFICE': self.scope, 'MODEL': 'mock', 'os': os, 're': re, '_member': lambda: self.member})

    def test_mail_preserved(self):
        d = self.office['DEPARTMENTS']['email']
        self.assertEqual(d['person'], 'دانة')
        self.assertEqual(d['tools'], MAIL_TOOLS + ('dana_research',))
        self.assertEqual(d['actions'][:2], (('📌 تحتاج انتباه', 'وش الإيميلات اللي تحتاج انتباه أو رد؟'),
            ('📥 بريد اليوم', 'وش وصل على الإيميل اليوم؟')))
        self.assertIn('لا يخرج إيميل إلا بعد «نفذ»', d['role'])
        self.assertIn('البحث والتطوير والتقنية', d['manager'])
        self.assertIn('دانة', self.office['DEPARTMENTS']['admin']['role'])

    def test_legacy_and_new_routes(self):
        for text in ('البريد: بريد اليوم', 'الايميل: بريد اليوم', 'دانة: بريد اليوم',
                     'مديرة البريد بريد اليوم', 'مديرة البريد: بريد اليوم',
                     'التقنية: بحث الأدوات', 'قسم البحث والتطوير، بحث الأدوات',
                     'مديرة البريد والبحث والتطوير والتقنية: بحث الأدوات'):
            key, request = self.office['route'](text)
            self.assertEqual(key, 'email', text)
            self.assertIn(request, ('بريد اليوم', 'بحث الأدوات'), text)
        self.assertIsNone(self.office['route']('التقنية مهمة للمكتب'))

    def test_explicit_research_intent(self):
        requested = self.cmd['dana_research_requested']
        self.assertTrue(requested('ابحثي عن تقنيات أتمتة المكتب'))
        self.assertTrue(requested('قارني GitHub وRailway'))
        self.assertFalse(requested('اقرئي بريد اليوم'))
        self.assertFalse(requested('ابحثي عن بريد الوكيل'))
        self.assertFalse(requested('جهزي رد مكتوب على الرسالة'))

    def test_tool_visibility_and_authorization(self):
        d = self.office['DEPARTMENTS']['email']
        self.assertNotIn('dana_research', {t['name'] for t in self.cmd['scoped_tools']()})
        self.scope.set({'key': 'admin', 'tools': {'office_report'}})
        self.assertNotIn('dana_research', {t['name'] for t in self.cmd['scoped_tools']()})
        with patch.object(dana_research, 'research') as research:
            self.cmd['tool_dana_research'](None, {'topic': 'Public automation options'})
            research.assert_not_called()
            self.scope.set({'key': 'email', 'tools': set(d['tools'])})
            self.assertEqual({t['name'] for t in self.cmd['scoped_tools']()}, set(d['tools']))
            self.member['manager'] = False
            self.cmd['tool_dana_research'](None, {'topic': 'Public automation options'})
            research.assert_not_called()
            self.member['manager'] = True
            self.cmd['tool_dana_research'](None, {'topic': 'Public automation options'})
            research.assert_called_once()


class ResearchTest(unittest.TestCase):
    def test_no_network_on_private_or_missing_credentials(self):
        with patch.object(dana_research.httpx, 'Client') as client:
            for topic in ('email person@example.com', 'https://private.example.com', 'password abc',
                          'بحث بيانات العميل 0501234567', 'آفاق طويق تقنية', 'a'*241):
                self.assertIn('أعيدي صياغة', dana_research.research(topic, 'mock', 'fake-key'))
            self.assertIn('غير متاح', dana_research.research('Public automation options', 'mock', ''))
            client.assert_not_called()

    def test_source_filter(self):
        urls = ['https://docs.github.com/en/actions', 'https://docs.github.com.evil.example/a',
                'http://docs.github.com/a', 'https://user:pass@docs.github.com/a',
                'https://docs.github.com:81/a']
        blocks = [{'type':'text', 'citations': [
            {'type': 'web_search_result_location', 'url': u} for u in urls]}]
        self.assertEqual(dana_research.source_urls(blocks), [urls[0]])

    def test_research_success_uses_only_public_topic(self):
        with patch.object(dana_research.httpx, 'Client') as client:
            post = client.return_value.__enter__.return_value.post
            post.return_value.json.return_value = {'stop_reason': 'end_turn', 'content': [
                {'type':'text', 'text':'مقارنة موثقة', 'citations': [
                    {'type':'web_search_result_location', 'url':'https://docs.github.com/en/actions'}]}]}
            out = dana_research.research('Public automation options', 'mock', 'fake-key')
            self.assertIn('مقارنة موثقة', out)
            self.assertIn('https://docs.github.com/en/actions', out)
            body = post.call_args.kwargs['json']
            self.assertEqual(body['messages'], [{'role':'user', 'content':'Public automation options'}])
            self.assertEqual(body['tools'][0]['max_uses'], 3)
            self.assertEqual(len(body['tools']), 1)

    def test_unverified_or_failed_search(self):
        with patch.object(dana_research.httpx, 'Client') as client:
            post = client.return_value.__enter__.return_value.post
            post.return_value.json.return_value = {'stop_reason':'end_turn','content':[{'type':'text','text':'ادعاء غير موثق'}]}
            out = dana_research.research('Public automation options', 'mock', 'fake-key')
            self.assertIn('تعذر التحقق', out)
            self.assertNotIn('ادعاء غير موثق', out)
            post.side_effect = dana_research.httpx.ConnectError('offline')
            self.assertIn('تعذر التحقق', dana_research.research('Public automation options', 'mock', 'fake-key'))


if __name__ == '__main__':
    unittest.main()
