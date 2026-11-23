"""Typed native Anthropic calls with the existing application's response surface.

The responses.parse method is a local adapter, not an OpenAI proxy. Claude
requests go directly to Anthropic messages.parse; explicit GPT overrides retain
the original OpenAI SDK. Each invocation makes one generation request with zero
retries; budget mode first counts the input using the native counting endpoint.
"""
from model_config import anthropic_key, endpoint_for_model, provider_for_model, role_model
import json
import os
from cost_budget import CostBudget, BudgetExceeded, RATES, MAX_OUTPUT
from copy import deepcopy
import atexit
import hashlib
import threading


_SDK_POOL = {}
_SDK_LOCK = threading.Lock()


def close_shared_clients():
    with _SDK_LOCK:
        clients = list(_SDK_POOL.values())
        _SDK_POOL.clear()
    for client in clients:
        client.close()


atexit.register(close_shared_clients)


def shared_sdk(provider, model):
    """Share transport pools, never account allocations or conversation state."""
    key = (provider, endpoint_for_model(model), hashlib.sha256(
        ((anthropic_key() if provider == 'anthropic' else os.getenv('OPENAI_API_KEY')) or '').encode()).hexdigest())
    with _SDK_LOCK:
        if key not in _SDK_POOL:
            if provider == 'openai':
                from openai import OpenAI
                if not os.getenv('OPENAI_API_KEY'):
                    raise ValueError('Configure OPENAI_API_KEY for the explicit OpenAI model override.')
                _SDK_POOL[key] = OpenAI(base_url=endpoint_for_model(model), timeout=600, max_retries=0)
            else:
                from anthropic import Anthropic
                if not anthropic_key():
                    raise ValueError('Configure ANTHROPIC_API_KEY in the local .env file and restart the service.')
                _SDK_POOL[key] = Anthropic(api_key=anthropic_key(), base_url=endpoint_for_model(model), timeout=600, max_retries=0)
        return _SDK_POOL[key]


def anthropic_messages(inputs):
    messages = []
    for message in inputs:
        if message['role'] not in ('user', 'assistant'):
            raise ValueError('Unsupported model message role.')
        source_content = message['content']
        if isinstance(source_content, str):
            source_content = [{'type': 'input_text', 'text': source_content}]
        content = []
        for block in source_content:
            if block['type'] == 'input_text':
                content.append({'type': 'text', 'text': block['text']})
            elif block['type'] == 'input_image':
                url = block['image_url']
                if url.startswith('data:'):
                    header, separator, data = url.partition(',')
                    mime = header[5:].removesuffix(';base64')
                    if (not separator or not header.endswith(';base64') or not data
                            or mime not in ('image/png', 'image/jpeg', 'image/webp', 'image/gif')):
                        raise ValueError('Unsupported image data URL.')
                    image_source = {'type': 'base64', 'media_type': mime, 'data': data}
                elif url.startswith('https://'):
                    image_source = {'type': 'url', 'url': url}
                else:
                    raise ValueError('Images require a data URL or an HTTPS URL.')
                content.append({'type': 'image', 'source': image_source})
            else:
                raise ValueError('Unsupported model content block.')
        messages.append({'role': message['role'], 'content': content})
    return messages


class ClaudeResponse:
    """Preserve the native response while exposing fields used by saved artifacts."""
    def __init__(self, native):
        self.native = native
        self.provider = 'anthropic'
        self.id, self.model, self.usage = native.id, native.model, native.usage
        self._request_id = getattr(native, '_request_id', None)
        self.stop_reason = native.stop_reason
        self.status = 'completed' if native.stop_reason == 'end_turn' else 'incomplete'
        self.output_text = ''.join(block.text for block in native.content if block.type == 'text')
        self.output_parsed = native.parsed_output if self.status == 'completed' else None

    def model_dump(self, **kwargs):
        return dict(provider=self.provider, id=self.id, model=self.model,
                    status=self.status, stop_reason=self.stop_reason,
                    output_text=self.output_text,
                    output_parsed=self.output_parsed.model_dump(mode='json', by_alias=True) if self.output_parsed is not None else None,
                    usage=self.usage.model_dump(mode='json') if self.usage else None,
                    request_id=self._request_id,
                    raw_response=self.native.model_dump(**kwargs))


class ModelClient:
    supports_fixed_cache = True
    def __init__(self, *, anthropic_client=None, openai_client=None, budget_accounts=None):
        self._anthropic = anthropic_client
        self._openai = openai_client
        self.responses = self
        self.base_url = endpoint_for_model(role_model('learner'))
        self.max_retries = 0
        self._budget_receipt = threading.local()
        ledger = os.getenv('FEEDBACK_BUDGET_LEDGER')
        self.budget = CostBudget(ledger) if ledger else None
        self.budget_accounts = (budget_accounts if budget_accounts is not None else
                               json.loads(os.getenv('FEEDBACK_BUDGET_ACCOUNTS', '[]')))

    def can_retry_output_limit(self, response):
        """A retry is a new paid call; uncertain prior charges never qualify."""
        if self.budget is None:
            return True
        receipt = getattr(self._budget_receipt, 'last', None)
        return bool(receipt and receipt[0] is response and receipt[1] is True)

    def generation_dispatched(self):
        return getattr(self._budget_receipt, 'dispatched', False)

    def parse(self, *, model, instructions, input, reasoning, max_output_tokens,
              store, text_format, cache_static=False, on_text_delta=None):
        if store is not False:
            raise ValueError('This research client requires store=False.')
        ticket = None
        self._budget_receipt.last = None
        self._budget_receipt.dispatched = False
        if self.budget:
            if model not in RATES or type(max_output_tokens) is not int or not 1 <= max_output_tokens <= MAX_OUTPUT:
                raise BudgetExceeded('Budget model/output override is unsupported; no request was sent.')
            input = deepcopy(input)
        if provider_for_model(model) == 'openai':
            if self._openai is None:
                self._openai = shared_sdk('openai', model)
            wire_input, wire_instructions = input, instructions
            # Same developer instruction text and same user evidence, with a
            # cache boundary after ONLY the fixed instructions. No dynamic
            # dialogue, knowledge or images are written to the prefix cache.
            if cache_static:
                wire_instructions = None
                wire_input = [{'role':'developer','content':[{'type':'input_text',
                    'text':instructions, 'prompt_cache_breakpoint':{'mode':'explicit'}}]}] + deepcopy(input)
            request = dict(model=model, instructions=wire_instructions, input=wire_input,
                           reasoning=reasoning, max_output_tokens=max_output_tokens,
                           store=False, text_format=text_format)
            if self.budget and getattr(self._openai, 'max_retries', 0) != 0:
                raise ValueError('Budget mode requires zero SDK retries.')
            if self.budget:
                # Use the exact strict schema produced by responses.parse, not
                # a character/image estimate. Count does not generate a reply.
                from openai.lib._parsing._responses import type_to_text_format_param
                counted = self._openai.responses.input_tokens.count(
                    model=model, instructions=wire_instructions, input=wire_input, reasoning=reasoning,
                    text={'format':type_to_text_format_param(text_format)}, truncation='disabled')
                ticket = self.budget.reserve(self.budget_accounts, model, max_output_tokens,
                                             input_tokens=counted.input_tokens, cache_write=cache_static)
            guarded = {'extra_body': {'prompt_cache_options': {'mode':'explicit','ttl':'30m'}}}
            if self.budget:
                guarded.update(service_tier='default', truncation='disabled')
            if cache_static:
                guarded['prompt_cache_key'] = hashlib.sha256((model + instructions +
                    json.dumps(reasoning,sort_keys=True) + json.dumps(text_format.model_json_schema(),sort_keys=True)).encode()).hexdigest()
            # Only fixed developer instructions have a breakpoint. The ledger
            # reserves cold writes before SDK dispatch; any exception keeps the
            # reservation as uncertain cost. No hidden retry or fallback.
            self._budget_receipt.dispatched = True
            if on_text_delta is None:
                response = self._openai.responses.parse(**request, **guarded)
            else:
                with self._openai.responses.stream(**request, **guarded) as stream:
                    for event in stream:
                        if event.type == 'response.output_text.delta':
                            on_text_delta(event.delta)
                    response = stream.get_final_response()
            if self.budget:
                settled = self.budget.settle(ticket, response)
                self._budget_receipt.last = (response, settled)
            return response
        messages = anthropic_messages(input)
        effort = reasoning.get('effort', 'high')
        if effort not in ('low', 'medium', 'high', 'xhigh', 'max'):
            raise ValueError('Unsupported Anthropic effort level.')
        if self._anthropic is None:
            self._anthropic = shared_sdk('anthropic', model)
        system = ([{'type':'text','text':instructions,'cache_control':{'type':'ephemeral','ttl':'5m'}}]
                  if cache_static else instructions)
        guarded = {}
        if self.budget:
            if getattr(self._anthropic, 'max_retries', 0) != 0:
                raise ValueError('Budget mode requires zero SDK retries.')
            # Native counting supports base64 images but not remote image URLs.
            # Reject unsupported evidence before dispatch, without a fallback.
            if any(block['type'] == 'image' and block['source']['type'] != 'base64'
                   for message in messages for block in message['content']):
                raise BudgetExceeded('Anthropic budget counting requires base64 image evidence.')
            # Both SDK helpers transform the same output_format into the same
            # output_config.format schema. Count errors never permit generation.
            counted = self._anthropic.messages.count_tokens(model=model, system=system,
                messages=messages, output_format=text_format, output_config={'effort': effort})
            ticket = self.budget.reserve(self.budget_accounts, model, max_output_tokens,
                                         input_tokens=counted.input_tokens, cache_write=cache_static)
            # Omitting speed uses standard mode. Explicit global routing avoids
            # inheriting a workspace US-only pricing default. Only the fixed
            # system block has cache_control; dynamic evidence is not cached.
            guarded = {'service_tier': 'standard_only', 'extra_body': {'inference_geo': 'global'}}
        request = dict(model=model, system=system, messages=messages, output_format=text_format,
                       output_config={'effort':effort}, max_tokens=max_output_tokens, **guarded)
        self._budget_receipt.dispatched = True
        if on_text_delta is None:
            native = self._anthropic.messages.parse(**request)
        else:
            with self._anthropic.messages.stream(**request) as stream:
                for event in stream:
                    if event.type == 'content_block_delta' and event.delta.type == 'text_delta':
                        on_text_delta(event.delta.text)
                native = stream.get_final_message()
        response = ClaudeResponse(native)
        if self.budget:
            settled = self.budget.settle(ticket, response)
            self._budget_receipt.last = (response, settled)
        return response


def create_client(*, budget_accounts=None):
    return ModelClient(budget_accounts=budget_accounts)
