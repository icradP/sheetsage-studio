from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class SymbolicNote:
    midi: int
    beat: float
    duration: float
    velocity: int = 84
    track: str = "vocal"  # "vocal" | "instrumental"

    def to_dict(self) -> dict[str, Any]:
        return {
            "midi": int(self.midi),
            "beat": round(float(self.beat), 4),
            "duration": round(float(self.duration), 4),
            "velocity": int(self.velocity),
            "track": self.track,
        }


@dataclass
class ChordSpan:
    symbol: str
    root_pc: int
    quality: str
    tones: list[int]
    bass_pc: int
    beat: float
    duration: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "root_pc": int(self.root_pc),
            "quality": self.quality,
            "tones": [int(t) for t in self.tones],
            "bass_pc": int(self.bass_pc),
            "beat": round(float(self.beat), 4),
            "duration": round(float(self.duration), 4),
        }


@dataclass
class SectionSpan:
    name: str
    label: str
    start_bar: int
    end_bar: int
    start_beat: float
    end_beat: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "label": self.label,
            "start_bar": int(self.start_bar),
            "end_bar": int(self.end_bar),
            "start_beat": round(float(self.start_beat), 4),
            "end_beat": round(float(self.end_beat), 4),
        }


@dataclass
class BarInfo:
    bar: int
    start_beat: float
    end_beat: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "bar": int(self.bar),
            "start_beat": round(float(self.start_beat), 4),
            "end_beat": round(float(self.end_beat), 4),
        }


@dataclass
class LeadSheetDoc:
    title: str
    source_kind: str  # "sheetsage2" | "abc" | "midi" | "dsp_fallback" | "demo"
    engine_used: str
    bpm: float
    beats_per_bar: int
    beat_unit: int
    key: str
    key_tonic_pc: int
    key_mode: str  # "major" | "minor"
    total_beats: float
    bars: list[BarInfo] = field(default_factory=list)
    sections: list[SectionSpan] = field(default_factory=list)
    vocal_notes: list[SymbolicNote] = field(default_factory=list)
    inst_notes: list[SymbolicNote] = field(default_factory=list)
    chords: list[ChordSpan] = field(default_factory=list)
    raw_abc: str = ""
    warnings: list[str] = field(default_factory=list)
    audio_filename: str | None = None

    @property
    def bar_beats(self) -> float:
        return float(self.beats_per_bar) * 4.0 / float(self.beat_unit)

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "source_kind": self.source_kind,
            "engine_used": self.engine_used,
            "bpm": round(float(self.bpm), 2),
            "beats_per_bar": int(self.beats_per_bar),
            "beat_unit": int(self.beat_unit),
            "bar_beats": round(self.bar_beats, 4),
            "key": self.key,
            "key_tonic_pc": int(self.key_tonic_pc),
            "key_mode": self.key_mode,
            "total_beats": round(float(self.total_beats), 4),
            "total_bars": len(self.bars),
            "bars": [b.to_dict() for b in self.bars],
            "sections": [s.to_dict() for s in self.sections],
            "vocal_notes": [n.to_dict() for n in self.vocal_notes],
            "inst_notes": [n.to_dict() for n in self.inst_notes],
            "chords": [c.to_dict() for c in self.chords],
            "raw_abc": self.raw_abc,
            "warnings": list(self.warnings),
            "audio_filename": self.audio_filename,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "LeadSheetDoc":
        return cls(
            title=data["title"],
            source_kind=data["source_kind"],
            engine_used=data.get("engine_used", data["source_kind"]),
            bpm=float(data["bpm"]),
            beats_per_bar=int(data["beats_per_bar"]),
            beat_unit=int(data["beat_unit"]),
            key=data["key"],
            key_tonic_pc=int(data.get("key_tonic_pc", 0)),
            key_mode=data.get("key_mode", "major"),
            total_beats=float(data["total_beats"]),
            bars=[BarInfo(**b) for b in data.get("bars", [])],
            sections=[SectionSpan(**s) for s in data.get("sections", [])],
            vocal_notes=[SymbolicNote(**n) for n in data.get("vocal_notes", [])],
            inst_notes=[SymbolicNote(**n) for n in data.get("inst_notes", [])],
            chords=[ChordSpan(**c) for c in data.get("chords", [])],
            raw_abc=data.get("raw_abc", ""),
            warnings=list(data.get("warnings", [])),
            audio_filename=data.get("audio_filename"),
        )


@dataclass
class ArrangedNote:
    midi: int
    beat: float
    duration: float
    velocity: int
    hand: int  # 0 = Right Hand (Treble / Lead), 1 = Left Hand (Bass / Accompaniment)
    role: str  # "lead" | "harmony" | "bass" | "arpeggio" | "chord"

    def to_dict(self) -> dict[str, Any]:
        return {
            "midi": int(self.midi),
            "beat": round(float(self.beat), 4),
            "duration": round(float(self.duration), 4),
            "velocity": int(self.velocity),
            "hand": int(self.hand),
            "role": self.role,
        }


@dataclass
class ArrangedScore:
    title: str
    style: str
    style_label: str
    melody_source: str
    bpm: float
    beats_per_bar: int
    beat_unit: int
    key: str
    transpose_semitones: int
    start_bar: int
    end_bar: int
    total_beats: float
    bars: list[BarInfo]
    sections: list[SectionSpan]
    notes: list[ArrangedNote]
    chords: list[ChordSpan]
    warnings: list[str] = field(default_factory=list)
    tile_info: dict[str, Any] | None = None

    @property
    def bar_beats(self) -> float:
        return float(self.beats_per_bar) * 4.0 / float(self.beat_unit)

    def to_dict(self) -> dict[str, Any]:
        rh_count = sum(1 for n in self.notes if n.hand == 0)
        lh_count = sum(1 for n in self.notes if n.hand == 1)
        return {
            "title": self.title,
            "style": self.style,
            "style_label": self.style_label,
            "melody_source": self.melody_source,
            "bpm": round(float(self.bpm), 2),
            "beats_per_bar": int(self.beats_per_bar),
            "beat_unit": int(self.beat_unit),
            "bar_beats": round(self.bar_beats, 4),
            "key": self.key,
            "transpose_semitones": int(self.transpose_semitones),
            "start_bar": int(self.start_bar),
            "end_bar": int(self.end_bar),
            "total_beats": round(float(self.total_beats), 4),
            "total_bars": len(self.bars),
            "rh_note_count": rh_count,
            "lh_note_count": lh_count,
            **({"tile_info": self.tile_info} if self.tile_info is not None else {}),
            "bars": [b.to_dict() for b in self.bars],
            "sections": [s.to_dict() for s in self.sections],
            "notes": [n.to_dict() for n in self.notes],
            "chords": [c.to_dict() for c in self.chords],
            "warnings": list(self.warnings),
        }
