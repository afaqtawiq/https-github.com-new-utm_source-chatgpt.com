"""نورة: طلب السداد في قروب العميل المفتوح على واتساب ويب فقط (قروب Abid، 23 ديسمبر 2026)."""
import importlib.util
import re
from pathlib import Path

SRC = (Path(__file__).resolve().parents[1] / 'app' / 'invoice_collection.py').read_text(encoding='utf-8')


def _match():
    ns = {'re': re}
    start = SRC.index('def match_web_group')
    end = SRC.index('\ndef ', start + 10)
    exec(SRC[start:end], ns)
    return ns['match_web_group']


def test_hint_matches_one_web_group():
    m = _match()
    names = ['Abid fast / Afaq twiq', 'سكرتارية آفاق طويق', 'حسابات الشدريسي']
    assert m('abid', names) == 'Abid fast / Afaq twiq'
    assert m('Abid fast / Afaq twiq', names) == 'Abid fast / Afaq twiq'
    assert m('قروب عمران', names) is None
    assert m('آفاق', ['آفاق طويق الإدارة', 'سكرتارية آفاق طويق']) is None  # ambiguous → nothing


def test_failed_web_post_never_falls_back_privately():
    runner = (Path(__file__).resolve().parents[1] / 'app' / 'agent_runner.py').read_text(encoding='utf-8')
    i = runner.index("startswith('collect:')")
    assert 'web_post_failed' in runner[i:i + 300] and 'mgmt_group.fallback' not in runner[i:i + 300]
