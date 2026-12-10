"""The two pages: the drafts waiting, and one draft shown on its diff. Every word from outside is escaped."""

from __future__ import annotations

from html import escape

from . import rules

STYLE = """<style>
.prr table{border-collapse:collapse;width:100%;font:12px/1.5 ui-monospace,Menlo,monospace;table-layout:fixed}
.prr td{padding:0 6px;vertical-align:top;white-space:pre-wrap;overflow-wrap:anywhere}
.prr td.n{width:48px;text-align:right;opacity:.55;user-select:none}
.prr tr.add td{background:#e3f3e8}.prr tr.del td{background:#fbe6e6}.prr tr.at td{opacity:.6;padding-top:8px}
.prr .finding{border:1px solid #cfc6e6;border-radius:10px;padding:10px;margin:6px 0;background:#fff;font:13px/1.5 system-ui}
.prr textarea{width:100%;box-sizing:border-box;font:13px/1.5 system-ui;padding:8px}
.prr details{margin:0 0 12px}.prr summary{cursor:pointer;font-weight:600}
.prr .choose label{display:flex;align-items:center;gap:8px;margin:0 0 8px}
.prr .choose input{margin:0}
.plugin-page .prr form.inline{display:inline;background:none;border:0;box-shadow:none;padding:0;margin-left:12px}
.plugin-page .prr .finding textarea{min-height:0}
</style>"""


def _page(title: str, body: str) -> str:
    return f"<title>{escape(title)}</title><main><div class='prr'>{STYLE}{body}</div></main>"


def list_page(drafts: list[dict], *, status: str, problem: str, message: str, off: bool = False,
              tell_cost: bool = False) -> str:
    def row(d: dict) -> str:
        return (f"<li><a href='/pr-reviews/{d['id']}'>{escape(d['repo'])}#{d['number']}: {escape(d['title'])}</a>"
                f"<br><span class='muted'>by {escape(d['author'])} · {escape(rules.REASONS.get(d['reason'], d['reason']))}"
                f" · {escape(d['status'])}{': ' + escape(d['note']) if d['note'] else ''}</span></li>")

    waiting = [d for d in drafts if d["status"] == "pending"]
    others = [d for d in drafts if d["status"] != "pending"]
    body = (f"<div class='page-head'><div><h1>Pull request reviews</h1><p class='muted'>{escape(status)}</p></div></div>"
            + (f"<div class='callout' role='status'>{escape(message)}</div>" if message else "")
            + (f"<div class='callout'>{escape(problem)}</div>" if problem else "")
            + ("<div class='callout'>Turn reviews on to have drafts waiting here when you get to them. "
               "<a href='/settings#pull-request-reviews'>Turn them on</a></div>" if off else "")
            + ("<div class='callout'>Each draft spends your tokens and sends the pull request's diff, title and description "
               "to Claude. Nothing is posted until you press Post review. "
               "<a href='/settings#pull-request-reviews'>Turn reviews off</a>"
               "<form method='post' action='/pr-reviews/cost-seen' class='inline'><button>Got it</button></form></div>"
               if tell_cost else "")
            + "<form method='post' action='/pr-reviews/check'><button>Check now</button></form>"
            + "<h2>Waiting for you</h2>" + (f"<ul>{''.join(map(row, waiting))}</ul>" if waiting else "<p>Nothing yet.</p>")
            + (f"<h2>Earlier</h2><ul>{''.join(map(row, others))}</ul>" if others else ""))
    return _page("Pull request reviews", body)


def gone() -> str:
    return _page("Review not here", "<div class='page-head'><div><h1>This review is not here any more</h1>"
                 "<p class='muted'>The draft was removed. <a href='/pr-reviews'>See the reviews that are waiting</a></p></div></div>")


def _finding(i: int, f: dict, editable: bool) -> str:
    if not editable:
        return f"<div class='finding'><b>{'Blocking' if f['blocking'] else 'Non-blocking'}</b> {escape(f['body'])}</div>"
    return (f"<div class='finding'><label><input type='checkbox' name='keep_{i}' checked> Post this</label> "
            f"<select name='level_{i}' aria-label='Severity'>"
            f"<option value='blocking'{' selected' if f['blocking'] else ''}>Blocking</option>"
            f"<option value='non_blocking'{'' if f['blocking'] else ' selected'}>Non-blocking</option></select>"
            f"<textarea name='body_{i}' rows='3' aria-label='Comment'>{escape(f['body'])}</textarea></div>")


def draft_page(d: dict, message: str = "") -> str:
    editable = d["status"] == "pending"
    at: dict[tuple, list[int]] = {}
    for i, f in enumerate(d["findings"]):
        if f["placed"]:
            at.setdefault((f["path"], f["side"], f["line"]), []).append(i)

    files = []
    for f in d["files"]:
        rows, commented = [], False
        for kind, old, new, text in f["lines"]:
            if kind == "@":
                rows.append(f"<tr class='at'><td class='n'></td><td class='n'></td><td>{escape(text)}</td></tr>")
                continue
            style = {"+": "add", "-": "del"}.get(kind, "")
            rows.append(f"<tr class='{style}'><td class='n'>{old or ''}</td><td class='n'>{new or ''}</td>"
                        f"<td>{escape(kind)}{escape(text)}</td></tr>")
            key = (f["path"], "LEFT", old) if kind == "-" else (f["path"], "RIGHT", new)
            for i in at.get(key, []):
                commented = True
                rows.append(f"<tr><td colspan='3'>{_finding(i, d['findings'][i], editable)}</td></tr>")
        files.append(f"<details{' open' if commented else ''}><summary>{escape(f['path'])}</summary>"
                     f"<table><colgroup><col style='width:48px'><col style='width:48px'><col></colgroup>{''.join(rows)}</table></details>")

    loose = "".join(f"<p class='muted'>{escape(f['path'] or 'General')}</p>{_finding(i, f, editable)}"
                    for i, f in enumerate(d["findings"]) if not f["placed"])
    head = (f"<p><a href='/pr-reviews'>All reviews</a></p><div class='page-head'><div><h1>{escape(d['repo'])}#{d['number']}: "
            f"{escape(d['title'])}</h1><p class='muted'>by {escape(d['author'])} · commit {escape(d['head'][:8])} · "
            f"<a href='{escape(d['url'])}' target='_blank' rel='noopener'>Open on GitHub</a></p></div></div>"
            + (f"<div class='callout' role='status'>{escape(message)}</div>" if message else "")
            + (f"<div class='callout'>{escape(d['note'])}</div>" if d["note"] else ""))
    summary = (f"<h2>Summary</h2>" + (f"<textarea name='summary' rows='5' aria-label='Summary'>{escape(d['summary'])}</textarea>"
                                      if editable else f"<p>{escape(d['summary'])}</p>"))
    body = summary + (f"<h2>Comments without a line in the diff</h2>{loose}" if loose else "") + "<h2>Diff</h2>" + "".join(files)
    if not editable:
        posted = f" <a href='{escape(d['posted_url'])}'>See it on GitHub</a>" if d["posted_url"].startswith("https://") else ""
        return _page("Review", head + f"<p><b>{escape(d['status'].capitalize())}.</b>{posted}</p>" + body)
    choices = "".join(f"<label><input type='radio' name='verdict' value='{value}' required> {label}</label>"
                      for value, label in rules.VERDICTS.items())
    decide = (f"<h2>Your decision</h2><p class='muted'>The reviewer suggests: {rules.VERDICTS.get(d['verdict'], '')}. "
              "Nothing reaches GitHub until you post it.</p>"
              f"<p class='choose'>{choices}</p><button class='primary' name='action' value='post'>Post review</button> "
              "<button name='action' value='discard' formnovalidate>Discard</button>")
    return _page("Review", head + f"<form method='post' action='/pr-reviews/{d['id']}'>{body}{decide}</form>")
