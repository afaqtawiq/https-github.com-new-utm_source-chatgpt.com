import ast
import re
from pathlib import Path

SRC = (Path(__file__).resolve().parents[1] / 'app' / 'virtual_office.py').read_text(encoding='utf-8')


def _fn():
    tree = ast.parse(SRC)
    ns = {'re': re}
    for node in tree.body:
        if (isinstance(node, ast.Assign) and node.targets[0].id in ('ARABIC_DIGITS', 'REMIND')) or \
                (isinstance(node, ast.FunctionDef) and node.name == 'normalize_request'):
            exec(compile(ast.Module([node], []), 'x', 'exec'), ns)
    return ns['normalize_request']


def test_digits_and_reminder():
    f = _fn()
    out = f('نورة ذكر الفاتورة رقم ٣٦١٣')
    assert '3613' in out and 'collection_reminder' in out
    assert 'collection_reminder' in f('ذكري العميل بالفاتورة 3613')
    assert 'collection_reminder' not in f('سجلي فاتورة جديدة رقم ٤٤')
    assert f('سجلي فاتورة جديدة رقم ٤٤').endswith('44')
