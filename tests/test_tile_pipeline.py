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
from app.tile_instrumental import normalize_sections
from app.models import BarInfo, SymbolicNote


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


class InstrumentalSectionsTests(unittest.TestCase):
    def test_silence_includes_pickup_notes(self):
        self.assertEqual(normalize_sections(RAW), RAW)
        only = RAW.replace("% verse", "% silence")
        self.assertEqual(normalize_sections(only), RAW.replace("% verse", "% instrumental"))
        pickup = "% silence\r\nV: Ins\r\nZ|z8z2C2F2G2|\r\n"
        verse = "% verse\r\nV: Ins\r\nA6G2A2G2A2B2|\r\n"
        self.assertEqual(normalize_sections(pickup + verse + pickup + verse + pickup),
                         pickup.replace("silence", "intro") + verse + pickup.replace("silence", "interlude")
                         + verse + pickup.replace("silence", "outro"))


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
        self.piano = self.enterContext(patch.object(
            tiles, "render_piano", side_effect=lambda score, path: path.write_bytes(b"pure piano")
        ))

    def make_client(self):
        def save(doc, job):
            self.saved[job] = doc
            (self.base / job / "doc.json").write_text(json.dumps(doc.to_dict()), encoding="utf-8")

        app = FastAPI()
        app.include_router(tiles.tile_pipeline_router(
            self.base, self.base, self.engine, self.yue, save,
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

    def test_default_instrumental_ends_after_retranscription_preserves_all_pitches_and_audio(self):
        self.assertTrue(self.client.get(self.url).json()["original_score"])
        self.assertTrue(self.client.get(self.url).json()["piano_only"])
        with patch.object(tiles, "arrange_lead_sheet") as arrange, patch.object(tiles, "export_star_tile_payload") as export:
            initial = self.client.post(self.url, files=self.file)
            state = self.wait(initial)
            self.assertEqual(initial.json()["output"], "original")
            self.assertEqual(state["status"], "done", state)
            self.assertEqual(state["output"], "original")
            self.assertIsNone(state["tile_url"])
            arrange.assert_not_called()
            export.assert_not_called()
        self.assertFalse((self.base / state["id"] / "tiles.json").exists())
        self.assertIn("solo piano", tiles.PIANO_STYLE)
        self.assertEqual(self.events, [b"source", (RAW.strip(), tiles.PIANO_STYLE, 7), b"rendered"])
        self.client = self.make_client()
        self.assertEqual(state["audio_kind"], "piano")
        self.assertEqual(self.client.get(state["audio_url"]).content, b"pure piano")
        self.assertEqual((self.base / state["source_job_id"] / "source.mp3").read_bytes(), b"source")
        raw = self.client.get(state["result_url"]).json()
        self.piano.assert_called_once_with(raw, self.base / state["job_id"] / "piano.flac")
        self.assertEqual(raw, self.client.get(state["original_url"]).json())
        self.assertEqual(raw["schema"], "studio-score/v1")
        self.assertEqual(raw["bpm"], 114)
        self.assertEqual(raw["measures"], [{"bar": 1, "label": "1", "beat": 0, "end": 4}])
        self.assertEqual(raw["notes"], [
            dict(midi=n.midi, beat=n.beat, length=n.duration, hand=0)
            for n in self.saved[state["job_id"]].inst_notes
        ])
        self.assertTrue(all(n["midi"] > 72 for n in raw["notes"]))

    def test_direct_explicit_original_preserves_polyphony_fractional_beats_and_tempo(self):
        self.ready.return_value = False
        doc = parse_abc_to_doc(RAW, title_hint="test", source_kind="sheetsage2")
        doc.bpm = 103.125
        doc.bars = [BarInfo(1, 0, 1.125), BarInfo(2, 1.125, 4.125)]
        doc.vocal_notes = [SymbolicNote(80, 1 / 3, 1 / 7), SymbolicNote(87, 1 / 3, 2 / 3)]
        doc.inst_notes = [SymbolicNote(36, 1 / 3, 1.25, track="instrumental")]
        self.engine.transcribe_sheetsage2.side_effect = None
        self.engine.transcribe_sheetsage2.return_value = doc
        with patch.object(tiles, "arrange_lead_sheet") as arrange:
            state = self.wait(self.client.post(self.url, files=self.file, data={"mode": "direct", "output": "original"}))
        self.assertEqual(state["status"], "done", state)
        arrange.assert_not_called()
        self.worker.assert_not_called()
        raw = self.client.get(state["result_url"]).json()
        self.assertEqual(raw["bpm"], 103.125)
        self.assertEqual(raw["labels"], ["主旋律", "器乐"])
        self.assertEqual(raw["measures"][1], dict(bar=2, label="2", beat=1.125, end=4.125))
        self.assertEqual(raw["notes"], [
            dict(midi=80, beat=1 / 3, length=1 / 7, hand=0),
            dict(midi=87, beat=1 / 3, length=2 / 3, hand=0),
            dict(midi=36, beat=1 / 3, length=1.25, hand=1),
        ])

    def test_explicit_tiles_only_adapt_the_second_and_legacy_original_uses_final_job(self):
        data = {"style_prompt": "steel guitar", "gait": "walk", "seed": 71, "output": "tiles"}
        with patch.object(tiles, "arrange_lead_sheet", wraps=tiles.arrange_lead_sheet) as arrange:
            state = self.wait(self.client.post(self.url, files=self.file, data=data))
            self.assertEqual(state["status"], "done", state)
            self.assertEqual(self.events, [b"source", (RAW.strip(), tiles.PIANO_STYLE, 71), b"rendered"])
            self.engine.unload_model.assert_called_once()
            arrange.assert_called_once_with(self.saved[state["job_id"]], style="star_tile",
                                            gait="walk", tile_mode="protect", transpose="auto")
            self.assertNotEqual(state["job_id"], state["source_job_id"])
        self.client = self.make_client()  # Durable status, result and preview after restarting.
        self.assertEqual(self.client.get(state["audio_url"]).content, b"pure piano")
        result = self.client.get(state["tile_url"]).json()
        self.assertEqual(result["bpm"], 114)
        self.assertEqual(result["schema"], "star-tile-bridge/v1")
        self.assertTrue(result["notes"])
        self.assertLessEqual({n["midi"] for n in result["notes"]}, {60, 62, 64, 65, 67, 69, 71, 72})
        # Simulate a pre-upgrade task. Only existing transcription files may be used.
        original = state.pop("original_url")
        state.pop("result_url")
        state.pop("output")
        state.pop("audio_kind")
        (self.base / state["job_id"] / "piano.flac").unlink()
        status_file = self.base / state["id"] / "pipeline.json"
        status_file.write_text(json.dumps(state), encoding="utf-8")
        self.assertEqual(self.client.get(self.url + "/" + state["id"]).json()["output"], "tiles")
        self.assertEqual(self.client.get(original).json()["bpm"], 114)
        self.piano.reset_mock()
        for _ in range(2):
            self.assertEqual(self.client.get(state["audio_url"]).content, b"pure piano")
        self.piano.assert_called_once()
        self.assertEqual(self.piano.call_args[0][0]["bpm"], 114)
        self.assertEqual((self.base / state["job_id"] / "source.flac").read_bytes(), b"rendered")
        self.assertEqual(self.client.get(state["tile_url"]).json(), result)
        (self.base / state["job_id"] / "doc.json").unlink()
        self.assertEqual(self.client.get(original).status_code, 404)
        state["job_id"] = state["source_job_id"]
        status_file.write_text(json.dumps(state), encoding="utf-8")
        self.assertEqual(self.client.get(original).status_code, 409)
        self.assertEqual(self.engine.transcribe_sheetsage2.call_count, 2)

    def test_material_direct_without_yue(self):
        self.ready.return_value = False
        self.assertEqual(self.client.post(self.url, files=self.file).status_code, 503)
        audio = self.base / "song.wav"
        audio.write_bytes(b"source")
        with patch.object(tiles, "material_audio", return_value=(audio, {"title": "track"})):
            state = self.wait(self.client.post(self.url, data={"mode": "direct", "material_key": "key"}))
        self.assertEqual(state["status"], "done", state)
        self.assertEqual(state["job_id"], state["source_job_id"])
        self.assertEqual(state["output"], "tiles")
        self.assertEqual(self.client.get(state["result_url"]).json()["schema"], "star-tile-bridge/v1")
        self.assertEqual(self.client.get(state["audio_url"]).content, b"source")
        self.assertEqual(self.events, [b"source"])
        self.worker.assert_not_called()
        self.piano.assert_not_called()

    def test_piano_error_never_exposes_unverified_mix(self):
        self.piano.side_effect = RuntimeError("FFmpeg unavailable")
        with self.assertLogs(level="ERROR"):
            state = self.wait(self.client.post(self.url, files=self.file))
        self.assertEqual(state["stage"], "piano")
        self.assertIsNone(state["audio_url"])
        self.assertEqual(self.client.get(self.url + "/" + state["id"] + "/audio").status_code, 409)

    def test_render_error_preserves_first_job_without_silent_substitution(self):
        self.worker.side_effect = RuntimeError("insufficient VRAM")
        with self.assertLogs(level="ERROR"):
            state = self.wait(self.client.post(self.url, files=self.file))
        self.assertEqual(state["status"], "error")
        self.assertEqual(state["stage"], "render")
        self.assertIn(state["source_job_id"], self.saved)
        self.assertIsNone(state["tile_url"])
        self.assertEqual(self.client.get(self.url + "/" + state["id"] + "/result").status_code, 409)
        self.assertEqual(self.client.get(self.url + "/" + state["id"] + "/original").status_code, 409)

    def test_no_double_submit_or_invalid_input(self):
        self.assertEqual(self.client.post(self.url).status_code, 422)
        self.assertEqual(self.client.post(self.url, files=self.file, data={"output": "invalid"}).status_code, 422)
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
