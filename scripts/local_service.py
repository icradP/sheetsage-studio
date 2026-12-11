#!/usr/bin/env python3
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
CACHE = ROOT / ".cache"


def read_running_pid(pidfile: Path):
    try:
        pid = int(pidfile.read_text().strip())
    except (OSError, ValueError):
        return None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return None
    except PermissionError:
        return pid
    except OSError:
        return None
    try:
        cmd = subprocess.check_output(["ps", "-p", str(pid), "-o", "command="], text=True, stderr=subprocess.DEVNULL).strip()
        if cmd and "app.main:app" not in cmd:
            return None
    except (OSError, subprocess.CalledProcessError):
        pass
    return pid


def build_env() -> dict:
    env = dict(
        os.environ,
        DATA_DIR=str(DATA),
        CACHE_DIR=str(CACHE),
        HF_HOME=str(CACHE / "huggingface"),
        TORCH_HOME=str(CACHE / "torch"),
        TMPDIR=str(CACHE / "tmp"),
        PYTHONDONTWRITEBYTECODE="1",
        PYTHONUNBUFFERED="1",
    )
    ssl_cert = env.get("SSL_CERT_FILE", "")
    if ssl_cert and not os.access(ssl_cert, os.R_OK):
        if os.access("/etc/ssl/cert.pem", os.R_OK):
            env["SSL_CERT_FILE"] = "/etc/ssl/cert.pem"
        else:
            env.pop("SSL_CERT_FILE", None)

    env_file = ROOT / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if s and not s.startswith("#") and "=" in s:
                k, v = s.split("=", 1)
                env[k.strip()] = v.strip().strip("\"'")
    return env


def stop_service(pidfile: Path) -> bool:
    pid = read_running_pid(pidfile)
    if not pid:
        if pidfile.exists():
            pidfile.unlink(missing_ok=True)
        return False
    os.kill(pid, signal.SIGTERM)
    for _ in range(25):
        time.sleep(0.15)
        if not read_running_pid(pidfile):
            pidfile.unlink(missing_ok=True)
            return True
    return False


def main():
    action = sys.argv[1] if len(sys.argv) > 1 else "status"
    DATA.mkdir(parents=True, exist_ok=True)
    logs_dir = DATA / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    for sub in ("tmp", "huggingface", "torch"):
        (CACHE / sub).mkdir(parents=True, exist_ok=True)

    env = build_env()
    host = env.get("BIND_HOST", "127.0.0.1")
    port = env.get("PORT", "4176")
    python_bin = str(ROOT / ".venv/bin/python")
    pidfile = DATA / "web.pid"
    logfile = logs_dir / "web.log"

    if action == "stop":
        stopped = stop_service(pidfile)
        print("web: 已停止" if stopped else "web: 未在运行")
        return

    if action == "restart":
        stop_service(pidfile)
        action = "start"

    pid = read_running_pid(pidfile)
    if action == "start":
        if not pid:
            cmd = [
                python_bin,
                "-m",
                "uvicorn",
                "app.main:app",
                "--host",
                host,
                "--port",
                str(port),
                "--no-access-log",
            ]
            with open(logfile, "ab", buffering=0) as log_fp:
                proc = subprocess.Popen(
                    cmd,
                    cwd=ROOT,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=log_fp,
                    stderr=log_fp,
                    start_new_session=True,
                )
            pidfile.write_text(str(proc.pid), encoding="utf-8")
            for _ in range(15):
                time.sleep(0.2)
                pid = read_running_pid(pidfile)
                if pid:
                    break
            if not pid:
                raise SystemExit(f"web 启动失败，请查看日志：{logfile}")
        print(f"web: 运行中 (PID {pid})")
        print(f"本地工作台：http://{host}:{port}")
        print(f"数据与导出目录：{DATA}")
        return

    if action == "foreground":
        cmd = [
            python_bin,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            host,
            "--port",
            str(port),
        ]
        os.execve(python_bin, cmd, env)

    print("web: " + (f"运行中 (PID {pid}) -> http://{host}:{port}" if pid else "已停止"))


if __name__ == "__main__":
    main()
