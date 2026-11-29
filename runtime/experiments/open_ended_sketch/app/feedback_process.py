"""Python-owned execution of the feedback process; no model calls or prose edits."""
from copy import deepcopy
import re

from move_selection import MIXED_ANSWER, REVISION_REQUEST

VERSION = 'feedback-process-v10'
GUIDANCE_POLICY_VERSION = 'three-stall-guidance-v3'
MEANING = ['revoice', 'ask_for_clarification']
QUESTION_SUPPORT = [*MEANING, 'prompt_reflection', 'build_on_prior_knowledge',
                    'invite_elaboration_reasoning', 'press_for_accuracy']
# A focused check of the current Response can use any of these questioning
# moves. The teaching phase is determined by its purpose, not one move label.
RESPONSE_CHECK_QUESTION_MOVES = QUESTION_SUPPORT[:]
OPENING_MOVES = ['recognize_strengths', 'invite_elaboration_reasoning']
SUPPORT = [*QUESTION_SUPPORT, 'propose_revision_plan',
           'clarify_goals', 'invite_dialogue']
FINISH = re.compile(
    r"^\s*(?:please\s+)?(?:stop|quit|exit|finish|end(?: the session)?|"
    r"i(?:['’]m| am) (?:finished|done)|i(?: have)? finished|"
    r"i (?:want|need|would like) to (?:stop|quit|exit|finish|end)(?: now| here| the session)?|"
    r"let['’]s (?:stop|finish|end)(?: now| here)?|"
    r"(?:我想|我要|我需要|可以)?(?:结束|退出|停止)(?:了|学习|对话)?|我(?:已经)?完成了)"
    r"[.!?。！？，,\s]*$", re.I)
NO_QUESTIONS = re.compile(
    r"\s*(?:no(?:[,.]?\s*(?:thanks|thank you))?|no (?:more|further) questions|"
    r"i have no (?:more |further )?questions|i (?:don't have|do not have) (?:any )?(?:more |further )?questions|"
    r"that['’]s all|nothing else|没有(?:了|问题了)?|不用了|没有其他问题(?:了)?)"
    r"[.!?。！？，,\s]*", re.I)
HELP = re.compile(
    r"\bi (?:need|want|would like) (?:a |some |another )?(?:hint|help|guidance|an explanation)\b|"
    r"\bplease\s+(?:help(?: me)?|(?:directly )?tell me|explain|show me)\b|"
    r"\b(?:can|could|would) you (?:please )?(?:help|explain|show|tell|give me (?:a |an |another |some )?(?:hint|example|explanation|help))\b|"
    r"\b(?:can|could|may) i (?:please )?(?:have|get) (?:a |another )?hint\b|"
    r"^\s*(?:how|where) (?:do|can|should) i\b|"
    r"(?:^\s*|[.!?;,]\s*)(?:help(?: me)?|(?:directly )?tell me|explain|show me)\b|"
    r"\bdirectly tell me\b|"
    r"请(?:直接)?(?:告诉|解释|提示)|给我(?:一个)?提示|我需要(?:帮助|提示)", re.I)
FRUSTRATION = re.compile(
    r"\bi(?:['’]m| am| feel) (?:so |very |really )?frustrated\b|"
    r"\b(?:this|it)(?: is|['’]s) (?:so |very |really )?frustrating\b|"
    r"\bi (?:give up|am giving up)\b|\bi(?:['’]m| am) (?:so |really )?fed up\b|"
    r"\bi (?:can['’]t|cannot) take (?:this|it) anymore\b|"
    r"我(?:很|好|非常|感到)?(?:沮丧|挫败)|我(?:要|想)?放弃了|我受不了了|我快崩溃了", re.I)
QUOTED_TEXT = re.compile(r'"[^"\n]*"|“[^”\n]*”|「[^」\n]*」|『[^』\n]*』')
REPORTED_AFFECT = re.compile(
    r"\b(?:if|whether|suppose|imagine|says?|saying|said|tells?|told|thinks?|thought|"
    r"writes?|wrote|example|quote|not that)\b|(?:他说|她说|你说|据说|不是说|如果|假如|比如|例如)", re.I)
UNCERTAINTY = re.compile(
    r"\b(?:i\s+)?(?:still\s+)?(?:don[’';]?t|do not) (?:know|understand|remember)\b|"
    r"\bi(?:['’]m| am| feel) (?:still )?(?:not sure|unsure|stuck|confused)\b|"
    r"\b(?:not sure|unsure|no idea|maybe)\b|"
    r"\b(?:i |we )?(?:still )?(?:cannot|can[’']t|can not)\b|"
    r"\b(?:this|it)(?: is|['’]s) confusing\b|"
    r"我(?:还是|仍然)?(?:不知道|不会|不懂|不确定)|(?:还是|仍然)?不知道|不太确定|"
    r"我(?:很|好|有点)?困惑", re.I)
GOALS = re.compile(
    r'\b(?:goals?|requirements?|criteria|instructions?)\b|'
    r'\b(?:understand|explain|clarify) (?:the |this )?task\b|'
    r'\bwhat (?:am i|are we) (?:supposed|expected) to\b|目标|要求|任务的意思|要做什么', re.I)


def frustration_evidence(message):
    """Recognize a clear current affective statement, never a quoted example."""
    unquoted = QUOTED_TEXT.sub(lambda match: ' ' * len(match.group()), message)
    for match in FRUSTRATION.finditer(unquoted):
        prefix = re.split(r'[.!?;。！？；]', unquoted[:match.start()])[-1]
        if not REPORTED_AFFECT.search(prefix):
            return message[match.start():match.end()]
    return ''


def _formal(state):
    memory = state.get('learner_model', {})
    if 'sub_kcs' in memory or 'issues_to_address' in memory:
        return memory
    return (memory.get('evaluation') or {}).get('result', {})


def _pending(formal):
    if 'sub_kcs' in formal:
        unmet = [(group, item) for group in formal['sub_kcs'] for item in group['checklist']
                 if item['status'] == 'not_demonstrated']
        return [dict(id=f'issue:{index}', criterion=group['id'], description=item['content'],
                     evidence=item.get('evidence', ''), focus_ids=[], priority=index)
                for index, (group, item) in enumerate(unmet, 1)]
    if 'issues_to_address' in formal:
        # These IDs belong to the controller, never the evaluator or learner
        # model. The list position is the only pedagogical priority.
        return [dict(id=f'issue:{index}', criterion='', description=item['issue'],
                     evidence=item.get('evidence', ''), focus_ids=[], priority=index)
                for index, item in enumerate(formal.get('issues_to_address', []), 1)
                if isinstance(item, dict) and item.get('issue', '').strip()]
    parts = [deepcopy(item) for item in formal.get('missing_parts', []) if isinstance(item, dict)]
    if parts:
        return parts
    # An incomplete/uncertain criterion cannot silently become a completed task.
    for row in formal.get('criteria', []):
        if row.get('status') not in {'established', 'not-requested'} or row.get('level') == 'uncertain':
            criterion = row['criterion']
            return [dict(id='criterion:' + criterion, criterion=criterion,
                         description='Clarify the remaining requirement for this criterion.',
                         evidence=row.get('evidence', ''), focus_ids=[])]
    return []


def core_concepts_required(state):
    """Use Evaluation's canonical labels; no semantic inference or synonyms."""
    formal = _formal(state)
    if 'sub_kcs' in formal:
        return [f"{group['id']}: {group['content']}" for group in formal['sub_kcs']]
    labels = formal.get('core_knowledge', [])
    return list(dict.fromkeys(label.strip() for label in labels
                              if isinstance(label, str) and label.strip()))


def normalize_core_concepts(state, concepts):
    supplied = {label.strip().casefold() for label in concepts
                if isinstance(label, str)} if isinstance(concepts, list) else set()
    return [label for label in core_concepts_required(state) if label.casefold() in supplied]


def _sync_core_coverage(state, workflow):
    required = core_concepts_required(state)
    understood = normalize_core_concepts(state, workflow.get('core_concepts_understood', []))
    remaining = [label for label in required if label not in understood]
    complete = bool(workflow.get('core_coverage_assessed') and not remaining)
    formal = _formal(state)
    current = remaining[0] if remaining else ''
    if 'sub_kcs' in formal:
        first_unmet = next((group for group in formal['sub_kcs'] if group['status'] == 'not_demonstrated'), None)
        priority_label = f"{first_unmet['id']}: {first_unmet['content']}" if first_unmet else ''
        current = priority_label if priority_label in remaining else ''
    workflow.update(core_concepts_required=required, core_concepts_understood=understood,
                    core_concepts_remaining=remaining,
                    current_core_concept=current,
                    applied_work_ready=complete or ('sub_kcs' in formal and (not current or workflow.get('check_issued'))),
                    core_idea_grasped=complete,
                    core_understanding_kind='general_concept' if complete else 'none')
    return workflow


def guidance_focus(workflow):
    """Stable learning focus for the combined wrong/uncertain support streak."""
    if not (workflow.get('applied_work_ready', workflow.get('core_idea_grasped')) or workflow.get('core_learning_deferred')):
        return 'core:' + workflow.get('current_core_concept', '')
    issue = workflow.get('active_issue') or {}
    return 'issue:' + issue.get('id', '') if issue else 'dialogue'


def canonical_core_coverage(turn, state, initial=False):
    """Normalize optional routing labels without grading text or rejecting a turn."""
    workflow = ensure_process(state)
    if initial:
        turn.core_concepts_understood = []
        complete = False
    elif 'core_concepts_understood' in turn.model_fields_set:
        turn.core_concepts_understood = normalize_core_concepts(state, turn.core_concepts_understood)
        complete = not [label for label in core_concepts_required(state)
                        if label not in turn.core_concepts_understood]
    else:
        complete = bool(workflow.get('core_idea_grasped'))
    turn.core_idea_grasped = complete
    turn.core_understanding_kind = 'general_concept' if complete else 'none'
    return turn


def ensure_process(state):
    """Migrate saved runtime metadata without re-evaluating historical work."""
    if state.get('guidance_policy_version') != GUIDANCE_POLICY_VERSION:
        # Earlier policy counted only incorrect answers. Start a fresh combined
        # wrong/uncertain streak without changing the saved workflow or dialogue.
        state['guidance_counter_migration'] = dict(
            from_version=state.get('guidance_policy_version', 'legacy'),
            prior_count=state.get('consecutive_difficulties', 0),
            reason='Reset the old wrong-answer streak before counting explicit uncertainty as a support difficulty.')
        state['consecutive_difficulties'] = 0
        state['difficulty_focus'] = ''
        state['guidance_policy_version'] = GUIDANCE_POLICY_VERSION
    workflow = state.get('workflow')
    if isinstance(workflow, dict) and workflow.get('version') == VERSION:
        return _sync_core_coverage(state, workflow)
    previous_workflow = workflow if isinstance(workflow, dict) else {}
    pending = _pending(_formal(state))
    previous_active = previous_workflow.get('active_issue')
    active = (deepcopy(previous_active) if isinstance(previous_active, dict)
              and any(item['description'] == previous_active.get('description') for item in pending)
              else next((item for item in pending if item['id'] == state.get('current_issue_id')),
                        pending[0] if pending else None))
    stage = state.get('stage', 'recognition')
    # A saved single-idea flag cannot identify which named concepts were
    # understood. Preserve history for the Tutor to reassess on its next call.
    has_named_coverage = isinstance(previous_workflow.get('core_concepts_understood'), list)
    workflow = deepcopy(previous_workflow)
    for key in ('core_evidence', 'core_evidence_source_id', 'core_evidence_kind',
                'accepted_core_evidence', 'core_readiness_sources',
                'core_evidence_sources', 'readiness_sources', 'move_evidence'):
        workflow.pop(key, None)
    workflow.update(version=VERSION, active_issue=deepcopy(active),
                    core_concepts_understood=previous_workflow.get('core_concepts_understood', []),
                    core_coverage_assessed=bool(has_named_coverage and previous_workflow.get('core_coverage_assessed')),
                    core_elicitation_issued=bool(previous_workflow.get('core_elicitation_issued')))
    for key, default in dict(check_issued=False, evaluation_sequence=0,
                             review_clarification_pending=False, closing_invited=stage == 'dialogue',
                             finished=stage == 'complete', review_outcome='not_reviewed', review_evidence='').items():
        workflow.setdefault(key, default)
    state['workflow'] = workflow
    state['current_issue_id'] = active['id'] if active else ''
    return _sync_core_coverage(state, workflow)


def active_issue(state):
    return deepcopy(ensure_process(state).get('active_issue'))


def review_issue_status(result, addressed_issue=None, initial=False):
    """Keep local revision success separate from broader issue completion.

    Saved legacy evaluations have no independent issue status. Infer their
    routing conservatively from the formal remaining gaps, without editing
    historical results or inferring that a locally correct edit finishes a task.
    """
    value = result.model_dump() if hasattr(result, 'model_dump') else result
    if 'sub_kcs' in value or 'issues_to_address' in value:
        # This contract reports remaining issues, not independent local-edit
        # success. Do not invent a resolved/unsuccessful judgment from wording.
        return 'not_reviewed' if initial else 'updated'
    if initial or not addressed_issue or value.get('revision_outcome', 'not_reviewed') == 'not_reviewed':
        return 'not_reviewed'
    status = value.get('addressed_issue_status', 'not_reviewed')
    if status != 'not_reviewed':
        return status
    outcome = value.get('revision_outcome')
    if outcome == 'uncertain':
        return 'uncertain'
    if outcome == 'unsuccessful' or any(item.get('id') == addressed_issue['id']
                                      for item in value.get('missing_parts', [])):
        return 'unresolved'
    return 'resolved'


def record_evaluation_process(state, result, initial=False, addressed_issue=None, revision_target=None):
    """Route using Evaluation's result; preserve its formal assessment unchanged."""
    workflow = ensure_process(state)
    value = result.model_dump() if hasattr(result, 'model_dump') else result
    pending = _pending(value)
    if 'sub_kcs' in value or 'issues_to_address' in value:
        sequence = 0 if initial else workflow.get('evaluation_sequence', 0) + 1
        for item in pending:
            item['id'] = f'issue:review-{sequence}:{item["priority"]}'
        current = pending[0] if pending else None
        if initial:
            workflow.update(core_concepts_understood=[], core_coverage_assessed=False,
                            core_elicitation_issued=False, core_learning_deferred=False)
            _sync_core_coverage(state, workflow)
        workflow.update(
            evaluation_sequence=sequence, active_issue=deepcopy(current),
            # Revisions return to Supporting learning; the initial core-to-
            # Response inquiry remains necessary if core learning is unfinished.
            check_issued=bool(not initial and ('sub_kcs' in value or workflow.get('applied_work_ready')
                                               or workflow.get('core_learning_deferred'))),
            review_clarification_pending=False, closing_invited=False, finished=False,
            review_outcome='not_reviewed' if initial else 'reviewed',
            addressed_issue_status='not_reviewed' if initial else 'updated',
            review_status_source='checklist' if 'sub_kcs' in value else 'issues_to_address',
            reviewed_revision_target=deepcopy(revision_target), review_evidence='')
        state['current_issue_id'] = current['id'] if current else ''
        state['consecutive_difficulties'] = state['guidance_count'] = 0
        return
    outcome = value.get('revision_outcome', 'not_reviewed')
    issue_status = review_issue_status(value, addressed_issue, initial)
    if initial or (outcome == 'successful' and issue_status in {'resolved', 'not_reviewed'}):
        current = pending[0] if pending else None
    else:
        current = next((item for item in pending if addressed_issue and item['id'] == addressed_issue['id']),
                       deepcopy(addressed_issue))
        if current is None:
            current = pending[0] if pending else dict(
                id='review:' + str(state['drawing_version']), criterion=state['criteria'][0]['id'],
                description='Clarify the effect of this submitted revision.',
                evidence=value.get('revision_evidence', ''), focus_ids=[])
    if current:
        ids = {item['id'] for group in ('objects', 'relations') for item in state['committed']['scene'][group]}
        current['focus_ids'] = [item for item in current.get('focus_ids', []) if item in ids]
    old_id = (workflow.get('active_issue') or {}).get('id', '')
    new_id = (current or {}).get('id', '')
    if old_id != new_id or (not initial and outcome == 'successful'):
        state['consecutive_difficulties'] = state['guidance_count'] = 0
    workflow.update(active_issue=deepcopy(current), check_issued=not initial,
                    review_clarification_pending=not initial and (outcome == 'uncertain' or issue_status == 'uncertain'),
                    closing_invited=False, finished=False, review_outcome=outcome,
                    addressed_issue_status=issue_status,
                    review_status_source='evaluation' if value.get('addressed_issue_status') not in {None, 'not_reviewed'} else 'legacy_inferred',
                    reviewed_revision_target=deepcopy(revision_target),
                    review_evidence=value.get('revision_evidence', ''))
    state['current_issue_id'] = new_id


def process_contract(state, message, trigger, intent, reviewed=False):
    """Recommend teaching choices before the single Tutor call; never reject prose."""
    workflow = ensure_process(state)
    annotated = 'sub_kcs' in _formal(state)
    current = workflow.get('active_issue')
    core_grasped = bool(workflow.get('core_idea_grasped'))
    applied_work = bool(workflow.get('applied_work_ready') or workflow.get('core_learning_deferred'))
    core_elicited = bool(workflow.get('core_elicitation_issued'))
    resolved = bool(_formal(state)) and not current and not _pending(_formal(state))
    exit_requested = bool(FINISH.fullmatch(message) or
                          (resolved and workflow.get('closing_invited') and NO_QUESTIONS.fullmatch(message)))
    explicit_revision = bool(intent == 'begin_revision' or REVISION_REQUEST.match(message))
    revision = bool(explicit_revision or state.get('edit_enabled'))
    review_requested = trigger in {'revision', 'workspace-complete'}
    hint_button = trigger == 'message' and intent == 'hint'
    frustration = frustration_evidence(message)
    # Typed help selects responsive Supporting moves; it is not an actual Hint
    # event authorizing direct instruction or a worked task repair.
    support_requested = bool(HELP.search(message))
    help_requested = bool(hint_button or frustration)
    uncertainty = bool(UNCERTAINTY.search(message))
    goal_requested = bool(intent != 'hint' and GOALS.search(message) and (
        support_requested or uncertainty or re.match(r'^\s*(?:what|which|how|why)\b', message, re.I)
        or re.search(r'\b(?:unclear|confusing)\b|不清楚|不理解|不懂|什么', message, re.I)))
    check_required = bool(applied_work and current and not workflow.get('check_issued'))
    clarify_review = bool(current and workflow.get('review_clarification_pending'))
    if exit_requested:
        phase, stage, stages, moves = 'complete', 'complete', ['complete'], ['invite_dialogue']
    elif trigger == 'submission' and not resolved:
        formal = _formal(state)
        strength_available = any(item['status'] == 'demonstrated' for group in formal.get('sub_kcs', [])
                                 for item in group['checklist']) or bool(formal.get('highlight'))
        opening = OPENING_MOVES if strength_available else ['invite_elaboration_reasoning']
        phase, stage, stages, moves = 'highlight', 'recognition', ['recognition'], opening[:]
    elif resolved and (review_requested or (annotated and trigger == 'submission')):
        phase, stage, stages, moves = 'dialogue', 'dialogue', ['dialogue'], ['invite_dialogue']
    elif help_requested:
        phase, stage = 'help', 'dialogue' if resolved else 'thinking-dialogue' if applied_work else 'core-learning'
        stages = ['dialogue'] if resolved else ['thinking-dialogue', 'revision-planning'] if applied_work else ['core-learning']
        moves = ['provide_hints_guidance']
    elif explicit_revision and (applied_work or resolved):
        phase, stage, stages, moves = 'revision', 'revision-planning', ['revision-planning', 'thinking-dialogue'], ['propose_revision_plan']
    elif workflow.get('finished') and not state.get('edit_enabled'):
        phase, stage, stages, moves = 'complete', 'complete', ['complete'], ['invite_dialogue']
    elif goal_requested:
        stage = 'dialogue' if resolved else 'core-learning' if not applied_work else 'inquiry' if check_required else 'thinking-dialogue' if current else 'dialogue'
        phase, stages, moves = 'goals', [stage], ['clarify_goals']
    elif revision and (applied_work or resolved):
        phase, stage, stages, moves = 'editing', 'thinking-dialogue', ['thinking-dialogue', 'revision-planning'], SUPPORT
    elif resolved:
        # Evaluation owns task completion. Unassessed concepts remain honest
        # metadata, not a prerequisite for the final invitation.
        phase, stage, stages = 'dialogue', 'dialogue', ['dialogue']
        moves = ['invite_dialogue'] if not workflow.get('closing_invited') else [
            'invite_dialogue', 'clarify_goals', *MEANING,
            'invite_elaboration_reasoning', 'build_on_prior_knowledge', 'prompt_reflection']
    elif not applied_work:
        # All Supporting-learning moves are candidates. Their order in this
        # list imposes no preference; the Tutor chooses from the learner's need.
        phase, stage = 'core-learning', 'core-learning'
        stages = ['core-learning']
        moves = QUESTION_SUPPORT[:]
    elif clarify_review:
        phase, stage, stages, moves = 'review-clarification', 'thinking-dialogue', ['thinking-dialogue'], MEANING
    elif check_required:
        phase, stage, stages = 'check', 'inquiry', ['inquiry']
        moves = RESPONSE_CHECK_QUESTION_MOVES[:]
    elif (uncertainty or support_requested) and current:
        phase, stage, stages, moves = 'support', 'thinking-dialogue', ['thinking-dialogue'], QUESTION_SUPPORT
    else:
        phase, stage, stages, moves = 'support', 'thinking-dialogue', ['thinking-dialogue', 'revision-planning'], SUPPORT
    # Uncertainty changes support: locate an unclear gap, or address an already
    # clear gap with a focused cue or resource. This does not authorize direct
    # instruction without a Guidance trigger.
    # A formally uncertain review keeps its meaning-check priority.
    question_support = bool((uncertainty or support_requested) and not help_requested
                            and phase in {'core-learning', 'support', 'editing', 'review-clarification'})
    if question_support and phase not in {'core-learning', 'review-clarification'}:
        stage, stages, moves = 'thinking-dialogue', ['thinking-dialogue'], QUESTION_SUPPORT
    # These are teaching recommendations supplied to the Tutor, not a second
    # output-validation schema or a post-generation rejection rule.
    guidance_requested = bool(help_requested and phase in {'help', 'revision'})
    focus = guidance_focus(workflow)
    same_focus = not state.get('difficulty_focus') or state['difficulty_focus'] == focus
    prior_difficulties = state.get('consecutive_difficulties', 0) if same_focus else 0
    # A typed help/example request alone is not the third difficulty. A mixed
    # substantive answer plus request is judged by Tutor from its actual answer.
    current_difficulty_possible = bool(uncertainty or not support_requested or MIXED_ANSWER.search(message))
    third_difficulty_available = bool(prior_difficulties >= 2 and current_difficulty_possible
                                      and phase in {'core-learning', 'check', 'support', 'editing', 'revision', 'review-clarification'})
    if guidance_requested or third_difficulty_available:
        moves = list(dict.fromkeys([*moves, 'provide_hints_guidance']))
        if applied_work:
            stages = list(dict.fromkeys([*stages, 'thinking-dialogue', 'revision-planning']))
    applied_check_available = bool(phase == 'core-learning' and current and prior_difficulties >= 2)
    if applied_check_available or (annotated and phase == 'core-learning'):
        stages = [*stages, 'inquiry']
    transition_rule = (
        'Use the opening concept discussion to elicit and build one relevant idea. Move to the first unmet '
        'checklist item when the drawing offers a useful next step. After each revision, continue with that '
        'item if unresolved, or check the next unmet item in order. Invite dialogue when all items are demonstrated.'
        if annotated else
        'When all_issues_resolved is true, invite dialogue without requiring further core elicitation or marking '
        'unassessed concepts as understood. Develop the knowledge components needed for the task before applied '
        'checking. If applied_check_available is true and varied scaffolds have left the learner stuck, you may '
        'shift to the current drawing with stage=inquiry. Keep unsupported knowledge components unassessed and '
        'revisit their understanding through applied work. Explicit student exit or requested manual revision remains available.'
    )
    general_focus = not review_requested and (phase in {'highlight', 'core-learning'}
                    or phase in {'help', 'goals'} and not applied_work and not resolved)
    question_rule = 'Use the current response and the active feedback phase.'
    if phase == 'highlight':
        question_rule = (
            'Ask one question about the specific transferable relationship in the current core concept. '
            'It should be answerable with the task and drawing hidden. An acknowledgment may name a visible strength. '
            'Save questions about the task objects, drawing marks and checklist performance for the applied phase.'
        )
    elif general_focus:
        question_rule = (
            'Elicit or develop one idea about the transferable relationship in the current core concept. '
            'After the opening, an example or the task can help the learner reason about that relationship.'
        )
    return dict(process_phase=phase, expected_stage=stage, allowed_stages=stages, allowed_moves=list(moves),
                required_talk_moves=moves[:] if phase == 'highlight' else [],
                guidance_policy_version=GUIDANCE_POLICY_VERSION,
                active_issue_id=(current or {}).get('id', ''), all_issues_resolved=resolved,
                applied_check_available=applied_check_available,
                core_learning_deferred=bool(workflow.get('core_learning_deferred')),
                **{key: deepcopy(workflow[key]) for key in (
                    'core_concepts_required', 'core_concepts_understood', 'core_concepts_remaining',
                    'current_core_concept', 'core_coverage_assessed')},
                core_idea_grasped=core_grasped, core_learning_required=not applied_work and not resolved,
                core_understanding_kind=workflow.get('core_understanding_kind', 'none'),
                core_elicitation_issued=core_elicited,
                core_question_scope='general_concept' if general_focus else 'current_response',
                core_question_rule=question_rule,
                core_understanding_requirement=(
                    'Record only KC understanding supported by the learner’s reasoning. The checklist records '
                    'what the submitted work shows. Continue to the current-work check when it offers a useful next step.'
                    if annotated else
                    'Establish basic understanding of the necessary relationships and how the task’s representation '
                    'communicates them within each named core concept. A short meaningful reply or observation may '
                    'establish one relation. An unasked or unmentioned relation remains unassessed. Use prior demonstrated '
                    'understanding. Teacher explanations, copied answers, agreement and bare placements alone do not establish an entire concept.'),
                core_transition_rule=transition_rule,
                exit_requested=exit_requested, help_requested=guidance_requested, revision_requested=revision,
                hint_button_requested=hint_button, support_requested=support_requested,
                frustration_expressed=bool(frustration), frustration_evidence=frustration,
                uncertainty_expressed=uncertainty, uncertainty_question_support=question_support,
                support_question_scaffold='adapt' if uncertainty or support_requested or prior_difficulties else 'focused',
                goal_clarification_requested=phase == 'goals',
                check_required=phase == 'check', review_clarification_required=phase == 'review-clarification',
                closing_invited=bool(workflow.get('closing_invited')), review_outcome=workflow.get('review_outcome'),
                addressed_issue_status=workflow.get('addressed_issue_status', 'not_reviewed'),
                reviewed_revision_target=deepcopy(workflow.get('reviewed_revision_target')) if reviewed else None,
                review_evidence=workflow.get('review_evidence', ''), new_review=bool(reviewed))


def _process_event(context):
    """Read the controller event without adding another pedagogical input."""
    if isinstance(context.get('interaction'), dict):
        return context
    for event in reversed(context.get('chat_history', [])):
        if (isinstance(event, dict) and event.get('role') == 'program'
                and event.get('event') == 'feedback_state'):
            return event
    return {}


def validate_process_turn(turn, state, context):
    """Compatibility hook: pedagogical choices never block usable feedback.

    Phase, move, question style, core readiness and closing timing are taught by
    the prompt. Actual session/diagram integrity is enforced by the application.
    """
    return ''


def commit_process(state, turn, context):
    """Record delivered progress without re-grading the Tutor's teaching labels."""
    workflow = ensure_process(state)
    interaction = _process_event(context).get('interaction', {})
    phase = interaction.get('process_phase', 'support')
    if phase == 'highlight' or turn.stage == 'core-learning':
        # Delivery, rather than exact punctuation or a particular move pair,
        # establishes that the initial core-learning opportunity took place.
        workflow['core_elicitation_issued'] = True
    was_complete = bool(workflow.get('core_idea_grasped'))
    if phase != 'highlight' and 'core_concepts_understood' in turn.model_fields_set:
        workflow.update(core_concepts_understood=normalize_core_concepts(state, turn.core_concepts_understood),
                        core_coverage_assessed=True)
    _sync_core_coverage(state, workflow)
    turn.core_idea_grasped = bool(workflow['core_idea_grasped'])
    turn.core_understanding_kind = workflow['core_understanding_kind']
    if workflow['core_idea_grasped'] and not was_complete:
        state['consecutive_difficulties'] = state['guidance_count'] = 0
    if turn.stage == 'inquiry' and interaction.get('applied_check_available') and not turn.core_idea_grasped:
        workflow['core_learning_deferred'] = True
    if (turn.stage == 'inquiry' and ('sub_kcs' in _formal(state) or workflow.get('applied_work_ready')
                                     or workflow.get('core_learning_deferred'))
            or phase == 'check'
            or phase in {'revision', 'editing'}
            or phase == 'help' and workflow.get('applied_work_ready')
            or phase == 'support' and interaction.get('uncertainty_question_support')):
        workflow['check_issued'] = True
    if phase in {'revision', 'editing'}:
        workflow['finished'] = False
    if phase == 'review-clarification':
        workflow['review_clarification_pending'] = False
    if turn.stage == 'dialogue' and _formal(state) and not workflow.get('active_issue') and not _pending(_formal(state)):
        workflow['closing_invited'] = True
    if interaction.get('exit_requested'):
        workflow['finished'] = True
    # A model's "complete" label alone does not finish the session. The actual
    # exit event or an already finished workflow owns that UI state.
    stage = turn.stage
    if stage == 'complete' and not workflow.get('finished'):
        stage = interaction.get('expected_stage', 'thinking-dialogue')
    state['stage'] = 'complete' if workflow.get('finished') else stage
    state['current_issue_id'] = (workflow.get('active_issue') or {}).get('id', '')
