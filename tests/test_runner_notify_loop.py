import asyncio, importlib.util, pathlib, sys, types
from unittest.mock import Mock, patch

_storage = types.ModuleType('app.storage'); _storage.db = Mock(side_effect=AssertionError('db')); _storage.utcnow = Mock()
with patch.dict(sys.modules, {'app.storage': _storage}):
    _spec = importlib.util.spec_from_file_location('_ar_notify', pathlib.Path(__file__).resolve().parents[1] / 'app' / 'agent_runner.py')
    ar = importlib.util.module_from_spec(_spec); _spec.loader.exec_module(ar)


def _briefing(sent):
    mod = types.ModuleType('app.owner_briefing')

    async def deliver(text):
        sent.append(text)
    mod.deliver = deliver
    return mod


def test_notify_inside_running_loop_delivers():
    # 31 Dec 2026: ODeX failure alerts were lost with
    # "asyncio.run() cannot be called from a running event loop".
    sent = []

    async def main():
        ar.notify('⚠️ ODeX failed')
        await asyncio.sleep(0)
        await asyncio.sleep(0)

    with patch.dict(sys.modules, {'app.owner_briefing': _briefing(sent)}):
        asyncio.run(main())
    assert sent == ['⚠️ ODeX failed']


def test_notify_without_loop_delivers():
    sent = []
    with patch.dict(sys.modules, {'app.owner_briefing': _briefing(sent)}):
        ar.notify('hello')
    assert sent == ['hello']
