"""The one reply box on a ticket: what the person can do with the words they type, and which choice fits.

Every way of saying "here is what to do next" (answer the agent, re-run QA, send the ticket back, clear the flag) is one
radio under one message box. Each choice keeps posting to the route it always had; only the page that sends it is shared.
"""

from __future__ import annotations

STAGE_MENU = (("in_dev", "Dev (rework the code)"), ("pr_open", "PR review (re-review the branch)"),
              ("ready_for_qa", "QA (run QA again)"))
QA_STAGES = ("ready_for_qa", "qa_approved", "ready_to_dispatch")


def _choice(id: str, label: str, explain: str, **more) -> dict:
    return {"id": id, "label": label, "explain": explain, "disabled": "", **more}


def reply_box(key: str, stage: str, *, flagged: bool, card: dict | None = None, rerun: dict | None = None,
              asked_by: str = "", seen: str = "", sendback: bool = True) -> dict | None:
    """{key, seen, choices, default, why, stages}; None when there is nothing to do with a message here.

    Re-run QA is offered where the Re-run QA control is (`rerun`, from rerun_control). Answer and Clear need a flag.
    Send back needs a stage to go back to."""
    stages = [(s, name) for s, name in STAGE_MENU if s != stage]  # `sendback=False`: the stage's own control is only Re-run
    choices = []
    if flagged:
        choices.append(_choice("answer", "Answer the agent and let it continue",
                               "Clears the flag. The agent runs again and reads this.", route="answer", field="answer",
                               required=True))
    if rerun:
        choices.append(_choice("rerun", "Re-run QA with this as the instruction",
                               "QA runs again on the current commit. The message is optional.", route="rerun/qa",
                               field="instruction", required=False, confirm=True,
                               confirm_title=f"Re-run QA on {key}?",
                               confirm_text="QA runs again on the current commit. No command of yours is added.",
                               confirm_label="Re-run QA", disabled=rerun["why_not"], build=rerun["build"]))
    if stages and sendback:
        choices.append(_choice("sendback", "Send the ticket back to an earlier stage with this as the reason",
                               "Moves it to the stage you pick, clears any flag, and the agent reads your reason. A reason is required.",
                               route="send-back", field="reason", required=True, confirm=True,
                               confirm_title=f"Send {key} back?",
                               confirm_text="The ticket moves to the stage you chose, its flags clear, and the agent reads your reason.",
                               confirm_label="Send back"))
    if flagged:
        choices.append(_choice("clear", "Clear the flag, no message",
                               "The agent runs again with no new information, and may stop here again.",
                               route="flag/clear", field="", required=False))
    if not choices:
        return None
    default, why = _default(choices, card, asked_by, flagged)
    return {"key": key, "seen": seen, "choices": choices, "default": default, "why": why, "stages": stages,
            "flagged": flagged}


def _default(choices: list[dict], card: dict | None, asked_by: str, flagged: bool) -> tuple[str, str]:
    """The choice that fits the flag, and one line saying why."""
    usable = {c["id"] for c in choices if not c["disabled"]}
    if not flagged:
        return choices[0]["id"], ""
    if card and card.get("kind") == "question":
        return "answer", "Default: answer, because the agent asked you a question."
    if "rerun" in usable and asked_by == "qa" and card and card.get("kind") == "stuck":
        return "rerun", "Default: re-run QA, because QA got stuck and may get past it with your instruction."
    return "answer", "Default: answer, so the agent reads what you know on its next run."
