"""Contour-first arrangement for the eight pressure plates in Music Tile Studio."""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from dataclasses import replace
from functools import lru_cache
from math import floor
from typing import Literal

from .models import ArrangedNote, BarInfo, ChordSpan, SectionSpan, SymbolicNote

Gait = Literal["run", "walk"]
SPEEDS = {"run": 19.4, "walk": 5.72}  # small cells / second, see model-core.js
KEYS = (60, 62, 64, 65, 67, 69, 71, 72)
STEP, SIZE, BODY, RELEASE = 2, 4, 2, 0.09


def _prepare(notes: list[SymbolicNote], beats: float, *, preserve_time=False) -> list[SymbolicNote]:
    if preserve_time:
        # Keep tuplets, pickups and rubato. Only resolve simultaneous attacks
        # and overlapping releases on the monophonic lead.
        by_time = {}
        for n in notes:
            if not 0 <= n.beat < beats or n.duration <= 0:
                continue
            at = round(n.beat, 6)
            if at not in by_time or (n.midi,n.duration) > (by_time[at].midi,by_time[at].duration):
                by_time[at] = n
        ordered = sorted(by_time.values(), key=lambda n: n.beat)
        return [replace(n, duration=min(n.duration, (ordered[i+1].beat if i+1<len(ordered) else beats)-n.beat))
                for i,n in enumerate(ordered)]
    # Keep the existing sixteenth-note grid, without moving the last attack
    # outside the selected passage. A shared slot can carry only one lead.
    slots = {}
    for note in notes:
        tick = min(round(note.beat * 4), max(0, int(beats * 4 - 1e-6)))
        if tick not in slots or note.midi >= slots[tick].midi:
            slots[tick] = note
    ticks = sorted(slots)
    melody = []
    for i, tick in enumerate(ticks):
        note = slots[tick]
        end = ticks[i + 1] / 4 if i + 1 < len(ticks) else beats
        length = max(1, round(note.duration * 4)) / 4
        melody.append(replace(note, beat=tick / 4, duration=min(length, end - tick / 4)))
    return melody


def _old_pitch(midi: int) -> int:
    # Reference only, used to report the change relative to independent folds.
    midi += {1: -1, 3: 1, 6: -1, 8: -1, 10: 1}.get(midi % 12, 0)
    return 72 if midi > 60 and midi % 12 == 0 else 60 + midi % 12


def _metrics(source, pitches):
    edges = [(b.midi - a.midi, y - x) for a, b, x, y in zip(source, source[1:], pitches, pitches[1:])]
    return {
        "reversed": sum(u * v < 0 for u, v in edges),
        "flattened": sum(u != 0 and v == 0 for u, v in edges),
        "leaps": sum(abs(v) > 7 for _, v in edges),
        "altered": sum((s.midi - p) % 12 != 0 for s, p in zip(source, pitches)),
    }


def _motifs(notes):
    # Match overlapping four-note cells including rhythm and octave-independent
    # pitch. Relative intervals disambiguate direction at the octave boundary.
    groups = defaultdict(list)
    for i in range(len(notes) - 3):
        chunk = notes[i:i + 4]
        first = chunk[0]
        if chunk[-1].beat - first.beat > 6 or len({n.midi for n in chunk}) == 1:
            continue
        signature = (first.midi % 12, tuple(
            (n.midi - first.midi, n.beat - first.beat, n.duration) for n in chunk
        ))
        groups[signature].append(i)
    return [indices for indices in groups.values() if indices[-1] - indices[0] >= 4]


def _transition(source_delta, delta, fast, breath, monotone):
    # A reversal costs more than a one-step substitution. Flattening a line
    # and inventing a move on a repeated tone also carry explicit penalties.
    if not source_delta:
        return 0 if not delta else float("inf")
    if monotone and source_delta * delta < 0:
        return float("inf")
    wrong_way = 64 if source_delta * delta < 0 else 36 if not delta else 0
    size_error = abs(delta - max(-9, min(9, source_delta)))
    jump = max(0, abs(delta) - max(7, abs(source_delta))) ** 2
    return ((wrong_way + 1.75 * size_error) * (.45 if breath else 1)
            + jump * (1.6 if fast else 1.1))


@lru_cache(maxsize=256)
def _moves(movement, fast, breath, monotone):
    return tuple(tuple(_transition(movement, p - q, fast, breath, monotone)
                       for q in KEYS) for p in KEYS)


def _melody(notes, sections, bpm, speed, anchors=None):
    if not notes:
        return [], []
    groups = _motifs(notes)
    marked = {start + k for g in groups for start in g for k in range(4)}
    hooks = [(s.start_beat, s.end_beat) for s in sections
             if "chorus" in s.name.lower() or "副歌" in s.label]
    costs, edges = [], []
    for i, note in enumerate(notes):
        # Preserve the pitch classes of long notes, accented notes and hooks.
        weight = (1 + .25 * min(2, note.duration) + .18 * (note.beat % 1 == 0)
                  + .25 * (i in marked) + .25 * any(a <= note.beat < b for a, b in hooks))
        row = []
        if anchors and i in anchors:
            weight *= 1.45
        for pitch in KEYS:
            error = abs((pitch - note.midi + 6) % 12 - 6)
            row.append(weight * (2.1 * error + .65 * error ** 2)
                       + .015 * abs(pitch - note.midi))
        costs.append(row)
        if i:
            prev = notes[i - 1]
            gap = note.beat - prev.beat
            fast = gap * 60 * speed / bpm < SIZE
            breath = gap - prev.duration >= 1
            movement = note.midi - prev.midi
            # Never turn an ascending/descending run back on itself. More
            # than eight consecutive steps must share some adjacent keys.
            monotone = ((i > 1 and (prev.midi - notes[i - 2].midi) * movement > 0)
                        or (i + 1 < len(notes) and (notes[i + 1].midi - note.midi) * movement > 0))
            edges.append(_moves(movement, fast, breath, monotone))

    def solve():
        # Viterbi on the complete passage, not greedy resets at bar lines.
        values, parents = costs[0], []
        for cost, transitions in zip(costs[1:], edges):
            row, links = [], []
            for emission, moves in zip(cost, transitions):
                best, parent = min((v + t, k) for k, (v, t) in enumerate(zip(values, moves)))
                row.append(emission + best)
                links.append(parent)
            parents.append(links)
            values = row
        path = [min(range(8), key=values.__getitem__)]
        for links in reversed(parents):
            path.append(links[path[-1]])
        return [KEYS[k] for k in reversed(path)]

    path = solve()
    if groups:
        # Learn a common voicing from ALL occurrences. Use a soft prior in
        # the second pass so a motif can still connect to a different ending.
        votes = defaultdict(Counter)
        for starts in groups:
            template = Counter(tuple(path[s:s + 4]) for s in starts).most_common(1)[0][0]
            for start in starts:
                for j, target in enumerate(template):
                    votes[start + j][target] += 1
        for i, counts in votes.items():
            total = sum(counts.values())
            for j, pitch in enumerate(KEYS):
                costs[i][j] += 10 * (1 - counts[pitch] / total)
        path = solve()
    return path, groups


def _backing(lead: list[ArrangedNote], chords: list[ChordSpan], bars: list[BarInfo],
             cpb: float, speed: float) -> list[ArrangedNote]:
    # Approximate straight crossings on the same half-brick lattice as the
    # player. The final route solver accounts for actual turns and retriggers.
    def cell(beat):
        return STEP * floor(beat * cpb / STEP + .5)

    cells = [cell(n.beat) for n in lead]
    times = [n.beat for n in lead]
    hold = SIZE + BODY + RELEASE * speed
    chord_starts = [c.beat for c in chords]
    candidates = []
    for bar in bars:
        beat = bar.start_beat
        while beat < bar.end_beat - 1e-6:
            at = cell(beat)
            lo, hi = bisect_left(cells, at), bisect_right(cells, at)
            gap = SIZE if hi > lo else STEP
            # Never trade a lead onset for an extra voice. A chord needs
            # both lanes, so its nearest neighbours must be a full brick away.
            fits = (hi - lo <= 1 and (hi == lo or abs(lead[lo].beat - beat) < 1e-6)
                    and (not lo or at - cells[lo - 1] >= gap)
                    and (hi == len(cells) or cells[hi] - at >= gap))
            idx = bisect_right(chord_starts, beat + 1e-6) - 1
            if fits and idx >= 0:
                chord = chords[idx]
                if beat < chord.beat + chord.duration - 1e-6:
                    # Protect both a still-ringing lead and notes about to
                    # enter while the new backing tile is depressed.
                    start = bisect_right(cells, at - hold)
                    end = bisect_left(cells, at + hold)
                    # Include the written sustain too, so exported piano
                    # tracks do not cover a lead even on a very fast run.
                    first = bisect_left(times, beat)
                    if first and lead[first - 1].beat + lead[first - 1].duration > beat:
                        start = min(start, first - 1)
                    length = min(1, bar.end_beat - beat, chord.beat + chord.duration - beat)
                    sounding = lead[start:max(end, bisect_left(times, beat + length))]
                    strong = beat == bar.start_beat
                    for pitch in KEYS:
                        if pitch % 12 not in chord.tones[:3]:
                            continue
                        intervals = [abs(n.midi - pitch) for n in sounding]
                        if any(d in (0, 1, 11, 12) for d in intervals):
                            continue
                        starts = bisect_left(times, beat + length) - first
                        score = (4 + 4 * strong + 1.5 * (pitch % 12 == chord.root_pc)
                                 - (0 if strong else 2 * max(0, starts - 1))
                                 - .19 * (pitch - 60))
                        for n, d in zip(sounding, intervals):
                            weight = 1 if beat <= n.beat < beat + length else .4
                            score += weight * (1 if d in (3, 4, 7, 8, 9) else -1.5 if d in (2, 6, 10) else 0)
                            score -= weight * 1.5 * (pitch > n.midi)
                        if score > 0:
                            candidates.append((at, score, ArrangedNote(pitch, beat, length, 65, 1, "arpeggio")))
            beat += 1

    # Weighted interval scheduling: prefer strong chord tones across the
    # whole passage. Reserve the contact and release of the preceding bass.
    # Keep the best eligible prefix for each last pitch. This gives smooth
    # chord movement without hammering the same bass note on every pulse.
    eligible, scores, parents = {}, [], []
    cursor = 0
    for i, (at, score, note) in enumerate(candidates):
        while cursor < i and candidates[cursor][0] + hold <= at:
            pitch = candidates[cursor][2].midi
            if pitch not in eligible or scores[cursor] > scores[eligible[pitch]]:
                eligible[pitch] = cursor
            cursor += 1
        best, parent = 0.0, None
        for pitch, index in eligible.items():
            gap = abs(note.midi - pitch)
            value = scores[index] - (3 if not gap else .7 * max(0, gap - 5))
            if value > best:
                best, parent = value, index
        scores.append(score + best)
        parents.append(parent)
    out = []
    i = max(range(len(scores)), key=scores.__getitem__, default=None)
    while i is not None:
        out.append(candidates[i][2])
        i = parents[i]
    return list(reversed(out))


def arrange_tiles(notes: list[SymbolicNote], chords: list[ChordSpan], bars: list[BarInfo],
                  sections: list[SectionSpan], bpm: float, gait: Gait, *,
                  tile_mode="classic", shift=0, reviewer=None, down_result=None):
    from .tile_fidelity import MODES, protected_line
    speed = SPEEDS[gait]
    cpb = speed * 60 / bpm
    source = _prepare(notes, bars[-1].end_beat, preserve_time=tile_mode in MODES) if bars else []
    protection = None
    if tile_mode in ("yue2_down","interval"):
        if down_result is None:
            raise ValueError("Missing YuE2 transposition result")
        path,protection = down_result
        groups = _motifs(source)
    elif tile_mode in MODES:
        if tile_mode == "yue2" and reviewer is None:
            from .tile_review import cached_review
            reviewer = cached_review
        path, protection = protected_line(source, sections, bars, bpm, speed, shift,
                                          reviewer if tile_mode == "yue2" else None)
        groups = _motifs(source)
    else:
        path, groups = _melody(source, sections, bpm, speed)
    lead = [ArrangedNote(p, n.beat, n.duration, 88, 0, "lead") for n, p in zip(source, path)]
    backing = _backing(lead, sorted(chords, key=lambda c: c.beat), bars, cpb, speed)
    legacy = [_old_pitch(n.midi) for n in source]
    info = {
        "mode": tile_mode, "shift": shift,
        "auto_stops": tile_mode in MODES,
        **({"protection": protection} if protection else {}),
        "gait": gait, "speed": speed, "cells_per_beat": round(cpb, 3),
        "contact_ms": round((SIZE + BODY) * 1000 / speed), "release_ms": round(RELEASE * 1000),
        "before": _metrics(source, legacy), "after": _metrics(source, path),
        "motifs": len(groups),
        "consistent": sum(len({tuple(path[s:s + 4]) for s in g}) == 1 for g in groups),
        "legacy_lead": legacy,
        "merged": len(notes) - len(lead),
        "dense": sum((b.beat - a.beat) * cpb < STEP - 1e-6 for a, b in zip(lead, lead[1:])),
    }
    return lead, backing, info
