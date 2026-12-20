"""Read-only planning tools for the agriculture desk."""
import json
import os
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit

import httpx

KEY = 'agriculture'
DOMAINS = ('ttea.gov.sd', 'arc.gov.sd', 'nvuj.nilevalley.edu.sd', 'fao.org', 'cgiar.org', 'icrisat.org')
BUDGET_TOOL = {
    'name': 'agriculture_budget',
    'description': 'Compute a draft farm budget in SDG. Only use values provided in the conversation or study, explicitly label estimates. Each yield is gross DRY metric tons per feddan, matching the product sold; deductions apply only once.',
    'input_schema': {'type': 'object', 'additionalProperties': False,
        'properties': {k: {'type': 'number'} for k in ('feddans', 'cost_per_feddan_sdg', 'price_per_ton_sdg',
            'loss_pct', 'low_yield', 'base_yield', 'high_yield')},
        'required': ['feddans', 'cost_per_feddan_sdg', 'price_per_ton_sdg', 'loss_pct', 'low_yield', 'base_yield', 'high_yield']},
}


def budget(args):
    try:
        a, cost, price, loss, low, mid, high = (
            Decimal(str(args[k])) for k in BUDGET_TOOL['input_schema']['required'])
        if (not all(n.is_finite() and abs(n) <= 10**15 for n in (a, cost, price, loss, low, mid, high))
                or min(a, cost, price) < Decimal('0.000001') or not 0 <= loss <= Decimal('99.9999')
                or not 0 <= low <= mid <= high or high < Decimal('0.000001')
                or 0 < mid < Decimal('0.000001')):
            raise ValueError
    except (InvalidOperation, KeyError, TypeError, ValueError):
        return 'المدخلات ناقصة أو غير صالحة: أدخل مساحة وتكلفة وسعرًا موجبة، وفاقدًا أقل من 100%، وإنتاجية جافة مرتبة.'
    usable = 1 - loss / 100
    def scenario(y):
        revenue = y * usable * price
        return {'المباع_طن_للفدان': str(y * usable), 'الإيراد_للفدان': str(revenue),
                'الربح_للفدان': str(revenue - cost), 'الربح_للمساحة': str((revenue - cost) * a)}
    return json.dumps({'العملة': 'SDG', 'التكلفة_التشغيلية_للمساحة': str(a * cost),
        'إنتاجية_التعادل_الجافة_طن_للفدان': str((cost / price / usable).quantize(Decimal('0.0001'))),
        'سعر_التعادل_للطن_في_السيناريو_الأساسي': str((cost / mid / usable).quantize(Decimal('0.01'))) if mid else None,
        'متحفظ': scenario(low), 'أساسي': scenario(mid), 'متفائل': scenario(high)}, ensure_ascii=False)


def citation_urls(blocks):
    urls = []
    for b in blocks:
        if b.get('type') != 'text':
            continue
        for c in b.get('citations') or []:
            url = c.get('url') or ''
            try:
                u = urlsplit(url)
                host = u.hostname or ''
                if (c.get('type') == 'web_search_result_location' and u.scheme == 'https'
                        and not u.username and not u.password and
                        any(host == d or host.endswith('.' + d) for d in DOMAINS) and url not in urls):
                    urls.append(url)
            except ValueError:
                continue
    return urls[:8]


def consult(messages, system, model, api_key, document_reader):
    """Isolated tool loop; no generic office handlers or external writes."""
    web = {'type': 'web_search_20250305', 'name': 'web_search', 'max_uses': 4, 'allowed_domains': list(DOMAINS)}
    doc = {'name': 'agriculture_read_file', 'description': 'Read the current or latest agriculture file uploaded by this owner only.',
           'input_schema': {'type': 'object', 'properties': {'question': {'type': 'string'}}, 'required': ['question']}}
    tools = [web, BUDGET_TOOL] + ([doc] if document_reader else [])
    messages = list(messages)
    sources = []
    searched = False
    outputs = []
    try:
        with httpx.Client(timeout=float(os.getenv('COMMAND_AGENT_TIMEOUT', '100'))) as client:
            for _ in range(5):
                response = client.post('https://api.anthropic.com/v1/messages',
                    headers={'x-api-key': api_key, 'anthropic-version': '2023-06-01'},
                    json={'model': model, 'max_tokens': 2300, 'system': system, 'tools': tools, 'messages': messages})
                response.raise_for_status()
                data = response.json()
                blocks = data.get('content') or []
                sources.extend(u for u in citation_urls(blocks) if u not in sources)
                searched |= any(b.get('type') == 'server_tool_use' and b.get('name') == 'web_search' for b in blocks)
                pending = [b for b in blocks if b.get('type') == 'tool_use']
                if data.get('stop_reason') == 'pause_turn':
                    messages.append({'role': 'assistant', 'content': blocks})
                    continue
                if not pending:
                    answer = '\n'.join(b.get('text', '') for b in blocks if b.get('type') == 'text').strip()[:5100]
                    if sources:
                        answer += '\n\nمصادر البحث:\n' + '\n'.join(sources[:8])
                    elif searched:
                        answer += '\n\nلم يرجع البحث بمصدر موثّق يمكن الاستناد إليه.'
                    else:
                        answer += '\n\nلم يُتحقق من معلومات أو أسعار عبر الإنترنت في هذه الجولة.'
                    return answer.strip()
                messages.append({'role': 'assistant', 'content': blocks})
                results = []
                for call in pending:
                    args = call.get('input') or {}
                    if call.get('name') == 'agriculture_budget':
                        result = budget(args)
                        outputs.append(result)
                    elif call.get('name') == 'agriculture_read_file' and document_reader:
                        result = document_reader(str(args.get('question') or 'لخص البيانات')[:1000])
                    else:
                        result = 'هذه الأداة غير متاحة لقسم الزراعة.'
                    results.append({'type': 'tool_result', 'tool_use_id': call['id'], 'content': str(result)[:5500]})
                messages.append({'role': 'user', 'content': results})
    except (httpx.HTTPError, KeyError, ValueError, TypeError):
        pass
    return ('تعذر إكمال الرد أو التحقق من البحث الآن. لم يُرسل أو يُعتمد أي شيء.'
            + ('\nآخر نتيجة حسابية: ' + outputs[-1] if outputs else ''))
