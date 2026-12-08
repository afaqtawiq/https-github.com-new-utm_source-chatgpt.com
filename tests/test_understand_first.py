import asyncio
import json

import httpx

from app import whatsapp_natural as n


def test_messages_keep_unanswered_customer_turns():
    msgs = n.messages('POL Dubai POD Al-Kharj', [{'question': 'Need a truck quote', 'reply': ''},
                                                 {'question': '1 pallet 296x126x48', 'reply': 'Which route?'}])
    assert msgs[0]['role'] == 'user' and 'Need a truck quote' in msgs[0]['content'] and '1 pallet' in msgs[0]['content']
    assert [m['role'] for m in msgs] == ['user', 'assistant', 'user']


def test_understand_reads_json(monkeypatch):
    monkeypatch.setenv('WHATSAPP_UNDERSTAND', '1')
    reading = {'intent': 'transport_quote', 'wants': 'عرض سعر نقل شاحنة من دبي إلى الخرج', 'given': 'المسار والأبعاد',
               'missing': 'الوزن', 'language': 'en', 'avoid': 'أسعار السجل وسابر'}

    def handle(request):
        return httpx.Response(200, json={'content': [{'type': 'text', 'text': json.dumps(reading, ensure_ascii=False)}]})
    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **k: original(transport=httpx.MockTransport(handle)))
    got = asyncio.run(n.understand('POL Dubai POD Al-Kharj truck', [], 'k'))
    assert got['intent'] == 'transport_quote'
    block = n.focus_block(got)
    assert 'الخرج' in block and 'الإنجليزية' in block and 'سابر' in block
