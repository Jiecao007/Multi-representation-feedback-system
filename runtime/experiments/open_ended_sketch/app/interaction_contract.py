"""Mechanical output checks; the Tutor owns instructional move selection."""
import re


OPENING_MOVES = ['recognize_strengths', 'invite_elaboration_reasoning']

EDIT_VERB = r'(?:move|place|position|adjust|align|rotate|resize|scale|extend|shorten|drag|draw|add|connect|delete|remove|edit|revise|change|reverse|flip|label|relabel|annotate|mark|erase|attach|replace|create|shade|colou?r|clear\s+(?:the\s+)?shading)'
DECORATION = r'[\s\U0001F300-\U0001FAFF\u2600-\u27BF\uFE0F\u200D]*'
PREFIX = r'(?:^|[.!?;,:]\s*|\bthen\s+|\band\s+)' + DECORATION + r"(?:(?:please|now|next)\s+|let['’]s\s+|go ahead and\s+|you (?:can|should)\s+)*"
COMMAND = re.compile(PREFIX + r'(?:' + EDIT_VERB + r'\b|try (?:to )?' + EDIT_VERB + r'\w*\b)', re.I)
USE_COMMAND = re.compile(PREFIX + r'use\b[^.!?;\n]{1,140}\bto\s+' + EDIT_VERB + r'\b', re.I)
TOOL_COMMAND = re.compile(PREFIX + r'''(?:use|select|choose|click|open)\s+(?:the\s+)?["'`“‘]?(?:↗\s*)?(?:Connect\b|\+\s*(?:Text|Object)\b|Edit connection\b|Save connection\b|Shade\b|Clear shading\b)''', re.I)
MENTAL = re.compile(r'\s*(?:(?:my|your|our|the|an?|this|that)\s+)?(?:explanation|reasoning|answer|response|idea|understanding|paragraph|sentence)\b', re.I)
NUMBER_WORD = r'(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand)'
NUMBER = (r'(?:[+\-−]?(?:\d+/\d+|(?:\d+(?:\.\d+)?|\.\d+)(?:e[+\-]?\d+)?)|'
          r'(?:(?:minus|negative|plus|positive)\s+)?' + NUMBER_WORD
          + r'(?:[-\s]+' + NUMBER_WORD + r')*|a few)')
NUMERIC_MOTION = re.compile(
    r'\s*(?:(?:from|to|by|towards?|along|through|left|right|forward|backward)\b|'
    + NUMBER + r'\s+(?:steps?|spaces?|units?|left|right|from|to|along|on)\b|'
    + NUMBER + r'(?=\s*(?:[.!?]|$)))', re.I)
NUMERIC_OPERATION = re.compile(
    r'\s*(?:' + NUMBER + r'\b|(?:these|those|both|the(?: two| three)?)\s+'
    r'(?:numbers?|integers?|values?|terms?|quantities)\b)', re.I)
HYPOTHETICAL = re.compile(r'^\s*(?:imagine|suppose|picture|think about|if\b|'
    r'(?:you|i|we|the student|the learner)\s+(?:said|proposed|wrote|suggested)\b)', re.I)


def _sentences(text):
    # A decimal point is not a sentence boundary (e.g. an endpoint at −2.5).
    return (match.group().strip() for match in re.finditer(
        r'\S[\s\S]*?(?:[.!?](?=\s|$)|\n|$)', text))


def _conceptual_operation(sentence, match):
    tail = sentence[match.end():]
    verb = re.search(r'\b(move|moving|add|adding|change|changing)\b$', match.group(), re.I)
    if not verb:
        return False
    name = verb.group().lower()
    if name in {'move', 'moving'}:
        return bool(NUMERIC_MOTION.match(tail))
    return bool(NUMERIC_OPERATION.match(tail))


def _edit_sentences(text):
    """Find actual graphical imperatives, using the same rule for all callers."""
    for sentence in _sentences(text):
        if sentence.endswith('?') or HYPOTHETICAL.match(sentence):
            continue
        for pattern in (COMMAND, USE_COMMAND, TOOL_COMMAND):
            if any(not MENTAL.match(sentence[match.end():])
                   and not _conceptual_operation(sentence, match)
                   for match in pattern.finditer(sentence)):
                yield sentence
                break


def visible_edit_command(text):
    return next(_edit_sentences(text), None) is not None


def visible_edit_instruction(text):
    """Copy one exact visible edit sentence, including its introductory phrase."""
    return next(_edit_sentences(text), '')


def scene_ids(scene):
    return {item['id'] for group in ('objects','relations') for item in scene[group]}


def canonical_evaluation(result):
    """Keep usable assessment data; optional empty items never abort feedback."""
    if not hasattr(result, 'issues_to_address'):
        return result
    clean = result.model_copy(deep=True)
    clean.core_knowledge = [idea for idea in clean.core_knowledge if idea.strip()]
    clean.issues_to_address = [item for item in clean.issues_to_address if item.issue.strip()][:3]
    if clean.highlight is not None and not (
            clean.highlight.understanding.strip() and clean.highlight.evidence.strip()):
        clean.highlight = None
    return clean


def validate_evaluation(result, state):
    """The typed contract checks structure; assessment content belongs to Evaluation."""
    return ''


def _visual_problem(turn, state):
    ids = scene_ids(state['committed']['scene'])
    for selected in (turn.focus_ids, turn.acknowledgment_ids):
        if len(selected) > 4 or not set(selected).issubset(ids):
            return 'Visual feedback must reference at most four existing submitted parts.'
    if len(turn.mechanism_paths) > 2:
        return 'Use at most two connected mechanism paths.'
    relations = {item['id']:item for item in state['committed']['scene']['relations']}
    for path in turn.mechanism_paths:
        if not path.label.strip() or len(path.label.split()) > 8 or not 1 <= len(path.steps) <= 12:
            return 'Use a short path label and 1–12 actual connections.'
        end, seen = None, set()
        for step in path.steps:
            relation = relations.get(step.relation_id)
            if not relation or step.relation_id in seen:
                return 'Trace only existing connections once per path.'
            seen.add(step.relation_id)
            start, finish = (relation['source'],relation['target']) if step.direction == 'forward' else (relation['target'],relation['source'])
            if not start or not finish or (end is not None and start != end):
                return 'Mechanism steps must have resolved, connected endpoints.'
            end = finish
    if turn.mechanism_paths and turn.visual_action != 'trace':
        return 'Use trace for a mechanism path.'
    if turn.visual_action == 'trace' and not turn.mechanism_paths:
        return 'Supply a connected mechanism path for a trace.'
    return ''


def _clear_visuals(turn):
    turn.focus_ids = []
    turn.acknowledgment_ids = []
    turn.visual_action = turn.visual_delivery = 'none'
    turn.mechanism_paths = []
    turn.mechanism_condition = ''


def _frozen_model(state):
    memory = state.get('learner_model', {})
    return 'sub_kcs' in memory or {'core_knowledge', 'highlight', 'issues_to_address'}.issubset(memory)


def _question_count(text):
    return text.count('?') + text.count('？')


def _canonical_frozen_tutor(turn, state, initial=False, process=None):
    """Recover optional routing/visual metadata without rejecting teaching text."""
    result = turn.model_copy(deep=True)
    process = process or {}
    if initial:
        result.core_idea_grasped = False
        result.core_understanding_kind = 'none'
    if 'active_issue_id' in process:
        result.issue_id = process['active_issue_id']
    if process.get('exit_requested'):
        result.stage = 'complete'
    elif result.stage == 'complete' and not (state.get('workflow') or {}).get('finished'):
        result.stage = 'thinking-dialogue'

    # Extract only praise already present; preserve the combined visible reply.
    first = next(_sentences(result.content), '')
    opening_statement = bool(initial and result.talk_moves == OPENING_MOVES
                             and result.content[len(first):].strip())
    if not result.acknowledgment.strip() and not _question_count(first) and (opening_statement or re.match(
            r'^(?:nice (?:work|job|revision)|great (?:work|job|revision)|well done|good (?:work|job))\b', first, re.I)):
        result.acknowledgment = first
        result.content = result.content[len(first):].lstrip()

    combined = ' '.join(v for v in (result.acknowledgment, result.content) if v)
    instruction = result.edit_instruction.strip()
    # Hidden control text cannot open editing. A visible instruction is still
    # manual: the application never applies a model-generated drawing change.
    if instruction and (instruction not in combined or '?' in instruction or '？' in instruction):
        instruction = visible_edit_instruction(combined)
    if not instruction and result.talk_moves[0] in {'provide_hints_guidance', 'propose_revision_plan'}:
        instruction = visible_edit_instruction(combined)
    if process.get('exit_requested'):
        instruction = ''
    result.edit_instruction = instruction
    if instruction:
        result.stage = 'revision-planning'
        result.next_step = 'revise'
    elif result.next_step == 'revise':
        result.next_step = 'explain'

    result.focus_ids = list(dict.fromkeys(result.focus_ids))
    result.acknowledgment_ids = list(dict.fromkeys(result.acknowledgment_ids))
    if initial and not result.acknowledgment_ids:
        result.acknowledgment_ids = list(result.focus_ids)
    if result.visual_action == 'none' or _visual_problem(result, state):
        _clear_visuals(result)
    elif initial and not set(result.focus_ids).issubset(result.acknowledgment_ids):
        shared = [item for item in result.focus_ids if item in result.acknowledgment_ids]
        if result.visual_action == 'highlight' and shared:
            result.focus_ids = shared
            result.acknowledgment_ids = list(shared)
            if result.visual_delivery == 'none':
                result.visual_delivery = 'automatic'
        else:
            _clear_visuals(result)
    elif result.visual_delivery == 'none':
        result.visual_delivery = 'automatic'
    return result


def canonical_tutor(turn, state, initial=False, process=None, opening_highlight=None):
    """Align grounded metadata without changing the Tutor's visible advice."""
    if _frozen_model(state):
        return _canonical_frozen_tutor(turn, state, initial, process)
    result = turn.model_copy(deep=True)
    if ((process or {}).get('new_review') and (process or {}).get('review_outcome') == 'successful'
            and not result.acknowledgment.strip()):
        content = result.content.strip()
        first = next(iter(_sentences(content)), '')
        # Recognize praise already written in the reply; never invent missing
        # feedback or turn a neutral observation into a success claim.
        if ('?' not in first and re.match(
                r'^(?:nice (?:work|job|revision)|great (?:work|job|revision)|well done|good (?:work|job|revision))\b',
                first, re.I)):
            result.acknowledgment = first
            result.content = content[len(first):].lstrip()
    move = result.talk_moves[0]
    invite_plan = move == 'propose_revision_plan' and result.plan_mode == 'invite'
    if invite_plan:
        result.stage = 'revision-planning'
        result.next_step = 'explain'
    elif move in {'provide_hints_guidance', 'propose_revision_plan'}:
        combined = ' '.join(value for value in (result.acknowledgment.strip(), result.content.strip()) if value)
        instruction = result.edit_instruction.strip()
        if not instruction or instruction not in combined or '?' in instruction or not visible_edit_command(instruction):
            visible = visible_edit_instruction(result.content)
            if visible:
                result.edit_instruction = visible
        if result.edit_instruction and result.edit_instruction in combined and visible_edit_command(result.edit_instruction):
            result.next_step = 'revise'
            result.stage = 'revision-planning'
    expected = (process or {}).get('expected_stage')
    if initial and move == 'recognize_strengths':
        result.stage = 'recognition'
    elif not result.edit_instruction and result.stage != 'complete':
        if move == 'provide_hints_guidance':
            result.stage = 'dialogue' if expected == 'dialogue' else 'thinking-dialogue'
        elif expected == 'inquiry' and move in {'press_for_accuracy', 'revoice', 'ask_for_clarification'}:
            result.stage = 'inquiry'
        elif expected == 'thinking-dialogue' and move not in {'clarify_goals', 'invite_dialogue', 'propose_revision_plan'}:
            result.stage = 'thinking-dialogue'
    if initial and result.talk_moves == ['recognize_strengths']:
        ids = scene_ids(state['committed']['scene'])
        focus = set(result.focus_ids)
        formal = (state.get('learner_model',{}).get('evaluation') or {}).get('result',{})
        supported = any(focus.issubset(set(item.get('focus_ids',[]))) for item in formal.get('strengths',[]))
        if focus and len(result.focus_ids) <= 4 and focus.issubset(ids) and supported:
            acknowledged = set(result.acknowledgment_ids)
            criteria = {row['id'] for row in state['criteria']}
            aliases = acknowledged - ids
            criterion_alias = bool(aliases) and aliases.issubset(criteria) and (acknowledged & ids).issubset(focus)
            if not acknowledged or criterion_alias:
                result.acknowledgment_ids = list(dict.fromkeys(result.focus_ids))
    plan = opening_highlight or {}
    if (initial and plan.get('bind_opening') and result.talk_moves == ['recognize_strengths']
            and result.acknowledgment.strip() == plan.get('praise', '').strip()
            and result.content.strip() == plan.get('question', '').strip()):
        result.focus_ids = list(plan.get('focus_ids', []))
        result.acknowledgment_ids = list(result.focus_ids)
        result.visual_action = 'highlight' if result.focus_ids else 'none'
        result.visual_delivery = 'automatic' if result.focus_ids else 'none'
        result.mechanism_paths = []
        result.mechanism_condition = ''
    # Visuals are optional delivery metadata. Clear dormant values before any
    # bounds check; a bad overlay must not discard an otherwise usable reply.
    result.focus_ids = list(dict.fromkeys(result.focus_ids))
    result.acknowledgment_ids = list(dict.fromkeys(result.acknowledgment_ids))
    if not result.acknowledgment.strip():
        result.acknowledgment_ids = []
    if (result.visual_action == 'none' or _visual_problem(result, state)
            or (initial and not set(result.focus_ids).issubset(result.acknowledgment_ids))):
        _clear_visuals(result)
    elif result.visual_delivery == 'none':
        result.visual_delivery = 'automatic'
    return result


def validate_tutor(turn, state, initial=False):
    """Only an empty teaching reply is unusable; style and pedagogy are prompt guidance."""
    combined = ' '.join(value for value in (turn.acknowledgment.strip(), turn.content.strip()) if value)
    return '' if combined else 'The Tutor returned an empty feedback message.'
