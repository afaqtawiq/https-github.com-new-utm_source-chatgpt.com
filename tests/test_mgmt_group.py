import asyncio

import pytest

from app import mgmt_group as mg


@pytest.fixture(autouse=True)
def on(monkeypatch):
    monkeypatch.setenv('MGMT_GROUP_ENABLED', '1')
    yield
    from app.storage import db
    with db() as c:
        mg.init(c)
        c.execute('DELETE FROM mgmt_group_members')
        c.execute('DELETE FROM mgmt_group_commands')


def test_group_name_and_addressing():
    assert mg.is_mgmt('افاق طويق الادارة والمحاسبة') and mg.is_mgmt('آفاق طويق الإدارة والمحاسبة')
    assert not mg.is_mgmt('قروب Abid')
    assert mg.ADDRESSED.search('فيصل وين وصلت شحنة مواقيد؟') and mg.ADDRESSED.search('نفذ 1234')
    assert not mg.ADDRESSED.search('صباح الخير يا شباب')


def test_members_get_manager_rights_and_commands_queue(monkeypatch):
    monkeypatch.setenv('WHATSAPP_COMMAND_OWNER', '+966557345991')
    assert mg.note('g1', 'آفاق طويق الإدارة والمحاسبة', 'm1', 'incoming', '+966500001111', 'أحمد', 'سلطان اطلب الفاتورة')
    assert mg.note('g1', 'آفاق طويق الإدارة والمحاسبة', 'm2', 'incoming', '+966500001111', 'أحمد', 'تمام')
    assert not mg.note('g2', 'قروب عميل', 'm3', 'incoming', '+966500002222', 'x', 'فيصل؟')
    from app import team
    assert team.team()['966500001111']['manager'] is True if '966500001111' in team.team() else any(
        v['manager'] for k, v in team.team().items() if k.endswith('500001111'))
    from app.storage import db
    with db() as c:
        rows = c.execute("SELECT message_id FROM mgmt_group_commands").fetchall()
    assert [r['message_id'] for r in rows] == ['m1']


def test_notify_skips_owner(monkeypatch):
    monkeypatch.setenv('WHATSAPP_COMMAND_OWNER', '+966500001111')
    sent = []

    async def fake(to, text, **k):
        sent.append(to)
    from app import zernio_whatsapp
    monkeypatch.setattr(zernio_whatsapp, 'send', fake)
    mg.note('g1', 'آفاق طويق الإدارة والمحاسبة', 'm9', 'incoming', '+966500003333', 'سعد', 'السلام')
    assert asyncio.run(mg.notify('تحديث'))
    assert '+966500001111' not in sent and '+966500003333' in sent


def test_notice_goes_in_group_when_work_computer_is_on(monkeypatch):
    monkeypatch.setenv('WHATSAPP_COMMAND_OWNER', '+966500001111')
    mg.note('g1', 'آفاق طويق الإدارة والمحاسبة', 'm10', 'incoming', '+966500004444', 'خالد', 'السلام')
    monkeypatch.setattr(mg, 'runner_online', lambda seconds=45: True)
    sent = []

    async def fake(to, text, **k):
        sent.append(to)
    from app import zernio_whatsapp
    monkeypatch.setattr(zernio_whatsapp, 'send', fake)
    assert asyncio.run(mg.notify('تحديث الشحنات'))
    assert sent == []
    from app.storage import db
    with db() as c:
        row = c.execute("SELECT kind, params_json FROM runner_tasks ORDER BY id DESC LIMIT 1").fetchone()
    assert row['kind'] == 'wa_group_post' and 'تحديث الشحنات' in row['params_json']
    mg.fallback({'text': 'تحديث الشحنات'})
    assert sent == ['+966500004444']
