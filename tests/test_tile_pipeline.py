import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.parsers import parse_abc_to_doc
from app import tile_pipeline as tiles


RAW = """X:1
T:
M:4/4
L:1/16
Q:1/4=96
V: Vocal clef=treble name="Vocal Melody" snm="Vocal"
V: Ins clef=treble name="Ins Melody" snm="Inst."
K:F#
% verse
V: Vocal
"F#"f4g4a4b4|
V: Ins
Z|
"""
RENDERED = RAW.replace("Q:1/4=96", "Q:1/4=114").replace('"F#"f4g4a4b4|', "Z|").replace(
    "V: Ins\nZ|", "V: Ins\nf4g4b4a4|"
)


class TilePipelineTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.engine = Mock(hf_home=self.base)
        self.engine.status.return_value = {"deps_installed": True, "weights_cached": True}
        self.yue = Mock()
        self.yue.status.return_value = {"active_renders": 0}
        self.saved = {}
        self.events = []
        self.client = self.make_client()
        self.file = {"file": ("sample.mp3", b"source")}
        self.url = tiles.PREFIX
        self.engine.transcribe_sheetsage2.side_effect = self.transcribe
        self.ready = self.enterContext(patch.object(tiles, "_available", return_value=True))
        self.worker = self.enterContext(patch.object(tiles, "_render", side_effect=self.render))

    def make_client(self):
        app = FastAPI()
        app.include_router(tiles.tile_pipeline_router(
            self.base, self.base, self.engine, self.yue, lambda doc, job: self.saved.update({job: doc}),
            ["http://127.0.0.1:4173"],
        ))
        return TestClient(app)

    def transcribe(self, audio, folder, title_hint, melody_only):
        data = audio.read_bytes()
        self.events.append(data)
        return parse_abc_to_doc(RAW if data == b"source" else RENDERED,
                                title_hint=title_hint, source_kind="sheetsage2")

    def render(self, folder, runtime, abc, style, seed, hf_home):
        self.events.append((abc, style, seed))
        path = folder / "source.flac"
        path.write_bytes(b"rendered")
        return path

    def wait(self, response):
        self.assertEqual(response.status_code, 202, response.text)
        for _ in range(300):
            state = self.client.get(self.url + "/" + response.json()["id"]).json()
            if state["status"] in ("done", "error") and not tiles.gpu_lock.locked():
                return state
            time.sleep(.01)
        self.fail("Task did not finish")

    def test_two_real_score_parses_only_adapt_the_second(self):
        data = {"style_prompt": "steel guitar", "gait": "walk", "seed": 71}
        with patch.object(tiles, "arrange_lead_sheet", wraps=tiles.arrange_lead_sheet) as arrange:
            state = self.wait(self.client.post(self.url, files=self.file, data=data))
            self.assertEqual(state["status"], "done", state)
            self.assertEqual(self.events, [b"source", (RAW.strip(), "steel guitar", 71), b"rendered"])
            self.engine.unload_model.assert_called_once()
            arrange.assert_called_once_with(self.saved[state["job_id"]], style="star_tile",
                                            gait="walk", tile_mode="protect", transpose="auto")
            self.assertNotEqual(state["job_id"], state["source_job_id"])
        self.client = self.make_client()  # Durable status, result and preview after restarting.
        self.assertEqual(self.client.get(state["audio_url"]).content, b"rendered")
        result = self.client.get(state["tile_url"]).json()
        self.assertEqual(result["bpm"], 114)
        self.assertEqual(result["schema"], "star-tile-bridge/v1")
        self.assertTrue(result["notes"])
        self.assertLessEqual({n["midi"] for n in result["notes"]}, {60, 62, 64, 65, 67, 69, 71, 72})

    def test_material_direct_without_yue(self):
        self.ready.return_value = False
        self.assertEqual(self.client.post(self.url, files=self.file).status_code, 503)
        audio = self.base / "song.wav"
        audio.write_bytes(b"source")
        with patch.object(tiles, "material_audio", return_value=(audio, {"title": "track"})):
            state = self.wait(self.client.post(self.url, data={"mode": "direct", "material_key": "key"}))
        self.assertEqual(state["status"], "done", state)
        self.assertEqual(state["job_id"], state["source_job_id"])
        self.assertEqual(self.client.get(state["audio_url"]).content, b"source")
        self.assertEqual(self.events, [b"source"])
        self.worker.assert_not_called()

    def test_render_error_preserves_first_job_without_silent_substitution(self):
        self.worker.side_effect = RuntimeError("insufficient VRAM")
        with self.assertLogs(level="ERROR"):
            state = self.wait(self.client.post(self.url, files=self.file))
        self.assertEqual(state["status"], "error")
        self.assertEqual(state["stage"], "render")
        self.assertIn(state["source_job_id"], self.saved)
        self.assertIsNone(state["tile_url"])
        self.assertEqual(self.client.get(self.url + "/" + state["id"] + "/result").status_code, 409)

    def test_no_double_submit_or_invalid_input(self):
        self.assertEqual(self.client.post(self.url).status_code, 422)
        self.assertEqual(self.client.post(self.url, files=self.file, data={"material_key": "key"}).status_code, 422)
        self.assertEqual(self.client.post(self.url, files={"file": ("notes.abc", b"abc")}).status_code, 422)
        self.assertEqual(self.client.post(self.url, files=self.file,
                                          headers={"Origin": "https://example.org"}).status_code, 403)
        with tiles.gpu_lock:
            self.assertEqual(self.client.post(self.url, files=self.file).status_code, 409)
        self.engine.transcribe_sheetsage2.assert_not_called()

    def test_progress_and_interruption(self):
        log = self.base / "render.log"
        log.write_text("[YuE2] Running Synthesizing audio: 12/32 steps (38%) | elapsed 5.0s")
        state = {"stage": "render"}
        tiles._progress(state, self.base)
        self.assertIn("12/32", state["message"])
        folder = self.base / ("a" * 12)
        folder.mkdir()
        (folder / "pipeline.json").write_text(json.dumps({"status": "running"}))
        self.assertEqual(self.client.get(self.url + "/" + folder.name).json()["status"], "error")
