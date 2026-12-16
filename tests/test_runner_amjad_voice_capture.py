"""Offline regression tests. No runner login, network, or WhatsApp account.

Run: python -m unittest discover -s tests -p test_runner_amjad_voice_capture.py -v
The optional real-browser test requires Playwright's Chromium to be installed.
"""
import ast
import base64
import datetime as dt
import re
import tempfile
from unittest.mock import MagicMock
import json
import pathlib
import shutil
import subprocess
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
# Compile the actual Task method and JS constants without importing the runner's
# network dependencies or executing its startup/configuration.
tree = ast.parse((ROOT / 'desktop-runner' / 'afaq_runner.py').read_text(encoding='utf-8'))
task = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'Task')
names = {'BLOB_HOOK_JS', 'LAST_BLOB_JS', 'VOICE_CLEANUP_JS'}
scripts = {n.targets[0].id: ast.literal_eval(n.value) for n in task.body
           if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name) and n.targets[0].id in names}
method = next(n for n in task.body if isinstance(n, ast.FunctionDef) and n.name == 'wa_fetch_voices')


class Stop(Exception):
    pass


namespace = {'Stop': Stop, 'base64': base64, 'pathlib': pathlib, 'json': json, 're': re}
download_methods = [n for n in task.body if isinstance(n, ast.FunctionDef)
                    and n.name in ('wa_download_voice', 'wa_voice_download_valid')]
exec(compile(ast.Module(body=download_methods, type_ignores=[]), '<download methods>', 'exec'), namespace)
exec(compile(ast.Module(body=[method], type_ignores=[]), '<runner method>', 'exec'), namespace)
fetch_voices = namespace['wa_fetch_voices']


class Harness:
    wa_download_voice = namespace['wa_download_voice']
    wa_voice_download_valid = namespace['wa_voice_download_valid']

    def __init__(self):
        self.logs = []
        for name, script in scripts.items():
            setattr(self, name, script)

    def poll(self):
        pass

    def wait(self, page, seconds):
        pass

    def step(self, text, ok=True):
        self.logs.append((text, ok))


class PageDouble:
    def __init__(self, read_status, cleanup=True, error=None, mode='ready'):
        self.read_status, self.cleanup, self.error = read_status, cleanup, error
        self.calls = []
        self.active = {}
        self.mode = mode

    def evaluate(self, code, arg):
        if code == scripts['BLOB_HOOK_JS']:
            self.calls.append(('begin', arg['id']))
            self.active[arg['token']] = arg['id']
            if self.error:
                raise self.error
            return self.mode
        if code == scripts['LAST_BLOB_JS']:
            self.calls.append(('read', self.active[arg]))
            return self.read_status(self.active[arg])
        if code == scripts['VOICE_CLEANUP_JS']:
            self.calls.append(('cleanup', self.active.pop(arg)))
            return self.cleanup
        raise AssertionError('Unexpected page action')


class VoiceCaptureTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'Node is needed for the offline JavaScript fixture')
    def test_actual_javascript_concurrent_media(self):
        proc = subprocess.run(
            ['node', str(ROOT / 'tests' / 'fixtures' / 'amjad_voice_page.js')],
            input=json.dumps(scripts), text=True, capture_output=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        print(proc.stdout, end='')

    def test_only_matching_incoming_voice_is_written_and_limit_is_kept(self):
        messages = [{'id': 'first', 'voice': 1}, {'id': 'wrong', 'voice': 1},
                    {'id': 'mine', 'voice': 1, 'mine': 1}, {'id': 'text'},
                    {'id': 'last', 'voice': 1}]
        page = PageDouble(lambda mid: {'status': 'ok', 'id': 'other' if mid == 'wrong' else mid, 'audio': 'YQ=='})
        fetch_voices(Harness(), page, 'fake group', messages, limit=2)
        self.assertEqual([m['id'] for m in messages if 'audio' in m], ['first', 'last'])
        self.assertEqual([c for c in page.calls if c[0] == 'cleanup'],
                         [('cleanup', 'last'), ('cleanup', 'wrong'), ('cleanup', 'first')])
        self.assertFalse(page.active)

    def test_timeout_and_cleanup_failure_do_not_publish_audio(self):
        for page in (PageDouble(lambda _: {'status': 'pending'}),
                     PageDouble(lambda mid: {'status': 'ok', 'id': mid, 'audio': 'YQ=='}, cleanup=False),
                     PageDouble(lambda mid: {'status': 'ok', 'id': mid, 'audio': 'YQ=='}, cleanup=None)):
            messages = [{'id': 'A', 'voice': 1}]
            fetch_voices(Harness(), page, 'fake', messages)
            self.assertNotIn('audio', messages[0])
            self.assertEqual(page.calls[-1], ('cleanup', 'A'))
            self.assertFalse(page.active)

    def test_exception_and_stop_always_cleanup_and_stop_propagates(self):
        for exc in (RuntimeError('click failed'), Stop()):
            page = PageDouble(lambda _: {}, error=exc)
            messages = [{'id': 'A', 'voice': 1}]
            if isinstance(exc, Stop):
                with self.assertRaises(Stop):
                    fetch_voices(Harness(), page, 'fake', messages)
            else:
                fetch_voices(Harness(), page, 'fake', messages)
            self.assertNotIn('audio', messages[0])
            self.assertEqual(page.calls[-1], ('cleanup', 'A'))
            self.assertFalse(page.active)

    def test_unbound_uses_exact_download_only_after_cleanup(self):
        mid = 'false_123@g.us_A'
        for mode, cleanup, expected in [('unbound', None, True), ('unbound', False, False),
                                         ('busy', None, False), ('legacy', None, False)]:
            page = PageDouble(lambda _: {}, cleanup=cleanup, mode=mode)
            harness = Harness()
            def download(p, msg_id):
                self.assertEqual(page.calls[-1], ('cleanup', mid))
                self.assertEqual(msg_id, mid)
                return 'YQ=='
            harness.wa_download_voice = MagicMock(side_effect=download)
            messages = [{'id': mid, 'voice': 1}]
            fetch_voices(harness, page, 'fake', messages)
            self.assertEqual('audio' in messages[0], expected)
            self.assertEqual(harness.wa_download_voice.call_count, int(expected))

    @staticmethod
    def ogg_page(serial=1, header=b'OpusHead' + b'\x00' * 11):
        return (b'OggS\x00\x02' + b'\x00' * 8 + serial.to_bytes(4, 'little') +
                b'\x00' * 8 + bytes([1, len(header)]) + header)

    def test_download_validation_and_reject_ambiguous_rows(self):
        a = self.ogg_page()
        self.assertTrue(Harness.wa_voice_download_valid(a))
        for data in (b'', b'PDF', a[:-1], a + self.ogg_page(2, b'Theora' + b'\x00' * 20)):
            self.assertFalse(Harness.wa_voice_download_valid(data))
        harness = Harness()
        page = MagicMock()
        self.assertIsNone(harness.wa_download_voice(page, 'true_123@g.us_A'))
        self.assertIsNone(harness.wa_download_voice(page, 'false_123@c.us_A'))
        page.locator.assert_not_called()
        page.locator.return_value.count.return_value = 2
        self.assertIsNone(harness.wa_download_voice(page, 'false_123@g.us_A'))
        page.locator.return_value.hover.assert_not_called()
        page.expect_download.assert_not_called()

    def test_menu_fallback_downloads_only_after_owned_trigger_and_cleans_up(self):
        mid = 'false_123@g.us_B'
        data = self.ogg_page(2)
        harness = Harness()
        page = MagicMock()
        row = page.locator.return_value
        row.count.return_value = 1
        trigger = row.get_by_role.return_value
        trigger.count.return_value = 1
        trigger.is_visible.return_value = True
        trigger.evaluate.return_value = True
        item = page.get_by_role.return_value.or_.return_value
        item.count.side_effect = [0, 1, 1]
        item.is_visible.return_value = True
        item.evaluate.return_value = True
        event = page.expect_download.return_value.__enter__.return_value
        event.value.save_as.side_effect = lambda path: pathlib.Path(path).write_bytes(data)
        with tempfile.TemporaryDirectory() as tmp:
            harness.dir = pathlib.Path(tmp)
            self.assertEqual(harness.wa_download_voice(page, mid), base64.b64encode(data).decode())
            self.assertEqual(list(harness.dir.iterdir()), [])
        page.locator.assert_called_once_with('#main [data-id="' + mid + '"]')
        trigger.click.assert_called_once()
        item.click.assert_called_once()
        page.keyboard.press.assert_called_once_with('Escape')

    def test_real_browser_row_menu_download_without_shared_playback(self):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest('Playwright not installed')
        with sync_playwright() as pw:
            if not pathlib.Path(pw.chromium.executable_path).is_file():
                self.skipTest('Playwright Chromium executable not installed')
            with tempfile.TemporaryDirectory() as tmp, pw.chromium.launch(headless=True) as browser:
                page = browser.new_page(accept_downloads=True)
                page.route('**/*', lambda route: route.abort())
                page.set_content("""
                  <main id="main">
                    <div data-id="false_123@g.us_A"><button aria-label="Context menu">A</button></div>
                    <div data-id="false_123@g.us_B"><button aria-label="Context menu">B</button></div>
                    <footer><button>Send</button></footer>
                  </main><audio></audio><div id="menus"></div>
                """)
                expected = [base64.b64encode(self.ogg_page(i)).decode() for i in (1, 2)]
                page.evaluate("""(files) => {
                  window.clicked = [];
                  document.querySelectorAll('[data-id] button').forEach((btn, i) => {
                    btn.onclick = () => {
                      window.clicked.push(btn.textContent);
                      const item = document.createElement('button');
                      item.textContent = 'Download';
                      item.onclick = () => {
                        const a = document.createElement('a');
                        const blob = new Blob([Uint8Array.from(atob(files[i]), c=>c.charCodeAt(0))],
                                              {type:'audio/ogg'});
                        a.href = URL.createObjectURL(blob); a.download = 'voice.ogg'; a.click(); item.remove();
                      };
                      document.querySelector('#menus').append(item);
                    };
                  });
                  document.addEventListener('keydown', e => {
                    if(e.key === 'Escape') document.querySelector('#menus').replaceChildren();
                  });
                  document.querySelector('footer button').onclick = () => window.clicked.push('send');
                }""", expected)
                harness = Harness()
                harness.dir = pathlib.Path(tmp)
                self.assertEqual(harness.wa_download_voice(page, 'false_123@g.us_B'), expected[1])
                self.assertEqual(page.evaluate('window.clicked'), ['B'])
                self.assertTrue(page.locator('audio').evaluate('a => a.paused && !a.muted'))
                self.assertEqual(list(harness.dir.iterdir()), [])

    def test_seen_voice_retries_only_with_audio_and_proven_recent_time(self):
        # Compile the actual server candidate selection, without DB or model.
        server = ast.parse((ROOT / 'app' / 'amjad_replies.py').read_text(encoding='utf-8'))
        nodes = [n for n in server.body if
                 (isinstance(n, ast.FunctionDef) and n.name == 'candidates') or
                 (isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name)
                  and n.targets[0].id in ('MAX_AGE', 'US'))]
        ns = {'dt': dt, 're': re}
        exec(compile(ast.Module(body=nodes, type_ignores=[]), '<server candidates>', 'exec'), ns)
        now = dt.datetime(2026, 12, 16, 15, 0, tzinfo=dt.timezone.utc)
        msgs = [
            {'id': 'a', 'voice': 1, 'audio': 'YQ==', 'meta': 'recent'},
            {'id': 'b', 'voice': 1, 'audio': 'YQ==', 'meta': 'old'},
            {'id': 'c', 'voice': 1, 'audio': 'YQ==', 'meta': 'unknown'},
            {'id': 'd', 'voice': 1, 'text': 'Voice message', 'meta': 'recent'},
            {'id': 'e', 'text': 'ordinary already seen', 'meta': 'recent'},
        ]
        dates = {'recent': now - dt.timedelta(minutes=3), 'old': now - dt.timedelta(hours=2)}
        parse = lambda meta: (dates.get(meta, now), 'test sender')
        seen = {'waweb:' + m['id'] for m in msgs}
        got = ns['candidates']('fake', msgs, seen, parse, now, dates.get)
        self.assertEqual([m['id'] for m in got], ['waweb:a'])
        self.assertEqual(ns['candidates']('fake', msgs[3:4], set(), parse, now, dates.get), [])

    def test_real_browser_fake_html(self):
        # Optional integration test with native DOM and HTMLAudioElement.
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest('Playwright not installed')
        with sync_playwright() as pw:
            if not pathlib.Path(pw.chromium.executable_path).is_file():
                self.skipTest('Playwright Chromium executable not installed')
            browser = pw.chromium.launch(headless=True)
            try:
                page = browser.new_page()
                page.route('**/*', lambda route: route.abort())  # No network.
                page.set_content("""
                    <main id="main">
                    <div data-id="a"><audio></audio><button aria-label="Play">Play</button></div>
                    <div data-id="b"><audio></audio></div>
                    <div data-id="video"><video></video></div>
                    </main>
                """)
                b64 = page.evaluate("""() => {
                    const wav = n => {
                        const b = new ArrayBuffer(8044), v = new DataView(b);
                        const str = (i, s) => [...s].forEach((c, j) => v.setUint8(i+j, c.charCodeAt(0)));
                        str(0,'RIFF'); v.setUint32(4,8036,true); str(8,'WAVE'); str(12,'fmt ');
                        v.setUint32(16,16,true); v.setUint16(20,1,true); v.setUint16(22,1,true);
                        v.setUint32(24,8000,true); v.setUint32(28,16000,true);
                        v.setUint16(32,2,true); v.setUint16(34,16,true); str(36,'data');
                        v.setUint32(40,8000,true); v.setInt16(44,n,true);
                        return new Uint8Array(b);
                    };
                    const a = document.querySelector('[data-id=a] audio');
                    const b = document.querySelector('[data-id=b] audio');
                    const A = wav(11), B = wav(22);
                    a.src = URL.createObjectURL(new Blob([A], {type:'audio/wav'}));
                    b.src = URL.createObjectURL(new Blob([B], {type:'audio/wav'}));
                    b.muted = true; b.play().catch(() => {});
                    return [btoa(String.fromCharCode(...A)), btoa(String.fromCharCode(...B))];
                }""")
                self.assertEqual(page.evaluate(scripts['BLOB_HOOK_JS'], {'id': 'a', 'token': 'a'}), 'ready')
                self.assertEqual(page.evaluate(scripts['BLOB_HOOK_JS'], {'id': 'b', 'token': 'b'}), 'ready')
                result = page.evaluate("""async ([js]) => {
                    const read = eval('(' + js + ')');
                    return Promise.all([read('a'), read('b')]);
                }""", [scripts['LAST_BLOB_JS']])
                self.assertEqual([r['audio'] for r in result], b64)
                for token in ('a', 'b'):
                    self.assertTrue(page.evaluate(scripts['VOICE_CLEANUP_JS'], token))
                self.assertFalse(page.locator('[data-id=a] audio').evaluate('a => a.muted'))
                self.assertTrue(page.locator('[data-id=b] audio').evaluate('a => a.muted'))
                self.assertEqual(page.evaluate('window.__afaqVoiceCaptures.size'), 0)
                # Source changes *before* read, and between read and cleanup,
                # must fail closed in the native browser too.
                page.evaluate("""() => {
                    const a = document.querySelector('[data-id=a] audio');
                    const b = document.querySelector('[data-id=b] audio');
                    window.originalVoice = a.src;
                    window.otherVoice = b.src;
                }""")
                self.assertEqual(page.evaluate(scripts['BLOB_HOOK_JS'], {'id': 'a', 'token': 'switch'}), 'ready')
                page.locator('[data-id=a] audio').evaluate('a => a.src = window.otherVoice')
                self.assertEqual(page.evaluate(scripts['LAST_BLOB_JS'], 'switch'), {'status': 'unbound'})
                self.assertTrue(page.evaluate(scripts['VOICE_CLEANUP_JS'], 'switch'))
                page.locator('[data-id=a] audio').evaluate('a => a.src = window.originalVoice')
                page.wait_for_function("""() => {
                    const a = document.querySelector('[data-id=a] audio');
                    return a.currentSrc === a.src;
                }""")
                self.assertEqual(page.evaluate(scripts['BLOB_HOOK_JS'], {'id': 'a', 'token': 'late'}), 'ready')
                self.assertEqual(page.evaluate(scripts['LAST_BLOB_JS'], 'late')['audio'], b64[0])
                page.locator('[data-id=a] audio').evaluate('a => a.removeAttribute("src")')
                self.assertFalse(page.evaluate(scripts['VOICE_CLEANUP_JS'], 'late'))
                self.assertIsNone(page.evaluate(scripts['VOICE_CLEANUP_JS'], 'late'))
                self.assertTrue(page.locator('[data-id=b] audio').evaluate('a => a.muted'))
            finally:
                browser.close()


if __name__ == '__main__':
    unittest.main()
