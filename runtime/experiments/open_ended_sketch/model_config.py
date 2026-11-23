"""Public model routing and local credential loading for the current system."""
import os
from pathlib import Path

from dotenv import load_dotenv

EXPERIMENT = Path(__file__).resolve().parent
ROOT = EXPERIMENT.parents[1]
SIMULATOR_OUTPUT_POLICY = {
    'max_output_tokens': 8000,
    'max_output_limit_retries': 1,
    'retry_requires_usage_receipt': True,
    'sdk_retries': 0,
}
for path in (EXPERIMENT / '.env', ROOT / '.env', ROOT / 'experiments/sketch_to_interactive/.env'):
    load_dotenv(path, override=False, interpolate=False)

# Historical quality presets remain an explicit opt-in via FEEDBACK_COST_MODE.
MODEL_PRESETS = {'anthropic': {
    'tutor': 'claude-haiku-5-5',
    'evaluation': 'claude-sonnet-5-5',
    'transformation': 'claude-opus-5-5',
    'initial_assessment': 'claude-sonnet-5-5',
    'knowledge_trace': 'claude-opus-5-5',
    'learner': 'claude-sonnet-5-5',
}, 'openai': {
    'tutor': 'gpt-6-luna',
    'evaluation': 'gpt-6.1-sol',
    'transformation': 'gpt-6-astra',
    'initial_assessment': 'gpt-6.1-sol',
    'knowledge_trace': 'gpt-6-astra',
    'learner': 'gpt-6-astra',
}}
API_PROVIDER = os.getenv('FEEDBACK_API_PROVIDER', 'openai')
if API_PROVIDER not in MODEL_PRESETS:
    raise ValueError('FEEDBACK_API_PROVIDER must be openai or anthropic.')
DEFAULT_MODELS = MODEL_PRESETS[API_PROVIDER]
COST_MODE = os.getenv('FEEDBACK_COST_MODE', 'budget')
if COST_MODE not in ('budget', 'quality'):
    raise ValueError('FEEDBACK_COST_MODE must be budget or quality.')
BUDGET_MODEL_PRESETS = {
    'openai': {role: 'gpt-6-luna' for role in MODEL_PRESETS['openai']},
    'anthropic': {role: 'claude-haiku-5-5' for role in MODEL_PRESETS['anthropic']},
}
for provider, assessment in (('openai', 'gpt-6.1-sol'), ('anthropic', 'claude-sonnet-5-5')):
    BUDGET_MODEL_PRESETS[provider].update(
        evaluation=assessment, initial_assessment=assessment, transformation=assessment)
BUDGET_MODEL_PRESETS['openai'].update(evaluation='gpt-6.2-sol', learner='gpt-6.2-sol')
# Compatibility for callers that explicitly imported the OpenAI budget mix.
BUDGET_MODELS = BUDGET_MODEL_PRESETS['openai']
MODEL_ENV = {
    'tutor': 'TUTOR_MODEL', 'evaluation': 'EVALUATION_MODEL',
    'transformation': 'TRANSFORMATION_MODEL',
    'initial_assessment': 'INITIAL_ASSESSMENT_MODEL',
    'knowledge_trace': 'KT_MODEL', 'learner': 'SIMULATED_STUDENT_MODEL',
}
ROLE_EFFORTS = {
    'tutor': 'medium', 'evaluation': 'high', 'transformation': 'high',
    'initial_assessment': 'high', 'knowledge_trace': 'high', 'learner': 'medium',
    'task_goal': 'low',
}
ROLE_EFFORT_ENV = {
    'tutor': 'TUTOR_EFFORT', 'evaluation': 'EVALUATION_EFFORT',
    'transformation': 'TRANSFORMATION_EFFORT',
    'initial_assessment': 'INITIAL_ASSESSMENT_EFFORT',
    'knowledge_trace': 'KT_EFFORT', 'learner': 'SIMULATED_STUDENT_EFFORT',
    'task_goal': 'TASK_GOAL_EFFORT',
}


def budget_models(provider):
    """Return an independent copy of the recommended provider-specific mix."""
    if provider not in BUDGET_MODEL_PRESETS:
        raise ValueError('Provider must be openai or anthropic.')
    return dict(BUDGET_MODEL_PRESETS[provider])


def default_role_efforts(provider):
    return {**ROLE_EFFORTS, 'tutor': 'low' if provider == 'openai' else ROLE_EFFORTS['tutor']}


def role_effort(role):
    return os.getenv(ROLE_EFFORT_ENV[role]) or default_role_efforts(API_PROVIDER)[role]


def role_model(role):
    defaults = BUDGET_MODEL_PRESETS[API_PROVIDER] if COST_MODE == 'budget' else DEFAULT_MODELS
    return os.getenv(MODEL_ENV[role]) or defaults[role]


def provider_for_model(model):
    return 'anthropic' if model.startswith('claude-') else 'openai'


def endpoint_for_model(model):
    return 'https://api.anthropic.com' if provider_for_model(model) == 'anthropic' else 'https://api.openai.com/v1'


def anthropic_key():
    # Accept the spelling already present in this project's local .env.
    return os.getenv('ANTHROPIC_API_KEY') or os.getenv('Anthropic_API_KEY')
