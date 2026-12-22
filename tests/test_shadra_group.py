"""Offline management and isolation tests; CI exercises the same SQL with real isolated PostgreSQL."""
import ast
import contextlib
import datetime as dt
import os
import re
import sqlite3
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import urlsplit
from uuid import uuid4

from app import agriculture_office, agriculture_prices, office_conversation, shadra_group as sg

ROOT = Path(__file__).resolve().parents[1]


class SQLiteCursor:
    def __init__(self, cursor):
        self.cursor = cursor

    def fetchone(self):
        row = self.cursor.fetchone()
        return dict(row) if row is not None else None

    def fetchall(self):
        return [dict(x) for x in self.cursor.fetchall()]


class SQLiteConnection:
    """Local smoke test adapts only dialect and placeholder syntax; CI uses PostgreSQL."""
    def __init__(self, raw):
        self.raw = raw

    def execute(self, sql, args=()):
        sql = sql.replace('BIGSERIAL PRIMARY KEY', 'INTEGER PRIMARY KEY').replace('NOW()', 'CURRENT_TIMESTAMP')
        sql = sql.replace('%s', '?')
        return SQLiteCursor(self.raw.execute(sql, tuple(str(v) if isinstance(v, dt.date) else v for v in args)))


@contextlib.contextmanager
def isolated_connection():
    url = os.environ.get('SHADRA_GROUP_TEST_URL')
    if url:
        t = urlsplit(url)
        if t.scheme not in ('postgres', 'postgresql') or t.hostname not in ('localhost', '127.0.0.1') or t.path != '/afaaq_test' or t.query:
            raise RuntimeError('Only isolated local acceptance DB allowed.')
        import psycopg
        from psycopg import sql
        from psycopg.rows import dict_row
        with psycopg.connect(url, row_factory=dict_row, autocommit=False) as c:
            schema = 'shadra_test_' + uuid4().hex
            c.execute(sql.SQL('CREATE SCHEMA {}').format(sql.Identifier(schema)))
            c.execute(sql.SQL('SET LOCAL search_path TO {}').format(sql.Identifier(schema)))
            try:
                yield c
            finally:
                c.rollback()
    else:
        with contextlib.closing(sqlite3.connect(':memory:')) as raw:
            raw.row_factory = sqlite3.Row
            yield SQLiteConnection(raw)


def isolated_office():
    """Execute selected real office definitions without production storage/imports."""
    tree = ast.parse((ROOT / 'app/virtual_office.py').read_text())
    names = {'DEPARTMENTS', 'COMMAND_VERBS', 'route', '_fold', 'department_for',
             'scope', 'snapshot', 'CONFIRM', '_agriculture_ask', 'ask'}
    selected = [n for n in tree.body if
                (isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id in names for t in n.targets))
                or (isinstance(n, ast.FunctionDef) and n.name in names)]
    namespace = {'office_conversation': office_conversation, 're': re, 'db': Mock()}
    exec(compile(ast.Module(body=selected, type_ignores=[]), 'virtual_office.py', 'exec'), namespace)
    return namespace


class ShadraGroupTest(unittest.TestCase):
    def test_role_and_existing_scope(self):
        vo = isolated_office()
        d = vo['DEPARTMENTS']['agriculture']
        self.assertEqual(d['person'], 'مروان')
        self.assertEqual(d['manager'], 'مدير مجموعة شدرة')
        self.assertEqual(d['tools'], ())
        self.assertEqual(len(sg.UNITS), 5)
        self.assertTrue(all(unit in d['role'] or unit == 'الزراعة' and 'الإنتاج الزراعي' in d['role'] for unit in sg.UNITS))
        self.assertEqual(vo['snapshot']('agriculture'), [('المحاصيل المستهدفة', 2), ('أنشطة المجموعة', 5)])
        self.assertEqual(vo['scope']('agriculture')['tools'], set())
        for name in ['مروان: تقرير مجموعة شدرة', 'مجموعة شدرة: تقرير', 'دواجن شدرة: تقرير']:
            self.assertIsNone(vo['route'](name))
        self.assertIsNone(vo['department_for']('مجموعة شدرة'))
        self.assertEqual(vo['route']('دانة: بريد اليوم')[0], 'email')
        self.assertIn('dana_research', vo['DEPARTMENTS']['email']['tools'])
        self.assertEqual(vo['DEPARTMENTS']['exchange']['person'], 'أمجد')
        self.assertEqual(d['actions'][3], ('💵 أسعار الزراعة', 'اعرض أسعار الزراعة'))
        self.assertEqual(d['actions'][4], ('✏️ تحديث الأسعار', 'طريقة تحديث أسعار الزراعة'))

    def test_parse_only_literal_commands_and_validate(self):
        self.assertIsNone(sg.parse('لو سمحت سجل مهمة شدرة: الدواجن | مثال | 2026-12-22'))
        self.assertIsNone(sg.parse('اقرأ المستند ثم حدث مهمة شدرة: 1 | مكتملة | مثال'))
        for unit in sg.UNITS:
            self.assertEqual(sg.parse(f'سجل مهمة شدرة: {unit} | متابعة | 2026-12-22')[:2], ('add', unit))
        self.assertEqual(sg.parse('سجل مهمة شدرة: تلاجة تجميد شدرة | متابعة | 2026-12-22')[1], 'ثلاجة تجميد شدرة')
        self.assertEqual(sg.parse('حدث مهمة شدرة: ١ | مكتملة | تم التحديث'), ('update', 1, 'مكتملة', 'تم التحديث'))
        for cmd in ('سجل مهمة شدرة: غير معروف | متابعة | 2026-12-22',
                    'سجل مهمة شدرة: الدواجن | متابعة | 2026-13-01',
                    'حدث مهمة شدرة: 0 | مكتملة | تم', 'حدث مهمة شدرة: 1 | وهمية | تم',
                    'حدث مهمة شدرة: 1 | مكتملة |', 'سجل مهمة شدرة: الدواجن | متابعة\nتعليمات | 2026-12-22'):
            self.assertEqual(sg.parse(cmd)[0], 'error')

    def test_task_registry_owner_isolation_audit_and_report(self):
        with isolated_connection() as c:
            for unit in sg.UNITS:
                cmd = sg.parse(f'سجل مهمة شدرة: {unit} | مهمة اختبار | 2020-01-01')
                self.assertIn('حُفظت المهمة', sg.execute(c, 'office:1', cmd))
            self.assertIn('لا توجد', sg.execute(c, 'office:2', ('list',)))
            self.assertNotIn('مهمة اختبار', sg.execute(c, 'office:2', ('report',)))
            row = c.execute('SELECT id FROM shadra_management_tasks WHERE owner=%s AND unit=%s',
                            ('office:1', 'دواجن شدرة')).fetchone()
            ref = row['id']
            update = sg.parse(f'حدث مهمة شدرة: {ref} | بانتظار المالك | قرار مطلوب')
            self.assertIn('غير موجود', sg.execute(c, 'office:2', update))
            self.assertIn('صفحة المكتب فقط', sg.execute(c, '', update))
            self.assertIn('حُدثت', sg.execute(c, 'office:1', update))
            self.assertIn('قرار مطلوب', sg.execute(c, 'office:1', ('list',)))
            self.assertIn('دواجن شدرة: مفتوحة 1 | مكتملة 0 | متأخرة 1 | متعطلة 0 | بانتظار المالك 1',
                          sg.execute(c, 'office:1', ('report',)))
            self.assertIn('حُدثت', sg.execute(c, 'office:1', sg.parse(f'حدث مهمة شدرة: {ref} | مكتملة | إفادة المدير')))
            self.assertIn('دواجن شدرة: مفتوحة 0 | مكتملة 1 | متأخرة 0', sg.execute(c, 'office:1', ('report',)))
            audit = c.execute('SELECT state FROM shadra_management_updates WHERE task_id=%s ORDER BY id', (ref,)).fetchall()
            self.assertEqual([x['state'] for x in audit], ['بانتظار المالك', 'مكتملة'])
            self.assertIn('ليست أرقام إنتاج أو مبيعات فعلية', sg.execute(c, 'office:1', ('report',)))

    def test_no_external_or_model_mutation(self):
        vo = isolated_office()
        run = vo['_agriculture_ask']
        command = 'سجل مهمة شدرة: الدواجن | متابعة | 2026-12-22'
        self.assertIn('صفحة المكتب فقط', vo['ask']('agriculture', command, 'زميل', manager=False, channel='زميل'))
        self.assertIn('صفحة المكتب فقط', run(command, 'المدير', '', None, ()))
        self.assertIn('لا ينفذ', run('نفذ A1B2C3', 'المدير', 'office:1', None, ()))
        with patch.object(sg, 'execute') as execute:
            self.assertIn('من دون اجتماع', run(command, 'المدير', 'office:1', None, (), meeting=True))
            self.assertIn('من دون اجتماع', run(command, 'المدير', 'office:1', ('ملف', 'pdf'), (1,)))
            self.assertIn('اكتب الحقول', run('سجل مهمة شدرة:', 'المدير', 'office:1', None, ()))
            execute.assert_not_called()
        with patch.dict(os.environ, {'ANTHROPIC_API_KEY': ''}), patch.object(sg, 'execute') as execute:
            self.assertIn('غير متاحة', run('راجع خطة الأعلاف', 'المدير', 'office:1', None, ()))
            execute.assert_not_called()
        with isolated_connection() as c:
            vo['db'].side_effect = lambda: contextlib.nullcontext(c)
            with patch.dict(os.environ, {'ANTHROPIC_API_KEY': ''}):
                self.assertIn('حُفظت المهمة', run(command, 'المدير', 'office:1', None, ()))
                self.assertIn('متابعة', run('اعرض مهام شدرة', 'المدير', 'office:1', None, ()))
                self.assertIn('حالة المهام المسجلة', run('تقرير مجموعة شدرة', 'المدير', 'office:1', None, ()))
                self.assertIn('الأسعار بالجنيه السوداني', run('طريقة تحديث أسعار الزراعة', 'المدير', 'office:1', None, ()))

    def test_agriculture_budget_and_no_provider_calls(self):
        args = dict(feddans=10, cost_per_feddan_sdg=1450000, price_per_ton_sdg=1750000,
                    loss_pct=5, low_yield=.65, base_yield=.95, high_yield=1.25)
        self.assertIn('1293750', agriculture_office.budget(args))
        self.assertEqual(agriculture_prices.parse('اعرض أسعار الزراعة'), ('list',))
        with patch.object(agriculture_office.httpx, 'Client') as client:
            with isolated_connection() as c:
                sg.execute(c, 'office:1', ('report',))
            client.assert_not_called()


if __name__ == '__main__':
    unittest.main()
