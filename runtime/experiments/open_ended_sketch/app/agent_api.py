"""One typed API call per requested agent; no hidden retries or rewrite calls."""
import json
from pathlib import Path
import time
from pydantic import ValidationError
from model_config import provider_for_model
from tutor_stream import TutorTextPreview


class AgentError(ValueError):
    pass


class AgentCalls:
    def __init__(self, client, directory, on_tutor_text=None):
        self.client = client
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.records = []
        self.on_tutor_text = on_tutor_text

    def save(self, name, value):
        (self.directory / name).write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')

    def call(self, role, prompt, context, contract, model, effort='low', max_output_tokens=2000, images=()):
        packed = json.dumps(context, ensure_ascii=False, separators=(',', ':'))
        content = [{'type':'input_text', 'text':packed}]
        for label, url in images:
            if url:
                content.extend([{'type':'input_text','text':label},
                                {'type':'input_image','image_url':url,'detail':'original'}])
        (self.directory / (role + '.prompt.md')).write_text(prompt, encoding='utf-8')
        self.save(role + '.input.json', context)
        self.save(role + '.schema.json', contract.model_json_schema())
        record = dict(stage=role, model=model, provider=provider_for_model(model), input_chars=len(packed), effort=effort)
        self.records.append(record)
        started = time.perf_counter()
        preview = None
        try:
            options = {}
            if getattr(self.client, 'supports_fixed_cache', False) is True:
                options['cache_static'] = role == 'tutor'
                if role == 'tutor' and self.on_tutor_text is not None:
                    def emit(text):
                        record.setdefault('first_text_seconds', round(time.perf_counter() - started, 3))
                        self.on_tutor_text(text)
                    preview = TutorTextPreview(emit)
                    options['on_text_delta'] = preview.feed
            response = self.client.responses.parse(
                model=model, instructions=prompt, input=[{'role':'user','content':content}],
                reasoning={'effort':effort}, max_output_tokens=max_output_tokens,
                store=False, text_format=contract, **options)
            self.save(role + '.response.json', response.model_dump(mode='json', warnings=False))
            usage = getattr(response, 'usage', None)
            if usage:
                record.update({key:getattr(usage,key,None) for key in ('input_tokens','output_tokens')})
            if response.status != 'completed' or response.output_parsed is None:
                raise AgentError('The ' + role + ' response did not finish. Please retry.')
            result = response.output_parsed
            return result if isinstance(result, contract) else contract.model_validate(result.model_dump() if hasattr(result,'model_dump') else result)
        except ValidationError as exc:
            self.save('validation.json', dict(
                problem='The structured response does not match the current ' + role + ' contract.',
                errors=[{key: item[key] for key in ('loc', 'type', 'msg')}
                        for item in exc.errors(include_input=False, include_url=False)],
                automatic_rewrite=False))
            raise AgentError('The ' + role + ' response had an invalid data format. '
                             'Your previous feedback is unchanged; please retry.') from exc
        finally:
            if preview is not None:
                self.save(role + '.stream.json',dict(raw_output_text=preview.raw,
                    provisional_text=preview.last,authority='Preview only; public_reply.json records validated delivery.'))
            record['elapsed_seconds'] = round(time.perf_counter() - started, 3)

