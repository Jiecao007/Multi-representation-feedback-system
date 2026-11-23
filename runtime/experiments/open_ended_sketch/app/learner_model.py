"""The learner model shared with Tutor, owned by submission Evaluation.

Initial core knowledge and Highlight are a fixed baseline. Submitted revisions
replace only the ranked issue list. Chat, geometry, versions and process state
belong to the session. Every operation returns a copy for transactional commits.
"""
from copy import deepcopy

from agent_types import EvaluationResult


SCHEMA_VERSION = 'learner-model-v2'
EVALUATION_FIELDS = ('core_knowledge', 'highlight', 'issues_to_address')
# Import compatibility only: Tutor observations are no longer a memory channel.
MAX_OBSERVATIONS = 0
PROJECTED_OBSERVATIONS = 0


def _mapping(value):
    if hasattr(value, 'model_dump'):
        value = value.model_dump(mode='json')
    if not isinstance(value, dict):
        raise ValueError('Learning memory must be a structured object.')
    return deepcopy(value)


def _drawing_version(value):
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError('Use a positive submitted drawing version.')
    return value


def _formal_result(value):
    """Validate all three required fields; reject unrelated agent outputs."""
    return EvaluationResult.model_validate(_mapping(value)).model_dump(mode='json')


def create_learner_model(task='', criteria=None, source_id='', drawing_version=1):
    """Create an unevaluated model; legacy arguments stay outside its contents."""
    if not isinstance(task, str) or (criteria is not None and not isinstance(criteria, list)) or not isinstance(source_id, str):
        raise ValueError('Provide task text, configured criteria, and a source ID.')
    _drawing_version(drawing_version)
    return {'core_knowledge': [], 'highlight': None, 'issues_to_address': []}


def record_evaluation(memory, evaluation, drawing_version=None, *, initial=None):
    """Save all fields initially; on every revision save only current issues.

    The caller owns submission versions and must pass initial explicitly when a
    valid initial result could contain three empty fields. Omitted initial
    supports old callers by detecting a wholly empty model. A version argument
    is validated for compatibility; ordering is enforced by the session.
    """
    if drawing_version is not None:
        _drawing_version(drawing_version)
    if initial is not None and not isinstance(initial, bool):
        raise ValueError('The initial-evaluation flag must be boolean.')
    result = project_learner_model(memory)
    incoming = _formal_result(evaluation)
    if initial is None:
        initial = result == create_learner_model()
    if initial:
        return incoming
    result['issues_to_address'] = incoming['issues_to_address']
    return result


def record_representation(memory, scene, source_id, drawing_version):
    """Compatibility no-op: authoritative geometry belongs to the session."""
    _drawing_version(drawing_version)
    return project_learner_model(memory)


def record_observations(memory, updates, learner_sources, drawing_version):
    """Compatibility no-op: Tutor cannot write any learner-model field."""
    _drawing_version(drawing_version)
    return project_learner_model(memory), []


def _text(value):
    return value.strip() if isinstance(value, str) else ''


def _legacy_core(value):
    """Import only explicitly stored knowledge, never infer it from task goals."""
    if isinstance(value, dict):
        rows = value.get('components')
        value = [row.get('idea') for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
    if not isinstance(value, list):
        return []
    return list(dict.fromkeys(_text(item) for item in value if _text(item)))


def _legacy_highlight(value):
    if not isinstance(value, dict):
        return None
    understanding = _text(value.get('understanding') or value.get('feature') or value.get('description') or value.get('claim'))
    evidence = _text(value.get('evidence'))
    return {'understanding': understanding, 'evidence': evidence} if understanding and evidence else None


def _formal_snapshot(value):
    """Unwrap the old evaluation container without importing routing metadata."""
    if not isinstance(value, dict):
        return {}
    result = value.get('result')
    return result if isinstance(result, dict) else value


def _snapshot_highlight(formal):
    for value in (formal.get('highlight'), formal.get('highlight_plan')):
        highlight = _legacy_highlight(value)
        if highlight is not None:
            return highlight
    rows = formal.get('strengths')
    for value in rows if isinstance(rows, list) else []:
        highlight = _legacy_highlight(value)
        if highlight is not None:
            return highlight
    return None


def _legacy_issues(formal):
    rows = formal.get('issues_to_address', formal.get('missing_parts', formal.get('areas_for_improvement', [])))
    if not isinstance(rows, list):
        return []
    issues = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        issue = _text(row.get('issue') or row.get('description') or row.get('claim'))
        evidence = _text(row.get('evidence'))
        if not issue:
            continue
        item = {'issue': issue, 'evidence': evidence}
        if item not in issues:
            issues.append(item)
        if len(issues) == 3:
            break
    return issues


def migrate_learner_model(state):
    """Read old sessions without changing their stored historical artifacts.

    Explicit initial snapshots take precedence for the baseline. A v1 session
    that retained only its latest assessment cannot recover an earlier one: use
    its saved evidenced Highlight, and leave absent core knowledge empty. Old
    ability ratings, observation claims, IDs and geometry are not carried over.
    """
    state = _mapping(state)
    present = state.get('learner_model')
    if isinstance(present, dict) and 'sub_kcs' in present:
        return {'sub_kcs': deepcopy(present['sub_kcs'])}
    if isinstance(present, dict) and all(key in present for key in EVALUATION_FIELDS):
        return _formal_result({key: present[key] for key in EVALUATION_FIELDS})
    present = present if isinstance(present, dict) else {}
    latest = _formal_snapshot(present.get('evaluation') or state.get('assessment'))
    baseline = _formal_snapshot(present.get('initial_evaluation') or state.get('initial_evaluation')
                                or state.get('baseline_evaluation')) or latest
    core = _legacy_core(present.get('core_knowledge') or baseline.get('core_knowledge'))
    highlight = _legacy_highlight(present.get('highlight')) or _snapshot_highlight(baseline)
    return _formal_result({'core_knowledge': core, 'highlight': highlight,
                           'issues_to_address': _legacy_issues(latest)})


def project_learner_model(memory):
    """Give Tutor the current assessment, with no mutable aliases."""
    value = _mapping(memory)
    if 'sub_kcs' in value:
        return {'sub_kcs': value['sub_kcs']}
    if not all(key in value for key in EVALUATION_FIELDS):
        return migrate_learner_model({'learner_model': value})
    return _formal_result({key: value[key] for key in EVALUATION_FIELDS})
