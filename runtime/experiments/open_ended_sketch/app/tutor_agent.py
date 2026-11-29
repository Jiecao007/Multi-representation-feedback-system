"""One Tutor call: text/visual feedback and transient routing metadata."""
from pathlib import Path

from agent_types import TutorRuntimeTurn
from model_config import role_effort
from prompt_templates import compile_prompt, input_context
from tutor_context import project_tutor_input

PROMPT = Path(__file__).resolve().parents[1] / 'prompts/feedback_tutor.md'


def process_tutor_type(context):
    """Use one stable data schema; teaching-phase advice stays in the prompt.

    A supported move or stage must not become a schema error because of a
    transient workflow label. The application owns issue identity and tool state.
    """
    return TutorRuntimeTurn


class TutorAgent:
    def __init__(self, calls, model, effort=None, *, conceptual_effort=None):
        self.calls, self.model, self.effort = calls, model, effort or role_effort('tutor')
        self.conceptual_effort = conceptual_effort

    def respond(self, context, question_image=None):
        context = input_context(context, ('learner_model', 'chat_history', 'task', 'student_response'))
        scope = project_tutor_input(context)
        images = []
        if question_image and scope != 'conceptual':
            images.append(('TASK FIGURE: task.question_image; task givens and scaffold, '
                           'not evidence of student understanding.', question_image))
            # Task-image bytes occur only in the multimodal attachment.
            context['task']['question_image'] = {'attachment': 'TASK FIGURE'}
        instructions = compile_prompt(PROMPT.read_text(), context)
        effort = self.effort
        if (scope == 'conceptual' and self.model == 'gpt-6-luna' and effort == 'low'
                and self.conceptual_effort == 'none'):
            effort = 'none'
        result = self.calls.call('tutor', instructions, context, process_tutor_type(context),
                                 self.model, effort, max_output_tokens=2200, images=images)
        return result.to_tutor_turn()
