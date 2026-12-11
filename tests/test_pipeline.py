from __future__ import annotations

import math
from pathlib import Path
import sys
import tempfile
import time
import unittest
import wave
import xml.etree.ElementTree as ET

import numpy as np
from fastapi.testclient import TestClient

from app.arranger import STYLE_PRESETS, arrange_lead_sheet
from app.demos import DEMO_SONGS
from app.exporters import (
    export_dual_track_midi,
    export_piano_musicxml,
)
from app.main import app, config_store
from app.parsers import merge_sheetsage2_result, parse_abc_to_doc, parse_midi_bytes_to_doc, parse_raw_midi_tracks
from app.theory import WHITE_PCS
from app.transcriber import find_ffmpeg, transcribe_audio_local_dsp


def _make_synth_wav(path: Path, sr: int = 22050, bpm: float = 120.0) -> None:
    beat_sec = 60.0 / bpm
    total_sec = 16 * beat_sec
    t = np.linspace(0, total_sec, int(sr * total_sec), endpoint=False, dtype=np.float32)
    audio = np.zeros_like(t)
    prog = [
        (0, 4, [48, 52, 55], [72, 74, 76, 72]),
        (4, 8, [45, 52, 57], [69, 72, 76, 74]),
        (8, 12, [41, 48, 53], [65, 69, 72, 69]),
        (12, 16, [43, 50, 55], [67, 71, 74, 72]),
    ]
    for b0, b1, chord_m, mel_m in prog:
        i0, i1 = int(b0 * beat_sec * sr), int(b1 * beat_sec * sr)
        seg_t = t[i0:i1] - t[i0]
        for cm in chord_m:
            f = 440.0 * (2.0 ** ((cm - 69) / 12.0))
            audio[i0:i1] += 0.12 * np.sin(2 * math.pi * f * seg_t)
        for k, mm in enumerate(mel_m):
            ni0 = int((b0 + k) * beat_sec * sr)
            ni1 = int((b0 + k + 1) * beat_sec * sr)
            nt = t[ni0:ni1] - t[ni0]
            env = np.exp(-2.2 * nt)
            f = 440.0 * (2.0 ** ((mm - 69) / 12.0))
            audio[ni0:ni1] += 0.35 * env * (np.sin(2 * math.pi * f * nt) + 0.4 * np.sin(4 * math.pi * f * nt))

    audio = np.clip(audio, -0.95, 0.95)
    pcm16 = (audio * 32767.0).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm16.tobytes())


class PipelineTestCase(unittest.TestCase):
    def test_demo_abc_parsing_and_all_six_styles(self):
        for demo in DEMO_SONGS:
            doc = parse_abc_to_doc(demo["abc"], title_hint=demo["title"])
            self.assertGreaterEqual(len(doc.bars), 12)
            self.assertGreater(len(doc.vocal_notes), 10)
            self.assertGreater(len(doc.chords), 3)
            self.assertGreaterEqual(len(doc.sections), 2)

            for style_id in STYLE_PRESETS:
                arranged = arrange_lead_sheet(doc, style=style_id, melody_source="auto", transpose="auto_white")
                rh = [n for n in arranged.notes if n.hand == 0]
                lh = [n for n in arranged.notes if n.hand == 1]
                self.assertGreater(len(rh), 0, f"{demo['id']} / {style_id} missing RH")
                self.assertGreater(len(lh), 0, f"{demo['id']} / {style_id} missing LH")

                if style_id == "star_tile":
                    for n in arranged.notes:
                        self.assertIn(n.midi % 12, WHITE_PCS)
                        self.assertTrue(60 <= n.midi <= 72, f"star_tile note {n.midi} out of C4..C5")

    def test_bar_slicing_and_intro_instrumental_fill(self):
        doc = parse_abc_to_doc(DEMO_SONGS[0]["abc"])
        full_auto = arrange_lead_sheet(doc, style="pop_ballad", melody_source="auto", start_bar=1, end_bar=8)
        intro_rh = [n for n in full_auto.notes if n.hand == 0 and n.beat < 16.0]
        self.assertGreaterEqual(len(intro_rh), 10)

        chorus_slice = arrange_lead_sheet(doc, style="cinematic_ost", start_bar=13, end_bar=20)
        self.assertEqual(len(chorus_slice.bars), 8)
        self.assertAlmostEqual(chorus_slice.total_beats, 32.0)

    def test_midi_roundtrip_and_dual_track_structure(self):
        doc = parse_abc_to_doc(DEMO_SONGS[1]["abc"])
        arranged = arrange_lead_sheet(doc, style="jazz_lounge")
        midi_bytes = export_dual_track_midi(arranged)

        raw = parse_raw_midi_tracks(midi_bytes)
        self.assertEqual(len(raw["tracks"]), 3)
        self.assertGreater(len(raw["tracks"][1]["notes"]), 0)
        self.assertGreater(len(raw["tracks"][2]["notes"]), 0)

        reparsed = parse_midi_bytes_to_doc(midi_bytes, title_hint="Canon Roundtrip")
        self.assertGreater(len(reparsed.vocal_notes), 10)
        self.assertGreater(len(reparsed.chords), 2)

    def test_musicxml_measure_duration_integrity(self):
        for demo_idx, style_id in ((0, "pop_ballad"), (1, "rhythmic_pop"), (2, "cinematic_ost")):
            doc = parse_abc_to_doc(DEMO_SONGS[demo_idx]["abc"])
            arranged = arrange_lead_sheet(doc, style=style_id)
            xml_text = export_piano_musicxml(arranged)
            root = ET.fromstring(xml_text)
            self.assertEqual(root.tag, "score-partwise")
            parts = root.findall("part")
            self.assertEqual(len(parts), 1)
            measures = parts[0].findall("measure")
            self.assertEqual(len(measures), len(arranged.bars))

            divisions = int(measures[0].find("./attributes/divisions").text)
            expected_divs = int(round(arranged.bar_beats * divisions))

            for m_el in measures:
                at = 0
                last_start = None
                max_extent = 0
                for child in m_el:
                    if child.tag == "backup":
                        d = int(child.find("duration").text)
                        self.assertEqual(at, expected_divs)
                        at -= d
                        self.assertEqual(at, 0)
                    elif child.tag == "note":
                        dur = int(child.find("duration").text)
                        self.assertGreater(dur, 0)
                        is_chord = child.find("chord") is not None
                        start = last_start if is_chord else at
                        self.assertIsNotNone(start)
                        if not is_chord:
                            last_start = start
                            at += dur
                        max_extent = max(max_extent, start + dur)
                self.assertEqual(at, expected_divs)
                self.assertEqual(max_extent, expected_divs)

    def test_sheetsage2_result_merger_mock(self):
        mock_result = {
            "abc": DEMO_SONGS[0]["abc"],
            "events": [
                {"type": "section", "beat": 0.0, "value": "Intro"},
                {"type": "section", "beat": 16.0, "value": "Verse"},
                {"type": "section", "beat": 48.0, "value": "Chorus"},
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            doc = merge_sheetsage2_result(mock_result, Path(tmp), title_hint="Mock Song")
            self.assertEqual(doc.source_kind, "sheetsage2")
            self.assertEqual([s.name for s in doc.sections], ["Intro", "Verse", "Chorus"])

    def test_local_dsp_audio_transcription(self):
        if not find_ffmpeg():
            self.skipTest("ffmpeg not installed")
        with tempfile.TemporaryDirectory() as tmp:
            wav_path = Path(tmp) / "synth_test.wav"
            _make_synth_wav(wav_path)
            doc = transcribe_audio_local_dsp(wav_path, title_hint="Synth Test")
            self.assertGreaterEqual(len(doc.bars), 3)
            self.assertGreater(len(doc.vocal_notes), 4)
            self.assertGreater(len(doc.chords), 0)

    def test_fastapi_endpoints_and_yue2_cli_orchestration_loop(self):
        client = TestClient(app)
        r_health = client.get("/healthz")
        self.assertEqual(r_health.status_code, 200)
        self.assertTrue(r_health.json()["ok"])

        # Load demo & test export formats
        r_demo = client.post("/api/demos/sunset-station?style=pop_ballad")
        self.assertEqual(r_demo.status_code, 200)
        bundle = r_demo.json()
        job_id = bundle["job_id"]
        self.assertIn("jianpu_melody", bundle["tile_bridge"])

        r_arr = client.post(
            f"/api/jobs/{job_id}/arrange",
            json={"style": "star_tile", "melody_source": "auto", "start_bar": 5, "end_bar": 12, "transpose": "auto_white"},
        )
        self.assertEqual(r_arr.status_code, 200)
        self.assertEqual(r_arr.json()["arranged"]["total_bars"], 8)

        for fmt in ("mid", "musicxml", "abc", "tile.json"):
            r_exp = client.get(f"/api/jobs/{job_id}/export/{fmt}")
            self.assertEqual(r_exp.status_code, 200)
            self.assertGreater(len(r_exp.content), 40)

        # Test YuE2 cli_command orchestration end-to-end with a mock bridge script generating a valid WAV
        orig_cfg = config_store.get().model_dump()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                mock_script = Path(tmp) / "mock_yue2.py"
                mock_script.write_text(
                    "import argparse, math, wave, struct\n"
                    "p = argparse.ArgumentParser()\n"
                    "p.add_argument('--abc', required=True)\n"
                    "p.add_argument('--output', required=True)\n"
                    "args, _ = p.parse_known_args()\n"
                    "sr = 22050\n"
                    "frames = bytearray()\n"
                    "for i in range(sr * 2):\n"
                    "    v = int(12000 * math.sin(2 * math.pi * 440.0 * i / sr))\n"
                    "    frames.extend(struct.pack('<h', v))\n"
                    "with wave.open(args.output, 'wb') as wf:\n"
                    "    wf.setnchannels(1); wf.setsampwidth(2); wf.setframerate(sr); wf.writeframes(frames)\n"
                    "print('MOCK YUE2 OK')\n",
                    encoding="utf-8",
                )
                r_cfg = client.post(
                    "/api/orchestration/config",
                    json={
                        "yue2_backend": "cli_command",
                        "yue2_python": sys.executable,
                        "yue2_cmd_template": f'"{sys.executable}" "{mock_script}" --abc "{{abc_file}}" --output "{{output_file}}"',
                        "auto_unload_between_stages": True,
                    },
                )
                self.assertEqual(r_cfg.status_code, 200)
                self.assertTrue(r_cfg.json()["yue2"]["ready"])

                r_gen = client.post(
                    f"/api/jobs/{job_id}/yue2/generate",
                    json={"style_prompt": "Solo Ghibli Piano", "cot_mode": "melody", "seed": 7, "output_ext": "wav"},
                )
                self.assertEqual(r_gen.status_code, 200)
                rid = r_gen.json()["render_id"]

                status = None
                for _ in range(40):
                    time.sleep(0.1)
                    st = client.get(f"/api/jobs/{job_id}/yue2/status/{rid}").json()
                    status = st["status"]
                    if status in ("done", "failed"):
                        break
                self.assertEqual(status, "done")

                r_aud = client.get(f"/api/jobs/{job_id}/yue2/audio/{rid}")
                self.assertEqual(r_aud.status_code, 200)
                self.assertGreater(len(r_aud.content), 1000)

                if find_ffmpeg():
                    r_re = client.post(f"/api/jobs/{job_id}/yue2/retranscribe/{rid}?engine=dsp&style=pop_ballad")
                    self.assertEqual(r_re.status_code, 200)
                    self.assertNotEqual(r_re.json()["job_id"], job_id)
        finally:
            config_store.update(orig_cfg)

    def test_one_stop_audio_to_piano_pipeline(self):
        if not find_ffmpeg():
            self.skipTest("ffmpeg not installed")
        client = TestClient(app)
        with tempfile.TemporaryDirectory() as tmp:
            wav_path = Path(tmp) / "one_stop.wav"
            _make_synth_wav(wav_path)
            with open(wav_path, "rb") as fp:
                r = client.post(
                    "/api/pipeline/audio-to-piano",
                    files={"file": ("one_stop.wav", fp, "audio/wav")},
                    data={"engine": "dsp", "style": "star_tile", "transpose": "auto_white"},
                )
            self.assertEqual(r.status_code, 200)
            body = r.json()
            self.assertEqual(body["arranged"]["style"], "star_tile")
            self.assertIn("mid", body["export_urls"])


if __name__ == "__main__":
    unittest.main()
