"""One-time system analysis of task context, independent of student feedback."""
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import tempfile
import threading

from pydantic import field_validator

from agent_types import Strict
from prompt_templates import compile_prompt


PROMPT = Path(__file__).resolve().parents[1] / 'prompts/task_goal.md'
_LOCKS = {}
_LOCKS_GUARD = threading.Lock()


class TaskGoal(Strict):
    """The system's short task-only Goal; not a Tutor output or learner field."""
    goal: str

    @field_validator('goal')
    @classmethod
    def nonempty_goal(cls, value):
        value = value.strip()
        if not value:
            raise ValueError('The task Goal must contain text.')
        return value


TaskGoalResult = TaskGoal


def _requirements(value):
    if value is None:
        return None
    if isinstance(value, str):
        return value.strip() or None
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return [item.strip() for item in value if item.strip()] or None
    raise ValueError('Task learning requirements must be text, a text list, or null.')


def _request(task, learning_requirements, question_image):
    if not isinstance(task, str) or (question_image is not None and not isinstance(question_image, str)):
        raise ValueError('Provide task text and an optional task-image URL.')
    image = question_image or None
    context = {'learning_task': task.strip(),
               'question_image': {'attachment': 'TASK FIGURE'} if image else None,
               'learning_requirements': _requirements(learning_requirements)}
    return context, image


def _cache_key(context, image, prompt):
    # Model configuration does not change the user's task. A prompt/schema
    # revision can deliberately invalidate a previous task analysis.
    identity = {'context': context,
                'question_image_sha256': hashlib.sha256(image.encode('utf-8')).hexdigest() if image else None,
                'prompt': prompt, 'schema': TaskGoal.model_json_schema()}
    packed = json.dumps(identity, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(packed.encode('utf-8')).hexdigest()


def _cached_goal(path, key):
    try:
        payload = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(payload, dict) or set(payload) != {'key', 'goal'} or payload['key'] != key:
            return None
        return TaskGoal.model_validate({'goal': payload['goal']}).goal
    except (OSError, ValueError, TypeError):
        return None


@contextmanager
def _per_key_lock(directory, key):
    identity = (str(directory.resolve()), key)
    with _LOCKS_GUARD:
        lock = _LOCKS.setdefault(identity, threading.Lock())
    with lock:
        locks = directory / '.locks'
        locks.mkdir(parents=True, exist_ok=True)
        # Keep the lock inode: deleting it after unlocking can allow a new
        # process to bypass another process already waiting on the old inode.
        with (locks / (key + '.lock')).open('a+b') as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _write_goal(path, key, goal):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent,
                                         prefix='.' + key + '.', suffix='.tmp', delete=False) as handle:
            temporary = Path(handle.name)
            json.dump({'key': key, 'goal': goal}, handle, ensure_ascii=False, indent=2)
            handle.write('\n')
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def resolve_task_goal(calls, artifact_root, task, learning_requirements, question_image, model, *, configured_goal=None):
    """Return ``(goal, key, cache_hit)`` from task-only system analysis.

    A server-configured goal bypasses generation for a matching built-in task.
    Successful generated results persist independently of later Evaluation/Tutor delivery.
    There is one uncached call, no automatic retry, and no student input channel.
    Both thread and file locks serialize the same task across callers/processes.
    """
    context, image = _request(task, learning_requirements, question_image)
    prompt = PROMPT.read_text(encoding='utf-8')
    key = _cache_key(context, image, prompt)
    if configured_goal is not None:
        return TaskGoal(goal=configured_goal).goal, key, False
    directory = Path(artifact_root) / 'task_goals'
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (key + '.json')
    with _per_key_lock(directory, key):
        goal = _cached_goal(path, key)
        if goal is not None:
            return goal, key, True
        # A corrupt cache is not a successful result and cannot block a fresh
        # task analysis or survive as an apparently cached failed response.
        path.unlink(missing_ok=True)
        images = [('TASK FIGURE: question_image; task context only, not a student response.', image)] if image else []
        result = calls.call('task_goal', compile_prompt(prompt, context), context, TaskGoal,
                            model, 'low', max_output_tokens=500, images=images)
        # Validate even a local/custom caller's constructed typed object before
        # caching it; model_construct must not bypass the successful-result rule.
        value = result.model_dump(mode='json') if hasattr(result, 'model_dump') else result
        goal = TaskGoal.model_validate(value).goal
        _write_goal(path, key, goal)
        return goal, key, False
