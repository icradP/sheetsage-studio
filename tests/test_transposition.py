from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient
from app.main import app
from app.models import SymbolicNote
from app.tile_arrangement import KEYS
from app.tile_fidelity import protected_line
from app.tile_review import ReviewError
from app.tile_down import arrange_down
from app.tile_interval import arrange_interval
from app.models import BarInfo
from app.parsers import parse_raw_midi_tracks
from base64 import b64decode


def sample(shift):
    return dict(title='无标题', bpm=116, tile_mode='yue2',
                measures=[dict(beat=0,end=1),dict(beat=1,end=4),dict(beat=4,end=7)],
                notes=[dict(midi=p+shift,beat=i/3,length=1/3) for i,p in enumerate(KEYS)])


class TranspositionTests(TestCase):
    def setUp(self):
        self.client = TestClient(app)

    def test_interval_exact_fit_skips_model_and_preserves_timing(self):
        with patch("app.main.run_review", side_effect=AssertionError("unexpected model call")):
            for shift in [-36, 0, 6, 19, 36]:
                data = {**sample(shift), 'tile_mode': 'interval'}
                result = self.client.post('/api/tiles/transpose', json=data).json()
                info = result['tile_info']
                self.assertEqual(info['shift'], -shift)
                self.assertTrue(info['auto_stops'])
                self.assertEqual(info['protection']['reviewed'], 0)
                self.assertEqual(info['protection']['intervals'], 7)
                lead = [n for n in result['notes'] if not n['hand']]
                self.assertEqual([n['midi'] for n in lead], list(KEYS))
                self.assertEqual([n['beat'] for n in lead], [round(i/3, 6) for i in range(8)])
                self.assertEqual(list(result['melody_midi']), ['uniform'])
                mid = parse_raw_midi_tracks(b64decode(result['melody_midi']['uniform']))
                self.assertEqual([n['midi'] for n in mid['tracks'][1]['notes']], list(KEYS))

    def test_interval_moves_whole_repeated_phrase_without_model(self):
        for phrase in ([60, 62], [60, 62, 64, 65]):
            n = len(phrase)
            pitches = [p+12 for p in phrase] + phrase
            notes = [SymbolicNote(p, i+2*(i>=n), 1) for i, p in enumerate(pitches)]
            bars = [BarInfo(1, 0, n+2), BarInfo(2, n+2, 2*n+2)]
            with patch('app.tile_interval.cached_review', side_effect=AssertionError('unexpected review')):
                _, path, audit = arrange_interval(notes, [], bars, 100, manual=0)
            self.assertEqual(path, phrase+phrase)
            self.assertEqual(audit['moved'], 1)
            self.assertEqual(audit['literal'], 1)
            self.assertEqual(audit['changes'], [])

    def test_interval_reviews_only_unplayable_phrase_and_keeps_hooks(self):
        phrase = [60, 62, 64, 65]
        pitches = phrase + [61, 63, 66, 68] + phrase
        notes = [SymbolicNote(p, i, 1) for i, p in enumerate(pitches)]
        bars = [BarInfo(i+1, i*4, i*4+4) for i in range(3)]

        def reviewer(src, path, bars, bpm, shift, indices, *, local):
            self.assertTrue(local)
            self.assertEqual(indices, [4, 5, 6, 7])
            return {i: [10 if p==60 else 0 for p in KEYS] for i in indices}

        _, path, audit = arrange_interval(notes, [], bars, 100, manual=0, reviewer=reviewer)
        self.assertEqual(audit['local_bars'], [2])
        self.assertEqual(path[:4], phrase)
        self.assertEqual(path[-4:], phrase)
        self.assertTrue(set(path)<=set(KEYS))
        self.assertTrue(all(c['index'] in range(4, 8) for c in audit['changes']))
        for i in range(1, len(path)):
            self.assertGreaterEqual((path[i]-path[i-1])*(pitches[i]-pitches[i-1]), 0)

    def test_model_selects_whole_candidate_and_cannot_reverse_a_run(self):
        pitches = [90,90,85,81,76,71,68,63,58,55,50,49,45,44,41,41,44,47]
        notes = [SymbolicNote(p,i*.5,.5) for i,p in enumerate(pitches)]
        bars = [BarInfo(i+1,i*3,i*3+3) for i in range(3)]
        def reviewer(*args,candidates):
            self.assertGreater(len(candidates),1)
            return {k*len(notes)+i:[10 if k==1 and p==v else 0 for p in KEYS]
                    for k,c in enumerate(candidates) for i,v in enumerate(c)}
        shift,path,audit = arrange_down(notes,[],bars,98,reviewer=reviewer)
        self.assertLess(shift,0)
        self.assertEqual(shift,audit['alternatives'][1]['shift'])
        # Both endpoints of this 14-pitch descent are doubled. The one
        # unavoidable out-of-range pitch therefore has two attacks.
        self.assertEqual(audit['strict_outside'],2)
        self.assertEqual(len(audit['flattened']),6)
        self.assertTrue(set(path)<=set(KEYS))
        for i,(a,b) in enumerate(zip(pitches,pitches[1:])):
            self.assertGreaterEqual((a-b)*(path[i]-path[i+1]),0)
            if a==b:
                self.assertEqual(path[i],path[i+1])
            u,v = audit['strict'][i:i+2]
            self.assertEqual((a>b)-(a<b),(u>v)-(u<v))
        self.assertEqual([p+shift for p in pitches],audit['uniform'])

    def test_down_exact_and_midi_exports_and_model_errors(self):
        data = {**sample(18),'tile_mode':'yue2_down'}
        def reviewer(*args,candidates):
            return {i:[0]*8 for i in range(8*len(candidates))}
        with patch("app.main.run_review",side_effect=reviewer) as model:
            res = self.client.post('/api/tiles/transpose',json=data)
            self.assertEqual(res.status_code,200)
            self.assertEqual(model.call_count,1)
            result = res.json()
            self.assertEqual(result['tile_info']['shift'],-18)
            for kind in ('strict','uniform'):
                midi = parse_raw_midi_tracks(b64decode(result['melody_midi'][kind]))
                self.assertEqual([n['midi'] for n in midi['tracks'][1]['notes']],list(KEYS))
        with patch("app.main.run_review",side_effect=ReviewError("busy")):
            self.assertEqual(self.client.post('/api/tiles/transpose',json=data).status_code,409)

    def test_all_keys_and_octaves_literal_fit_keeps_tuplets(self):
        with patch("app.main.run_review", side_effect=AssertionError("Exact fit should skip model")):
            for shift in [*range(12),-48,-22,23,48]:
                req = sample(shift)
                res = self.client.post('/api/tiles/transpose', json=req)
                self.assertEqual(res.status_code,200)
                data = res.json()
                self.assertEqual(data['tile_info']['shift'],-shift)
                self.assertEqual(data['tile_info']['protection']['status'],'exact')
                lead = [n for n in data['notes'] if not n['hand']]
                self.assertEqual([n['midi'] for n in lead],list(KEYS))
                self.assertEqual([n['beat'] for n in lead],[round(i/3,6) for i in range(8)])
                self.assertEqual(data['meter'],'3/4')
                self.assertEqual([b['end_beat'] for b in data['bars']],[1,4,7])

    def test_score_content_not_title_controls_adaptation(self):
        req = sample(4)
        req.update(tile_mode="protect",gait="walk",transpose=0)
        req['notes'] += [dict(midi=40,beat=0,length=1,hand=1),dict(midi=96,beat=3,length=1)]
        a = self.client.post('/api/tiles/transpose',json=req).json()
        req.update(title='完全不同的标题')
        b = self.client.post('/api/tiles/transpose',json=req).json()
        self.assertEqual(a['notes'],b['notes'])
        self.assertEqual(a['tile_info']['shift'],0)
        self.assertTrue(all(n['midi'] in KEYS for n in a['notes']))
        self.assertEqual(a['tile_info']['gait'],'walk')
        req['measures'][1]['beat'] = 2
        self.assertEqual(self.client.post('/api/tiles/transpose',json=req).status_code,422)

    def test_local_review_never_edits_anchors(self):
        pitches = [60,74,70,66,56,60,64,57,76,77]
        notes = [SymbolicNote(m,i*.5,.5) for i,m in enumerate(pitches)]

        def reviewer(notes,path,bars,bpm,shift,options):
            self.assertFalse({0,len(notes)-1} & options.keys())
            return {i:[10 if p==possible[1] else 0 for p in KEYS] for i,possible in options.items()}

        path, info = protected_line(notes,[],[],120,19.4,0,reviewer)
        self.assertGreater(len(info['changes']),0)
        self.assertEqual([path[0],path[-1]],[info['baseline'][0],info['baseline'][-1]])
        self.assertEqual(len(path),len(notes))
        self.assertTrue(set(path)<=set(KEYS))
        notes[3].duration = 1
        _, info = protected_line(notes,[],[],120,19.4,0,reviewer)
        self.assertNotIn(3,[e['index'] for e in info['changes']])

    def test_arrange_restore_and_export_use_same_mode(self):
        with TemporaryDirectory() as tmp, patch("app.main.JOBS_DIR",Path(tmp)):
            job = self.client.post('/api/demos/sunset-station?style=star_tile').json()['job_id']
            base = '/api/jobs/'+job
            for mode in ('classic','protect'):
                data = self.client.post(base+'/arrange',json=dict(style='star_tile',tile_mode=mode)).json()
                self.assertEqual(data['tile_bridge']['tile_info']['mode'],mode)
                self.assertEqual(data['tile_bridge'],self.client.get(base+'/tile-payload').json())
                self.assertEqual(data['tile_bridge'],self.client.get(base+'?restore=true').json()['tile_bridge'])
            with patch('app.main._build_job_bundle',side_effect=ReviewError('busy')):
                res = self.client.post(base+'/arrange',json=dict(style='star_tile',tile_mode='yue2'))
                self.assertEqual(res.status_code,409)
            self.assertEqual(self.client.get(base+'?restore=true').json()['settings']['tile_mode'],'protect')
