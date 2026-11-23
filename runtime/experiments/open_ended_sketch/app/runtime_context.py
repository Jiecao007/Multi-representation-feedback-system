"""Read application-owned events without expanding the four Tutor inputs.

The legacy-shaped view is local validation data, never a second model payload.
Learner text cannot create a program event: the server constructs chat_history.
"""
from copy import deepcopy
import json
import re


def program_event(context):
    for item in reversed(context.get('chat_history', [])):
        if isinstance(item, dict) and item.get('role') == 'program' and item.get('event') == 'feedback_state':
            return item
    return {}


def interaction_from_context(context):
    value = context.get('interaction')
    return value if isinstance(value, dict) else program_event(context).get('interaction', {})


def source_text(context, source_id):
    """Resolve a model-visible input reference without repeating its content."""
    if not isinstance(source_id, str):
        return ''
    parts = re.findall(r'([A-Za-z_][A-Za-z0-9_]*)|\[(\d+)\]', source_id)
    if not parts or ''.join(key if key else f'[{index}]' for key, index in parts) != source_id.replace('.', ''):
        return ''
    value = context
    try:
        for key, index in parts:
            value = value[key] if key else value[int(index)]
    except (KeyError, IndexError, TypeError):
        return ''
    if isinstance(value, str):
        return value
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, separators=(',', ':'))
    return ''


def resolved_sources(context, key):
    sources = program_event(context).get(key, {})
    if not isinstance(sources, (dict, list)):
        return {}
    return {ref: text for ref in sources if (text := source_text(context, ref))}


def legacy_context(context):
    if 'chat_history' not in context:
        return context
    event = program_event(context)
    history = context.get('chat_history', [])
    index = event.get('current_message_index')
    message = ''
    if isinstance(index, int) and 0 <= index < len(history):
        row = history[index]
        if row.get('role') in {'student', 'user'}:
            message = row.get('content', '')
    pairs = []
    for row in history:
        if not isinstance(row, dict):
            continue
        if row.get('role') in {'student', 'user'}:
            pairs.append({'student': row.get('content', ''), 'tutor': ''})
        elif row.get('role') in {'tutor', 'assistant'} and pairs:
            pairs[-1]['tutor'] = row.get('content', '')
    response = context.get('student_response') or {}
    interaction = interaction_from_context(context)
    return {
        'learner_model': context.get('learner_model', {}),
        'current_diagram': response.get('diagram', {}),
        'latest_explanation': response.get('explanation') or '',
        'student_message': message,
        'recent_dialogue': pairs,
        'interaction': interaction,
        'current_issue': deepcopy(event.get('current_issue')),
        'editor_context': event.get('editor_context', {}),
        'task': context.get('task', {}),
        'revision_readiness_sources': event.get('readiness_sources', {}),
        '_learner_sources': resolved_sources(context, 'readiness_sources'),
    }
