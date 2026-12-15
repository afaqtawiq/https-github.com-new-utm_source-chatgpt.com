import importlib.util, pathlib
import pytest
pytest.importorskip('requests')
_spec = importlib.util.spec_from_file_location('afaq_runner', pathlib.Path(__file__).resolve().parents[1] / 'desktop-runner' / 'afaq_runner.py')
rn = importlib.util.module_from_spec(_spec); _spec.loader.exec_module(rn)


class Vault:
    def __init__(self): self.data = {}
    def get_password(self, s, u): return self.data.get((s, u))
    def set_password(self, s, u, p): self.data[(s, u)] = p
    def delete_password(self, s, u): self.data.pop((s, u))


def test_allowlist_rules():
    d = ['fasah.zatca.gov.sa', 'zatca.gov.sa']
    assert rn.allowed('https://fasah.zatca.gov.sa/ar/broker/2.0/', d)
    assert not rn.allowed('http://fasah.zatca.gov.sa/', d)
    assert not rn.allowed('https://zatca.gov.sa.evil.com/', d)
    assert not rn.allowed('http://127.0.0.1:8000/', d)
    assert rn.allowed('http://127.0.0.1:8000/', ['127.0.0.1'], loopback=True)
    assert not rn.allowed('http://localhost:8000/', ['127.0.0.1'], loopback=True)


def test_verify_types(tmp_path):
    good = tmp_path / 'a.pdf'; good.write_bytes(b'%PDF-1.4\nx\n%%EOF\n'); assert rn.verify(good)
    bad = tmp_path / 'b.pdf'; bad.write_bytes(b'%PDF-1.4 broken'); assert not rn.verify(bad)
    empty = tmp_path / 'c.csv'; empty.write_bytes(b''); assert not rn.verify(empty)
    csvf = tmp_path / 'd.csv'; csvf.write_text('a,b\n1,2\n', encoding='utf-8'); assert rn.verify(csvf)
    unknown = tmp_path / 'e.exe'; unknown.write_bytes(b'MZ'); assert not rn.verify(unknown)


def test_token_lives_in_vault_not_files(tmp_path, monkeypatch):
    vault = Vault(); vault.set_password(rn.SERVICE, 'device-token', 'afaq-runner-x')
    assert rn.load_token(vault) == 'afaq-runner-x'
    rn.reset_token(vault)
    assert vault.get_password(rn.SERVICE, 'device-token') is None
    source = (pathlib.Path(rn.__file__)).read_text(encoding='utf-8')
    assert "'token'" not in source.split('def load_server')[1].split('def load_token')[0]


def test_secret_fields_and_sensitive_words():
    assert rn.SECRET_FIELD.search('كلمة المرور') and rn.SECRET_FIELD.search('OTP code') and rn.SECRET_FIELD.search('رقم البطاقة')
    assert not rn.SECRET_FIELD.search('اسم العميل')


def test_api_retries_slow_system_but_never_repeats_claim(monkeypatch):
    calls = []

    class Ok:
        def raise_for_status(self): pass
        def json(self): return {'ok': True}

    def fake(method, url, json=None, headers=None, timeout=None):
        calls.append((method, url, timeout))
        if len(calls) < 3 and not url.endswith('/claim'):
            raise rn.requests.Timeout('slow')
        if url.endswith('/claim'):
            raise rn.requests.Timeout('slow')
        return Ok()
    monkeypatch.setattr(rn.requests, 'request', fake)
    monkeypatch.setattr(rn.time, 'sleep', lambda s: None)
    api = rn.Api('https://x.example', 't')
    assert api.post('/api/runner/tasks/1/step', {'text': 'a'}) == {'ok': True} and len(calls) == 3 and calls[0][2] == 90
    with pytest.raises(rn.requests.Timeout):
        api.post('/api/runner/claim')
    assert len(calls) == 4


def test_fasah_session_survives_a_browser_restart(tmp_path, monkeypatch):
    """Owner (24 Nov 2026): signing in to FASAH 3+ times a day. A relaunch/self-update keeps the FASAH session."""
    monkeypatch.setattr(rn, 'SESSION_FILE', tmp_path / 'fasah-session.json')

    class Page:
        def __init__(self, url): self.url, self.calls = url, []
        def is_closed(self): return False
        def evaluate(self, js): self.calls.append(js); return '{"token":"abc"}'
        def goto(self, url, **kw): self.url = url
        class mouse:
            @staticmethod
            def move(*a): pass
        class keyboard:
            @staticmethod
            def press(*a): pass

    class Ctx:
        def __init__(self, pages): self.pages, self.added, self.scripts = pages, [], []
        def cookies(self): return [{'name': 's', 'value': 'v', 'domain': 'fasah.zatca.gov.sa'}, {'name': 'x', 'domain': 'other.com'}]
        def add_cookies(self, c): self.added += c
        def add_init_script(self, js): self.scripts.append(js)
        def new_page(self): p = Page('about:blank'); self.pages.append(p); return p

    old = Ctx([Page('https://fasah.zatca.gov.sa/home')])
    rn.save_fasah_session(old)
    new = Ctx([Page('about:blank')])
    assert rn.restore_fasah_session(new) is True
    assert [c['domain'] for c in new.added] == ['fasah.zatca.gov.sa'] and 'token' in new.scripts[0]
    assert new.pages[0].url == 'https://fasah.zatca.gov.sa/home' and not (tmp_path / 'fasah-session.json').exists()
    assert rn.restore_fasah_session(Ctx([])) is False  # nothing saved -> normal sign-in

    page = Page('https://fasah.zatca.gov.sa/home')
    rn._last_refresh[0] = 0
    rn.keep_fasah_alive(Ctx([page]))
    assert any('fetch(location.href' in js for js in page.calls)  # a real request extends the server session


def wa_row(mid, text, outgoing=True, **extra):
    return dict(id=mid, text=text, outgoing=outgoing, **extra)


def test_group_post_is_recognised_as_whatsapp_web_shows_it():
    lines = ['📒 كشف حسابات الشدريسي — 2026-12', 'رصيد الجنيه: المباع 10 = *الباقي* 5',
             '⚠️ 3 قيد ناقص رقم (السعر غير مكتوب)']
    posted = rn.Task.wa_posted
    rendered = '\n'.join(lines).replace('*', '').replace('⚠️', '⚠')
    old = wa_row('a', rendered)
    assert posted(lines, {'a'}, [old, wa_row('b', rendered)])
    assert posted(lines, {'a'}, [old, wa_row('b', lines[0] + '…', truncated=True)])
    assert not posted(lines, {'a'}, [old])
    assert not posted(lines, {'a'}, [old, wa_row('b', rendered, outgoing=False)])
    assert not posted(lines, {'a'}, [old, wa_row('b', lines[0]), wa_row('c', lines[2])])
    assert not posted(lines, {'a'}, [old, wa_row('b', lines[0])])  # same first line is not enough
    assert not posted(lines, {'a'}, [old, wa_row('b', lines[0] + '\nرصيد آخر')])
    assert not posted(lines, {'a'}, [old, wa_row('b', 'تمام')])
    assert not posted(lines, set(), [{'id': 'b', 'text': rendered}])  # unknown direction
    assert not posted(lines, set(), [wa_row('', rendered)])
    assert not posted(lines, set(), [wa_row('b', lines[2], truncated=True)])  # suffix, not prefix
    assert not posted(lines, set(), [wa_row('b', '📒 كشف', truncated=True)])
    assert not posted(['رصيد 1.5'], set(), [wa_row('b', 'رصيد 15')])
    assert not posted(['تمام'], set(), [wa_row('b', 'تمامًا')])
    assert not posted(['تمام'], set(), [wa_row('b', 'تمام', truncated=True)])


def test_group_post_symbols_require_the_actual_symbols():
    posted = rn.Task.wa_posted
    for expected, correct, wrong in [('👍', '👍', '👎'), ('⚠️', '⚠', '✅'), ('!!!', '!!!', '???'),
                                     ('👩‍💻', '👩‍💻', '👩💻'), ('👍🏽', '👍🏽', '👍')]:
        old = wa_row('old', correct)
        unrelated = [old, wa_row('in', correct, outgoing=False), wa_row('other', wrong),
                     wa_row('empty', ''), wa_row('unreadable', correct, unreadable=True),
                     {'id': 'unknown', 'text': correct}]
        assert not posted([expected], {'old'}, unrelated)
        assert posted([expected], {'old'}, unrelated + [wa_row('new', correct)])


def test_group_post_polling_with_concurrent_messages():
    """Drive the actual post method with an in-memory page: no network, keys or real WhatsApp."""
    class Locator:
        last = property(lambda self: self)
        def count(self): return 1
        def click(self, **kw): pass

    class Page:
        url = 'https://web.whatsapp.com/'
        def __init__(self, snapshots):
            self.snapshots = iter(snapshots)
            self.keys = []
            self.keyboard = self
            self.reads = 0
        def bring_to_front(self): pass
        def locator(self, selector): return Locator()
        def insert_text(self, text): self.keys.append(('text', text))
        def press(self, key): self.keys.append(('key', key))
        def evaluate(self, js):
            assert js == rn.Task.WA_ROWS_JS
            self.reads += 1
            return next(self.snapshots)

    class Context:
        def __init__(self, page): self.pages = [page]

    for text in ('👍', 'كشف حسابات اليوم\nرصيد الجنيه 100'):
        old = wa_row('old', text)
        noise = [old, wa_row('in', text, outgoing=False), wa_row('other', 'تمام')]
        matching = noise + [wa_row('new', text)]
        for success in (False, True):
            page = Page([[old], noise, matching] if success else [[old]] + [noise] * 6)
            task = object.__new__(rn.Task)
            task.params = {'group': 'المحاسبة', 'text': text}
            task.context = Context(page)
            task.poll = lambda: None
            task.wait = lambda page, seconds: None
            task.wa_open_chat = lambda page, group: group
            steps = []
            task.step = lambda *args, **kwargs: steps.append(args)
            if success:
                assert task.do_wa_group_post() is True
                assert page.reads == 3 and len(steps) == 1
            else:
                try:
                    task.do_wa_group_post()
                except ValueError:
                    pass
                else:
                    raise AssertionError('unrelated concurrent rows must not confirm the post')
                assert page.reads == 7 and not steps
            assert page.keys.count(('key', 'Enter')) == 1


def test_group_post_extracts_direction_and_rendered_body_from_mock_dom():
    from playwright.sync_api import sync_playwright
    # The page is local about:blank; ALL requests are blocked. No login/profile or WhatsApp connection.
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            page = browser.new_page()
            page.route('**/*', lambda route: route.abort())
            page.set_content("""
              <div id="main">
                <div data-id="old"><div class="message-out"><span class="selectable-text">👍</span></div></div>
                <footer><div data-id="true_draft" class="message-out selectable-text" contenteditable>👍</div></footer>
              </div>
            """)
            read = lambda: page.evaluate(rn.Task.WA_ROWS_JS)
            before = {row['id'] for row in read()}
            assert before == {'old'}
            page.locator('#main').evaluate("""el => el.insertAdjacentHTML('beforeend', `
              <div data-id="false_in" class="message-in"><span class="selectable-text">👍</span></div>
              <div data-id="other" class="message-out"><span class="selectable-text"><img alt="👎"></span></div>
              <div data-id="unknown"><span class="selectable-text">👍</span></div>
              <div data-id="false_conflict" class="message-out"><span class="selectable-text">👍</span></div>
              <div data-id="true_conflict" class="message-in"><span class="selectable-text">👍</span></div>
              <div data-id="true_quote" class="message-out">
                <div data-testid="quoted-message"><span class="selectable-text">👍</span></div>
                <span class="selectable-text">تمام</span><span data-testid="msg-time">22:01</span>
              </div>
              <div data-id="true_unreadable"><span class="selectable-text"><img></span></div>
            `)""")
            rows = read()
            assert not rn.Task.wa_posted(['👍'], before, rows)
            assert next(r for r in rows if r['id'] == 'true_quote')['text'] == 'تمام'
            assert next(r for r in rows if r['id'] == 'true_unreadable')['unreadable']
            page.locator('#main').evaluate("""el => el.insertAdjacentHTML('beforeend', `
              <div class="message-out"><div data-id="new">
                <div data-pre-plain-text="[22:01] You: "><img class="emoji" data-plain-text="👍"></div>
              </div></div>
            `)""")
            assert rn.Task.wa_posted(['👍'], before, read())
            page.locator('#main').evaluate("""el => el.insertAdjacentHTML('beforeend', `
              <div data-id="true_long" class="message-out">
                <div data-testid="msg-text"><span class="selectable-text"><img alt="📒">
                  كشف حسابات الشدريسي — 2026-12…<span role="button">قراءة المزيد</span>
                </span></div><span data-testid="msg-time">22:01</span>
              </div>
              <div data-id="true_formatted" class="message-out">
                <span class="selectable-text"><img alt="⚠"> 3 قيد ناقص<br><b>الباقي</b> 5</span>
              </div>
            `)""")
            rows = read()
            assert rn.Task.wa_posted(['📒 كشف حسابات الشدريسي — 2026-12', 'رصيد الجنيه 10'], before, rows)
            assert rn.Task.wa_posted(['⚠️ 3 قيد ناقص', '*الباقي* 5'], before, rows)
        finally:
            browser.close()
