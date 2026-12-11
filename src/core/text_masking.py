"""Text helpers for the AI capabilities that send text to a provider (docs/ARCHITECTURE.md 17).

`mask` replaces links, e-mail addresses, IBANs and phone numbers by placeholders `⟦n⟧` before a
text leaves the server, so the provider never sees them and a model can neither change nor
invent them; `unmask` puts them back. `numbers` is the multiset of digit groups outside the
placeholders, for the check that an answer kept every number of the source.

Pure functions: no I/O, no logging (their input is resident content).
"""

import re
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

OPEN, CLOSE = "⟦", "⟧"
PLACEHOLDER = re.compile(r"⟦(\d+)⟧")

# In order: a link may hold an "@" or digits, an IBAN is digits too, so links go first.
_URL = re.compile(r"(?:https?://|www\.)[^\s<>\"']+", re.IGNORECASE)
# Starts only where a run of local-part characters starts: a failed match never restarts inside
# the run, so a long text without an address stays linear. Replace with `sub_runs`, which also
# tries `_EMAIL_AT` right where an address ended (a second one may follow at once).
_EMAIL_AT = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_EMAIL = re.compile(r"(?<![\w.+-])" + _EMAIL_AT.pattern)
# The country code in either case (a lower-case "ee38 2200 ..." is typed too); the groups in
# capitals or digits, so ordinary words after "ab12" are not an IBAN.
_IBAN = re.compile(r"\b[A-Za-z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,3})?\b")
# A phone: an optional "+", then digits with spaces, dashes or parentheses; at least 7 digits
# (checked below), so dates, years, amounts and meter values stay text.
_PHONE = re.compile(r"(?<![\w+])\+?\(?\d[\d \-()]{5,}\d(?!\w)")
_MIN_PHONE_DIGITS = 7
# A source masks everything that may be a phone except a date: masking too much is safe (the
# placeholder check then protects the value), missing a phone sends it to the provider.
_DATE = re.compile(r"\d{4}-\d{1,2}-\d{1,2}|\d{1,2}-\d{1,2}-\d{4}")
# An answer is checked for added phones with more exceptions, so a model that writes a range of
# years or an amount a little differently (a hyphen for a dash) is no false refusal.
_NOT_AN_ADDED_PHONE = re.compile(
    rf"{_DATE.pattern}|(?:19|20)\d{{2}} ?- ?(?:19|20)\d{{2}}|\d{{1,3}}(?: \d{{3}})+"
)
_DIGITS = re.compile(r"\d+")
_TRAILING_PUNCTUATION = ".,;:!?)]}"


@dataclass(frozen=True)
class Masked:
    """The masked fields and what each placeholder stands for. The repr hides both."""

    fields: dict[str, str] = field(repr=False)
    originals: dict[str, str] = field(repr=False)  # "⟦1⟧" -> the original text


def mask(fields: Mapping[str, str]) -> Masked:
    """Replace links, e-mail addresses, IBANs and phones in every field by numbered placeholders
    (one numbering over all fields). Brackets the user typed that look like ours become plain
    square brackets first, so a text cannot fake a placeholder."""
    originals: dict[str, str] = {}
    masked: dict[str, str] = {}

    def replace(match: re.Match[str]) -> str:
        found = match.group(0)
        if match.re is _URL:  # a sentence's full stop or bracket after a link is not the link
            stripped = found.rstrip(_TRAILING_PUNCTUATION)
            if stripped != found:
                return replace_text(stripped) + found[len(stripped) :]
        if match.re is _PHONE and not _is_phone(found, _DATE):
            return found
        return replace_text(found)

    def replace_text(found: str) -> str:
        placeholder = f"{OPEN}{len(originals) + 1}{CLOSE}"
        originals[placeholder] = found
        return placeholder

    for key, text in fields.items():
        text = text.replace(OPEN, "[").replace(CLOSE, "]")
        text = _URL.sub(replace, text)
        text = sub_runs(_EMAIL, _EMAIL_AT, replace, text)
        for pattern in (_IBAN, _PHONE):
            text = pattern.sub(replace, text)
        masked[key] = text
    return Masked(fields=masked, originals=originals)


def sub_runs(
    pattern: re.Pattern[str],
    at: re.Pattern[str],
    replace: Callable[[re.Match[str]], str],
    text: str,
) -> str:
    """`pattern.sub(replace, text)` for a pattern that starts only where a run of its first
    class starts (a lookbehind), which keeps it linear on a long run. Right where a match ended
    the lookbehind refuses (the character before is part of the match), so `at`, the same
    pattern without it, is tried there once: an address that follows another at once
    ("a@b.ee+c@d.ee") is still found, as by the pattern without the lookbehind. Neither pattern
    may match an empty string."""
    parts: list[str] = []
    done = 0
    while (match := pattern.search(text, done)) is not None:
        while match is not None:
            parts += (text[done : match.start()], replace(match))
            if match.end() == done:  # an empty match: never loop on it
                raise ValueError("sub_runs needs patterns that never match an empty string")
            done = match.end()
            match = at.match(text, done)
    parts.append(text[done:])
    return "".join(parts)


def _is_phone(found: str, exceptions: re.Pattern[str]) -> bool:
    digits = sum(ch.isdigit() for ch in found)
    return digits >= _MIN_PHONE_DIGITS and not exceptions.fullmatch(found.strip())


def has_contact(text: str) -> bool:
    """Whether a text holds a link, an e-mail address, an IBAN or a phone outside the
    placeholders. Every one of them in a source is masked, so a model's answer that has one
    added it (a prompt in the text can ask for a phishing link)."""
    text = PLACEHOLDER.sub(" ", text)
    if _URL.search(text) or _EMAIL.search(text) or _IBAN.search(text):
        return True
    return any(_is_phone(match.group(0), _NOT_AN_ADDED_PHONE) for match in _PHONE.finditer(text))


def placeholders(text: str) -> Counter[str]:
    """The placeholders of a text, with how often each occurs."""
    return Counter(match.group(0) for match in PLACEHOLDER.finditer(text))


def unmask(text: str, originals: Mapping[str, str]) -> str:
    """Put the original of every known placeholder back; unknown ones stay as they are."""
    return PLACEHOLDER.sub(lambda match: originals.get(match.group(0), match.group(0)), text)


def numbers(text: str) -> Counter[str]:
    """The digit groups of a text outside the placeholders, with how often each occurs."""
    return Counter(_DIGITS.findall(PLACEHOLDER.sub(" ", text)))


def has_letter(text: str) -> bool:
    return any(ch.isalpha() for ch in text)
