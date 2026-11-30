"""The text of a record that may be translated (docs/ARCHITECTURE.md 18, epic E15).

Returned by the read methods `translatable_*` of the modules that own user content
(communication, issues, governance), after their own visibility check, and consumed by module
translation. It lives in core so that the modules of the content do not depend on translation.
"""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class TranslatableText:
    """The translatable fields of one record, keyed by name ("title", "body", "description",
    "question:<id>", "option:<id>"), in the order of the record (each option right after its
    question); whether the caller wrote it. An empty field is "". The repr hides the texts: a
    repr can end up in a log."""

    fields: dict[str, str] = field(repr=False)
    is_own: bool
