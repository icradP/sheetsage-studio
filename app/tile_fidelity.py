"""Song-independent transposition and optional YuE2 review for eight white keys."""
from __future__ import annotations

from collections import Counter
from dataclasses import replace

from .tile_arrangement import KEYS, _motifs, _melody, _metrics, SPEEDS
from .theory import best_white_key_transpose

WHITE = frozenset(m % 12 for m in KEYS)
MODES = ("protect", "yue2", "yue2_down", "interval")


def anchors(notes, sections):
    """Musical priority is independent of the title, key and number of bars."""
    motifs = _motifs(notes)
    repeated = {i + j for group in motifs for i in group for j in range(4)}
    boundaries = {round(s.start_beat, 5) for s in sections}
    fixed = set()
    for i, n in enumerate(notes):
        end = n.beat + n.duration
        if (i == 0 or i == len(notes)-1 or n.duration >= 1 or i in repeated
                or round(n.beat, 5) in boundaries
                or notes[i+1].beat - end >= .75
                or n.beat - (notes[i-1].beat + notes[i-1].duration) >= .75
                or notes[i+1].midi == n.midi or notes[i-1].midi == n.midi):
            fixed.add(i)
    return fixed, motifs


def choose_shift(notes, chords, sections, tonic, mode, bpm, gait):
    # Try every pitch class. For each, pick the octave with the most actual
    # notes in range. A literal fit has priority over all other candidates.
    if all(n.midi in KEYS for n in notes):
        return 0
    fixed, _ = anchors(notes, sections)
    hist = Counter()
    for i, n in enumerate(notes):
        hist[n.midi] += (1 + min(n.duration, 3)) * (3 if i in fixed else 1)
    chord_hist = Counter()
    for chord in chords:
        for tone in chord.tones[:3]:
            chord_hist[tone % 12] += chord.duration
    centre = sum(m*w for m,w in hist.items()) / sum(hist.values())
    preferred = 9 if mode == 'minor' else 0
    def rank(shift):
        black = sum(w for m,w in hist.items() if (m+shift)%12 not in WHITE)
        outside = sum(w for m,w in hist.items() if not 60 <= m+shift <= 72)
        cost = sum(w for p,w in chord_hist.items() if (p+shift)%12 not in WHITE)
        distance = sum(w * max(0, 60-m-shift, m+shift-72) for m,w in hist.items())
        primary = (tonic+shift)%12
        return (int(black+outside>0), int(primary not in WHITE),
                8*black + .55*outside + .08*distance + .12*cost,
                primary != preferred, abs(shift), abs(centre+shift-66), shift)
    # Include zero for scores spanning more than two octaves.
    around = round((66-centre)/12)*12
    ranked = sorted(set(range(around-12,around+13)) | set(range(-12,13)), key=rank)
    if rank(ranked[0])[0] == 0:
        return ranked[0]
    # Compare playable contours, including the classic solution. A good fit
    # to the scale alone may still flatten a hook or introduce a large jump.
    shortlist = {}
    for shift in ranked:
        shortlist.setdefault(shift % 12, shift)
    candidates = list(shortlist.values())[:3]
    candidates.append(best_white_key_transpose(notes, chords))

    def fitness(shift):
        moved = [replace(n, midi=n.midi+shift) for n in notes]
        path = program_line(moved, sections, bpm, SPEEDS[gait], fixed)
        return (_metrics(moved, path)['reversed'], loss(moved, path, fixed) + .15*rank(shift)[2], rank(shift))

    return min(dict.fromkeys(candidates), key=fitness)


def loss(notes, path, fixed):
    m = _metrics(notes, path)
    error = sum((1 + (i in fixed)) * circular(n.midi,p)
                for i,(n,p) in enumerate(zip(notes,path)))
    return 48*m['reversed'] + 16*m['flattened'] + 10*m['leaps'] + error


def program_line(notes, sections, bpm, speed, fixed):
    paths = [_melody(notes, sections, bpm, speed, anchors=a)[0] for a in (None, fixed)]
    return min(paths, key=lambda path: (_metrics(notes, path)['reversed'], loss(notes, path, fixed)))


def circular(a,b):
    return abs((a-b+6)%12-6)


def edge_errors(notes, path, i, p):
    errors = [0,0,0]
    for j in (i-1,i+1):
        if not 0 <= j < len(notes):
            continue
        a,b = sorted((i,j))
        if notes[b].beat-notes[a].beat-notes[a].duration >= .75:
            continue
        u,v = notes[j].midi-notes[i].midi, path[j]-p
        errors[0] += int(u*v <= 0 and u != v)
        errors[1] += int(abs(v)>7 and abs(v)>abs(u))
        errors[2] += abs(v-u)
    return tuple(errors)


def review_options(notes, path, fixed):
    result = {}
    for i,p in enumerate(path):
        if i in fixed:
            continue
        before = edge_errors(notes,path,i,p)
        if not any(before) and circular(p,notes[i].midi)==0:
            continue
        allowed = [p]
        for q in KEYS:
            if q==p or abs(q-p)>3:
                continue
            after = edge_errors(notes,path,i,q)
            if (after[0] <= before[0] and after[1] <= before[1] and
                    after[2] <= before[2]+2 and circular(q,notes[i].midi)<=max(1,circular(p,notes[i].midi))):
                allowed.append(q)
        if len(allowed)>1:
            result[i] = allowed
    return result


def protected_line(notes, sections, bars, bpm, speed, shift, reviewer=None):
    if not notes:
        return [], dict(anchors=0, reviewed=0, changes=[], baseline=[], status="empty")
    fixed, _ = anchors(notes,sections)
    exact = all(n.midi in KEYS for n in notes)
    if exact:
        path, options = [n.midi for n in notes], {}
    else:
        path = program_line(notes,sections,bpm,speed,fixed)
        options = review_options(notes,path,fixed)
    audit = dict(anchors=len(fixed), reviewed=0, changes=[], baseline=path.copy(),
                 eligible=len(options), status="exact" if exact else "program", shift=shift)
    if reviewer and not exact:
        audit["status"] = "no_conflicts"
        if options:
            scores = reviewer(notes,path,bars,bpm,shift,options)
            audit.update(status="reviewed",reviewed=len(options))
            for i,allowed in options.items():
                before = path[i]
                row = scores[i]
                best = max(allowed,key=lambda p:row[KEYS.index(p)])
                gain = row[KEYS.index(best)]-row[KEYS.index(before)]
                if gain < 1.0 or best==before:
                    continue
                # Adjacent edits must still pass after previous choices.
                old,new = edge_errors(notes,path,i,before),edge_errors(notes,path,i,best)
                if new[0]>old[0] or new[1]>old[1] or new[2]>old[2]+2:
                    continue
                path[i] = best
                audit["changes"].append(dict(index=i,beat=notes[i].beat,before=before,after=best))
    return path, audit
