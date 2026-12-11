from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field


def load_dotenv_file(root_dir: Path) -> None:
    """Lightweight .env loader without extra dependency."""
    env_path = root_dir / ".env"
    if not env_path.exists():
        return
    for raw in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        os.environ.setdefault(key, val)


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


DEFAULT_YUE2_CMD_TEMPLATE = (
    '"{python}" "{bridge_script}" --model "{model_path}" '
    '--abc "{abc_file}" --lyrics "{lyrics_file}" --style "{style}" '
    '--cot "{cot}" --seed {seed} --output "{output_file}"'
)


class OrchestrationConfig(BaseModel):
    sheetsage2_model_path: str = Field(default="m-a-p/SheetSage2")
    sheetsage2_device: str = Field(default="auto")  # auto | cuda | mps | cpu
    sheetsage2_dtype: str = Field(default="auto")  # auto | bf16 | fp16 | fp32
    auto_unload_between_stages: bool = Field(default=True)

    yue2_backend: str = Field(default="cli_command")  # cli_command | python_api | http_api
    yue2_python: str = Field(default="")
    yue2_workdir: str = Field(default="")
    yue2_cmd_template: str = Field(default=DEFAULT_YUE2_CMD_TEMPLATE)
    yue2_model_path: str = Field(default="m-a-p/YuE2-3B")
    yue2_repo_dir: str = Field(default="")
    yue2_api_url: str = Field(default="http://127.0.0.1:7860/api/cover")
    yue2_api_timeout: int = Field(default=600)
    ffmpeg_path: str = Field(default="")


class ConfigStore:
    """Combines .env defaults with runtime JSON overrides persisted under data/runtime_config.json."""

    def __init__(self, root_dir: Path, data_dir: Path):
        self.root_dir = root_dir
        self.data_dir = data_dir
        self.config_file = data_dir / "runtime_config.json"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._config = self._load()

    def _from_env(self) -> OrchestrationConfig:
        return OrchestrationConfig(
            sheetsage2_model_path=os.environ.get("SHEETSAGE2_MODEL_PATH", "m-a-p/SheetSage2"),
            sheetsage2_device=os.environ.get("SHEETSAGE2_DEVICE", "auto"),
            sheetsage2_dtype=os.environ.get("SHEETSAGE2_DTYPE", "auto"),
            auto_unload_between_stages=_env_bool("AUTO_UNLOAD_BETWEEN_STAGES", True),
            yue2_backend=os.environ.get("YUE2_BACKEND", "cli_command"),
            yue2_python=os.environ.get("YUE2_PYTHON", ""),
            yue2_workdir=os.environ.get("YUE2_WORKDIR", ""),
            yue2_cmd_template=os.environ.get("YUE2_CMD_TEMPLATE", DEFAULT_YUE2_CMD_TEMPLATE),
            yue2_model_path=os.environ.get("YUE2_MODEL_PATH", "m-a-p/YuE2-3B"),
            yue2_repo_dir=os.environ.get("YUE2_REPO_DIR", ""),
            yue2_api_url=os.environ.get("YUE2_API_URL", "http://127.0.0.1:7860/api/cover"),
            yue2_api_timeout=int(os.environ.get("YUE2_API_TIMEOUT", "600")),
            ffmpeg_path=os.environ.get("FFMPEG_PATH", ""),
        )

    def _load(self) -> OrchestrationConfig:
        base = self._from_env().model_dump()
        if self.config_file.exists():
            try:
                saved = json.loads(self.config_file.read_text(encoding="utf-8"))
                if isinstance(saved, dict):
                    base.update({k: v for k, v in saved.items() if k in base and v is not None})
            except Exception:
                pass
        return OrchestrationConfig(**base)

    def get(self) -> OrchestrationConfig:
        return self._config

    def update(self, patch: dict[str, Any]) -> OrchestrationConfig:
        merged = self._config.model_dump()
        for k, v in patch.items():
            if k in merged and v is not None:
                merged[k] = v
        self._config = OrchestrationConfig(**merged)
        self.config_file.write_text(
            json.dumps(self._config.model_dump(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return self._config
