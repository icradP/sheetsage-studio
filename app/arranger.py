from __future__ import annotations

import math
from typing import Any

from .models import ArrangedNote, ArrangedScore, BarInfo, ChordSpan, LeadSheetDoc, SectionSpan, SymbolicNote
from .theory import FLAT_PREF_TONICS, WHITE_PCS, best_white_key_transpose, parse_chord_symbol, pc_name, transpose_chord, transpose_key

STYLE_PRESETS: dict[str, dict[str, str]] = {
    "pop_ballad": {
        "label": "流行抒情钢琴",
        "desc": "右手歌唱旋律（句尾长音叠六度/八度润色），左手跨八度 1-5-8-10 柔和分解琶音。",
        "yue2_prompt": "Solo acoustic grand piano ballad, expressive lyrical performance, flowing arpeggios, warm intimate room reverb",
    },
    "rhythmic_pop": {
        "label": "律动流行弹唱",
        "desc": "右手主旋律，左手低音八度下沉结合中音区平滑转位柱式和弦切分推进。",
        "yue2_prompt": "Upbeat pop piano cover, rhythmic left-hand bass octaves and syncopated chord voicings, bright studio grand piano",
    },
    "cinematic_ost": {
        "label": "影视叙事钢琴",
        "desc": "深沉持续低音踏板加内声部流动音型，高音区突出清亮叙事旋律。",
        "yue2_prompt": "Cinematic anime OST solo piano arrangement, emotional storytelling, delicate inner ostinato ripples, concert hall acoustics",
    },
    "jazz_lounge": {
        "label": "爵士小酒馆",
        "desc": "基础三和弦自动扩展色彩七音（Maj7 / m7 / Dom7），配左手行进低音与三七音导音切分。",
        "yue2_prompt": "Intimate jazz lounge solo piano, rich seventh and ninth chord reharmonization, walking bass and gentle swing phrasing",
    },
    "music_box": {
        "label": "八音盒水晶风",
        "desc": "整体移至清透中高音区，左手轻巧断奏分解三和弦，剔除浑浊低音。",
        "yue2_prompt": "Delicate crystal music box and celesta arrangement, sparkling high register broken chords, nostalgic lullaby mood",
    },
    "star_tile": {
        "label": "星砖双轨优化",
        "desc": "自动对齐 C4–C5 自然白键音域、过滤极密碎音并生成不抢拍的物理友好副轨，适配 4×4 跑砖地图。",
        "yue2_prompt": "Clean two-voice diatonic piano duet in C major middle register, clear melodic attacks and balanced accompaniment",
    },
}


def list_styles() -> list[dict[str, str]]:
    return [{"id": k, **v} for k, v in STYLE_PRESETS.items()]


def _snap_to_white_midi(midi: int) -> int:
    pc = midi % 12
    if pc in WHITE_PCS:
        return midi
    # Snap black key to nearest natural tone (preferring step down for #1/#4/#6, step up for b3/b7)
    snap_offset = {1: -1, 3: 1, 6: -1, 8: -1, 10: 1}
    return midi + snap_offset.get(pc, -1)


def _fold_into_range(midi: int, low: int, high: int) -> int:
    m = int(midi)
    while m < low:
        m += 12
    while m > high:
        m -= 12
    return m


def _select_melody_notes(
    doc: LeadSheetDoc,
    melody_source: str,
    from_beat: float,
    to_beat: float,
) -> tuple[list[SymbolicNote], list[str]]:
    warnings: list[str] = []
    v_slice = [
        SymbolicNote(
            midi=n.midi,
            beat=max(0.0, n.beat - from_beat),
            duration=min(n.duration, to_beat - max(from_beat, n.beat)),
            velocity=n.velocity,
            track="vocal",
        )
        for n in doc.vocal_notes
        if n.beat < to_beat - 1e-4 and n.beat + n.duration > from_beat + 1e-4
    ]
    i_slice = [
        SymbolicNote(
            midi=n.midi,
            beat=max(0.0, n.beat - from_beat),
            duration=min(n.duration, to_beat - max(from_beat, n.beat)),
            velocity=n.velocity,
            track="instrumental",
        )
        for n in doc.inst_notes
        if n.beat < to_beat - 1e-4 and n.beat + n.duration > from_beat + 1e-4
    ]

    if melody_source == "vocal":
        if v_slice:
            return v_slice, warnings
        warnings.append("所选片段无人声轨音符，已回退使用器乐旋律轨。")
        return i_slice, warnings

    if melody_source == "instrumental":
        if i_slice:
            return i_slice, warnings
        warnings.append("所选片段无独立器乐旋律轨，已回退使用主旋律轨。")
        return v_slice, warnings

    # "auto": Use vocal melody per bar where available; fill resting bars (Intro/Interlude/Outro) with instrumental melody
    if not i_slice:
        return v_slice, warnings
    if not v_slice:
        return i_slice, warnings

    bar_len = doc.bar_beats
    span_beats = to_beat - from_beat
    n_bars = max(1, int(math.ceil((span_beats - 1e-4) / bar_len)))
    merged: list[SymbolicNote] = []
    filled_bars = 0
    for b_idx in range(n_bars):
        b0 = b_idx * bar_len
        b1 = min(span_beats, (b_idx + 1) * bar_len)
        v_bar = [n for n in v_slice if b0 - 1e-4 <= n.beat < b1 - 1e-4]
        if v_bar:
            merged.extend(v_bar)
        else:
            i_bar = [n for n in i_slice if b0 - 1e-4 <= n.beat < b1 - 1e-4]
            if i_bar:
                merged.extend(i_bar)
                filled_bars += 1
    if filled_bars > 0:
        warnings.append(f"已自动将 {filled_bars} 个无唱词小节（前奏/间奏/尾奏）补入器乐旋律。")
    return sorted(merged, key=lambda n: (n.beat, n.midi)), warnings


def _place_pitch_near(pc: int, target_midi: int, low: int, high: int) -> int:
    base = (target_midi // 12) * 12 + (pc % 12)
    candidates = [base - 12, base, base + 12]
    valid = [c for c in candidates if low <= c <= high]
    if valid:
        return min(valid, key=lambda c: abs(c - target_midi))
    return _fold_into_range(base, low, high)


def _close_voicing(tones: list[int], center_midi: int, ceiling_midi: int, low_midi: int = 45) -> list[int]:
    hi = max(low_midi + 6, min(62, ceiling_midi))
    picked = sorted({_place_pitch_near(t, center_midi, low_midi, hi) for t in tones[:3]})
    return picked


def _reharmonize_jazz_chord(chord: ChordSpan, key_tonic_pc: int) -> ChordSpan:
    """Upgrade plain triads into tasteful 7th colors for Jazz Lounge preset."""
    if chord.quality not in ("maj", "m"):
        return chord
    rel = (chord.root_pc - key_tonic_pc) % 12
    prefer_flat = key_tonic_pc in FLAT_PREF_TONICS or chord.root_pc in FLAT_PREF_TONICS
    if chord.quality == "maj":
        # Dominant V (rel == 7) gets dominant 7; I and IV get maj7
        new_q = "7" if rel == 7 else "maj7"
        iv = [0, 4, 7, 10] if new_q == "7" else [0, 4, 7, 11]
    else:
        new_q = "m7"
        iv = [0, 3, 7, 10]
    tones = [(chord.root_pc + x) % 12 for x in iv]
    sym = pc_name(chord.root_pc, prefer_flat) + new_q
    if chord.bass_pc != chord.root_pc:
        sym += f"/{pc_name(chord.bass_pc, prefer_flat)}"
    return ChordSpan(
        symbol=sym,
        root_pc=chord.root_pc,
        quality=new_q,
        tones=tones,
        bass_pc=chord.bass_pc,
        beat=chord.beat,
        duration=chord.duration,
    )


def arrange_lead_sheet(
    doc: LeadSheetDoc,
    style: str = "pop_ballad",
    melody_source: str = "auto",
    start_bar: int = 1,
    end_bar: int | None = None,
    transpose: int | str = 0,
    bpm_override: float | None = None,
) -> ArrangedScore:
    if style not in STYLE_PRESETS:
        style = "pop_ballad"
    preset = STYLE_PRESETS[style]

    total_bars_doc = max(1, len(doc.bars))
    s_bar = max(1, min(total_bars_doc, int(start_bar or 1)))
    e_bar = max(s_bar, min(total_bars_doc, int(end_bar or total_bars_doc)))

    from_beat = doc.bars[s_bar - 1].start_beat
    to_beat = doc.bars[e_bar - 1].end_beat
    slice_beats = max(doc.bar_beats, to_beat - from_beat)
    bpm = float(bpm_override) if (bpm_override and 24.0 <= float(bpm_override) <= 300.0) else doc.bpm

    mel_raw, warnings = _select_melody_notes(doc, melody_source, from_beat, to_beat)

    # Slice chords onto [0, slice_beats]
    chords_raw: list[ChordSpan] = []
    for c in doc.chords:
        c_end = c.beat + c.duration
        if c_end <= from_beat + 1e-4 or c.beat >= to_beat - 1e-4:
            continue
        b0 = max(0.0, c.beat - from_beat)
        b1 = min(slice_beats, c_end - from_beat)
        if b1 - b0 > 0.05:
            chords_raw.append(
                ChordSpan(
                    symbol=c.symbol,
                    root_pc=c.root_pc,
                    quality=c.quality,
                    tones=list(c.tones),
                    bass_pc=c.bass_pc,
                    beat=b0,
                    duration=b1 - b0,
                )
            )

    # Compute semitone shift
    if transpose == "auto_white" or (style == "star_tile" and transpose in (0, "0", "auto", "auto_white")):
        semi_shift = best_white_key_transpose(mel_raw, chords_raw)
        if semi_shift != 0 and style == "star_tile" and transpose in (0, "0"):
            warnings.append(f"星砖模式已自动移调 {semi_shift:+d} 半音以对齐自然白键。")
    else:
        try:
            semi_shift = max(-12, min(12, int(transpose)))
        except (TypeError, ValueError):
            semi_shift = 0

    new_key_str, new_tonic_pc, _ = transpose_key(doc.key, semi_shift)
    prefer_flat = new_tonic_pc in FLAT_PREF_TONICS

    chords: list[ChordSpan] = [transpose_chord(c, semi_shift, prefer_flat=prefer_flat) for c in chords_raw]
    if not chords:
        fallback_c = parse_chord_symbol(new_key_str, 0.0, slice_beats)
        if fallback_c:
            chords = [fallback_c]

    if style == "jazz_lounge":
        chords = [_reharmonize_jazz_chord(c, new_tonic_pc) for c in chords]

    # Slice bars and sections relative to start_bar
    bars: list[BarInfo] = []
    for idx, orig_b in enumerate(doc.bars[s_bar - 1 : e_bar]):
        bars.append(
            BarInfo(
                bar=idx + 1,
                start_beat=orig_b.start_beat - from_beat,
                end_beat=orig_b.end_beat - from_beat,
            )
        )

    sections: list[SectionSpan] = []
    for sec in doc.sections:
        if sec.end_bar < s_bar or sec.start_bar > e_bar:
            continue
        sb = max(s_bar, sec.start_bar) - s_bar + 1
        eb = min(e_bar, sec.end_bar) - s_bar + 1
        sections.append(
            SectionSpan(
                name=sec.name,
                label=sec.label,
                start_bar=sb,
                end_bar=eb,
                start_beat=bars[sb - 1].start_beat,
                end_beat=bars[eb - 1].end_beat,
            )
        )

    # Register calibration for Right Hand melody so RH and LH sit in clear registers
    transposed_mel = [
        SymbolicNote(
            midi=max(24, min(104, n.midi + semi_shift)),
            beat=n.beat,
            duration=n.duration,
            velocity=n.velocity,
            track=n.track,
        )
        for n in mel_raw
    ]

    octave_lift = 0
    if transposed_mel:
        avg_midi = sum(n.midi * n.duration for n in transposed_mel) / max(0.1, sum(n.duration for n in transposed_mel))
        if style == "music_box":
            while avg_midi + octave_lift < 74:
                octave_lift += 12
            while avg_midi + octave_lift > 86:
                octave_lift -= 12
        elif style == "cinematic_ost":
            if avg_midi < 63:
                octave_lift = 12
        elif style != "star_tile":
            if avg_midi < 59:
                octave_lift = 12
            elif avg_midi > 81:
                octave_lift = -12

    rh_notes = _build_right_hand(transposed_mel, chords, octave_lift, style, sections)
    lh_notes = _build_left_hand(chords, rh_notes, bars, style, slice_beats)

    all_notes = sorted(rh_notes + lh_notes, key=lambda n: (n.beat, n.hand, n.midi))

    return ArrangedScore(
        title=doc.title,
        style=style,
        style_label=preset["label"],
        melody_source=melody_source,
        bpm=bpm,
        beats_per_bar=doc.beats_per_bar,
        beat_unit=doc.beat_unit,
        key=new_key_str,
        transpose_semitones=semi_shift,
        start_bar=s_bar,
        end_bar=e_bar,
        total_beats=slice_beats,
        bars=bars,
        sections=sections,
        notes=all_notes,
        chords=chords,
        warnings=warnings,
    )


def _chord_at_beat(chords: list[ChordSpan], beat: float) -> ChordSpan | None:
    for c in chords:
        if c.beat - 1e-4 <= beat < c.beat + c.duration - 1e-4:
            return c
    return chords[-1] if chords else None


def _is_chorus_beat(sections: list[SectionSpan], beat: float) -> bool:
    for s in sections:
        if s.start_beat - 1e-4 <= beat < s.end_beat - 1e-4:
            return "chorus" in s.name.lower() or "副歌" in s.label
    return False


def _build_right_hand(
    mel_notes: list[SymbolicNote],
    chords: list[ChordSpan],
    octave_lift: int,
    style: str,
    sections: list[SectionSpan],
) -> list[ArrangedNote]:
    out: list[ArrangedNote] = []
    if not mel_notes:
        return out

    if style == "star_tile":
        # Deduplicate ultra-dense < 0.25 beat grace notes & fold strictly into C4..C5 (60..72) natural white keys
        by_slot: dict[int, SymbolicNote] = {}
        for n in mel_notes:
            slot = int(round(n.beat * 4.0))  # 1/16 beat grid
            if slot not in by_slot or n.midi >= by_slot[slot].midi:
                by_slot[slot] = n
        slots = sorted(by_slot.keys())
        for idx, slot in enumerate(slots):
            n = by_slot[slot]
            beat = slot * 0.25
            max_span = ((slots[idx + 1] - slot) * 0.25) if idx + 1 < len(slots) else n.duration
            dur = max(0.25, min(max_span, round(n.duration * 4.0) * 0.25))
            white_m = _snap_to_white_midi(n.midi)
            folded_m = _fold_into_range(white_m, 60, 72)
            out.append(ArrangedNote(midi=folded_m, beat=beat, duration=dur, velocity=88, hand=0, role="lead"))
        return out

    # Normal piano right-hand styles: monophonic top-line cleanup + expressive harmonic double-stops
    sorted_mel = sorted(mel_notes, key=lambda x: (x.beat, -x.midi))
    idx = 0
    while idx < len(sorted_mel):
        j = idx + 1
        while j < len(sorted_mel) and abs(sorted_mel[j].beat - sorted_mel[idx].beat) < 0.04:
            j += 1
        lead = sorted_mel[idx]
        next_beat = sorted_mel[j].beat if j < len(sorted_mel) else (lead.beat + lead.duration)
        dur = max(0.125, min(lead.duration, max(0.125, next_beat - lead.beat)))
        midi = max(48, min(98, lead.midi + octave_lift))
        vel = 82 if style == "music_box" else min(98, max(72, lead.velocity + (4 if _is_chorus_beat(sections, lead.beat) else 0)))
        out.append(ArrangedNote(midi=midi, beat=lead.beat, duration=dur, velocity=vel, hand=0, role="lead"))

        # Add tasteful right-hand sixth/third/octave harmony on sustained strong beats
        chord = _chord_at_beat(chords, lead.beat)
        on_strong = abs((lead.beat % 2.0)) < 0.08
        in_chorus = _is_chorus_beat(sections, lead.beat)

        if chord and dur >= 1.45 and on_strong and style in ("pop_ballad", "cinematic_ost", "rhythmic_pop", "jazz_lounge"):
            if style == "cinematic_ost" and midi <= 81 and in_chorus:
                out.append(ArrangedNote(midi=midi + 12, beat=lead.beat, duration=dur, velocity=vel - 14, hand=0, role="harmony"))
            else:
                # Find closest chord tone 3..9 semitones below lead melody (classic 3rd or 6th voicing)
                harm_cands = []
                for t in chord.tones:
                    cand = _place_pitch_near(t, midi - 5, 55, midi - 3)
                    if 3 <= (midi - cand) <= 9:
                        harm_cands.append(cand)
                if harm_cands:
                    harm_midi = max(harm_cands)
                    out.append(ArrangedNote(midi=harm_midi, beat=lead.beat, duration=dur, velocity=vel - 16, hand=0, role="harmony"))
        idx = j

    return out


def _melody_ceiling_at(rh_notes: list[ArrangedNote], beat: float, dur: float, default_ceil: int = 60) -> int:
    sounding = [
        n.midi
        for n in rh_notes
        if n.beat < beat + dur - 0.02 and n.beat + n.duration > beat + 0.02
    ]
    if not sounding:
        return default_ceil
    return min(default_ceil, min(sounding) - 3)


def _build_left_hand(
    chords: list[ChordSpan],
    rh_notes: list[ArrangedNote],
    bars: list[BarInfo],
    style: str,
    total_beats: float,
) -> list[ArrangedNote]:
    lh: list[ArrangedNote] = []
    if not chords:
        return lh

    if style == "star_tile":
        return _build_star_tile_backing(chords, rh_notes, bars)

    if style == "music_box":
        for c in chords:
            step = 0.5
            n_steps = max(1, int(round(c.duration / step)))
            root_m = _place_pitch_near(c.bass_pc, 62, 57, 67)
            third_pc = c.tones[1] if len(c.tones) > 1 else (c.root_pc + 4) % 12
            fifth_pc = c.tones[2] if len(c.tones) > 2 else (c.root_pc + 7) % 12
            third_m = _place_pitch_near(third_pc, root_m + 4, root_m + 2, 73)
            fifth_m = _place_pitch_near(fifth_pc, root_m + 7, third_m + 1, 76)
            top_m = root_m + 12 if root_m + 12 <= 77 else fifth_m
            pat = [root_m, third_m, fifth_m, top_m, fifth_m, third_m]
            for k in range(n_steps):
                b = c.beat + k * step
                if b >= total_beats - 1e-4:
                    break
                ceil = _melody_ceiling_at(rh_notes, b, step, default_ceil=76)
                pitch = pat[k % len(pat)]
                while pitch > ceil and pitch - 12 >= 55:
                    pitch -= 12
                lh.append(ArrangedNote(midi=pitch, beat=b, duration=min(0.38, c.beat + c.duration - b), velocity=64 if k % 2 else 70, hand=1, role="arpeggio"))
        return lh

    if style == "pop_ballad":
        for c in chords:
            step = 0.5
            n_steps = max(1, int(round(c.duration / step)))
            bass_m = _place_pitch_near(c.bass_pc, 43, 36, 48)
            fifth_pc = c.tones[2] if len(c.tones) > 2 else (c.root_pc + 7) % 12
            third_pc = c.tones[1] if len(c.tones) > 1 else (c.root_pc + 4) % 12
            fifth_m = _place_pitch_near(fifth_pc, bass_m + 7, bass_m + 4, bass_m + 10)
            oct_m = bass_m + 12
            tenth_m = _place_pitch_near(third_pc, bass_m + 15, oct_m + 2, bass_m + 18)
            pattern = [bass_m, fifth_m, oct_m, tenth_m, fifth_m, oct_m, tenth_m, fifth_m]
            for k in range(n_steps):
                b = c.beat + k * step
                if b >= total_beats - 1e-4:
                    break
                rem = min(c.beat + c.duration - b, total_beats - b)
                pitch = pattern[k % len(pattern)]
                ceil = _melody_ceiling_at(rh_notes, b, step, default_ceil=61)
                if pitch > ceil and pitch - 12 >= 36:
                    pitch -= 12
                # Hold bass root across the half-bar/bar for warm pedal resonance
                dur = min(rem, 2.0 if k == 0 else 0.55)
                vel = 74 if k == 0 else (58 + (4 if k % 2 == 0 else 0))
                lh.append(ArrangedNote(midi=pitch, beat=b, duration=dur, velocity=vel, hand=1, role="bass" if k == 0 else "arpeggio"))
        return lh

    if style == "cinematic_ost":
        for c in chords:
            bass_m = _place_pitch_near(c.bass_pc, 40, 33, 46)
            dur_total = min(c.duration, total_beats - c.beat)
            if dur_total <= 0.05:
                continue
            # Deep sustained bass pedal + octave anchor
            lh.append(ArrangedNote(midi=bass_m, beat=c.beat, duration=dur_total, velocity=74, hand=1, role="bass"))
            fifth_pc = c.tones[2] if len(c.tones) > 2 else (c.root_pc + 7) % 12
            third_pc = c.tones[1] if len(c.tones) > 1 else (c.root_pc + 4) % 12
            ninth_pc = (c.root_pc + 2) % 12
            p1 = _place_pitch_near(fifth_pc, 50, 46, 55)
            p2 = _place_pitch_near(c.root_pc, 54, p1 + 1, 59)
            p3 = _place_pitch_near(ninth_pc, 56, p2 + 1, 61)
            p4 = _place_pitch_near(third_pc, 58, p2 + 1, 63)
            ost = [p1, p2, p3, p2, p4, p2, p3, p1]
            step = 0.5
            n_steps = max(1, int(round(dur_total / step)))
            for k in range(n_steps):
                b = c.beat + k * step
                ceil = _melody_ceiling_at(rh_notes, b, step, default_ceil=62)
                pitch = ost[k % len(ost)]
                if pitch > ceil:
                    pitch -= 12
                if pitch > bass_m + 2:
                    lh.append(
                        ArrangedNote(
                            midi=pitch,
                            beat=b,
                            duration=min(0.48, c.beat + dur_total - b),
                            velocity=54 + (5 if k % 4 == 0 else 0),
                            hand=1,
                            role="arpeggio",
                        )
                    )
        return lh

    if style == "rhythmic_pop":
        voicing_center = 53
        for c in chords:
            dur_total = min(c.duration, total_beats - c.beat)
            if dur_total <= 0.05:
                continue
            bass_m = _place_pitch_near(c.bass_pc, 42, 36, 47)
            ceil = _melody_ceiling_at(rh_notes, c.beat, min(2.0, dur_total), default_ceil=59)
            chord_midis = _close_voicing(c.tones, voicing_center, ceil, low_midi=bass_m + 5)
            if chord_midis:
                voicing_center = int(round(sum(chord_midis) / len(chord_midis)))

            # Adaptive rhythmic pattern across each 2-beat or 3-beat sub-cell
            pos = 0.0
            while pos < dur_total - 1e-4:
                rem = dur_total - pos
                b_cur = c.beat + pos
                if abs(rem - 3.0) < 0.15:
                    # 3/4 bar cell: Beat 1 Bass, Beat 2 Chord, Beat 3 Chord
                    lh.append(ArrangedNote(midi=bass_m, beat=b_cur, duration=1.0, velocity=76, hand=1, role="bass"))
                    for cm in chord_midis:
                        lh.append(ArrangedNote(midi=cm, beat=b_cur + 1.0, duration=0.85, velocity=64, hand=1, role="chord"))
                        lh.append(ArrangedNote(midi=cm, beat=b_cur + 2.0, duration=0.85, velocity=62, hand=1, role="chord"))
                    pos += 3.0
                elif rem >= 1.95:
                    # 2-beat pop groove cell: Beat 0 Bass (1.0), Beat 1.0 Chord (0.5), Beat 1.5 Bass octave pickup (0.5)
                    lh.append(ArrangedNote(midi=bass_m, beat=b_cur, duration=0.95, velocity=78, hand=1, role="bass"))
                    for cm in chord_midis:
                        lh.append(ArrangedNote(midi=cm, beat=b_cur + 1.0, duration=0.5, velocity=66, hand=1, role="chord"))
                    if rem >= 1.95 and bass_m + 12 <= ceil:
                        lh.append(ArrangedNote(midi=bass_m + 12, beat=b_cur + 1.5, duration=0.45, velocity=60, hand=1, role="bass"))
                    pos += 2.0
                else:
                    lh.append(ArrangedNote(midi=bass_m, beat=b_cur, duration=rem * 0.95, velocity=74, hand=1, role="bass"))
                    for cm in chord_midis[:2]:
                        lh.append(ArrangedNote(midi=cm, beat=b_cur, duration=rem * 0.9, velocity=62, hand=1, role="chord"))
                    pos += rem
        return lh

    if style == "jazz_lounge":
        for idx, c in enumerate(chords):
            dur_total = min(c.duration, total_beats - c.beat)
            if dur_total <= 0.05:
                continue
            next_c = chords[idx + 1] if idx + 1 < len(chords) else chords[0]
            bass_root = _place_pitch_near(c.bass_pc, 42, 35, 48)
            next_bass = _place_pitch_near(next_c.bass_pc, 42, 35, 48)
            fifth_m = _place_pitch_near(c.tones[2] if len(c.tones) > 2 else (c.root_pc + 7) % 12, bass_root + 5, 36, 50)
            third_pc = c.tones[1] if len(c.tones) > 1 else (c.root_pc + 4) % 12
            sev_pc = c.tones[3] if len(c.tones) > 3 else (c.root_pc + 9) % 12

            # Quarter-note walking bass
            n_quarters = max(1, int(round(dur_total)))
            for q in range(n_quarters):
                b = c.beat + q
                if b >= total_beats - 1e-4:
                    break
                q_dur = min(0.92, c.beat + dur_total - b)
                if q == 0:
                    wp = bass_root
                elif q == n_quarters - 1 and n_quarters >= 2:
                    # Chromatic approach note into next chord's bass root
                    wp = (next_bass - 1) if next_bass > bass_root else (next_bass + 1)
                    if wp == next_bass:
                        wp = fifth_m
                elif q % 2 == 1:
                    wp = _place_pitch_near(third_pc, bass_root + 4, 36, 50)
                else:
                    wp = fifth_m
                lh.append(ArrangedNote(midi=wp, beat=b, duration=q_dur, velocity=73 if q == 0 else 65, hand=1, role="bass"))

            # Syncopated guide-tone shell voicings (3rd + 7th)
            ceil = _melody_ceiling_at(rh_notes, c.beat, dur_total, default_ceil=60)
            g3 = _place_pitch_near(third_pc, 53, 49, ceil)
            g7 = _place_pitch_near(sev_pc, 56, 50, ceil)
            shell = sorted({g3, g7})
            shell_offsets = [0.5, 2.5] if dur_total >= 3.5 else ([0.5] if dur_total >= 1.5 else [0.0])
            for off in shell_offsets:
                sb = c.beat + off
                if sb < c.beat + dur_total - 0.25 and sb < total_beats - 0.25:
                    s_dur = min(1.1, c.beat + dur_total - sb)
                    for sm in shell:
                        if sm > bass_root + 3:
                            lh.append(ArrangedNote(midi=sm, beat=sb, duration=s_dur, velocity=58, hand=1, role="chord"))
        return lh

    return lh


def _build_star_tile_backing(
    chords: list[ChordSpan],
    rh_notes: list[ArrangedNote],
    bars: list[BarInfo],
) -> list[ArrangedNote]:
    """Generate a single-line C4..C5 white-key accompaniment tailored for 4x4 physical tile routes."""
    lh: list[ArrangedNote] = []
    if not bars or not chords:
        return lh

    rh_by_half: dict[int, ArrangedNote] = {}
    for n in rh_notes:
        rh_by_half[int(round(n.beat * 2.0))] = n

    for bar in bars:
        step = 1.0  # Quarter-note pulse keeps physical tile spacing generous (>= 10 subcells at default speed)
        cur = bar.start_beat
        k = 0
        while cur < bar.end_beat - 1e-4:
            c = _chord_at_beat(chords, cur)
            if not c:
                cur += step
                k += 1
                continue
            lead_now = rh_by_half.get(int(round(cur * 2.0)))
            lead_half = rh_by_half.get(int(round((cur + 0.5) * 2.0)))

            # Avoid overcrowding fast eighth-note melody runs: only place harmony on strong beat or under sustained/resting melody
            if lead_half is not None and (cur - bar.start_beat) > 0.05:
                cur += step
                k += 1
                continue

            white_tones = []
            for t in c.tones[:3]:
                wm = _snap_to_white_midi(60 + (t % 12))
                folded = _fold_into_range(wm, 60, 72)
                if folded not in white_tones:
                    white_tones.append(folded)
            if not white_tones:
                white_tones = [60]

            if lead_now is not None:
                # Pick a complementary chord tone (e.g. a third/sixth away, avoiding unison unless only option)
                distinct = [m for m in white_tones if m != lead_now.midi]
                pick = distinct[k % len(distinct)] if distinct else white_tones[0]
                if pick == lead_now.midi:
                    cur += step
                    k += 1
                    continue
            else:
                pick = white_tones[k % len(white_tones)]

            lh.append(
                ArrangedNote(
                    midi=pick,
                    beat=cur,
                    duration=min(step, bar.end_beat - cur),
                    velocity=68,
                    hand=1,
                    role="arpeggio",
                )
            )
            cur += step
            k += 1
    return lh
