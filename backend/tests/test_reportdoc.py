"""Internal Report: the Word file, the chat -> report step, and the routes. The AI model is replaced by a fake (no network); temporary database."""
import io, json, os, tempfile, unittest, zipfile
import xml.dom.minidom as minidom
from unittest import mock
os.environ["MCCIA_TESTING"] = "1"
os.environ["CHAT_DB"] = os.path.join(tempfile.mkdtemp(), "report.db")
os.environ["REPORTS_DIR"] = tempfile.mkdtemp()
import app as appmod, reportdoc, reportgen, llm

PW = "correct horse 42"
REPORT = {"title": "Board review \u2013 Q4 & <more> \U0001F600", "subtitle": "Summary of the chat", "meta": [["Video", "Board review"], ["Date", "28 Dec 2026"]],
          "sections": [{"heading": "Summary", "blocks": ["Plain **bold** text.", {"type": "bullets", "items": ["one", "two **x**"]},
                                                         {"type": "numbered", "items": ["first", "second"]}, {"type": "numbered", "items": ["again"]},
                                                         {"type": "quote", "text": "said at [00:12:30]"}, {"type": "callout", "text": "Key point"}]},
                       {"heading": "Details", "blocks": [{"type": "h2", "text": "Sub"}, "More text."]}], "footer": "Made by MCCIA"}


class Docx(unittest.TestCase):
    def build(self, report=REPORT):
        rep = reportdoc.normalize(report); data = reportdoc.build_docx(rep); return rep, data, zipfile.ZipFile(io.BytesIO(data))
    def test_is_a_valid_package_with_well_formed_parts(self):
        _, data, z = self.build(); self.assertEqual(data[:2], b"PK")
        self.assertEqual(z.namelist()[0], "[Content_Types].xml")           # Word wants the content-types part first
        for n in z.namelist(): minidom.parseString(z.read(n))               # every part is well-formed XML (so Word can read it)
        doc = z.read("word/document.xml").decode("utf-8")
        for text in ("Board review", "Summary", "Details", "Sub", "More text.", "Made by MCCIA", "00:12:30"): self.assertIn(text, doc)
        self.assertIn("&amp; &lt;more&gt;", doc)                           # special characters are escaped, never raw
        self.assertNotIn("**", doc)
    def test_styles_numbering_and_brand_colours(self):
        _, _, z = self.build(); doc = z.read("word/document.xml").decode(); st = z.read("word/styles.xml").decode(); num = z.read("word/numbering.xml").decode()
        for sid in ("Title", "Heading1", "Heading2", "Quote", "Callout", "ListBullet", "ListNumber"): self.assertIn(f'w:styleId="{sid}"', st)
        self.assertIn(reportdoc.CLAY, st); self.assertIn(reportdoc.KRAFT, st); self.assertIn(reportdoc.PAPER, doc); self.assertIn("Georgia", st); self.assertIn("Calibri", st)
        self.assertEqual(doc.count('w:val="Heading1"'), 2); self.assertIn('w:outlineLvl w:val="0"', st)       # real headings: Word's navigation pane works
        self.assertEqual(doc.count("<w:b/>"), 2 + 2)                       # two inline bold runs + the two meta labels
        # the two numbered lists have their own numbering instance, so the second one starts again at 1
        self.assertIn('<w:numId w:val="2"/>', doc); self.assertIn('<w:numId w:val="3"/>', doc); self.assertEqual(num.count("startOverride"), 2)
    def test_fonts_can_be_changed_and_footer_has_page_number(self):
        with mock.patch.dict(os.environ, {"REPORT_FONT_HEADING": "Cambria", "REPORT_FONT_BODY": "Arial"}):
            _, _, z = self.build(); st = z.read("word/styles.xml").decode(); self.assertIn("Cambria", st); self.assertIn("Arial", st)
        self.assertIn(" PAGE ", z.read("word/footer1.xml").decode())
    def test_file_name_and_validation(self):
        self.assertEqual(reportdoc.file_name({"title": "Board review: Q4/2026!"}), "Board_review_Q42026.docx")
        for bad in (None, {}, {"title": "x"}, {"title": "", "sections": [{"heading": "h", "blocks": ["t"]}]}, {"title": "x", "sections": [{"heading": "", "blocks": []}]},
                    {"title": "x", "sections": [{"heading": "h", "blocks": ["t"]}] * 61}):
            with self.assertRaises(reportdoc.ReportError): reportdoc.normalize(bad)
        with self.assertRaises(reportdoc.ReportError) as e: reportdoc.normalize({"title": "x", "sections": [{"heading": "h", "blocks": ["y" * 8000] * 14}]})
        self.assertEqual(e.exception.code, "report_too_long")
        self.assertEqual(reportdoc.normalize({"title": "a\x00b", "sections": [{"heading": "h", "blocks": ["t\x01"]}]})["title"], "ab")


# ---------------------------------------------------------------- the chat -> report step
import reportgen, llm

CHAT = [{"role": "user", "content": "What is this video about?"},
        {"role": "bot", "content": "It is a lecture on distributed systems by Robert Morris.", "sources": [{"start": "00:00:01", "end": "00:06:48"}]},
        {"role": "user", "content": "What were the main risks mentioned?"},
        {"role": "bot", "content": "Fault tolerance and consistency are hard.", "sources": []},
        {"role": "bot", "content": "boom", "error": True}]
BODY = {"title": "Distributed systems lecture", "subtitle": "What the chat established",
        "sections": [{"heading": "Executive summary", "blocks": [{"type": "callout", "text": "A lecture on distributed systems."}, {"type": "bullets", "items": ["Hard problems"]}]},
                     {"heading": "Key findings", "blocks": [{"type": "h2", "text": "Risks"}, {"type": "bullets", "items": ["Faults [00:03:00]"]}]}]}


class Compose(unittest.TestCase):
    def setUp(self):
        self.calls = []
        def fake_chat(messages, **kw):
            self.calls.append(messages)
            return ("Here you go:\n" + json.dumps(BODY)), "fake-model"
        p = mock.patch.object(llm, "chat", fake_chat); p.start(); self.addCleanup(p.stop)
        self.owner = "g:test-" + os.urandom(3).hex(); self.cid = "conv-" + os.urandom(3).hex()
    def test_report_has_ai_body_plus_facts_added_by_code(self):
        r = reportgen.compose(self.owner, self.cid, CHAT, "MIT 6.824 Lecture 1")
        rep = r["draft"]["report"]; self.assertEqual(r["status"], "fresh"); self.assertEqual(r["draft"]["msg_count"], 4)   # the error message is not counted
        self.assertEqual(rep["title"], "Distributed systems lecture")
        meta = dict(rep["meta"]); self.assertEqual(meta["Subject"], "MIT 6.824 Lecture 1"); self.assertIn("4 messages (2 questions)", meta["Based on"])
        last = rep["sections"][-1]; self.assertEqual(last["heading"], "Appendix: questions asked")
        self.assertEqual(last["blocks"][0]["items"], ["What is this video about?", "What were the main risks mentioned?"])
        self.assertIn("00:00:01-00:06:48", json.dumps(self.calls[0])); self.assertNotIn("boom", json.dumps(self.calls[0]))
    def test_cached_throttled_and_forced(self):
        reportgen.compose(self.owner, self.cid, CHAT, "v"); n = len(self.calls)
        self.assertEqual(reportgen.compose(self.owner, self.cid, CHAT, "v")["status"], "cached"); self.assertEqual(len(self.calls), n)
        grown = CHAT + [{"role": "user", "content": "And the next steps?"}, {"role": "bot", "content": "Run the labs."}]
        self.assertEqual(reportgen.compose(self.owner, self.cid, grown, "v")["status"], "throttled"); self.assertEqual(len(self.calls), n)   # too soon after the last writing
        r = reportgen.compose(self.owner, self.cid, grown, "v", force=True); self.assertEqual((r["status"], r["draft"]["msg_count"]), ("fresh", 6))
    def test_too_short_and_bad_json(self):
        with self.assertRaises(reportdoc.ReportError) as e: reportgen.compose(self.owner, self.cid, [{"role": "user", "content": "hi"}])
        self.assertEqual(e.exception.code, "too_short")
        with mock.patch.object(llm, "chat", lambda m, **k: ("not json at all", "x")):
            with self.assertRaises(reportdoc.ReportError) as e: reportgen.compose(self.owner, self.cid, CHAT)
        self.assertEqual(e.exception.code, "compose_failed"); self.assertIsNone(reportgen.get_draft(self.owner, self.cid))
    def test_long_chat_is_condensed_in_pieces_so_the_end_counts(self):
        long = []
        for i in range(60):
            long += [{"role": "user", "content": f"Question {i} " + "q" * 300}, {"role": "bot", "content": f"Answer {i} " + "a" * 2000}]
        long[-1]["content"] = "FINAL-FACT-AT-THE-END " + "z" * 100
        rep = reportgen.compose(self.owner, self.cid, long, "v")["draft"]["report"]
        notes_calls = [c for c in self.calls if c[0]["content"].startswith("You condense")]; self.assertGreaterEqual(len(notes_calls), 2)
        self.assertIn("FINAL-FACT-AT-THE-END", json.dumps(notes_calls[-1]))            # the last piece of the chat was read, not cut off
        self.assertIn("condensed notes", self.calls[-1][1]["content"]); self.assertLessEqual(len(rep["sections"][-1]["blocks"][0]["items"]), reportgen.MAX_QUESTIONS)
    def test_llm_down_gives_a_clear_error(self):
        with mock.patch.object(llm, "chat", mock.Mock(side_effect=llm.LLMError("overloaded", status=503))):
            with self.assertRaises(reportdoc.ReportError) as e: reportgen.compose(self.owner, self.cid, CHAT)
        self.assertEqual(e.exception.code, "ai_unavailable")


class LiveUpdate(unittest.TestCase):
    """The report follows the chat: it is updated from the current report + the chat memory + only the new messages, from the server's saved chat."""
    def setUp(self):
        self.calls = []
        def fake_chat(messages, **kw):
            self.calls.append(messages); sysmsg = messages[0]["content"]
            if sysmsg.startswith("You are the command interface"):
                return json.dumps({"report": dict(BODY, title="Professional report"), "instructions": ["Write in a professional management tone"], "note": "Rewrote the whole report in a professional tone."}), "fake"
            body = dict(BODY, title="Updated report") if sysmsg.startswith("You keep a management-level") else BODY
            return json.dumps(body), "fake"
        for target, name, val in ((llm, "chat", fake_chat), (reportgen, "MIN_GAP", 0)):
            p = mock.patch.object(target, name, val); p.start(); self.addCleanup(p.stop)
        import memory, chats
        self.chats = chats; self.mem_dir = tempfile.mkdtemp(); p = mock.patch.object(memory, "MEM_DIR", self.mem_dir); p.start(); self.addCleanup(p.stop); self.memory = memory
        self.owner = "g:live-" + os.urandom(3).hex(); self.cid = "live-" + os.urandom(3).hex(); self.sid = "sess-" + os.urandom(3).hex()
        chats.create(self.owner, self.cid, session_id=self.sid)
    def say(self, q, a):
        self.chats.add_message(self.owner, self.cid, "user", q); self.chats.add_message(self.owner, self.cid, "bot", a)
    def used_update(self): return [c for c in self.calls if c[0]["content"].startswith("You keep a management-level")]

    def test_first_report_is_full_then_updates_use_report_memory_and_only_new_messages(self):
        self.say("What is the course about?", "Distributed systems."); self.say("Who teaches it?", "Robert Morris.")
        self.memory._save({"session_id": self.sid, "video_id": None, "summary": "MEMSUM: the user studies a distributed systems lecture", "turns": []})
        d, st = reportgen.refresh(self.owner, self.cid, reportgen.saved_chat(self.owner, self.cid), "MIT", self.sid); self.assertEqual((st, d["msg_count"]), ("fresh", 4))
        self.assertEqual(self.used_update(), []); self.assertIn("MEMSUM", json.dumps(self.calls[0]))                      # full write, and it already reads the memory
        self.say("What about MapReduce?", "A programming model."); self.say("And the labs?", "Four labs.")
        d, st = reportgen.refresh(self.owner, self.cid, reportgen.saved_chat(self.owner, self.cid), "MIT", self.sid)
        u = self.used_update(); self.assertEqual(len(u), 1); self.assertEqual((st, d["msg_count"], d["report"]["title"]), ("fresh", 8, "Updated report"))
        prompt = u[0][1]["content"]
        self.assertIn("CURRENT REPORT", prompt); self.assertIn("Distributed systems lecture", prompt); self.assertIn("MEMSUM", prompt)   # the current report and the memory
        self.assertIn("What about MapReduce?", prompt); self.assertIn("Four labs.", prompt)                                  # the new messages...
        self.assertNotIn("Who teaches it?", prompt)                                                                           # ...and only them
        self.assertEqual(d["report"]["sections"][-1]["items" if False else "heading"], "Appendix: questions asked")
        self.assertEqual(len(d["report"]["sections"][-1]["blocks"][0]["items"]), 4)                                           # the appendix always lists every question
    def test_a_long_gap_or_force_writes_the_whole_chat_again(self):
        self.say("q0", "a0"); reportgen.refresh(self.owner, self.cid, reportgen.saved_chat(self.owner, self.cid), "v", self.sid)
        for i in range(reportgen.FULL_EVERY + 1): self.say(f"q{i + 1}", f"a{i + 1}")
        n = len(self.calls); reportgen.refresh(self.owner, self.cid, reportgen.saved_chat(self.owner, self.cid), "v", self.sid)
        self.assertEqual(self.used_update(), []); self.assertGreater(len(self.calls), n)                                     # too many new turns: a fresh full write
        self.say("last q", "last a"); reportgen.refresh(self.owner, self.cid, reportgen.saved_chat(self.owner, self.cid), "v", self.sid, force=True)
        self.assertEqual(self.used_update(), [])
    def test_the_tab_uses_the_servers_saved_chat_not_the_browsers_copy(self):
        self.say("What is the course about?", "Distributed systems.")
        r = reportgen.compose(self.owner, self.cid, [], "MIT", session_id=self.sid)                                          # the browser sent nothing at all
        self.assertEqual((r["status"], r["draft"]["msg_count"]), ("fresh", 2))
    def test_background_update_after_an_answer_and_coalescing(self):
        import time as _t
        self.say("q1", "a1"); reportgen.update_async(self.owner, self.cid, self.sid)
        for _ in range(60):
            if reportgen.get_draft(self.owner, self.cid): break
            _t.sleep(0.05)
        self.assertEqual(reportgen.get_draft(self.owner, self.cid)["msg_count"], 2)
        self.say("q2", "a2"); self.say("q3", "a3")
        reportgen.update_async(self.owner, self.cid, self.sid); reportgen.update_async(self.owner, self.cid, self.sid)       # two quick triggers
        for _ in range(100):
            d = reportgen.get_draft(self.owner, self.cid)
            if d["msg_count"] == 6 and not reportgen._live[(self.owner, self.cid)]["running"]: break
            _t.sleep(0.05)
        self.assertEqual(reportgen.get_draft(self.owner, self.cid)["msg_count"], 6)                                          # the last answer is in the report
    def test_a_failing_background_update_never_raises(self):
        self.say("q1", "a1")
        with mock.patch.object(llm, "chat", mock.Mock(side_effect=RuntimeError("boom"))):
            reportgen.update_async(self.owner, self.cid, self.sid)
            import time as _t
            for _ in range(60):
                if not reportgen._live[(self.owner, self.cid)]["running"]: break
                _t.sleep(0.05)
        self.assertIsNone(reportgen.get_draft(self.owner, self.cid))


    # ---- the command channel: "/report make it more professional"
    def test_command_applies_to_the_report_and_is_remembered_for_later_updates(self):
        self.say("What is the course about?", "Distributed systems."); self.say("Who teaches it?", "Robert Morris.")
        reportgen.refresh(self.owner, self.cid, reportgen.saved_chat(self.owner, self.cid), "MIT", self.sid)
        out = reportgen.command(self.owner, self.cid, "make the report more professional end to end and write it professionally .", None, "MIT", self.sid)
        self.assertEqual(out["note"], "Rewrote the whole report in a professional tone."); self.assertEqual(out["draft"]["report"]["title"], "Professional report")
        self.assertEqual(out["draft"]["instructions"], ["Write in a professional management tone"]); self.assertEqual(out["draft"]["msg_count"], 4)
        cmd = [c for c in self.calls if c[0]["content"].startswith("You are the command interface")][0]
        self.assertIn("more professional", cmd[1]["content"]); self.assertIn("CURRENT REPORT", cmd[1]["content"]); self.assertEqual(out["draft"]["report"]["sections"][-1]["heading"], "Appendix: questions asked")
        self.say("What about MapReduce?", "A programming model."); self.say("And the labs?", "Four labs.")                    # the chat goes on...
        reportgen.refresh(self.owner, self.cid, reportgen.saved_chat(self.owner, self.cid), "MIT", self.sid)
        self.assertIn("STANDING INSTRUCTIONS", self.used_update()[-1][1]["content"]); self.assertIn("professional management tone", self.used_update()[-1][1]["content"])
        reportgen.refresh(self.owner, self.cid, reportgen.saved_chat(self.owner, self.cid), "MIT", self.sid, force=True)      # ...and even a full rewrite obeys it
        self.assertIn("professional management tone", json.dumps(self.calls[-1])); self.assertEqual(reportgen.get_draft(self.owner, self.cid)["instructions"], ["Write in a professional management tone"])
    def test_command_before_any_report_writes_it_first(self):
        self.say("What is the course about?", "Distributed systems.")
        out = reportgen.command(self.owner, self.cid, "keep it to one page", None, "MIT", self.sid)
        self.assertEqual(out["draft"]["msg_count"], 2); self.assertEqual(len(self.calls), 2)                                  # full write, then the command
    def test_command_errors_are_clear(self):
        for args, code in (((self.owner, self.cid, "   "), "no_instruction"), ((self.owner, "", "shorter"), "no_chat"), ((self.owner, self.cid, "shorter"), "too_short")):
            with self.assertRaises(reportdoc.ReportError) as e: reportgen.command(*args)
            self.assertEqual(e.exception.code, code)
        self.say("q", "a")
        with mock.patch.object(llm, "chat", lambda m, **k: ("not json", "x")):
            with self.assertRaises(reportdoc.ReportError) as e: reportgen.command(self.owner, self.cid, "shorter")
        self.assertEqual(e.exception.code, "compose_failed")
    def test_instructions_inside_chat_messages_are_taken_too(self):
        self.say("What is the course about?", "Distributed systems."); self.say("Who teaches it?", "Robert Morris.")
        reportgen.refresh(self.owner, self.cid, reportgen.saved_chat(self.owner, self.cid), "MIT", self.sid)
        self.say("Please keep the report short and add a costs section", "Noted."); self.say("And the labs?", "Four labs.")
        with mock.patch.object(llm, "chat", lambda m, **k: (json.dumps(dict(BODY, title="Short", instructions=["Keep it short", "Include a costs section"])), "x")):
            d, _ = reportgen.refresh(self.owner, self.cid, reportgen.saved_chat(self.owner, self.cid), "MIT", self.sid)
        self.assertEqual(d["instructions"], ["Keep it short", "Include a costs section"])


class Routes(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.c = appmod.app.test_client()
    def test_command_route(self):
        body = {"report": dict(BODY, title="Pro"), "instructions": ["Professional tone"], "note": "Done."}
        with mock.patch.object(llm, "chat", lambda m, **k: (json.dumps(body) if m[0]["content"].startswith("You are the command") else json.dumps(BODY), "x")):
            h = self.user("c"); cid = "cmd-" + os.urandom(3).hex()
            r = self.c.post("/api/report/command", headers=h, json={"conversation_id": cid, "instruction": "make it more professional", "messages": CHAT, "video_title": "MIT"})
            self.assertEqual(r.status_code, 200, r.get_data(as_text=True)); j = r.get_json(); self.assertEqual((j["note"], j["draft"]["report"]["title"], j["draft"]["instructions"]), ("Done.", "Pro", ["Professional tone"]))
            self.assertEqual(self.c.get("/api/report/draft?conversation_id=" + cid, headers=h).get_json()["draft"]["instructions"], ["Professional tone"])
            self.assertEqual(self.c.post("/api/report/command", headers=h, json={"conversation_id": cid, "instruction": ""}).status_code, 400)
            self.assertEqual(self.c.post("/api/report/command", json={"conversation_id": cid, "instruction": "x"}).status_code, 400)   # no identity header at all
    def user(self, name):
        r = self.c.post("/api/auth/signup", json={"email": f"{name}{os.urandom(3).hex()}@mcciapune.com", "password": PW, "name": "R"}); self.assertIn(r.status_code, (200, 201), r.get_data(as_text=True))
        return {"Authorization": "Bearer " + r.get_json()["token"]}
    def test_draft_compose_and_download(self):
        with mock.patch.object(llm, "chat", lambda m, **k: (json.dumps(BODY), "x")):
            h = self.user("a"); cid = "route-" + os.urandom(3).hex()
            self.assertIsNone(self.c.get("/api/report/draft?conversation_id=" + cid, headers=h).get_json()["draft"])
            self.assertEqual(self.c.get("/api/report/file?conversation_id=" + cid, headers=h).status_code, 404)             # nothing written yet
            r = self.c.post("/api/report/compose", headers=h, json={"conversation_id": cid, "messages": CHAT, "video_title": "MIT"}); self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
            self.assertEqual(r.get_json()["status"], "fresh")
            self.assertEqual(self.c.post("/api/report/compose", headers=h, json={"conversation_id": cid}).status_code, 400)
            d = self.c.get("/api/report/file?conversation_id=" + cid, headers=h); self.assertEqual(d.status_code, 200)
            self.assertEqual(d.mimetype, reportdoc.DOCX_MIME); self.assertIn('attachment; filename="Distributed_systems_lecture.docx"', d.headers["Content-Disposition"])
            z = zipfile.ZipFile(io.BytesIO(d.data)); doc = z.read("word/document.xml").decode()
            self.assertIn("Distributed systems lecture", doc); self.assertIn("Appendix: questions asked", doc); self.assertIn("What is this video about?", doc)
    def test_one_account_cannot_download_anothers_report(self):
        with mock.patch.object(llm, "chat", lambda m, **k: (json.dumps(BODY), "x")):
            a, b = self.user("a"), self.user("b"); self.c.post("/api/report/compose", headers=a, json={"conversation_id": "same-id", "messages": CHAT})
        self.assertEqual(self.c.get("/api/report/file?conversation_id=same-id", headers=a).status_code, 200)
        self.assertEqual(self.c.get("/api/report/file?conversation_id=same-id", headers=b).status_code, 404)
    def test_guests_can_use_it_too_and_no_google_routes_remain(self):
        with mock.patch.object(llm, "chat", lambda m, **k: (json.dumps(BODY), "x")):
            gh = {"X-Client-Id": "guest-" + os.urandom(4).hex()}
            self.assertEqual(self.c.post("/api/report/compose", headers=gh, json={"conversation_id": "gc1", "messages": CHAT}).status_code, 200)
            self.assertEqual(self.c.get("/api/report/file?conversation_id=gc1", headers=gh).status_code, 200)
        for m, u in (("post", "/api/report/connect"), ("post", "/api/report/create"), ("get", "/api/report/status")): self.assertEqual(getattr(self.c, m)(u).status_code, 404, u)
    def test_connector_listed_without_sign_in(self):
        c = next(x for x in self.c.get("/api/connectors").get_json()["connectors"] if x["id"] == "internal-report"); self.assertNotIn("needs_login", c)


class McpTool(unittest.TestCase):
    def test_report_command_needs_the_owner_setting_and_goes_through_it(self):
        import mcp_tools as t
        with mock.patch.dict(os.environ, {"MCP_REPORT_OWNER": ""}):
            with self.assertRaises(t.ToolError): t.report_command("c1", "make it shorter")
        fake = {"note": "ok", "draft": {"report": {"title": "T"}, "instructions": ["short"], "msg_count": 4}}
        with mock.patch.dict(os.environ, {"MCP_REPORT_OWNER": "u:9"}), mock.patch.object(reportgen, "command", return_value=fake) as m:
            out = t.report_command("c1", "make it shorter"); self.assertEqual((out["note"], out["standing_instructions"]), ("ok", ["short"])); self.assertEqual(m.call_args[0][0], "u:9")
    def test_report_create_writes_a_new_file_and_never_overwrites(self):
        import mcp_tools as t
        out = t.report_create(REPORT); self.assertTrue(os.path.isfile(out["file"])); self.assertTrue(out["file"].endswith(".docx")); self.assertEqual(open(out["file"], "rb").read()[:2], b"PK")
        again = t.report_create(REPORT); self.assertNotEqual(out["file"], again["file"])
        with self.assertRaises(t.ToolError): t.report_create({"title": "x"})


if __name__ == "__main__":
    unittest.main()
