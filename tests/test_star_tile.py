from unittest import TestCase
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.arranger import arrange_lead_sheet
from app.exporters import export_star_tile_payload
from app.main import app
from app.models import BarInfo, SymbolicNote
from app.parsers import parse_abc_to_doc
from app.theory import parse_chord_symbol
from app.tile_arrangement import arrange_tiles, KEYS


class TileExportTest(TestCase):
    def test_contour_and_repetitions(self):
        # Two occurrences on either side of an octave boundary. Independently
        # folding C6-D6 introduces a C5-D4 downward seventh.
        motif = [84, 84, 86, 88, 91, 88, 86, 84]
        notes = [SymbolicNote(p, i / 2, .5) for i, p in enumerate(motif + motif)]
        bars = [BarInfo(1, 0, 4), BarInfo(2, 4, 8)]
        lead, _, info = arrange_tiles(notes, [], bars, [], 76, "run")
        self.assertEqual([n.midi for n in lead], [60, 60, 62, 64, 67, 64, 62, 60] * 2)
        self.assertGreater(info["before"]["reversed"], 0)
        self.assertEqual(info["after"]["reversed"] + info["after"]["flattened"], 0)
        self.assertEqual(info["after"]["leaps"], 0)
        self.assertGreater(info["motifs"], 0)
        self.assertEqual(info["consistent"], info["motifs"])
        self.assertEqual([n.beat for n in notes], [n.beat for n in lead])

    def test_dense_run_holds_and_accompaniment(self):
        bars = [BarInfo(i + 1, 4 * i, 4 * i + 4) for i in range(4)]
        notes = [SymbolicNote(m, i / 4, .25) for i, m in enumerate(KEYS)]
        notes.append(SymbolicNote(72, 4, 6))
        chords = [parse_chord_symbol("C", 0, 16)]
        for gait in ("run", "walk"):
            lead, backing, info = arrange_tiles(notes, chords, bars, [], 90, gait)
            self.assertEqual(info["contact_ms"], 309 if gait == "run" else 1049)
            self.assertEqual([n.midi for n in lead], list(KEYS) + [72])
            self.assertEqual(lead[-1].duration, 6)
            self.assertGreater(len(backing), 0)
            self.assertEqual(info["dense"] > 0, gait == "walk")
            cell = lambda n: 2 * int(n.beat * info["speed"] * 30 / 90 + .5)
            for n in backing:
                for m in lead:
                    delta = abs(cell(m) - cell(n))
                    if delta == 0:
                        self.assertEqual(n.beat, m.beat)
                        self.assertTrue(all(abs(cell(x)-cell(n)) >= 4 for x in lead if x != m))
                    if delta < 6 + info["speed"] * .09 or m.beat <= n.beat < m.beat + m.duration:
                        self.assertNotIn(abs(n.midi - m.midi), (0, 1, 11, 12))
            for a, b in zip(backing, backing[1:]):
                self.assertGreaterEqual(cell(b)-cell(a), 6 + info["speed"] * .09)
            if gait == "run":
                running = len(backing)
            else:
                self.assertLess(len(backing), running)

    def test_only_eight_keys_even_with_chromatic_notes_and_empty_lead(self):
        bars = [BarInfo(1, 0, 4)]
        for melody in [[], [SymbolicNote(70+i, i / 4, .25) for i in range(16)]]:
            args = (melody, [], bars, [], 120, "walk")
            lead, _, info = arrange_tiles(*args)
            self.assertEqual(lead, arrange_tiles(*args)[0])
            self.assertEqual(len(lead), len(melody))
            self.assertTrue(all(n.midi in KEYS for n in lead))
            self.assertEqual(info["after"]["reversed"], 0)
            self.assertEqual(info["after"]["flattened"], max(0, len(melody) - 8))

    def test_preview_saved_range_and_export_match(self):
        client = TestClient(app)
        with TemporaryDirectory() as tmp, patch("app.main.JOBS_DIR", Path(tmp)):
            job = client.post("/api/demos/sunset-station?style=star_tile").json()["job_id"]
            base = "/api/jobs/" + job
            req = dict(style="star_tile", start_bar=2, end_bar=6, bpm=76, gait="walk")
            preview = client.post(base + "/arrange", json=req).json()
            self.assertEqual(client.get(base + "?restore=true").json()["arranged"], preview["arranged"])
            data = client.get(base + "/tile-payload").json()
            self.assertEqual(data, preview["tile_bridge"])
            self.assertEqual(data, client.get(base + "/export/tile.json", params=req).json())
            self.assertEqual(data["tile_info"]["speed"], 5.72)
            self.assertEqual(client.get(base + "/tile-payload?gait=run").json()["tile_info"]["speed"], 19.4)
            self.assertEqual(client.get(base + "/tile-payload?gait=other").status_code, 422)

    def test_long_export_and_pitches(self):
        doc = parse_abc_to_doc("X:1\nM:4/4\nL:1/8\nK:G\n" + '"G"GABcdefg|' * 82)
        score = arrange_lead_sheet(doc, style="star_tile", transpose=2)
        payload = export_star_tile_payload(doc, score)
        self.assertEqual(payload["white_key_shift_applied"], 0)
        self.assertEqual(payload["jianpu_melody"].count("|"), 81)
        self.assertEqual(payload["chord_track"].count("|"), 81)
        self.assertEqual([n["midi"] for n in payload["notes"]], [n.midi for n in score.notes])
        self.assertEqual(len(payload["bars"]), 82)
        self.assertTrue(all(n["midi"] in (60,62,64,65,67,69,71,72) for n in payload["notes"]))
        self.assertEqual({n["hand"] for n in payload["notes"]}, {0, 1})
