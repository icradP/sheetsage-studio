# 琴风抄谱屋 · SheetSage2 + YuE2 扒谱与风格编配台

面向歌曲音频扒谱、主奏谱（Lead Sheet）结构分析、符号级双手钢琴风格编配，以及本地 `SheetSage2 -> YuE2` 显存接力编排的跨平台本地 Web 服务（支持 Windows RTX 5070 Ti 与 macOS）。可作为 [星砖音乐地砖编排器](https://github.com/icradP/music-tile-studio) 的独立附属项目运行，默认监听 `http://127.0.0.1:4176`。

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
