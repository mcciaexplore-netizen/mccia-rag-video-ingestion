"""Structured answers: constant Slot 1 and schema, field order, anchor verification, Markdown rendering and storage, and every fallback.
Real Flask app and the real search index of the sample video; the model is replaced by a fake; temporary database."""
import json, os, tempfile, unittest
from unittest import mock
os.environ["CHAT_DB"] = os.path.join(tempfile.mkdtemp(), "struct.db")
import app as appmod, db, llm, structured as st

VID = "PART-01-3d452006"
ME = {"X-Client-Id": "browser-struct-01"}


def good_reply(anchors=("C1", "C99", "C1"), insufficient=False, direct="The **talk is about** growth."):
    return json.dumps({"plan": ["a", "b"], "insufficient_context": insufficient, "direct_answer": direct,
                       "sections": [{"heading": "Key points", "format": "bullets", "items": ["first idea", "second idea"]},
                                    {"heading": "How to", "format": "steps", "items": ["do this", "then that"]},
                                    {"heading": "Context", "format": "paragraph", "items": ["A short paragraph."]}],
                       "cited_anchors": list(anchors)})


class Pure(unittest.TestCase):
    # 1 -----------------------------------------------------------------------------------------------------------------
    def test_slot1_and_schema_identical_for_any_user_thread_and_turn(self):
        def system(user, thread, q):
            return llm.build_messages(q, [], [], excerpts=f"[C1] (source=f, chunk_id=v@1) text {user}{thread}", system_extra=st.STATIC_SLOT_1_SYSTEM_BLOCK)[0]["content"]
        a, b, c = system("u1", "t1", "first"), system("u2", "t9", "second"), system("u1", "t1", "third turn")
        self.assertEqual(a.encode(), b.encode()); self.assertEqual(a.encode(), c.encode())
        for forbidden in ("u1", "u2", "t1", "t9"):
            self.assertNotIn(f"chunk_id={forbidden}", a)
        self.assertEqual(st.schema_bytes(True), st.schema_bytes(True)); self.assertEqual(st.schema_bytes(False), st.schema_bytes(False))
        self.assertEqual(st.response_format(True)["json_schema"]["schema"], st.json_schema(True))

    # 2 -----------------------------------------------------------------------------------------------------------------
    def test_property_order_in_schema(self):
        no_plan, plan = list(st.json_schema(False)["properties"]), list(st.json_schema(True)["properties"])
        self.assertEqual(no_plan, ["insufficient_context", "direct_answer", "sections", "cited_anchors"])
        self.assertEqual(plan[0], "plan"); self.assertEqual(plan[1:], no_plan)
        self.assertLess(plan.index("direct_answer"), plan.index("sections")); self.assertLess(plan.index("sections"), plan.index("cited_anchors"))
        text = st.schema_bytes(True); self.assertLess(text.index('"direct_answer"'), text.index('"sections"')); self.assertLess(text.index('"sections"'), text.index('"cited_anchors"'))
        self.assertTrue(st.json_schema(True)["additionalProperties"] is False and "$ref" not in text and "$defs" not in text)

    def test_reasoning_models_get_the_schema_without_plan(self):
        self.assertTrue(st.is_reasoning_model("openai/gpt-oss-20b")); self.assertFalse(st.is_reasoning_model("gemini-3.5-flash-lite"))

    # 3 -----------------------------------------------------------------------------------------------------------------
    def test_unknown_and_repeated_anchors_are_stripped_everywhere(self):
        refs = {"C1": st.ChunkRef("v@10", "x" * 400, "talk.mp4"), "C2": st.ChunkRef("v@20", "second", "talk.mp4")}
        before = st.METRICS["dropped_anchors"]
        turn = st.finalize_structured_response(st.parse(good_reply(("C1", "C99", "C1", "[C2]")), True), refs)
        self.assertEqual(turn.cited_chunk_ids, ["v@10", "v@20"]); self.assertEqual(turn.dropped_anchors, ["C99"])
        self.assertEqual(list(turn.cited_snippets), ["v@10", "v@20"]); self.assertEqual(len(turn.cited_snippets["v@10"]), 240)
        self.assertIn("### Sources\n* [C1] talk.mp4\n* [C2] talk.mp4", turn.markdown); self.assertNotIn("C99", turn.markdown)
        self.assertEqual(st.METRICS["dropped_anchors"], before + 1)
        md = turn.markdown
        self.assertTrue(md.startswith("The **talk is about** growth."))
        self.assertLess(md.index("### Key points"), md.index("### How to")); self.assertLess(md.index("### How to"), md.index("### Sources"))
        self.assertIn("* first idea\n* second idea", md); self.assertIn("1. do this\n2. then that", md); self.assertIn("### Context\nA short paragraph.", md)

    # 4 (pure part) -----------------------------------------------------------------------------------------------------
    def test_insufficient_context_clears_citations_and_renders_fallback(self):
        refs = {"C1": st.ChunkRef("v@10", "t", "talk.mp4")}
        reply = good_reply(("C1",), insufficient=True, direct="I could not find this in the video. The budget is not mentioned.")
        turn = st.finalize_structured_response(st.parse(reply, True), refs)
        self.assertTrue(turn.insufficient); self.assertEqual(turn.cited_chunk_ids, []); self.assertEqual(turn.cited_snippets, {})
        self.assertNotIn("### Sources", turn.markdown); self.assertTrue(turn.markdown.startswith("I could not find this in the video."))
        self.assertFalse(turn.markdown.lstrip().startswith("{"))

    def test_parse_repairs_fences_and_rejects_garbage(self):
        fenced = "```json\n" + json.dumps({"direct_answer": "Short.", "sections": [{"heading": "H", "items": ["i"]}]}) + "\n```"
        p = st.parse(fenced, False); self.assertEqual(p.direct_answer, "Short."); self.assertEqual(p.sections[0].format, "paragraph"); self.assertEqual(p.cited_anchors, [])
        for bad in ("not json", "[1,2]", json.dumps({"sections": []}), json.dumps({"direct_answer": "  "})):
            with self.assertRaises(st.StructuredFallback): st.parse(bad, False)

    def test_anchor_tags_cover_passages_and_recalled_turns(self):
        chunks = [{"text": "alpha", "start": "00:00:01", "end": "00:00:09", "start_sec": 1, "lines": True}, {"text": "beta", "start": "a", "end": "b", "start_sec": 5, "video_id": "v2", "video_title": "Other"}]
        text, refs = st.tag_passages(chunks, "v1", "main.mp4", [{"seq": 7, "content": "my code is ZB-9917"}], "thread-1")
        self.assertEqual(list(refs), ["C1", "C2", "C3"])
        self.assertIn("[C1] (source=main.mp4, chunk_id=v1@1) alpha", text); self.assertIn("[C2] (source=Other, chunk_id=v2@5)", text)
        self.assertEqual(refs["C3"].chunk_id, "thread-1#msg7"); self.assertIn("ZB-9917", text)


class Flow(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"STRUCTURED_ANSWERS": "1"}); self.env.start()
        self.calls = []
        self.real, llm.chat = llm.chat, self.fake
        self.c = appmod.app.test_client(); self.mode = "good"

    def tearDown(self):
        llm.chat = self.real; self.env.stop()

    def fake(self, messages, **kw):
        self.calls.append(kw)
        if self.mode == "good": return good_reply(("C1", "C99")), "fake"
        if self.mode == "insufficient": return good_reply((), insufficient=True, direct="I could not find this in the video. Nothing about it."), "fake"
        if self.mode == "plain": return "Just a plain sentence.\n- one\n- two", "fake"
        if self.mode == "rejected" and kw.get("response_format"): raise llm.LLMError("LLM provider error 400. response_format is not supported", status=502)
        if self.mode == "rejected": return "Plain after rejection.", "fake"
        if self.mode == "ratelimit": raise llm.LLMError("Free-tier rate limit reached.", status=429)

    def ask(self, q, conv, path="/ask"):
        return self.c.post(path, headers=ME, json={"video_id": VID, "question": q, "conversation_id": conv})

    def stored(self, conv):
        return db.query("SELECT role, content, meta_json FROM messages WHERE conversation_id = ? ORDER BY seq", (conv,))

    def test_good_answer_is_stored_as_markdown_with_verified_citations(self):
        r = self.ask("what is the talk about and who speaks", "conv-struct-0001"); j = r.get_json()
        self.assertEqual(r.status_code, 200); self.assertEqual(j["format"], "md"); self.assertTrue(j["answer"].startswith("The **talk is about** growth."))
        self.assertTrue(self.calls[-1]["response_format"]["json_schema"]["strict"]); self.assertLessEqual(self.calls[-1]["temperature"], 0.2)
        bot = self.stored("conv-struct-0001")[-1]; meta = json.loads(bot["meta_json"])
        self.assertEqual(bot["content"], j["answer"]); self.assertFalse(bot["content"].lstrip().startswith("{"))
        self.assertEqual(meta["format"], "md"); self.assertEqual(len(meta["cited_chunk_ids"]), 1); self.assertNotIn("C99", json.dumps(meta))
        self.assertEqual(list(meta["cited_snippets"]), meta["cited_chunk_ids"])
        got = self.c.get("/api/conversations/conv-struct-0001", headers=ME).get_json()
        self.assertEqual(got["messages"][-1]["format"], "md")

    def test_insufficient_context_is_stored_as_markdown_without_citations(self):
        self.mode = "insufficient"
        j = self.ask("tell me the secret budget", "conv-struct-0002").get_json()
        meta = json.loads(self.stored("conv-struct-0002")[-1]["meta_json"])
        self.assertEqual(meta["cited_chunk_ids"], []); self.assertNotIn("### Sources", j["answer"]); self.assertTrue(j["answer"].startswith("I could not find this in the video."))
        self.assertGreaterEqual(len(self.calls), 2)  # a "not found" answer still triggers the wider second search, as before

    def test_fallback_when_reply_is_not_json(self):
        self.mode = "plain"
        j = self.ask("what is the talk about", "conv-struct-0003").get_json()
        self.assertNotIn("format", j); self.assertIn("Just a plain sentence.", j["answer"])
        self.assertNotIn("format", json.loads(self.stored("conv-struct-0003")[-1]["meta_json"]))

    def test_fallback_when_provider_rejects_the_schema(self):
        self.mode = "rejected"
        r = self.ask("what is the talk about", "conv-struct-0004"); self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["answer"], "Plain after rejection."); self.assertTrue(self.calls[0]["response_format"] and not self.calls[1].get("response_format"))

    def test_rate_limit_is_reported_not_retried(self):
        self.mode = "ratelimit"
        r = self.ask("what is the talk about", "conv-struct-0005"); self.assertEqual(r.status_code, 429); self.assertEqual(len(self.calls), 1)

    def test_switched_off_uses_the_old_path(self):
        with mock.patch.dict(os.environ, {"STRUCTURED_ANSWERS": "0"}):
            self.mode = "plain"; j = self.ask("what is the talk about", "conv-struct-0006").get_json()
        self.assertNotIn("format", j); self.assertFalse(self.calls[-1].get("response_format"))

    def test_stream_sends_the_checked_answer_in_one_piece(self):
        r = self.ask("what is the talk about", "conv-struct-0007", "/ask/stream"); body = r.get_data(as_text=True)
        self.assertEqual(body.count("event: token"), 1); self.assertIn("event: done", body)
        done = json.loads(body.split("event: done\ndata: ")[1].split("\n\n")[0]); self.assertEqual(done["format"], "md"); self.assertNotIn("C99", done["answer"])


if __name__ == "__main__":
    unittest.main()
