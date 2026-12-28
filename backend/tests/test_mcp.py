"""Phase 4: the MCP server, read-only. Real stored videos; checks the tools, the errors, the limits, and the real protocol."""
import asyncio, json, unittest
import mcp_tools as t

PART = "PART-01-3d452006"
SILENT = "2026-12-09-12-34-19-54fbd6e9"
VINH = "You-Need-To-Fix-Vinh-Giang-BgeNDG5jD60-ceb0f548"   # the video that has a finished summary


class Tools(unittest.TestCase):
    def test_list_videos_has_ids_names_and_no_file_paths(self):
        r = t.list_videos(); ids = {v["video_id"]: v for v in r["videos"]}
        self.assertIn(PART, ids); self.assertEqual(ids[PART]["status"], "ready"); self.assertGreater(ids[PART]["passages"], 50)
        self.assertEqual(ids[PART]["name"], "PART 01.mp4")
        self.assertNotIn("D:\\", json.dumps(r)); self.assertNotIn("file_path", json.dumps(r))
    def test_search_semantic_finds_the_right_passage(self):
        r = t.search_video(PART, "which World Bank program reached 11,932 MSMEs", 3)
        self.assertEqual(r["route"], "semantic"); self.assertTrue(r["results"])
        self.assertIn("11,932", " ".join(p["text"] for p in r["results"]))
        self.assertTrue(all({"start", "end", "text", "score"} <= set(p) for p in r["results"]))
    def test_search_time_phrase_stays_inside_window(self):
        r = t.search_video(PART, "what happened in the first 10 mins", 10)
        self.assertEqual(r["route"], "time"); self.assertEqual(r["window"]["to"], "00:10:00")
        self.assertTrue(all(p["start_sec"] < 600 for p in r["results"]))
    def test_transcript_window_and_cap(self):
        r = t.get_transcript(PART, "0", "00:05:00"); self.assertTrue(r["passages"]); self.assertTrue(all(p["start_sec"] < 300 for p in r["passages"]))
        full = t.get_transcript(PART); self.assertLessEqual(sum(len(p["text"]) for p in full["passages"]), t.MAX_TRANSCRIPT_CHARS + 2000)
        if full.get("truncated"):
            nxt = t.get_transcript(PART, full["continue_from_sec"])
            self.assertEqual(nxt["passages"][0]["start_sec"], full["continue_from_sec"])      # the next page starts exactly where this one stopped
            seen = [p["start_sec"] for p in full["passages"]] + [p["start_sec"] for p in nxt["passages"]]
            self.assertEqual(len(seen), len(set(seen)))                                          # no passage appears twice
    def test_summary_speakers_status(self):
        s = t.get_summary(VINH); self.assertTrue(s["overview"]); self.assertTrue(s["sections"]); self.assertRegex(s["sections"][0]["start"], r"^\d\d:\d\d:\d\d$")
        with self.assertRaises(t.ToolError) as e: t.get_summary(PART)         # PART-01's overview was never finished: a clear message, not a crash
        self.assertIn("no summary yet", str(e.exception))
        sp = t.get_speakers(PART); self.assertTrue(sp["speakers"]); j = t.job_status(PART); self.assertEqual(j["status"], "ready")
    def test_clear_errors_not_crashes(self):
        for call in (lambda: t.search_video("nope", "x"), lambda: t.search_video(PART, ""), lambda: t.search_video(PART, "x" * 600),
                     lambda: t.search_video(PART, "x", "abc"), lambda: t.get_transcript(PART, "bad"), lambda: t.get_transcript(PART, "10", "5"),
                     lambda: t.get_transcript(PART, -5), lambda: t.get_summary(""), lambda: t.get_summary(None),
                     lambda: t.get_transcript(SILENT)):          # a silent video has no transcript
            with self.assertRaises(t.ToolError): call()
    def test_top_k_is_capped(self):
        self.assertLessEqual(len(t.search_video(PART, "program", 9999)["results"]), t.MAX_TOP_K)
    def test_injection_style_ids_are_just_unknown_ids(self):
        for bad in ("../../etc/passwd", "PART-01'; DROP TABLE x;--", "..\\..\\.env"):
            with self.assertRaises(t.ToolError): t.get_summary(bad)


class Protocol(unittest.TestCase):
    """Through the real MCP protocol (in memory), exactly what an AI app sees."""
    def run_client(self, fn):
        import mcp_server
        from mcp.client.client import Client
        async def go():
            async with Client(mcp_server.mcp) as c: return await fn(c)
        return asyncio.run(go())
    def test_fifteen_tools_only_the_report_ones_write(self):
        tools = self.run_client(lambda c: c.list_tools()); tools = getattr(tools, "tools", tools)
        names = sorted(x.name for x in tools)
        self.assertEqual(names, ["drive_file_info", "drive_list_videos", "drive_status", "get_speakers", "get_summary", "get_transcript", "job_status", "list_videos", "mail_list_folders", "mail_read", "mail_search", "mail_status", "report_command", "report_create", "search_video"])
        for x in tools:
            ro = x.annotations.read_only_hint if hasattr(x.annotations, "read_only_hint") else x.annotations.readOnlyHint
            dest = x.annotations.destructive_hint if hasattr(x.annotations, "destructive_hint") else x.annotations.destructiveHint
            self.assertEqual(ro, x.name not in ("report_create", "report_command"), x.name)    # only the two report tools write: a new Word file, or a change to a chat's own report draft
            self.assertFalse(dest, x.name)
            self.assertTrue(x.description)
    def test_call_and_error_through_protocol(self):
        async def f(c):
            ok = await c.call_tool("list_videos", {}); bad = await c.call_tool("get_summary", {"video_id": "nope"})
            return ok, bad
        ok, bad = self.run_client(f)
        self.assertFalse(ok.is_error); self.assertIn(PART, json.dumps([getattr(x, "text", "") for x in ok.content]))
        self.assertTrue(bad.is_error); self.assertIn("No video with id", json.dumps([getattr(x, "text", "") for x in bad.content]))

if __name__ == "__main__":
    unittest.main()
