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


def test_named_group_web_scope():
    import datetime as dt
    now = dt.datetime.now(dt.timezone.utc)
    assert mg.is_mgmt('آفاق طويق الإدارة والمحاسبة')
    assert not mg.is_mgmt('شركة أخرى الإدارة والمحاسبة')
    assert not mg.is_mgmt('آفاق طويق الإدارة والمحاسبة الخارجي')
    assert mg.web_request('يا نورة: كم الرصيد؟') == ('finance', 'كم الرصيد؟')
    assert mg.web_request('مدير المكتب ارسل التقرير') == ('manager', 'ارسل التقرير')
    assert mg.web_request('صباح الخير يا شباب') is None
    assert mg.web_request('خالد كم حمولة؟') is None
    assert mg.wire_command('نوره جهزي التقرير') == 'نورة: جهزي التقرير'
    assert not mg.is_recent(now - dt.timedelta(hours=1), now)
    assert mg.is_recent(now - dt.timedelta(minutes=5), now)
    assert not mg.is_recent(None, now)
    assert not any('send' in x or 'post' in x or 'record' in x or 'invoice' in x for t in mg.WEB_READ_ONLY.values() for x in t)


def test_web_note_does_not_grant_manager_rights():
    from app.storage import db, utcnow
    name = 'افاق طويق الادارة والمحاسبة'
    assert mg.note('waweb:' + name, name, 'web1', 'incoming', '', 'عضو', 'نورة كم الذمم؟', utcnow())
    assert not mg.note('waweb:' + name, name, 'web2', 'incoming', '', 'عضو', 'مرحبا', utcnow())
    assert not mg.note('waweb:' + name, name, 'web3', 'outgoing', '', 'عضو', 'نورة كم الذمم؟', utcnow())
    assert mg.members() == []
    with db() as c:
        rows = c.execute("SELECT sender, message_id FROM mgmt_group_commands").fetchall()
    assert [(r['sender'], r['message_id']) for r in rows] == [('waweb:' + name, 'web1')]


def test_web_reply_only_to_authorized_group(monkeypatch):
    from app import agent_runner
    calls = []
    monkeypatch.setattr(mg, 'runner_online', lambda: True)
    monkeypatch.setattr(agent_runner, 'create_task', lambda kind, params, author: (calls.append(params) or 123, None))
    assert mg.post('نورة: الرد', 'reply', mg.GROUP_TITLE, mg.WEB_REPLY_PURPOSE) == 123
    assert calls[0]['group'] == mg.GROUP_TITLE and calls[0]['purpose'] == mg.WEB_REPLY_PURPOSE
    assert not mg.post('ممنوع', 'reply', 'حسابات شركة ثانية', mg.WEB_REPLY_PURPOSE)
    assert len(calls) == 1
    monkeypatch.setattr(mg, 'notify', lambda *a, **k: pytest.fail('private fallback forbidden'))
    mg.fallback(calls[0])


def test_reorganization_request_is_plan_not_tool_menu(monkeypatch):
    from app import command_agent, office_conversation
    request = 'مطلوب اعادة ترتيب الحسابات وطريقة التعامل مع الحسابات'
    assert office_conversation.process_improvement(request)
    assert not office_conversation.process_improvement('نورة اصدار فاتورة للعميل')
    monkeypatch.setattr(command_agent, 'run_agent', lambda c, raw: 'ما وضح لي طلبك بعد، حدد أي واحد وأنفذه لك.')
    answer = mg.web_answer('نورة ' + request)
    assert 'مطابقة الفواتير' in answer and 'لم أعدّل أي قيد' in answer
    assert 'حدد أي واحد' not in answer
    assert office_conversation.whatsapp_format('**نتائج الفحص** 100 ريال') == '*نتائج الفحص* 100 ريال'


def test_no_reply_loop_or_duplicate_read(monkeypatch):
    from app.storage import db, utcnow
    name, at = mg.GROUP_TITLE, utcnow()
    body = 'نورة مطلوب اعادة ترتيب الحسابات وطريقة التعامل مع الحسابات'
    assert mg.note_web_observation(name, 'msg-a', body, at, True)
    assert not mg.note_web_observation(name, 'msg-a', body, at, False)
    assert not mg.note_web_observation(name, 'msg-b', body, at, False)
    assert not mg.note_web_observation(name, 'reply-a', 'نورة — المحاسبة:\\nفهمت المطلوب', at, False)
    assert not mg.note_web_observation(name, 'reply-b', 'مدير المكتب:\\nراجعنا الطلب', at, False)
    assert mg.note_web_observation(name, 'msg-c', 'نورة كملي الخطة', at, True)
    with db() as c:
        rows = c.execute('SELECT message_id FROM mgmt_group_commands ORDER BY message_id').fetchall()
    assert [r['message_id'] for r in rows] == ['msg-a', 'msg-c']


def test_group_history_only_same_writer_and_group():
    from app.storage import db, utcnow
    name, sender, at = mg.GROUP_TITLE, mg.WEB_PREFIX + mg.GROUP_TITLE, utcnow()
    with db() as c:
        mg.init(c)
        for mid, who, query, reply, status in [
            ('h1', sender, 'نورة راجعي الحسابات', 'خطة المراجعة', 'queued_in_group'),
            ('h2', sender, 'مدير المكتب راجع التقرير', 'رد المدير', 'queued_in_group'),
            ('h3', 'waweb:قروب آخر', 'نورة راجعي الحسابات', 'خاص', 'queued_in_group'),
            ('h4', sender, 'نورة كملي', '', 'pending'),
        ]:
            c.execute('INSERT INTO mgmt_group_commands(message_id,sender,text,reply,status,created_at) VALUES(%s,%s,%s,%s,%s,%s)',
                      (mid, who, query, reply, status, at))
        assert mg.web_history(c, sender, 'h4', 'finance') == [{'command': 'راجعي الحسابات', 'reply': 'خطة المراجعة'}]


def test_internal_group_message_is_direct_reply(monkeypatch):
    from app import command_agent
    def fake(c, raw):
        scope = command_agent.OFFICE.get()
        assert 'نص إجابتك سيُنشر فيه مرة واحدة' in scope['system']
        assert 'رامي' in scope['system']
        assert 'send_management_group' not in scope['tools']
        return 'رامي، نرجو مراجعة الكشف وتأكيد الاستلام.'
    monkeypatch.setattr(command_agent, 'run_agent', fake)
    assert mg.web_answer('نورة ارسلي لرامي في القروب نرجو مراجعة الكشف') == 'رامي، نرجو مراجعة الكشف وتأكيد الاستلام.'


def test_exact_group_tool_uses_confirmation(monkeypatch):
    from app import command_agent as ca
    from app.storage import db
    monkeypatch.setattr(ca, '_member', lambda: {'manager': True})
    monkeypatch.setattr(ca, '_pending', lambda c, action: 'ABC123')
    with db() as c:
        assert 'نفذ ABC123' in ca.tool_send_management_group(c, {'group': mg.GROUP_TITLE, 'text': 'رامي، راجع الكشف.'})
        assert 'لم تُرسل' in ca.tool_send_management_group(c, {'group': 'قروب عميل', 'text': 'رسالة'})
        token = mg.IN_GROUP.set(True)
        try:
            assert 'ولا تنشئ مهمة' in ca.tool_send_management_group(c, {'group': mg.GROUP_TITLE, 'text': 'رسالة'})
        finally:
            mg.IN_GROUP.reset(token)
    monkeypatch.setattr(ca, '_member', lambda: {'manager': False})
    with db() as c:
        assert 'لم تُرسل' in ca.tool_send_management_group(c, {'group': mg.GROUP_TITLE, 'text': 'رسالة'})
