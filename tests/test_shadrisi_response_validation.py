"""Regression tests for #526; no real database, model API or WhatsApp calls."""
import datetime as dt
import json
import os
import sys
import types
import unittest
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

from app import shadrisi_exchange as sx


SALE = {'kind': 'sale', 'amount': '5000', 'currency': 'SAR'}
PAYMENT = {'kind': 'payment', 'amount': '1000', 'currency': 'SAR'}


def item(mid, entries):
    return {'id': mid, 'entries': entries}


A = item(5, [SALE])
B = item(6, [])


def wrapped(*items):
    return json.dumps({'items': items}, ensure_ascii=False)


def lines(*items):
    return '\n'.join(json.dumps(i, ensure_ascii=False) for i in items)


# Each must fail for a two-message batch, before writing even the first message.
BAD_RESPONSES = {
    'wrapped missing id': wrapped(A),
    'single missing id': json.dumps(A),
    'array missing id': json.dumps([A]),
    'sequence missing id': lines(A, {'items': []}),
    'fenced missing id': '```json\n' + wrapped(A) + '\n```',
    'empty string': '',
    'whitespace': ' \n\t',
    'empty fence': '```json\n```',
    'no JSON': 'لم أتمكن من القراءة',
    'empty wrapper': wrapped(),
    'empty object': '{}',
    'empty array': '[]',
    'empty fragment after full answer': lines({'items': [A, B]}, {'items': []}),
    'null root': 'null',
    'null items': '{"items":null}',
    'object items': '{"items":{"id":5,"entries":[]}}',
    'string items': '{"items":"[]"}',
    'missing entries': wrapped(A, {'id': 6}),
    'null entries': wrapped(A, item(6, None)),
    'object entries': wrapped(A, item(6, SALE)),
    'string entries': wrapped(A, item(6, '[]')),
    'false entries': wrapped(A, item(6, False)),
    'numeric entries': wrapped(A, item(6, 0)),
    'non-object entry': wrapped(A, item(6, [None])),
    'scalar entry': wrapped(A, item(6, ['sale'])),
    'unknown kind': wrapped(A, item(6, [{'kind': 'other'}])),
    'missing kind': wrapped(A, item(6, [{}])),
    'none kind instead of empty list': wrapped(A, item(6, [{'kind': 'none'}])),
    'mixed good and bad entries': wrapped(A, item(6, [PAYMENT, None])),
    'non-object item': wrapped(A, B, None),
    'missing item id': wrapped(A, {'entries': []}),
    'bad id': wrapped(A, item('six', [])),
    'boolean id': wrapped(A, item(True, [])),
    'float id': wrapped(A, item(6.0, [])),
    'unexpected id replacing expected': wrapped(A, item(7, [])),
    'unexpected extra id': wrapped(A, B, item(7, [])),
    'duplicate wrapped id': wrapped(A, A, B),
    'duplicate string/int id': wrapped(A, item('5', [SALE]), B),
    'duplicate conflicting id': wrapped(A, item(5, []), B),
    'duplicate empty id': wrapped(A, B, B),
    'duplicate array id': json.dumps([A, B, A]),
    'duplicate line id': lines(A, B, A),
    'duplicate mixed id': lines({'items': [A, B]}, A),
    'duplicate entry': wrapped(item(5, [SALE, SALE]), B),
    'duplicate normalized entry': wrapped(item(5, [SALE, {'currency': 'SAR', 'amount': 5000, 'kind': 'sale'}]), B),
    'duplicate JSON items key': '{"items":[],"items":[' + json.dumps(A) + ',' + json.dumps(B) + ']}',
    'duplicate JSON id key': json.dumps(A) + '\n' + '{"id":7,"id":6,"entries":[]}',
    'duplicate JSON entries key': json.dumps(A) + '\n' + '{"id":6,"entries":[{"kind":"sale"}],"entries":[]}',
    'malformed JSON': '{"items":[{"id":5 "entries":[]}]}',
    'truncated wrapper': wrapped(A, B)[:-1],
    'truncated last object': lines(A, B)[:-1],
    'trailing truncated object': lines(A, B) + '\n{"id":',
    'trailing comma': lines(A, B) + ',',
    'truncated array': json.dumps([A, B])[:-1],
    'truncated fence': '```json\n' + wrapped(A, B),
    'trailing non-JSON': wrapped(A, B) + '\nmore',
    'non-finite number': wrapped(item(5, [{'kind': 'sale', 'amount': 'NaN'}]), B),
}


class ParserTests(unittest.TestCase):
    def test_complete_response_shapes(self):
        expected = {5: [SALE], 6: []}
        for reply in (
            wrapped(A, B), wrapped(B, A), lines(A, B), lines({'items': [A]}, {'items': [B]}),
            lines({'items': [A]}, B), json.dumps([A, B]), json.dumps(A) + ',' + json.dumps(B),
            json.dumps(A) + json.dumps(B), '```json\n' + wrapped(A, B) + '\n```',
            wrapped(item('5', [SALE]), B),
        ):
            with self.subTest(reply=reply):
                self.assertEqual(sx.parse_entries(reply, [5, 6]), expected)

    def test_single_message_explicitly_empty(self):
        for reply in (json.dumps(B), wrapped(B), json.dumps([B])):
            with self.subTest(reply=reply):
                self.assertEqual(sx.parse_entries(reply, [6]), {6: []})

    def test_all_messages_explicitly_empty(self):
        self.assertEqual(sx.parse_entries(wrapped(item(5, []), B), [5, 6]), {5: [], 6: []})

    def test_multiple_distinct_entries_and_nullable_financial_fields(self):
        entries = [SALE, PAYMENT, {'kind': 'transfer', 'amount': None}]
        self.assertEqual(sx.parse_entries(wrapped(item(5, entries), B), [5, 6]), {5: entries, 6: []})

    def test_same_values_in_different_messages_are_not_deduplicated(self):
        self.assertEqual(sx.parse_entries(wrapped(A, item(6, [SALE])), [5, 6]), {5: [SALE], 6: [SALE]})

    def test_bad_responses_are_rejected(self):
        for name, reply in BAD_RESPONSES.items():
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    sx.parse_entries(reply, [5, 6])


def message(mid, group='حسابات الشدريسي'):
    return {'id': mid, 'group_name': group, 'sender_name': 'test', 'text': 'test',
            'at': dt.datetime(2026, 12, 17, tzinfo=dt.timezone.utc)}


class MemoryDB:
    """Simulate the selection, source-row lock/recheck, UNIQUE key and batch rollback.
    The production sync and _store run unmocked; unexpected SQL fails the test.
    """
    def __init__(self, messages=None):
        self.messages = messages if messages is not None else [message(5), message(6)]
        self.ledger = {}
        self.locked = set()
        self.insert_attempts = []
        self.fail_on = None
        self.lock_attempts = 0

    def has_entries(self, mid):
        return any(key[0] == mid for key in self.ledger)

    @contextmanager
    def db(self):
        before = self.ledger.copy()
        self.locked = set()
        try:
            yield self
        except Exception:
            self.ledger = before
            raise
        finally:
            self.locked = set()

    def execute(self, sql, params=()):
        sql = ' '.join(sql.split())
        rows = []
        if sql.startswith('SELECT m.id,'):
            rows = [m for m in self.messages if not self.has_entries(m['id'])][:params[0]]
        elif sql == 'SELECT id FROM whatsapp_group_messages WHERE id=%s FOR UPDATE':
            mid = params[0]
            if any(m['id'] == mid for m in self.messages):
                self.locked.add(mid)
                rows = [{'id': mid}]
            self.lock_attempts += 1
        elif sql == 'SELECT 1 FROM shadrisi_entries WHERE group_message_id=%s LIMIT 1':
            mid = params[0]
            assert mid in self.locked
            rows = [{'exists': 1}] if self.has_entries(mid) else []
        elif sql.startswith('SELECT 1 FROM shadrisi_entries WHERE group_message_id<0'):
            pass  # no manual transfers/sales in these fixtures
        elif sql.startswith('INSERT INTO shadrisi_entries('):
            mid, seq, kind = params[:3]
            self.insert_attempts.append((mid, seq, kind))
            if self.fail_on == mid:
                raise RuntimeError('simulated storage failure')
            assert 'ON CONFLICT(group_message_id,seq) DO NOTHING' in sql
            # This emulates only the existing unique key; a longer competing
            # extraction could still append seq=1 unless sync re-checks the message.
            self.ledger.setdefault((mid, seq), kind)
        else:
            raise AssertionError('unexpected SQL: ' + sql)
        return types.SimpleNamespace(fetchall=lambda: rows, fetchone=lambda: rows[0] if rows else None)

    @contextmanager
    def installed(self):
        with patch.dict(sys.modules, {'app.storage': types.SimpleNamespace(db=self.db)}), patch.object(sx, 'init'):
            yield self


class SyncTests(unittest.TestCase):
    def test_each_bad_raw_answer_leaves_batch_unread_and_retries_once(self):
        for name, reply in BAD_RESPONSES.items():
            with self.subTest(name=name), MemoryDB().installed() as db:
                with self.assertRaises(ValueError):
                    sx.sync(model=lambda g, ms: sx.parse_entries(reply, [m['id'] for m in ms]))
                self.assertEqual(db.ledger, {})
                self.assertEqual(db.insert_attempts, [])
                self.assertEqual(db.lock_attempts, 0)
                seen = []

                def good(group, messages):
                    seen.append([m['id'] for m in messages])
                    return sx.parse_entries(wrapped(A, B), seen[-1])

                self.assertEqual(sx.sync(model=good), (2, 1))
                self.assertEqual(sx.sync(model=good), (0, 0))
                self.assertEqual(seen, [[5, 6]])
                self.assertEqual(db.ledger, {(5, 0): 'sale', (6, 0): 'none'})

    def test_injected_model_must_also_return_complete_valid_mapping(self):
        bad = [
            {}, {5: [SALE]}, {5: [SALE], 6: None}, {5: [SALE], 6: {}},
            {5: [SALE], 6: [None]}, {5: [SALE, SALE], 6: []},
            {5: [SALE], 6: [{'kind': 'none'}]}, {5: [SALE], 6: [], 7: []},
            {'5': [SALE], 6: []}, {5: [SALE], 6.0: []}, [],
        ]
        for reply in bad:
            with self.subTest(reply=reply), MemoryDB().installed() as db:
                with self.assertRaises(ValueError):
                    sx.sync(model=lambda g, ms: reply)
                self.assertFalse(db.insert_attempts)
                self.assertEqual(sx.sync(model=lambda g, ms: {5: [SALE], 6: []}), (2, 1))
                self.assertEqual(sx.sync(model=lambda g, ms: {5: [SALE], 6: []}), (0, 0))

    def test_model_unavailable_is_not_an_empty_result(self):
        with MemoryDB().installed() as db:
            self.assertEqual(sx.sync(model=lambda g, ms: None), (2, 0))
            self.assertFalse(db.insert_attempts)
            self.assertEqual(sx.sync(model=lambda g, ms: {5: [SALE], 6: []}), (2, 1))

    def test_explicitly_empty_messages_are_written_only_once(self):
        with MemoryDB().installed() as db:
            self.assertEqual(sx.sync(model=lambda g, ms: {5: [], 6: []}), (2, 0))
            self.assertEqual(sx.sync(model=lambda g, ms: self.fail('already read')), (0, 0))
            self.assertEqual(db.ledger, {(5, 0): 'none', (6, 0): 'none'})

    def test_failure_in_later_batch_does_not_reprocess_committed_batch(self):
        messages = [message(mid) for mid in range(1, 32)]
        with MemoryDB(messages).installed() as db:
            def first(group, part):
                return {m['id']: [SALE] for m in part} if len(part) == 30 else {}

            with self.assertRaises(ValueError):
                sx.sync(model=first)
            self.assertEqual(set(db.ledger), {(mid, 0) for mid in range(1, 31)})
            seen = []

            def good(group, part):
                seen.extend(m['id'] for m in part)
                return {m['id']: [SALE, PAYMENT] for m in part}

            self.assertEqual(sx.sync(model=good), (1, 2))
            self.assertEqual(sx.sync(model=good), (0, 0))
            self.assertEqual(seen, [31])
            self.assertEqual(len(db.ledger), 32)

    def test_write_failure_rolls_back_whole_batch_and_can_retry(self):
        with MemoryDB().installed() as db:
            db.fail_on = 6
            with self.assertRaises(RuntimeError):
                sx.sync(model=lambda g, ms: {5: [SALE], 6: [PAYMENT]})
            self.assertEqual(db.ledger, {})
            db.fail_on = None
            self.assertEqual(sx.sync(model=lambda g, ms: {5: [SALE], 6: [PAYMENT]}), (2, 2))
            self.assertEqual(sx.sync(model=lambda g, ms: self.fail('already read')), (0, 0))
            self.assertEqual(db.ledger, {(5, 0): 'sale', (6, 0): 'payment'})

    def test_stale_read_cannot_append_entries_from_a_competing_extraction(self):
        with MemoryDB().installed() as db:
            def delayed(group, part):
                # A second sync finishes while the outer model call is in progress.
                self.assertEqual(sx.sync(model=lambda g, ms: {5: [SALE], 6: []}), (2, 1))
                return {5: [PAYMENT, SALE], 6: [SALE, PAYMENT]}

            self.assertEqual(sx.sync(model=delayed), (2, 0))
            self.assertEqual(db.ledger, {(5, 0): 'sale', (6, 0): 'none'})
            self.assertEqual(db.insert_attempts, [(5, 0, 'sale'), (6, 0, 'none')])


class ModelTransportTests(unittest.TestCase):
    def test_truncated_provider_response_is_not_accepted_even_if_json_is_complete(self):
        for reason in ('max_tokens', 'refusal', 'pause_turn'):
            with self.subTest(reason=reason):
                self._check_transport(reason, ValueError)

    def test_normal_provider_response_is_accepted(self):
        self._check_transport('end_turn', None)

    def test_empty_provider_response_retries_without_marking_messages(self):
        for content in ([], [{'type': 'text', 'text': ''}], [{'type': 'thinking'}]):
            with self.subTest(content=content), MemoryDB().installed() as db:
                response = MagicMock()
                response.json.return_value = {'stop_reason': 'end_turn', 'content': content}
                with patch.dict(os.environ, {'ANTHROPIC_API_KEY': 'unit-test'}), patch('httpx.Client') as client:
                    client.return_value.__enter__.return_value.post.return_value = response
                    with self.assertRaises(ValueError):
                        sx.sync()
                    self.assertEqual(db.insert_attempts, [])
                    response.json.return_value['content'] = [{'type': 'text', 'text': wrapped(A, B)}]
                    self.assertEqual(sx.sync(), (2, 1))
                    self.assertEqual(sx.sync(), (0, 0))

    def _check_transport(self, reason, error):
        response = MagicMock()
        response.json.return_value = {'stop_reason': reason, 'content': [{'type': 'text', 'text': wrapped(A, B)}]}
        with patch.dict(os.environ, {'ANTHROPIC_API_KEY': 'unit-test'}), patch('httpx.Client') as client:
            client.return_value.__enter__.return_value.post.return_value = response
            messages = [message(5), message(6)]
            if error:
                with self.assertRaises(error):
                    sx._model('test', messages)
            else:
                self.assertEqual(sx._model('test', messages), {5: [SALE], 6: []})


if __name__ == '__main__':
    unittest.main()
