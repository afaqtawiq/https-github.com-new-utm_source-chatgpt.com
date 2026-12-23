from pathlib import Path


def test_reminder_after_nfz_is_manual_dispatch():
    src = (Path(__file__).resolve().parents[1] / 'app' / 'invoice_collection.py').read_text(encoding='utf-8')
    i = src.index('def run():')
    block = src[i:i + 600]
    assert 'with z.manual_dispatch():' in block and block.index('manual_dispatch') < block.index('z.send(')
