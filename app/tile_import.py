"""Convert a selection from Music Tile Studio into an unsaved lead sheet."""
from collections import Counter
from typing import Literal

from pydantic import BaseModel, Field

from .models import LeadSheetDoc, SymbolicNote, BarInfo
from .theory import estimate_key_from_notes, infer_chords_from_notes
from .tile_arrangement import Gait

TileMode = Literal["protect", "classic", "yue2", "yue2_down", "interval"]


class SourceMeasure(BaseModel):
    beat: float = Field(ge=0, allow_inf_nan=False)
    end: float = Field(gt=0, allow_inf_nan=False)


class SourceNote(BaseModel):
    beat: float = Field(ge=0, allow_inf_nan=False)
    length: float = Field(gt=0, allow_inf_nan=False)
    midi: int = Field(ge=0, le=127)
    hand: Literal[0, 1] = 0


class TileInput(BaseModel):
    title: str = Field(default="导入乐谱", max_length=256)
    bpm: float = Field(ge=20, le=400, allow_inf_nan=False)
    tile_mode: TileMode = "protect"
    gait: Gait = "run"
    transpose: int | None = Field(default=None, ge=-12, le=12)
    notes: list[SourceNote] = Field(min_length=1, max_length=30000)
    measures: list[SourceMeasure] = Field(min_length=1, max_length=2048)

    def document(self):
        bars, end = [], 0
        for i, m in enumerate(self.measures):
            if abs(m.beat-end)>1e-4 or not 0 < m.end-end <= 64:
                raise ValueError("小节时间不连续，请重新选择乐谱范围。")
            bars.append(BarInfo(i+1, end, m.end))
            end = m.end
        if any(n.beat>=end or n.beat+n.length>end+1e-4 for n in self.notes):
            raise ValueError("音符超出所选小节。")
        notes = sorted(self.notes, key=lambda n: (n.beat, -n.midi))
        all_notes = [SymbolicNote(n.midi,n.beat,n.length) for n in notes]
        lead = [s for n,s in zip(notes,all_notes) if n.hand==0] or all_notes
        key, tonic, mode = estimate_key_from_notes(lead)
        length = Counter(round((b.end_beat-b.start_beat)*8) for b in bars).most_common(1)[0][0]
        unit = next(u for u in (4,8,16,32) if length*u%32 == 0)
        return LeadSheetDoc(self.title,"midi","music-tile-studio",self.bpm,
                            max(1,length*unit//32),unit,key,tonic,mode,end,bars=bars,
                            vocal_notes=lead,chords=infer_chords_from_notes(all_notes,bars,tonic,mode))
