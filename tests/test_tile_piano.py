from copy import deepcopy
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

from app import tile_piano as piano


def score():
    return {
        "schema": "studio-score/v1", "bpm": 120,
        "measures": [{"bar": 1, "beat": 0, "end": 4, "label": "1"}],
        "notes": [{"beat": .5, "length": 1, "midi": 69, "hand": 0},
                  {"beat": .5, "length": .5, "midi": 53, "hand": 1}],
    }


class PianoTests(unittest.TestCase):
    @patch.object(piano, "_soundfont", return_value=None)
    def test_fallback_preserves_pickup_polyphony_duration_and_rests(self, _):
        original = score()
        pcm = piano._mix(original)
        self.assertEqual(original, score())
        start = piano.RATE // 4
        self.assertEqual(len(pcm), 2*piano.RATE)
        self.assertFalse(pcm[:start].any())
        self.assertTrue(pcm[start:start+15].any())
        self.assertFalse(pcm[3*start+piano.RELEASE:].any())
        self.assertLess(np.max(abs(pcm)), 1)
        spectrum = abs(np.fft.rfft(pcm[start:2*start], n=piano.RATE))
        self.assertGreater(spectrum[440], spectrum[175])
        self.assertGreater(spectrum[175], .2*spectrum[440])
        # A4 and F3 are present. No middle C was inserted as accompaniment.
        self.assertLess(spectrum[262], .03*spectrum[440])
        shorter = deepcopy(original)
        shorter["notes"][0]["length"] = .5
        stop = piano._mix(shorter)[3*start:3*start+500]
        self.assertLess(np.linalg.norm(stop), .05*np.linalg.norm(pcm[3*start:3*start+500]))

    def test_rejects_untrusted_bank_even_when_size_matches(self):
        with TemporaryDirectory() as tmp, patch.dict(os.environ, SHEETSAGE2_LOCAL_DIR=tmp), \
                patch.object(piano.importlib.util, "find_spec", return_value=None):
            path = Path(tmp)/".venv/Lib/site-packages/pretty_midi/TimGM6mb.sf2"
            path.parent.mkdir(parents=True)
            path.write_bytes(bytes(5994284))
            self.assertIsNone(piano._soundfont())

    def test_installed_samples_keep_key_and_fractional_beat(self):
        with patch.dict(os.environ, SHEETSAGE2_LOCAL_DIR="../sheetsage2"):
            if not piano._soundfont():
                self.skipTest("Exact optional TimGM6mb not installed")
            src = score()
            src["bpm"] = 103.125
            src["notes"] = [dict(beat=1/3, length=1, midi=73, hand=0)]
            pcm = piano._mix(src)
        start = round(piano.RATE * 60 / 103.125 / 3)
        self.assertFalse(pcm[:start].any())
        self.assertTrue(pcm[start:start+500].any())
        spectrum = abs(np.fft.rfft(pcm[start:start+piano.RATE//3], n=piano.RATE))
        self.assertAlmostEqual(spectrum.argmax(), 554.365, delta=3)

    def test_bad_notes_or_unbounded_duration_rejected_before_loading_samples(self):
        with patch.object(piano, "_soundfont") as load:
            for override in (dict(notes=[]), dict(bpm=0), dict(bpm=float("nan")),
                             dict(measures=[dict(end=100000)]),
                             dict(notes=[dict(beat=-1, length=1, midi=60)]),
                             dict(notes=[dict(beat=0, length=0, midi=60)]),
                             dict(notes=[dict(beat=0, length=100000, midi=60)]),
                             dict(notes=[dict(beat=0, length=1, midi=128)])):
                with self.subTest(override=override), self.assertRaises(ValueError):
                    piano._mix(score() | override)
            load.assert_not_called()

    @unittest.skipUnless(shutil.which("ffmpeg"), "requires local FFmpeg")
    def test_flac_encodes_lossless_timeline_via_configured_ffmpeg(self):
        exe = shutil.which("ffmpeg")
        with TemporaryDirectory() as tmp, patch.dict(os.environ, FFMPEG_PATH=exe), \
                patch.object(piano, "_soundfont", return_value=None):
            target = Path(tmp)/"piano.flac"
            piano.render_piano(score(), target)
            self.assertEqual(target.read_bytes()[:4], b"fLaC")
            raw = subprocess.check_output([exe, "-loglevel", "error", "-i", str(target),
                                           "-f", "f32le", "pipe:1"])
            decoded = np.frombuffer(raw, dtype="<f4")
            np.testing.assert_allclose(decoded, piano._mix(score()), atol=1/32768)

    def test_missing_ffmpeg_does_not_replace_output(self):
        with TemporaryDirectory() as tmp, patch.object(shutil, "which", return_value=None):
            target = Path(tmp)/"piano.flac"
            target.write_bytes(b"old")
            with self.assertRaisesRegex(RuntimeError, "FFmpeg"):
                piano.render_piano(score(), target)
            self.assertEqual(target.read_bytes(), b"old")
