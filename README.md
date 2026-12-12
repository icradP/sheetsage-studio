# 琴风抄谱屋 · SheetSage2 + YuE2 扒谱与风格编配台

面向歌曲音频扒谱、主奏谱（Lead Sheet）结构分析、符号级双手钢琴风格编配，以及本地 `SheetSage2 -> YuE2` 显存接力编排的跨平台本地 Web 服务（支持 Windows RTX 5070 Ti 与 macOS）。可作为 [星布谷地音乐地砖编排编辑器](https://github.com/icradP/music-tile-studio) 的独立附属项目运行，默认监听 `http://127.0.0.1:4176`。

## 本机工作台

Windows 已装好核心依赖后，可双击 `启动琴风抄谱屋.cmd`，访问 [本地工作台](http://127.0.0.1:4176/)。已有服务在运行时直接打开网页即可。

在「搜索与素材库」选来源搜索下载，或选择已有歌曲试听。可切换原文、中文或双语，预览完整歌曲或 DJ 分段。点击「带入歌词并开始扒谱」会把音频送入扒谱、把歌词填入翻唱框，完成后可更换钢琴风格并导出。纯音乐使用器乐标签。单独点击「填入翻唱」会保留当前曲谱。歌词手动编辑只保留在当前页面，原始 LRC 不变。钢琴试听只播放编配音符，生成演唱音频需要另外配置 YuE2。

以下为可选的本机配置示例。素材、模型权重与虚拟环境需单独准备。

```ini
MUSIC_WORKSPACE=..
SHEETSAGE2_LOCAL_DIR=../sheetsage2
SHEETSAGE2_MODEL_PATH=../sheetsage2/models/sheet
```

仓库内置搜索与歌词处理脚本，独立的下载环境和现有素材库配置见 [素材服务](MATERIALS.md)。独立扒谱进程使用 `SHEETSAGE2_LOCAL_DIR` 下的 `.venv`、`run_transcribe.py` 与 `models/sheet`、`models/mert`，设备与精度设为自动或 CUDA 与 bf16。没有上述工作区时可直接使用上传、示例、DSP 与符号编配。

## 从地砖编辑器发起器乐编配

在[地砖编辑器](https://github.com/icradP/music-tile-studio)的 Windows 桌面版打开「音频扒谱」。可选择本地录音（最大 64 MB）或已有素材。通过「模型管理」选择内置安装（4186）或连接已有抄谱屋（4176）。使用单个 Uvicorn 工作进程以共用推理锁。编辑器的纯静态网页版不连接模型服务，可导入已下载的原谱。

地砖编辑器的「YuE2 钢琴独奏」固定为钢琴编曲。SheetSage2 扒出原曲后，YuE2 根据旋律生成中间录音，SheetSage2 再次识别。试听与下载的 FLAC 由钢琴按回扒谱逐音演奏，避免中间录音夹带其他乐器或哼唱。优先读取本机 `pretty_midi 0.2.10` 随附的 TimGM6mb 钢琴音色，缺少对应音色时使用合成钢琴。回扒原谱 `.score.json` 保留音高、起点、时值、小节与声部。导入编辑器后可自行选择「移调并另存八音谱」。如只配置 SheetSage2，可选「原曲直接扒谱」生成地砖谱。

YuE2 默认读取相邻的 `../yue2` 目录，包括官方 `skills/yue2-music/instrumental/scripts`、`.venv`、`models/mot` 和 `models/vae`。位置可通过 `YUE2_TILES_ROOT`、`YUE2_TILES_PYTHON`、`YUE2_TILES_MODEL`、`YUE2_TILES_VAE` 覆盖。此流程独立于下方的翻唱桥接配置。

| 请求 | 用途 |
| --- | --- |
| `GET /api/pipeline/tiles` | 查看模型可用状态、本机任务占用、原谱支持 `original_score` 和钢琴输出 `piano_only` |
| `POST /api/pipeline/tiles` | multipart 表单，`file` 和 `material_key` 二选一。可传 `mode`（instrumental 钢琴独奏或 direct 直接扒谱）、`output`（original 或 tiles）、`gait`（仅地砖谱需要）、`seed`、`title`。忽略旧版的自定义风格参数 |
| `GET /api/pipeline/tiles/{id}` | 查询阶段、进度、错误、原谱与结果编号 |
| `GET /api/pipeline/tiles/{id}/audio` | 钢琴任务提供回扒后的钢琴 FLAC，旧任务首次访问时按已保存的回扒谱生成。直接扒谱任务提供原始录音 |
| `GET /api/pipeline/tiles/{id}/result` | 返回选定输出。器乐模式默认原谱 `studio-score/v1`，直接扒谱默认八音包 `star-tile-bridge/v1`。旧客户端如需八音包请指定 `output=tiles` |
| `GET /api/pipeline/tiles/{id}/original` | 读取最终扒谱原谱，也可恢复已有成功任务的原谱。器乐模式只读取第二次扒谱结果，不重新推理 |

## 星砖双轨优化

「音程优先 · 整句移八度 + YuE2 局部改编」先搜索能容纳全曲的等距移调。若超出 C4–C5 八个白键，按换气、段落和小节边界尝试整句移动八度，兼顾句间走向。锁定放得下的乐句、已保留的关键音与重复四音动机。只有剩余难句的可调音符会交给本机 YuE2 评分，由动态规划结合上下文选音。全部能容纳时无需模型。可以试听主旋律和下载等距移调 MIDI 对照。发送到星砖后由程序计算路线和停步延音。

选择「YuE2 整段降调 · 锁定走向」时，系统从原调及以下调位选取候选。YuE2 在每个八小节窗口读取原谱和候选谱，按整段所有起音的条件概率选择调位，动态规划结合模型分数约束音高。需要本机 YuE2，选调失败会显示错误。乐谱页面可对比与导出三个版本。

- 保轮廓 MIDI 保留主旋律所有相邻音的升降、同音和起音，优先放在 C4–C5，可用黑键。连续上行或下行超过十三个不同音时可能超出音域。
- 等距移调 MIDI 每个音移动同样的半音数，原音程完全保留，可以跨多个八度。
- 星砖版使用 C4–C5 八个白键。方向不反转，同音维持同音，无法放下的连续级进会压成同音并列出小节。

选择「星砖双轨优化」，选取小节和跑步或走路，展开「旧版与新版主旋律对比」即可用相同钢琴音色试听。点击「送到星砖排路线」会传递当前已编配的双轨八音谱和步速。修改 BPM 或小节后请先点「更新编配」。星砖包也可单独下载。

「通用移调 · 保主旋律」保留主旋律起音，同拍取最高音，重叠的音尾在下次起音前截断。先比较 12 种移调和八度位置，能整体移进 C4 至 C5 八个白键时直接保留音程。其余情况取前三种候选及原程序的候选，分别用动态规划评估上行、下行、同音、大跳及关键音偏差。重复出现的四音片段共享选音偏好。手动指定半音数可跳过自动选调。「原程序 · 轮廓优先」沿用十六分音符对齐和旧选调算法。

「通用移调 + YuE2 局部复核」仅在短音存在合适的替代音时加载本机模型，比较乐句上下文中的候选音概率。长音、重复动机、句首句尾等关键位置不参与复核。复核不合成音频，结果按谱面内容保存在 .cache/tile-review。默认使用相邻的 yue2 目录下的 .venv、models/mot 和 models/vae，可用 TILE_YUE2_ROOT 指定其他本机目录。重复试听与导出不会重新加载模型。

星砖可通过 POST /api/tiles/transpose 传入选段的原始 MIDI 音高、小节起止拍、音符起止和手别。接口与抄谱屋共用编配算法，直接返回星砖包，不创建扒谱任务。

伴奏在主旋律确定后单独规划。跑步每秒 19.4 小格，走路每秒 5.72 小格。按半砖 2 小格、双音相邻至少 4 小格估算可用位置，直线压砖按 8 小格路程和 90 毫秒收音估算。转弯、停步和实际砖位会改变压住时长，最终以星砖的路线模拟为准。过密的主旋律交给星砖做节奏适配。

## 核心流水线

```text
任意歌曲音频 / MIDI / ABC
  │
  ▼ Stage 1: SheetSage2 扒谱与结构提取（或本地 FFmpeg + DSP 快速预检）
  ├── 主旋律（区分人声轨与前奏/间奏器乐轨）
  ├── 和弦进行、BPM、拍号、调性、曲式段落（前奏 / 主歌 / 副歌 / 桥段 / 尾奏）
  └── 标准可编辑 ABC 主奏谱（支持网页内直接修改和弦或音符后实时重编配）
  │
  ├─► Branch A（符号层，零额外显存）: 6 种双手钢琴 / 星砖风格编配
  │     ├─ 流行抒情钢琴 / 律动流行弹唱 / 影视叙事钢琴 / 爵士小酒馆 / 八音盒水晶风 / 星砖双轨优化
  │     └─ 一键导出：双轨 .mid · 双谱表 .musicxml · .abc · 星砖简谱与和弦轨 (.tile.json)
  │
  └─► Branch B（声学层，自动释放 SheetSage2 显存后调用本地 YuE2）:
        ├─ 支持 cli_command（调用已有独立 YuE2 虚拟环境，零依赖冲突）、python_api 与 http_api 三种接入
        └─ 渲染 48kHz 风格化 / 钢琴翻唱音频，并支持一键「回扒为新曲谱」继续编配或导出星砖
```

## Windows（RTX 5070 Ti / 已有本地 YuE2）快速部署

RTX 5070 Ti（Blackwell `sm_120`）需要 CUDA 12.8 版本的 PyTorch（`cu128`），仓库已内置对应初始化脚本与 16 GB 显存自动接力策略（启动 YuE2 前自动卸载 SheetSage2 并执行 `torch.cuda.empty_cache()`）。

### 1. 拉取项目并初始化环境

```powershell
git clone https://github.com/icradP/sheetsage-studio.git
cd sheetsage-studio

# 安装核心服务 + RTX 5070 Ti (CUDA 12.8) 版 PyTorch 与 SheetSage2 依赖，并缓存模型权重
powershell -ExecutionPolicy Bypass -File .\scripts\win_setup.ps1 -WithSheetSage2 -DownloadModel
```

### 2. 对接你本机已验证的 YuE2 部署

打开自动生成的 `.env`（模板见 [.env.example](.env.example)），按本机路径修改 YuE2 接入项（也可以启动后直接在网页右上角「模型编排设置」里图形化填写并保存）：

- **方式 A：`cli_command`（推荐，与现有 YuE2 虚拟环境完全隔离）**
  ```ini
  YUE2_BACKEND=cli_command
  YUE2_PYTHON=D:\AI\YuE2\.venv\Scripts\python.exe
  YUE2_WORKDIR=D:\AI\YuE2
  YUE2_MODEL_PATH=m-a-p/YuE2-3B
  ```
  默认通过本仓库的 `scripts/yue2_cover_bridge.py` 调用你现有虚拟环境里的 `yue2.YuE2Pipeline`；如果你本机的 YuE2 使用了自定义推理脚本或参数，可直接修改 `.env` 中的 `YUE2_CMD_TEMPLATE` 或编辑 `scripts/yue2_cover_bridge.py` 里的 `run_yue2_cover()`。
- **方式 B：`python_api`**：当 `SheetSage2` 与 `YuE2` 安装在同一个虚拟环境时，直接同进程 `import yue2` 调用。
- **方式 C：`http_api`**：若你已将 YuE2 封装为本地 HTTP 服务，将 `YUE2_API_URL` 指向该接口（接收 JSON `{abc, lyrics, style, cot, seed, output_format}`，返回音频流或 `{audio_base64}` / `{audio_path}`）。

### 3. 启动本地工作台

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\win_start.ps1
```

打开浏览器访问 `http://127.0.0.1:4176`。

## macOS 本地运行（开发 / 轻量编配与试听）

```sh
chmod +x scripts/local.sh
./scripts/local.sh start
./scripts/local.sh status
./scripts/local.sh stop
```

## 核心接口一览

所有模型编排与导出能力均已封装为标准 REST API，便于后续与音乐地砖编排器或外部脚本对接：

| 接口 | 方法 | 说明 |
| :--- | :--- | :--- |
| `/healthz` | `GET` | 健康检查、`SheetSage2` 与 `YuE2` 就绪状态 |
| `/api/orchestration/status` | `GET` | 查询 GPU/VRAM 信息、`SheetSage2` 缓存及 `YuE2` 接入状态 |
| `/api/orchestration/config` | `GET` / `POST` | 读取或热更新模型路径、设备精度、YuE2 后端与显存接力配置 |
| `/api/transcribe` | `POST` | 上传音频（`.mp3/.wav/.flac/.m4a`）或曲谱（`.abc/.mid`）解析为主奏谱 |
| `/api/pipeline/audio-to-piano` | `POST` | 一站式编排接口：音频 → 扒谱 → 符号钢琴编配（可选同步触发 YuE2 音频渲染） |
| `/api/jobs/{job_id}/arrange` | `POST` | 切换 6 种风格、旋律轨来源、小节裁切、移调与 BPM |
| `/api/jobs/{job_id}/update-abc` | `POST` | 在线修改 ABC 主奏谱并立即重新编配 |
| `/api/jobs/{job_id}/yue2/generate` | `POST` | 异步提交 YuE2 风格翻唱 / 钢琴重绘任务（自动释放 SheetSage2 显存） |
| `/api/jobs/{job_id}/yue2/status/{render_id}` | `GET` | 轮询 YuE2 渲染状态与实时日志 |
| `/api/jobs/{job_id}/yue2/audio/{render_id}` | `GET` | 流式播放或下载 YuE2 生成的 `.flac`/`.wav` 音频 |
| `/api/jobs/{job_id}/yue2/retranscribe/{render_id}` | `POST` | 将 YuE2 生成的风格音频再次扒谱为新任务 |
| `/api/jobs/{job_id}/export/{fmt}` | `GET` | 导出 `mid`、`musicxml`、`abc` 或 `tile.json` |
| `/api/jobs/{job_id}/tile-payload` | `GET` | 返回星砖编排器直通 JSON（主旋律简谱、和弦轨、副轨简谱与段落列表） |

## 许可说明

本项目的编配与界面代码可按需二开；底层模型 `m-a-p/SheetSage2` 与 `m-a-p/YuE2-3B` 采用 **CC-BY-NC-4.0** 非商用协议，请遵守上游模型许可条款，并通过独立本地服务与商用工程保持边界隔离。
