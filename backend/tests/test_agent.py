"""Phase 5: tool-calling answers. The LLM is faked so each situation can be forced; the app, the transcripts and the tools are real."""
import json, unittest
import app as appmod, llm, agent

PART = "PART-01-3d452006"
OTHER = "Your-Unique-Calling-Overcom-qK3JBtUnvBo-740e5b80"


def tool_call(name, args, cid="c1"):
    return {"role": "assistant", "content": None, "tool_calls": [{"id": cid, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}


class Agent(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.real = llm.chat; cls.c = appmod.app.test_client()
    @classmethod
    def tearDownClass(cls): llm.chat = cls.real
    def setUp(self): self.calls = []; self.script = []
    def fake(self):
        def chat(messages, **kw):
            self.calls.append({"messages": [dict(m) for m in messages], "tools": kw.get("tools")})
            if not kw.get("tools"):
                return "Final answer.", "fake"        # a call without tools is always the plain answer
            return (self.script.pop(0) if self.script else {"role": "assistant", "content": "Final answer."}), "fake"
        llm.chat = chat
    def ask(self, q="which World Bank program reached 11,932 MSMEs", **extra):
        self.fake(); return self.c.post("/ask", json={"video_id": PART, "question": q, **extra})

    def test_default_is_the_normal_path_without_tools(self):
        j = self.ask().get_json()
        self.assertTrue(all(c["tools"] is None for c in self.calls)); self.assertNotIn("tools", j["retrieval"])
    def test_model_uses_a_tool_then_answers_and_its_passages_become_sources(self):
        self.script = [tool_call("get_transcript", {"start": "00:30:00", "end": "00:31:00"}), {"role": "assistant", "content": "It was said at 30 minutes."}]
        j = self.ask(agent=True).get_json()
        self.assertEqual(j["answer"], "It was said at 30 minutes."); self.assertEqual(len(self.calls), 2)
        self.assertEqual(j["retrieval"]["tools"], [{"tool": "get_transcript", "args": {"start": "00:30:00", "end": "00:31:00"}}])
        self.assertTrue(any(1800 <= s["start_sec"] < 1860 for s in j["sources"]))                  # the tool's passage is shown as a source
        self.assertEqual([m["role"] for m in self.calls[1]["messages"][-2:]], ["assistant", "tool"])   # the tool result went back to the model
        self.assertEqual(self.calls[1]["messages"][-1]["tool_call_id"], "c1")
    def test_the_model_cannot_read_another_video(self):
        self.script = [tool_call("search_video", {"video_id": OTHER, "query": "calling purpose"}), {"role": "assistant", "content": "ok"}]
        j = self.ask(agent=True).get_json()
        tool_result = json.loads(self.calls[1]["messages"][-1]["content"])
        self.assertEqual(tool_result["video_id"], PART)                                              # its video_id was ignored
        self.assertNotIn("video_id", j["retrieval"]["tools"][0]["args"])
    def test_unknown_tool_and_bad_arguments_are_answered_with_an_error_the_model_can_read(self):
        self.script = [tool_call("delete_everything", {}), tool_call("get_transcript", {"start": "bad", "end": "x"}, "c2"), {"role": "assistant", "content": "Done."}]
        j = self.ask(agent=True).get_json()
        self.assertEqual(j["answer"], "Done."); self.assertIn("Unknown tool", self.calls[1]["messages"][-1]["content"]); self.assertIn("error", self.calls[2]["messages"][-1]["content"])
    def test_a_model_that_never_stops_calling_tools_is_cut_off(self):
        self.script = [tool_call("get_summary", {}, f"c{i}") for i in range(10)]
        j = self.ask(agent=True).get_json()
        self.assertEqual(len(self.calls), agent.MAX_STEPS + 1); self.assertIsNone(self.calls[-1]["tools"]); self.assertEqual(j["answer"], "Final answer.")
    def test_huge_tool_results_are_cut(self):
        self.assertLessEqual(len(agent._clip({"x": "y" * 50000})), agent.MAX_RESULT_CHARS + 100)
        big = {"video_id": "v", "passages": [{"start_sec": i, "text": "word " * 200} for i in range(40)]}
        out = json.loads(agent._clip(big))                                                           # still valid JSON, not cut mid-word
        self.assertTrue(out["truncated"]); self.assertEqual(out["passages"][0]["start_sec"], 0); self.assertLess(len(out["passages"]), 40)
        self.assertLessEqual(len(agent._clip(big)), agent.MAX_RESULT_CHARS + 300)
    def test_broken_tool_route_falls_back_to_the_normal_answer(self):
        real = agent.run; agent.run = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))
        try: j = self.ask(agent=True).get_json()
        finally: agent.run = real
        self.assertEqual(j["answer"], "Final answer."); self.assertNotIn("tools", j["retrieval"])
    def test_provider_down_is_still_a_clean_error(self):
        def boom(*a, **k): raise llm.LLMError("The LLM provider is busy right now (503).", status=503)
        llm.chat = boom; r = self.c.post("/ask", json={"video_id": PART, "question": "what happend in the first 10 mins", "agent": True})
        self.assertEqual(r.status_code, 503)
    def test_switch_in_env_turns_it_on_for_everything(self):
        import os; os.environ["TOOL_ANSWERS"] = "1"
        try: self.ask(); self.assertTrue(self.calls[0]["tools"])
        finally: os.environ.pop("TOOL_ANSWERS")

if __name__ == "__main__":
    unittest.main()
