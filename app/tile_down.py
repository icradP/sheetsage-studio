"""YuE2 chooses the key using complete contour-constrained ABC candidates."""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import replace

from .tile_arrangement import KEYS, _metrics
from .tile_fidelity import anchors, circular
from .tile_review import cached_review


def contour_path(notes, shift, fixed, *, strict=False, scores=None):
    """Minimize lost directions first. Equality is compulsory on repeated pitches."""
    # For the strict alternative admit chromatic steps as well as overflow.
    # Extra notes at the extremes are only used when 13 pitches are insufficient.
    if strict:
        longest = run = 0
        last = 0
        for a, b in zip(notes, notes[1:]):
            delta = b.midi - a.midi
            if delta:
                run = run + 1 if last * delta > 0 else 1
                longest = max(run, longest)
                last = delta
        extra = max(0, longest - 12)
        keys = range(max(0, 60 - extra), min(127, 72 + extra) + 1)
    else:
        keys = KEYS
    parents = []
    previous = {}
    for i, n in enumerate(notes):
        target = n.midi + shift
        weight = 1 + 0.45 * (i in fixed) + 0.25 * min(2, n.duration)
        row, links = {}, {}
        movement = n.midi - notes[i - 1].midi if i else 0
        for p in keys:
            outside = max(0, 60 - p, p - 72)
            cost = weight * (1.35 * circular(p, target) + 0.14 * abs(target - p))
            if strict:
                cost += 2.8 * (p not in KEYS) + 8 * outside
            if scores is not None and p in KEYS:
                cost += 0.8 * (max(scores[i]) - scores[i][KEYS.index(p)])
            if not i:
                row[p] = (int(outside > 0), cost)
                continue
            best = None
            for q, (lost, total) in previous.items():
                actual = p - q
                if (
                    (movement == 0 and actual)
                    or movement * actual < 0
                    or (strict and movement and not actual)
                ):
                    continue
                penalty = 1.7 * abs(actual - max(-12, min(12, movement)))
                penalty += 1.55 * max(0, abs(actual) - 7) ** 2
                error = outside > 0 if strict else movement != 0 and actual == 0
                item = (lost + int(error), total + cost + penalty, q)
                if best is None or item < best:
                    best = item
            if best is not None:
                row[p], links[p] = best[:2], best[2]
        previous = row
        parents.append(links)
    path = [min(previous, key=previous.get)]
    for links in reversed(parents[1:]):
        path.append(links[path[-1]])
    return path[::-1]


def down_candidates(notes, fixed, manual):
    """One octave placement per key. Prefer exact transposition whenever possible."""
    hist = Counter()
    for i, n in enumerate(notes):
        hist[n.midi] += (1 + min(2, n.duration)) * (1.5 if i in fixed else 1)

    def rank(shift):
        distance = sum(
            w * max(0, 60 - p - shift, p + shift - 72) for p, w in hist.items()
        )
        altered = sum(
            w for p, w in hist.items() if (p + shift) % 12 not in (0, 2, 4, 5, 7, 9, 11)
        )
        outside = sum(w for p, w in hist.items() if not 60 <= p + shift <= 72)
        return (
            int(outside > 0) + int(outside + altered > 0),
            outside + 0.18 * distance + 1.6 * altered,
            abs(shift),
        )

    if manual is not None:
        return [manual]
    if max(hist) <= 72:
        return [0]
    shifts = sorted(range(-min(hist), 1), key=rank)
    exact = [s for s in shifts if not rank(s)[0]]
    if exact:
        return exact[:6]
    in_range = [s for s in shifts if rank(s)[0] == 1]
    if in_range:
        return in_range[:6]
    unique = {}
    for shift in shifts:
        unique.setdefault(shift % 12, shift)
    return list(unique.values())[:4]


def arrange_down(notes, sections, bars, bpm, manual=None, reviewer=None):
    if not notes:
        return 0, [], dict(status="empty", changes=[], baseline=[], anchors=0)
    fixed, _ = anchors(notes, sections)
    if manual is not None:
        manual = max(-min(n.midi for n in notes), min(0, manual))
    shifts = down_candidates(notes, fixed, manual)
    paths = []
    for s in shifts:
        uniform = [n.midi + s for n in notes]
        paths.append(uniform if all(p in KEYS for p in uniform) else contour_path(notes, s, fixed))
    review = reviewer or cached_review
    scores = review(notes, paths[0], bars, bpm, None, None, candidates=paths)
    count = len(notes)
    alternatives = []
    for k, (shift, path) in enumerate(zip(shifts, paths)):
        # Conditional likelihood among the eight playable pitches. Compare
        # complete scores, never an unconstrained free-form rewrite.
        surprise = 0
        for i, p in enumerate(path):
            row = scores[k * count + i]
            top = max(row)
            surprise += (
                top + math.log(sum(math.exp(x - top) for x in row)) - row[KEYS.index(p)]
            )
        alternatives.append(dict(shift=shift, nll=round(surprise / count, 6)))
    best = min(range(len(shifts)), key=lambda k: alternatives[k]["nll"])
    shift, baseline = shifts[best], paths[best]
    rows = [scores[best * count + i] for i in range(count)]
    exact = [n.midi + shift for n in notes]
    if all(p in KEYS for p in exact):
        path = strict = exact
    else:
        path = contour_path(notes, shift, fixed, scores=rows)
        strict = (
            exact
            if all(60 <= p <= 72 for p in exact)
            else contour_path(notes, shift, fixed, scores=rows, strict=True)
        )
    flat = [
        dict(index=i, beat=n.beat, bar=next(b.bar for b in bars if b.end_beat > n.beat))
        for i, n in enumerate(notes)
        if i and n.midi != notes[i - 1].midi and path[i] == path[i - 1]
    ]
    changes = [
        dict(index=i, beat=notes[i].beat, before=a, after=b)
        for i, (a, b) in enumerate(zip(baseline, path))
        if a != b
    ]
    audit = dict(
        status="down",
        model="YuE2",
        shift=shift,
        anchors=len(fixed),
        reviewed=count,
        alternatives=alternatives,
        baseline=baseline,
        changes=changes,
        flattened=flat,
        strict=strict,
        uniform=exact,
        strict_metrics=_metrics(
            [replace(n, midi=m) for m, n in zip(exact, notes)], strict
        ),
        strict_outside=sum(not 60 <= p <= 72 for p in strict),
        uniform_outside=sum(not 60 <= p <= 72 for p in exact),
    )
    return shift, path, audit
