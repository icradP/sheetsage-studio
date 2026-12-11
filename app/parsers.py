from __future__ import annotations

import json
import math
from pathlib import Path
import re
import struct
from typing import Any

from .models import BarInfo, ChordSpan, LeadSheetDoc, SectionSpan, SymbolicNote
from .theory import (
    FLAT_PREF_TONICS,
    NOTE_TO_PC,
    build_bars,
    estimate_key_from_notes,
    infer_chords_from_notes,
    infer_default_sections,
    key_accidental_map,
    normalize_section_label,
    parse_chord_symbol,
    parse_key_string,
    pc_name,
)

BASE_LETTER_MIDI = {"C": 60, "D": 62, "E": 64, "F": 65, "G": 67, "A": 69, "B": 71}


def _parse_fraction(text: str, default_val: float = 1.0) -> float:
    s = (text or "").strip()
    if not s:
        return default_val
    if "/" in s:
        parts = s.split("/")
        if all(p == "" for p in parts):
            return 1.0 / (2 ** (len(parts) - 1))
        num = float(parts[0]) if parts[0] else 1.0
        den = float(parts[1]) if len(parts) > 1 and parts[1] else 2.0
        return num / den if den > 0 else default_val
    try:
        return float(s)
    except ValueError:
        return default_val


def _classify_voice_role(vid: str, meta: str) -> str:
    low = f"{vid} {meta}".lower()
    if any(k in low for k in ("chord", "harm", "acc", "comp")):
        return "chord"
    if any(k in low for k in ("ins", "inst", "accomp", "lead_ins", "piano", "guitar", "synth")):
        return "instrumental"
    if any(k in low for k in ("voc", "voice", "sing", "melody", "lead")):
        return "vocal"
    if vid in ("2", "v2", "ins"):
        return "instrumental"
    return "vocal"


def parse_abc_to_doc(
    abc_text: str,
    title_hint: str = "",
    source_kind: str = "abc",
    engine_used: str = "ABC 曲谱解析",
) -> LeadSheetDoc:
    title = title_hint.strip() or "未命名曲谱"
    beats_per_bar = 4
    beat_unit = 4
    unit_note_beats = 0.5  # L:1/8 -> 0.5 quarter-note beats
    explicit_l = False
    bpm = 112.0
    key_str, key_tonic_pc, key_mode = "C", 0, "major"
    key_accs = key_accidental_map("C")

    voice_roles: dict[str, str] = {"1": "vocal"}
    voice_cursors: dict[str, float] = {"1": 0.0}
    voice_open_ties: dict[tuple[str, int], SymbolicNote] = {}
    current_voice = "1"

    vocal_notes: list[SymbolicNote] = []
    inst_notes: list[SymbolicNote] = []
    raw_chords: list[tuple[float, str]] = []
    raw_sections: list[tuple[float, str]] = []
    pending_section_name: str | None = None
    warnings: list[str] = []

    def apply_header(tag: str, val: str):
        nonlocal title, beats_per_bar, beat_unit, unit_note_beats, explicit_l
        nonlocal bpm, key_str, key_tonic_pc, key_mode, key_accs, current_voice, pending_section_name
        val = val.strip()
        if tag == "T" and val and not title_hint:
            title = val
        elif tag == "M":
            if val == "C":
                beats_per_bar, beat_unit = 4, 4
            elif val == "C|":
                beats_per_bar, beat_unit = 2, 2
            elif "/" in val:
                a, b = val.split("/", 1)
                try:
                    beats_per_bar = max(1, int(a.strip()))
                    beat_unit = max(1, int(b.strip()))
                except ValueError:
                    pass
            if not explicit_l:
                ratio = beats_per_bar / beat_unit
                unit_note_beats = 0.25 if ratio < 0.75 else 0.5
        elif tag == "L":
            explicit_l = True
            unit_note_beats = max(0.03125, _parse_fraction(val, 0.125) * 4.0)
        elif tag == "Q":
            # Examples: 1/4=120, "Moderato" 1/4=96, 120, 3/8=60
            m_eq = re.search(r"(?:(\d+\s*/\s*\d+)\s*=\s*)?(\d+(?:\.\d+)?)", val)
            if m_eq:
                q_num = float(m_eq.group(2))
                if m_eq.group(1):
                    ref_beats = _parse_fraction(m_eq.group(1).replace(" ", ""), 0.25) * 4.0
                    bpm = max(24.0, min(320.0, q_num * ref_beats))
                else:
                    bpm = max(24.0, min(320.0, q_num))
        elif tag == "K":
            # Strip clef=... or transpose=... descriptors after key name
            key_token = val.split()[0] if val.split() else "C"
            key_str, key_tonic_pc, key_mode = parse_key_string(key_token)
            key_accs = key_accidental_map(key_str)
        elif tag == "V":
            parts = val.split(None, 1)
            vid = parts[0] if parts else "1"
            meta = parts[1] if len(parts) > 1 else ""
            if vid not in voice_roles or meta:
                voice_roles[vid] = _classify_voice_role(vid, meta)
            voice_cursors.setdefault(vid, 0.0)
            current_voice = vid
        elif tag == "P":
            if val:
                pending_section_name = val

    token_re = re.compile(
        r"""
        \[([A-Za-z]):([^\]]*)\]                     | # 1,2: inline field [V:1], [P:Chorus], [K:G]
        "([^"]*)"                                   | # 3: chord symbol or annotation
        !\S+!|\+[^+]+\+                             | # decoration !mf! +trill+
        \((\d)(?::\d+)?(?::\d+)?                    | # 4: tuplet (3
        (\|\]|\|\||\|:|:\||::|\[\||\|)              | # 5: barline
        \[((?:[\^_=]*[A-Ga-g][,']*\d*(?:/\d*)?\s*)+)\](\d*(?:/+\d*)?)([<>]{1,3})?(-)? | # 6,7,8,9: bracketed chord
        ([\^_=]{0,2})([A-Ga-gzxZ])([,']*)(\d*(?:/+\d*)?)([<>]{1,3})?(-)?               # 10..15: single note/rest
        """,
        re.VERBOSE,
    )

    in_body = False
    for raw_line in (abc_text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("%"):
            # Detect structural comments like % [Chorus] or %%section Verse 1
            sec_m = re.search(
                r"(?:\[|\b)(Intro|Verse\s*\d*|Pre-?Chorus\s*\d*|Chorus\s*\d*|Bridge\s*\d*|Interlude\s*\d*|Solo\s*\d*|Outro|前奏|主歌\s*\d*|副歌\s*\d*|桥段|间奏|尾奏)(?:\]|\b)",
                line,
                re.IGNORECASE,
            )
            if sec_m:
                pending_section_name = sec_m.group(1).strip()
            continue

        # Strip trailing inline comment
        if "%" in line:
            # Avoid stripping % inside quotes
            line = re.sub(r'(?<!\\)%.*$', "", line).strip()
            if not line:
                continue

        # Header line X:, T:, M:, L:, Q:, K:, V:, P:, w: (lyrics ignored for pitch)
        hdr_m = re.match(r"^([A-Za-z]):\s*(.*)$", line)
        if hdr_m:
            htag = hdr_m.group(1)
            hval = hdr_m.group(2)
            if htag in ("w", "W"):
                continue
            if htag in ("X", "T", "M", "L", "Q", "K", "V", "P") and (not in_body or htag in ("V", "P", "K", "M", "L", "Q")):
                apply_header(htag, hval)
                if htag == "K":
                    in_body = True
                continue

        in_body = True
        measure_accs: dict[tuple[str, int], int] = {}
        broken_scale_next = 1.0
        tuplet_remaining = 0
        tuplet_factor = 1.0

        for m in token_re.finditer(line):
            if m.group(1):
                itag, ival = m.group(1), m.group(2)
                apply_header(itag, ival)
                if pending_section_name:
                    cur_b = voice_cursors.get(current_voice, 0.0)
                    raw_sections.append((cur_b, pending_section_name))
                    pending_section_name = None
                continue

            if pending_section_name:
                cur_b = voice_cursors.get(current_voice, 0.0)
                raw_sections.append((cur_b, pending_section_name))
                pending_section_name = None

            if m.group(3) is not None:
                chord_txt = m.group(3).strip()
                if chord_txt and not chord_txt.startswith(("^", "_", "<", ">", "@")):
                    cur_b = voice_cursors.get(current_voice, 0.0)
                    raw_chords.append((cur_b, chord_txt))
                continue

            if m.group(4):
                tup_n = int(m.group(4))
                if tup_n == 3:
                    tuplet_remaining, tuplet_factor = 3, 2.0 / 3.0
                elif tup_n == 2:
                    tuplet_remaining, tuplet_factor = 2, 3.0 / 2.0
                elif tup_n == 4:
                    tuplet_remaining, tuplet_factor = 4, 3.0 / 4.0
                continue

            if m.group(5):
                measure_accs.clear()
                continue

            # Bracketed simultaneous notes [CEG]2
            if m.group(6):
                inner = m.group(6)
                outer_len = _parse_fraction(m.group(7), 1.0)
                broken = m.group(8) or ""
                has_tie = bool(m.group(9))

                cur_scale = broken_scale_next
                broken_scale_next = 1.0
                if broken:
                    dots = len(broken)
                    delta = 1.0 - (0.5**dots)
                    if broken[0] == ">":
                        cur_scale *= 1.0 + delta
                        broken_scale_next = 1.0 - delta
                    else:
                        cur_scale *= 1.0 - delta
                        broken_scale_next = 1.0 + delta

                if tuplet_remaining > 0:
                    cur_scale *= tuplet_factor
                    tuplet_remaining -= 1

                cur_b = voice_cursors.setdefault(current_voice, 0.0)
                role = voice_roles.get(current_voice, "vocal")
                sub_notes = re.findall(r"([\^_=]{0,2})([A-Ga-g])([,']*)(\d*(?:/+\d*)?)", inner)
                max_dur = 0.0
                for acc_s, ch, oct_s, len_s in sub_notes:
                    midi = _abc_pitch_to_midi(acc_s, ch, oct_s, key_accs, measure_accs)
                    dur = unit_note_beats * outer_len * _parse_fraction(len_s, 1.0) * cur_scale
                    max_dur = max(max_dur, dur)
                    if role != "chord":
                        _emit_symbolic_note(
                            current_voice,
                            role,
                            midi,
                            cur_b,
                            dur,
                            has_tie,
                            voice_open_ties,
                            vocal_notes,
                            inst_notes,
                        )
                voice_cursors[current_voice] = cur_b + max_dur
                continue

            # Single note or rest
            if m.group(11):
                acc_s = m.group(10) or ""
                ch = m.group(11)
                oct_s = m.group(12) or ""
                len_s = m.group(13) or ""
                broken = m.group(14) or ""
                has_tie = bool(m.group(15))

                cur_scale = broken_scale_next
                broken_scale_next = 1.0
                if broken:
                    dots = len(broken)
                    delta = 1.0 - (0.5**dots)
                    if broken[0] == ">":
                        cur_scale *= 1.0 + delta
                        broken_scale_next = 1.0 - delta
                    else:
                        cur_scale *= 1.0 - delta
                        broken_scale_next = 1.0 + delta

                if tuplet_remaining > 0:
                    cur_scale *= tuplet_factor
                    tuplet_remaining -= 1

                cur_b = voice_cursors.setdefault(current_voice, 0.0)
                bar_len = float(beats_per_bar) * 4.0 / float(beat_unit)

                if ch == "Z":
                    mult = float(len_s) if len_s and len_s.isdigit() else 1.0
                    dur = bar_len * mult
                    voice_cursors[current_voice] = cur_b + dur
                    continue

                dur = unit_note_beats * _parse_fraction(len_s, 1.0) * cur_scale
                if ch in ("z", "x"):
                    voice_cursors[current_voice] = cur_b + dur
                    continue

                midi = _abc_pitch_to_midi(acc_s, ch, oct_s, key_accs, measure_accs)
                role = voice_roles.get(current_voice, "vocal")
                if role != "chord":
                    _emit_symbolic_note(
                        current_voice,
                        role,
                        midi,
                        cur_b,
                        dur,
                        has_tie,
                        voice_open_ties,
                        vocal_notes,
                        inst_notes,
                    )
                voice_cursors[current_voice] = cur_b + dur

    vocal_notes.sort(key=lambda n: (n.beat, n.midi))
    inst_notes.sort(key=lambda n: (n.beat, n.midi))

    max_note_beat = max(
        [0.0]
        + [n.beat + n.duration for n in vocal_notes]
        + [n.beat + n.duration for n in inst_notes]
        + [c for c in voice_cursors.values()]
    )
    bar_len = float(beats_per_bar) * 4.0 / float(beat_unit)
    total_beats = max(bar_len, math.ceil((max_note_beat - 1e-4) / bar_len) * bar_len)
    bars = build_bars(total_beats, beats_per_bar, beat_unit)

    chords = _finalize_chord_timeline(raw_chords, total_beats, bar_len)
    if not chords:
        chords = infer_chords_from_notes(vocal_notes + inst_notes, bars, key_tonic_pc, key_mode)
        if chords:
            warnings.append("原谱未包含显式和弦记号，已根据旋律与声部自动推导小节和弦。")

    sections = _finalize_sections(raw_sections, bars, vocal_notes, inst_notes)

    return LeadSheetDoc(
        title=title,
        source_kind=source_kind,
        engine_used=engine_used,
        bpm=bpm,
        beats_per_bar=beats_per_bar,
        beat_unit=beat_unit,
        key=key_str,
        key_tonic_pc=key_tonic_pc,
        key_mode=key_mode,
        total_beats=total_beats,
        bars=bars,
        sections=sections,
        vocal_notes=vocal_notes,
        inst_notes=inst_notes,
        chords=chords,
        raw_abc=abc_text.strip(),
        warnings=warnings,
    )


def _abc_pitch_to_midi(
    acc_s: str,
    ch: str,
    oct_s: str,
    key_accs: dict[str, int],
    measure_accs: dict[tuple[str, int], int],
) -> int:
    letter = ch.upper()
    octave_shift = 1 if ch.islower() else 0
    octave_shift += oct_s.count("'") - oct_s.count(",")
    base = BASE_LETTER_MIDI[letter] + octave_shift * 12

    key_slot = (letter, octave_shift)
    if acc_s:
        if acc_s == "=":
            alt = 0
        elif "^" in acc_s:
            alt = len(acc_s)
        elif "_" in acc_s:
            alt = -len(acc_s)
        else:
            alt = 0
        measure_accs[key_slot] = alt
    elif key_slot in measure_accs:
        alt = measure_accs[key_slot]
    else:
        alt = key_accs.get(letter, 0)

    return max(21, min(108, base + alt))


def _emit_symbolic_note(
    vid: str,
    role: str,
    midi: int,
    beat: float,
    dur: float,
    has_tie: bool,
    open_ties: dict[tuple[str, int], SymbolicNote],
    vocal_notes: list[SymbolicNote],
    inst_notes: list[SymbolicNote],
):
    tie_key = (vid, midi)
    if tie_key in open_ties:
        prev = open_ties.pop(tie_key)
        if abs((prev.beat + prev.duration) - beat) < 0.06:
            prev.duration += dur
            if has_tie:
                open_ties[tie_key] = prev
            return

    track = "instrumental" if role == "instrumental" else "vocal"
    note = SymbolicNote(midi=midi, beat=beat, duration=max(0.05, dur), velocity=86 if track == "vocal" else 78, track=track)
    if track == "instrumental":
        inst_notes.append(note)
    else:
        vocal_notes.append(note)
    if has_tie:
        open_ties[tie_key] = note


def _finalize_chord_timeline(raw_chords: list[tuple[float, str]], total_beats: float, bar_len: float) -> list[ChordSpan]:
    if not raw_chords:
        return []
    # Deduplicate same-beat chord markers keeping the last valid chord symbol
    by_beat: dict[int, tuple[float, ChordSpan]] = {}
    for b, sym in sorted(raw_chords, key=lambda x: x[0]):
        parsed = parse_chord_symbol(sym, beat=max(0.0, b), duration=bar_len)
        if parsed:
            slot = int(round(b * 100))
            by_beat[slot] = (max(0.0, b), parsed)

    ordered = [v[1] for _, v in sorted(by_beat.items(), key=lambda x: x[0])]
    if not ordered:
        return []

    spans: list[ChordSpan] = []
    for i, c in enumerate(ordered):
        next_b = ordered[i + 1].beat if i + 1 < len(ordered) else total_beats
        dur = max(0.25, next_b - c.beat)
        if spans and spans[-1].symbol == c.symbol and abs((spans[-1].beat + spans[-1].duration) - c.beat) < 0.05:
            spans[-1].duration += dur
        else:
            c.duration = dur
            spans.append(c)

    # Pad leading silence if first chord starts after beat 0
    if spans and spans[0].beat > 0.25:
        first = spans[0]
        lead_copy = ChordSpan(
            symbol=first.symbol,
            root_pc=first.root_pc,
            quality=first.quality,
            tones=list(first.tones),
            bass_pc=first.bass_pc,
            beat=0.0,
            duration=first.beat + first.duration,
        )
        spans[0] = lead_copy
    elif spans:
        spans[0].duration += spans[0].beat
        spans[0].beat = 0.0
    return spans


def _finalize_sections(
    raw_sections: list[tuple[float, str]],
    bars: list[BarInfo],
    vocal_notes: list[SymbolicNote],
    inst_notes: list[SymbolicNote],
) -> list[SectionSpan]:
    if not bars:
        return []
    if not raw_sections:
        return infer_default_sections(bars, vocal_notes, inst_notes)

    bar_len = bars[0].end_beat - bars[0].start_beat
    dedup: dict[int, str] = {}
    for beat, raw_name in sorted(raw_sections, key=lambda x: x[0]):
        bar_idx = max(0, min(len(bars) - 1, int(round(beat / max(0.5, bar_len)))))
        if bar_idx not in dedup:
            dedup[bar_idx] = raw_name

    starts = sorted(dedup.items(), key=lambda x: x[0])
    if starts[0][0] > 0:
        starts.insert(0, (0, "Intro"))

    sections: list[SectionSpan] = []
    for idx, (b_start, raw_name) in enumerate(starts):
        b_end = (starts[idx + 1][0] - 1) if idx + 1 < len(starts) else (len(bars) - 1)
        b_end = max(b_start, b_end)
        canon, zh = normalize_section_label(raw_name, idx + 1)
        sections.append(
            SectionSpan(
                name=canon,
                label=zh,
                start_bar=bars[b_start].bar,
                end_bar=bars[b_end].bar,
                start_beat=bars[b_start].start_beat,
                end_beat=bars[b_end].end_beat,
            )
        )
    return sections


# --- Standard MIDI File (.mid) Binary Parser ---

def _read_varlen(buf: bytes, pos: int, end: int) -> tuple[int, int]:
    val = 0
    while pos < end:
        b = buf[pos]
        pos += 1
        val = (val << 7) | (b & 0x7F)
        if not (b & 0x80):
            break
    return val, pos


def parse_raw_midi_tracks(data: bytes) -> dict[str, Any]:
    if len(data) < 14 or data[:4] != b"MThd":
        raise ValueError("不是有效的标准 MIDI 文件")
    hdr_len, fmt, n_tracks, division = struct.unpack(">IHHI", data[4:18] if False else data[4:14] + b"\x00\x00")[:4]
    # Exact unpack of 14-byte header: 4s I H H H
    _, hdr_len, fmt, n_tracks, division = struct.unpack(">4sIHHH", data[:14])
    if fmt == 2:
        raise ValueError("不支持异步多序列 Format 2 MIDI")
    if division == 0 or (division & 0x8000):
        raise ValueError("暂不支持 SMPTE 时间码 MIDI")

    pos = 8 + hdr_len
    tempos: list[tuple[int, int]] = []
    meters: list[tuple[int, int, int]] = []
    key_sigs: list[tuple[int, int, int]] = []
    markers: list[tuple[int, str]] = []
    tracks: list[dict[str, Any]] = []

    for tr_idx in range(n_tracks):
        if pos + 8 > len(data):
            break
        chunk_id = data[pos : pos + 4]
        chunk_len = struct.unpack(">I", data[pos + 4 : pos + 8])[0]
        pos += 8
        end = min(len(data), pos + chunk_len)
        if chunk_id != b"MTrk":
            pos = end
            continue

        p = pos
        tick = 0
        running = 0
        track_name = ""
        open_notes: dict[tuple[int, int], list[tuple[int, int]]] = {}
        tr_notes: list[dict[str, Any]] = []

        while p < end:
            delta, p = _read_varlen(data, p, end)
            tick += delta
            if p >= end:
                break
            status = data[p]
            if status < 0x80:
                status = running
            else:
                p += 1
                if status < 0xF0:
                    running = status

            hi = status & 0xF0
            ch = status & 0x0F
            if hi in (0x80, 0x90):
                if p + 2 > end:
                    break
                note = data[p]
                vel = data[p + 1]
                p += 2
                key = (ch, note)
                if hi == 0x90 and vel > 0:
                    if ch != 9:  # Skip GM percussion channel 10
                        open_notes.setdefault(key, []).append((tick, vel))
                else:
                    stack = open_notes.get(key)
                    if stack:
                        t0, v0 = stack.pop(0)
                        if not stack:
                            open_notes.pop(key, None)
                        if tick > t0:
                            tr_notes.append({"t0": t0, "t1": tick, "midi": note, "vel": v0, "ch": ch})
            elif hi in (0xA0, 0xB0, 0xE0):
                p += 2
            elif hi in (0xC0, 0xD0):
                p += 1
            elif status == 0xFF:
                if p >= end:
                    break
                meta_type = data[p]
                p += 1
                mlen, p = _read_varlen(data, p, end)
                mdata = data[p : p + mlen]
                p += mlen
                if meta_type == 0x51 and len(mdata) == 3:
                    us = (mdata[0] << 16) | (mdata[1] << 8) | mdata[2]
                    if us > 0:
                        tempos.append((tick, us))
                elif meta_type == 0x58 and len(mdata) >= 2:
                    meters.append((tick, int(mdata[0]), 2 ** int(mdata[1])))
                elif meta_type == 0x59 and len(mdata) >= 2:
                    sf = struct.unpack(">b", mdata[:1])[0]
                    mi = int(mdata[1])
                    key_sigs.append((tick, sf, mi))
                elif meta_type == 0x03:
                    track_name = mdata.decode("utf-8", errors="ignore").strip()
                elif meta_type in (0x06, 0x01):
                    txt = mdata.decode("utf-8", errors="ignore").strip()
                    if txt:
                        markers.append((tick, txt))
            elif status in (0xF0, 0xF7):
                slen, p = _read_varlen(data, p, end)
                p += slen
            else:
                break

        tracks.append({"index": tr_idx, "name": track_name, "notes": tr_notes})
        pos = end

    return {
        "division": division,
        "tempos": sorted(tempos, key=lambda x: x[0]),
        "meters": sorted(meters, key=lambda x: x[0]),
        "key_sigs": sorted(key_sigs, key=lambda x: x[0]),
        "markers": sorted(markers, key=lambda x: x[0]),
        "tracks": tracks,
    }


def parse_midi_bytes_to_doc(
    data: bytes,
    title_hint: str = "",
    source_kind: str = "midi",
    engine_used: str = "MIDI 曲谱解析",
) -> LeadSheetDoc:
    parsed = parse_raw_midi_tracks(data)
    div = float(parsed["division"])
    bpm = 120.0
    if parsed["tempos"]:
        bpm = round(max(24.0, min(300.0, 60_000_000.0 / parsed["tempos"][0][1])), 1)

    beats_per_bar, beat_unit = 4, 4
    if parsed["meters"]:
        beats_per_bar = max(1, parsed["meters"][0][1])
        beat_unit = max(1, parsed["meters"][0][2])

    non_empty = [t for t in parsed["tracks"] if t["notes"]]
    if not non_empty:
        raise ValueError("MIDI 文件中没有可识别的音符")

    # Classify tracks either by explicit names (SheetSage2 / DAW) or melodic salience
    vocal_notes: list[SymbolicNote] = []
    inst_notes: list[SymbolicNote] = []
    chord_track_notes: list[SymbolicNote] = []

    named_hits = any(
        any(k in t["name"].lower() for k in ("vocal", "melody", "lead", "ins", "chord"))
        for t in non_empty
    )

    def quant_note(raw: dict[str, Any], track_label: str) -> SymbolicNote:
        b0 = round((raw["t0"] / div) * 16.0) / 16.0
        dur = max(0.125, round(((raw["t1"] - raw["t0"]) / div) * 16.0) / 16.0)
        return SymbolicNote(
            midi=int(raw["midi"]),
            beat=b0,
            duration=dur,
            velocity=int(raw.get("vel", 84)),
            track=track_label,
        )

    if named_hits:
        for tr in non_empty:
            role = _classify_voice_role(str(tr["index"]), tr["name"])
            if role == "chord":
                for n in tr["notes"]:
                    chord_track_notes.append(quant_note(n, "instrumental"))
            elif role == "instrumental":
                for n in tr["notes"]:
                    inst_notes.append(quant_note(n, "instrumental"))
            else:
                for n in tr["notes"]:
                    vocal_notes.append(quant_note(n, "vocal"))
    elif len(non_empty) == 1:
        # Single-track MIDI: extract skyline lead melody into vocal_notes, lower notes into chord/inst pool
        notes_q = sorted([quant_note(n, "vocal") for n in non_empty[0]["notes"]], key=lambda x: (x.beat, -x.midi))
        idx = 0
        while idx < len(notes_q):
            j = idx + 1
            while j < len(notes_q) and abs(notes_q[j].beat - notes_q[idx].beat) < 0.05:
                j += 1
            top = notes_q[idx]
            if top.midi >= 52:
                vocal_notes.append(top)
                for sub in notes_q[idx + 1 : j]:
                    chord_track_notes.append(SymbolicNote(sub.midi, sub.beat, sub.duration, sub.velocity, "instrumental"))
            else:
                for sub in notes_q[idx:j]:
                    chord_track_notes.append(SymbolicNote(sub.midi, sub.beat, sub.duration, sub.velocity, "instrumental"))
            idx = j
    else:
        # Score each track for melodic salience
        scored = []
        for tr in non_empty:
            ns = [quant_note(n, "vocal") for n in tr["notes"]]
            mean_p = sum(n.midi * n.duration for n in ns) / max(0.1, sum(n.duration for n in ns))
            buckets = len({round(n.beat * 8) for n in ns})
            poly_ratio = len(ns) / max(1, buckets)
            reg_score = -20.0 if mean_p < 50 else (18.0 - abs(mean_p - 68.0) * 0.35)
            mono_score = (2.4 - min(2.4, poly_ratio)) * 7.0
            scored.append((reg_score + mono_score + min(12.0, buckets * 0.05), tr, ns))
        scored.sort(key=lambda x: x[0], reverse=True)
        vocal_notes.extend(scored[0][2])
        for _, _, ns in scored[1:]:
            for n in ns:
                n.track = "instrumental"
                if n.midi >= 58:
                    inst_notes.append(n)
                chord_track_notes.append(n)

    if not vocal_notes and inst_notes:
        vocal_notes = [SymbolicNote(n.midi, n.beat, n.duration, n.velocity, "vocal") for n in inst_notes]
        inst_notes = []

    all_pitched = vocal_notes + inst_notes + chord_track_notes
    if parsed["key_sigs"]:
        sf, mi = parsed["key_sigs"][0][1], parsed["key_sigs"][0][2]
        key_str, key_tonic_pc, key_mode = _midi_keysig_to_key(sf, mi)
    else:
        key_str, key_tonic_pc, key_mode = estimate_key_from_notes(all_pitched)

    max_beat = max([4.0] + [n.beat + n.duration for n in all_pitched])
    bar_len = float(beats_per_bar) * 4.0 / float(beat_unit)
    total_beats = max(bar_len, math.ceil((max_beat - 1e-4) / bar_len) * bar_len)
    bars = build_bars(total_beats, beats_per_bar, beat_unit)

    harmony_pool = chord_track_notes if chord_track_notes else all_pitched
    chords = infer_chords_from_notes(harmony_pool, bars, key_tonic_pc, key_mode)

    raw_secs: list[tuple[float, str]] = []
    for tick, txt in parsed["markers"]:
        if any(k in txt.lower() for k in ("intro", "verse", "chorus", "bridge", "outro", "solo", "interlude")):
            raw_secs.append((tick / div, txt))
    sections = _finalize_sections(raw_secs, bars, vocal_notes, inst_notes)

    doc = LeadSheetDoc(
        title=title_hint.strip() or "导入 MIDI 曲谱",
        source_kind=source_kind,
        engine_used=engine_used,
        bpm=bpm,
        beats_per_bar=beats_per_bar,
        beat_unit=beat_unit,
        key=key_str,
        key_tonic_pc=key_tonic_pc,
        key_mode=key_mode,
        total_beats=total_beats,
        bars=bars,
        sections=sections,
        vocal_notes=sorted(vocal_notes, key=lambda n: (n.beat, n.midi)),
        inst_notes=sorted(inst_notes, key=lambda n: (n.beat, n.midi)),
        chords=chords,
        raw_abc="",
        warnings=["已从 MIDI 音轨提取主旋律并推导小节和弦。"],
    )
    doc.raw_abc = synthesize_abc_from_doc(doc)
    return doc


def _midi_keysig_to_key(sf: int, is_minor: int) -> tuple[str, int, str]:
    # Circle of fifths: sf in -7..+7
    tonic_pc = ((sf * 7) + (9 if is_minor else 0)) % 12
    mode = "minor" if is_minor else "major"
    prefer_flat = sf < 0 or tonic_pc in FLAT_PREF_TONICS
    root = pc_name(tonic_pc, prefer_flat=prefer_flat)
    return (f"{root}m" if mode == "minor" else root), tonic_pc, mode


def synthesize_abc_from_doc(doc: LeadSheetDoc, melody_only: bool = False) -> str:
    """Render a clean, YuE2/SheetSage2-compatible ABC lead sheet from a LeadSheetDoc."""
    lines = [
        "X:1",
        f"T:{doc.title}",
        f"M:{doc.beats_per_bar}/{doc.beat_unit}",
        "L:1/16",
        f"Q:1/4={int(round(doc.bpm))}",
        f"K:{doc.key}",
    ]
    has_inst = bool(doc.inst_notes)
    lines.append('V:1 name="Vocal"')
    if has_inst:
        lines.append('V:2 name="Instrumental"')

    prefer_flat = doc.key_tonic_pc in FLAT_PREF_TONICS
    sec_by_bar = {s.start_bar: s.name for s in doc.sections}
    chords_by_bar: dict[int, list[ChordSpan]] = {}
    for c in doc.chords:
        b_idx = max(1, min(len(doc.bars), int(c.beat // max(0.5, doc.bar_beats)) + 1))
        chords_by_bar.setdefault(b_idx, []).append(c)

    def render_voice_bars(notes: list[SymbolicNote], include_chords: bool) -> list[str]:
        bar_strs: list[str] = []
        # Keep only monophonic top line per 1/16 grid for clean ABC melody voice
        grid_notes: dict[int, SymbolicNote] = {}
        for n in sorted(notes, key=lambda x: (x.beat, x.midi)):
            slot = int(round(n.beat * 4))
            if slot not in grid_notes or n.midi >= grid_notes[slot].midi:
                grid_notes[slot] = n

        for bar in doc.bars:
            s_slot = int(round(bar.start_beat * 4))
            e_slot = int(round(bar.end_beat * 4))
            tokens: list[str] = []
            if include_chords and bar.bar in sec_by_bar:
                tokens.append(f"[P:{sec_by_bar[bar.bar]}]")

            bar_chords = (
                {int(round(c.beat * 4)): c.symbol for c in chords_by_bar.get(bar.bar, [])}
                if (include_chords and not melody_only)
                else {}
            )

            cur = s_slot
            while cur < e_slot:
                if cur in bar_chords:
                    tokens.append(f'"{bar_chords.pop(cur)}"')
                if cur in grid_notes:
                    n = grid_notes[cur]
                    dur_slots = max(1, min(e_slot - cur, int(round(n.duration * 4))))
                    # Truncate if another note starts before dur_slots ends
                    for probe in range(cur + 1, cur + dur_slots):
                        if probe in grid_notes:
                            dur_slots = probe - cur
                            break
                    tokens.append(_midi_to_abc_token(n.midi, dur_slots, prefer_flat))
                    cur += dur_slots
                else:
                    # Group contiguous rest slots up to next note or chord change
                    rest_end = cur + 1
                    while rest_end < e_slot and rest_end not in grid_notes and rest_end not in bar_chords:
                        rest_end += 1
                    r_len = rest_end - cur
                    tokens.append(f"z{r_len if r_len > 1 else ''}")
                    cur = rest_end
            bar_strs.append(" ".join(tokens))
        return bar_strs

    v1_bars = render_voice_bars(doc.vocal_notes, include_chords=True)
    v2_bars = render_voice_bars(doc.inst_notes, include_chords=False) if has_inst else []

    for i in range(0, len(v1_bars), 4):
        chunk1 = " | ".join(v1_bars[i : i + 4]) + " |"
        lines.append(f"[V:1] {chunk1}")
        if has_inst:
            chunk2 = " | ".join(v2_bars[i : i + 4]) + " |"
            lines.append(f"[V:2] {chunk2}")

    return "\n".join(lines)


def _midi_to_abc_token(midi: int, dur_sixteenths: int, prefer_flat: bool = False) -> str:
    pc = midi % 12
    octave = (midi // 12) - 1
    sharp_map = ["C", "^C", "D", "^D", "E", "F", "^F", "G", "^G", "A", "^A", "B"]
    flat_map = ["C", "_D", "D", "_E", "E", "F", "_G", "G", "_A", "A", "_B", "B"]
    raw = flat_map[pc] if prefer_flat else sharp_map[pc]
    acc = raw[:-1]
    letter = raw[-1]
    if octave >= 5:
        letter = letter.lower()
        marks = "'" * (octave - 5)
    else:
        marks = "," * max(0, 4 - octave)
    dur_str = str(dur_sixteenths) if dur_sixteenths > 1 else ""
    return f"{acc}{letter}{marks}{dur_str}"


def merge_sheetsage2_result(result: dict[str, Any], output_dir: Path, title_hint: str = "") -> LeadSheetDoc:
    """Normalize m-a-p/SheetSage2 transcribe() output dict + disk files into LeadSheetDoc."""
    abc_text = result.get("abc") or ""
    abc_file = output_dir / "score.abc"
    if not abc_text and abc_file.exists():
        abc_text = abc_file.read_text(encoding="utf-8", errors="ignore")

    if abc_text:
        doc = parse_abc_to_doc(
            abc_text,
            title_hint=title_hint,
            source_kind="sheetsage2",
            engine_used="SheetSage2 官方模型",
        )
    elif result.get("midi") or (output_dir / "transcription.mid").exists():
        midi_bytes = result.get("midi") or (output_dir / "transcription.mid").read_bytes()
        doc = parse_midi_bytes_to_doc(
            midi_bytes,
            title_hint=title_hint,
            source_kind="sheetsage2",
            engine_used="SheetSage2 官方模型",
        )
    else:
        raise RuntimeError("SheetSage2 未返回可解析的 ABC 或 MIDI 数据")

    # Enrich separated vocal & instrumental MIDI tracks if present in result["midis"] or output_dir
    midis_dict = result.get("midis") or {}
    vocal_mid = midis_dict.get("melody_vocal") or midis_dict.get("melody_vocal.mid")
    if not vocal_mid and (output_dir / "melody_vocal.mid").exists():
        vocal_mid = (output_dir / "melody_vocal.mid").read_bytes()

    inst_mid = midis_dict.get("melody_instrumental") or midis_dict.get("melody_instrumental.mid")
    if not inst_mid and (output_dir / "melody_instrumental.mid").exists():
        inst_mid = (output_dir / "melody_instrumental.mid").read_bytes()

    if isinstance(vocal_mid, (bytes, bytearray)) and not doc.vocal_notes:
        try:
            v_doc = parse_midi_bytes_to_doc(bytes(vocal_mid), title_hint=title_hint)
            doc.vocal_notes = v_doc.vocal_notes
        except Exception:
            pass

    if isinstance(inst_mid, (bytes, bytearray)) and not doc.inst_notes:
        try:
            i_doc = parse_midi_bytes_to_doc(bytes(inst_mid), title_hint=title_hint)
            doc.inst_notes = [
                SymbolicNote(n.midi, n.beat, n.duration, n.velocity, "instrumental")
                for n in (i_doc.vocal_notes + i_doc.inst_notes)
            ]
        except Exception:
            pass

    # Enrich structural sections from events.json or labs if available
    events = result.get("events")
    if not events and (output_dir / "events.json").exists():
        try:
            events = json.loads((output_dir / "events.json").read_text(encoding="utf-8"))
        except Exception:
            events = None

    sec_markers = _extract_sections_from_sheetsage_events(events, result.get("labs"), doc.bpm)
    if sec_markers:
        doc.sections = _finalize_sections(sec_markers, doc.bars, doc.vocal_notes, doc.inst_notes)

    return doc


def _extract_sections_from_sheetsage_events(events: Any, labs: Any, bpm: float) -> list[tuple[float, str]]:
    markers: list[tuple[float, str]] = []
    beat_per_sec = max(20.0, bpm) / 60.0

    if isinstance(events, list):
        for ev in events:
            if not isinstance(ev, dict):
                continue
            kind = str(ev.get("type") or ev.get("kind") or "").lower()
            val = str(ev.get("value") or ev.get("label") or ev.get("section") or "").strip()
            if ("section" in kind or "struct" in kind or "segment" in kind) and val:
                if "beat" in ev and isinstance(ev["beat"], (int, float)):
                    markers.append((float(ev["beat"]), val))
                elif "time" in ev and isinstance(ev["time"], (int, float)):
                    markers.append((float(ev["time"]) * beat_per_sec, val))

    if not markers and isinstance(labs, dict):
        seg_lab = labs.get("segments") or labs.get("structure") or labs.get("sections") or ""
        if isinstance(seg_lab, str):
            for line in seg_lab.splitlines():
                parts = line.strip().split()
                if len(parts) >= 3:
                    try:
                        t0 = float(parts[0])
                        lbl = " ".join(parts[2:])
                        markers.append((t0 * beat_per_sec, lbl))
                    except ValueError:
                        pass
    return markers
