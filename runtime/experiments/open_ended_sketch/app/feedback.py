"""Three-agent orchestration: formal submission assessment and fast dialogue."""
from copy import deepcopy
import base64
import hashlib
import json
from pathlib import Path
import threading
import time
import uuid

from agent_api import AgentCalls, AgentError
from agent_types import AnnotatedEvaluationResult, AnnotatedSubKC, TutorRuntimeTurn, TutorTurn
from evaluation_agent import (AnnotatedEvaluationError, EvaluationAgent, EVALUATION_EFFORT,
                              evaluation_contract)
from revision_target import (revision_target_context, record_delivered_revision_target,
                             consume_reviewed_revision_target)
from tutor_agent import TutorAgent
from task_goal import TaskGoal, resolve_task_goal
from tutor_context import build_tutor_context, editor_context
from learner_model import create_learner_model, migrate_learner_model, record_evaluation
from runtime_context import interaction_from_context, legacy_context
from interaction_contract import scene_ids, canonical_evaluation, validate_tutor, canonical_tutor
from move_selection import normalize_progress
from feedback_process import (ensure_process, active_issue, record_evaluation_process,
                              commit_process, canonical_core_coverage, guidance_focus,
                              GUIDANCE_POLICY_VERSION)
from schema import validate_sketch

TRIGGERS = {'submission','message','revision','workspace-complete'}
INTENTS = {'dialogue','hint','begin_revision'}
DEFAULT_GOALS = ['Visible representation','Relationships or spatial structure','Explanation and evidence']
SESSIONS = {}
GUARD = threading.Lock()
RUNTIME_VERSION = 'three-agent-core-concept-coverage-v8'

class FeedbackError(ValueError):
    pass

def text(value, limit):
    if not isinstance(value,str) or len(value)>limit:
        raise FeedbackError('Please shorten the submitted text and try again.')
    return value.strip()

def edits(data):
    values=data.get('edits',[])
    allowed={'move','resize','reset','rename','add-note','add-object','connect','delete','shade-region','clear-shading'}
    if not isinstance(values,list) or len(values)>2000 or len(json.dumps(values))>200000:
        raise FeedbackError('Drawing history is too large.')
    if any(not isinstance(item,dict) or item.get('kind') not in allowed for item in values):
        raise FeedbackError('Invalid drawing history.')
    return deepcopy(values)

def learning_requirements(data):
    value = data.get('learning_requirements', data.get('goals'))
    if value is None or value == '' or value == []:
        return None
    if isinstance(value, str):
        return text(value, 4000)
    if not isinstance(value, list) or len(value) > 20:
        raise FeedbackError('Use learning requirements as text or a short list.')
    return [text(item, 400) for item in value if isinstance(item, str) and item.strip()] or None


def annotated_sub_kcs(value):
    if not isinstance(value, list) or not value:
        raise FeedbackError('Supply a nonempty list of annotated sub-KCs.')
    try:
        groups = [AnnotatedSubKC.model_validate(group) for group in value]
    except ValueError as exc:
        raise FeedbackError('Supply an ID, content, and nonempty checklist for each sub-KC.') from exc
    if len({group.id for group in groups}) != len(groups):
        raise FeedbackError('Use distinct sub-KC IDs.')
    for group in groups:
        if len({item.id for item in group.checklist}) != len(group.checklist):
            raise FeedbackError(f'Use distinct checklist IDs within sub-KC {group.id}.')
        if any(not item.id.strip() or not item.content.strip() for item in [group, *group.checklist]):
            raise FeedbackError('Sub-KC and checklist IDs and content must contain text.')
    return [group.model_dump() for group in groups]


def _new_state(data):
    scene=validate_sketch(data.get('scene')).model_dump()
    explanation=text(data.get('explanation',''),6000)
    task=text(data.get('task',''),4000)
    goals=data.get('goals',[])
    if not isinstance(goals,list) or len(goals)>5:
        raise FeedbackError('Use up to five feedback goals.')
    goals=[text(goal,200) for goal in goals if isinstance(goal,str) and goal.strip()]
    criteria=[{'id':f'c{index+1}','label':goal} for index,goal in enumerate(goals or DEFAULT_GOALS)]
    source=text(data.get('source_id',''),120)
    state=dict(id=data.get('_server_session_id') or 'feedback_'+uuid.uuid4().hex,runtime_version=RUNTIME_VERSION,
        original={'scene':validate_sketch(data.get('original_scene',scene)).model_dump(),'explanation':explanation},
        committed={'scene':scene,'explanation':explanation,'edits':edits(data)},
        task=task,criteria=criteria,goals_configured=bool(goals),source_id=source,
        learning_requirements=learning_requirements(data),
        version=0,drawing_version=1,turns=[],stage='recognition',current_issue_id='',
        submission_version=1,learner_model_revision=0,evaluation_initialized=False,
        edit_enabled=False,awaiting_revision_reason=False,revision_reason='',previous_submission=None,
        hint_turns_remaining=0,hint_request_pending=False,consecutive_difficulties=0,difficulty_focus='',guidance_count=0,
        guidance_policy_version=GUIDANCE_POLICY_VERSION,
        review=[],learning_goal='',task_goal_key='',review_version=0)
    if 'sub_kcs' in data:
        state['sub_kcs'] = annotated_sub_kcs(data['sub_kcs'])
    state['learner_model'] = {'sub_kcs': []} if 'sub_kcs' in state else create_learner_model(task,criteria,source,1)
    ensure_process(state)
    return state

def _migrate(state):
    if state.get('runtime_version')==RUNTIME_VERSION:
        migrated = deepcopy(state)
        if 'annotated_evaluation' in migrated:
            # Earlier annotated sessions stored the same result beside a legacy summary.
            result = migrated.pop('annotated_evaluation')
            rubric = {group['id']: group for group in annotated_sub_kcs(migrated['sub_kcs'])}
            for group in result['sub_kcs']:
                source = rubric[group['id']]
                group.setdefault('content', source['content'])
                items = {item['id']: item for item in source['checklist']}
                for item in group['checklist']:
                    item.setdefault('content', items[item['id']]['content'])
                    item.setdefault('evidence', '')
            migrated['learner_model'] = result
            migrated.pop('last_evaluation', None)
        return migrated
    stable=('id','original','committed','task','criteria','goals_configured','source_id','version',
        'drawing_version','turns','stage','edit_enabled','review','learning_goal','review_version',
        'question_image','student_image','evaluation_image','previous_submission','workflow','revision_reason',
        'learning_requirements','submission_version','learner_model_revision','task_goal_key',
        'guidance_policy_version','guidance_counter_migration','difficulty_focus',
        'sub_kcs','annotated_evaluation','last_evaluation')
    migrated={key:deepcopy(state[key]) for key in stable if key in state}
    migrated.update(runtime_version=RUNTIME_VERSION,learner_model=migrate_learner_model(state),
        current_issue_id=state.get('current_issue_id',''),awaiting_revision_reason=False,
        hint_turns_remaining=state.get('hint_turns_remaining',0),hint_request_pending=state.get('hint_request_pending',False),
        consecutive_difficulties=state.get('consecutive_difficulties',state.get('unsuccessful_response_count',0)),
        difficulty_focus=state.get('difficulty_focus',''),
        guidance_count=state.get('guidance_count',state.get('hint_count',0)))
    migrated.setdefault('revision_reason', '')
    migrated.setdefault('learning_requirements', [row.get('label','') for row in migrated.get('criteria', [])]
                        if migrated.get('goals_configured') else None)
    migrated.setdefault('submission_version', max(1, migrated.get('drawing_version',1)))
    migrated.setdefault('learner_model_revision', (state.get('learner_model') or {}).get('revision',0))
    migrated['evaluation_initialized'] = True
    # A legacy Tutor-authored Goal has no system task-analysis provenance.
    if not migrated.get('task_goal_key'):
        migrated['learning_goal'] = ''
    migrated['learner_model_migration'] = {'from_runtime': state.get('runtime_version','legacy'),
        'baseline': 'explicit saved initial assessment when available, otherwise best available saved evidence',
        'historical_outputs_rewritten': False}
    if migrated.get('stage')=='revision-explanation':
        migrated['stage']='thinking-dialogue'
    return migrated

def prepare(state,data):
    trigger,intent=data.get('trigger'),data.get('intent','dialogue')
    if trigger not in TRIGGERS or intent not in INTENTS:
        raise FeedbackError('Unknown feedback action.')
    if trigger=='submission':
        state=_new_state(data)
    elif state is None:
        raise FeedbackError('This feedback session is unavailable. Start a new submission to continue.')
    else:
        state=_migrate(state)
    ensure_process(state)
    message=text(data.get('message',''),4000)
    if trigger=='message' and not message:
        raise FeedbackError('Enter a message first.')
    changed=False
    explanation_changed=False
    if trigger in {'workspace-complete','revision'}:
        if not state.get('edit_enabled'):
            raise FeedbackError('Begin a revision before submitting changes.')
        if 'task' in data and text(data['task'],4000) != state['task']:
            raise FeedbackError('Start a new submission when the learning task changes.')
        if ('goals' in data or 'learning_requirements' in data) and learning_requirements(data) != state.get('learning_requirements'):
            raise FeedbackError('Start a new submission when the learning requirements change.')
        if 'sub_kcs' in data and annotated_sub_kcs(data['sub_kcs']) != (annotated_sub_kcs(state['sub_kcs']) if 'sub_kcs' in state else None):
            raise FeedbackError('Start a new submission when the annotated checklist changes.')
        previous=deepcopy(state['committed'])
        scene=validate_sketch(data.get('scene')).model_dump() if trigger=='workspace-complete' else deepcopy(previous['scene'])
        changed=scene!=previous['scene']
        state['previous_submission']=previous
        explanation=text(data.get('explanation',previous.get('explanation','')),6000)
        explanation_changed=explanation != previous.get('explanation','')
        state['committed']=dict(scene=scene,explanation=explanation,edits=edits(data))
        state['revision_reason']=text(data.get('revision_reason',''),4000)
        state['edit_enabled']=False
        if changed:
            state['drawing_version']+=1
        if changed or explanation_changed:
            state['submission_version']=state.get('submission_version',1)+1
            state['stage']='thinking-dialogue'
            state['consecutive_difficulties']=state['guidance_count']=0
    remaining=state.get('hint_turns_remaining',0)
    if trigger=='message' and intent=='hint':
        if remaining:
            raise FeedbackError(f'Please continue the dialogue for {remaining} more {"turn" if remaining==1 else "turns"}, then try again.')
        remaining=2
    elif trigger=='message' and intent=='dialogue':
        remaining=max(0,remaining-1)
    state.update(version=state['version']+1,hint_turns_remaining=remaining,hint_request_pending=remaining>0)
    context={'message':message,'trigger':trigger,'intent':intent,'diagram_changed':changed,
             'response_changed': changed or explanation_changed, 'explanation_changed':explanation_changed}
    return state,context,scene_ids(state['committed']['scene'])

def set_revision_mode(data,enabled):
    sid=text(data.get('session_id',''),120)
    with GUARD:
        entry=SESSIONS.get(sid)
    if not entry:
        raise FeedbackError('This feedback session is unavailable. Start a new submission to continue.')
    if not entry['lock'].acquire(blocking=False):
        raise FeedbackError('Feedback is already being prepared. Please wait.')
    try:
        entry['state']['edit_enabled']=enabled
        entry['state']['awaiting_revision_reason']=False
        return dict(session_id=sid,edit_enabled=enabled,awaiting_revision_reason=False)
    finally:
        entry['lock'].release()

def begin_revision(data):
    return set_revision_mode(data,True)

def end_revision(data):
    return set_revision_mode(data,False)

def _evaluation_context(state,reason):
    context = dict(learning_task=state['task'],
        question_image={'attachment':'TASK FIGURE'} if state.get('question_image') else None,
        student_response={'diagram':deepcopy(state['committed']['scene']),
                          'explanation':state['committed'].get('explanation') or None})
    if 'sub_kcs' in state:
        context['sub_kcs'] = annotated_sub_kcs(state['sub_kcs'])
    else:
        context['learning_requirements'] = deepcopy(state.get('learning_requirements'))
    return context

def _evaluation_cache_key(base_state,context,state,model):
    """Reuse only an identical pending assessment against an unchanged session."""
    prompt, contract = evaluation_contract(context)
    inputs=dict(base_state=base_state,context=context,model=model,effort=EVALUATION_EFFORT,
        student_image=state.get('evaluation_image'),question_image=state.get('question_image'),
        prompt=prompt.read_text(),schema=contract.model_json_schema())
    packed=json.dumps(inputs,sort_keys=True,ensure_ascii=False,separators=(',',':'))
    return hashlib.sha256(packed.encode('utf-8')).hexdigest()

def _review_rows(formal):
    if 'sub_kcs' in formal:
        return [dict(criterion=group['id'], status='developing', strength='', gap=item['content'])
                for group in formal['sub_kcs'] for item in group['checklist']
                if item['status'] == 'not_demonstrated']
    if 'issues_to_address' in formal:
        return [dict(criterion=f'Priority {index}', status='developing', strength='', gap=row['issue'])
                for index,row in enumerate(formal['issues_to_address'],1)]
    rows=[]
    for row in formal.get('criteria',[]):
        gaps=[item.get('description','') for item in formal.get('missing_parts',[]) if item.get('criterion')==row['criterion']]
        rows.append(dict(criterion=row['criterion'],status=row['status'],
            strength=' '.join(row.get('evidence','').split()[:12]) if row['status']=='established' else '',
            gap=' '.join(' '.join(gaps).split()[:12]) if row['status']!='not-requested' else ''))
    return rows


def _has_task_goal(state):
    """A restored cache key alone cannot establish valid saved Goal content."""
    key = state.get('task_goal_key')
    if not isinstance(key,str) or len(key) != 64 or any(char not in '0123456789abcdef' for char in key):
        return False
    try:
        TaskGoal.model_validate({'goal':state.get('learning_goal')})
    except ValueError:
        return False
    return True


def _public(turn,state,trigger,evaluated,reply_focus):
    formal=state['learner_model']
    acknowledgment,follow=turn.acknowledgment.strip(),turn.content.strip()
    move=turn.talk_moves[0]
    ids,ack_ids=list(dict.fromkeys(turn.focus_ids)),list(dict.fromkeys(turn.acknowledgment_ids))
    action,delivery=turn.visual_action,turn.visual_delivery
    if action=='none' or not (ids or ack_ids or turn.mechanism_paths):
        action=delivery='none';ids=[];ack_ids=[]
    else:
        # Any grounded cue in the current reply is delivered with its text.
        delivery='automatic'
    instruction=turn.edit_instruction.strip()
    if instruction:
        state['edit_enabled']=True
    if turn.stage=='complete':
        state['edit_enabled']=False
    state['awaiting_revision_reason']=False
    current=active_issue(state)
    issue=current['id'] if current else ''
    focus = guidance_focus(state['workflow'])
    if reply_focus != focus or state.get('difficulty_focus') not in {'', None, focus}:
        state['consecutive_difficulties'] = 0
    state['difficulty_focus'] = focus
    if turn.progress=='progress':
        state['consecutive_difficulties']=0
    elif turn.progress in {'difficulty','uncertain'} and reply_focus == focus:
        state['consecutive_difficulties']=state.get('consecutive_difficulties',0)+1
    if move=='provide_hints_guidance':
        state['guidance_count']=state.get('guidance_count',0)+1
    state['review']=_review_rows(formal)
    plan=instruction if move=='propose_revision_plan' else ''
    state['revision_plan'],state['revision_plan_ids']=plan,ids if plan else []
    if evaluated:
        state['review_version']=state['version']
    revision_review = None
    if evaluated and trigger != 'submission':
        revision_review = {'revision_target': deepcopy(state['workflow'].get('reviewed_revision_target'))}
        if 'issues_to_address' in formal:
            revision_review['issues_to_address'] = deepcopy(formal['issues_to_address'])
    return dict(content=' '.join(value for value in (acknowledgment,follow) if value),follow_up=follow,
        acknowledgment=acknowledgment,acknowledgment_ids=ack_ids,review=state['review'],
        focus_id=ids[0] if ids else '',focus_ids=ids,highlight_ids=ack_ids or ids,
        talk_move=move,talk_moves=turn.talk_moves,scaffolding_level=turn.scaffolding_level,
        stage=state['stage'],current_issue_id=issue,
        phase='feed-up' if move=='clarify_goals' else 'feed-forward' if move in {'propose_revision_plan','invite_dialogue'} else 'feedback',
        next_focus_kind='none' if not current else 'gap',
        criterion=current.get('criterion','') if current else '',
        next_step='revise' if instruction else turn.next_step if turn.next_step!='revise' or state['edit_enabled'] else 'explain',
        revision_plan=plan,revision_plan_ids=state['revision_plan_ids'],
        guidance_instruction=instruction if move=='provide_hints_guidance' else '',
        guidance_requires_edit=bool(instruction and move=='provide_hints_guidance'),
        edit_enabled=state['edit_enabled'],awaiting_revision_reason=False,revision_reason_required=False,
        visual_action=action,visual_delivery=delivery,mechanism_paths=[path.model_dump() for path in turn.mechanism_paths],
        mechanism_condition=turn.mechanism_condition,learning_goal=state['learning_goal'],
        drawing_version=state['drawing_version'],response_mode='dialogue' if trigger=='message' else 'review',
        review_version=state.get('review_version',0),hint_turns_remaining=state['hint_turns_remaining'],
        hint_request_pending=state['hint_request_pending'],evaluation_updated=evaluated,
        learner_model_revision=state.get('learner_model_revision',0),memory_updates=[],
        submission_version=state.get('submission_version',1),
        core_concepts_understood=deepcopy(state['workflow']['core_concepts_understood']),
        core_concepts_remaining=deepcopy(state['workflow']['core_concepts_remaining']),
        learner_model=deepcopy(state['learner_model']),
        text_feedback=' '.join(value for value in (acknowledgment,follow) if value),
        visual_feedback=dict(visual_action=action,visual_delivery=delivery,focus_ids=ids,
            acknowledgment_ids=ack_ids,mechanism_paths=[p.model_dump() for p in turn.mechanism_paths],
            mechanism_condition=turn.mechanism_condition),
        revision_review=revision_review)

def handle(data,client,artifact_root,model,question_image=None,dialogue_model='gpt-6-luna',dialogue_effort=None,
           fast_dialogue_model=None,fast_dialogue_effort=None,engaging_voice=False,student_image=None,task_goal_model=None,
           on_tutor_text=None, *, tutor_conceptual_effort=None, task_goal_cache_root=None,
           configured_task_goal=None, configured_tutor_opening=None):
    trigger=data.get('trigger')
    if trigger not in TRIGGERS:
        raise FeedbackError('Unknown feedback action.')
    with GUARD:
        entry={'lock':threading.Lock(),'state':None} if trigger=='submission' else SESSIONS.get(data.get('session_id',''))
    if not entry:
        raise FeedbackError('This feedback session is unavailable. Start a new submission to continue.')
    if not entry['lock'].acquire(blocking=False):
        raise FeedbackError('Feedback is already being prepared. Please wait.')
    started=time.perf_counter()
    calls=AgentCalls(client,Path(artifact_root)/('feedback_turn_'+uuid.uuid4().hex),on_tutor_text=on_tutor_text)
    path='tutor-dialogue'
    try:
        if trigger in {'workspace-complete','revision'} and student_image is not None and data.get('image_base_drawing_version',entry['state']['drawing_version'])!=entry['state']['drawing_version']:
            raise FeedbackError('The submitted drawing image is out of date. Please retry the current submission.')
        state,context,_=prepare(entry['state'],data)
        if trigger=='submission':
            state['question_image'],state['student_image']=question_image,student_image
        if trigger in {'submission','workspace-complete','revision'}:
            # Never reuse the original photograph as evidence for a revised drawing.
            state['evaluation_image']=student_image
        if not _has_task_goal(state):
            configured_goal = configured_task_goal if not (state.get('learning_requirements') or state['goals_configured']) else None
            goal, goal_key, reused_goal = resolve_task_goal(
                calls, task_goal_cache_root or artifact_root, state['task'], state.get('learning_requirements'),
                state.get('question_image'), task_goal_model or fast_dialogue_model or dialogue_model,
                configured_goal=configured_goal)
            state['learning_goal'], state['task_goal_key'] = goal, goal_key
            goal_status = 'configured' if configured_goal is not None else ('reused' if reused_goal else 'generated')
            calls.save('task_goal_cache.json', dict(key=goal_key, status=goal_status))
        before_memory=deepcopy(state['learner_model'])
        annotated = 'sub_kcs' in state['learner_model']
        previous_evaluation = deepcopy(state['learner_model'] if annotated else state.get('last_evaluation'))
        evaluated=trigger=='submission' or context['response_changed']
        if evaluated:
            reason='initial' if trigger=='submission' else 'response_revision'
            path=reason
            addressed=active_issue(state)
            evaluation_context=_evaluation_context(state,reason)
            image=state.get('evaluation_image')
            if image:
                scene_json=json.dumps(state['committed']['scene'],sort_keys=True,ensure_ascii=False,separators=(',',':'))
                binding=dict(drawing_version=state['drawing_version'],submission_version=state['submission_version'],scene_sha256=hashlib.sha256(scene_json.encode()).hexdigest(),image_sha256=hashlib.sha256(image.encode()).hexdigest(),source='original_submission' if trigger=='submission' else 'current_submitted_canvas')
                if image.startswith('data:image/') and ';base64,' in image:
                    header,encoded=image.split(',',1)
                    suffix={'data:image/png;base64':'png','data:image/jpeg;base64':'jpg','data:image/webp;base64':'webp'}.get(header)
                    if suffix:
                        image_bytes=base64.b64decode(encoded,validate=True)
                        binding['image_file']='evaluation.student.'+suffix
                        binding['file_sha256']=hashlib.sha256(image_bytes).hexdigest()
                        (calls.directory/binding['image_file']).write_bytes(image_bytes)
                calls.save('evaluation_image_binding.json',binding)
                evaluation_context['student_response']['figure']=dict(attachment='CURRENT STUDENT RESPONSE FIGURE',**binding)
            cache_key=_evaluation_cache_key(entry['state'],evaluation_context,state,model) if trigger!='submission' else None
            pending=entry.get('pending_evaluation')
            reused=bool(cache_key and pending and pending.get('key')==cache_key)
            if reused:
                _, contract = evaluation_contract(evaluation_context)
                evaluation=contract.model_validate(deepcopy(pending['result']))
            else:
                entry.pop('pending_evaluation',None)
                evaluation=EvaluationAgent(calls,model).evaluate(evaluation_context,
                    state.get('evaluation_image'),state.get('question_image'))
            original_evaluation=evaluation.model_dump()
            evaluation=canonical_evaluation(evaluation)
            if evaluation.model_dump()!=original_evaluation:
                calls.save('evaluation_normalization.json',dict(
                    reason='Keep up to three nonempty ranked issues and usable optional assessment fields.',
                    before=original_evaluation,after=evaluation.model_dump()))
            if cache_key:
                if not reused:
                    entry['pending_evaluation']=dict(key=cache_key,result=evaluation.model_dump(),
                        source_artifact=calls.directory.name)
                calls.save('evaluation_cache.json',dict(status='reused' if reused else 'stored',key=cache_key,
                    source_artifact=entry['pending_evaluation']['source_artifact'],
                    base_version=entry['state']['version'],drawing_version=state['drawing_version'],
                    evaluation_api_calls=0 if reused else 1))
            if isinstance(evaluation, AnnotatedEvaluationResult):
                state['learner_model'] = evaluation.model_dump()
            else:
                state['learner_model'] = record_evaluation(state['learner_model'], evaluation, initial=trigger=='submission')
                state['last_evaluation'] = evaluation.model_dump()
            state['evaluation_initialized'] = True
            record_evaluation_process(state,evaluation,initial=trigger=='submission',addressed_issue=addressed,
                                      revision_target=revision_target_context(state,'initial' if trigger=='submission' else 'diagram_revision'))
        tutor_model=fast_dialogue_model or dialogue_model
        effort=fast_dialogue_effort if fast_dialogue_model else dialogue_effort
        context_for_tutor=build_tutor_context(state,context['message'],trigger,context['intent'],evaluated,context['diagram_changed'],data.get('selected_id',''),
            submission_review={'previous_evaluation':previous_evaluation,
                               'current_evaluation':deepcopy(state.get('last_evaluation'))}
            if trigger in {'revision','workspace-complete'} else None)
        if trigger=='submission' and context_for_tutor.get('opening_highlight'):
            calls.save('highlight_plan.json',context_for_tutor['opening_highlight'])
        if (configured_tutor_opening is not None and trigger=='submission'
                and not state['committed']['explanation'] and not state['goals_configured']
                and not state.get('learning_requirements') and not context['message'] and context['intent']=='dialogue'):
            turn=TutorRuntimeTurn.model_validate(configured_tutor_opening).to_tutor_turn()
            calls.save('tutor_opening.json', dict(status='configured', opening=configured_tutor_opening))
        else:
            turn=TutorAgent(calls,tutor_model,effort,conceptual_effort=tutor_conceptual_effort).respond(
                context_for_tutor,question_image=state.get('question_image'))
        canonical=canonical_tutor(turn,state,initial=trigger=='submission',process=interaction_from_context(context_for_tutor),
            opening_highlight=context_for_tutor.get('opening_highlight'))
        canonical=canonical_core_coverage(canonical,state,initial=trigger=='submission')
        canonical.progress=normalize_progress(canonical,context_for_tutor)
        before_fields,after_fields=turn.model_dump(),canonical.model_dump()
        changes=[dict(field=name,before=before_fields[name],after=after_fields[name])
            for name in ('focus_ids','acknowledgment_ids','visual_action','visual_delivery','mechanism_paths',
                         'mechanism_condition','edit_instruction','next_step','stage','acknowledgment','content',
                         'core_concepts_understood','core_idea_grasped','core_understanding_kind','plan_mode','issue_id','progress')
            if before_fields[name]!=after_fields[name]]
        if changes:
            record=dict(changes=changes,reason='Recover optional visuals and application routing; preserve the teaching text and selected moves.')
            if len(changes)==1:
                record.update(changes[0])
            calls.save('canonicalization.json',record)
        turn=canonical
        problem=validate_tutor(turn,state,initial=trigger=='submission')
        if problem:
            calls.save('validation.json',dict(problem=problem,automatic_rewrite=False))
            raise FeedbackError('The feedback could not be completed. Your previous feedback is unchanged; please retry.')
        reply_focus = guidance_focus(state['workflow'])
        commit_process(state,turn,context_for_tutor)
        if state['learner_model'] != before_memory or trigger=='submission':
            state['learner_model_revision']=state.get('learner_model_revision',0)+1
        public=_public(turn,state,trigger,evaluated,reply_focus)
        if evaluated and annotated:
            public['evaluation'] = deepcopy(state['learner_model'])
        if evaluated and trigger!='submission':
            consume_reviewed_revision_target(state)
        record_delivered_revision_target(state,turn,legacy_context(context_for_tutor))
        public.update(session_id=state['id'],version=state['version'],criteria=state['criteria'],goals_configured=state['goals_configured'],
            api_calls=len(calls.records),agents_called=[item['stage'] for item in calls.records],model=tutor_model,
            elapsed_seconds=round(time.perf_counter()-started,3))
        state['turns']=(state.get('turns',[])+[dict(student=context['message'],content=public['content'],talk_move=public['talk_move'],
            talk_moves=public['talk_moves'],scaffolding_level=turn.scaffolding_level,
            issue_id=state['current_issue_id'],version=state['version'],trigger=trigger,stage=public['stage'],
            edit_instruction=turn.edit_instruction,drawing_version=state['drawing_version'])])
        state['last_question_target']=turn.question_target
        calls.save('session.json',state)
        calls.save('public_reply.json',public)
        if state['learner_model'] != before_memory or trigger=='submission':
            calls.save('learner_model_update.json',state['learner_model'])
            destination=Path(artifact_root)/'learner_models';destination.mkdir(parents=True,exist_ok=True)
            (destination/(state['id']+'.json')).write_text(json.dumps(state['learner_model'],ensure_ascii=False,indent=2))
        entry['state']=state
        entry.pop('pending_evaluation',None)
        with GUARD:
            SESSIONS[state['id']]=entry
        return public
    except (AgentError, AnnotatedEvaluationError) as exc:
        raise FeedbackError(str(exc)) from exc
    finally:
        calls.save('performance.json',dict(path=path,calls=calls.records,elapsed_seconds=round(time.perf_counter()-started,3)))
        entry['lock'].release()
