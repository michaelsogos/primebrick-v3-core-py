"""logger — python mirror of primebrick-v3-core/src/logger.ts.

The shared logging floor for every primebrick python library: environment-
neutral, byte-comparable formatting to the TS reference (measured contract,
fabric-spec logger-format surface). Transport hook + bounded pre-wire
buffer-and-replay exactly as the reference: library diagnostics often fire
before the host booted far enough to wire the transport — they are held and
replayed through the host pipeline at first wiring, in order.
"""
import os
import sys
from datetime import datetime, timezone

PRE_WIRE_BUFFER_CAP = 100

_transport = None
_host_seen = False
_pre_wire_buffer: list[dict] = []


def set_core_log_transport(t) -> None:
    """Install the host transport. First non-null install replays the backlog
    in emission order; null detaches and drops the backlog (test isolation)."""
    global _transport, _host_seen, _pre_wire_buffer
    _transport = t
    if t is None:
        _pre_wire_buffer = []
        return
    if not _host_seen:
        _host_seen = True
        backlog = _pre_wire_buffer
        _pre_wire_buffer = []
        for entry in backlog:
            t(entry)
        return
    _pre_wire_buffer = []


ESC = chr(27)


def _color_enabled() -> bool:
    env = os.environ
    if env.get("FORCE_COLOR") == "1":
        return True
    if "NO_COLOR" in env:
        return False
    try:
        return bool(sys.stdout.isatty())
    except Exception:
        return False


COLOR_ENABLED = _color_enabled()

C = {
    "reset": f"{ESC}[0m",
    "dim": f"{ESC}[2m",
    "gray": f"{ESC}[90m",
    "cyan": f"{ESC}[36m",
    "yellow": f"{ESC}[33m",
    "blue": f"{ESC}[94m",
    "magenta": f"{ESC}[95m",
    "magenta_dark": f"{ESC}[35m",
    "red": f"{ESC}[31m",
}

LEVEL_COLOR = {
    "debug": C["gray"],
    "info": C["cyan"],
    "warn": C["yellow"],
    "error": C["red"],
}


def _paint(code: str, s: str) -> str:
    return f"{code}{s}{C['reset']}" if COLOR_ENABLED else s


TAG_COLUMN_WIDTH = 26


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _ext_json_compact(value) -> str:
    """Compact ext-json serialization for floor meta — the canonical wire
    encoding, single line. Mirrors extJsonStringify for plain structures."""
    import json as _json  # standards-exempt: ext-json — local helper serializing meta for HUMAN log output, never wire traffic; tagged-descriptor wire fidelity belongs to the codec consumers

    def default(o):
        if isinstance(o, (int,)) and abs(o) > 2**53:
            return str(o)
        return str(o)

    return _json.dumps(value, separators=(",", ":"), ensure_ascii=False, default=default)


def default_write(entry: dict, identity: dict | None = None) -> None:
    meta_suffix = ""
    meta = entry.get("meta")
    if meta is not None and len(meta) > 0:
        try:
            meta_suffix = _paint(C["dim"], f" {_ext_json_compact(meta)}")
        except Exception:
            meta_suffix = " [meta unserializable]"
    tag = ""
    if identity and identity.get("service"):
        raw_tag = f"[{identity['service']}{('#' + identity['version']) if identity.get('version') else ''}]"
        tag = (
            _paint(C["magenta"], f"[{identity['service']}")
            + (_paint(C["magenta_dark"], f"#{identity['version']}") if identity.get("version") else "")
            + _paint(C["magenta"], "]")
            + " " * max(0, TAG_COLUMN_WIDTH - len(raw_tag))
        )
    level = entry["level"]
    line = f"{_paint(C['blue'], entry['at'])} {_paint(LEVEL_COLOR[level], level.ljust(5))} {tag}{entry['msg']}{meta_suffix}"
    sink = sys.stderr if level in ("warn", "error") else sys.stdout
    sink.write(line + "\n")
    sink.flush()


def emit(level: str, msg: str, meta: dict | None = None) -> None:
    entry = {"level": level, "msg": msg, "meta": meta, "at": _iso_now()}
    if _transport is not None:
        _transport(entry)
        return
    if not _host_seen:
        _pre_wire_buffer.append(entry)
        if len(_pre_wire_buffer) > PRE_WIRE_BUFFER_CAP:
            _pre_wire_buffer.pop(0)
        return
    default_write(entry)


class _FloorLogger:
    def debug(self, msg: str, meta: dict | None = None) -> None:
        emit("debug", msg, meta)

    def info(self, msg: str, meta: dict | None = None) -> None:
        emit("info", msg, meta)

    def warn(self, msg: str, meta: dict | None = None) -> None:
        emit("warn", msg, meta)

    def error(self, msg: str, meta: dict | None = None) -> None:
        emit("error", msg, meta)


logger = _FloorLogger()


def wire_core_console_transport(identity: dict | None = None) -> None:
    """Wire the core transport to the console floor — host runtimes without
    their own pipeline yet call this once at boot."""
    set_core_log_transport(lambda entry: default_write(entry, identity))
