"""Virtual end-to-end test of everything around playing a section: upload -> background conversion (picture + cleaned sound) ->
pre-cut sections -> media, range, gain, clip routes -> sign-in gate. Runs in a sandbox (own folders and databases), no network, no LLM.
The test video is made here: a moving test picture and a speech-like sound with steady hiss added, so noise removal can be measured."""
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
import wave

SANDBOX = tempfile.mkdtemp(prefix="mccia-sandbox-")
os.environ.update({
    "MCCIA_TESTING": "1", "VIDEOS_DIR": os.path.join(SANDBOX, "videos"), "WORK_DIR": os.path.join(SANDBOX, "work"),
    "VECTOR_STORE_DIR": os.path.join(SANDBOX, "vs"), "JOBS_DB": os.path.join(SANDBOX, "jobs.db"), "CHAT_DB": os.path.join(SANDBOX, "chat.db"),
    "PROXY_ALL": "1", "REQUIRE_LOGIN": "",
})
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np  # noqa: E402
import app as appmod  # noqa: E402
import proxy  # noqa: E402

SR = 44100
SECONDS = 24


def make_audio(path, hiss=0.02):
    """Speech-like: a 'voice' (harmonics of 140 Hz, switching on and off like words) over steady hiss."""
    t = np.arange(SR * SECONDS) / SR
    voice = sum(np.sin(2 * math.pi * 140 * k * t) / k for k in range(1, 8))
    words = (np.sin(2 * math.pi * 1.7 * t) > -0.2).astype(np.float64)  # on/off about 1.7 times a second
    words = np.convolve(words, np.ones(2000) / 2000, mode="same")
    x = 0.12 * voice * words + hiss * np.random.default_rng(1).standard_normal(t.size)
    with wave.open(path, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR)
        w.writeframes((np.clip(x, -1, 1) * 32767).astype(np.int16).tobytes())


def make_video(path, wav, container_args=()):
    subprocess.run([proxy.ffmpeg_exe(), "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=size=640x360:rate=30:duration={SECONDS}", "-i", wav,
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-shortest", *container_args, path], check=True)


def level_stats(path):
    """(noise floor dB, speech level dB) of the audio of a media file: quietest and loudest 10% of 50 ms frames."""
    raw = subprocess.run([proxy.ffmpeg_exe(), "-v", "error", "-i", path, "-vn", "-ac", "1", "-ar", str(SR), "-f", "s16le", "-"], capture_output=True).stdout
    y = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768
    f = int(0.05 * SR); n = len(y) // f
    db = 20 * np.log10(np.sqrt((y[:n * f].reshape(n, f) ** 2).mean(1)) + 1e-9)
    return float(np.percentile(db, 10)), float(np.percentile(db, 90))


def wait_for(fn, seconds=240, every=1.0):
    t = time.time()
    while time.time() - t < seconds:
        v = fn()
        if v:
            return v
        time.sleep(every)
    return None


class MediaPipeline(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.makedirs(os.environ["VIDEOS_DIR"], exist_ok=True)
        cls.c = appmod.app.test_client()
        cls.wav = os.path.join(SANDBOX, "talk.wav")
        make_audio(cls.wav)
        cls.mp4 = os.path.join(SANDBOX, "talk.mp4")
        cls.mkv = os.path.join(SANDBOX, "talk.mkv")
        make_video(cls.mp4, cls.wav)
        make_video(cls.mkv, cls.wav)

    # ---------- upload + registration ----------
    def upload(self, path, name):
        with open(path, "rb") as f:
            data = f.read()
        return self.c.post("/upload?filename=" + name, data=data, content_type="application/octet-stream")

    def test_01_upload_registers_and_starts_the_copy_at_once(self):
        r = self.upload(self.mkv, "talk.mkv")   # a container browsers do not play: it needs the converted copy
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        j = r.get_json()
        self.__class__.vid_mkv = j["video_id"]
        self.assertFalse(j["already_registered"])
        st = proxy.status(j["video_id"])
        self.assertIn(st["state"], ("building", "ready"), "the conversion must start the moment the upload finishes")

    def test_02_same_video_again_is_not_stored_twice(self):
        r = self.upload(self.mkv, "talk-copy.mkv")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.get_json()["already_registered"])
        self.assertEqual(r.get_json()["video_id"], self.vid_mkv)

    def test_03_upload_rejects_bad_input(self):
        self.assertEqual(self.c.post("/upload?filename=notes.txt", data=b"abc", content_type="application/octet-stream").status_code, 400)
        self.assertEqual(self.c.post("/upload", data=b"", content_type="application/octet-stream").status_code, 400)

    def test_04_h264_mp4_upload_also_gets_the_copy_when_PROXY_ALL(self):
        r = self.upload(self.mp4, "talk.mp4")
        self.assertEqual(r.status_code, 200)
        self.__class__.vid_mp4 = r.get_json()["video_id"]
        self.assertIn(proxy.status(self.vid_mp4)["state"], ("building", "ready"))

    # ---------- the copy: picture, sound, noise ----------
    def test_05_copy_finishes_with_clean_sound_and_nothing_lost(self):
        vid = self.vid_mkv
        st = wait_for(lambda: proxy.status(vid) if proxy.status(vid)["state"] in ("ready", "error") else None, 300)
        self.assertIsNotNone(st, "conversion did not finish in time")
        self.assertEqual(st["state"], "ready", st)
        out = proxy.proxy_path(vid)
        info = proxy.probe(out)
        self.assertEqual((info["video"], info["audio"]), ("h264", "aac"), "the copy must have BOTH picture and sound")
        self.assertAlmostEqual(info["seconds"], SECONDS, delta=1.0, msg="no part of the video may be lost")
        self.assertEqual(proxy.read_state(vid).get("audio"), "cleaned")
        self.assertTrue(proxy.browser_safe(out), "the copy must be playable by every browser")

    def test_06_noise_is_removed_and_speech_is_kept(self):
        before_floor, before_speech = level_stats(self.mkv)
        after_floor, after_speech = level_stats(proxy.proxy_path(self.vid_mkv))
        snr_before, snr_after = before_speech - before_floor, after_speech - after_floor
        print(f"\n   noise floor {before_floor:.1f} -> {after_floor:.1f} dB | speech {before_speech:.1f} -> {after_speech:.1f} dB | SNR {snr_before:.1f} -> {snr_after:.1f} dB")
        self.assertGreaterEqual(snr_after - snr_before, 10.0, "background noise must drop by at least 10 dB relative to speech")
        self.assertGreater(after_speech, -30.0, "speech must stay at a comfortable, audible level")

    def test_07_sound_is_present_in_every_part(self):
        """Not just the start: the sound must be there from the first to the last seconds (no gaps, no early end)."""
        raw = subprocess.run([proxy.ffmpeg_exe(), "-v", "error", "-i", proxy.proxy_path(self.vid_mkv), "-vn", "-ac", "1", "-ar", str(SR), "-f", "s16le", "-"], capture_output=True).stdout
        y = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768
        self.assertAlmostEqual(len(y) / SR, SECONDS, delta=1.0)
        for k in range(4):  # each quarter has speech-level peaks
            part = y[k * len(y) // 4:(k + 1) * len(y) // 4]
            self.assertGreater(float(np.abs(part).max()), 0.05, f"quarter {k + 1} of the sound is silent")

    # ---------- sections: native, clip, pre-cut ----------
    def prepare(self, vid, a, b, **q):
        qs = "&".join(f"{k}={v}" for k, v in q.items())
        return self.c.post(f"/api/videos/{vid}/media/clip/prepare?from={a}&to={b}" + ("&" + qs if qs else ""))

    def test_08_prepare_gives_a_ready_clip_and_the_clip_is_exactly_the_section(self):
        r = self.prepare(self.vid_mkv, 5, 12)
        self.assertEqual(r.get_json()["state"], "ready", r.get_data(as_text=True))
        g = self.c.get(f"/api/videos/{self.vid_mkv}/media/clip?from=5&to=12")
        self.assertEqual(g.status_code, 200)
        self.assertEqual(g.mimetype, "video/mp4")
        clip = os.path.join(SANDBOX, "clip.mp4")
        with open(clip, "wb") as f:
            f.write(g.get_data())
        g.close()
        info = proxy.probe(clip)
        self.assertAlmostEqual(info["seconds"], 8.0, delta=1.6, msg="the clip must be the section (about 7 s + 1 s), not the whole video")
        self.assertEqual((info["video"], info["audio"]), ("h264", "aac"))
        self.assertGreater(level_stats(clip)[1], -35.0, "sound must be intact inside the clip")

    def test_09_precut_makes_every_section_ahead_of_time(self):
        vid = self.vid_mkv
        proxy.save_sections(vid, [(0, 7.2), (7, 15.5), (15, 24)])
        proxy.precut_start(vid)
        st = wait_for(lambda: proxy.precut_status(vid) if proxy.precut_status(vid).get("state") == "done" else None, 120)
        self.assertIsNotNone(st, "pre-cutting did not finish")
        self.assertEqual((st["done"], st["total"]), (3, 3))
        for lo, hi in [(0, 8), (7, 16), (15, 24)]:
            self.assertTrue(os.path.isfile(proxy.clip_path(vid, lo, hi)), f"clip {lo}-{hi} was not cut in advance")
        t = time.time()
        r = self.prepare(vid, 7, 16)  # exactly what the player asks for (floor, ceil)
        self.assertEqual(r.get_json()["state"], "ready")
        self.assertLess(time.time() - t, 1.0, "a pre-cut section must answer at once")

    def test_10_native_playback_for_a_video_every_browser_plays(self):
        old = proxy.PROXY_ALL
        proxy.PROXY_ALL = False
        try:
            p = os.path.join(SANDBOX, "videos", "talk-native.mp4")
            subprocess.run([proxy.ffmpeg_exe(), "-v", "error", "-y", "-i", self.mp4, "-t", "20", "-c", "copy", p], check=True)  # a different file (shorter)
            with open(p, "rb") as fh:
                j = self.c.post("/upload?filename=talk-native.mp4", data=fh.read(), content_type="application/octet-stream").get_json()
            self.assertEqual(proxy.status(j["video_id"])["state"], "none", "PROXY_ALL=0: no copy is made for a video that already plays")
            self.assertEqual(self.prepare(j["video_id"], 3, 9).get_json()["state"], "native")
        finally:
            proxy.PROXY_ALL = old

    def test_11_media_range_requests_for_instant_seeking(self):
        r = self.c.get(f"/api/videos/{self.vid_mp4}/media", headers={"Range": "bytes=0-99"})
        self.assertEqual(r.status_code, 206)
        self.assertEqual(len(r.get_data()), 100)
        self.assertIn("bytes 0-99/", r.headers["Content-Range"])
        self.assertEqual(self.c.get(f"/api/videos/{self.vid_mp4}/media", headers={"Range": "bytes=999999999-"}).status_code, 416)

    def test_12_gain_for_a_quiet_section(self):
        g = self.c.get(f"/api/videos/{self.vid_mp4}/media/gain?from=2&to=10").get_json()
        self.assertIn("gain_db", g)
        self.assertTrue(0 <= g["gain_db"] <= 24)

    def test_13_bad_requests_get_clear_answers(self):
        v = self.vid_mkv
        self.assertEqual(self.c.post(f"/api/videos/{v}/media/clip/prepare?from=x&to=3").status_code, 400)
        self.assertEqual(self.c.post(f"/api/videos/{v}/media/clip/prepare?from=9&to=3").status_code, 400)
        self.assertEqual(self.c.post("/api/videos/nope/media/clip/prepare?from=1&to=3").status_code, 404)
        self.assertEqual(self.c.get("/api/videos/nope/media").status_code, 404)
        self.assertEqual(self.c.get("/api/videos/nope/media/gain?from=1&to=3").status_code, 404)
        self.assertEqual(self.c.get(f"/api/videos/{v}/media/clip?from=100&to=110").status_code, 409)  # asked for a clip that was not prepared
        self.assertEqual(self.c.get("/api/videos/..%2F..%2Fetc/media").status_code, 404)  # no path tricks

    # ---------- the sign-in gate ----------
    def test_14_with_login_required_the_player_routes_take_the_token_in_the_address(self):
        os.environ["REQUIRE_LOGIN"] = "1"
        try:
            self.assertEqual(self.c.get(f"/api/videos/{self.vid_mp4}/media", headers={"Range": "bytes=0-9"}).status_code, 401)
            self.assertEqual(self.c.get("/api/videos").status_code, 401)
            s = self.c.post("/api/auth/signup", json={"email": "sandbox@example.com", "password": "correct horse battery", "name": "Sandbox"})
            self.assertEqual(s.status_code, 200, s.get_data(as_text=True))
            tok = s.get_json()["token"]
            r = self.c.get(f"/api/videos/{self.vid_mp4}/media?access_token={tok}", headers={"Range": "bytes=0-9"})
            self.assertEqual(r.status_code, 206)
            self.assertEqual(self.c.post(f"/api/videos/{self.vid_mkv}/media/clip/prepare?from=5&to=12&access_token={tok}").status_code, 200)
            self.assertEqual(self.c.get(f"/api/videos/{self.vid_mp4}/media/gain?from=1&to=5&access_token={tok}").status_code, 200)
            self.assertEqual(self.c.get(f"/api/videos?access_token={tok}").status_code, 401, "the token in the address is accepted for media routes only")
            self.assertEqual(self.c.get(f"/api/videos/{self.vid_mp4}/media?access_token=wrong").status_code, 401)
        finally:
            os.environ["REQUIRE_LOGIN"] = ""


if __name__ == "__main__":
    unittest.main(verbosity=2)
