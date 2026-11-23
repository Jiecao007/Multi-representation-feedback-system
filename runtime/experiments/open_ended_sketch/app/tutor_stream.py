"""Extract only student-facing text from incomplete Tutor JSON.

Previews are provisional. They never contain reasoning, raw JSON or controls;
the existing complete-response validators still own final delivery and state.
"""
import jiter


class TutorTextPreview:
    def __init__(self, emit):
        self.emit, self.raw, self.last = emit, '', ''

    def feed(self, delta):
        self.raw += delta
        try:
            value = jiter.from_json(self.raw.encode('utf-8'), partial_mode='trailing-strings')
            text = value.get('feedback', {}).get('text_feedback')
        except (ValueError, AttributeError, UnicodeError):
            return
        if isinstance(text, str) and text and text != self.last and text.startswith(self.last):
            self.last = text
            self.emit(text)
