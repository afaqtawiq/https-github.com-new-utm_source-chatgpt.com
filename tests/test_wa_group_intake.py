"""Offline tests of work-group intake. DB cases use a disposable PostgreSQL only."""
import datetime as dt
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
DB = os.getenv('WA_GROUP_INTAKE_TEST_DB') == '1'

def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

runner = load('intake_runner_fixture', 'desktop-runner/afaq_runner.py')
if DB:
    from app import group_intake as g
else:
    # Pure classifier tests need no database driver or credentials.
    fake = types.ModuleType('app.storage')
    fake.db = MagicMock(side_effect=AssertionError('unexpected database access'))
    fake.utcnow = lambda: dt.datetime.now(dt.timezone.utc)
    with patch.dict(sys.modules, {'app.storage': fake}):
        g = load('intake_pure_fixture', 'app/group_intake.py')

def message(key, **kw):
    return dict(id='false_120363000001@g.us_' + key, attachment='document', filename='shipment.pdf',
                media=1, mine=0, voice=0, text='shipment.pdf', **kw)

PDF1 = b'%PDF-1.4\nfixture one\n%%EOF'
PDF2 = b'%PDF-1.4\nfixture two\n%%EOF'


class OfflineTest(unittest.TestCase):
    def test_incoming_group_only(self):
        base = message('a')
        for row in (base, dict(base, attachment='image'), dict(base, attachment='document', filename='')):
            self.assertTrue(runner.Task.wa_archive_candidate(row))
            self.assertTrue(g.attachment(row))
        for row in (dict(base, id='true_120363000001@g.us_a'), dict(base, mine=1),
                    dict(base, id='false_123@c.us_a'), dict(base, voice=1), dict(base, attachment='')):
            self.assertFalse(runner.Task.wa_archive_candidate(row))
            self.assertIsNone(g.attachment(row))
        self.assertIsNone(g.attachment(dict(base, id='false_x@c.us_a@g.us_')))

    def test_routes_and_identifiers(self):
        for kind, department in [('shipping_document', 'containers'), ('commercial_invoice', 'clearance'),
                                 ('payment_receipt', 'finance'), ('transport_document', 'transport'),
                                 ('unknown', 'service')]:
            self.assertEqual(g.department_for({'document_kind': kind}), department)
        self.assertEqual(g.bill_ref(' abcd 12345 '), 'ABCD12345')
        self.assertEqual(g.declaration_ref('٤٧٥٠٠٥'), '475005')
        self.assertEqual(g.bill_ref('guess'), '')
        self.assertFalse(g.confident({'confidence': 'NaN'}))
        self.assertFalse(g.confident({'confidence': .79}))

    def test_same_name_distinct_incoming_attachments_and_missing(self):
        t = runner.Task.__new__(runner.Task)
        a, b, missing, unsupported = [message(k) for k in ('A', 'B', 'C', 'D')]
        unsupported['filename'] = 'archive.zip'
        own = dict(message('E'), mine=1)
        direct = dict(message('F'), id='false_123@c.us_F')
        page = MagicMock()
        page.locator.return_value.first.count.return_value = 1
        with tempfile.TemporaryDirectory() as tmp:
            t.dir = Path(tmp)
            t.params = {'pending_attachment_ids': [missing['id']]}
            t.poll = MagicMock()
            t.step = MagicMock()
            t.wa_fetch_document = MagicMock(side_effect=[PDF1, PDF2, None])
            uploaded = []
            t.upload = lambda path: uploaded.append(path.read_bytes()) or True
            t.wa_collect_files(page, 'قروب اختبار', [a, b, missing, unsupported, own, direct], archive=True)
        self.assertEqual(uploaded, [PDF1, PDF2])
        self.assertEqual(a['file_sha'], hashlib.sha256(PDF1).hexdigest())
        self.assertEqual(b['file_sha'], hashlib.sha256(PDF2).hexdigest())
        self.assertEqual(missing['file_error'], 'download_failed')
        self.assertEqual(unsupported['file_error'], 'unsupported')
        self.assertNotIn('file_sha', own)
        self.assertNotIn('file_sha', direct)
        self.assertEqual(page.keyboard.press.call_args_list, [unittest.mock.call('Escape')] * 2)
        self.assertEqual(t.wa_fetch_document.call_count, 3)

    def test_bad_bytes_not_archived(self):
        t = runner.Task.__new__(runner.Task)
        page = MagicMock()
        page.locator.return_value.first.count.return_value = 1
        row = message('bad')
        with tempfile.TemporaryDirectory() as tmp:
            t.dir = Path(tmp)
            t.params = {}
            t.poll = MagicMock()
            t.step = MagicMock()
            t.wa_fetch_document = MagicMock(return_value=b'not a PDF')
            t.upload = MagicMock()
            t.wa_collect_files(page, 'Test', [row], archive=True)
        self.assertEqual(row['file_error'], 'invalid_file')
        t.upload.assert_not_called()


@unittest.skipUnless(DB, 'requires disposable PostgreSQL; never a production database')
class DatabaseTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from urllib.parse import urlparse
        target = urlparse(os.environ.get('DATABASE_URL', ''))
        if target.hostname not in ('localhost', '127.0.0.1') or target.path != '/intake_test':
            raise RuntimeError('Only the local disposable intake_test database is allowed')
        from app import agent_runner, shipment_workflow, virtual_office, fasah_tracking
        cls.runner, cls.workflow, cls.office = agent_runner, shipment_workflow, virtual_office
        agent_runner.init()
        shipment_workflow.init()
        virtual_office.init()
        fasah_tracking.init()
        g.init()

    def task(self, messages, files):
        with g.db() as c:
            tid = c.execute("""INSERT INTO runner_tasks(kind,params_json,status,created_at)
                VALUES('wa_group_read',%s,'done',NOW()) RETURNING id""", (json.dumps({'archive': True}),)).fetchone()['id']
            for name, mime, data in files + [('wa_groups.txt', 'text/plain',
                   json.dumps([{'group': 'قروب اختبار', 'messages': messages}], ensure_ascii=False).encode())]:
                c.execute("""INSERT INTO runner_files(task_id,name,mime,size,sha256,verified,data,created_at)
                    VALUES(%s,%s,%s,%s,%s,TRUE,%s,NOW())""",
                    (tid, name, mime, len(data), hashlib.sha256(data).hexdigest(), data))
        return tid

    def test_complete_clearance_intake_and_release(self):
        a = dict(message('DB1'), file_sha=hashlib.sha256(PDF1).hexdigest())
        b = dict(message('DB2'), file_sha=hashlib.sha256(PDF2).hexdigest())
        private = dict(a, id='false_123@c.us_DB1')
        own = dict(a, id='true_120363000001@g.us_DB1')
        bad = dict(message('DB3'), file_sha='a'*64)
        tid = self.task([a, b, private, own, bad], [('shipment.pdf','application/pdf',PDF1),
                                                    ('shipment.pdf','application/pdf',PDF2)])
        self.assertEqual(g.ingest_task(tid), 3)
        self.assertEqual(g.ingest_task(tid), 0)
        self.assertEqual(g.ingest_task(self.task([a, b], [])), 0)
        with g.db() as c:
            rows = c.execute('SELECT * FROM wa_group_document_inbox ORDER BY id').fetchall()
        self.assertEqual([r['status'] for r in rows], ['received','received','download_pending'])
        self.assertEqual(bytes(rows[0]['data']), PDF1)
        self.assertEqual(bytes(rows[1]['data']), PDF2)
        self.assertIn(a['id'], g.scan_params()['archived_ids'])
        self.assertIn(bad['id'], g.scan_params()['pending_attachment_ids'])
        self.assertIn('قروب اختبار', g.scan_params()['groups'])
        bill = 'TESTBL123456'
        fields = dict(bill_no=bill, confidence=.99, document_kind='shipping_document',
                      declaration_type='import', container_numbers=[], summary_ar='test', next_action_ar='test')
        from app import shipment_files
        with patch.object(g, 'analyse', side_effect=[fields, dict(fields, document_kind='commercial_invoice')]), \
             patch.object(shipment_files, '_start_flow', side_effect=AssertionError('outbound kickoff')), \
             patch.object(shipment_files, '_handoff', side_effect=AssertionError('outbound handoff')):
            self.assertTrue(g.process_one())
            self.assertTrue(g.process_one())
        with g.db() as c:
            assigned = c.execute('SELECT department,bill,status FROM wa_group_document_inbox WHERE data IS NOT NULL ORDER BY id').fetchall()
            self.assertEqual([(r['department'],r['bill'],r['status']) for r in assigned],
                             [('containers', bill, 'assigned'), ('clearance', bill, 'assigned')])
            self.assertEqual(c.execute('SELECT count(*) AS n FROM shipment_file_docs WHERE bill_no=%s',(bill,)).fetchone()['n'],2)
            self.assertEqual(set(json.loads(c.execute('SELECT docs FROM shipment_files WHERE bill_no=%s',(bill,)).fetchone()['docs'])), {'bl','invoice'})
        self.assertTrue(g.managed_bill(bill))
        with patch.object(self.workflow, 'run', return_value='internal follow-up only') as flow:
            self.assertEqual(g.follow_shipments(), 1)
            self.assertEqual(flow.call_args.kwargs, {'exact':True})
            self.assertEqual(g.follow_shipments(), 0)
            with g.db() as c:
                c.execute("UPDATE shipment_files SET stage='released',declaration_no='9754321' WHERE bill_no=%s",(bill,))
                c.execute("""INSERT INTO fasah_status(number,kind,stage,first_seen,seen_at,changed_at)
                             VALUES('9754322','import','released',NOW(),NOW(),NOW())""")
            self.assertEqual(g.follow_shipments(), 1)
            with g.db() as c:
                self.assertIsNone(c.execute('SELECT released_at FROM wa_group_shipment_follow WHERE bill=%s',(bill,)).fetchone()['released_at'])
                c.execute("""INSERT INTO fasah_status(number,kind,stage,first_seen,seen_at,changed_at)
                             VALUES('9754321','import','released',NOW(),NOW(),NOW())""")
                c.execute("""INSERT INTO shipment_files(bill_no,declaration_no,created_at,updated_at)
                             VALUES('DUPLICATE123','9754321',NOW(),NOW())""")
                self.assertIsNone(g.fasah_evidence(c, '9754321', 'import'))
                c.execute("DELETE FROM shipment_files WHERE bill_no='DUPLICATE123'")
                self.assertIsNone(g.fasah_evidence(c, '9754321', 'transit'))
            self.assertEqual(g.follow_shipments(), 1)
            self.assertEqual(g.follow_shipments(), 0)
            self.assertEqual(flow.call_count, 1)
        with g.db() as c:
            self.assertIsNotNone(c.execute('SELECT released_at FROM wa_group_shipment_follow WHERE bill=%s',(bill,)).fetchone()['released_at'])
            self.assertEqual(len(g.managed_declaration('9754321',c)),1)
        # Same declaration plus a different bill must be reviewed, not attached.
        self.assertIsNone(g.exact_shipment(dict(fields,bill_no='OTHER123456',declaration_no='9754321'))[0])
        # D/O request cannot take the existing automatic-email bypass.
        from app import transport_desk
        with patch.object(self.workflow, 'execute', side_effect=AssertionError('unapproved send')) as send, \
             patch.object(self.workflow, '_chat', return_value=('test','test')), \
             patch.object(transport_desk, 'pending', return_value='ABC123'), \
             patch.object(self.workflow, '_mark'):
            self.assertIn('ABC123', self.workflow._prepare({'bill_no':bill,'id':1}, 'delivery_order',
                                      'draft', 'test', 'subject', 'test@example.invalid'))
            send.assert_not_called()


if __name__ == '__main__':
    unittest.main()
