"""One Tutor call: text/visual feedback and transient routing metadata."""
from pathlib import Path

from agent_types import TutorRuntimeTurn
from model_config import role_effort
from prompt_templates import compile_prompt, input_context

PROMPT = Path(__file__).resolve().parents[1] / 'prompts/feedback_tutor.md'
EXAMPLES = PROMPT.with_name('feedback_move_examples.md')


def process_tutor_type(context):
    """Use one stable data schema; teaching-phase advice stays in the prompt.

    A supported move or stage must not become a schema error because of a
    transient workflow label. The application owns issue identity and tool state.
    """
    return TutorRuntimeTurn


def select_examples(context):
    """Every move keeps its definition followed by one or two concise examples."""
    return EXAMPLES.read_text()


class TutorAgent:
    def __init__(self, calls, model, effort=None):
        self.calls, self.model, self.effort = calls, model, effort or role_effort('tutor')

    def respond(self, context, question_image=None):
        context = input_context(context, ('learner_model', 'chat_history', 'task', 'student_response'))
        images = []
        if question_image:
            images.append(('TASK FIGURE: task.question_image; task givens and scaffold, '
                           'not evidence of student understanding.', question_image))
            # Task-image bytes occur only in the multimodal attachment.
            context['task']['question_image'] = {'attachment': 'TASK FIGURE'}
        instructions = compile_prompt(PROMPT.read_text(), context) + '\n\n' + select_examples(context)
        result = self.calls.call('tutor', instructions, context, process_tutor_type(context),
                                 self.model, self.effort, max_output_tokens=2200, images=images)
        return result.to_tutor_turn()
