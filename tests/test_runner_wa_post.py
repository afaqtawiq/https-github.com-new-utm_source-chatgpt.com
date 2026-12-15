"""Offline regression tests for WhatsApp Web group text confirmation."""
import importlib.util
import json
import pathlib
import shutil
import subprocess
import unittest

_spec = importlib.util.spec_from_file_location('afaq_runner', pathlib.Path(__file__).resolve().parents[1] / 'desktop-runner' / 'afaq_runner.py')
rn = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rn)


def wa_row(id, text='', direction='outgoing', truncated=False):
    return dict(id=id, text=text, direction=direction, truncated=truncated)


def _mock_group_post(text, snapshots, expanded_rows=None):
    """Exercise the actual send-verification loop with a fake page; no browser, API or network."""
    from types import SimpleNamespace
    from unittest.mock import Mock

    class Page:
        url = 'https://web.whatsapp.com/'
        def __init__(self):
            self.keyboard = Mock()
            self.rows = snapshots[0]
            self.expansions = []
            self.polls = 0
        def bring_to_front(self): pass
        def locator(self, selector):
            return SimpleNamespace(count=lambda: 1, last=SimpleNamespace(click=lambda **kw: None))
        def evaluate(self, js, ids=None):
            assert js == rn.Task.WA_ROWS_JS
            if ids is not None:
                self.expansions.extend(ids)
                self.rows = expanded_rows if expanded_rows is not None else self.rows
            return self.rows

    page = Page()
    task = object.__new__(rn.Task)
    task.params = {'group': 'offline test', 'text': text}
    task.context = SimpleNamespace(pages=[page])
    task.poll = Mock()
    task.wa_open_chat = Mock(return_value='offline test')
    task.step = Mock()

    def wait(p, seconds):
        assert p is page
        if seconds == 2:
            page.polls += 1
            page.rows = snapshots[min(page.polls, len(snapshots) - 1)]
    task.wait = wait
    return task, page


class GroupPostTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'Node is required for the offline DOM double')
    def test_actual_javascript_offline_dom(self):
        proc = subprocess.run(['node', str(pathlib.Path(__file__).parent / 'fixtures' / 'wa_post_page.js')],
                              input=json.dumps(rn.Task.WA_ROWS_JS), text=True, capture_output=True, timeout=15)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_group_post_is_recognised_as_whatsapp_web_shows_it(self):
        """Emoji images, formatting, Arabic, and multiline statements remain verifiable."""
        lines = ['📒 كشف حسابات الشدريسي — 2026-12', 'رصيد الجنيه: المباع 10 = *الباقي* 5', '⚠️ 3 قيد ناقص رقم (السعر غير مكتوب)']
        shown = '📒 كشف حسابات الشدريسي — 2026-12\nرصيد الجنيه: المباع 10 = الباقي 5\n⚠ 3 قيد ناقص رقم (السعر غير مكتوب)'
        old = wa_row('a', shown)
        posted = rn.Task.wa_posted
        assert posted(lines, {'a'}, [old, wa_row('b', shown)])
        assert not posted(lines, {'a'}, [old])
        assert not posted(lines, {'a'}, [old, wa_row('b', shown, 'incoming')])
        assert not posted(lines, set(), [wa_row('b', shown, None)])
        assert not posted(lines, set(), [wa_row('', shown)])
        assert not posted(lines, set(), [wa_row('b', shown.replace('10 =', '11 ='))])
        assert not posted(lines, set(), [wa_row('b', shown.split('\n')[0])])
        assert not posted(lines, set(), [wa_row('b', shown.split('\n')[0] + '…', truncated=True)])
        assert rn.Task.wa_expandable(lines, set(), [wa_row('b', shown.split('\n')[0] + '…', truncated=True)]) == ['b']
        assert rn.Task.wa_expandable(lines, {'b'}, [wa_row('b', shown.split('\n')[0], truncated=True)]) == []
        assert rn.Task.wa_expandable(lines, set(), [wa_row('c', shown.split('\n')[0], 'incoming', True)]) == []

    def test_group_post_symbol_only_requires_outgoing_matching_content(self):
        posted = rn.Task.wa_posted
        for message in ('👍', '⚠️', '!!!', '***', '👩‍💻', '👍🏽'):
            assert posted([message], set(), [wa_row('new', message)])
            assert not posted([message], set(), [wa_row('new', message, 'incoming')])
            assert not posted([message], set(), [wa_row('new', message, None)])
            assert not posted([message], set(), [wa_row('new', '')])
            assert not posted([message], set(), [wa_row('new', 'تمام')])
            assert not posted([message], {'old'}, [wa_row('old', message)])
        assert not posted(['👍'], set(), [wa_row('new', '👎')])
        assert not posted(['***'], set(), [wa_row('new', '*')])
        assert not posted(['👍🏽'], set(), [wa_row('new', '👍')])
        assert posted(['⚠️'], set(), [wa_row('new', '⚠')])

    def test_group_post_waits_past_concurrent_incoming_and_other_outgoing(self):
        old = wa_row('old', '👍')
        incoming = wa_row('incoming', '👍', 'incoming')
        unrelated = wa_row('other-outgoing', '👎')
        task, page = _mock_group_post('👍', [[old], [old, incoming], [old, incoming, unrelated],
                                          [old, incoming, unrelated, wa_row('sent', '👍')]])
        assert task.do_wa_group_post() is True
        assert page.polls == 3
        page.keyboard.press.assert_called_once_with('Enter')
        task.step.assert_called_once()

    def test_group_post_times_out_if_only_other_messages_arrive(self):
        old = wa_row('old', '👍')
        task, page = _mock_group_post('👍', [[old], [old, wa_row('incoming', '👍', 'incoming'),
                                                  wa_row('wrong', '👎'), wa_row('unknown', '👍', None),
                                                  wa_row('empty', '')]])
        with self.assertRaisesRegex(ValueError, 'ما ظهرت'):
            task.do_wa_group_post()
        assert page.polls == 6
        page.keyboard.press.assert_called_once_with('Enter')
        task.step.assert_not_called()

    def test_group_post_expands_only_new_outgoing_and_checks_full_long_text(self):
        prefix = 'كشف حسابات المكتب لشهر ديسمبر'
        full = prefix + '\n' + 'التفاصيل ' * 100 + 'المبلغ 500'
        wrong = full.replace('500', '900')
        old = wa_row('old', prefix, truncated=True)
        incoming = wa_row('incoming', prefix, 'incoming', True)
        tentative = wa_row('candidate', prefix + '…', truncated=True)
        task, page = _mock_group_post(full, [[old], [old, incoming, tentative]],
                                      [old, incoming, wa_row('candidate', full)])
        assert task.do_wa_group_post() is True
        assert page.expansions == ['candidate']
        assert page.polls == 1

        task, page = _mock_group_post(full, [[old], [old, incoming, tentative]],
                                      [old, incoming, wa_row('candidate', wrong)])
        with self.assertRaisesRegex(ValueError, 'ما ظهرت'):
            task.do_wa_group_post()
        assert page.expansions == ['candidate']
        task.step.assert_not_called()

    def test_group_post_dom_rows_and_read_more_are_scoped(self):
        """Run the actual JavaScript on synthetic HTML, with every network request blocked."""
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest('Playwright is not installed')
        with sync_playwright() as playwright:
            if not pathlib.Path(playwright.chromium.executable_path).is_file():
                self.skipTest('Playwright Chromium is not installed')
            browser = playwright.chromium.launch()
            try:
                context = browser.new_context(offline=True)
                context.route('**/*', lambda route: route.abort())
                page = context.new_page()
                page.set_content("""
                    <div id="main">
                      <div class="message-out"><div data-id="sent">
                        <span class="selectable-text"><span>⚠</span><br><b>المبلغ</b> 50 <img class="emoji" alt="👍"></span>
                        <span>22:01</span>
                      </div></div>
                      <div data-id="received"><div class="message-in"><span class="selectable-text">👍</span></div></div>
                      <div data-id="jumbo" class="message-out"><img class="emoji" alt="👍"></div>
                      <div data-id="quoted" class="message-out">
                        <div data-testid="quoted-message"><span class="selectable-text">👍</span></div>
                        <span class="selectable-text">مختلف</span>
                      </div>
                      <div data-id="reaction" class="message-out">
                        <div data-testid="reactions"><img class="emoji" alt="👍"></div>
                      </div>
                      <div data-id="unknown"><span class="selectable-text">👍</span></div>
                      <div data-id="conflict" class="message-in"><div class="message-out"><span class="selectable-text">👍</span></div></div>
                      <div data-id="long" class="message-out">
                        <span class="selectable-text" id="long-text">كشف حسابات…</span>
                        <button onclick="document.getElementById('long-text').textContent='كشف حسابات كاملة'; this.remove()">Read more</button>
                      </div>
                      <div data-id="incoming-long" class="message-in">
                        <span class="selectable-text">كشف حسابات…</span>
                        <button>قراءة المزيد</button>
                      </div>
                      <footer><div data-id="composer"><span class="selectable-text">👍</span></div></footer>
                    </div>
                    <div data-id="other-chat" class="message-out"><span class="selectable-text">👍</span></div>
                """)
                rows = {r['id']: r for r in page.evaluate(rn.Task.WA_ROWS_JS)}
                assert set(rows) == {'sent', 'received', 'jumbo', 'quoted', 'reaction', 'unknown',
                                     'conflict', 'long', 'incoming-long'}
                assert rows['sent']['direction'] == 'outgoing'
                assert rn.Task.wa_posted(['⚠️', '*المبلغ* 50 👍'], set(), [rows['sent']])
                assert rows['received']['direction'] == 'incoming'
                assert rows['unknown']['direction'] is None and rows['conflict']['direction'] is None
                assert rn.Task.wa_posted(['👍'], set(), [rows['jumbo']])
                assert not rn.Task.wa_posted(['👍'], {'jumbo'}, list(rows.values()))
                assert rows['long']['truncated'] and not rn.Task.wa_posted(['كشف حسابات كاملة'], set(), [rows['long']])
                page.evaluate(rn.Task.WA_ROWS_JS, ['long', 'incoming-long'])
                rows = {r['id']: r for r in page.evaluate(rn.Task.WA_ROWS_JS)}
                assert rows['incoming-long']['truncated']
                assert rn.Task.wa_posted(['كشف حسابات كاملة'], set(), [rows['long']])
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
