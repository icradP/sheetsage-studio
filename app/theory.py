from __future__ import annotations

import math
import re
from typing import Iterable

from .models import BarInfo, ChordSpan, SectionSpan, SymbolicNote

NOTE_TO_PC: dict[str, int] = {
    "C": 0,
    "B#": 0,
    "C#": 1,
    "Db": 1,
    "D": 2,
    "D#": 3,
    "Eb": 3,
    "E": 4,
    "Fb": 4,
    "F": 5,
    "E#": 5,
    "F#": 6,
    "Gb": 6,
    "G": 7,
    "G#": 8,
    "Ab": 8,
    "A": 9,
    "A#": 10,
    "Bb": 10,
    "B": 11,
    "Cb": 11,
}

PC_NAMES_SHARP = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
PC_NAMES_FLAT = ["C", "Db", "D", "Eb", "E", "F", "Gb", "G", "Ab", "A", "Bb", "B"]
WHITE_PCS = {0, 2, 4, 5, 7, 9, 11}
FLAT_PREF_TONICS = {1, 3, 5, 8, 10}

# Krumhansl-Schmuckler tonal hierarchy profiles
KS_MAJOR = [6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88]
KS_MINOR = [6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17]

# Key signature accidentals by fifths index (-7..+7)
KEY_FIFTHS: dict[tuple[int, str], int] = {
    (0, "major"): 0,
    (7, "major"): 1,
    (2, "major"): 2,
    (9, "major"): 3,
    (4, "major"): 4,
    (11, "major"): 5,
    (6, "major"): 6,
    (1, "major"): -5,
    (8, "major"): -4,
    (3, "major"): -3,
    (10, "major"): -2,
    (5, "major"): -1,
    (9, "minor"): 0,
    (4, "minor"): 1,
    (11, "minor"): 2,
    (6, "minor"): 3,
    (1, "minor"): 4,
    (8, "minor"): 5,
    (3, "minor"): -3,
    (10, "minor"): -2,
    (5, "minor"): -1,
    (0, "minor"): -3,
    (7, "minor"): -2,
    (2, "minor"): -1,
}

SHARP_ORDER = ["F", "C", "G", "D", "A", "E", "B"]
FLAT_ORDER = ["B", "E", "A", "D", "G", "C", "F"]

QUALITY_INTERVALS: dict[str, list[int]] = {
    "maj": [0, 4, 7],
    "m": [0, 3, 7],
    "dim": [0, 3, 6],
    "aug": [0, 4, 8],
    "sus2": [0, 2, 7],
    "sus4": [0, 5, 7],
    "5": [0, 7],
    "6": [0, 4, 7, 9],
    "m6": [0, 3, 7, 9],
    "7": [0, 4, 7, 10],
    "maj7": [0, 4, 7, 11],
    "m7": [0, 3, 7, 10],
    "m7b5": [0, 3, 6, 10],
    "dim7": [0, 3, 6, 9],
    "add9": [0, 4, 7, 2],
    "9": [0, 4, 7, 10, 2],
    "maj9": [0, 4, 7, 11, 2],
    "m9": [0, 3, 7, 10, 2],
    "7sus4": [0, 5, 7, 10],
}

QUALITY_DISPLAY: dict[str, str] = {
    "maj": "",
    "m": "m",
    "dim": "dim",
    "aug": "aug",
    "sus2": "sus2",
    "sus4": "sus4",
    "5": "5",
    "6": "6",
    "m6": "m6",
    "7": "7",
    "maj7": "maj7",
    "m7": "m7",
    "m7b5": "m7b5",
    "dim7": "dim7",
    "add9": "add9",
    "9": "9",
    "maj9": "maj9",
    "m9": "m9",
    "7sus4": "7sus4",
}

SECTION_LABELS_ZH: dict[str, str] = {
    "intro": "前奏",
    "verse": "主歌",
    "prechorus": "导歌",
    "pre-chorus": "导歌",
    "chorus": "副歌",
    "bridge": "桥段",
    "interlude": "间奏",
    "solo": "器乐独奏",
    "outro": "尾奏",
    "theme": "主题",
    "section": "乐段",
}


def pc_name(pc: int, prefer_flat: bool = False) -> str:
    idx = pc % 12
    return PC_NAMES_FLAT[idx] if prefer_flat else PC_NAMES_SHARP[idx]


def parse_key_string(raw: str) -> tuple[str, int, str]:
    """Return (canonical_key, tonic_pc, mode['major'|'minor'])."""
    s = (raw or "C").strip()
    if not s or s.lower() in ("none", "hp"):
        return "C", 0, "major"
    m = re.match(r"^([A-Ga-g])([#♯b♭]?)\s*(.*)$", s)
    if not m:
        return "C", 0, "major"
    letter = m.group(1).upper()
    acc = m.group(2).replace("♯", "#").replace("♭", "b")
    rest = m.group(3).strip().lower()
    tonic_pc = NOTE_TO_PC.get(letter + acc, NOTE_TO_PC[letter])
    is_minor = (
        rest in ("m", "min", "minor", "aeolian", "dor", "dorian", "phr", "phrygian")
        or rest.startswith("min")
        or (rest.startswith("m") and not rest.startswith("maj") and not rest.startswith("mix"))
    )
    mode = "minor" if is_minor else "major"
    prefer_flat = acc == "b" or (not acc and tonic_pc in FLAT_PREF_TONICS)
    root_str = pc_name(tonic_pc, prefer_flat=prefer_flat)
    canonical = f"{root_str}m" if mode == "minor" else root_str
    return canonical, tonic_pc, mode


def transpose_key(key_str: str, semitones: int) -> tuple[str, int, str]:
    _, tonic_pc, mode = parse_key_string(key_str)
    new_pc = (tonic_pc + semitones) % 12
    prefer_flat = new_pc in FLAT_PREF_TONICS and not (mode == "minor" and new_pc in {6, 1, 8})
    root_str = pc_name(new_pc, prefer_flat=prefer_flat)
    return (f"{root_str}m" if mode == "minor" else root_str), new_pc, mode


def key_fifths(tonic_pc: int, mode: str) -> int:
    return KEY_FIFTHS.get((tonic_pc % 12, mode), 0)


def key_accidental_map(key_str: str) -> dict[str, int]:
    """Return default letter->semitone alteration (+1/-1/0) for ABC parsing."""
    _, tonic_pc, mode = parse_key_string(key_str)
    fifths = key_fifths(tonic_pc, mode)
    acc = {ch: 0 for ch in "ABCDEFG"}
    if fifths > 0:
        for ch in SHARP_ORDER[:fifths]:
            acc[ch] = 1
    elif fifths < 0:
        for ch in FLAT_ORDER[: abs(fifths)]:
            acc[ch] = -1
    return acc


def normalize_quality(raw_q: str) -> str:
    q = raw_q.strip().replace("Δ", "maj").replace("M7", "maj7").replace("min", "m").replace("-", "m")
    q = q.replace("ø", "m7b5").replace("°7", "dim7").replace("°", "dim").replace("+", "aug")
    ql = q.lower()
    if ql in ("", "maj", "major"):
        return "maj"
    if ql in ("m", "minor"):
        return "m"
    if ql in ("maj7", "ma7", "j7"):
        return "maj7"
    if ql in ("m7", "mi7", "min7"):
        return "m7"
    if ql in ("7", "dom7"):
        return "7"
    if ql in ("dim", "o"):
        return "dim"
    if ql in ("dim7", "o7"):
        return "dim7"
    if ql in ("m7b5", "hdim7"):
        return "m7b5"
    if ql in ("aug", "+"):
        return "aug"
    if ql in ("sus4", "sus"):
        return "sus4"
    if ql == "sus2":
        return "sus2"
    if ql == "7sus4":
        return "7sus4"
    if ql == "add9":
        return "add9"
    if ql == "maj9":
        return "maj9"
    if ql == "m9":
        return "m9"
    if ql == "9":
        return "9"
    if ql == "6":
        return "6"
    if ql == "m6":
        return "m6"
    if ql == "5":
        return "5"
    if "maj7" in ql:
        return "maj7"
    if ql.startswith("m") and "7" in ql:
        return "m7"
    if "7" in ql:
        return "7"
    if ql.startswith("m"):
        return "m"
    return "maj"


def parse_chord_symbol(symbol: str, beat: float = 0.0, duration: float = 4.0) -> ChordSpan | None:
    s = (symbol or "").strip().strip("\"'")
    if not s or s.upper() in ("N", "NC", "N.C.", "NONE", "X"):
        return None
    # Harte notation support e.g. C:maj7, A:min/3
    if ":" in s:
        parts = s.split(":", 1)
        root_part = parts[0].strip()
        rest_part = parts[1].strip()
        bass_str = ""
        if "/" in rest_part:
            rest_part, bass_str = rest_part.split("/", 1)
        s = root_part + rest_part + (f"/{bass_str}" if bass_str else "")

    m = re.match(r"^([A-Ga-g])([#♯b♭]?)(.*?)(?:/([A-Ga-g][#♯b♭]?|\d+))?$", s)
    if not m:
        return None
    root_letter = m.group(1).upper()
    root_acc = m.group(2).replace("♯", "#").replace("♭", "b")
    raw_qual = m.group(3).strip()
    raw_bass = (m.group(4) or "").strip().replace("♯", "#").replace("♭", "b")

    root_pc = NOTE_TO_PC.get(root_letter + root_acc, NOTE_TO_PC[root_letter])
    quality = normalize_quality(raw_qual)
    intervals = QUALITY_INTERVALS[quality]
    tones = [(root_pc + iv) % 12 for iv in intervals]

    bass_pc = root_pc
    if raw_bass:
        if raw_bass[0].isalpha():
            bass_key = raw_bass[0].upper() + raw_bass[1:]
            bass_pc = NOTE_TO_PC.get(bass_key, root_pc)
        elif raw_bass.isdigit():
            # Harte interval bass e.g. /3 or /5
            deg_map = {1: 0, 2: 2, 3: 4 if quality != "m" else 3, 4: 5, 5: 7, 6: 9, 7: 10}
            bass_pc = (root_pc + deg_map.get(int(raw_bass), 0)) % 12

    prefer_flat = root_acc == "b" or (not root_acc and root_pc in FLAT_PREF_TONICS)
    disp_root = pc_name(root_pc, prefer_flat=prefer_flat)
    disp_qual = QUALITY_DISPLAY[quality]
    canonical = f"{disp_root}{disp_qual}"
    if bass_pc != root_pc:
        canonical += f"/{pc_name(bass_pc, prefer_flat=prefer_flat)}"

    return ChordSpan(
        symbol=canonical,
        root_pc=root_pc,
        quality=quality,
        tones=tones,
        bass_pc=bass_pc,
        beat=beat,
        duration=duration,
    )


def transpose_chord(chord: ChordSpan, semitones: int, prefer_flat: bool = False) -> ChordSpan:
    if semitones == 0:
        return ChordSpan(
            symbol=chord.symbol,
            root_pc=chord.root_pc,
            quality=chord.quality,
            tones=list(chord.tones),
            bass_pc=chord.bass_pc,
            beat=chord.beat,
            duration=chord.duration,
        )
    root_pc = (chord.root_pc + semitones) % 12
    bass_pc = (chord.bass_pc + semitones) % 12
    tones = [(t + semitones) % 12 for t in chord.tones]
    disp_root = pc_name(root_pc, prefer_flat=prefer_flat)
    canonical = f"{disp_root}{QUALITY_DISPLAY.get(chord.quality, '')}"
    if bass_pc != root_pc:
        canonical += f"/{pc_name(bass_pc, prefer_flat=prefer_flat)}"
    return ChordSpan(
        symbol=canonical,
        root_pc=root_pc,
        quality=chord.quality,
        tones=tones,
        bass_pc=bass_pc,
        beat=chord.beat,
        duration=chord.duration,
    )


def estimate_key_from_notes(notes: Iterable[SymbolicNote]) -> tuple[str, int, str]:
    hist = [0.0] * 12
    for n in notes:
        hist[n.midi % 12] += max(0.1, float(n.duration))
    if sum(hist) <= 1e-6:
        return "C", 0, "major"

    best_score = -1e9
    best_pc = 0
    best_mode = "major"
    for pc in range(12):
        maj_score = sum(hist[(pc + i) % 12] * KS_MAJOR[i] for i in range(12))
        min_score = sum(hist[(pc + i) % 12] * KS_MINOR[i] for i in range(12))
        if maj_score > best_score:
            best_score, best_pc, best_mode = maj_score, pc, "major"
        if min_score > best_score:
            best_score, best_pc, best_mode = min_score, pc, "minor"

    prefer_flat = best_pc in FLAT_PREF_TONICS
    root = pc_name(best_pc, prefer_flat=prefer_flat)
    return (f"{root}m" if best_mode == "minor" else root), best_pc, best_mode


def best_white_key_transpose(notes: Iterable[SymbolicNote], chords: Iterable[ChordSpan] = ()) -> int:
    note_list = list(notes)
    chord_list = list(chords)
    if not note_list and not chord_list:
        return 0
    best_shift = 0
    best_val = -1e12
    for shift in range(-6, 7):
        val = 0.0
        for n in note_list:
            m = n.midi + shift
            pc = m % 12
            w = max(0.12, float(n.duration))
            val += w * (2.4 if pc in WHITE_PCS else -1.9)
            if 60 <= m <= 72:
                val += w * 0.45
        for c in chord_list:
            w = max(0.25, float(c.duration)) * 0.35
            for t in c.tones[:3]:
                val += w * (1.0 if ((t + shift) % 12) in WHITE_PCS else -0.9)
        val -= abs(shift) * 0.08
        if val > best_val:
            best_val = val
            best_shift = shift
    return best_shift


def infer_chords_from_notes(
    notes: list[SymbolicNote],
    bars: list[BarInfo],
    key_tonic_pc: int = 0,
    key_mode: str = "major",
) -> list[ChordSpan]:
    """Infer clean bar-or-half-bar chord progressions when symbolic input lacks chords."""
    if not bars:
        return []
    prefer_flat = key_tonic_pc in FLAT_PREF_TONICS
    diatonic_pcs = (
        {(key_tonic_pc + iv) % 12 for iv in (0, 2, 4, 5, 7, 9, 11)}
        if key_mode == "major"
        else {(key_tonic_pc + iv) % 12 for iv in (0, 2, 3, 5, 7, 8, 10)}
    )

    candidates: list[tuple[int, str, list[int]]] = []
    for root in range(12):
        for qual in ("maj", "m", "7", "m7", "maj7", "dim"):
            candidates.append((root, qual, [(root + iv) % 12 for iv in QUALITY_INTERVALS[qual]]))

    spans: list[ChordSpan] = []
    for bar in bars:
        bar_len = bar.end_beat - bar.start_beat
        # Split 4/4 bars with high note density into 2 harmonic windows if warranted
        bar_notes = [n for n in notes if n.beat < bar.end_beat - 1e-4 and n.beat + n.duration > bar.start_beat + 1e-4]
        windows = [(bar.start_beat, bar.end_beat)]
        if bar_len >= 3.9 and len(bar_notes) >= 6:
            mid = bar.start_beat + bar_len * 0.5
            windows = [(bar.start_beat, mid), (mid, bar.end_beat)]

        for w0, w1 in windows:
            w_notes = [n for n in bar_notes if n.beat < w1 - 1e-4 and n.beat + n.duration > w0 + 1e-4]
            if not w_notes:
                if spans:
                    spans[-1].duration = round(spans[-1].duration + (w1 - w0), 4)
                    continue
                root = key_tonic_pc
                qual = "m" if key_mode == "minor" else "maj"
                sym = pc_name(root, prefer_flat) + ("m" if qual == "m" else "")
                parsed = parse_chord_symbol(sym, w0, w1 - w0)
                if parsed:
                    spans.append(parsed)
                continue

            chroma = [0.0] * 12
            lowest_midi = 128
            lowest_pc = key_tonic_pc
            for n in w_notes:
                ov0 = max(w0, n.beat)
                ov1 = min(w1, n.beat + n.duration)
                weight = max(0.08, ov1 - ov0)
                # Emphasize notes landing near strong beats
                if abs((n.beat - w0) % 2.0) < 0.12:
                    weight *= 1.35
                chroma[n.midi % 12] += weight
                if n.midi < lowest_midi:
                    lowest_midi = n.midi
                    lowest_pc = n.midi % 12

            best_c = (key_tonic_pc, "m" if key_mode == "minor" else "maj", [key_tonic_pc])
            best_sc = -1e9
            for root, qual, tones in candidates:
                in_chord = sum(chroma[t] for t in tones)
                out_chord = sum(chroma[pc] for pc in range(12) if pc not in tones)
                sc = in_chord * 1.45 - out_chord * 0.65
                if root in diatonic_pcs:
                    sc += 0.28
                if all(t in diatonic_pcs for t in tones[:3]):
                    sc += 0.32
                if root == lowest_pc:
                    sc += 0.35
                if qual in ("7", "m7", "maj7"):
                    sc -= 0.22  # Prefer triads unless 7th tone has strong evidence
                elif qual == "dim":
                    sc -= 0.45
                if sc > best_sc:
                    best_sc = sc
                    best_c = (root, qual, tones)

            root, qual, tones = best_c
            sym = pc_name(root, prefer_flat) + QUALITY_DISPLAY[qual]
            if spans and spans[-1].symbol == sym:
                spans[-1].duration = round(spans[-1].duration + (w1 - w0), 4)
            else:
                spans.append(
                    ChordSpan(
                        symbol=sym,
                        root_pc=root,
                        quality=qual,
                        tones=list(tones),
                        bass_pc=root,
                        beat=w0,
                        duration=w1 - w0,
                    )
                )
    return spans


def build_bars(total_beats: float, beats_per_bar: int, beat_unit: int) -> list[BarInfo]:
    bar_len = max(0.5, float(beats_per_bar) * 4.0 / float(beat_unit))
    num_bars = max(1, int(math.ceil(max(0.5, total_beats - 1e-4) / bar_len)))
    bars: list[BarInfo] = []
    for idx in range(num_bars):
        b0 = idx * bar_len
        b1 = (idx + 1) * bar_len
        bars.append(BarInfo(bar=idx + 1, start_beat=b0, end_beat=b1))
    return bars


def normalize_section_label(raw_name: str, index: int = 1) -> tuple[str, str]:
    clean = re.sub(r"[\[\](){}:#%]+", " ", raw_name or "").strip()
    low = clean.lower()
    for key, zh in SECTION_LABELS_ZH.items():
        if key in low:
            num_match = re.search(r"(\d+|[A-Za-z])$", clean)
            suffix = f" {num_match.group(1)}" if num_match and num_match.group(1).isdigit() else ""
            canon = key.capitalize() + suffix
            return canon, f"{zh}{suffix}"
    if clean:
        return clean, clean
    return f"Section {index}", f"乐段 {index}"


def infer_default_sections(bars: list[BarInfo], vocal_notes: list[SymbolicNote], inst_notes: list[SymbolicNote]) -> list[SectionSpan]:
    """Create sensible phrase/section spans (4 or 8 bars) when input lacks explicit section markers."""
    if not bars:
        return []
    n_bars = len(bars)
    if n_bars <= 8:
        return [
            SectionSpan(
                name="Theme",
                label="主题乐段",
                start_bar=1,
                end_bar=n_bars,
                start_beat=bars[0].start_beat,
                end_beat=bars[-1].end_beat,
            )
        ]

    # Check bar-by-bar vocal presence and average pitch energy
    bar_has_vocal = []
    bar_pitch_energy = []
    all_notes = vocal_notes + inst_notes
    for b in bars:
        v_in = [n for n in vocal_notes if b.start_beat - 0.1 <= n.beat < b.end_beat - 0.05]
        a_in = [n for n in all_notes if b.start_beat - 0.1 <= n.beat < b.end_beat - 0.05]
        bar_has_vocal.append(bool(v_in))
        avg_p = (sum(n.midi for n in a_in) / len(a_in)) if a_in else 0.0
        bar_pitch_energy.append(avg_p + len(a_in) * 0.8)

    chunk = 8 if n_bars >= 16 else 4
    sections: list[SectionSpan] = []
    median_energy = sorted(bar_pitch_energy)[len(bar_pitch_energy) // 2] if bar_pitch_energy else 60.0
    verse_idx = 0
    chorus_idx = 0

    idx = 0
    while idx < n_bars:
        end_idx = min(n_bars, idx + chunk)
        if n_bars - end_idx <= 2:
            end_idx = n_bars
        has_v = any(bar_has_vocal[idx:end_idx]) if vocal_notes else True
        seg_energy = sum(bar_pitch_energy[idx:end_idx]) / max(1, end_idx - idx)

        if idx == 0 and vocal_notes and not has_v:
            name, label = "Intro", "前奏"
        elif end_idx == n_bars and vocal_notes and not has_v:
            name, label = "Outro", "尾奏"
        elif vocal_notes and not has_v:
            name, label = "Interlude", "间奏"
        elif seg_energy >= median_energy + 2.2 and idx >= 4:
            chorus_idx += 1
            suf = f" {chorus_idx}" if chorus_idx > 1 else ""
            name, label = f"Chorus{suf}", f"副歌{suf}"
        else:
            verse_idx += 1
            suf = f" {verse_idx}" if verse_idx > 1 else ""
            name, label = f"Verse{suf}", f"主歌{suf}"

        sections.append(
            SectionSpan(
                name=name,
                label=label,
                start_bar=bars[idx].bar,
                end_bar=bars[end_idx - 1].bar,
                start_beat=bars[idx].start_beat,
                end_beat=bars[end_idx - 1].end_beat,
            )
        )
        idx = end_idx
    return sections
