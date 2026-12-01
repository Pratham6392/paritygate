"""Start, stop and inspect the local ParityGate stack.

Usage
  python -m tools.devctl up [SERVICE ...]       start (all by default), wait for health
  python -m tools.devctl down [SERVICE ...]     stop
  python -m tools.devctl restart SERVICE ...    stop + start (e.g. after rebuilding v2)
  python -m tools.devctl status                 one line per service
  python -m tools.devctl logs SERVICE [-n N]    tail a service log

Services: mock_upstream, v1, v2, proxy. Ports come from PARITYGATE_*_PORT.
Processes run detached; pids live in .run/pids, logs in .run/logs.
"""

from __future__ import annotations

import argparse
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parent.parent
RUN_DIR = ROOT / ".run"
PID_DIR, LOG_DIR = RUN_DIR / "pids", RUN_DIR / "logs"
V2_BINARY = ROOT / "v2_rust" / "target" / "release" / "paritygate-v2"
HOST = "127.0.0.1"
HEALTH_PATH = "/healthz"
HEALTH_TIMEOUT_S = 20.0
HEALTH_POLL_S = 0.2
STOP_GRACE_S = 5.0
LOG_TAIL_DEFAULT = 40


@dataclass(frozen=True)
class Service:
    name: str
    port_env: str
    default_port: int
    command: Callable[[int], list[str]]

    @property
    def port(self) -> int:
        return int(os.environ.get(self.port_env, self.default_port))

    @property
    def url(self) -> str:
        return f"http://{HOST}:{self.port}"

    @property
    def pid_file(self) -> Path:
        return PID_DIR / f"{self.name}.pid"

    @property
    def log_file(self) -> Path:
        return LOG_DIR / f"{self.name}.log"


def _uvicorn(app: str) -> Callable[[int], list[str]]:
    return lambda port: [
        sys.executable, "-m", "uvicorn", app, "--host", HOST, "--port", str(port), "--log-level", "warning",
    ]


SERVICES = {
    service.name: service
    for service in (
        Service("mock_upstream", "PARITYGATE_MOCK_PORT", 8003, _uvicorn("mock_upstream.app:app")),
        Service("v1", "PARITYGATE_V1_PORT", 8001, _uvicorn("v1_python.app:app")),
        Service("v2", "PARITYGATE_V2_PORT", 8002, lambda port: [str(V2_BINARY)]),
        Service("proxy", "PARITYGATE_PROXY_PORT", 8000, _uvicorn("proxy.app:app")),
    )
}
START_ORDER = ("mock_upstream", "v1", "v2", "proxy")


class DevctlError(RuntimeError):
    pass


# ---------------------------------------------------------------- process helpers


def _child_env() -> dict[str, str]:
    """Wire the services to each other. Explicit env vars always win."""
    env = dict(os.environ)
    env.setdefault("PARITYGATE_UPSTREAM_URL", SERVICES["mock_upstream"].url)
    env.setdefault("PARITYGATE_V1_URL", SERVICES["v1"].url)
    env.setdefault("PARITYGATE_V2_URL", SERVICES["v2"].url)
    env.setdefault("PARITYGATE_V2_PORT", str(SERVICES["v2"].port))
    env.setdefault("PYTHONPATH", str(ROOT))
    return env


def _read_pid(service: Service) -> int | None:
    try:
        return int(service.pid_file.read_text().strip())
    except (FileNotFoundError, ValueError):
        return None


def _is_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _is_healthy(service: Service) -> bool:
    try:
        with urllib.request.urlopen(service.url + HEALTH_PATH, timeout=1) as response:
            return response.status == 200
    except (urllib.error.URLError, OSError):
        return False


def _port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        return sock.connect_ex((HOST, port)) == 0


def _tail(path: Path, lines: int) -> str:
    if not path.exists():
        return "(no log yet)"
    return "\n".join(path.read_text(errors="replace").splitlines()[-lines:])


# ---------------------------------------------------------------- commands


def start(service: Service) -> None:
    pid = _read_pid(service)
    if pid and _is_alive(pid):
        print(f"  {service.name:<14} already running (pid {pid})")
        return
    if _port_in_use(service.port):
        raise DevctlError(f"{service.name}: port {service.port} is already in use by another process")
    if service.name == "v2" and not V2_BINARY.exists():
        raise DevctlError("v2: binary not built yet — run `make build-v2` first")

    PID_DIR.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    with service.log_file.open("ab") as log:
        process = subprocess.Popen(
            service.command(service.port), cwd=ROOT, env=_child_env(),
            stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
        )
    service.pid_file.write_text(str(process.pid))
    _wait_healthy(service, process)
    print(f"  {service.name:<14} up   {service.url}  (pid {process.pid})")


def _wait_healthy(service: Service, process: subprocess.Popen[bytes]) -> None:
    deadline = time.monotonic() + HEALTH_TIMEOUT_S
    while time.monotonic() < deadline:
        if process.poll() is not None:
            service.pid_file.unlink(missing_ok=True)
            raise DevctlError(f"{service.name} exited during startup:\n{_tail(service.log_file, 15)}")
        if _is_healthy(service):
            return
        time.sleep(HEALTH_POLL_S)
    raise DevctlError(f"{service.name} not healthy after {HEALTH_TIMEOUT_S:.0f}s; see {service.log_file}")


def stop(service: Service) -> None:
    pid = _read_pid(service)
    if not pid or not _is_alive(pid):
        service.pid_file.unlink(missing_ok=True)
        print(f"  {service.name:<14} not running")
        return
    os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + STOP_GRACE_S
    while _is_alive(pid) and time.monotonic() < deadline:
        time.sleep(HEALTH_POLL_S)
    if _is_alive(pid):
        os.kill(pid, signal.SIGKILL)
    service.pid_file.unlink(missing_ok=True)
    print(f"  {service.name:<14} stopped")


def status() -> None:
    for name in START_ORDER:
        service = SERVICES[name]
        pid = _read_pid(service)
        alive = bool(pid and _is_alive(pid))
        health = "healthy" if _is_healthy(service) else "unhealthy"
        state = f"running pid {pid}, {health}" if alive else ("port taken by another process" if _port_in_use(service.port) else "stopped")
        print(f"  {name:<14} {service.url:<24} {state}")


def _select(names: list[str], default: tuple[str, ...]) -> list[Service]:
    unknown = [name for name in names if name not in SERVICES]
    if unknown:
        raise DevctlError(f"unknown service(s): {', '.join(unknown)}; choose from {', '.join(START_ORDER)}")
    chosen = names or list(default)
    return [SERVICES[name] for name in START_ORDER if name in chosen]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("up", "down", "restart", "status", "logs"))
    parser.add_argument("services", nargs="*")
    parser.add_argument("-n", "--lines", type=int, default=LOG_TAIL_DEFAULT)
    args = parser.parse_args(argv)
    try:
        if args.command == "status":
            status()
        elif args.command == "logs":
            for service in _select(args.services, START_ORDER):
                print(f"==> {service.log_file.relative_to(ROOT)} <==\n{_tail(service.log_file, args.lines)}")
        elif args.command == "up":
            for service in _select(args.services, START_ORDER):
                start(service)
        elif args.command == "down":
            for service in reversed(_select(args.services, START_ORDER)):
                stop(service)
        else:  # restart
            if not args.services:
                raise DevctlError("restart needs at least one service name")
            for service in _select(args.services, ()):
                stop(service)
                start(service)
    except DevctlError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
