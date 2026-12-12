import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, Mock, patch

from fastapi.testclient import TestClient

from app.demos import DEMO_SONGS
from app import materials, media_worker
from app.main import app
from app.parsers import parse_abc_to_doc


class MaterialsTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        env = patch.dict(os.environ, MUSIC_WORKSPACE=str(self.root))
        env.start()
        self.addCleanup(env.stop)
        self.client = TestClient(app)
        self.lib = self.root / "outputs/materials"
        self.key = "item_" + "a" * 32
        self.folder = self.lib / self.key
        self.folder.mkdir(parents=True)
        self.song = self.folder / "test.mp3"
        self.song.write_bytes(b"fixture audio")
        self.meta = {
            "path": str(self.song),
            "title": "Demo",
            "lyrics_status": "instrumental",
        }
        self.save()
        self.base = "/api/materials/" + self.key

    def save(self):
        (self.folder / "material.json").write_text(
            json.dumps(self.meta), encoding="utf-8"
        )

    def test_browser_and_library(self):
        for file in ("/app.js", "/materials.js"):
            self.assertIn("javascript", self.client.get(file).headers["content-type"])
        self.assertEqual(
            self.client.get("/api/materials").json()["items"][0]["key"], self.key
        )
        self.assertEqual(
            self.client.get(self.base + "/audio").content, b"fixture audio"
        )
        self.assertEqual(
            self.client.get(self.base + "/lyrics").json()["text"], "[Instrumental]"
        )
        self.meta["lyrics_status"] = "missing"
        self.save()
        self.assertEqual(
            self.client.get(self.base + "/lyrics").json()["status"], "missing"
        )
        self.meta["path"] = str(Path(__file__).resolve())
        self.save()
        self.assertEqual(self.client.get(self.base + "/audio").status_code, 404)
        self.assertEqual(self.client.get("/api/materials").json()["items"], [])

    @patch("app.materials.invoke")
    def test_search_and_download(self, invoke):
        catalog = "catalog_" + "1" * 32
        row = {"id": "2" * 32, "title": "Demo"}
        (self.lib / catalog).mkdir()
        (self.lib / catalog / (row["id"] + ".json")).write_text("{}")
        invoke.side_effect = [{"catalog": catalog, "rows": [row]}, self.meta]
        search = self.client.post(
            "/api/materials/search",
            json={"keyword": "Demo", "source": "KuwoMusicClient"},
        )
        self.assertEqual(search.json()["rows"], [row])
        result = self.client.post(
            "/api/materials/download", json={"catalog": catalog, "id": row["id"]}
        )
        self.assertEqual(result.json()["key"], self.key)
        self.assertNotIn("path", result.json())
        bad = self.client.post(
            "/api/materials/download", json={"catalog": "../bad", "id": row["id"]}
        )
        self.assertEqual(bad.status_code, 422)
        bad_source = self.client.post(
            "/api/materials/search", json={"keyword": "Demo", "source": "url"}
        )
        self.assertEqual(bad_source.status_code, 400)
        self.assertEqual(invoke.call_count, 2)

    def test_without_external_workspace(self):
        with (
            patch.dict(os.environ, MUSIC_WORKSPACE=""),
            patch.object(materials, "ROOT", self.root),
        ):
            self.assertEqual(materials.library(), self.root / "data/materials")
            self.assertEqual(materials.listing(), {"items": [], "sources": {}})
            self.assertEqual(
                self.client.post(
                    "/api/materials/search",
                    json={"keyword": "Demo", "source": "KuwoMusicClient"},
                ).status_code,
                503,
            )
            python = materials.worker_python()
            self.assertEqual(python.parents[2], self.root / "media")
            python.parent.mkdir(parents=True)
            python.touch()
            self.assertIn("MiguMusicClient", materials.listing()["sources"])

    def test_bundled_worker_and_lyrics_without_remote_lookup(self):
        self.meta["lyrics_status"] = "missing"
        self.save()
        self.song.with_suffix(".lrc").write_text(
            "[ti:Demo]\n[00:00]演唱：Demo\n[00:01]First light\n曙光初现\n"
            "[00:02]Small steps\n一步一步\n[00:03]Soft wind\n微风吹过\n[00:04]Home again\n又到家了",
            encoding="utf-8",
        )
        with patch.object(
            materials, "worker_python", return_value=Path(sys.executable)
        ):
            result = self.client.post(self.base + "/lyrics")
            self.assertEqual(result.json()["status"], "available")
        self.assertFalse(list(self.lib.glob("job_*")))
        text = self.client.get(self.base + "/lyrics?structure=dj").json()["text"]
        self.assertIn("[intro]", text)
        self.assertIn("First light", text)
        self.assertNotIn("曙光初现", text)
        self.assertNotIn("演唱", text)
        self.assertNotIn("00:", text)
        both = self.client.get(self.base + "/lyrics?language=both").json()["text"]
        self.assertIn("曙光初现", both)
        self.assertIn("First light", both)

    @patch("app.media_worker.client")
    def test_search_download_and_publish_only_summary(self, client):
        source = "OpenGameArtMusicClient"
        data = dict(
            song_name="../demo",
            singers="Piano",
            ext="wav",
            lyric="[00:01]Hello",
            download_url="https://example.org/test.wav",
            default_download_cookies={"a": "private"},
            raw_data={
                "download": {
                    "files": [
                        {
                            "url": "https://example.org/preview.mp3",
                            "ext": ".mp3",
                            "is_transcoded_preview": True,
                        },
                        {"url": "https://example.org/song.mp3", "ext": ".mp3"},
                    ]
                }
            },
        )
        skip = dict(data, ext="../zip", raw_data={})
        songs = [Mock(todict=lambda: data), Mock(todict=lambda: skip)]
        client.return_value.search.return_value = {source: songs}
        client.return_value.music_clients = {source: Mock(default_download_headers={})}
        result = media_worker.search(self.lib, "demo", source)
        self.assertEqual(len(result["rows"]), 1)
        self.assertNotIn("download_url", result["rows"][0])
        row = result["rows"][0]
        entry = self.lib / result["catalog"] / (row["id"] + ".json")
        self.assertNotIn("private", entry.read_text(encoding="utf-8"))
        response = MagicMock()
        response.headers = {"Content-Type": "audio/mpeg"}
        response.iter_content.return_value = [b"fixture audio"]
        network = MagicMock()
        network.get.return_value.__enter__.return_value = response
        with patch.dict(sys.modules, {"requests": network}):
            item = media_worker.download(self.lib, result["catalog"], row["id"])
        self.assertEqual(network.get.call_args.args[0], "https://example.org/song.mp3")
        path = Path(item["path"])
        self.assertEqual(path.parent.parent, self.lib)
        self.assertEqual(path.name, "audio.mp3")
        self.assertEqual(path.read_bytes(), b"fixture audio")
        meta = self.client.get("/api/materials").json()["items"]
        added = next(t for t in meta if t["key"] == path.parent.name)
        self.assertEqual(added["lyrics_status"], "available")
        self.assertNotIn("path", added)
        self.assertNotIn("download_url", added)
        self.assertNotIn(
            "private", (path.parent / "material.json").read_text(encoding="utf-8")
        )
        with (
            patch.dict(sys.modules, {"requests": network}),
            patch.object(media_worker, "MAX_BYTES", 1),
        ):
            with self.assertRaises(ValueError):
                media_worker.download(self.lib, result["catalog"], row["id"])
        self.assertEqual(len(list(self.lib.glob("item_*"))), 2)

    def test_repeated_sections_keep_all_lyrics(self):
        self.meta["lyrics_status"] = "available"
        self.save()
        hook = ["First light", "Small steps", "Soft wind", "Home again"]
        lines = ["Start", *hook, "Pause", *hook]
        self.song.with_suffix(".lrc").write_text("\n".join(lines), encoding="utf-8")
        text = self.client.get(self.base + "/lyrics?structure=dj").json()["text"]
        self.assertEqual(text.count("[chorus]"), 2)
        self.assertEqual(text.count("[instrumental]"), 2)
        self.assertEqual(
            [line for line in text.splitlines() if line and not line.startswith("[")],
            lines,
        )

    @patch("app.main._transcribe_audio_file")
    def test_material_to_arrangement(self, transcribe):
        transcribe.return_value = parse_abc_to_doc(
            DEMO_SONGS[0]["abc"], title_hint="Demo"
        )
        with patch("app.main.JOBS_DIR", self.root):
            result = self.client.post(
                self.base + "/arrange?style=jazz_lounge&engine=dsp&melody_only=true"
            )
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.json()["arranged"]["style"], "jazz_lounge")
            self.assertEqual(transcribe.call_args.args[2:], ("Demo", "dsp", True))
            self.assertEqual(
                transcribe.call_args.args[0].read_bytes(), self.song.read_bytes()
            )
