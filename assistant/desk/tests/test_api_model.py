"""A model outside this computer, from the desk (the app's Repl, `cerys`): what may be sent to it, and what never is.

A stand-in API server on this computer records what it gets. Cerys ADR-0034; the shared rules are tested in
scripts/test_api_models.py.
"""

import http.server
import json
import threading
import unittest
from unittest.mock import patch

import cerys
import config
import llm
import planner_tools
import session as session_mod

am = llm.api_models
KEY = "sk-desk-THE-SECRET-KEY-98765"          # made up; check_private: ok
OLD = "my dentist is called Zebulon"


class Server:
    def __init__(self):
        self.seen, self.status, self.replies = [], 200, []
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.seen.append({"auth": self.headers.get("Authorization"), "body": body})
                delta = outer.replies.pop(0) if outer.replies else {"content": "From far away."}
                if callable(delta):
                    delta = delta()
                data = (f"data: {json.dumps({'choices': [{'delta': delta}]})}\n\ndata: [DONE]\n\n" if outer.status == 200
                        else json.dumps({"error": {"message": f"bad {KEY}"}})).encode()
                self.send_response(outer.status)
                if outer.status == 307:
                    self.send_header("Location", outer.url + "/elsewhere")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *a):
                pass
        self.http = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.http.server_port}/v1"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def text(self):
        return json.dumps([s["body"] for s in self.seen])


class ApiModelTest(unittest.TestCase):
    def setUp(self):
        self.server = Server()
        self.addCleanup(self.server.http.shutdown)
        self.far = am.add("Far One", self.server.url, "big", KEY, tools=True, context=32000)["id"]
        self.addCleanup(am.remove, self.far)
        for name in ("MODEL", "CONVERSATION_FOR", "on_fresh_start", "MODE"):
            keep = getattr(cerys, name)
            self.addCleanup(setattr, cerys, name, keep)
        self.addCleanup(setattr, llm, "follow_api", llm.follow_api)
        self.addCleanup(cerys._forget_conversation)
        self.here = []
        for p in (patch.object(llm, "_chat_cerys", self.on_this_computer), patch.object(cerys, "NONINTERACTIVE", False),
                  patch.object(cerys.VOICE, "say", lambda _t: None), patch.object(cerys.time, "sleep", lambda _s: None)):
            p.start()
            self.addCleanup(p.stop)
        cerys._forget_conversation()
        cerys.MODEL = ("cerys", "here")
        cerys._set_mode("chat", quiet=True)
        self.events = []
        self.session = session_mod.CerysSession(project_context="")
        self.session.subscribe(self.events.append)
        self.addCleanup(self.session.close)

    def on_this_computer(self, messages, system, mid, think, schema, on_token, on_thinking, *, should_stop=None):
        self.here.append(json.dumps(messages) + system)
        return {"content": "Noted.", "tool_calls": [], "raw_tool_calls": [], "usage": {}, "model": ("cerys", mid)}

    def go_far(self):
        am.set_active(self.far)
        self.server.seen.clear()

    def test_a_switch_starts_a_clean_conversation(self):
        self.session.send(OLD)
        cerys.TASK_NOTES.append("Zebulon, 5 January")
        cerys.WORK_LOG.append("called Zebulon")
        cerys.SESSION_FOCUS = "find Zebulon"
        self.session.btw("who is Zebulon?")
        self.go_far()
        self.assertEqual(self.session.send("capital of Peru?"), "From far away.")
        self.assertIn("capital of Peru", self.server.text())
        self.assertNotIn("Zebulon", self.server.text())
        self.assertIn("fresh_start", [e["type"] for e in self.events])
        self.assertEqual(self.server.seen[0]["auth"], f"Bearer {KEY}")
        self.assertNotIn(KEY, json.dumps(self.events, default=str))
        self.session.send("and of Chile?")
        self.assertIn("capital of Peru", json.dumps(self.server.seen[-1]["body"]), "that conversation goes on")
        self.assertEqual(len(self.here), 2, "the model on this computer was not asked")

    def test_what_is_said_here_in_between_is_not_sent_either(self):
        self.go_far()
        self.session.send("hello")
        am.set_active(None)
        self.session.send(OLD)
        self.go_far()
        self.session.send("hello again")
        self.assertNotIn("Zebulon", self.server.text())

    def test_a_side_question_sends_nothing_old(self):
        self.session.send(OLD)
        self.go_far()
        self.session.btw("what is two plus two?", context=f"You: {OLD}")
        self.assertIn("two plus two", self.server.text())
        self.assertNotIn("Zebulon", self.server.text())

    def test_loading_or_resuming_an_old_conversation(self):
        for command in ("/load old.json", "/resume"):
            with self.subTest(command):
                self.go_far()
                self.session.send("hello")
                (cerys.CACHE_DIR / "old.json").write_text(json.dumps({"conversation": [{"role": "user", "content": OLD}]}))
                if command == "/resume":
                    cerys.WORK_LOG.append(OLD)
                    cerys._save_task_state()
                    cerys.WORK_LOG.clear()
                self.session.command(command)
                self.assertIn("Zebulon", json.dumps(cerys.conversation) + str(cerys.WORK_LOG), "it was loaded")
                self.session.send("go on")
                self.assertNotIn("Zebulon", self.server.text())

    def test_no_path_can_send_an_older_conversation(self):
        self.session.send(OLD)
        self.go_far()
        cerys._refresh_model()
        with self.assertRaisesRegex(llm.LLMError, "not started for"):
            llm.chat_with_fallback(cerys.conversation, "system", model=cerys.MODEL)
        self.session.command("/compact")
        self.assertEqual(self.server.seen, [])

    def test_a_switch_during_a_turn_waits_for_the_next_one(self):
        def switch_in_the_middle(*args, **kwargs):
            am.set_active(self.far)
            self.session.snapshot()                         # the cockpit asks for one every now and then
            return self.on_this_computer(*args, **kwargs)
        with patch.object(llm, "_chat_cerys", switch_in_the_middle):
            self.session.send(OLD)
        self.assertEqual(self.server.seen, [])
        self.assertEqual(self.session.snapshot()["model_title"], "Far One")

    def test_the_planner_is_closed(self):
        self.go_far()
        self.server.replies = [{"tool_calls": [{"index": 0, "id": "c1", "function": {"name": "planner_agenda", "arguments": "{}"}}]}]
        self.session.send("what is in my calendar?")
        self.assertIn("stays on this computer", self.server.text())

        def switch_back():                                  # she asks for the calendar just as the owner switches back
            am.set_active(None)
            self.session.snapshot()
            return {"tool_calls": [{"index": 0, "id": "c2", "function": {"name": "planner_agenda", "arguments": "{}"}}]}
        self.server.replies = [switch_back]
        self.session.send("and now?")
        last = self.server.seen[-1]["body"]["messages"][-1]
        self.assertEqual(last["role"], "tool")
        self.assertIn("stays on this computer", last["content"])
        self.assertNotIn("Zebulon", self.server.text())

    def test_a_model_that_really_runs_here_is_local(self):
        near = am.add("Near", self.server.url, "small", "", on_this_computer=True)["id"]
        self.addCleanup(am.remove, near)
        self.session.send(OLD)
        am.set_active(near)
        self.session.send("who is my dentist?")
        self.assertIn("Zebulon", self.server.text(), "its conversation goes on")
        self.assertTrue(self.session.snapshot()["local"])
        self.assertIsNone(planner_tools.closed())

    def test_the_snapshot_tells_the_truth(self):
        self.assertTrue(self.session.snapshot()["local"])
        self.go_far()
        snap = self.session.snapshot()
        self.assertEqual((snap["local"], snap["model"], snap["provider"], snap["context"]["limit"]), (False, self.far, "api", 32000))
        self.assertIn("leaves this PC", cerys.build_system_prompt("", True))

    def test_errors_never_fall_back_or_show_the_key(self):
        self.go_far()
        for status, words in ((500, "[key]"), (401, "refused the key"), (307, "somewhere else")):
            self.server.status = status
            self.server.seen.clear()
            with self.assertRaises(llm.LLMError) as caught:
                cerys._open_conversation()
                llm.chat_with_fallback([{"role": "user", "content": "x"}], "s", model=("api", self.far))
            self.assertIn(words, str(caught.exception))
            self.assertNotIn(KEY, str(caught.exception))
            self.assertEqual(len(self.server.seen), 1, "and a redirect is not followed")
        self.assertEqual(self.here, [])
        am.remove(self.far)
        self.assertEqual(cerys._refresh_model()[0], "cerys", "without its entry she is on this computer")

    def test_programs_and_headless_runs_stay_on_this_computer(self):
        self.go_far()
        self.session.send("hello")                          # so only the program rule can refuse, not the conversation rule
        self.server.seen.clear()
        llm.follow_api = False
        self.assertEqual(llm._current_model()[0], "cerys")
        with self.assertRaises(llm.LLMError):
            llm.chat([{"role": "user", "content": "x"}], "s", model=("api", self.far))
        self.assertEqual(self.server.seen, [])

    def test_every_request_is_in_the_network_log(self):
        self.go_far()
        with patch.object(am, "log") as log:
            self.session.send("hello")
        self.assertEqual(log.call_count, 1)
        entry, sent, ok = log.call_args.args[:3]
        self.assertEqual((entry["id"], ok), (self.far, True))
        self.assertGreater(sent, 100)

    def test_the_command_asks_each_time(self):
        asked = []
        refuse = llm.ModelSwitchError("needs consent", "Far One runs at example.org.")
        with patch.object(llm, "switch_model", side_effect=refuse) as switch, \
                patch.object(cerys, "_confirm", lambda text: asked.append(text) or False):
            self.session.command("/model 3")
        self.assertEqual(asked, ["Far One runs at example.org. Switch?"])
        self.assertEqual(switch.call_count, 1, "a no switches nothing")
        with patch.object(llm, "switch_model", side_effect=[refuse, {"changed": True, "model": self.far}]) as switch, \
                patch.object(cerys, "_confirm", lambda text: True):
            self.session.command("/model 3")
        self.assertTrue(switch.call_args.kwargs["agreed"])

    def test_only_its_own_key_is_sent(self):
        self.go_far()
        with patch("requests.sessions.get_netrc_auth", return_value=("other", "login")):
            self.session.send("hello")
        self.assertEqual(self.server.seen[0]["auth"], f"Bearer {KEY}")


if __name__ == "__main__":
    unittest.main()
