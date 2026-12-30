"""Offline regression tests for group text posting. No WhatsApp account or requests.

Run: python -m unittest discover -s tests -p test_runner_wa_post.py -v
The browser tests use only about:blank with mocked DOM and block every request.
"""
import importlib.util
import json
import os
import pathlib
import shutil
import subprocess
import types
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('afaq_runner', ROOT / 'desktop-runner' / 'afaq_runner.py')
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)
Task = runner.Task


def row(mid, text, outgoing=True, collapsed=False):
    return {'id': mid, 'text': text, 'outgoing': outgoing, 'collapsed': collapsed}


class FakePage:
    """Scripted snapshots of the same chat before/after the one fake Enter."""
    url = 'https://web.whatsapp.com/'  # string only; never a real navigation

    def __init__(self, before, snapshots, expansions=None):
        self.before = before
        self.snapshots = list(snapshots)
        self.current = before
        self.expansions = expansions or {}
        self.expanded = []
        self.keys = []
        self.typed = []
        self.keyboard = self

    def bring_to_front(self):
        pass

    def locator(self, selector):
        assert selector in ('#pane-side', '#main footer div[contenteditable="true"]')
        return self

    def count(self):
        return 1

    @property
    def last(self):
        return self

    def click(self, **kwargs):
        pass

    def insert_text(self, text):
        self.typed.append(text)

    def press(self, key):
        self.keys.append(key)

    def evaluate(self, js, expand=None):
        assert js == Task.WA_ROWS_JS
        if expand is not None:
            assert isinstance(expand, list) and len(expand) == 1
            self.expanded.extend(expand)
            self.current = self.expansions.get(expand[0], self.current)
            return []
        if 'Enter' in self.keys and self.snapshots:
            self.current = self.snapshots.pop(0)
        return self.current


def fake_task(text, page):
    # Avoid Task.__init__, configuration, API, browser login, disk and uploads.
    task = object.__new__(Task)
    task.params = {'group': 'test group', 'text': text}
    task.context = types.SimpleNamespace(pages=[page])
    task.poll = lambda *a, **k: None
    task.wait = lambda *a: None
    task.wa_open_chat = lambda *a: 'test group'
    task.open = lambda *a: (_ for _ in ()).throw(AssertionError('No navigation'))
    logs = []
    task.step = lambda text, *a: logs.append(text)
    return task, logs


class MatchTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'Node is required for offline JS regression')
    def test_actual_js_handles_null_and_scopes_expansion(self):
        proc = subprocess.run(
            ['node', str(ROOT / 'tests' / 'fixtures' / 'wa_post_page.js')],
            input=json.dumps(Task.WA_ROWS_JS), text=True, capture_output=True, timeout=15)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


    def test_concurrent_incoming_identical_text_is_not_confirmation(self):
        expected = ['رصيد العميل: 10.5']
        old = row('old', expected[0])
        incoming = row('incoming', expected[0], False)
        other = row('other', 'رصيد العميل: 105')
        unknown = row('unknown', expected[0], None)
        self.assertFalse(Task.wa_posted(expected, {'old'}, [old, incoming, other, unknown]))
        self.assertTrue(Task.wa_posted(expected, {'old'}, [old, incoming, other, row('new', expected[0])]))

    def test_symbols_are_matched_not_just_presence_or_letters(self):
        for expected, wrong in [('👍', '👎'), ('✅', ''), ('!!!', '!?'), ('👍🏽', '👍'),
                                ('👨‍👩‍👧', '👨👩👧'), ('*_*', '_'), ('1.5', '15'), ('-5', '5')]:
            with self.subTest(expected=expected, wrong=wrong):
                self.assertFalse(Task.wa_posted([expected], set(), [row('wrong', wrong), row('in', expected, False)]))
                self.assertTrue(Task.wa_posted([expected], set(), [row('right', expected)]))
        self.assertTrue(Task.wa_posted(['⚠️'], set(), [row('right', '⚠')]))

    def test_invalid_or_duplicate_ids_and_missing_direction_are_rejected(self):
        for candidate in [row('', 'ok'), row('  ', 'ok'), row(None, 'ok'), row('old', 'ok'),
                          {'id': 'new', 'text': 'ok'}, row('new', 'ok', None)]:
            self.assertFalse(Task.wa_posted(['ok'], {'old'}, [candidate]))
        self.assertFalse(Task.wa_posted(['ok'], set(), [row('same', 'ok'), row('same', 'other', False)]))

    def test_full_multiline_rendered_body_and_shared_prefix(self):
        lines = ['📒 كشف الحساب', 'المبلغ: *10.5* ريال', '⚠️ قيد ناقص رقم']
        body = '📒 كشف الحساب\nالمبلغ: 10.5 ريال\n⚠ قيد ناقص رقم'
        self.assertTrue(Task.wa_posted(lines, set(), [row('right', body)]))
        self.assertFalse(Task.wa_posted(lines, set(), [row('wrong', body.replace('10.5', '15'))]))
        self.assertFalse(Task.wa_posted(lines, set(), [row('short', '📒 كشف الحساب')]))
        collapsed = row('long', '📒 كشف الحساب…', collapsed=True)
        self.assertFalse(Task.wa_posted(lines, set(), [collapsed]))
        self.assertEqual(Task.wa_collapsed_candidates(lines, set(), [collapsed, row('in', '📒 كشف الحساب…', False, True)]), ['long'])

    def test_poll_ignores_concurrent_rows_until_matching_outgoing_appears(self):
        old = row('old', '👍')
        incoming = row('incoming', '👍', False)
        other = row('other', '👎')
        page = FakePage([old], [[old, incoming], [old, incoming, other],
                                [old, incoming, other, row('sent', '👍')]])
        task, logs = fake_task('👍', page)
        self.assertTrue(task.do_wa_group_post())
        self.assertEqual(page.keys, ['Enter'])
        self.assertEqual(page.typed, ['👍'])
        self.assertFalse(page.snapshots)
        self.assertEqual(len(logs), 1)

    def test_incoming_only_exhausts_polls_without_resending_or_reporting_success(self):
        for text in ('تمام', '⚠️'):
            with self.subTest(text=text):
                old = row('old', text)
                page = FakePage([old], [[old, row('incoming', text, False), row('other', 'مختلف')]])
                task, logs = fake_task(text, page)
                with self.assertRaisesRegex(ValueError, 'تعذّر تأكيد'):
                    task.do_wa_group_post()
                self.assertEqual(page.keys, ['Enter'])
                self.assertFalse(logs)

    def test_long_shared_prefix_requires_full_matching_expansion(self):
        prefix = 'كشف حساب العميل — ' + 'بيان تفصيلي ' * 50
        wanted = prefix + 'المجموع: 10.5'
        partial = row('new', prefix + '…', collapsed=True)
        incoming = row('incoming', prefix + '…', False, True)
        for tail, success in [('المجموع: 15', False), ('المجموع: 10.5', True)]:
            with self.subTest(tail=tail):
                page = FakePage([], [[incoming, partial]],
                                {'new': [incoming, row('new', prefix + tail)]})
                task, logs = fake_task(wanted, page)
                if success:
                    self.assertTrue(task.do_wa_group_post())
                    self.assertEqual(len(logs), 1)
                else:
                    with self.assertRaises(ValueError):
                        task.do_wa_group_post()
                    self.assertFalse(logs)
                self.assertEqual(page.expanded, ['new'])
                self.assertEqual(page.keys, ['Enter'])


class BrowserDOMTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            if os.getenv('CI'):
                raise
            raise unittest.SkipTest('Playwright is not installed')
        cls.pw = sync_playwright().start()
        cls.addClassCleanup(cls.pw.stop)
        if not pathlib.Path(cls.pw.chromium.executable_path).is_file():
            if os.getenv('CI'):
                raise RuntimeError('Chromium is required in CI')
            raise unittest.SkipTest('Playwright Chromium is not installed')
        cls.browser = cls.pw.chromium.launch(headless=True)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.page = self.browser.new_page(offline=True, service_workers='block')
        self.addCleanup(self.page.close)
        self.page.route('**/*', lambda route: route.abort())

    def test_real_dom_direction_body_emoji_and_metadata(self):
        self.page.set_content("""
          <main id="main">
            <div class="message-in"><div data-id="incoming">
              <span class="selectable-text"><img alt="👍"></span>
            </div></div>
            <div data-id="unknown"><span class="selectable-text">👍</span></div>
            <div data-id="false_conflict" class="message-out"><span class="selectable-text">👍</span></div>
            <div data-id="other"><div class="message-out">
              <div data-testid="quoted-message"><span class="selectable-text">👍</span></div>
              <span class="selectable-text"><img alt="👎"></span>
              <span data-testid="msg-meta">22:01</span>
            </div></div>
            <div data-id="metadata" class="message-out"><span>👍</span></div>
            <div data-id="bad-img" class="message-out"><span class="selectable-text"><img></span></div>
            <footer><div data-id="composer" contenteditable="true"><span class="selectable-text">👍</span></div></footer>
          </main>
        """)
        rows = self.page.evaluate(Task.WA_ROWS_JS)
        self.assertEqual({r['id'] for r in rows}, {'incoming', 'unknown', 'false_conflict', 'other', 'metadata', 'bad-img'})
        self.assertFalse(Task.wa_posted(['👍'], set(), rows))
        self.page.locator('main').evaluate("""main => main.insertAdjacentHTML('beforeend',
          '<div data-id="sent" class="message-out"><span class="selectable-text"><img alt="👍"></span><span>22:02</span></div>')""")
        self.assertTrue(Task.wa_posted(['👍'], {r['id'] for r in rows}, self.page.evaluate(Task.WA_ROWS_JS)))

    def test_real_dom_fromme_id_confirms_without_message_out_class(self):
        # 22 Dec 2026 (tasks 4295-4297): the post appeared with the exact text but WhatsApp Web no longer sets
        # message-out, so it was reported unconfirmed. The true_ (fromMe) data-id is positive evidence.
        self.page.set_content("""
          <main id="main">
            <div data-id="unknown"><span class="selectable-text">تم</span></div>
            <div class="message-in"><div data-id="true_120@g.us_IN_966@c.us"><span class="selectable-text">تم</span></div></div>
          </main>
        """)
        before = {r['id'] for r in self.page.evaluate(Task.WA_ROWS_JS)}
        self.assertFalse(Task.wa_posted(['تم'], set(), self.page.evaluate(Task.WA_ROWS_JS)))
        self.page.locator('main').evaluate("""main => main.insertAdjacentHTML('beforeend',
          '<div data-id="false_120@g.us_X_966@c.us"><span class="selectable-text">تم</span></div>')""")
        self.assertFalse(Task.wa_posted(['تم'], before, self.page.evaluate(Task.WA_ROWS_JS)))
        self.page.locator('main').evaluate("""main => main.insertAdjacentHTML('beforeend',
          '<div data-id="true_120@g.us_SENT_966@c.us"><span class="selectable-text">تم</span></div>')""")
        self.assertTrue(Task.wa_posted(['تم'], before, self.page.evaluate(Task.WA_ROWS_JS)))

    def _attach_page(self, menu, sends=True):
        """A chat whose attach menu and send button work like WhatsApp Web: a sent file shows as an outgoing row."""
        self.page.set_content("""<main id="main"><div data-id="true_old" class="message-out">x</div>
          <div data-id="false_in" class="message-in">مستند</div>
          <footer><span data-icon="plus-rounded">+</span></footer></main><div id="menu" hidden></div>""")
        self.page.evaluate("""([menu, sends]) => {
          window.got = []; window.escapes = 0;
          document.addEventListener('keydown', e => { if (e.key === 'Escape') window.escapes++; });
          const m = document.querySelector('#menu'); m.innerHTML = menu;
          const take = f => { window.got.push(f.name);
            const b = document.createElement('span'); b.setAttribute('data-icon', 'wds-ic-send-filled'); b.textContent = '>';
            b.onclick = () => { b.remove(); if (sends) document.querySelector('footer').insertAdjacentHTML('beforebegin',
              '<div data-id="3EB0NEW"><div class="message-out">' + f.name + '</div></div>'); };
            document.body.append(b); };
          m.querySelectorAll('input').forEach(i => i.onchange = () => take(i.files[0]));
          const d = m.querySelector('#doc');
          if (d) d.onclick = () => { const i = document.createElement('input'); i.type = 'file';
            i.onchange = () => take(i.files[0]); i.click(); };
          document.querySelector('[data-icon="plus-rounded"]').onclick = () => { m.hidden = false; };
        }""", [menu, sends])
        import tempfile
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        task = Task.__new__(Task)
        task.dir = pathlib.Path(folder.name)
        task.wait = lambda page, seconds: page.wait_for_timeout(50)
        return task

    PDF = 'JVBERi0xLjQK'
    PHOTOS = '<input type="file" accept="image/*,video/mp4">'

    def test_pdf_goes_through_the_document_entry_file_chooser(self):
        """16 Dec 2026: the statement failed — no document input in the page, only the menu entry."""
        task = self._attach_page(self.PHOTOS + '<li><span>الصور والفيديوهات</span></li><li id="doc"><span>مستند</span></li>')
        self.assertTrue(task.wa_send_file(self.page, self.PDF, 'كشف الشدريسي 2026-12.pdf'))
        self.assertEqual(self.page.evaluate('window.got'), ['كشف الشدريسي 2026-12.pdf'])

    def test_pdf_survives_an_input_that_vanishes(self):
        # 30 Dec 2026 (tasks 10073, 10074): the counted input was gone when read and the post waited 30 seconds and failed.
        from unittest.mock import MagicMock
        task = self._attach_page(self.PHOTOS)
        page, gone = MagicMock(), MagicMock()
        gone.get_attribute.side_effect = TimeoutError('gone')
        good = MagicMock()
        good.get_attribute.return_value = '*'
        page.locator.return_value.count.return_value = 2
        page.locator.return_value.nth.side_effect = lambda i: [gone, good][i]
        self.assertTrue(task.wa_attach_document(page, 'x.pdf'))
        good.set_input_files.assert_called_once_with('x.pdf')

    def test_pdf_still_uses_a_document_input_when_present(self):
        task = self._attach_page(self.PHOTOS + '<input type="file" accept="*">')
        self.assertTrue(task.wa_send_file(self.page, self.PDF, 'a.pdf'))
        self.assertEqual(self.page.evaluate('window.got'), ['a.pdf'])

    def test_pdf_is_never_given_to_photos_and_the_menu_is_closed(self):
        task = self._attach_page(self.PHOTOS)
        self.page.locator('[data-id="false_in"]').evaluate("e => e.textContent = 'سلام'")
        with self.assertRaisesRegex(ValueError, 'خانة إرفاق'):
            task.wa_send_file(self.page, self.PDF, 'a.pdf')
        self.assertEqual(self.page.evaluate('window.got'), [])
        self.assertEqual(self.page.evaluate('window.escapes'), 2)

    def test_pdf_not_shown_in_the_group_is_not_reported_as_sent(self):
        task = self._attach_page('<li id="doc"><span>Document</span></li>', sends=False)
        with self.assertRaisesRegex(ValueError, 'ما ظهر'):
            task.wa_send_file(self.page, self.PDF, 'a.pdf')

    def _preview(self, task, button):
        """A sent-file page whose preview draws its send button as given (window.sent counts the presses)."""
        self.page.evaluate("""button => {
          window.sent = 0;
          const old = document.body.append.bind(document.body);
          document.body.append = el => { window.name_ = window.got[window.got.length - 1];
            const p = document.createElement('div'); p.id = 'preview';
            p.innerHTML = '<span>' + window.name_ + '</span><div contenteditable="true"></div>' + button; old(p);
            const done = () => { window.sent++; p.remove(); document.querySelector('footer').insertAdjacentHTML('beforebegin',
              '<div data-id="3EB0NEW"><div>' + window.name_ + '</div></div>'); };
            p.querySelectorAll('.go').forEach(b => b.onclick = done);
            document.addEventListener('keydown', e => { if (e.key === 'Enter' && p.isConnected) done(); }); };
        }""", button)

    def test_pdf_send_button_is_found_by_meaning(self):
        # 23 and 30 Dec 2026: the preview opened and the fixed names matched no visible button, so no statement arrived.
        for button in ('<div role="button" class="go" aria-label="إرسال ملف واحد"><i>x</i></div>',
                       '<button class="go" aria-label="Send 1 selected">x</button>',
                       '<button class="go"><svg width="24" height="24"><title>wds-ic-send-filled</title></svg></button>',
                       '<span style="display:none" data-icon="send"></span><div role="button" class="go"><span data-icon="ic-send-new">x</span></div>'):
            with self.subTest(button=button):
                task = self._attach_page(self.PHOTOS + '<li id="doc"><span>مستند</span></li>')
                self._preview(task, button)
                self.assertTrue(task.wa_send_file(self.page, self.PDF, 'كشف الشدريسي 2026-12.pdf'))
                self.assertEqual(self.page.evaluate('window.sent'), 1)

    def test_pdf_enter_only_when_the_preview_is_open(self):
        task = self._attach_page('<li id="doc"><span>مستند</span></li>')
        steps = []
        task.step = lambda text, ok=True: steps.append(text)
        self._preview(task, '<button data-icon="odd-arrow">x</button>')
        self.assertTrue(task.wa_send_file(self.page, self.PDF, 'a.pdf'))
        self.assertEqual((self.page.evaluate('window.sent'), 'odd-arrow' in steps[0]), (1, True))
        task = self._attach_page('<li id="doc"><span>مستند</span></li>')
        self.page.evaluate("document.body.append = () => {}")  # the preview never opens
        with self.assertRaisesRegex(ValueError, 'ما أُرسل الكشف.*plus-rounded'):
            task.wa_send_file(self.page, self.PDF, 'a.pdf')

    def test_real_dom_read_more_uses_full_body_and_never_expands_incoming(self):
        self.page.set_content("""
          <main id="main">
            <div class="message-in" data-id="in">
              <span class="selectable-text">كشف الحساب…<button>Read more</button></span>
            </div>
            <div class="message-out" data-id="out">
              <span class="selectable-text">كشف الحساب…<span role="button">قراءة المزيد</span></span>
            </div>
          </main>
        """)
        self.page.evaluate("""() => {
            window.clicks = [];
            document.querySelectorAll('button,[role=button]').forEach(b => b.addEventListener('click', () => {
                window.clicks.push(b.closest('[data-id]').getAttribute('data-id'));
                b.parentElement.innerHTML = 'كشف الحساب<br><b>المجموع</b>: 10.5 <img alt="⚠">';
            }));
        }""")
        expected = ['كشف الحساب', '*المجموع*: 10.5 ⚠️']
        rows = self.page.evaluate(Task.WA_ROWS_JS)
        for no_expansion in (None, [], 'out', {'id': 'out'}, 123, [None, '']):
            self.assertEqual(self.page.evaluate(Task.WA_ROWS_JS, no_expansion), rows)
        self.assertEqual(self.page.evaluate('window.clicks'), [])
        self.assertFalse(Task.wa_posted(expected, set(), rows))
        self.assertEqual(Task.wa_collapsed_candidates(expected, set(), rows), ['out'])
        self.page.evaluate(Task.WA_ROWS_JS, ['in'])  # JS independently rejects incoming.
        self.page.evaluate(Task.WA_ROWS_JS, ['out'])
        self.assertEqual(self.page.evaluate('window.clicks'), ['out'])
        rows = self.page.evaluate(Task.WA_ROWS_JS)
        self.assertTrue(Task.wa_posted(expected, set(), rows))
        self.assertFalse(Task.wa_posted(['كشف الحساب', '*المجموع*: 15 ⚠️'], set(), rows))

    def test_real_dom_emoji_only_bubble_and_non_emoji_image(self):
        self.page.set_content("""
          <main id="main">
            <div data-id="emoji" class="message-out">
              <div data-pre-plain-text="[22:02] Me: "><img alt="👍"><img data-plain-text="⚠️"></div>
              <span>22:02</span>
            </div>
            <div data-id="media" class="message-out">
              <span class="selectable-text"><img alt="invoice"></span>
            </div>
          </main>
        """)
        rows = self.page.evaluate(Task.WA_ROWS_JS)
        self.assertTrue(Task.wa_posted(['👍⚠'], set(), rows))
        self.assertFalse(Task.wa_posted(['invoice'], set(), rows))


if __name__ == '__main__':
    unittest.main()


class WaDraftPlaceholderTest(unittest.TestCase):
    """22 Dec 2026: an empty composer showing WhatsApp's placeholder blocked every secretariat post."""

    def setUp(self):
        import importlib.util, pathlib
        path = pathlib.Path(__file__).resolve().parents[1] / 'desktop-runner' / 'afaq_runner.py'
        spec = importlib.util.spec_from_file_location('afaq_runner_ph', path)
        self.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.mod)
        self.R = next(v for v in vars(self.mod).values() if isinstance(v, type) and hasattr(v, 'wa_draft_text'))

    def test_placeholder_is_not_a_draft(self):
        self.assertEqual(self.R.wa_draft_text('اكتب رسالة'), '')
        self.assertEqual(self.R.wa_draft_text('Type a message'), '')
        self.assertEqual(self.R.wa_draft_text('\u200f  \n'), '')
        self.assertEqual(self.R.wa_draft_text('Type a message to سكرتارية', ['Type a message to سكرتارية']), '')

    def test_real_draft_is_kept(self):
        self.assertEqual(self.R.wa_draft_text('طيب ايسلطان'), 'طيب ايسلطان')
        self.assertEqual(self.R.wa_draft_text('message me later'), 'message me later')
        self.assertEqual(self.R.wa_draft_text('اكتب رسالة للعميل', ['اكتب رسالة']), 'اكتب رسالة للعميل')


class WaSearchFocusTest(unittest.TestCase):
    """22 Dec 2026: a group name typed while the open chat's composer had the focus landed in the secretariat draft."""

    class Kb:
        def __init__(self):
            self.typed = []
        def press(self, k):
            self.typed.append(('press', k))
        def insert_text(self, t):
            self.typed.append(('text', t))

    class Box:
        def __init__(self, focused):
            self.focused = focused
            self.first = self
        def click(self, timeout=0):
            pass
        def evaluate(self, js):
            return self.focused

    class Page:
        def __init__(self, focused):
            self.keyboard = WaSearchFocusTest.Kb()
            self.box = WaSearchFocusTest.Box(focused)
        def locator(self, sel):
            return self.box

    def setUp(self):
        self.R = next(v for v in vars(runner).values() if isinstance(v, type) and hasattr(v, 'wa_type_search'))

    def test_types_only_when_search_has_focus(self):
        page = self.Page(True)
        self.R.wa_type_search(self.R.__new__(self.R), page, 'سكرتارية آفاق طويق')
        self.assertIn(('text', 'سكرتارية آفاق طويق'), page.keyboard.typed)

    def test_never_types_into_open_chat(self):
        page = self.Page(False)
        with self.assertRaises(ValueError):
            self.R.wa_type_search(self.R.__new__(self.R), page, 'آفاق طويق الإدارة والمحاسبة')
        self.assertEqual(page.keyboard.typed, [('press', 'Escape')])
