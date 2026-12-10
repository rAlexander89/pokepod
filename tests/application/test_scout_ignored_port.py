"""Issue 111: the scout writes down that an app ignores the port it was given, in the app note, with the fix."""
import json

from tests.application.test_scout import APP, Env, cand, scout


class IgnoresPort(Env):
    def start(self, command, tree):
        self.starts.append(command)
        return {"ok": False, "message": "the app did not start where it was told", "tail": "", "state": "other_port",
                "finding": {"kind": "other_port", "line": "The app ignored its port: it was given 4412 and listens on 4321",
                            "name": "4321"}}


def test_an_app_that_ignores_its_port_is_recorded_in_the_note_with_the_fix_and_the_next_candidate_is_tried(tmp_path):
    env = IgnoresPort(tmp_path, [cand("pnpm --filter link run dev --port {port}", docs=False),
                                 cand("pnpm --filter link run start --port {port}", docs=False)])
    s, notes = scout(tmp_path, env)
    s.run(APP)
    note = notes.get("/r", "link")
    [err] = [e for e in note["known_errors"] if e["kind"] == "other_port"][:1]
    assert err["name"] == "4321" and "quoted command" in err["fix"] and "ignored its port" in err["line"]
    assert len(env.starts) == 2  # not a thing for the person: the next candidate is tried
    assert "4321" in json.dumps(note) and "quoted command" in s.brief(APP["name"], "apps/link")
