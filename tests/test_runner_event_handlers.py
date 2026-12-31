import re
from pathlib import Path


def test_no_builtin_playwright_handlers():
    """Playwright tags every handler with an attribute; a builtin such as list.append cannot take one and the
    whole WhatsApp file download failed (30 Dec 2026)."""
    src = Path(__file__).resolve().parents[1].joinpath('desktop-runner', 'afaq_runner.py').read_text(encoding='utf-8')
    bad = re.findall(r"\.(?:on|once|remove_listener)\(\s*'[a-z]+'\s*,\s*[\w.]+\.(?:append|add|put)\s*\)", src)
    assert not bad, bad
