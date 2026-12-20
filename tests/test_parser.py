"""Tests for command parsing and date resolution."""

from datetime import date

import pytest

from app.models import CommandType
from app.parser import parse_command, parse_message, resolve_shift_date


def test_list_command():
    cmd = parse_command("查詢")
    assert cmd is not None
    assert cmd.type == CommandType.LIST
    assert cmd.days is None


def test_list_with_days():
    cmd = parse_command("查詢 7")
    assert cmd is not None
    assert cmd.type == CommandType.LIST
    assert cmd.days == 7
    assert cmd.person_name is None


def test_list_with_person():
    cmd = parse_command("查詢 Morris")
    assert cmd is not None
    assert cmd.type == CommandType.LIST
    assert cmd.person_name == "Morris"
    assert cmd.days is None


def test_list_person_and_days():
    c1 = parse_command("查詢 7 Morris")
    assert c1 is not None
    assert c1.days == 7 and c1.person_name == "Morris"
    c2 = parse_command("查詢 Morris 7")
    assert c2 is not None
    assert c2.days == 7 and c2.person_name == "Morris"
    c3 = parse_command("查詢 Mary Jane 14")
    assert c3 is not None
    assert c3.days == 14 and c3.person_name == "Mary Jane"


def test_list_specific_date():
    today = date(2026, 7, 20)
    cmd = parse_command("查詢 7/21", today=today)
    assert cmd is not None
    assert cmd.list_from == date(2026, 7, 21)
    assert cmd.list_to == date(2026, 7, 21)
    assert cmd.list_label is not None
    assert "7/21" in cmd.list_label


def test_list_date_with_person():
    today = date(2026, 7, 20)
    cmd = parse_command("查詢 7/22 Morris", today=today)
    assert cmd is not None
    assert cmd.list_from == date(2026, 7, 22)
    assert cmd.person_name == "Morris"


def test_list_this_and_next_week():
    # 2026-07-20 is Monday
    today = date(2026, 7, 20)
    this_w = parse_command("查詢 本週", today=today)
    assert this_w is not None
    assert this_w.list_from == date(2026, 7, 20)
    assert this_w.list_to == date(2026, 7, 26)
    assert this_w.list_label and "本週" in this_w.list_label

    next_w = parse_command("查詢 下週", today=today)
    assert next_w is not None
    assert next_w.list_from == date(2026, 7, 27)
    assert next_w.list_to == date(2026, 8, 2)

    # 本周 alias + person
    alias = parse_command("查詢 本周 Morris", today=today)
    assert alias is not None
    assert alias.person_name == "Morris"
    assert alias.list_from == date(2026, 7, 20)


def test_list_conflict_modes():
    with pytest.raises(ValueError, match="擇一"):
        parse_command("查詢 7 本週")


def test_list_this_and_next_month():
    today = date(2026, 7, 20)
    this_m = parse_command("查詢 本月", today=today)
    assert this_m is not None
    assert this_m.list_from == date(2026, 7, 1)
    assert this_m.list_to == date(2026, 7, 31)
    assert this_m.list_label and "本月" in this_m.list_label

    next_m = parse_command("查詢 下個月", today=today)
    assert next_m is not None
    assert next_m.list_from == date(2026, 8, 1)
    assert next_m.list_to == date(2026, 8, 31)

    alias = parse_command("查詢 下月 Morris", today=today)
    assert alias is not None
    assert alias.person_name == "Morris"
    assert alias.list_from == date(2026, 8, 1)


def test_list_days_invalid():
    with pytest.raises(ValueError, match="1 以上"):
        parse_command("查詢 0")
    with pytest.raises(ValueError, match="最多"):
        parse_command("查詢 999")


def test_help_commands():
    for text in ("說明", "help", "Help"):
        cmd = parse_command(text)
        assert cmd is not None
        assert cmd.type == CommandType.HELP


def test_add_self():
    today = date(2026, 7, 20)
    cmd = parse_command("7/21 9-13", today=today)
    assert cmd is not None
    assert cmd.type == CommandType.ADD
    assert cmd.shift_date == date(2026, 7, 21)
    assert cmd.start_hour == 9
    assert cmd.end_hour == 13
    assert cmd.person_name is None


def test_add_other():
    today = date(2026, 7, 20)
    cmd = parse_command("7/22 13-19 John", today=today)
    assert cmd is not None
    assert cmd.type == CommandType.ADD
    assert cmd.shift_date == date(2026, 7, 22)
    assert cmd.start_hour == 13
    assert cmd.end_hour == 19
    assert cmd.person_name == "John"


def test_cancel_self_and_other():
    today = date(2026, 7, 20)
    c1 = parse_command("取消 7/21 9-13", today=today)
    assert c1 is not None
    assert c1.type == CommandType.CANCEL
    assert c1.person_name is None

    c2 = parse_command("取消 7/22 13-19 John", today=today)
    assert c2 is not None
    assert c2.type == CommandType.CANCEL
    assert c2.person_name == "John"


def test_past_date_rolls_to_next_year():
    today = date(2026, 7, 21)
    assert resolve_shift_date(7, 20, today=today) == date(2027, 7, 20)
    assert resolve_shift_date(7, 21, today=today) == date(2026, 7, 21)


def test_invalid_hours():
    today = date(2026, 7, 20)
    with pytest.raises(ValueError, match="結束時間"):
        parse_command("7/21 13-9", today=today)
    with pytest.raises(ValueError, match="開始時間"):
        parse_command("7/21 25-26", today=today)


def test_non_command_returns_none():
    assert parse_command("今天吃什麼") is None
    assert parse_command("7/21") is None
    assert parse_command("") is None


def test_padded_and_name_with_spaces():
    today = date(2026, 1, 1)
    cmd = parse_command("07/05 09-18 Mary Jane", today=today)
    assert cmd is not None
    assert cmd.person_name == "Mary Jane"
    assert cmd.start_hour == 9
    assert cmd.end_hour == 18


def test_multi_line_add():
    today = date(2026, 7, 20)
    text = """7/21 9-12 Morris
7/22 9-21 Kelly
7/23 13-21 Annie"""
    result = parse_message(text, today=today)
    assert not result.ignore
    assert len(result.commands) == 3
    assert not result.line_errors
    assert result.commands[0].person_name == "Morris"
    assert result.commands[1].person_name == "Kelly"
    assert result.commands[2].person_name == "Annie"
    assert result.commands[0].start_hour == 9
    assert result.commands[0].end_hour == 12
    assert result.commands[1].end_hour == 21


def test_multi_line_partial_errors():
    today = date(2026, 7, 20)
    text = """7/21 9-12 Morris
not a command
7/22 13-9 Bad"""
    result = parse_message(text, today=today)
    assert len(result.commands) == 1
    assert len(result.line_errors) == 2


def test_multi_line_casual_chat_ignored():
    result = parse_message("hello\nworld")
    assert result.ignore


def test_multi_line_cancel():
    today = date(2026, 7, 20)
    text = """取消 7/21 9-12 Morris
取消 7/22 9-21 Kelly"""
    result = parse_message(text, today=today)
    assert len(result.commands) == 2
    assert all(c.type == CommandType.CANCEL for c in result.commands)


@pytest.mark.parametrize(
    "text",
    [
        "群組ID",
        "群組id",
        "群組Id",
        "群組iD",
        "  群組ID  ",
        "\t群組id\n",
        "　群組ID　",
        "groupid",
        "GROUPID",
        "GroupId",
        "group id",
        "Group ID",
        "GROUP ID",
        "  group id  ",
        "\n Group ID \t",
        "group   id",
    ],
)
def test_group_id_command_variants(text: str):
    cmd = parse_command(text)
    assert cmd is not None
    assert cmd.type == CommandType.GROUP_ID


def test_group_id_alone_message():
    result = parse_message("  群組id  ")
    assert not result.ignore
    assert len(result.commands) == 1
    assert result.commands[0].type == CommandType.GROUP_ID
    assert result.line_errors == []

    padded = parse_message("\n\n  Group ID  \n")
    assert len(padded.commands) == 1
    assert padded.commands[0].type == CommandType.GROUP_ID
    assert padded.line_errors == []


def test_group_id_is_not_a_partial_match():
    assert parse_command("群組ID查詢") is None
    assert parse_command("請給我群組ID") is None
    assert parse_command("group identity") is None
    assert parse_command("groups id") is None
    assert parse_message("群組ID謝謝").ignore


def test_group_id_does_not_steal_other_commands():
    translated = parse_command("翻譯 群組ID")
    assert translated is not None
    assert translated.type == CommandType.TRANSLATE
    listed = parse_command("查詢")
    assert listed is not None
    assert listed.type == CommandType.LIST


def test_group_id_mixed_into_multiline_is_unprocessed():
    today = date(2026, 7, 20)
    text = """7/21 9-12 Morris
群組ID
取消 7/22 9-21 Kelly
  group id  """
    result = parse_message(text, today=today)
    assert [c.type for c in result.commands] == [
        CommandType.ADD,
        CommandType.CANCEL,
    ]
    assert len(result.line_errors) == 2
    assert result.line_errors[0].line_no == 2
    assert result.line_errors[0].raw == "群組ID"
    assert result.line_errors[0].command is None
    assert result.line_errors[1].line_no == 4
    assert result.line_errors[1].raw == "group id"
    for err in result.line_errors:
        assert err.error is not None
        assert "單獨送出" in err.error
        assert "群組ID" in err.error
