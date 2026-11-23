"""Intent and progress bookkeeping, without pedagogical delivery gates.

The Tutor owns move selection. Bare uncertainty is distinct from an incorrect
answer, while a typed help request alone is neither.
"""
import re

from runtime_context import legacy_context

ACKNOWLEDGMENT = re.compile(
    r'(?:yes|yeah|yep|right|correct|okay|ok|thanks|thank you|i agree|i think so|'
    r'是|是的|好的|好|嗯|对|明白了|谢谢)[.!?。！？，,\s]*', re.I)
BARE_UNCERTAINTY = re.compile(
    r"(?:i (?:still )?(?:do not|don['’]\s*t) (?:know|understand|remember)|"
    r"(?:still )?don['’]\s*t know|i(?:['’]m| am) (?:not sure|unsure)|"
    r'not sure|maybe|no idea|我(?:还是|仍然)?(?:不知道|不会|不懂))[.!?。！？，,\s]*', re.I)

NO_ANSWER = re.compile(
    r"(?:i(?:['’]m| am| feel) (?:still )?(?:not sure|unsure|stuck|confused)|"
    r"i (?:still )?(?:cannot|can['’]t|can not) (?:answer|work it out|figure it out)|"
    r"i (?:still )?(?:do not|don['’]t) know(?: (?:the answer|what to do))?|"
    r"我(?:还是|仍然)?(?:不确定|不知道|不会|不懂|答不出来|很困惑))[.!?。！？，,\s]*", re.I)
REQUEST_ONLY = re.compile(
    r"(?:i (?:need|want|would like) (?:a |some |another )?(?:hint|help|guidance|an explanation)|"
    r"(?:can|could|would) you (?:please )?(?:help|explain|show|tell|give)\b[^.!?;\n]*|"
    r"(?:can|could|may) i (?:please )?(?:have|get) (?:a |another )?hint|"
    r"please (?:help|explain|show|tell)\b[^.!?;\n]*|"
    r"(?:how|where) (?:do|can|should) i\b[^.!?;\n]*)[.!?。！？，,\s]*", re.I)
MIXED_ANSWER = re.compile(r"\b(?:i (?:think|believe|guess|know)|but|because|since)\b", re.I)
REVISION_REQUEST = re.compile(
    r"^\s*(?:please\s+)?(?:"
    r"(?:can|could|may)\s+i\s+(?:please\s+)?(?:revise|edit|change|redraw|draw)\b|"
    r"i\s+(?:want|need|would like)\s+to\s+(?:revise|edit|change|redraw|draw)\b|"
    r"i\s+need\s+(?:a\s+)?revision\b|"
    r"(?:begin|start)\s+(?:a\s+|my\s+|the\s+)?revision\b|"
    r"let\s+me\s+(?:revise|edit|change|redraw|draw)\b|"
    r"help\s+me\s+(?:revise|edit|change|redraw|draw)\b|"
    r"(?:我想|我要|我需要|让我|可以让我|我可以)(?:开始)?(?:修改|改图|修订|重画))", re.I)



def validate_move_selection(turn, context):
    """Compatibility hook: move selection does not reject teaching text."""
    return ''


def normalize_progress(turn, context):
    """Return counter metadata; never rewrite the visible reply or move choice."""
    view = legacy_context(context)
    interaction = view.get('interaction', {})
    message = view.get('student_message', '').strip()
    if not message or ACKNOWLEDGMENT.fullmatch(message):
        if turn.progress not in {'difficulty', 'uncertain'}:
            return turn.progress
        return 'other'
    request_only = REQUEST_ONLY.fullmatch(message) and not MIXED_ANSWER.search(message)
    affect = interaction.get('frustration_evidence', '').strip('.!?。！？，, ')
    if request_only or affect and message.strip('.!?。！？，, ') == affect:
        if turn.progress not in {'difficulty', 'uncertain'}:
            return turn.progress
        return 'other'
    if BARE_UNCERTAINTY.fullmatch(message) or NO_ANSWER.fullmatch(message):
        return 'uncertain'
    return turn.progress
