"""Parsing of STAFF, MENU, YES/NO and numbered replies (FR-04)."""

import pytest

from whatsapp_ai.orchestration.conversation_graph.text_commands import (
    Command,
    Confirmation,
    parse_command,
    parse_confirmation,
    parse_menu_number,
)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("STAFF", Command.STAFF),
        ("staff.", Command.STAFF),
        ("  Menu!! ", Command.MENU),
        ("ＭＥＮＵ", Command.MENU),
        ("talk to staff", None),
        ("menus", None),
    ],
)
def test_command_parsing(text: str, expected: Command | None) -> None:
    assert parse_command(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("YES", Confirmation.YES),
        ("yes!", Confirmation.YES),
        ("はい", Confirmation.YES),
        ("ไม่", Confirmation.NO),
        ("No.", Confirmation.NO),
        ("yes please book it", None),
        ("Ya", Confirmation.YES),
        ("tidak", Confirmation.NO),
        ("oo", Confirmation.YES),
        ("Hindi.", Confirmation.NO),
        ("OK", Confirmation.YES),
        ("yeah!", Confirmation.YES),
        ("Sure", Confirmation.YES),
        ("nope", Confirmation.NO),
    ],
)
def test_confirmation_parsing(text: str, expected: Confirmation | None) -> None:
    assert parse_confirmation(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1", 1),
        ("12", 12),
        ("3.", 3),
        ("๓", 3),
        ("３", 3),
        ("0", None),
        ("123", None),
        ("1 please", None),
        ("one", None),
    ],
)
def test_menu_number_parsing(text: str, expected: int | None) -> None:
    assert parse_menu_number(text) == expected
