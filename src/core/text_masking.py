"""Text helpers for the AI capabilities that send text to a provider (docs/ARCHITECTURE.md 17).

`mask` replaces links, e-mail addresses, IBANs, personal codes and phone numbers by placeholders
`⟦n⟧` before a text leaves the server, so the provider never sees them and a model can neither
change nor invent them; `unmask` puts them back. `numbers` is the multiset of digit groups outside
the placeholders, for the check that an answer kept every number of the source.

Pure functions: no I/O, no logging (their input is resident content).
"""

import re
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

OPEN, CLOSE = "⟦", "⟧"
PLACEHOLDER = re.compile(r"⟦(\d+)⟧")

# Every pattern stays linear on a long text without a match: one that opens with a repeated class
# starts only where a run of that class starts (the lookbehind), or repeats it a bounded number of
# times. Whatever `has_contact` finds, `mask` replaces in the source: otherwise an answer that only
# keeps the source would be refused.
_REST = r"[^\s<>\"'⟦⟧]"
# A link: with any scheme, without one ("//host"), or "www.".
_URL = re.compile(
    rf"(?:(?:(?<![a-z0-9+.-])[a-z][a-z0-9+.-]{{0,20}}:)?//|www\.){_REST}+", re.IGNORECASE
)
# The characters the sign-in accepts before the "@" (src/modules/auth/schemas.py). Replace with
# `sub_runs`, which also tries `_EMAIL_AT` right where an address ended (a second one may follow
# at once).
_LOCAL = r"\w.!#$%&'*+/=?^`{|}~-"
_EMAIL_AT = re.compile(rf"[{_LOCAL}]+@[\w-]+(?:\.[\w-]+)+")
_EMAIL = re.compile(rf"(?<![{_LOCAL}])" + _EMAIL_AT.pattern)
# A domain without a scheme ("domain.ee/pay"): `_is_host` tells it from a sentence without a space
# after its full stop. Groups: the label before the last dot, the last label, the path.
_HOST = re.compile(
    rf"(?<![\w.-])(?:[\w-]+\.)*([\w-]+)\.([^\W\d_]{{2,24}})(?![\w-])((?::\d+)?(?:[/?#]{_REST}*)?)"
)
_COMMON_TLDS = frozenset(
    {"com", "net", "org", "eu", "ee", "lv", "lt", "fi", "ru", "\u0440\u0444"}  # the last: .rf
)
# Spaces (no-break and thin ones come with text pasted from a page) and dashes inside a number.
_SPACE = r" \u00a0\u2009\u202f"
_DASH = r"\-\u2010\u2011\u2013"
# The country code in either case (a lower-case "ee38 2200 ..." is typed too). The groups in
# capitals or digits, so ordinary words after "ab12" are not an IBAN; a bank code of four letters
# ("lv80 bank 0000 ...") in either case when digits follow it.
_IBAN = re.compile(
    r"\b[A-Za-z]{2}\d{2}(?:"
    rf"[{_SPACE}{_DASH}]?[A-Za-z]{{4}}(?:[{_SPACE}{_DASH}]?\d{{4}}){{2,6}}"
    rf"(?:[{_SPACE}{_DASH}]?\d{{1,3}})?"
    rf"|(?:[{_SPACE}{_DASH}]?[A-Z0-9]{{4}}){{2,7}}(?:[{_SPACE}{_DASH}]?[A-Z0-9]{{1,3}})?)\b"
)
# A personal code or a phone written together with letters ("IK38501011234", "tel5551234"); one on
# its own is found as a phone.
_CODE = re.compile(rf"(?<![^\W_])[^\W\d_]+[_{_DASH}]?\d{{6}}[{_DASH}]?\d+\w*")
# A phone: an optional "+", then digits with spaces, dashes, dots, slashes or parentheses; at least
# 7 digits (checked in `_enough_digits`), so times, years and most amounts stay text.
_PHONE = re.compile(rf"(?<![\w+])\+?\(?\d[\d{_SPACE}{_DASH}()./]{{5,}}\d(?!\d)")
_MIN_PHONE_DIGITS = 7
# Links that open an app. Looked for last: in "Tel:+372 5555 1234" only the number is replaced.
_APP_LINK = re.compile(
    rf"\b(?:https?|mailto|tel|sms|callto|tg|skype|viber|whatsapp|javascript|data):{_REST}+",
    re.IGNORECASE,
)
_LINKS = (_URL, _HOST, _APP_LINK)
# The dates and decimals (meter values, hours, amounts) of a match are no digits of a phone. A
# source keeps only dates, and a decimal on its own: masking too much is safe (the placeholder
# check then protects the value), missing a phone sends it to the provider.
_DATE = re.compile(
    r"(?<!\d)(?:(?:19|20)\d{2}([./-])\d{1,2}\1\d{1,2}|\d{1,2}([./-])\d{1,2}\2(?:19|20)\d{2})(?!\d)"
)
_DECIMAL = re.compile(r"(?<!\d)\d{1,6}\.\d{1,3}(?!\d)")
_MONTH = re.compile(r"(?<!\d)\d{1,2}[./](?:19|20)\d{2}(?!\d)")
_RANGE = re.compile(r"[/\u2013]| - ")
# An answer is checked for added phones with more exceptions, so a model that writes hours, a range
# of years or an amount a little differently (a hyphen for a dash) is no false refusal; a number
# that was really added is found by the comparison of the numbers.
_YEARS_OR_AMOUNT = re.compile(
    rf"(?:19|20)\d{{2}} ?[{_DASH}/] ?(?:19|20)\d{{2}}|\d{{1,3}}(?:[{_SPACE}]\d{{3}})+"
)
_DIGITS = re.compile(r"\d+")
_TRAILING_PUNCTUATION = ".,;:!?)]}"


@dataclass(frozen=True)
class Masked:
    """The masked fields and what each placeholder stands for. The repr hides both."""

    fields: dict[str, str] = field(repr=False)
    originals: dict[str, str] = field(repr=False)  # "⟦1⟧" -> the original text


def mask(fields: Mapping[str, str]) -> Masked:
    """Replace links, e-mail addresses, IBANs, personal codes and phones in every field by
    numbered placeholders (one numbering over all fields). Brackets the user typed that look like
    ours become plain square brackets first, so a text cannot fake a placeholder."""
    originals: dict[str, str] = {}
    masked: dict[str, str] = {}

    def replace(match: re.Match[str]) -> str:
        found = match.group(0)
        if match.re is _HOST and not _is_host(match):
            return found
        if match.re in _LINKS:  # a sentence's full stop or bracket after a link is not the link
            stripped = found.rstrip(_TRAILING_PUNCTUATION)
            if stripped and stripped != found:
                return replace_text(stripped) + found[len(stripped) :]
        if match.re is _PHONE and not _may_be_phone(found):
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
        for pattern in (_HOST, _IBAN, _PHONE, _CODE, _APP_LINK):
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


def _is_host(match: re.Match[str]) -> bool:
    """A domain, not two sentences without a space ("Monday.Please"), an ordinal ("5.korrus") or
    an abbreviation ("e.g.this")."""
    label, last, path = match.groups()
    if last.lower() in _COMMON_TLDS:
        return True
    return (
        last.isascii()
        and (last.islower() or last.isupper() or bool(path))
        and has_letter(label)
        and (len(label) > 1 or bool(path))
    )


def _enough_digits(text: str) -> bool:
    return sum(ch.isdigit() for ch in text) >= _MIN_PHONE_DIGITS


def _may_be_phone(found: str) -> bool:
    """For a source: in doubt it is one."""
    rest = _DATE.sub(" ", found).strip()
    return _enough_digits(rest) and not _DECIMAL.fullmatch(rest)


def _is_added_phone(found: str) -> bool:
    """For an answer: in doubt it is none. Each side of a range or a slash counts on its own."""
    rest = found
    for pattern in (_DATE, _MONTH, _DECIMAL):
        rest = pattern.sub(" ", rest)
    parts = (part.strip() for part in _RANGE.split(rest))
    return any(_enough_digits(part) and not _YEARS_OR_AMOUNT.fullmatch(part) for part in parts)


def has_contact(text: str) -> bool:
    """Whether a text holds a link, an e-mail address, an IBAN, a personal code or a phone outside
    the placeholders. Every one of them in a source is masked, so a model's answer that has one
    added it (a prompt in the text can ask for a phishing link)."""
    text = PLACEHOLDER.sub("\n", text)  # no pattern joins what stands on both sides of it
    if any(pattern.search(text) for pattern in (_URL, _EMAIL, _IBAN, _CODE, _APP_LINK)):
        return True
    if any(_is_host(match) for match in _HOST.finditer(text)):
        return True
    return any(_is_added_phone(match.group(0)) for match in _PHONE.finditer(text))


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
