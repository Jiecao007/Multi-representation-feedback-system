"""Keep readable {{input}} contracts without interpolating learner data into instructions."""
from copy import deepcopy
import re


INPUT_BINDING = re.compile(r'^([a-z_]+) = \{\{\1\}\}$', re.M)


def input_context(context, required, optional=()):
    """Expose each declared input once; reject accidental legacy payload fields."""
    if not isinstance(context, dict):
        raise ValueError('Agent input must be a structured object.')
    expected = set(required) | set(optional)
    missing = set(required) - context.keys()
    extra = context.keys() - expected
    if missing or extra:
        raise ValueError('Agent input fields do not match its declared INPUT contract: '
                         f'missing={sorted(missing)}, extra={sorted(extra)}.')
    return {key: deepcopy(context.get(key)) for key in (*required, *optional)}


def compile_prompt(template, context):
    """Reference user JSON; leave explanatory OUTPUT placeholders untouched.

    No global .format/replace touches JSON braces or inserts untrusted student
    text into system instructions. The typed response schema supplies output types.
    """
    bindings = INPUT_BINDING.findall(template)
    if set(bindings) != set(context) or len(bindings) != len(set(bindings)):
        raise ValueError('Prompt INPUT bindings and agent input fields differ.')
    return INPUT_BINDING.sub(
        lambda match: f'{match.group(1)}: read the user JSON field "{match.group(1)}".',
        template,
    )
