from __future__ import annotations

DEMO_SONGS: list[dict[str, str]] = [
    {
        "id": "sunset-station",
        "title": "夕暮车站 · 日系流行双段示例",
        "badge": "前奏器乐 + 主歌 + 副歌 · 4536251 和弦进行",
        "abc": """X:1
T:夕暮车站 · 日系流行双段示例
M:4/4
L:1/8
Q:1/4=96
K:C
V:1 name="Vocal"
V:2 name="Instrumental"
% [Intro]
[V:1] [P:Intro] "Fmaj7" z8 | "G7" z8 | "Em7" z8 | "Am7" z8 |
[V:2] e2 g2 a2 g2 | f2 d2 B2 G2 | e2 g2 b2 g2 | a2 e2 c4 |
% [Verse 1]
[V:1] [P:Verse 1] "C" E2 G2 G3 A | "G/B" G2 D2 D3 E | "Am7" C2 E2 A2 G2 | "Em7" G4 z2 E2 |
[V:2] z8 | z8 | z8 | z4 B,2 D2 |
[V:1] "Fmaj7" F2 A2 c2 B2 | "C/E" G2 E2 C3 D | "Dm7" E2 F2 A2 G2 | "G7" D6 G2 |
[V:2] z8 | z8 | z8 | z4 G2 B2 |
% [Chorus]
[V:1] [P:Chorus] "Fmaj7" c2 B2 A2 G2 | "G7" B2 c2 d2 G2 | "Em7" e2 d2 c2 B2 | "Am7" c2 A2 E3 G |
[V:2] z8 | z8 | z8 | z8 |
[V:1] "Dm7" A2 B2 c2 d2 | "G7" e2 d2 c2 B2 | "C" c6 z2 | "C" z8 |]
[V:2] z8 | z8 | e2 g2 c'2 g2 | c'8 |]
""",
    },
    {
        "id": "canon-in-d",
        "title": "卡农主题与递进 · 帕赫贝尔",
        "badge": "D 大调八和弦循环 · 测试自动转白键与分解琶音",
        "abc": """X:1
T:卡农主题与递进 · 帕赫贝尔
M:4/4
L:1/8
Q:1/4=84
K:D
V:1 name="Melody"
[V:1] [P:Theme] "D" f4 "A" e4 | "Bm" d4 "F#m" c4 | "G" B4 "D" A4 | "G" B4 "A" c4 |
[V:1] [P:Verse 1] "D" f2 d2 "A" e2 c2 | "Bm" d2 B2 "F#m" c2 A2 | "G" B2 G2 "D" A2 F2 | "G" G2 B2 "A" A2 g2 |
[V:1] [P:Chorus] "D" f2 fg "A" a2 fg | "Bm" f2 dc "F#m" d2 cA | "G" B2 d2 "D" f2 a2 | "G" b2 g2 "A" a4 |]
""",
    },
    {
        "id": "greensleeves",
        "title": "绿袖子 · 凯尔特三拍民谣",
        "badge": "3/4 拍 A 小调 · 测试三拍子华尔兹与影视叙事织体",
        "abc": """X:1
T:绿袖子 · 凯尔特三拍民谣
M:3/4
L:1/8
Q:1/4=108
K:Am
V:1 name="Vocal"
[V:1] [P:Verse] "Am" c4 d2 | "C" e3 f e2 | "G" d4 B2 | "Em" G3 A B2 |
[V:1] "Am" c4 A2 | "F" A3 ^G A2 | "E7" B4 ^G2 | "E7" E4 A2 |
[V:1] "Am" c4 d2 | "C" e3 f e2 | "G" d4 B2 | "Em" G3 A B2 |
[V:1] "Am" c3 B A2 | "E7" ^G3 ^F G2 | "Am" A6 | "Am" A6 |
[V:1] [P:Chorus] "C" g6 | "C" g3 f e2 | "G" d4 B2 | "Em" G3 A B2 |
[V:1] "Am" c4 A2 | "F" A3 ^G A2 | "E7" B4 ^G2 | "E7" E6 |
[V:1] "C" g6 | "C" g3 f e2 | "G" d4 B2 | "Em" G3 A B2 |
[V:1] "Am" c3 B A2 | "E7" ^G3 ^F G2 | "Am" A6 | "Am" A6 |]
""",
    },
]
