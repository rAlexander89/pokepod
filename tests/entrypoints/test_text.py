"""The pure text helpers behind the Show more control and the ticket links."""
from pokepod.entrypoints.web.text import key_parts, preview


def test_keys_are_found_among_text_and_the_rest_stays_text():
    assert key_parts("Running ABC-1 dev") == [("Running ", False), ("ABC-1", True), (" dev", False)]
    assert [p for p, k in key_parts("ABC-1 and EITQ-22041: done") if k] == ["ABC-1", "EITQ-22041"]
    assert key_parts("nothing here") == [("nothing here", False)] and key_parts("") == []


def test_keys_next_to_punctuation_are_keys_and_keys_inside_words_are_not():
    assert [p for p, k in key_parts("(ABC-1), ABC-2. 'ABC-3'!") if k] == ["ABC-1", "ABC-2", "ABC-3"]
    assert not any(k for _, k in key_parts("fooABC-1 ABC-1x xABC-12 abc-1 A-1 ABC-"))


def test_a_message_with_markup_stays_text():
    parts = key_parts("<script>alert(1)</script> ABC-1")
    assert ("<script>alert(1)</script> ", False) in parts and ("ABC-1", True) in parts


def test_a_short_comment_is_shown_whole_with_no_control():
    assert preview("All good.") == {"text": "All good.", "more": False}


def test_a_long_comment_is_cut_on_a_word_and_ends_with_an_ellipsis():
    p = preview("word " * 100, limit=22)
    assert p["more"] and p["text"] == "word word word word…"
    p = preview("alpha beta gamma delta", limit=12)
    assert p["text"] == "alpha beta…"  # not "alpha beta ga…"


def test_a_comment_with_no_spaces_is_cut_hard():
    p = preview("x" * 300, limit=50)
    assert p == {"text": "x" * 50 + "…", "more": True}


def test_several_lines_are_joined_in_the_preview():
    assert preview("first line\nsecond line") == {"text": "first line second line", "more": False}


def test_leading_metadata_lines_are_skipped_and_there_is_more_to_show():
    p = preview("agent: pr_review\nissue: ABC-1\nThe gateway refused the approval.")
    assert p == {"text": "The gateway refused the approval.", "more": True}


def test_only_lowercase_identifier_keys_count_as_metadata():
    assert preview("Note: keep this\nbody")["text"] == "Note: keep this body"
    assert preview("See https://x.test\nbody")["text"] == "See https://x.test body"


def test_a_comment_of_only_metadata_shows_it():
    assert preview("agent: pr_review") == {"text": "agent: pr_review", "more": False}
