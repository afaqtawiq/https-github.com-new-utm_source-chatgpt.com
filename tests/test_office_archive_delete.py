"""Fast offline coverage of the precise archive-delete contract."""
import copy
import json
import unittest
from datetime import datetime, timezone

from app import office_archive_delete as deletion
from app import whatsapp_admin


class Rows:
    def __init__(self, rows):
        self.rows = rows

    def fetchall(self):
        return self.rows

    def fetchone(self):
        return self.rows[0] if self.rows else None


def doc(i, company='شركة اختبار', filename='duplicate.pdf'):
    return dict(id=i, company=company, company_key=company, doc_type='vat_certificate',
                title='شهادة ضريبة', filename=filename, sha256=f'hash{i}', note='نسخة اختبار',
                created_at=datetime(2026, 12, 19, tzinfo=timezone.utc))


class ArchiveDB:
    def __init__(self):
        self.rows = {1: doc(1), 2: doc(2), 3: doc(3, filename='original.pdf'), 4: doc(4, company='شركة أخرى')}
        self.audit = []
        self.locked = False

    def execute(self, sql, args):
        if sql.startswith('SELECT') and 'id = ANY' in sql:
            self.locked |= 'FOR UPDATE' in sql
            return Rows([copy.deepcopy(self.rows[i]) for i in args[0] if i in self.rows])
        if sql.startswith('DELETE FROM client_documents'):
            assert self.locked
            return Rows([{'id': self.rows.pop(i)['id']} for i in args[0]])
        if 'INSERT INTO activity' in sql:
            self.audit.append(args)
            return Rows([])
        raise AssertionError(sql)


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.c = ArchiveDB()
        self.actions = []

    def pending(self, action):
        self.actions.append(action)
        return 'C0FFEE'

    def test_preview_uses_exact_ids_and_delete_leaves_other_versions(self):
        result = deletion.prepare(self.c, [2, 1], self.pending)
        self.assertIn('نفذ C0FFEE', result)
        self.assertIn('رقم 1', result)
        self.assertIn('رقم 2', result)
        self.assertIn('لم يُحذف شيء بعد', result)
        self.assertEqual(set(self.c.rows), {1, 2, 3, 4})
        action = self.actions[0]
        result = deletion.execute(self.c, action, {'manager': True, 'name': 'اختبار'})
        self.assertIn('تم حذف 2', result)
        self.assertEqual(set(self.c.rows), {3, 4})
        self.assertEqual([x[0] for x in self.c.audit], [1, 2])
        self.assertIn('أُوقف الطلب كاملًا', deletion.execute(self.c, action, {'manager': True}))
        self.assertEqual(len(self.c.audit), 2)

    def test_not_a_manager_or_stale_snapshot_does_not_delete(self):
        deletion.prepare(self.c, [1, 2], self.pending)
        action = self.actions[0]
        self.assertIn('لم يُحذف شيء', deletion.execute(self.c, action, {'manager': False}))
        self.c.rows[2]['title'] = 'changed'
        self.assertIn('أُوقف الطلب كاملًا', deletion.execute(self.c, action, {'manager': True}))
        self.assertEqual(set(self.c.rows), {1, 2, 3, 4})
        self.assertEqual(self.c.audit, [])

    def test_rejects_missing_duplicate_invalid_and_large_batches(self):
        for ids in ([], [1, 1], [True], ['1'], [-1], [1, 99], list(range(1, 12)), [2**63]):
            deletion.prepare(self.c, ids, self.pending)
        self.assertEqual(self.actions, [])
        self.assertEqual(set(self.c.rows), {1, 2, 3, 4})

    def test_invalid_confirm_payload_does_not_delete(self):
        for docs in (None, [1], [{}], [{'id': 1, 'fingerprint': 'fake'}]):
            self.assertIn('لم يُحذف شيء', deletion.execute(self.c, {'documents': docs}, {'manager': True}))
        self.assertEqual(set(self.c.rows), {1, 2, 3, 4})

    def test_bare_whatsapp_approval_never_deletes_archive(self):
        command = '__agent_action__:' + json.dumps({'tool': 'archive_delete'})
        class Pending:
            def execute(self, sql, args):
                assert sql.startswith('SELECT'), 'bare approval cannot consume deletion token'
                return Rows([{'token': 'C0FFEE', 'command': command}])
        for typed in ('نفذ', 'موافق', 'نفذ حذف الملفات'):
            row, note = whatsapp_admin.pending_without_code(Pending(), typed, '123', 'conv')
            self.assertIsNone(row)
            self.assertIn('نفذ C0FFEE', note)


if __name__ == '__main__':
    unittest.main()
