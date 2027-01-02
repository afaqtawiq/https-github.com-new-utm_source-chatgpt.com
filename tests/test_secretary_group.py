import datetime as dt
import unittest
from unittest.mock import patch

from app import secretary_group as sg


class SecretaryGroupTest(unittest.TestCase):
    def test_archive_old_notices_only_pending_and_queued(self):
        from unittest.mock import MagicMock
        with patch.dict('os.environ', {'SECRETARY_GROUP_ENABLED': '1',
                 'SECRETARY_GROUP_NEW_NOTICES_SINCE': '2026-12-20T10:19:03Z'}), patch.object(sg, 'init'):
            conn = MagicMock()
            sg.archive_old_notices(conn)
            sql, params = conn.execute.call_args.args
            self.assertIn("t.status='queued'", sql)
            self.assertIn("state='pending'", sql)
            self.assertIn("state='archived_old'", sql)
            self.assertNotIn("DELETE", sql)
            self.assertEqual(params[1], sg.TEST_NOTICE)
            self.assertEqual(params[0], dt.datetime(2026,12,20,10,19,3,tzinfo=dt.timezone.utc))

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

    def test_proof_requires_exact_text_and_same_group_jid(self):
        import hashlib
        phrase = 'synthetic verification phrase'
        digest = hashlib.sha256(phrase.encode()).hexdigest()
        jid = '120363123456789@g.us'
        same = {'id': 'false_' + jid + '_A', 'text': phrase}
        other = {'id': 'false_120363000000000@g.us_A', 'text': phrase}
        with patch.dict('os.environ', {'SECRETARY_GROUP_BIND_SHA256': digest}):
            self.assertTrue(sg.challenge_matches(jid, [same]))
            self.assertFalse(sg.challenge_matches(jid, [other]))
            self.assertFalse(sg.challenge_matches(jid, [{**same, 'text': phrase + ' typo'}]))

    def test_proof_can_bind_unrecorded_group_but_not_replace_pin(self):
        from unittest.mock import MagicMock
        import hashlib
        phrase = 'synthetic verification phrase'
        jid = '120363123456789@g.us'
        msg = {'id': 'false_' + jid + '_A', 'text': phrase}
        c = MagicMock()
        def execute(sql, params=()):
            r = MagicMock()
            if 'SELECT jid FROM secretary_group_identity' in sql:
                r.fetchone.return_value = None
            if 'FROM whatsapp_group_messages' in sql:
                r.fetchall.return_value = []
            return r
        c.execute.side_effect = execute
        ctx = MagicMock()
        ctx.__enter__.return_value = c
        with patch.dict('os.environ', {'SECRETARY_GROUP_ENABLED': '1',
                'SECRETARY_GROUP_JID': '', 'SECRETARY_GROUP_BIND_SHA256': hashlib.sha256(phrase.encode()).hexdigest()}), patch.object(sg, 'db', return_value=ctx):
            self.assertEqual(sg.observe(sg.TITLE, [msg]), jid)
            self.assertTrue(any('INSERT INTO secretary_group_outbox' in call.args[0] for call in c.execute.call_args_list))
            with patch.dict('os.environ', {'SECRETARY_GROUP_JID': '120363000000000@g.us'}):
                self.assertIsNone(sg.observe(sg.TITLE, [msg]))

    def test_secretary_read_is_independent_and_deduplicated(self):
        import importlib.util
        import sys
        import types
        from pathlib import Path
        from unittest.mock import MagicMock
        import app
        conn = MagicMock()
        conn.execute.return_value.fetchone.return_value = None
        ctx = MagicMock()
        ctx.__enter__.return_value = conn
        storage = types.ModuleType('app.storage')
        storage.db = lambda: ctx
        spec = importlib.util.spec_from_file_location('isolated_wa_follow', Path(__file__).resolve().parents[1] / 'app/wa_follow.py')
        wf = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {'app.storage': storage}):
            spec.loader.exec_module(wf)
        runner = MagicMock()
        runner.create_task.return_value = (321, '')
        mg = MagicMock()
        mg.runner_online.return_value = True
        with patch.dict('os.environ', {'SECRETARY_GROUP_ENABLED': '1'}), patch.object(app, 'agent_runner', runner, create=True), patch.object(app, 'mgmt_group', mg, create=True):
            self.assertEqual(wf.secretary_tick(), 321)
            self.assertEqual(runner.create_task.call_args.args[1]['groups'][0], sg.TITLE)
            self.assertEqual(runner.create_task.call_args.args[2], wf.SECRETARY_READ_ACTOR)
            conn.execute.return_value.fetchone.return_value = {'one': 1}
            self.assertIsNone(wf.secretary_tick())
            self.assertEqual(runner.create_task.call_count, 1)

    def test_runner_keeps_posts_and_reads_ahead_of_old_backlog(self):
        from pathlib import Path
        source = (Path(__file__).resolve().parents[1] / 'app/agent_runner.py').read_text()
        claim = source.split('def claim(request: Request):', 1)[1].split('@router.get', 1)[0]
        post = claim.index("ORDER BY (created_by='متابعة مروان') DESC")
        dedicated_read = claim.index("(kind='wa_group_read' AND created_by='متابعة تلقائية سكرتارية') DESC")
        general_read = claim.index("(kind='wa_group_read') DESC, id")
        self.assertLess(post, dedicated_read)
        self.assertLess(dedicated_read, general_read)

    def test_diagnostics_never_exposes_identifiers_or_message_content(self):
        import hashlib
        phrase = 'synthetic private proof'
        with patch.dict('os.environ', {'SECRETARY_GROUP_BIND_SHA256': hashlib.sha256(phrase.encode()).hexdigest()}):
            result = sg.identity_diagnostics([
                {'id': 'false_123456789@g.us_TOKEN123', 'text': phrase},
                {'id': 'false_987654321@g.us_OTHER', 'text': 'private data'},
            ])
        self.assertEqual(result['strict_unique'], 2)
        self.assertEqual(result['group_suffix_unique'], 2)
        self.assertTrue(result['proof_seen'])
        self.assertNotIn('123456789', str(result))
        self.assertNotIn('TOKEN123', str(result))
        self.assertNotIn(phrase, str(result))
        self.assertNotIn('private data', str(result))

    def test_owner_proof_bound_to_opaque_message_only(self):
        from unittest.mock import MagicMock
        phrase = 'synthetic owner challenge'
        original = {'id': 'opaqueMessageKeyABC123', 'text': phrase}
        after = {'id': 'opaqueMessageKeyNEW456', 'text': 'وكيل: تقرير اليوم'}
        before = {'id': 'opaqueMessageKeyOLD456', 'text': 'وكيل: تقرير سابق'}
        env = {'SECRETARY_GROUP_ENABLED': '1', 'SECRETARY_GROUP_JID': '',
               'SECRETARY_GROUP_BIND_SHA256': sg.sha(phrase)}
        c = MagicMock()
        pin = [None]
        def execute(sql, params=()):
            r = MagicMock()
            if 'SELECT jid FROM secretary_group_identity' in sql:
                r.fetchone.return_value = {'jid': pin[0]} if pin[0] else None
            if 'FROM whatsapp_group_messages' in sql:
                r.fetchall.return_value = []
            if 'INSERT INTO secretary_group_identity' in sql:
                pin[0] = params[0]
            return r
        c.execute.side_effect = execute
        ctx = MagicMock()
        ctx.__enter__.return_value = c
        with patch.dict('os.environ', env), patch.object(sg, 'db', return_value=ctx):
            self.assertIsNone(sg.observe(sg.TITLE, [after]))
            self.assertIsNone(sg.observe(sg.TITLE, [{**original, 'id': 'false_123@c.us_A'}]))
            self.assertIsNone(sg.observe(sg.TITLE, [original, {**original, 'id': 'differentID'}]))
            self.assertIsNone(sg.observe(sg.TITLE, [original, {'id': 'false_1@g.us_A'}, {'id': 'false_2@g.us_A'}]))
            self.assertIsNone(sg.observe('قروب آخر', [original]))
            bound = sg.observe(sg.TITLE, [before, original, after])
            self.assertEqual(bound, 'anchor:' + sg.sha(original['id']) + ':' + sg.sha(phrase))
            self.assertEqual(sg.observe(sg.TITLE, [original, after]), bound)
            self.assertIsNone(sg.observe(sg.TITLE, [{**original, 'id': 'differentID'}]))
            self.assertIsNone(sg.observe(sg.TITLE, [after]))
            self.assertFalse(sg.member_after_anchor(bound, 'waweb:' + before['id'], before['text'], [before, original, after]))
            self.assertTrue(sg.member_after_anchor(bound, 'waweb:' + after['id'], after['text'], [before, original, after]))
            self.assertFalse(sg.member_after_anchor(bound, 'waweb:other', after['text'], [original, after]))

    def test_anchor_cannot_override_configured_or_historical_identity(self):
        from unittest.mock import MagicMock
        phrase = 'synthetic owner challenge'
        message = {'id': 'opaqueKey12345', 'text': phrase}
        c = MagicMock()
        ctx = MagicMock()
        ctx.__enter__.return_value = c
        def execute(sql, params=()):
            r = MagicMock()
            if 'SELECT jid FROM secretary_group_identity' in sql:
                r.fetchone.return_value = None
            if 'FROM whatsapp_group_messages' in sql:
                r.fetchall.return_value = [{'message_id': 'true_123@g.us_ABC', 'group_name': sg.FORMER}]
            return r
        c.execute.side_effect = execute
        with patch.dict('os.environ', {'SECRETARY_GROUP_ENABLED': '1',
                    'SECRETARY_GROUP_BIND_SHA256': sg.sha(phrase), 'SECRETARY_GROUP_JID': ''}), patch.object(sg, 'db', return_value=ctx):
            self.assertIsNone(sg.observe(sg.TITLE, [message]))
            with patch.dict('os.environ', {'SECRETARY_GROUP_JID': '456@g.us'}):
                self.assertIsNone(sg.observe(sg.TITLE, [message]))

    def test_anchor_post_guard_and_old_runner_exclusion(self):
        from unittest.mock import MagicMock
        from pathlib import Path
        import app
        jid = 'anchor:' + sg.sha('opaqueId') + ':' + sg.sha('proof')
        c = MagicMock()
        c.execute.return_value.fetchone.return_value = {'display_title': sg.TITLE}
        ctx = MagicMock()
        ctx.__enter__.return_value = c
        runner = MagicMock()
        runner.create_task.return_value = (321, '')
        with patch.dict('os.environ', {'SECRETARY_GROUP_ENABLED': '1'}), patch.object(sg, 'db', return_value=ctx), patch.object(sg, 'current_jid', return_value=jid), patch.object(sg, 'test_posted', return_value=False), patch.object(app, 'agent_runner', runner, create=True):
            self.assertIsNone(sg.post('private notice'))
            runner.create_task.assert_not_called()
            self.assertEqual(sg.post(sg.TEST_NOTICE, _test=True), 321)
            params = runner.create_task.call_args.args[1]
            self.assertEqual(params['expected_group_anchor'], jid)
            self.assertNotIn('expected_group_jid', params)
        source = (Path(__file__).resolve().parents[1]/'app/agent_runner.py').read_text()
        self.assertIn("params_json NOT LIKE '%%\"expected_group_anchor\"%%'", source)
        self.assertIn("X-Afaq-Secretary-Anchor", source)

    def test_runner_exact_anchor_text_and_id(self):
        import importlib.util
        from pathlib import Path
        path = Path(__file__).resolve().parents[1]/'desktop-runner/afaq_runner.py'
        spec = importlib.util.spec_from_file_location('secretary_runner_test', path)
        mod = importlib.util.module_from_spec(spec)
        import sys, types
        with patch.dict(sys.modules, {'requests': types.ModuleType('requests')}):
            spec.loader.exec_module(mod)
        anchor = 'anchor:' + sg.sha('opaqueID') + ':' + sg.sha('owner proof')
        m = {'id':'opaqueID','text':'owner proof','collapsed':False}
        self.assertTrue(mod.Task.wa_anchor_matches(anchor, [m]))
        self.assertFalse(mod.Task.wa_anchor_matches(anchor, [{**m,'id':'otherID'}]))
        self.assertFalse(mod.Task.wa_anchor_matches(anchor, [{**m,'text':'wrong proof'}]))
        self.assertFalse(mod.Task.wa_anchor_matches(anchor, [m,m]))
        self.assertFalse(mod.Task.wa_anchor_matches(anchor, [{**m,'collapsed':True}]))

    def test_recovery_is_test_only_and_requires_terminal_preflight_failure(self):
        from unittest.mock import MagicMock
        c = MagicMock()
        c.execute.return_value.fetchone.return_value = {'id': 101}
        self.assertTrue(sg.recover_test_preflight(c))
        sql, params = c.execute.call_args.args
        self.assertIn("t.status='failed'", sql)
        self.assertIn("o.preflight_retries=0", sql)
        self.assertIn("NOT EXISTS", sql)
        self.assertIn("s.ok OR s.text<>%s", sql)
        self.assertIn("NOT (t.params_json::jsonb ? 'file_b64')", sql)
        self.assertEqual(params[0], sg.TEST_NOTICE)
        self.assertEqual(params[2], sg.HEADER + 'تنبيه الإدارة\n' + sg.TEST_NOTICE)
        self.assertEqual(params[3:], (sg.PREFLIGHT_BROWSER_CLOSED, sg.PREFLIGHT_BROWSER_CLOSED))
        c.execute.return_value.fetchone.return_value = None
        self.assertFalse(sg.recover_test_preflight(c))

    def test_owner_confirmation_is_exact_one_time_test_only(self):
        from unittest.mock import MagicMock
        c = MagicMock()
        jid = 'anchor:' + sg.sha('id') + ':' + sg.sha('proof')
        with patch.dict('os.environ', {'SECRETARY_GROUP_OWNER_CONFIRMED_TEST_TASK_ID': ''}):
            self.assertFalse(sg.accept_owner_confirmed_test(c, jid))
            c.execute.assert_not_called()
        with patch.dict('os.environ', {'SECRETARY_GROUP_OWNER_CONFIRMED_TEST_TASK_ID': '3023'}):
            c.execute.return_value.fetchone.return_value = {'id': 20}
            self.assertTrue(sg.accept_owner_confirmed_test(c, jid))
            sql, params = c.execute.call_args.args
            self.assertIn("o.state='uncertain'", sql)
            self.assertIn("t.status='failed'", sql)
            self.assertIn("t.params_json::jsonb->>'expected_group_anchor'=%s", sql)
            self.assertEqual(params, (3023, sg.TEST_NOTICE, sg.PURPOSE, jid,
                sg.HEADER + 'تنبيه الإدارة\n' + sg.TEST_NOTICE, sg.UNCERTAIN_CONFIRMATION_ERROR))
            self.assertFalse(sg.accept_owner_confirmed_test(c, '123@g.us'))

    def test_secretary_drafts_are_guarded_before_send_and_old_runner_blocked(self):
        from pathlib import Path
        root = Path(__file__).resolve().parents[1]
        runner = (root/'desktop-runner/afaq_runner.py').read_text()
        method = runner.split('def do_wa_group_post(self):', 1)[1].split('WA_ROWS_JS =', 1)[0]
        self.assertLess(method.index('مسودة موجودة'), method.index('if doc:'))
        self.assertLess(method.index('نص خانة الكتابة لا يطابق'), method.index("page.keyboard.press('Enter')"))
        self.assertIn('X-Afaq-Secretary-Clean', runner)
        self.assertIn('X-Afaq-Secretary-Clean', (root/'app/agent_runner.py').read_text())

    def test_windows_supervisor_waits_across_update_and_crash(self):
        import importlib.util
        import sys, types
        from pathlib import Path
        from unittest.mock import MagicMock
        spec = importlib.util.spec_from_file_location('runner_supervisor_test',
                 Path(__file__).resolve().parents[1]/'desktop-runner/afaq_runner.py')
        mod = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {'requests': types.ModuleType('requests')}):
            spec.loader.exec_module(mod)
        a, b, c = MagicMock(), MagicMock(), MagicMock()
        a.wait.return_value, b.wait.return_value, c.wait.return_value = mod.RESTART_AFTER_UPDATE, 1, 0
        with patch.object(mod.subprocess, 'Popen', side_effect=[a, b, c]) as spawn, patch.object(mod.time, 'sleep') as sleep:
            self.assertEqual(mod.supervise_windows_runner(), 0)
            self.assertEqual(spawn.call_count, 3)
            self.assertTrue(all(x.kwargs['env'][mod.SUPERVISED] == '1' for x in spawn.call_args_list))
            sleep.assert_called_once_with(10)
            a.wait.assert_called_once()
            b.wait.assert_called_once()
            c.wait.assert_called_once()

    def test_windows_supervisor_does_not_restart_intentional_stop(self):
        import importlib.util
        import sys, types
        from pathlib import Path
        from unittest.mock import MagicMock
        spec = importlib.util.spec_from_file_location('runner_supervisor_stop_test',
                 Path(__file__).resolve().parents[1]/'desktop-runner/afaq_runner.py')
        mod = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {'requests': types.ModuleType('requests')}):
            spec.loader.exec_module(mod)
        child = MagicMock()
        child.wait.return_value = 0xC000013A
        with patch.object(mod.subprocess, 'Popen', return_value=child) as spawn:
            self.assertEqual(mod.supervise_windows_runner(), 0)
            spawn.assert_called_once()

    def test_history_lookup_requires_original_message_and_same_recent_view(self):
        import importlib.util
        import sys, types
        from pathlib import Path
        from unittest.mock import MagicMock
        spec = importlib.util.spec_from_file_location('runner_history_test',
                 Path(__file__).resolve().parents[1]/'desktop-runner/afaq_runner.py')
        mod = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {'requests': types.ModuleType('requests')}):
            spec.loader.exec_module(mod)
        task = object.__new__(mod.Task)
        task.wait = MagicMock()
        proof = {'id': 'challengeOriginal','text': 'owner proof','collapsed':False}
        newest = {'id': 'newestActual','text': 'recent message','collapsed':False}
        anchor = 'anchor:' + sg.sha(proof['id']) + ':' + sg.sha(proof['text'])
        page = MagicMock()
        page.locator.return_value.first.inner_text.return_value = sg.TITLE
        page.evaluate.side_effect = [[newest], True, [proof], True, [newest]]
        found, view = task.wa_find_history_anchor(page, sg.TITLE, anchor)
        self.assertEqual(found, {'id': proof['id'], 'text': proof['text']})
        self.assertEqual(view, task.wa_view_keys([newest]))
        self.assertEqual(page.evaluate.call_args_list[1].args[1], 'older')
        self.assertEqual(page.evaluate.call_args_list[3].args[1], 'bottom')
        page.evaluate.side_effect = [[newest], True, [proof], True, [{'id':'different','text':'recent message'}]]
        self.assertEqual(task.wa_find_history_anchor(page, sg.TITLE, anchor), (None, set()))
        page.locator.return_value.first.inner_text.return_value = 'قروب آخر'
        self.assertEqual(task.wa_find_history_anchor(page, sg.TITLE, anchor), (None, set()))

    def test_historical_proof_does_not_admit_other_group_or_messages_before_proof(self):
        proof = {'id':'exactProof','text':'owner proof'}
        recent = {'id':'recent','text':'وكيل: الحالة'}
        other = {'id':'other','text':'وكيل: قديم'}
        anchor = 'anchor:' + sg.sha(proof['id']) + ':' + sg.sha(proof['text'])
        self.assertTrue(sg.member_after_anchor(anchor, 'waweb:recent', recent['text'], [proof,recent]))
        self.assertFalse(sg.member_after_anchor(anchor, 'waweb:other', other['text'], [other,proof,recent]))
        self.assertFalse(sg.member_after_anchor(anchor, 'waweb:recent', recent['text'], [{**proof,'id':'copy'},recent]))


    def test_amjad_policy_uses_current_authorized_statement_target(self):
        # Keep agent-facing guidance aligned with the protected sender. No DB or WhatsApp actions.
        import ast
        from pathlib import Path
        root = Path(__file__).resolve().parents[1]
        tree = ast.parse((root / 'app/command_agent.py').read_text(encoding='utf-8'))
        descriptions = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant)
                        and isinstance(n.value, str) and n.value.startswith('أمجد — حسابات الشدريسي:')]
        self.assertEqual(len(descriptions), 1)
        self.assertIn('statement_target()', descriptions[0])
        self.assertIn('سكرتارية آفاق طويق', descriptions[0])
        self.assertIn('Never bypass identity verification', descriptions[0])
        office = ast.parse((root / 'app/virtual_office.py').read_text(encoding='utf-8'))
        scope = next(n for n in office.body if isinstance(n, ast.FunctionDef) and n.name == 'scope')
        self.assertTrue(any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                            and n.func.id == 'statement_target' for n in ast.walk(scope)))
        roles = [n.value for n in ast.walk(office) if isinstance(n, ast.Constant)
                 and isinstance(n.value, str) and n.value.startswith('أنت أمجد، مدير مجموعة الشدريسي')]
        self.assertEqual(len(roles), 1)
        self.assertIn('سكرتارية آفاق طويق', roles[0])
        self.assertIn('لا تتجاوز التحقق', roles[0])


class DeferredFileTest(unittest.TestCase):
    """Request #1 (23 Dec 2026): an approved statement waits for re-verification instead of failing."""

    @staticmethod
    def _module(name, **attrs):
        """Stand-in for a sibling module that needs the shared database at import time."""
        import sys
        import types
        import app
        from unittest.mock import MagicMock
        fake = types.SimpleNamespace(**{k: MagicMock(**v) if isinstance(v, dict) else v for k, v in attrs.items()})
        return patch.dict(sys.modules, {'app.' + name: fake}), patch.object(app, name, fake, create=True), fake

    def _ctx(self, c):
        from unittest.mock import MagicMock
        ctx = MagicMock()
        ctx.__enter__.return_value = c
        return ctx

    def test_defer_file_stores_pdf_and_requests_a_read(self):
        from unittest.mock import MagicMock
        c = MagicMock()
        calls = []
        def execute(sql, params=()):
            calls.append((sql, params))
            r = MagicMock()
            r.fetchone.return_value = None if sql.lstrip().startswith('UPDATE') else {'id': 9}
            return r
        c.execute.side_effect = execute
        mods, attr, follow = self._module('wa_follow', secretary_tick={})
        with patch.dict('os.environ', {'SECRETARY_GROUP_ENABLED': '1'}), patch.object(sg, 'db', return_value=self._ctx(c)), \
                patch.object(sg, 'init'), mods, attr:
            self.assertEqual(sg.defer_file('كشف الشدريسي 2026-12.pdf', 'QUJD'), 9)
            follow.secretary_tick.assert_called_once()
        insert = [p for s, p in calls if s.startswith('INSERT INTO secretary_group_outbox')]
        self.assertEqual(len(insert), 1)
        self.assertEqual(sg.attachment_of({'attachment_json': insert[0][1]}),
                         {'file_name': 'كشف الشدريسي 2026-12.pdf', 'file_b64': 'QUJD'})

    def test_defer_file_disabled_does_nothing(self):
        with patch.dict('os.environ', {'SECRETARY_GROUP_ENABLED': '0'}), patch.object(sg, 'db') as db:
            self.assertIsNone(sg.defer_file('x.pdf', 'QUJD'))
            db.assert_not_called()

    def test_attachment_of_rejects_bad_payloads(self):
        self.assertIsNone(sg.attachment_of({'attachment_json': None}))
        self.assertIsNone(sg.attachment_of({'attachment_json': 'not json'}))
        self.assertIsNone(sg.attachment_of({'attachment_json': '{"file_name": "a.pdf"}'}))

    def test_flush_posts_deferred_pdf_only_through_verified_post(self):
        import json
        from unittest.mock import MagicMock
        mods, attr, _ = self._module('mgmt_group', runner_online={'return_value': True})
        c = MagicMock()
        served = {'n': 0}
        def execute(sql, params=()):
            r = MagicMock()
            if 'FROM secretary_group_outbox WHERE state' in sql:
                served['n'] += 1
                r.fetchone.return_value = {'id': 4, 'body': 'ملف: كشف.pdf',
                    'attachment_json': json.dumps({'file_name': 'كشف.pdf', 'file_b64': 'QUJD'})} if served['n'] == 1 else None
            else:
                r.fetchone.return_value = None
            return r
        c.execute.side_effect = execute
        with patch.dict('os.environ', {'SECRETARY_GROUP_ENABLED': '1'}), patch.object(sg, 'db', return_value=self._ctx(c)), \
                mods, attr, patch.object(sg, 'archive_old_notices'), \
                patch.object(sg, 'current_jid', return_value='120363123456789@g.us'), \
                patch.object(sg, 'accept_owner_confirmed_test'), patch.object(sg, 'recover_test_preflight'), \
                patch.object(sg, 'post', return_value=55) as post:
            self.assertEqual(sg.flush(), 1)
        post.assert_called_once_with('', file_name='كشف.pdf', file_b64='QUJD')

    def test_flush_waits_while_group_unverified(self):
        from unittest.mock import MagicMock
        mods, attr, _ = self._module('mgmt_group', runner_online={'return_value': True})
        with patch.dict('os.environ', {'SECRETARY_GROUP_ENABLED': '1'}), patch.object(sg, 'db', return_value=self._ctx(MagicMock())), \
                mods, attr, patch.object(sg, 'archive_old_notices'), \
                patch.object(sg, 'current_jid', return_value=None), patch.object(sg, 'post') as post:
            self.assertEqual(sg.flush(), 0)
        post.assert_not_called()


def test_reanchor_moves_proof_only_from_the_current_one_and_normalized_text_matches():
    """Owner 25 Dec 2026: the proof drifted out of reach and every secretary post failed for two days."""
    import hashlib
    import os
    import uuid
    from contextlib import contextmanager
    import pytest
    url = os.getenv('SECRETARY_GROUP_TEST_URL')
    if not url:
        pytest.skip('isolated secretary PostgreSQL not available')
    import psycopg
    from psycopg import sql
    from psycopg.rows import dict_row
    schema = 'secretary_test_' + uuid.uuid4().hex
    @contextmanager
    def isolated_db():
        with psycopg.connect(url, row_factory=dict_row) as conn:
            conn.execute(sql.SQL('SET search_path TO {}').format(sql.Identifier(schema)))
            yield conn
    from app import secretary_group as sg
    h = lambda v: hashlib.sha256(v.encode()).hexdigest()
    msgs = [{'id': 'ID-NEW', 'text': 'إشعار المكتب\nسطر  ثاني'}]
    new = 'anchor:' + h('ID-NEW') + ':' + h('إشعار المكتب سطر ثاني')
    assert sg.anchor_position(new, msgs) == 0
    old = 'anchor:' + h('ID-OLD') + ':' + h('phrase')
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute(sql.SQL('CREATE SCHEMA {}').format(sql.Identifier(schema)))
    try:
        with patch.object(sg, 'db', isolated_db):
            with sg.db() as c:
                sg.init(c)
                c.execute('DELETE FROM secretary_group_identity')
                c.execute("INSERT INTO secretary_group_identity(singleton,jid,verified_at,display_title) VALUES(1,%s,NOW(),'x')", (old,))
            assert sg.reanchor('anchor:' + 'a' * 64 + ':' + 'b' * 64, new) is False
            assert sg.reanchor(old, 'not-an-anchor') is False
            assert sg.reanchor(old, new) is True
            with sg.db() as c:
                assert c.execute('SELECT jid FROM secretary_group_identity').fetchone()['jid'] == new
                c.execute('DELETE FROM secretary_group_identity')
    finally:
        with psycopg.connect(url, autocommit=True) as conn:
            conn.execute(sql.SQL('DROP SCHEMA {} CASCADE').format(sql.Identifier(schema)))
