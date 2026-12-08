"""The language of an article as an event Issue lists it (#469)."""

import pytest

from tasks.event_groups import language_code


@pytest.mark.parametrize(
    "value, expected",
    [
        ("fi", "fi"),
        (" EN ", "en"),
        ("zh-cn", "zh-cn"),
        ("pt-BR", "pt-br"),
        ("fil", "fil"),
        # What the article processor writes when no language could be told.
        ("xx", ""),
        ("", ""),
        (None, ""),
        (7, ""),
        (["fi"], ""),
        ("finnish language", ""),
        ("f", ""),
    ],
)
def test_a_language_is_a_lower_case_code_or_not_known(value, expected) -> None:
    assert language_code(value) == expected
