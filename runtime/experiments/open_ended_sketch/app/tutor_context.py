"""Compact Tutor input: current evidence, sparse memory, and recent dialogue."""
from copy import deepcopy
import re

from learner_model import EVALUATION_FIELDS, project_learner_model
from feedback_process import process_contract, active_issue
from move_selection import REVISION_REQUEST
from runtime_context import program_event


OBJECT_FIELDS = ('id', 'label', 'verbatim_text', 'kind', 'bbox', 'members', 'origin', 'evidence', 'ambiguity')
RELATION_FIELDS = ('id', 'source', 'target', 'direction', 'points', 'verbatim_text', 'origin', 'evidence', 'ambiguity')
CONCEPT_OBJECT_FIELDS = ('id', 'label', 'verbatim_text', 'kind', 'members', 'origin', 'rendered_text', 'fill_colors', 'ambiguity')
CONCEPT_RELATION_FIELDS = ('id', 'source', 'target', 'direction', 'verbatim_text', 'origin', 'ambiguity')
DRAWING_REFERENCE = re.compile(
    r'\b(?:draw(?:s|n|ing)?|drew|diagram|figure|picture|sketch|canvas|arrow(?:head)?|ray|dot|'
    r'tick(?:\s+mark)?|shad(?:e|ed|ing)|highlight|wire|line segment|left|right|clockwise|'
    r'edit|resize|drag|click|connect by name|review changes)\b|'
    r'\b(?:my|your|this|that|these|those)\s+(?:line|part|point|shape|object|connection|work)\b|'
    # "What does an endpoint mean?" is conceptual. Position, selection and
    # explicit references to the learner's mark use the full diagram instead.
    r'\b(?:my|your|this|that|these|those)\s+(?:(?:open|closed|filled)\s+)?endpoints?\b|'
    r'\b(?:where|which|move|place|put|select|locate)\s+[^.!?]{0,45}\bendpoints?\b|'
    r'\bendpoints?\s+(?:(?:is|are|lies?|sits?)\s+)?(?:at|on|above|below|near|between)\b|'
    r'\b(?:top|bottom|upper|lower|middle|outer|inner)\s+(?:branch|path|line|column|row|part|point)\b|'
    r'画布|图上|这张图|我的图|你画|我画|箭头|射线|端点|刻度|阴影|高亮|往左|往右|拖动|点击|导线',
    re.IGNORECASE,
)
# Circuit and geometry labels can refer to a specific submitted part even when
# the learner does not say "drawing" or "diagram".
PART_LABEL_REFERENCE = re.compile(r'(?<!\w)[A-Za-z]{1,2}(?:[₀-₉]+|_?\d{1,2})(?!\w)')
QUESTION = re.compile(r'[^.!?。！？]*[?？]')
EDITOR_REFERENCE = re.compile(
    r'\b(?:button|menu|toolbar|click|drag|resize|undo|reset|tools?|connect by name|review changes|'
    r'begin a revision|exit revision|save connection)\b|按钮|工具栏|点击|拖动|撤销|提交修改',
    re.IGNORECASE,
)


def _text(value):
    # The dialogue window controls context size. Never cut a retained turn
    # mid-sentence: its final clause can contain the student's actual answer.
    return value if isinstance(value, str) else ''


def _object(item):
    """Compact geometry plus any visible text absent from verbatim_text.

    Mirror app.js glyph(): pure-text objects render verbatim_text when set;
    mixed symbols render their individual text strokes. Keep discrepant text
    without repeating the full shape strokes or treating an ARIA label as ink.
    """
    result = {key: deepcopy(item[key]) for key in OBJECT_FIELDS if key in item}
    glyph = [stroke for stroke in item.get('glyph', []) if isinstance(stroke, dict)]
    if glyph and not item.get('members'):
        colors = [stroke.get('color') or '#43404a' for stroke in glyph if stroke.get('filled')]
        if colors:
            result['fill_colors'] = list(dict.fromkeys(colors))
        verbatim = _text(item.get('verbatim_text'))
        rendered = (verbatim.split('\n') if verbatim and all(stroke.get('kind') == 'text' for stroke in glyph)
                    else [stroke.get('text', '') for stroke in glyph if stroke.get('kind') == 'text'])
        if rendered and rendered != verbatim.split('\n'):
            result['rendered_text'] = rendered
    return result


def _counter(value):
    return max(0, value) if isinstance(value, int) and not isinstance(value, bool) else 0


def editor_context(state):
    """Supported controls are separate from their current edit permission."""
    scene = state['committed']['scene']
    return {
        'canvas_mode': 'objects_and_connections',
        'current_edit_enabled': bool(state.get('edit_enabled')),
        'capabilities': {
            'freehand_drawing': False, 'object_connections': True,
            'text_annotations': True, 'library_objects': True,
            'connection_endpoint_drag': True, 'curved_connections': True,
            'region_shading': True,
        },
        'authorization': 'A visible manual-action instruction enables student canvas controls only. Chat never changes the diagram; the student must perform the action and select Review changes.',
        'endpoint_behavior': 'Connect draws a straight arrow between two points the learner places on the canvas. Points on objects can attach at their drawn positions; the learner can also draw in empty space. The editor does not infer a calibrated scale.',
        'tools': [
            {'action': 'connect', 'label': '↗ Connect',
             'available': True, 'requires_edit_permission': True,
             'instructions': 'Select Connect, then drag from tail to tip or click each point. For the object-label form, select Connect by name; set From, To, Shape, Direction and optional Meaning, then Save connection.',
             'endpoint_source': 'canvas_points',
             'named_form_available': len(scene['objects']) >= 2,
             'fields': ['From', 'To', 'Meaning', 'Shape', 'Direction'],
             'shapes': ['Straight', 'Curved', 'Bent'],
             'directions': ['From → To', 'From ← To', 'Both directions', 'Line without an arrow'],
             'save_label': 'Save connection'},
            {'action': 'add_text', 'label': '+ Text', 'available': True,
             'requires_edit_permission': True,
             'instructions': 'Enter the text, select Save changes, then move the new label to its intended position.'},
            {'action': 'add_object', 'label': '+ Object', 'available': True,
             'requires_edit_permission': True,
             'instructions': 'Choose a topic and one existing library item. Arrows are connections created with Connect.'},
            {'action': 'edit_connection', 'label': 'Edit connection',
             'available': bool(scene['relations']), 'requires_edit_permission': True,
             'instructions': 'Select an existing connection, then Edit connection. Change its fields and Save connection. Drag endpoints or a middle handle to reshape it.'},
            {'action': 'shade_region', 'label': 'Shade', 'available': True,
             'requires_edit_permission': True,
             'instructions': 'Select Shade, choose a color if needed, then click inside a region enclosed by drawing lines.'},
            {'action': 'clear_shading', 'label': 'Clear shading', 'available': True,
             'requires_edit_permission': True,
             'instructions': 'Select Clear shading, then click the shaded area.'},
            {'action': 'submit_revision', 'label': 'Review changes', 'available': True,
             'requires_edit_permission': True,
             'instructions': 'Submit the current draft so its actual changes can be reviewed.'},
        ],
    }


def _dialogue_window(state, recovering):
    """Keep a coherent manual revision episode without adding model metadata.

    A six-turn window can lose the learner's chosen location while a multi-edit
    plan is still in progress. Use actual delivered plans/requests and existing
    delivery versions to retain that episode, through its submission. A later
    submitted review starts a fresh boundary; unrelated old episodes stay out.
    """
    history = state.get('turns') or state.get('recent_dialogue', [])
    if recovering:
        return history
    recent_start = max(0, len(history) - 6)
    review_start = max((index for index, turn in enumerate(history)
                        if isinstance(turn, dict) and turn.get('trigger') in {
                            'submission', 'revision', 'workspace-complete'}), default=0)
    target = (state.get('workflow') or {}).get('pending_revision_target') or {}
    delivery_versions = {row.get('delivery_version')
                         for field in ('instructions', 'learner_requests')
                         for row in target.get(field, []) if isinstance(row, dict)}
    anchors = []
    for index in range(review_start, len(history)):
        turn = history[index]
        if not isinstance(turn, dict):
            continue
        moves = turn.get('talk_moves') or [turn.get('talk_move')]
        student = turn.get('student', '')
        if ('propose_revision_plan' in moves
                or turn.get('edit_instruction') and 'provide_hints_guidance' in moves
                or isinstance(student, str) and REVISION_REQUEST.match(student)
                or turn.get('version') is not None and turn.get('version') in delivery_versions):
            anchors.append(index)
    # The preceding pair contains the original invitation when the anchor is
    # the learner's chosen plan or its first supplied manual instruction.
    episode_start = max(review_start, min(anchors) - 1) if anchors else recent_start
    return history[min(recent_start, episode_start):]


def _evaluation_snapshot(value):
    """Keep review evidence separate from the frozen learner-model baseline."""
    if not isinstance(value, dict) or not ('sub_kcs' in value or all(key in value for key in EVALUATION_FIELDS)):
        return None
    return project_learner_model(value)


def project_tutor_input(context):
    """Trim the model's private input copy according to the current dialogue evidence."""
    event = program_event(context)
    interaction = event.get('interaction', {})
    if (interaction.get('trigger') != 'message' or interaction.get('intent') != 'dialogue'
            or interaction.get('process_phase') not in {'core-learning', 'check', 'support', 'dialogue'}
            or interaction.get('stage') in {'revision-planning', 'complete'}
            or any(interaction.get(flag) for flag in (
                'edit_enabled', 'revision_requested', 'support_requested', 'help_requested',
                'evaluation_updated', 'diagram_changed', 'applied_check_available', 'exit_requested',
            ))
            or (interaction.get('consecutive_difficulties') or 0) >= 2):
        return 'full'
    history = context['chat_history']
    index = event.get('current_message_index')
    if not isinstance(index, int) or not 0 <= index < len(history) or history[index].get('role') != 'student':
        return 'full'
    message = history[index]['content']
    previous = next((row['content'] for row in reversed(history[:index]) if row.get('role') == 'tutor'), '')
    if EDITOR_REFERENCE.search(message) or EDITOR_REFERENCE.search(previous):
        return 'full'
    questions = QUESTION.findall(previous)
    previous_question = questions[-1] if questions else previous
    # An opening acknowledgment may name a drawing feature while its question is general.
    conceptual = (interaction.get('process_phase') == 'core-learning'
                  and interaction.get('core_question_scope') == 'general_concept'
                  and interaction.get('stage') in {'recognition', 'core-learning'}
                  and interaction.get('current_core_concept') and not event.get('selected_id')
                  and not DRAWING_REFERENCE.search(message)
                  and not DRAWING_REFERENCE.search(previous_question)
                  and not PART_LABEL_REFERENCE.search(message)
                  and not PART_LABEL_REFERENCE.search(previous_question))
    if not conceptual:
        editor = event.get('editor_context', {})
        if 'tools' in editor:
            editor['tools'] = [{key: tool[key] for key in ('action', 'label', 'available', 'requires_edit_permission')
                                if key in tool} for tool in editor['tools']]
            editor.pop('endpoint_behavior', None)
        return 'drawing'

    diagram = context['student_response']['diagram']
    for group, fields in (('objects', CONCEPT_OBJECT_FIELDS), ('relations', CONCEPT_RELATION_FIELDS)):
        diagram[group] = [{key: item[key] for key in fields if key in item and item[key]}
                          for item in diagram[group]]
    event['editor_context'] = {'current_edit_enabled': False}
    event['evidence_scope'] = 'conceptual'
    context['task']['question_image'] = None
    return 'conceptual'


def build_tutor_context(state, message, trigger, intent, evaluation_updated=False, diagram_changed=False, selected_id='', submission_review=None):
    """The Tutor's four inputs with application controls in a program event.

    The drawing, conversation, workflow and versions remain outside
    learner_model. The Tutor judges understanding without proof metadata.
    """
    if not isinstance(message, str) or len(message) > 4000:
        raise ValueError('Use a current message of at most 4,000 characters.')
    scene = state['committed']['scene']
    memory = project_learner_model(state['learner_model'])
    # Legacy projection may derive workflow metadata; do not mutate its caller.
    process_state = dict(state)
    process_state['workflow'] = deepcopy(state.get('workflow', {}))
    current_issue = active_issue(process_state)
    process = process_contract(process_state, message, trigger, intent, evaluation_updated and diagram_changed)
    if 'sub_kcs' in memory:
        process.pop('applied_check_available', None)
    # A migrated one-idea flag has no named coverage. Let the next Tutor call
    # recover demonstrated understanding from actual earlier dialogue once.
    recovering = not process.get('core_coverage_assessed')
    history = _dialogue_window(state, recovering)
    chat = []
    for turn in history:
        if not isinstance(turn, dict):
            continue
        moves = turn.get('talk_moves') or ([turn['talk_move']] if turn.get('talk_move') else [])
        student = _text(turn.get('student'))
        tutor = _text(turn.get('tutor', turn.get('content')))
        if student:
            chat.append({'role': 'student', 'content': student})
        if tutor:
            chat.append({'role': 'tutor', 'content': tutor,
                         'talk_moves': [move for move in moves if isinstance(move, str)][:2]})
    current_index = len(chat) if message else None
    if message:
        chat.append({'role': 'student', 'content': message})
    context = {
        'learner_model': memory,
        'chat_history': chat,
        'task': {'learning_task': state['task'],
                 'learning_requirements': None if 'sub_kcs' in state else deepcopy(state.get('learning_requirements')),
                 'question_image': {'attachment': 'TASK FIGURE'} if state.get('question_image') else None},
        'student_response': {
            'diagram': {
                'title': _text(scene.get('title')),
                'objects': [_object(item) for item in scene['objects']],
                'relations': [{key: deepcopy(item[key]) for key in RELATION_FIELDS if key in item} for item in scene['relations']]},
            'explanation': state['committed'].get('explanation') or None},
    }
    interaction = {
            'trigger': trigger, 'intent': intent, 'stage': state.get('stage', 'recognition'),
            **process, 'goals_configured': bool(state.get('goals_configured')),
            'evaluation_updated': bool(evaluation_updated), 'diagram_changed': bool(diagram_changed),
            'new_submission': bool(evaluation_updated),
            'hint_turns_remaining': _counter(state.get('hint_turns_remaining', 0)),
            'consecutive_difficulties': _counter(process_state.get('consecutive_difficulties', 0)),
            'guidance_count': _counter(state.get('guidance_count', state.get('hint_count', 0))),
            'edit_enabled': bool(state.get('edit_enabled')),
    }
    selected = selected_id if isinstance(selected_id, str) and any(
        item['id'] == selected_id for item in scene['objects'] + scene['relations']) else ''
    event = {'role': 'program', 'event': 'feedback_state', 'interaction': interaction,
             'current_issue': None if process['core_question_scope'] == 'general_concept' else deepcopy(current_issue),
             'current_message_index': current_index,
             'editor_context': editor_context(state), 'selected_id': selected,
             'drawing_version': state['drawing_version'], 'submission_version': state.get('submission_version', 1)}
    if trigger in {'revision', 'workspace-complete'}:
        review = submission_review if isinstance(submission_review, dict) else {}
        event['submission_review'] = {'previous_evaluation': _evaluation_snapshot(review.get('previous_evaluation'))}
        if 'sub_kcs' not in memory:
            event['submission_review']['current_evaluation'] = _evaluation_snapshot(
                review.get('current_evaluation', state.get('last_evaluation')))
    chat.append(event)
    return context
