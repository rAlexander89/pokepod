"""The task brief carries the whole comment thread, and names the attachments agents cannot open."""

from pokepod.domain.execution import agent_run
from pokepod.domain.execution.agent_run import MAX_COMMENTS, KEEP_NEWEST, KEEP_OLDEST, attachments_named, brief


def detail(comments, description="make it", stage="in_refinement"):
    return {"ticket": {"key": "K-1", "summary": "add search", "jira_status": "In Dev", "stage": stage,
                       "description": description, "acceptance": ""}, "comments": list(comments)}


def c(i, author="ana", origin="jira", body=None, at=1_700_000_000):
    return {"author": author, "origin": origin, "body": body if body is not None else f"comment number {i}", "created_at": at + i * 60}


def test_every_comment_is_shown_oldest_first_with_author_source_and_date():
    text = brief(detail([c(1, "ana", "jira"), c(2, "dev", "agent"), c(3, "me", "user")]), "staff")
    lines = [l for l in text.splitlines() if l.startswith("- ")]
    assert lines[0].startswith("- ana (Jira, 2023-11-14 22:14 UTC): comment number 1")
    assert [l.split(" (")[0] for l in lines] == ["- ana", "- dev", "- me"] and "agent," in lines[1] and "user," in lines[2]
    assert "Comments, oldest first (3 in all):" in text


def test_a_long_thread_keeps_the_oldest_and_the_newest_whole_and_says_how_many_were_left_out():
    comments = [c(i, body=f"comment number {i}: " + "x" * 50) for i in range(30)]
    text = brief(detail(comments), "staff")
    kept = [l for l in text.splitlines() if l.startswith("- ")]
    assert len(kept) == KEEP_OLDEST + KEEP_NEWEST == 13
    assert all(f"comment number {i}:" in text for i in (0, 1, 2)) and all(f"comment number {i}:" in text for i in range(20, 30))
    assert "comment number 3:" not in text and "comment number 19:" not in text
    assert "[17 comments in between left out so this fits." in text and "(30 in all)" in text
    assert text.index("comment number 2:") < text.index("17 comments in between") < text.index("comment number 20:")
    assert all(l.endswith("x" * 50) for l in kept)                       # nothing cut mid-comment


def test_a_thread_at_the_limit_is_sent_whole():
    text = brief(detail([c(i) for i in range(MAX_COMMENTS)]), "staff")
    assert "left out" not in text and len([l for l in text.splitlines() if l.startswith("- ")]) == MAX_COMMENTS


def test_a_thread_too_big_in_text_is_trimmed_even_when_it_has_few_comments():
    comments = [c(i, body="y" * 4000) for i in range(15)]
    text = brief(detail(comments), "staff")
    assert "2 comments in between left out" in text and text.count("y" * 4000) == 13


def test_a_planning_role_sees_its_own_earlier_comments_and_a_reviewer_does_not():
    thread = [c(1, "staff", "agent", "my first plan"), c(2, "ana", "jira", "a hint"), c(3, "pr_review", "agent", "my verdict")]
    assert "my first plan" in brief(detail(thread), "staff") and "my first plan" in brief(detail(thread), "product")
    assert "my verdict" not in brief(detail(thread, stage="pr_open"), "pr_review") and "a hint" in brief(detail(thread), "pr_review")
    assert "my verdict" in brief(detail(thread), "triage") and "my verdict" in brief(detail(thread))


def test_attachments_named_in_the_description_or_comments_are_listed_for_the_agent():
    text = brief(detail([c(1, body="see [^transcript.pdf] and !screen.png|width=200!")],
                        description="Attached notes.txt and /secure/attachment/10042/error%20log.txt"), "staff")
    assert "Attachments this ticket names (you cannot open them" in text
    for name in ("notes.txt", "error%20log.txt", "transcript.pdf", "screen.png"):
        assert name in text


def test_no_attachments_means_no_attachments_line():
    assert "Attachments" not in brief(detail([c(1)]), "staff")


def test_attachment_names_are_found_once_in_order_and_plain_words_are_not_mistaken_for_files():
    assert attachments_named("see !a.png! then [^b.pdf] then !a.png!") == ["a.png", "b.pdf"]
    assert attachments_named("Attached the file", "no attachment here, version 1.2 shipped") == []
