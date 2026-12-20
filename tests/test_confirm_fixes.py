"""Owner (3 Dec 2026): «في اجراء رسمي منتظرني ليش» + «مرسل نفذ بدون رقم»."""
import datetime as dt

from app import command_agent as ca, whatsapp_admin as wa


def _msgs(tool_text):
    return [{'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 'x', 'content': tool_text}]}]


def test_missing_code_is_appended():
    out = ca.confirm_codes('✅ جهّز فيصل الإيميل. اكتب «نفذ» لتأكيد إرساله.', _msgs('جاهز. للإرسال اكتب: نفذ 923A85'))
    assert 'نفذ 923A85' in out


def test_claimed_without_tool_is_flagged():
    out = ca.confirm_codes('✅ جهّز فيصل الإيميل. اكتب «نفذ» لتأكيد إرساله.', [])
    assert 'لم يُجهَّز أي أمر' in out
    assert ca.confirm_codes('تم. نفذ 923A85', _msgs('نفذ 923A85')) == 'تم. نفذ 923A85'


class C:
    def __init__(self, rows):
        self.rows, self.updated = rows, []

    def execute(self, sql, params=()):
        me = self
        class R:
            def fetchall(self_):
                return me.rows
            def fetchone(self_):
                if sql.lstrip().startswith('UPDATE'):
                    me.updated.append(params[0])
                    return {'command': 'cmd-' + params[0]}
                return None
        return R()


def test_bare_confirm_runs_the_newest_fresh_request(monkeypatch):
    monkeypatch.setattr(wa, '_created_column', lambda c: True)
    now = dt.datetime.now(dt.timezone.utc)
    rows = [{'token': 'NEW111', 'command': '__agent_action__:{"tool":"shipment_step"}', 'created_at': now, 'fresh': True},
            {'token': 'OLD222', 'command': '__agent_action__:{"tool":"customer_care_send"}', 'created_at': now - dt.timedelta(minutes=9), 'fresh': True}]
    c = C(rows)
    row, note = wa.pending_without_code(c, 'نفذ', 's', 'conv')
    assert note is None and row['command'] == 'cmd-NEW111'
    rows[0]['created_at'] = now - dt.timedelta(minutes=8, seconds=30)  # two at almost the same time → still ask
    row, note = wa.pending_without_code(C(rows), 'نفذ', 's', 'conv')
    assert row is None and 'نفذ NEW111' in note


def test_honesty_rules_reach_the_agent():
    assert 'لا تلم المالك' in ca.HONESTY and 'إيصال سداد' in ca.HONESTY


def test_office_routes_dialects_without_losing_the_original_request():
    from app import virtual_office as vo
    assert vo.route('يا نُورَة، عايز كشف شهر نوفمبر') == ('finance', 'عايز كشف شهر نوفمبر')
    assert vo.route('أمجد ممكن تراجع كشف اليوم') == ('exchange', 'ممكن تراجع كشف اليوم')
    assert vo.route('فيصل داير أعرف مطلوبات الشحنة') == ('clearance', 'داير أعرف مطلوبات الشحنة')
    assert vo.route('سلطان لا ترسل الإيميل الآن') == ('containers', 'لا ترسل الإيميل الآن')
    assert vo.route('سلمى: احفظي المستند') == ('archive', 'احفظي المستند')
    assert vo.route('فيصل شاف العميل أمس') is None
    assert vo.route('سعر النقل من جدة إلى الرياض') is None


def test_office_dialogue_uses_only_current_author_and_direct_channels():
    from app import office_conversation as oc
    rows = [
        {'author': 'المالك', 'channel': 'المنصة', 'command': 'كشف العميل أ', 'reply': 'أي شهر؟'},
        {'author': 'العميل', 'channel': 'المنصة', 'command': 'عميل آخر', 'reply': 'رد مستقل'},
        {'author': 'المالك', 'channel': 'قروب', 'command': 'طلب خارجي', 'reply': 'رد قروب'},
        {'author': 'المالك', 'channel': 'اجتماع', 'command': 'نوفمبر', 'reply': 'يناير ليس المطلوب'},
        {'author': 'نورة (زميل)', 'channel': 'زميل', 'command': 'بيان آخر', 'reply': 'نتيجة زميل'},
    ]
    picked = oc.matching_history(rows, 'المالك', 'المنصة')
    assert [m['command'] for m in picked] == ['كشف العميل أ', 'نوفمبر']
    assert oc.history_turns(picked) == [('كشف العميل أ', 'أي شهر؟'), ('نوفمبر', 'يناير ليس المطلوب')]
    assert oc.matching_history(rows, 'المالك', 'قروب') == []
    assert oc.matching_history(rows, 'نورة (زميل)', 'زميل')[0]['command'] == 'بيان آخر'
    assert oc.matching_history(rows, '', 'المنصة') == []


def test_office_preserves_codes_and_constraints_when_text_is_long():
    from app import office_conversation as oc
    huge = 'بداية الحقيقة ' + 'س'*5000 + ' نفذ A1B2C3 ' + 'ص'*5000 + ' نهاية الحقيقة'
    result = oc.bounded_result(huge, 3000)
    assert len(result) <= 3000 and 'بداية الحقيقة' in result and 'نهاية الحقيقة' in result and 'نفذ A1B2C3' in result
    assert oc.bounded_result(0) == '0'
    request = oc.bounded_request('طلب مهم ' + 'س'*8000 + ' لا ترسل قبل موافقتي')
    assert 'طلب مهم' in request and 'لا ترسل قبل موافقتي' in request
    assert len(request) <= 7000


def test_office_policy_preserves_dept_tools_and_shared_archive_permission(monkeypatch):
    from app import virtual_office as vo
    monkeypatch.setattr(vo, 'snapshot_text', lambda key: 'أرقام اختبار')
    monkeypatch.setenv('NOURA_ACCOUNTS_ENABLED', '0')
    available = {t['name'] for t in ca.TOOLS}
    for key, dept in vo.DEPARTMENTS.items():
        scope = vo.scope(key)
        if key == 'agriculture':
            # The agriculture desk uses an isolated handler, not shared office tools.
            assert scope['tools'] == set()
            assert dept['role'] in scope['system']
            continue
        # only Noura (finance) may also prepare a message for the management group (16 Dec 2026)
        extra = {'archive_delete'} | ({'send_management_group'} if key == 'finance' else set())
        if key == 'saber':
            # Sara must not inherit generic write/search tools or finance privileges.
            expected = {'saber_device', 'saber_workbench', 'saber_certificate', 'tariff',
                        'import_requirements', 'team_documents', 'ask_document', 'group_files',
                        'shipment_file', 'ask_colleague', 'office_report', 'archive_delete'}
            assert expected <= available
            assert scope['tools'] == expected
        else:
            assert scope['tools'] == (set(dept['tools']) | set(vo.COMMON) | {'office_report'} | extra) & available
        assert dept['role'] in scope['system']
        assert 'اللهجات' in scope['system'] and 'لا تخترع رمزًا' in scope['system']
        assert 'أمجد' in scope['system'] and 'سلمى' in scope['system']
    # The production Noura cutover keeps the management tool and both new account tools.
    monkeypatch.setenv('NOURA_ACCOUNTS_ENABLED', '1')
    finance = vo.scope('finance')
    assert {'daily_profit', 'noura_import_statement', 'send_management_group'} <= finance['tools']
    assert {'saber_device', 'saber_workbench'}.isdisjoint(finance['tools'])
    assert {'daily_profit', 'noura_import_statement'}.isdisjoint(vo.scope('saber')['tools'])


def test_office_agent_reads_selected_dialogue_preserves_codes_and_blocks_other_tools(monkeypatch):
    import copy
    from app import office_conversation as oc
    monkeypatch.setenv('ANTHROPIC_API_KEY', 'offline-test')
    monkeypatch.setattr(ca, '_member', lambda: {'name': 'المالك', 'manager': True})
    called = []
    monkeypatch.setitem(ca.HANDLERS, 'search', lambda c, a: 'بيانات مؤكدة ' + 'س'*6500 + ' نفذ A1B2C3 ' + 'ص'*4000)
    monkeypatch.setitem(ca.HANDLERS, 'send_whatsapp', lambda c, a: called.append(a) or 'MUST NOT RUN')
    calls = []
    def scripted(messages, system):
        calls.append((copy.deepcopy(messages), system))
        if len(calls) == 1:
            return {'content': [
                {'type': 'tool_use', 'id': 'safe', 'name': 'search', 'input': {'query': 'العميل أ'}},
                {'type': 'tool_use', 'id': 'blocked', 'name': 'send_whatsapp', 'input': {'to': 'fake'}},
            ]}
        return {'content': [{'type': 'text', 'text': 'النتيجة ' + 'س'*7000 + ' خاتمة'}]}
    monkeypatch.setattr(ca, 'call_model', scripted)
    class DB:
        def execute(self, *args): return None
    tx = ca.OFFICE.set({'key': 'finance', 'tools': {'search'}, 'system': oc.GUIDANCE,
                        'history': [{'command': 'كشف العميل أ', 'reply': 'أي شهر؟'}]})
    try:
        reply = ca.run_agent(DB(), 'نوفمبر دون إرسال')
    finally:
        ca.OFFICE.reset(tx)
    assert [m['content'] for m in calls[0][0]] == ['كشف العميل أ', 'أي شهر؟', 'نوفمبر دون إرسال']
    assert 'لا تعتبر آخر عميل' in calls[0][1]
    assert not called
    results = calls[1][0][-1]['content']
    assert 'نفذ A1B2C3' in results[0]['content'] and 'خارج صلاحيات قسمك' in results[1]['content']
    assert 'نفذ A1B2C3' in reply and 'خاتمة' in reply


def test_office_meeting_attachment_keeps_both_instruction_sets(monkeypatch):
    from contextlib import nullcontext
    from app import virtual_office as vo
    selected = [{'command': 'كشف شهر نوفمبر', 'reply': 'ارفع المستند'}]
    calls = []
    monkeypatch.setattr(vo, 'conversation_history', lambda *args: selected)
    monkeypatch.setattr(vo, 'scope', lambda key: {'key': key, 'tools': {'ask_document'}, 'system': 'سياسة القسم'})
    monkeypatch.setattr(vo, 'db', lambda: nullcontext(object()))
    monkeypatch.setattr(vo, 'log', lambda *args: None)
    def run(c, prompt):
        calls.append((prompt, ca.OFFICE.get()))
        return 'نتيجة اختبار'
    monkeypatch.setattr(ca, 'run_agent', run)
    assert vo.ask('finance', 'راجعيه', 'المالك', attached=('كشف.pdf', 'pdf'), meeting=True, chat=('office','office')) == 'نتيجة اختبار'
    prompt, scope = calls[0]
    assert 'اجتماع الفريق' in prompt and 'كشف.pdf' in prompt and 'راجعيه' in prompt
    assert scope['history'] == selected and 'اجتماع الفريق' in scope['system']


def test_office_reports_confirmed_tool_result_if_the_model_interrupts(monkeypatch):
    import httpx
    monkeypatch.setenv('ANTHROPIC_API_KEY', 'offline-test')
    monkeypatch.setattr(ca, '_member', lambda: {'name': 'المالك', 'manager': True})
    monkeypatch.setitem(ca.HANDLERS, 'search', lambda *args: 'تم تجهيز المسودة، للتأكيد اكتب: نفذ B2C3D4')
    count = 0
    def scripted(*args):
        nonlocal count
        count += 1
        if count == 1:
            return {'content': [{'type': 'tool_use', 'id': 'one', 'name': 'search', 'input': {}}]}
        raise httpx.ReadTimeout('offline timeout')
    monkeypatch.setattr(ca, 'call_model', scripted)
    class DB:
        def execute(self, *args): return None
    token = ca.OFFICE.set({'key': 'finance', 'tools': {'search'}, 'system': 'اختبار', 'history': []})
    try:
        reply = ca.run_agent(DB(), 'جهزي كشفًا')
    finally:
        ca.OFFICE.reset(token)
    assert 'تعذر إكمال صياغة الرد' in reply and 'تم تجهيز المسودة' in reply and 'نفذ B2C3D4' in reply
