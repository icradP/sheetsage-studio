from __future__ import annotations

import math
import base64
from dataclasses import replace
import struct
from typing import Any
import xml.etree.ElementTree as ET

from .arranger import STYLE_PRESETS
from .models import ArrangedNote, ArrangedScore, ChordSpan, LeadSheetDoc
from .parsers import synthesize_abc_from_doc
from .theory import FLAT_PREF_TONICS, WHITE_PCS, key_fifths, parse_key_string

# --- 1. Dual-Track Standard MIDI File (.mid) Exporter ---

def _encode_varlen(val: int) -> bytes:
    v = max(0, int(val))
    out = [v & 0x7F]
    v >>= 7
    while v > 0:
        out.append((v & 0x7F) | 0x80)
        v >>= 7
    out.reverse()
    return bytes(out)


def _build_midi_track(events: list[tuple[int, int, bytes]]) -> bytes:
    """Build MTrk chunk from list of (tick, priority, payload). Lower priority runs first (NoteOff before NoteOn)."""
    ordered = sorted(events, key=lambda e: (e[0], e[1]))
    buf = bytearray()
    last_tick = 0
    for tick, _, payload in ordered:
        delta = max(0, tick - last_tick)
        buf.extend(_encode_varlen(delta))
        buf.extend(payload)
        last_tick = max(last_tick, tick)
    buf.extend(b"\x00\xff\x2f\x00")  # End of Track
    return b"MTrk" + struct.pack(">I", len(buf)) + bytes(buf)


def export_dual_track_midi(arranged: ArrangedScore) -> bytes:
    division = 480
    us_per_beat = max(100_000, int(round(60_000_000.0 / max(24.0, arranged.bpm))))
    _, tonic_pc, mode = parse_key_string(arranged.key)
    fifths = max(-7, min(7, key_fifths(tonic_pc, mode)))
    is_minor = 1 if mode == "minor" else 0
    dd_pow = int(round(math.log2(max(1, arranged.beat_unit))))

    # Track 0: Conductor metadata & section markers
    meta_events: list[tuple[int, int, bytes]] = []
    title_bytes = arranged.title.encode("utf-8")[:120]
    meta_events.append((0, 0, b"\xff\x03" + _encode_varlen(len(title_bytes)) + title_bytes))
    meta_events.append((0, 1, b"\xff\x51\x03" + struct.pack(">I", us_per_beat)[1:]))
    meta_events.append((0, 2, b"\xff\x58\x04" + bytes([arranged.beats_per_bar, dd_pow, 24, 8])))
    meta_events.append((0, 3, b"\xff\x59\x02" + struct.pack(">bB", fifths, is_minor)))

    for sec in arranged.sections:
        t_sec = int(round(sec.start_beat * division))
        sec_b = f"{sec.name} ({sec.label})".encode("utf-8")[:80]
        meta_events.append((t_sec, 4, b"\xff\x06" + _encode_varlen(len(sec_b)) + sec_b))

    gm_prog = 10 if arranged.style == "music_box" else 0  # 10 = Music Box, 0 = Acoustic Grand Piano

    def render_hand_track(hand: int, name: str, channel: int) -> bytes:
        tr_events: list[tuple[int, int, bytes]] = []
        nb = name.encode("utf-8")
        tr_events.append((0, 0, b"\xff\x03" + _encode_varlen(len(nb)) + nb))
        tr_events.append((0, 1, bytes([0xC0 | channel, gm_prog])))

        hand_notes = sorted([n for n in arranged.notes if n.hand == hand], key=lambda x: (x.beat, x.midi))
        # Prevent overlapping identical pitches on same channel
        active_end: dict[int, int] = {}
        normalized: list[tuple[int, int, int, int]] = []
        for n in hand_notes:
            t0 = max(0, int(round(n.beat * division)))
            t1 = max(t0 + 12, int(round((n.beat + n.duration) * division)))
            midi = max(0, min(127, int(n.midi)))
            vel = max(1, min(127, int(n.velocity)))
            if midi in active_end and active_end[midi] > t0:
                # Trim previous note of same pitch
                for idx_prev in range(len(normalized) - 1, -1, -1):
                    p_t0, p_t1, p_m, p_v = normalized[idx_prev]
                    if p_m == midi and p_t1 > t0:
                        if t0 > p_t0 + 6:
                            normalized[idx_prev] = (p_t0, t0, p_m, p_v)
                        else:
                            normalized.pop(idx_prev)
                        break
            active_end[midi] = t1
            normalized.append((t0, t1, midi, vel))

        for t0, t1, midi, vel in normalized:
            tr_events.append((t0, 20, bytes([0x90 | channel, midi, vel])))
            tr_events.append((t1, 10, bytes([0x80 | channel, midi, 0])))
        return _build_midi_track(tr_events)

    chunks = [
        _build_midi_track(meta_events),
        render_hand_track(0, "Right Hand Melody", 0),
        render_hand_track(1, "Left Hand Piano", 1),
    ]
    header = struct.pack(">4sIHHH", b"MThd", 6, 1, len(chunks), division)
    return header + b"".join(chunks)


# --- 2. Dual-Staff Piano MusicXML (.musicxml) Exporter ---

SHARP_STEPS = [("C", 0), ("C", 1), ("D", 0), ("D", 1), ("E", 0), ("F", 0), ("F", 1), ("G", 0), ("G", 1), ("A", 0), ("A", 1), ("B", 0)]
FLAT_STEPS = [("C", 0), ("D", -1), ("D", 0), ("E", -1), ("E", 0), ("F", 0), ("G", -1), ("G", 0), ("A", -1), ("A", 0), ("B", -1), ("B", 0)]

MUSICXML_KIND_MAP = {
    "maj": "major",
    "m": "minor",
    "7": "dominant",
    "maj7": "major-seventh",
    "m7": "minor-seventh",
    "dim": "diminished",
    "dim7": "diminished-seventh",
    "m7b5": "half-diminished",
    "aug": "augmented",
    "sus4": "suspended-fourth",
    "sus2": "suspended-second",
    "6": "major-sixth",
    "m6": "minor-sixth",
    "add9": "major",
    "9": "dominant-ninth",
    "maj9": "major-ninth",
    "m9": "minor-ninth",
    "7sus4": "suspended-fourth",
    "5": "power",
}


def _div_to_note_type(divs: int, divisions: int = 16) -> tuple[str, int]:
    # divisions=16 per quarter note -> whole=64, half=32, quarter=16, eighth=8, 16th=4, 32nd=2
    table = [
        (96, "whole", 1),
        (64, "whole", 0),
        (48, "half", 1),
        (32, "half", 0),
        (24, "quarter", 1),
        (16, "quarter", 0),
        (12, "eighth", 1),
        (8, "eighth", 0),
        (6, "16th", 1),
        (4, "16th", 0),
        (3, "32nd", 1),
        (2, "32nd", 0),
        (1, "64th", 0),
    ]
    for d_val, n_type, dots in table:
        if divs >= d_val:
            return n_type, dots
    return "64th", 0


def _split_clean_durations(total_divs: int) -> list[int]:
    """Decompose an arbitrary division span into clean printable MusicXML note/rest durations."""
    standard = [64, 48, 32, 24, 16, 12, 8, 6, 4, 3, 2, 1]
    out: list[int] = []
    rem = int(total_divs)
    while rem > 0:
        for s in standard:
            if s <= rem:
                out.append(s)
                rem -= s
                break
    return out


def export_piano_musicxml(arranged: ArrangedScore) -> str:
    """Export dual-staff score-partwise MusicXML compatible with MuseScore & music-tile-studio parsePianoXml."""
    divisions = 16  # 16 divisions per quarter-note beat
    _, tonic_pc, mode = parse_key_string(arranged.key)
    fifths = key_fifths(tonic_pc, mode)
    prefer_flat = fifths < 0 or tonic_pc in FLAT_PREF_TONICS

    root = ET.Element("score-partwise", {"version": "3.1"})
    work = ET.SubElement(root, "work")
    ET.SubElement(work, "work-title").text = f"{arranged.title} ({arranged.style_label})"

    part_list = ET.SubElement(root, "part-list")
    score_part = ET.SubElement(part_list, "score-part", {"id": "P1"})
    ET.SubElement(score_part, "part-name").text = "Piano"

    part = ET.SubElement(root, "part", {"id": "P1"})

    # Quantize notes onto 1/16-quarter-note division grid per hand and slice across bar boundaries with ties
    measure_divs = max(4, int(round(arranged.bar_beats * divisions)))
    n_bars = max(1, len(arranged.bars))

    # Map bar_index -> hand -> list of (offset_div, dur_div, midi, tie_stop, tie_start)
    bar_events: list[dict[int, list[tuple[int, int, int, bool, bool]]]] = [{0: [], 1: []} for _ in range(n_bars)]

    for hand in (0, 1):
        hand_notes = sorted([n for n in arranged.notes if n.hand == hand], key=lambda x: (x.beat, x.midi))
        # Group simultaneous attacks into chord events with unified duration so <chord/> advances cleanly
        groups: list[tuple[int, int, list[int]]] = []
        for n in hand_notes:
            start_d = max(0, int(round(n.beat * divisions)))
            dur_d = max(2, int(round(n.duration * divisions)))
            if start_d >= n_bars * measure_divs:
                continue
            end_d = min(n_bars * measure_divs, start_d + dur_d)
            if groups and groups[-1][0] == start_d:
                g_start, g_end, g_midis = groups[-1]
                if n.midi not in g_midis:
                    g_midis.append(n.midi)
                groups[-1] = (g_start, min(g_end, end_d), g_midis)
            else:
                groups.append((start_d, end_d, [n.midi]))

        # Truncate overlapping chord groups within the same staff voice so staff cursor stays strictly monotonic
        for idx in range(len(groups)):
            g_start, g_end, g_midis = groups[idx]
            if idx + 1 < len(groups) and g_end > groups[idx + 1][0]:
                g_end = max(g_start + 1, groups[idx + 1][0])
            if g_end <= g_start:
                continue

            # Split across barlines with ties
            cur = g_start
            while cur < g_end:
                b_idx = cur // measure_divs
                if b_idx >= n_bars:
                    break
                b_start = b_idx * measure_divs
                b_end = (b_idx + 1) * measure_divs
                seg_end = min(g_end, b_end)
                sub_chunks = _split_clean_durations(seg_end - cur)
                sub_cur = cur
                for c_idx, c_dur in enumerate(sub_chunks):
                    tie_stop = (sub_cur > g_start)
                    tie_start = (sub_cur + c_dur < g_end)
                    for m_pitch in sorted(g_midis):
                        bar_events[b_idx][hand].append((sub_cur - b_start, c_dur, m_pitch, tie_stop, tie_start))
                    sub_cur += c_dur
                cur = seg_end

    # Index chords by bar
    chords_by_bar: dict[int, list[tuple[int, ChordSpan]]] = {}
    for c in arranged.chords:
        d0 = max(0, int(round(c.beat * divisions)))
        b_idx = d0 // measure_divs
        if 0 <= b_idx < n_bars:
            chords_by_bar.setdefault(b_idx, []).append((d0 - b_idx * measure_divs, c))

    for b_idx in range(n_bars):
        m_el = ET.SubElement(part, "measure", {"number": str(b_idx + 1)})
        if b_idx == 0:
            attr = ET.SubElement(m_el, "attributes")
            ET.SubElement(attr, "divisions").text = str(divisions)
            key_el = ET.SubElement(attr, "key")
            ET.SubElement(key_el, "fifths").text = str(fifths)
            ET.SubElement(key_el, "mode").text = mode
            time_el = ET.SubElement(attr, "time")
            ET.SubElement(time_el, "beats").text = str(arranged.beats_per_bar)
            ET.SubElement(time_el, "beat-type").text = str(arranged.beat_unit)
            ET.SubElement(attr, "staves").text = "2"

            clef1 = ET.SubElement(attr, "clef", {"number": "1"})
            ET.SubElement(clef1, "sign").text = "G"
            ET.SubElement(clef1, "line").text = "2"
            clef2 = ET.SubElement(attr, "clef", {"number": "2"})
            ET.SubElement(clef2, "sign").text = "F"
            ET.SubElement(clef2, "line").text = "4"

            dir_el = ET.SubElement(m_el, "direction", {"placement": "above"})
            ET.SubElement(dir_el, "sound", {"tempo": str(round(arranged.bpm, 1))})

        bar_harmonies = dict(chords_by_bar.get(b_idx, []))

        for hand in (0, 1):
            if hand == 1:
                backup = ET.SubElement(m_el, "backup")
                ET.SubElement(backup, "duration").text = str(measure_divs)

            staff_num = str(hand + 1)
            voice_num = str(hand + 1)
            evs = sorted(bar_events[b_idx][hand], key=lambda x: (x[0], x[2]))

            cursor = 0
            ev_i = 0
            while ev_i < len(evs):
                off, dur, _, _, _ = evs[ev_i]
                if off > cursor:
                    for r_dur in _split_clean_durations(off - cursor):
                        if hand == 0 and cursor in bar_harmonies:
                            _append_harmony_xml(m_el, bar_harmonies.pop(cursor), prefer_flat)
                        _append_rest_xml(m_el, r_dur, voice_num, staff_num, divisions)
                        cursor += r_dur

                if hand == 0 and cursor in bar_harmonies:
                    _append_harmony_xml(m_el, bar_harmonies.pop(cursor), prefer_flat)

                # Emit all notes starting at `off`
                ev_j = ev_i
                while ev_j < len(evs) and evs[ev_j][0] == off:
                    _, n_dur, midi, t_stop, t_start = evs[ev_j]
                    _append_note_xml(
                        m_el,
                        midi=midi,
                        dur=n_dur,
                        voice=voice_num,
                        staff=staff_num,
                        is_chord=(ev_j > ev_i),
                        tie_stop=t_stop,
                        tie_start=t_start,
                        prefer_flat=prefer_flat,
                        divisions=divisions,
                    )
                    ev_j += 1
                cursor = off + dur
                ev_i = ev_j

            if cursor < measure_divs:
                for r_dur in _split_clean_durations(measure_divs - cursor):
                    if hand == 0 and cursor in bar_harmonies:
                        _append_harmony_xml(m_el, bar_harmonies.pop(cursor), prefer_flat)
                    _append_rest_xml(m_el, r_dur, voice_num, staff_num, divisions)
                    cursor += r_dur

    ET.indent(root, space="  ")
    xml_body = ET.tostring(root, encoding="unicode")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + xml_body


def _append_harmony_xml(parent: ET.Element, chord: ChordSpan, prefer_flat: bool):
    harm = ET.SubElement(parent, "harmony")
    root_el = ET.SubElement(harm, "root")
    step, alter = (FLAT_STEPS if prefer_flat else SHARP_STEPS)[chord.root_pc % 12]
    ET.SubElement(root_el, "root-step").text = step
    if alter != 0:
        ET.SubElement(root_el, "root-alter").text = str(alter)
    ET.SubElement(harm, "kind").text = MUSICXML_KIND_MAP.get(chord.quality, "major")
    if chord.bass_pc != chord.root_pc:
        bass_el = ET.SubElement(harm, "bass")
        b_step, b_alt = (FLAT_STEPS if prefer_flat else SHARP_STEPS)[chord.bass_pc % 12]
        ET.SubElement(bass_el, "bass-step").text = b_step
        if b_alt != 0:
            ET.SubElement(bass_el, "bass-alter").text = str(b_alt)


def _append_rest_xml(parent: ET.Element, dur: int, voice: str, staff: str, divisions: int):
    n_el = ET.SubElement(parent, "note")
    ET.SubElement(n_el, "rest")
    ET.SubElement(n_el, "duration").text = str(dur)
    ET.SubElement(n_el, "voice").text = voice
    n_type, dots = _div_to_note_type(dur, divisions)
    ET.SubElement(n_el, "type").text = n_type
    for _ in range(dots):
        ET.SubElement(n_el, "dot")
    ET.SubElement(n_el, "staff").text = staff


def _append_note_xml(
    parent: ET.Element,
    midi: int,
    dur: int,
    voice: str,
    staff: str,
    is_chord: bool,
    tie_stop: bool,
    tie_start: bool,
    prefer_flat: bool,
    divisions: int,
):
    n_el = ET.SubElement(parent, "note")
    if is_chord:
        ET.SubElement(n_el, "chord")
    pitch_el = ET.SubElement(n_el, "pitch")
    step, alter = (FLAT_STEPS if prefer_flat else SHARP_STEPS)[midi % 12]
    octave = (midi // 12) - 1
    ET.SubElement(pitch_el, "step").text = step
    if alter != 0:
        ET.SubElement(pitch_el, "alter").text = str(alter)
    ET.SubElement(pitch_el, "octave").text = str(octave)
    ET.SubElement(n_el, "duration").text = str(dur)
    if tie_stop:
        ET.SubElement(n_el, "tie", {"type": "stop"})
    if tie_start:
        ET.SubElement(n_el, "tie", {"type": "start"})
    ET.SubElement(n_el, "voice").text = voice
    n_type, dots = _div_to_note_type(dur, divisions)
    ET.SubElement(n_el, "type").text = n_type
    for _ in range(dots):
        ET.SubElement(n_el, "dot")
    ET.SubElement(n_el, "staff").text = staff
    if tie_stop or tie_start:
        notations = ET.SubElement(n_el, "notations")
        if tie_stop:
            ET.SubElement(notations, "tied", {"type": "stop"})
        if tie_start:
            ET.SubElement(notations, "tied", {"type": "start"})


# --- 3. ABC Score & Star Tile Bridge Payload Exporter ---

WHITE_PC_TO_JIANPU = {0: "1", 2: "2", 4: "3", 5: "4", 7: "5", 9: "6", 11: "7"}
BLACK_SNAP_PC = {1: 0, 3: 4, 6: 5, 8: 7, 10: 11}

STAR_TILE_SUPPORTED_CHORDS = {
    "C",
    "Dm",
    "Em",
    "F",
    "G",
    "Am",
    "Bdim",
    "G7",
    "Cmaj7",
    "Fmaj7",
    "Am7",
    "Dm7",
    "Em7",
    "Csus4",
    "Gsus4",
}


def _midi_to_tile_degree(midi: int) -> str:
    pc = midi % 12
    nat_pc = pc if pc in WHITE_PCS else BLACK_SNAP_PC[pc]
    if nat_pc == 0 and midi >= 69:
        return "1'"
    return WHITE_PC_TO_JIANPU[nat_pc]


def _format_jianpu_token(symbol: str, quarters_sixteenth: int) -> str:
    # quarters_sixteenth is in 1/4-beat units (1 = 0.25 beat = /4, 2 = 0.5 beat = /2, 4 = 1.0 beat)
    if quarters_sixteenth == 4:
        return symbol
    if quarters_sixteenth == 2:
        return f"{symbol}/2"
    if quarters_sixteenth == 1:
        return f"{symbol}/4"
    if quarters_sixteenth == 3:
        return f"{symbol}*3/4" if symbol != "0" else "0/2 0/4"
    return symbol


def _notes_to_star_tile_jianpu(notes: list[ArrangedNote], total_beats: float, bar_beats: float, shift_to_c: int) -> str:
    ppq = 4  # 1/4 beat resolution (/4, /2, 1, -)
    bar_ticks = max(4, int(round(bar_beats * ppq)))
    total_ticks = max(bar_ticks, int(round(total_beats * ppq)))

    by_tick: dict[int, tuple[int, list[str]]] = {}
    for n in sorted(notes, key=lambda x: (x.beat, x.midi)):
        t0 = max(0, int(round(n.beat * ppq)))
        if t0 >= total_ticks:
            continue
        dur = max(1, int(round(n.duration * ppq)))
        deg = _midi_to_tile_degree(n.midi + shift_to_c)
        if t0 not in by_tick:
            by_tick[t0] = (dur, [deg])
        else:
            old_dur, degs = by_tick[t0]
            if deg not in degs and len(degs) < 2:
                degs.append(deg)
            by_tick[t0] = (max(old_dur, dur), degs)

    events = sorted(by_tick.items(), key=lambda x: x[0])
    tokens: list[str] = []
    at = 0

    def emit_span(sym: str, ticks: int):
        nonlocal at
        cur_sym = sym
        rem = ticks
        while rem > 0:
            if at > 0 and at % bar_ticks == 0:
                tokens.append("|")
            to_bar_end = bar_ticks - (at % bar_ticks)
            # Pick largest clean unit (4, 2, 1) that fits rem and to_bar_end
            limit = min(rem, to_bar_end)
            step = 4 if limit >= 4 else (2 if limit >= 2 else 1)
            tokens.append(_format_jianpu_token(cur_sym, step))
            at += step
            rem -= step
            if cur_sym != "0":
                cur_sym = "-"

    for idx, (tick, (dur, degs)) in enumerate(events):
        if tick > at:
            emit_span("0", tick - at)
        next_t = events[idx + 1][0] if idx + 1 < len(events) else min(total_ticks, tick + dur)
        span = max(1, min(dur, next_t - tick))
        sym = "+".join(degs)
        emit_span(sym, span)

    if at < total_ticks and events:
        emit_span("0", total_ticks - at)
    while tokens and tokens[-1] == "|":
        tokens.pop()

    # Format 4 bars per line
    bars_str = " ".join(tokens).split(" | ")
    lines = [" | ".join(bars_str[i : i + 4]) for i in range(0, len(bars_str), 4)]
    return " |\n".join(lines)


def _map_chord_to_star_tile(chord: ChordSpan, shift_to_c: int) -> str:
    pc = (chord.root_pc + shift_to_c) % 12
    # Snap non-diatonic roots to closest diatonic degree in C major
    diatonic_root = {
        0: ("C", "maj"),
        1: ("Dm", "m"),
        2: ("Dm", "m"),
        3: ("Em", "m"),
        4: ("Em", "m"),
        5: ("F", "maj"),
        6: ("F", "maj"),
        7: ("G", "maj"),
        8: ("Am", "m"),
        9: ("Am", "m"),
        10: ("G", "maj"),
        11: ("Bdim", "dim"),
    }
    base_name, default_q = diatonic_root[pc]
    root_letter = base_name[0]
    q = chord.quality

    candidates = []
    if root_letter == "C":
        candidates = ["Cmaj7" if "7" in q else ("Csus4" if "sus" in q else "C")]
    elif root_letter == "D":
        candidates = ["Dm7" if "7" in q else "Dm"]
    elif root_letter == "E":
        candidates = ["Em7" if "7" in q else "Em"]
    elif root_letter == "F":
        candidates = ["Fmaj7" if "7" in q else "F"]
    elif root_letter == "G":
        candidates = ["Gsus4" if "sus" in q else ("G7" if "7" in q else "G")]
    elif root_letter == "A":
        candidates = ["Am7" if "7" in q else "Am"]
    else:
        candidates = ["Bdim"]

    pick = candidates[0]
    return pick if pick in STAR_TILE_SUPPORTED_CHORDS else base_name


def export_down_midi(arranged: ArrangedScore, variant: str) -> bytes:
    pitches = arranged.tile_info["protection"][variant]
    lead = [n for n in arranged.notes if n.role=="lead" and n.hand==0]
    line = [replace(n,midi=m) for n,m in zip(lead,pitches,strict=True)]
    return export_dual_track_midi(replace(arranged,notes=line))


def export_original_score(doc: LeadSheetDoc) -> dict[str, Any]:
    """Return the transcription at native pitch and timing, before any arrangement.

    Take values directly from the score. LeadSheetDoc.to_dict() rounds durations
    for its UI, and the eight-note exporter additionally changes the notes.
    """
    notes = [
        {"midi": n.midi, "beat": n.beat, "length": n.duration, "hand": hand}
        for track, hand in ((doc.vocal_notes, 0), (doc.inst_notes, int(bool(doc.vocal_notes))))
        for n in track
    ]
    notes.sort(key=lambda n: (n["beat"], n["hand"]))
    return {
        "schema": "studio-score/v1",
        "title": doc.title,
        "bpm": doc.bpm,
        "measures": [
            {"bar": bar.bar, "label": str(bar.bar), "beat": bar.start_beat, "end": bar.end_beat}
            for bar in doc.bars
        ],
        "notes": notes,
        "labels": ["主旋律", "器乐"] if doc.vocal_notes else ["器乐旋律", "伴奏"],
    }


def export_star_tile_payload(doc: LeadSheetDoc, arranged: ArrangedScore) -> dict[str, Any]:
    """Generate Jianpu + Chord Track + Dual-track notes directly usable by music-tile-studio."""
    _, tonic_pc, mode = parse_key_string(arranged.key)
    # Shift major tonic -> C (0), minor tonic -> A (9) so all diatonic tones land on C4-C5 white keys
    target_pc = 9 if mode == "minor" else 0
    raw_shift = (target_pc - tonic_pc) % 12
    shift_to_c = raw_shift - 12 if raw_shift > 6 else raw_shift
    if arranged.style == "star_tile":
        # The arranger already transposed both tracks and folded them onto the eight tiles.
        shift_to_c = 0

    rh_notes = [n for n in arranged.notes if n.hand == 0 and n.role == "lead"]
    if not rh_notes:
        rh_notes = [n for n in arranged.notes if n.hand == 0]
    lh_notes = [n for n in arranged.notes if n.hand == 1]

    melody_jianpu = _notes_to_star_tile_jianpu(rh_notes, arranged.total_beats, arranged.bar_beats, shift_to_c)
    backing_jianpu = _notes_to_star_tile_jianpu(lh_notes, arranged.total_beats, arranged.bar_beats, shift_to_c)

    # Bar-aligned chord track for music-tile-studio chord-track.js
    bar_chords_out: list[str] = []
    for bar in arranged.bars:
        in_bar = [
            c
            for c in arranged.chords
            if c.beat < bar.end_beat - 1e-4 and c.beat + c.duration > bar.start_beat + 1e-4
        ]
        if not in_bar:
            bar_chords_out.append("C" if mode == "major" else "Am")
            continue
        if len(in_bar) == 1:
            bar_chords_out.append(_map_chord_to_star_tile(in_bar[0], shift_to_c))
        else:
            # Up to 2 chords in a bar
            mapped = [_map_chord_to_star_tile(c, shift_to_c) for c in in_bar[:2]]
            bar_chords_out.append(mapped[0] if mapped[0] == mapped[1] else f"{mapped[0]} {mapped[1]}")

    chord_lines = [" | ".join(bar_chords_out[i : i + 4]) for i in range(0, len(bar_chords_out), 4)]
    chord_track_str = " |\n".join(chord_lines)

    # Use exact beat offsets for the whole-score importer. The editable text is quantized.
    pitches = {"1": 60, "2": 62, "3": 64, "4": 65, "5": 67, "6": 69, "7": 71, "1'": 72}
    tile_notes = []
    for note in sorted(rh_notes + lh_notes, key=lambda n: (n.beat, n.hand, n.midi)):
        if not 0 <= note.beat < arranged.total_beats or note.duration <= 0:
            continue
        degree = _midi_to_tile_degree(note.midi + shift_to_c)
        tile_notes.append({
            "beat": round(note.beat, 6),
            "length": round(min(note.duration, arranged.total_beats - note.beat), 6),
            "hand": note.hand, "midi": pitches[degree],
        })

    preset_meta = STYLE_PRESETS.get(arranged.style, STYLE_PRESETS["pop_ballad"])
    melody_only_abc = synthesize_abc_from_doc(doc, melody_only=True)
    variants = {}
    audit = (arranged.tile_info or {}).get("protection",{})
    if audit.get("status") in ("down","interval"):
        variants["melody_midi"] = {kind:base64.b64encode(export_down_midi(arranged,kind)).decode("ascii")
                                   for kind in ("strict","uniform") if kind in audit}

    return {
        "schema": "star-tile-bridge/v1",
        **variants,
        **({"tile_info": arranged.tile_info} if arranged.tile_info is not None else {}),
        "title": arranged.title,
        "style": arranged.style,
        "style_label": arranged.style_label,
        "bpm": round(arranged.bpm, 1),
        "meter": f"{arranged.beats_per_bar}/{arranged.beat_unit}",
        "source_key": arranged.key,
        "white_key_shift_applied": shift_to_c,
        "start_bar": arranged.start_bar,
        "end_bar": arranged.end_bar,
        "bars": [b.to_dict() for b in arranged.bars],
        "notes": tile_notes,
        "jianpu_melody": melody_jianpu,
        "chord_track": chord_track_str,
        "accompaniment_jianpu": backing_jianpu,
        "sections": [s.to_dict() for s in arranged.sections],
        "yue2_cover_pack": {
            "cot_mode": "melody",
            "style_prompt": f"{preset_meta['yue2_prompt']}, {int(round(arranged.bpm))} BPM",
            "melody_abc": melody_only_abc,
        },
    }


def export_arranged_abc(doc: LeadSheetDoc, arranged: ArrangedScore) -> str:
    """Export ABC lead sheet reflecting the sliced bar range, BPM, and key transposition."""
    from .models import SymbolicNote

    lead_notes = [
        SymbolicNote(midi=n.midi, beat=n.beat, duration=n.duration, velocity=n.velocity, track="vocal")
        for n in arranged.notes
        if n.hand == 0 and n.role == "lead"
    ]
    sliced_doc = LeadSheetDoc(
        title=f"{arranged.title} ({arranged.style_label})",
        source_kind=doc.source_kind,
        engine_used=doc.engine_used,
        bpm=arranged.bpm,
        beats_per_bar=arranged.beats_per_bar,
        beat_unit=arranged.beat_unit,
        key=arranged.key,
        key_tonic_pc=0,
        key_mode="minor" if arranged.key.endswith("m") else "major",
        total_beats=arranged.total_beats,
        bars=arranged.bars,
        sections=arranged.sections,
        vocal_notes=lead_notes,
        inst_notes=[],
        chords=arranged.chords,
    )
    return synthesize_abc_from_doc(sliced_doc, melody_only=False)
