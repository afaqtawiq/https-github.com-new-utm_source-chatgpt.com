"""30 Dec 2026: every WhatsApp document download failed with
AttributeError: 'builtin_function_or_method' object has no attribute '_pw_impl_instance_'
because a built-in bound method (list.append) was registered as a Playwright event handler."""
import ast
import pathlib

SRC = pathlib.Path(__file__).resolve().parents[1] / 'desktop-runner' / 'afaq_runner.py'


def _handlers():
    tree = ast.parse(SRC.read_text(encoding='utf-8'))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                and node.func.attr in ('on', 'once', 'remove_listener') and len(node.args) == 2:
            yield node.args[1]


def test_no_builtin_method_is_a_playwright_handler():
    for h in _handlers():
        # list.append / dict.__setitem__ and the like cannot take Playwright's handler tag
        assert not (isinstance(h, ast.Attribute) and h.attr in ('append', 'add', 'put', 'extend', '__setitem__')), \
            f'built-in method used as event handler at line {h.lineno}'


def test_builtin_method_cannot_take_attribute_but_function_can():
    downloads = []
    try:
        setattr(downloads.append, '_pw_impl_instance_', 1)
        raise AssertionError('expected AttributeError')
    except AttributeError:
        pass

    def on_download(d):
        downloads.append(d)
    setattr(on_download, '_pw_impl_instance_', 1)
    on_download('x')
    assert downloads == ['x']


def test_runner_rev_matches_server():
    import re
    client = re.search(r"'X-Afaq-Runner-Rev': '([^']+)'", SRC.read_text(encoding='utf-8')).group(1)
    server = re.search(r"^RUNNER_REV = '([^']+)'", (SRC.parents[1] / 'app' / 'agent_runner.py').read_text(encoding='utf-8'), re.M).group(1)
    assert client == server
