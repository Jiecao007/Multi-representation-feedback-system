"""Current-response evaluation, called on initial and submitted revisions only."""
from pathlib import Path
from agent_types import AnnotatedEvaluationResult, EvaluationResult
from prompt_templates import compile_prompt, input_context

PROMPT = Path(__file__).resolve().parents[1] / 'prompts/feedback_evaluator.md'
UNANNOTATED_PROMPT = PROMPT.with_name('feedback_evaluator_unannotated.md')
EVALUATION_EFFORT = 'high'


class AnnotatedEvaluationError(ValueError):
    pass


def evaluation_contract(context):
    if 'sub_kcs' in context:
        return PROMPT, AnnotatedEvaluationResult
    return UNANNOTATED_PROMPT, EvaluationResult


def validate_annotated_evaluation(result, rubric):
    if [group.id for group in result.sub_kcs] != [group['id'] for group in rubric]:
        raise AnnotatedEvaluationError('Evaluation results must match all submitted sub-KC IDs in order.')
    for result_group, input_group in zip(result.sub_kcs, rubric):
        if result_group.content != input_group['content']:
            raise AnnotatedEvaluationError(f'Evaluation must copy the content for {result_group.id}.')
        actual_items = [(item.id, item.content) for item in result_group.checklist]
        expected_items = [(item['id'], item['content']) for item in input_group['checklist']]
        if actual_items != expected_items:
            raise AnnotatedEvaluationError(f'Evaluation results must match the checklist for {result_group.id}.')
        if any(not item.evidence.strip() for item in result_group.checklist):
            raise AnnotatedEvaluationError(f'Evaluation must cite evidence for each item in {result_group.id}.')
        demonstrated = all(item.status == 'demonstrated' for item in result_group.checklist)
        if (result_group.status == 'demonstrated') != demonstrated:
            raise AnnotatedEvaluationError(f'Evaluation status disagrees with the checklist for {result_group.id}.')
    return result


class EvaluationAgent:
    def __init__(self, calls, model):
        self.calls, self.model = calls, model

    def evaluate(self, context, student_image=None, question_image=None):
        template, contract = evaluation_contract(context)
        required = ('learning_task', 'student_response')
        optional = ('question_image',)
        if contract is AnnotatedEvaluationResult:
            required += ('sub_kcs',)
        else:
            optional += ('learning_requirements',)
        context = input_context(context, required, optional)
        images = []
        if student_image:
            images.append(('CURRENT STUDENT RESPONSE FIGURE: student marks supporting '
                           'student_response, not a task figure or reference solution.', student_image))
        if question_image:
            images.append(('TASK FIGURE: question_image; task givens and scaffold, '
                           'not evidence of student understanding.', question_image))
            # Image bytes occur only in the labeled multimodal attachment.
            context['question_image'] = {'attachment': 'TASK FIGURE'}
        instructions = compile_prompt(template.read_text(), context)
        result = self.calls.call('evaluation', instructions, context, contract,
                                 self.model, effort=EVALUATION_EFFORT,
                                 max_output_tokens=6000, images=images)
        if contract is AnnotatedEvaluationResult:
            return validate_annotated_evaluation(result, context['sub_kcs'])
        return result

