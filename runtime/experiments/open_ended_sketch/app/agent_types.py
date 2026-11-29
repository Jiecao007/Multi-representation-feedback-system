"""Small, separate contracts for formal evaluation and fast tutoring."""
from typing import Literal, Optional
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

TalkMove = Literal['recognize_strengths','press_for_accuracy','revoice','ask_for_clarification',
                   'build_on_prior_knowledge','invite_elaboration_reasoning','prompt_reflection',
                   'provide_hints_guidance','propose_revision_plan','invite_dialogue','clarify_goals']
Status = Literal['established','developing','not-yet-visible','not-requested']


class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid')


class CriterionAssessment(Strict):
    criterion: str
    status: Status
    level: Literal['not-yet-demonstrated','developing','demonstrated','uncertain','not-requested']
    evidence: str


class Strength(Strict):
    description: str
    evidence: str
    focus_ids: list[str] = Field(default_factory=list)


class MissingPart(Strict):
    id: str
    criterion: str
    description: str
    evidence: str
    focus_ids: list[str] = Field(default_factory=list)


class HighlightPlan(Strict):
    feature: str
    evidence: str
    focus_ids: list[str] = Field(default_factory=list)
    related_issue_id: str = ''
    selection_reason: str
    praise: str
    question: str


class LegacyEvaluationResult(Strict):
    """Saved pre-V5 formal assessments; never the new Evaluation output."""
    learning_goal: str
    task_summary: str = ''
    criteria: list[CriterionAssessment]
    strengths: list[Strength] = Field(default_factory=list)
    missing_parts: list[MissingPart] = Field(default_factory=list)
    uncertainties: list[str] = Field(default_factory=list)
    revision_outcome: Literal['not_reviewed','successful','unsuccessful','uncertain'] = Field(default='not_reviewed', description='Outcome of the bounded submitted revision_target, not completion of the broader addressed_issue or whole task. A correct requested local change is successful even when other parts remain.')
    revision_evidence: str = Field(default='', description='Identify the actual submitted local change and why it meets, fails or cannot yet establish the bounded revision target; distinguish remaining broader work.')
    addressed_issue_status: Literal['not_reviewed','resolved','unresolved','uncertain'] = Field(default='not_reviewed', description='Independent status of the broader addressed_issue after this change. A successful local revision may leave it unresolved. Use not_reviewed for initial work or no addressed issue; unresolved/uncertain issues retain their stable ID in missing_parts.')
    highlight_plan: Optional[HighlightPlan] = Field(default=None, description='One Evaluation-selected strength for the initial Highlight: exact feature/evidence from strengths, related priority issue, current diagram IDs, warm praise and one brief confirmation question. Use null only when no supported strength is available.')


class KnowledgeHighlight(Strict):
    understanding: str
    evidence: str


class IssueToAddress(Strict):
    issue: str
    evidence: str


class EvaluationResult(Strict):
    """The same three fields are returned on initial and revision submissions."""
    core_knowledge: list[str]
    highlight: Optional[KnowledgeHighlight]
    issues_to_address: list[IssueToAddress] = Field(
        description='Current needs ordered from highest priority to lowest; no issue IDs.')


class ChecklistCriterion(Strict):
    id: str = Field(min_length=1, max_length=120)
    content: str = Field(min_length=1, max_length=2000,
                         validation_alias=AliasChoices('content', 'description'))


class AnnotatedSubKC(ChecklistCriterion):
    checklist: list[ChecklistCriterion] = Field(min_length=1)


class SubKCJudgment(Strict):
    id: str
    content: str
    status: Literal['demonstrated', 'not_demonstrated']


class ChecklistJudgment(SubKCJudgment):
    evidence: str


class AnnotatedSubKCJudgment(SubKCJudgment):
    checklist: list[ChecklistJudgment]


class AnnotatedEvaluationResult(Strict):
    sub_kcs: list[AnnotatedSubKCJudgment]


class MemoryUpdate(Strict):
    kind: Literal['understanding','difficulty','subtask_completed']
    summary: str
    evidence: str


class TraceStep(Strict):
    relation_id: str
    direction: Literal['forward','backward']


class MechanismPath(Strict):
    label: str
    # Bounds belong to the optional-overlay validator so bad traces preserve text.
    steps: list[TraceStep]


class VisualFeedback(Strict):
    """A cue over the current submitted diagram, never an automatic edit."""
    visual_action: Literal['none','highlight','trace'] = 'none'
    visual_delivery: Literal['none','automatic','on-request'] = 'none'
    # Keep malformed optional cues parseable for canonical_tutor's text fallback.
    # Prompt and backend checks still enforce four targets and two bounded paths.
    focus_ids: list[str] = Field(default_factory=list)
    acknowledgment_ids: list[str] = Field(default_factory=list)
    mechanism_paths: list[MechanismPath] = Field(default_factory=list)
    mechanism_condition: str = ''


class TutorFeedback(Strict):
    """The Tutor's two feedback channels; task Goal belongs to the system."""
    text_feedback: str = Field(min_length=1)
    visual_feedback: VisualFeedback = Field(default_factory=VisualFeedback)

    @field_validator('text_feedback')
    @classmethod
    def usable_text(cls, value):
        if not value.strip():
            raise ValueError('The Tutor feedback must contain text.')
        return value

    @field_validator('visual_feedback', mode='before')
    @classmethod
    def optional_visual(cls, value):
        # A malformed optional overlay must not discard usable teaching text.
        # Raw model response text is retained by the call recorder separately.
        try:
            return VisualFeedback.model_validate(value)
        except ValidationError:
            return VisualFeedback()


class LegacyMoveEvidence(Strict):
    """Archived pre-V7 move metadata, excluded from all current Tutor contracts."""
    revoice_need: str = ''
    revoice_evidence: str = ''
    clarification_need: str = ''
    reflection_target: str = ''
    reflection_evidence: str = Field(default='', description='An exact learner quote, or an exact current submitted-work observation when reflection_reference_source=task_or_observable on a newly evaluated submission. Do not label an observation as a learner quote.')
    reflection_reference: str = ''
    reflection_reference_source: Literal['none','task_or_observable','learner_demonstrated','tutor_provided'] = 'none'
    reflection_need: str = ''
    prior_knowledge_mode: Literal['established','activate'] = 'established'
    prior_knowledge_connection: str = ''
    prior_knowledge_evidence: str = ''
    prior_knowledge_activation_evidence: str = ''
    reasoning_gap: str = ''
    readiness_source_id: str = Field(default='', description='For a revision plan, choose one revision_readiness_sources ID whose learner text supports this correction. Leave readiness_evidence empty when using an ID. Other moves leave this empty.')
    readiness_evidence: str = Field(default='', description='Legacy alternative to readiness_source_id: one exact contiguous learner quote, at most 25 words. No summary, added quotation marks, or concatenated turns.')
    plan_mode: Literal['invite','provide'] = 'provide'


ScaffoldingLevel = Literal['low', 'medium', 'high']


class TutorTurn(Strict):
    content: str = Field(description='One clear, connected teaching contribution with one central question or action. Keep one focus; avoid piling several clauses, questions or teaching points into the reply.')
    acknowledgment: str = Field(default='', description='Optional specific recognition of an evidenced strength or real progress. Do not prepend praise or a correctness acknowledgment to every reply.')
    talk_moves: list[TalkMove] = Field(min_length=1)
    scaffolding_level: ScaffoldingLevel | None = None
    issue_id: str = ''
    stage: Literal['recognition','core-learning','inquiry','thinking-dialogue','revision-planning','dialogue','complete'] = 'thinking-dialogue'
    focus_ids: list[str] = Field(default_factory=list, description='Existing object or relation IDs from current_diagram for this visual cue.')
    acknowledgment_ids: list[str] = Field(default_factory=list, description='Existing diagram part IDs for the work recognized in acknowledgment. On opening use the same IDs as focus_ids. Criterion IDs and issue IDs belong in other fields.')
    visual_action: Literal['none','highlight','trace'] = 'none'
    visual_delivery: Literal['none','automatic','on-request'] = 'none'
    mechanism_paths: list[MechanismPath] = Field(default_factory=list)
    mechanism_condition: str = ''
    edit_instruction: str = Field(default='', description='Exact visible manual-action instruction, copied from the reply. Empty when asking the student to form a plan. After an actionable student-authored plan, a brief handoff such as Try your plan, then select Review changes can enable editing without supplying the repair. Actual tool help may support implementing that plan. Enables tools only; never edits the diagram. Set next_step=revise when present.')
    next_step: Literal['explain','clarify','revise','explore'] = 'explain'
    question_target: str = ''
    progress: Literal['progress','difficulty','uncertain','other'] = Field(default='other', description='Classify the current learner contribution: difficulty only for an actual incorrect answer/attempt on the current focus. Explicit uncertainty or inability is uncertain; a request, question, or UI action alone is other. Difficulty and uncertain each advance the same-focus support streak, but uncertainty is not an incorrect answer. Grounded correct reasoning or genuine advance is progress and resets the streak. Judge a mixed substantive answer and request by its actual answer content.')
    memory_updates: list[MemoryUpdate] = Field(default_factory=list)
    plan_mode: Literal['invite','provide'] = Field(default='invite', description='Use invite throughout Propose revision plan: ask for the student\'s own plan, or briefly hand execution back after their plan is actionable. Do not supply a new repair decision or edit list. Provide remains accepted for historical transport compatibility, not current Propose revision plan generation.')
    core_concepts_understood: list[str] = Field(default_factory=list, description="Complete current list of understood core_knowledge concept labels; use the exact provided labels. No quotes or explanations.")
    core_idea_grasped: bool = False
    core_understanding_kind: Literal['none','general_concept','applied_action'] = Field(default='none', description='Classify the learner understanding for routing, without returning a justification or quote.')

class TutorControl(Strict):
    """Lightweight routing decisions; no move justification or evidence output."""
    talk_moves: list[TalkMove] = Field(min_length=1)
    scaffolding_level: ScaffoldingLevel | None = Field(default=None, description='Instructional support delivered in this reply. Use null for a non-instructional turn.')
    stage: Literal['recognition','core-learning','inquiry','thinking-dialogue','revision-planning','dialogue','complete'] = 'thinking-dialogue'
    issue_id: str = ''
    edit_instruction: str = Field(default='', description='Exact visible manual-action instruction; empty for a plan invitation. After the student states an actionable plan, a brief Try your plan, then select Review changes handoff may enable editing. Tool support may implement that plan; never execute an edit or silently supply the missing repair decision.')
    next_step: Literal['explain','clarify','revise','explore'] = 'explain'
    question_target: str = ''
    progress: Literal['progress','difficulty','uncertain','other'] = 'other'
    plan_mode: Literal['invite','provide'] = Field(default='invite', description='Use invite throughout Propose revision plan: ask for the student\'s own plan, or briefly hand execution back after their plan is actionable. Do not supply a new repair decision or edit list. Provide remains accepted for historical transport compatibility, not current Propose revision plan generation.')
    core_concepts_understood: list[str] = Field(default_factory=list, description='Complete current list of understood core_knowledge concept labels, using the exact provided labels. Retain previously established concepts unless the learner actually contradicts their meaning. No explanation or proof fields.')

    @model_validator(mode='before')
    @classmethod
    def retire_single_idea_controls(cls, value):
        # Read historical typed replies without treating their one-idea bool as
        # coverage of every essential concept. These fields stay out of schema.
        if isinstance(value, dict):
            value = dict(value)
            value.pop('core_idea_grasped', None)
            value.pop('core_understanding_kind', None)
        return value

class TutorRuntimeTurn(Strict):
    """One-call transport: feedback plus lightweight routing decisions."""
    feedback: TutorFeedback
    control: TutorControl

    def to_tutor_turn(self):
        """Adapt the new contract to the existing canvas/frontend turn shape."""
        return TutorTurn(content=self.feedback.text_feedback,
                         **self.feedback.visual_feedback.model_dump(),
                         **self.control.model_dump(exclude_unset=True))
