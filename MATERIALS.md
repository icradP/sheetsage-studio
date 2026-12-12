# 本地音频素材库

在抄谱屋的「素材库」里选择平台，输入歌名或歌手。下载完成后可直接试听、整理歌词或开始扒谱。星布谷地音乐地砖编排编辑器连接同一台电脑上的抄谱屋后，可以用素材编号传递录音，省去重新上传的步骤。

支持酷我、网易云、QQ 音乐、咪咕音乐、千千音乐、Jamendo、OpenGameArt、维基共享资源和 ccMixter。每次向一个平台请求最多 10 条结果，只展示支持的音频格式。不同平台对地区、曲目和下载权限的限制各异，请选择有权使用的音频与歌词。链接失效时可重新搜索或换平台。

## 第一次安装

在抄谱屋仓库根目录为搜索功能建立独立的 Python 环境。本机使用 Python 3.12。该环境与扒谱、编曲环境相互独立。可选搜索依赖 [musicdl](https://github.com/CharlesPikachu/musicdl) 2.14.2 标注的许可证为 `PolyForm-Noncommercial-1.0.0`，请按其许可使用。

Windows PowerShell

```powershell
py -3.12 -m venv media/.venv
.\media\.venv\Scripts\python.exe -m pip install -r media/requirements.txt
```

macOS 或 Linux

```sh
python3.12 -m venv media/.venv
media/.venv/bin/python -m pip install -r media/requirements.txt
```

按 [启动说明](README.md) 运行抄谱屋。打开 [本机素材接口](http://127.0.0.1:4176/api/materials)，`sources` 应列出平台，`items` 显示现有素材。若没有安装这个可选环境，仍可使用文件上传、已有素材和本地歌词整理。

## 复用已有素材

默认音频和索引放在仓库内的 `data/materials`，搜索使用 `media/.venv`。已有共享工作区时，可在抄谱屋的 `.env` 文件中设置以下变量，保存后重启抄谱屋。

```dotenv
MUSIC_WORKSPACE=..
```

相对目录从仓库根目录算起。上面的配置会读取上一级目录里的 `outputs/materials`，优先使用同级的 `media/.venv`，找不到时使用仓库内的环境。搜索和歌词脚本随仓库发布，保留原素材目录即可。旧素材索引记录了音频的绝对路径，移动文件后需要同步更新素材目录内的 `material.json`。

## 使用与隐私

- 搜索仅向所选来源及其数据提供方发送关键词。选择下载时，程序根据搜索结果编号读取音频。单个音频上限为 64 MiB，优先下载来源提供的完整 MP3。
- 下载时一并保存来源自带的歌词，自动去除时间标记与署名。选择「原文」会尝试识别交替出现的中英译文，建议试听核对。纯音乐无需歌词。点击补取歌词时才会向 LRCLIB 发送歌名和歌手名。
- 仅在本机运行服务。请勿将 `.env`、虚拟环境、搜索索引、下载链接、歌词与音频提交到仓库。搜索索引位于 `catalog_*`，已下载的每份素材独立保存在 `item_*`，没有正在使用的搜索结果时可清理旧索引。

## 接口

| 请求 | 用法 |
| --- | --- |
| `GET /api/materials` | 获取 `sources` 平台编号和 `items` 素材列表 |
| `POST /api/materials/search` | 传入 `{"keyword":"钢琴","source":"KuwoMusicClient"}`，返回 `catalog` 和 `rows` |
| `POST /api/materials/download` | 传入上一步的 `catalog` 和选中行的 `id`，返回含 `key` 的素材摘要 |
| `GET /api/materials/{key}/audio` | 试听录音 |
| `GET /api/materials/{key}/lyrics` | 支持 `language=original/chinese/both` 与 `structure=song/dj/preserve`，每个参数选一个值 |
| `POST /api/materials/{key}/lyrics` | 补取缺失的歌词 |
| `POST /api/materials/{key}/arrange?engine=sheetsage2` | 直接用本机录音扒谱，需预先配置 SheetSage2 |
