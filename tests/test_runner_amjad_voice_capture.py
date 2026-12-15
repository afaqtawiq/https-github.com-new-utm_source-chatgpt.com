"""Offline regression tests. No runner login, network, or WhatsApp account.

Run: python -m unittest discover -s tests -p test_runner_amjad_voice_capture.py -v
The optional real-browser test requires Playwright's Chromium to be installed.
"""
import ast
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


namespace = {'Stop': Stop}
exec(compile(ast.Module(body=[method], type_ignores=[]), '<runner method>', 'exec'), namespace)
fetch_voices = namespace['wa_fetch_voices']


class Harness:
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
    def __init__(self, read_status, cleanup=True, error=None):
        self.read_status, self.cleanup, self.error = read_status, cleanup, error
        self.calls = []
        self.active = {}

    def evaluate(self, code, arg):
        if code == scripts['BLOB_HOOK_JS']:
            self.calls.append(('begin', arg['id']))
            self.active[arg['token']] = arg['id']
            if self.error:
                raise self.error
            return 'ready'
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
