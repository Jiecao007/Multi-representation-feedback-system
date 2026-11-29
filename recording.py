"""Record every actual Agent invocation, including non-UI fields and failures."""
import json
import os
from pathlib import Path
import time
import uuid


def safe_error(exc):
    # Keep provider error bodies for research, without credentials.
    def scrub(value):
        if isinstance(value, dict):
            return {k: ('[redacted]' if any(word in k.lower() for word in ('api_key','authorization','secret','password')) else scrub(v)) for k,v in value.items()}
        if isinstance(value, list):
            return [scrub(v) for v in value]
        if isinstance(value, str):
            for key in ('OPENAI_API_KEY','ANTHROPIC_API_KEY','Anthropic_API_KEY','SUPABASE_SERVICE_ROLE_KEY','DATABASE_URL','COOKIE_SECRET','DEMO_ACCESS_CODE'):
                secret = os.getenv(key)
                if secret:
                    value = value.replace(secret, '[redacted]')
        return value
    return scrub({'type': type(exc).__name__, 'status_code': getattr(exc, 'status_code', None),
                  'message': str(exc)[:6000], 'body': getattr(exc, 'body', None)})


def journal(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix('.tmp')
    with temp.open('w') as handle:
        json.dump(value, handle, ensure_ascii=False)
        handle.flush()
        os.fsync(handle.fileno())
    temp.replace(path)


class RecordingClient:
    supports_fixed_cache = True

    def __init__(self, delegate, store, sid, rid):
        self.delegate, self.store, self.sid, self.rid = delegate, store, sid, rid
        self.responses = self
        self.tutor_metrics = None

    def __getattr__(self, name):
        return getattr(self.delegate, name)

    def parse(self, **kwargs):
        schema = kwargs['text_format']
        role = {'TaskGoal':'task_goal', 'EvaluationResult':'evaluation', 'AnnotatedEvaluationResult':'evaluation', 'TutorRuntimeTurn':'tutor',
                'CompactSketch':'transformation', 'Sketch':'transformation'}.get(schema.__name__, schema.__name__)
        packed = {key: value for key,value in kwargs.items() if key not in {'text_format','on_text_delta'}}
        packed['text_format'] = schema.model_json_schema()
        record = dict(id=str(uuid.uuid4()), session_id=self.sid, request_id=self.rid, role=role,
                      provider='anthropic' if kwargs['model'].startswith('claude-') else 'openai',
                      model=kwargs['model'], status='started', input=packed)
        path = self.store.directory / 'call_journal' / (record['id'] + '.json')
        journal(path, record)
        self.store.call(record)  # Refuse a paid call if its input cannot be recorded.
        started = time.perf_counter()
        try:
            response = self.delegate.responses.parse(**kwargs)
        except Exception as exc:
            record.update(status='failed', error=safe_error(exc), elapsed_seconds=time.perf_counter()-started)
            journal(path, record)
            self.store.call(record)
            path.unlink(missing_ok=True)
            raise
        elapsed_seconds = time.perf_counter() - started
        # Save before downstream validation/canonicalization and before UI delivery.
        raw = response.model_dump(mode='json', warnings=False)
        parsed = getattr(response, 'output_parsed', None)
        record.update(status='completed' if response.status == 'completed' else 'incomplete', response=raw,
                      parsed_output=parsed.model_dump(mode='json') if parsed is not None else None,
                      usage=raw.get('usage'), elapsed_seconds=elapsed_seconds)
        journal(path, record)
        self.store.call(record)
        path.unlink(missing_ok=True)
        if role == 'tutor':
            usage = record['usage'] or {}
            output_details = usage.get('output_tokens_details') or {}
            self.tutor_metrics = dict(model=record['model'], effort=kwargs['reasoning'].get('effort'),
                                      provider_ms=int(elapsed_seconds * 1000),
                                      output_tokens=usage.get('output_tokens'),
                                      reasoning_tokens=output_details.get('reasoning_tokens'))
        return response


def recover_journal(store):
    for path in sorted((store.directory / 'call_journal').glob('*.json')):
        store.call(json.loads(path.read_text()))
        path.unlink()
    # A started invocation at a previous process exit has an uncertain outcome.
    # Do not replay it or infer that it was free.
    store.interrupt_old_requests()
