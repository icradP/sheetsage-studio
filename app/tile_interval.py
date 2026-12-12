"""Keep literal transpositions and whole phrases ahead of local rearrangement."""

from __future__ import annotations

from bisect import bisect_right
from collections import Counter, defaultdict

from .tile_arrangement import KEYS
from .tile_fidelity import anchors, circular, WHITE
from .tile_review import cached_review


def phrase_bounds(notes, sections, bars):
    """Split at structural boundaries, breaths and cadences, never per note to fit a key."""
    starts = [b.start_beat for b in bars]
    sections = {round(s.start_beat, 5) for s in sections}
    cuts = [0]
    bar_numbers = [max(0, bisect_right(starts, n.beat + 1e-6) - 1) for n in notes]
    for i in range(1, len(notes)):
        n, prev = notes[i], notes[i - 1]
        gap = n.beat - prev.beat - prev.duration
        new_bar = bar_numbers[i] != bar_numbers[i - 1]
        # An exposed large skip, long note or new bar after a complete
        # short figure makes a safer register change than splitting a run.
        step = abs(n.midi - prev.midi)
        if (
            gap >= 0.5
            or round(n.beat, 5) in sections
            or (step >= 12 and (new_bar or gap > 0 or prev.duration >= 1))
            or (
                new_bar
                and step
                and (
                    i - cuts[-1] >= 4
                    or prev.duration >= 1
                    or bar_numbers[i] - bar_numbers[cuts[-1]] >= 2
                )
            )
        ):
            cuts.append(i)
    return list(zip(cuts, cuts[1:] + [len(notes)])), bar_numbers


def placements(line):
    """All octave offsets moving the entire line to the eight white keys."""
    return [
        p - line[0]
        for p in KEYS
        if (p - line[0]) % 12 == 0 and all(m + p - line[0] in KEYS for m in line)
    ]


def whole_phrases(uniform, phrases):
    """When every phrase fits, only optimize the octave at each boundary."""
    previous = {None: (0, 0, 0)}
    links = []
    for a, b in phrases:
        offsets = placements(uniform[a:b])
        if not offsets:
            return None
        current, parents = {}, {}
        for offset in offsets:

            def transition(old):
                flip, error, distance = previous[old]
                delta = uniform[a] - uniform[a - 1] if a else 0
                step = delta + offset - old if a else 0
                return (
                    flip + int(delta * step < 0 or (not delta and step != 0)),
                    error + abs(step - delta),
                    distance + abs(offset) * (b - a),
                )

            best = min(previous, key=transition)
            current[offset] = transition(best)
            parents[offset] = best
        links.append(parents)
        previous = current
    offset = min(previous, key=previous.get)
    line = uniform.copy()
    for (a, b), parents in zip(reversed(phrases), reversed(links)):
        line[a:b] = [p + offset for p in uniform[a:b]]
        offset = parents[offset]
    return line


def select_shift(notes, phrases, fixed, manual):
    source = [n.midi for n in notes]
    if manual is not None:
        return min(127 - max(source), max(-min(source), manual))
    if all(p in KEYS for p in source):
        return 0
    hist = Counter()
    for i, n in enumerate(notes):
        hist[n.midi] += (1 + min(2, n.duration)) * (1.5 if i in fixed else 1)
    # Evaluate every pitch class and all octave positions valid in a MIDI file.
    # Only a complete phrase can earn the octave-transfer bonus.
    phrase_fit = []
    for pc in range(12):
        phrase_fit.append(
            sum(b - a for a, b in phrases if placements([m + pc for m in source[a:b]]))
        )
    total = sum(hist.values())

    def rank(s):
        inside = sum(w for m, w in hist.items() if m + s in KEYS)
        white = sum(w for m, w in hist.items() if (m + s) % 12 in WHITE)
        return (
            all(m + s in KEYS for m in hist),
            phrase_fit[s % 12] == len(notes),
            3 * white + inside + 2 * phrase_fit[s % 12] * total / len(notes),
            inside,
            -abs(s),
            -s,
        )

    return max(range(-min(source), 128 - max(source)), key=rank)


def preferences(baseline, groups):
    votes = defaultdict(Counter)
    for starts in groups:
        shape = Counter(tuple(baseline[i : i + 4]) for i in starts).most_common(1)[0][0]
        for start in starts:
            for j, p in enumerate(shape):
                votes[start + j][p] += 1
    return {i: c.most_common(1)[0][0] for i, c in votes.items()}


def solve(notes, uniform, phrases, fixed, motifs, locked=None, scores=None, votes=None):
    """Viterbi over pitches AND complete phrase placements, including boundary transitions.

    State (pitch, octave) holds the same offset through a phrase. None permits
    editing only when a literal placement conflicts with the range or neighbours.
    """
    hook_edges = {i + k for group in motifs for i in group for k in (1, 2, 3)}
    previous = {}
    parents = []
    previous_fit = False
    for a, b in phrases:
        offsets = placements(uniform[a:b])
        for i in range(a, b):
            target = uniform[i]
            delta = target - uniform[i - 1] if i else 0
            # Two self-contained phrases in different registers can repeat
            # the same contour. Never flatten the entire second phrase to
            # maintain the sign of the jump across a rest or register reset.
            restart = bool(
                i > 0
                and i == a
                and previous_fit
                and offsets
                and b - a >= 3
                and (locked is None or (i - 1 in locked and i in locked))
                and (
                    abs(delta) >= 12
                    or (
                        abs(delta) >= 7
                        and notes[i].beat - notes[i - 1].beat - notes[i - 1].duration
                        >= 0.5
                    )
                )
            )
            if locked is None:
                states = [(target + o, o) for o in offsets] + [(p, None) for p in KEYS]
            else:
                states = (
                    [(locked[i], None)] if i in locked else [(p, None) for p in KEYS]
                )
            current, links = {}, {}
            for state in states:
                p, octave = state
                cost = (1.6 if i in fixed else 0.8) * circular(p, target) + 0.045 * abs(
                    p - target
                )
                if votes and i in votes and p != votes[i]:
                    cost += 15
                if scores and i in scores:
                    row = scores[i]
                    cost += 1.6 * min(9, max(row) - row[KEYS.index(p)])
                # Prefer keeping whole phrases. For ambiguous C use register
                # closest to the global shift, then judge the boundary.
                unlocked = int(octave is None and bool(offsets))
                if not i:
                    current[state] = (0, unlocked, 0, cost)
                    continue
                best = None
                for old, (flat, edits, changed, value) in previous.items():
                    q, offset = old
                    if i > a and octave != offset:
                        continue
                    got = p - q
                    if (not delta and got) or (
                        delta * got < 0
                        and (
                            not restart
                            or (octave is None or offset is None)
                            and locked is None
                        )
                    ):
                        continue
                    penalty = 0 if got == delta else 19 if i in hook_edges else 11
                    penalty += (
                        1.35 * abs(got - delta)
                        + 1.8 * max(0, abs(got) - max(7, abs(delta))) ** 2
                    )
                    if restart:
                        penalty = 0.25 * penalty + 8 * (got * delta < 0)
                    item = (
                        flat + int(delta != 0 and got == 0),
                        edits + unlocked,
                        changed + int(got != delta),
                        value + cost + penalty,
                    )
                    if best is None or item < best:
                        best = item
                        links[state] = old
                if best is not None:
                    current[state] = best
            previous = current
            parents.append(links)
        previous_fit = bool(offsets)
    states = [min(previous, key=previous.get)]
    for links in reversed(parents[1:]):
        states.append(links[states[-1]])
    return [s[0] for s in reversed(states)]


def arrange_interval(notes, sections, bars, bpm, manual=None, reviewer=None):
    if not notes:
        return 0, [], dict(status="empty", changes=[], baseline=[], anchors=0)
    fixed, motifs = anchors(notes, sections)
    phrases, bar_numbers = phrase_bounds(notes, sections, bars)
    shift = select_shift(notes, phrases, fixed, manual)
    uniform = [n.midi + shift for n in notes]
    literal = all(p in KEYS for p in uniform)
    baseline = uniform.copy() if literal else whole_phrases(uniform, phrases)
    if baseline is None:
        baseline = solve(notes, uniform, phrases, fixed, motifs)
        if motifs:
            baseline = solve(
                notes,
                uniform,
                phrases,
                fixed,
                motifs,
                votes=preferences(baseline, motifs),
            )
    locked = {}
    blocks = []
    for a, b in phrases:
        offsets = {baseline[i] - uniform[i] for i in range(a, b)}
        offset = next(iter(offsets)) if len(offsets) == 1 else None
        intact = offset is not None and offset % 12 == 0
        # A phrase that fits alone may still need a boundary adjustment to
        # avoid a reversal. Keep that program decision out of the model.
        if intact or placements(uniform[a:b]):
            locked.update({i: baseline[i] for i in range(a, b)})
        blocks.append(
            dict(
                start=a,
                end=b,
                first_bar=bar_numbers[a] + 1,
                last_bar=bar_numbers[b - 1] + 1,
                octave=offset // 12 if intact else None,
            )
        )
    # Freeze the core of a hook that already fits even inside a difficult phrase.
    for group in motifs:
        repeated = len({tuple(baseline[j : j + 4]) for j in group}) == 1
        for start in group:
            if (
                len({baseline[i] - uniform[i] for i in range(start, start + 4)}) == 1
                or repeated
            ):
                locked.update({i: baseline[i] for i in range(start, start + 4)})
    for i in fixed:
        if (baseline[i] - uniform[i]) % 12 == 0:
            locked[i] = baseline[i]
    editable = set(range(len(notes))) - locked.keys()
    scores = {}
    if editable:
        review = reviewer or cached_review
        scores = review(notes, baseline, bars, bpm, shift, sorted(editable), local=True)
        path = solve(
            notes,
            uniform,
            phrases,
            fixed,
            motifs,
            locked,
            scores,
            preferences(baseline, motifs),
        )
    else:
        path = baseline.copy()
    changes = [
        dict(index=i, beat=notes[i].beat, before=p, after=path[i])
        for i, p in enumerate(baseline)
        if p != path[i]
    ]
    equal = sum(
        x - y == p - q for x, y, p, q in zip(path[1:], path, uniform[1:], uniform)
    )
    flat = [
        dict(index=i, beat=notes[i].beat, bar=bar_numbers[i] + 1)
        for i in range(1, len(notes))
        if path[i] == path[i - 1] and uniform[i] != uniform[i - 1]
    ]
    return (
        shift,
        path,
        dict(
            status="interval",
            shift=shift,
            uniform=uniform,
            baseline=baseline,
            changes=changes,
            anchors=len(fixed),
            reviewed=len(editable),
            blocks=blocks,
            flattened=flat,
            intervals=equal,
            edges=len(path) - 1,
            model="YuE2" if editable else None,
            literal=sum(b["octave"] == 0 for b in blocks),
            moved=sum(b["octave"] not in (None, 0) for b in blocks),
            local_bars=sorted({bar_numbers[i] + 1 for i in editable}),
        ),
    )
