"""The text helpers of the AI capabilities (docs/ARCHITECTURE.md 17): masking, numbers."""

import time

import pytest

from src.core.text_masking import has_contact, has_letter, mask, numbers, placeholders, unmask


def test_contacts_links_and_ibans_become_placeholders_and_come_back() -> None:
    fields = {
        "title": "Water off on Monday",
        "body": (
            "Call +372 5555 1234 or write to board@kyhistu.ee. Pay to EE38 2200 2210 2014 5685. "
            "Details: https://example.ee/notice?id=7."
        ),
    }
    masked = mask(fields)

    assert masked.fields["title"] == "Water off on Monday"
    body = masked.fields["body"]
    for secret in ("5555", "board@", "EE38", "example.ee"):
        assert secret not in body
    assert body.endswith("\u27e61\u27e7.")  # links first; the full stop after it stays text
    assert len(masked.originals) == 4
    assert unmask(body, masked.originals) == fields["body"]


@pytest.mark.parametrize(
    "text",
    [
        "On 2026-11-30 at 10:00",
        "On 30.11.2026 at 10.00, not 01/12/2026",
        "On 12.05.2026 18:00, 12.05.2026 - 15.05.2026",
        "Reading 1254.100 m3",
        "Apartment 14, entrance 2",
        "5 000",
        "Meet on Monday.Please come to the 5.korrus, e.g.this one",
    ],
)
def test_dates_amounts_and_short_numbers_stay_text(text: str) -> None:
    assert mask({"body": text}).fields["body"] == text


def test_brackets_typed_by_a_user_cannot_fake_a_placeholder() -> None:
    masked = mask({"body": "see ⟦1⟧ and mail a@b.ee"})

    assert masked.fields["body"] == "see [1] and mail ⟦1⟧"
    assert placeholders(masked.fields["body"]) == {"⟦1⟧": 1}


def test_one_numbering_over_all_fields() -> None:
    masked = mask({"a": "x@y.ee", "b": "z@w.ee"})

    assert masked.fields == {"a": "⟦1⟧", "b": "⟦2⟧"}


def test_numbers_ignore_the_placeholders() -> None:
    assert numbers("At 10:00, ⟦12⟧, 3 floors") == {"10": 1, "00": 1, "3": 1}


def test_unknown_placeholders_stay_as_they_are() -> None:
    assert unmask("⟦9⟧", {"⟦1⟧": "x"}) == "⟦9⟧"


def test_letters() -> None:
    assert has_letter("ok 1") and has_letter("\u0434\u0430")
    assert not has_letter("12:30 !!!")


@pytest.mark.parametrize(
    ("text", "contact"),
    [
        ("Write to \u27e61\u27e7 on Monday at 10:00", False),
        ("Pay at https://evil.example/pay", True),
        ("Or www.evil.example", True),
        ("Mail pay@evil.example", True),
        ("Call +372 5000 0000", True),
        ("IBAN ee38 2200 2210 2014 5685", True),
        ("On 2026-11-30, 3 floors, 1254.100 m3", False),
        ("In 2026-2027 the fund grows by 1 250 000 euros", False),
        ("ab12 more than this", False),
        ("Pay at //evil.example/pay", True),
        ("Open tg:resolve?domain=evil", True),
        ("Write mailto:someone", True),
        ("Call tel:112", True),
        ("Pay at evil.example", True),
        ("Pay at evil.Com or 1182.ee", True),
        ("Join t.me/evil", True),
        ("Code IK38501011234", True),
        ("On 12.05.2026 18:00, 12.05.2026-15.05.2026 or 12.05.2026 - 15.05.2026", False),
        ("On 12.05.2026 10:00-14:00, all of 01.01-31.12.2026", False),
        ("Readings 1254.100 / 1260.250, in 2026\u20132027", False),
        ("From 1250\u20131500 or 1 250\u20131 500 to 1 250 - 1 500 euros", False),
        ("For 05.2026-08.2026, 05/2026 - 08/2026, 2024/2025/2026", False),
        ("Apartments 101-110 / 201-210", False),
        ("Call 5123.4567", True),
        ("Call 12.05.2026 5123 4567", True),
        ("On 30.11.2026 10.00, open 10.00-12.00, for 1.250.000 or 1 250 000.00", False),
        ("Come on Monday.Please ring, 5.korrus, e.g.this", False),
        ("Tel:\u27e61\u27e7, see \u27e62\u27e7.", False),
    ],
)
def test_contacts_outside_the_placeholders(text: str, contact: bool) -> None:
    assert has_contact(text) is contact


def test_a_lower_case_iban_is_masked_and_many_placeholders_come_back() -> None:
    assert "2200" not in mask({"body": "ee38 2200 2210 2014 5685"}).fields["body"]
    assert unmask("\u27e612345\u27e7", {"\u27e612345\u27e7": "x"}) == "x"


@pytest.mark.parametrize(
    "phone",
    [
        "5123-4567",
        "512 345 678",
        "6 123 456",
        "+372 5555 1234",
        "5123.4567",
        "+372/5555/1234",
        "512.345.678",
        "5123-45-67",
        "+372\u00a05555\u00a01234",
        "5123\u20114567",
        "5123\u20134567",
    ],
)
def test_phones_of_every_usual_form_are_masked(phone: str) -> None:
    masked = mask({"body": f"Helista {phone} palun"})
    assert masked.fields["body"] == "Helista \u27e61\u27e7 palun"


@pytest.mark.parametrize(
    "secret",
    [
        "lv80 bank 0000 4351 9500 1",
        "EE38-2200-2210-2014-5685",
        "IK38501011234",
        "PK120380-12345",
        "tel55512345",
        "nr_38501011234",
        "EE38\u00a02200\u00a02210\u00a02014\u00a05685",
        "o'neil/board@kyhistu.ee",
        "//example.ee/x",
        "minu.kyhistu.ee/teated?id=7",
        "tg:resolve?domain=kyhistu",
        "tel:112",
    ],
)
def test_other_forms_of_contacts_and_codes_are_masked_whole(secret: str) -> None:
    masked = mask({"body": f"Vaata {secret} palun."})

    assert masked.fields["body"] == "Vaata \u27e61\u27e7 palun."
    assert unmask(masked.fields["body"], masked.originals) == f"Vaata {secret} palun."


@pytest.mark.parametrize("text", ["5551234.10.mail", "5123 4567kell 10", "38501011234a"])
def test_a_phone_is_found_without_a_space_after_it(text: str) -> None:
    assert "4567" not in (found := mask({"body": text}).fields["body"]) and "1234" not in found


def test_a_label_before_a_phone_stays_to_be_translated() -> None:
    assert mask({"body": "Tel:+372 5555 1234"}).fields["body"] == "Tel:\u27e61\u27e7"


@pytest.mark.parametrize(
    "text",
    [
        "Tel:112, tel:5123 456, //x, a//b, www.x, domain.ee/a, x.y/z, IK38501011234, a@b.ee.",
        "ee38 2200 2210 2014 5685 / 5123.4567 / 12/2026-34567 / mailto:x / data:, / t.me/abc",
        "Koosolek 12.05.2026 https://meet.ee/abc 18.00, tasu 125.00 a@b.ee 31.12.2026",
        "http://1.2.3.4:80/a b.ee:8080/c 01.12.2026-05.12.2026 10.00-12.00 +1/2/3/4/5/6/7",
    ],
)
def test_nothing_the_answer_check_refuses_is_left_in_a_masked_source(text: str) -> None:
    """Otherwise an answer that keeps the source as it is would be refused."""
    assert not has_contact(mask({"body": text}).fields["body"])


@pytest.mark.parametrize(
    "run",
    ["a", "a.", "1", "a@", "a-b", "1.", "1 ", "1(", "/", "a:", "a/", "//", "a1", "ab.", "123 "],
    ids=repr,
)
def test_masking_a_long_text_without_an_address_stays_linear(run: str) -> None:
    # Texts of up to 12 000 characters are masked before the AI (audit RT-15).
    text = (run * 12_000)[:12_000]
    started = time.perf_counter()
    mask({"body": text})
    has_contact(text)
    assert time.perf_counter() - started < 0.1


def test_an_address_right_after_another_is_masked_too() -> None:
    masked = mask({"body": "a@b.com+c@d.com"})

    assert masked.fields["body"] == "\u27e61\u27e7\u27e62\u27e7"
    assert unmask(masked.fields["body"], masked.originals) == "a@b.com+c@d.com"
