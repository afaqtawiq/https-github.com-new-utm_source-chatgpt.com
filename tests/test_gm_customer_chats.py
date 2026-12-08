import json



def test_recent_customer_chats_lists_latest_customer(monkeypatch):
    from app import command_agent

    class C:
        def execute(self, sql, params=()):
            class R:
                def fetchall(self_inner):
                    import datetime as dt
                    now = dt.datetime(2026, 12, 8, 8, 0, tzinfo=dt.timezone.utc)
                    return [{'sender': '+971506842113', 'payload': json.dumps({'question': 'POL Dubai POD Al-Kharj truck'}),
                             'reply_text': 'Costs: SABER 1400', 'status': 'sent', 'updated_at': now},
                            {'sender': '+966500000001', 'payload': json.dumps({'question': 'نفذ'}),
                             'reply_text': 'x', 'status': 'sent', 'updated_at': now}]
            return R()
    monkeypatch.setenv('WHATSAPP_COMMAND_OWNER', '+966500000001')
    text = command_agent.recent_customer_chats(C())
    assert '+971506842113' in text and 'Al-Kharj' in text and 'SABER 1400' in text
    assert '+966500000001' not in text
