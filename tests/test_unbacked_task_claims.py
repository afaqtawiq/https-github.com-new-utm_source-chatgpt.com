"""هند (1 Jan 2027, request #30): سلطان said «تم تشغيل جمع الملفات … المهمة جارية على جهاز العمل (#12191)» before any
group_files task had run. A task may be announced only from a tool result of the same turn."""
from app import command_agent as ca

SULTAN = ('تم تشغيل جمع الملفات من القروب «افاق طويق للتخليص الجمركي» — المهمة جارية على جهاز العمل (#12191). '
          'فحصت ملفات الشحنات والمستندات.')


def _tool(text):
    return [{'role': 'user', 'content': 'اجمع الملفات'},
            {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 'x', 'content': text}]}]


def test_claim_without_any_tool_is_unbacked():
    assert ca.unbacked_task_claim(SULTAN, [{'role': 'user', 'content': 'اجمع الملفات'}])


def test_task_number_not_in_tool_result_is_unbacked():
    assert ca.unbacked_task_claim(SULTAN, _tool('نتائج البحث: لا شيء'))
    assert ca.unbacked_task_claim('تابعت المهمة (#12191) وهي جارية', _tool('📥 جهاز العمل يفتح الآن «X» (مهمة #12193).'))


def test_real_tool_result_backs_the_claim():
    tool = '📥 جهاز العمل يفتح الآن «افاق طويق للتخليص الجمركي» ويجمع ملفاته (مهمة #12193).'
    assert not ca.unbacked_task_claim('تم تشغيل جمع الملفات — المهمة جارية على جهاز العمل (#12193).', _tool(tool))
    # a number the requester himself gave is not invented
    assert not ca.unbacked_task_claim('المهمة #12193 جارية', [{'role': 'user', 'content': 'x'}], raw='وش صار في المهمة #12193؟')
    # ordinary answers are untouched
    assert not ca.unbacked_task_claim('الحاوية MSKU1234567 وصلت الميناء.', [{'role': 'user', 'content': 'x'}])
    assert not ca.unbacked_task_claim('البيان رقم 123456 بتاريخ اليوم', [{'role': 'user', 'content': 'x'}])


def _run(monkeypatch, replies, handler=None):
    monkeypatch.setenv('ANTHROPIC_API_KEY', 'offline-test')
    monkeypatch.setattr(ca, '_member', lambda: {'name': 'هند', 'manager': True})
    if handler:
        monkeypatch.setitem(ca.HANDLERS, 'group_files', handler)
    systems = []
    def scripted(messages, system):
        systems.append(system)
        return replies[min(len(systems), len(replies)) - 1]
    monkeypatch.setattr(ca, 'call_model', scripted)
    class DB:
        def execute(self, *args): return None
    token = ca.OFFICE.set({'key': 'containers', 'tools': {'group_files'}, 'system': 'سلطان', 'history': []})
    try:
        return ca.run_agent(DB(), 'اجمع ملفات قروب افاق طويق للتخليص الجمركي'), systems
    finally:
        ca.OFFICE.reset(token)


def test_agent_retries_then_calls_the_real_tool(monkeypatch):
    ran = []
    text = lambda t: {'content': [{'type': 'text', 'text': t}]}
    replies = [text(SULTAN),
               {'content': [{'type': 'tool_use', 'id': 'g', 'name': 'group_files',
                             'input': {'group': 'افاق طويق للتخليص الجمركي', 'request': 'اجمع'}}]},
               text('تم تشغيل جمع الملفات (مهمة #12193).')]
    reply, systems = _run(monkeypatch, replies,
                          lambda c, a: ran.append(a) or '📥 جهاز العمل يفتح الآن «افاق طويق للتخليص الجمركي» (مهمة #12193).')
    assert ran and '#12193' in reply and '⚠️' not in reply
    assert ca.UNBACKED_TASK_NOTE in systems[1] and ca.UNBACKED_TASK_NOTE not in systems[0]


def test_agent_flags_a_claim_it_keeps_making(monkeypatch):
    reply, systems = _run(monkeypatch, [{'content': [{'type': 'text', 'text': SULTAN}]}])
    assert len(systems) == 2
    assert reply.startswith('⚠️ لم تُشغَّل أي مهمة فعليًا')
