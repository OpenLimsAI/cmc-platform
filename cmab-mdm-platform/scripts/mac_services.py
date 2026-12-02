"""Mac-only native frontend/backend control; never migrates or seeds databases."""

import argparse
import json
import os
import plistlib
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
from urllib.request import ProxyHandler, build_opener

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / ".local/mac"
CONFIG = STATE / "backend-env.json"
PYTHON = ROOT / "backend/.venv/bin/python"
PREFIX = "com.qingcheng.cmab-mdm"
PORTS = {"backend": 18000, "frontend": 15173}


def command(args, check=True):
    result = subprocess.run(args, capture_output=True, text=True)
    if check and result.returncode:
        # Captured output may contain configuration. Keep it out of the terminal.
        raise RuntimeError(f"Command failed: {Path(str(args[0])).name}; exit {result.returncode}")
    return result


def local_url(value, source_host, source_port, target_port):
    url = urlsplit(value)
    if url.hostname != source_host or (url.port or source_port) != source_port:
        raise ValueError("Unexpected container connection target; configuration was not saved")
    credentials = url.netloc.rsplit("@", 1)[0] + "@" if "@" in url.netloc else ""
    return urlunsplit(url._replace(netloc=f"{credentials}127.0.0.1:{target_port}"))


def validate_config(config):
    for key in ("DATABASE_URL", "DATABASE_URL_SYNC"):
        url = urlsplit(config[key])
        if (url.hostname, url.port, url.path) != ("127.0.0.1", 15432, "/cmab_mdm"):
            raise ValueError("Mac application must target the registered local cmab_mdm database")
    redis = urlsplit(config["REDIS_URL"])
    if (redis.hostname, redis.port, redis.path) != ("127.0.0.1", 16379, "/0"):
        raise ValueError("Mac application must target the registered local Redis database 0")


def load_config():
    if CONFIG.stat().st_mode & 0o077:
        raise ValueError("Private Mac configuration must have permissions 600")
    config = json.loads(CONFIG.read_text())
    validate_config(config)
    return config


def prepare():
    if CONFIG.exists():
        load_config()
        print("Existing private Mac configuration validated; preserved")
        return
    inspected = json.loads(command(["docker", "inspect", "cmab-mdm-backend"]).stdout)[0]
    source = next((m["Source"] for m in inspected["Mounts"] if m["Destination"] == "/app"), "")
    if Path(source) != ROOT / "backend" or not inspected["State"]["Running"]:
        raise ValueError("Expected running backend container bound to this checkout")
    # Export effective settings, including .env defaults, without printing secrets.
    export = (
        "import json,os; from app.core.config import settings; "
        "d={k:(v.get_secret_value() if hasattr(v,'get_secret_value') else v) "
        "for k,v in dict(settings).items() if v is not None}; "
        "d.update({k:v for k,v in os.environ.items() if k.startswith('POSTGRES_')}); "
        "print(json.dumps(d))"
    )
    config = json.loads(command(["docker", "exec", "cmab-mdm-backend", "python", "-c", export]).stdout)
    for key in ("DATABASE_URL", "DATABASE_URL_SYNC"):
        config[key] = local_url(config[key], "postgres", 5432, 15432)
    config["REDIS_URL"] = local_url(config["REDIS_URL"], "redis", 6379, 16379)
    # Translate only files actually mounted by the original container.
    for key in ("JWT_PRIVATE_KEY_PATH", "JWT_PUBLIC_KEY_PATH"):
        if not config.get(key):
            continue
        original = Path(config[key])
        mounts = sorted(inspected["Mounts"], key=lambda m: len(m["Destination"]), reverse=True)
        for mount in mounts:
            destination = Path(mount["Destination"])
            if original.is_relative_to(destination):
                config[key] = str(Path(mount["Source"]) / original.relative_to(destination))
                break
        if not Path(config[key]).is_file():
            raise ValueError("Signing key is unavailable on the Mac; configuration was not saved")
    validate_config(config)
    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    STATE.chmod(0o700)
    fd = os.open(CONFIG, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as handle:
        json.dump(config, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    print("Effective backend settings saved privately; only local connection/file paths translated")


def backend_environment():
    environment = os.environ.copy()
    environment["MDM_ENV_FILE"] = ""
    for key, value in load_config().items():
        environment[key] = str(value).lower() if isinstance(value, bool) else str(value)
    return environment


def definition(name):
    node = shutil.which("node")
    if name == "backend":
        program = [str(PYTHON), str(Path(__file__).resolve()), "serve-backend"]
    else:
        if not node:
            raise ValueError("Node.js is not installed")
        program = [node, str(ROOT / "frontend/node_modules/vite/bin/vite.js"),
                   "--host", "127.0.0.1", "--port", "15173", "--strictPort"]
    return {
        "Label": f"{PREFIX}.{name}", "ProgramArguments": program,
        "WorkingDirectory": str(ROOT / name), "RunAtLoad": True, "KeepAlive": True,
        "ThrottleInterval": 10,
        "EnvironmentVariables": {"LANG": "en_US.UTF-8", "PATH": "/opt/homebrew/bin:/usr/bin:/bin",
                                 "VITE_API_BASE_URL": "http://127.0.0.1:18000"},
        "StandardOutPath": str(STATE / "logs" / f"{name}.out.log"),
        "StandardErrorPath": str(STATE / "logs" / f"{name}.err.log"),
    }


def loaded(name):
    return command(["launchctl", "print", f"gui/{os.getuid()}/{PREFIX}.{name}"], check=False)


def check_owner(name):
    path = Path.home() / "Library/LaunchAgents" / f"{PREFIX}.{name}.plist"
    if path.exists():
        existing = plistlib.loads(path.read_bytes())
        if existing.get("WorkingDirectory") != str(ROOT / name) or existing.get("Label") != f"{PREFIX}.{name}":
            raise ValueError("Existing LaunchAgent belongs to another checkout; refusing to replace it")
    return path


def stop(names):
    for name in names:
        check_owner(name)
        if loaded(name).returncode == 0:
            command(["launchctl", "bootout", f"gui/{os.getuid()}/{PREFIX}.{name}"])
            for _ in range(100):
                if loaded(name).returncode:
                    break
                time.sleep(0.1)
            else:
                raise RuntimeError(f"{name} is still stopping")
            for _ in range(100):
                with socket.socket() as sock:
                    sock.settimeout(0.2)
                    if sock.connect_ex(("127.0.0.1", PORTS[name])) != 0:
                        break
                time.sleep(0.1)
            else:
                raise RuntimeError(f"{name} port has not been released")
        print(f"{name}: stopped; database/Redis untouched")


def start(names):
    load_config()
    for path in (PYTHON, ROOT / "frontend/node_modules/vite/bin/vite.js"):
        if not path.exists():
            raise ValueError("Install native backend/frontend dependencies before starting")
    for container, port in (("cmab-mdm-postgres", "5432/tcp"), ("cmab-mdm-redis", "6379/tcp")):
        state = json.loads(command(["docker", "inspect", container]).stdout)[0]
        expected = "15432" if container.endswith("postgres") else "16379"
        bindings = state["NetworkSettings"]["Ports"].get(port) or []
        if not state["State"]["Running"] or not any(b["HostPort"] == expected for b in bindings):
            raise ValueError("Existing database/Redis container or registered port is unavailable")
    # Preflight every selected service before writing or starting either one.
    definitions = {name: definition(name) for name in names}
    for name in names:
        check_owner(name)
        if loaded(name).returncode:
            with socket.socket() as sock:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                try:
                    sock.bind(("127.0.0.1", PORTS[name]))
                except OSError as exc:
                    raise ValueError(f"Port {PORTS[name]} is occupied; no process was replaced") from exc
    (STATE / "logs").mkdir(parents=True, exist_ok=True, mode=0o700)
    started = []
    try:
        for name in names:
            if loaded(name).returncode == 0:
                print(f"{name}: already loaded")
                continue
            path = check_owner(name)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(plistlib.dumps(definitions[name]))
            path.chmod(0o600)
            command(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(path)])
            started.append(name)
            print(f"{name}: started on 127.0.0.1:{PORTS[name]}")
        opener = build_opener(ProxyHandler({}))
        for name in names:
            endpoint = "/api/v1/health" if name == "backend" else "/mdm/"
            for _ in range(60):
                try:
                    with opener.open(f"http://127.0.0.1:{PORTS[name]}{endpoint}", timeout=1) as response:
                        if response.status == 200:
                            break
                except OSError:
                    pass
                time.sleep(0.25)
            else:
                raise RuntimeError(f"{name} did not become ready; inspect private .local/mac/logs")
    except Exception:
        stop(started)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "start", "stop", "restart", "status", "serve-backend", "exec"))
    parser.add_argument("--only", choices=tuple(PORTS))
    args, extra = parser.parse_known_args()
    if extra and args.action != "exec":
        parser.error("Unexpected command arguments")
    if sys.platform != "darwin":
        parser.error("This helper controls Mac services only")
    names = [args.only] if args.only else list(PORTS)
    try:
        if args.action == "prepare":
            prepare()
        elif args.action == "serve-backend":
            os.chdir(ROOT / "backend")
            os.execve(PYTHON, [str(PYTHON), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
                              "--port", "18000", "--reload", "--reload-dir", str(ROOT / "backend/app"),
                              "--proxy-headers", "--forwarded-allow-ips=127.0.0.1"], backend_environment())
        elif args.action == "exec":
            program = extra[1:] if extra[:1] == ["--"] else extra
            if not program:
                parser.error("exec requires a command after --")
            os.chdir(ROOT / "backend")
            os.execvpe(program[0], program, backend_environment())
        elif args.action == "status":
            for name in names:
                result = loaded(name)
                details = [line.strip() for line in result.stdout.splitlines()
                           if line.strip().startswith(("state =", "pid =", "last exit code ="))]
                details = list(dict.fromkeys(details))[:3]
                print(f"{name}: {', '.join(details) if details else 'not loaded'}")
        else:
            if args.action in ("stop", "restart"):
                stop(names)
            if args.action in ("start", "restart"):
                start(names)
    except (OSError, ValueError, RuntimeError, KeyError) as exc:
        # Validation errors deliberately omit secrets; subprocess errors are sanitized above.
        print(f"Mac service operation failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
