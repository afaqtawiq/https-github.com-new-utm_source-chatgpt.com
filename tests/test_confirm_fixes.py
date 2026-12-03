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
