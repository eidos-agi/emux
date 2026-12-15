"""Permanent seat profiles — status/prove (handoff procedure dogfood).

See docs/handoff-procedure.md and docs/decisions/0002-seat-roles-and-handoff.md.

This module does NOT spawn or kill sessions. Lifecycle stays in product ensure
scripts until `emux seats ensure` is fully productized. status/prove are safe
read-only management primitives every plane can run.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .server import _live_sessions, _load_registry, _run_tmux

# Optional default profile locations (first existing wins for --profile omit)
_DEFAULT_PROFILE_CANDIDATES = (
    Path.home() / ".config" / "emux" / "seats.yaml",
    Path.home() / ".config" / "emux" / "seat-profiles" / "default.yaml",
)


def _load_yaml_profile(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    try:
        import yaml  # type: ignore

        data = yaml.safe_load(text)
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    # Minimal fallback parser for our simple seat profiles (no nested complexity)
    return _parse_simple_seat_yaml(text)


def _parse_simple_seat_yaml(text: str) -> dict[str, Any]:
    """Tiny subset parser so we do not require PyYAML for dogfood profiles."""
    seats: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    plane = None
    version = None
    in_seats = False
    for raw in text.splitlines():
        line = raw.rstrip()
        if not line or line.lstrip().startswith("#"):
            continue
        if line.startswith("version:"):
            version = line.split(":", 1)[1].strip()
            continue
        if line.startswith("plane:"):
            plane = line.split(":", 1)[1].strip()
            continue
        if line.startswith("seats:"):
            in_seats = True
            continue
        if not in_seats:
            continue
        m = re.match(r"^  - name:\s*(.+)$", line)
        if m:
            if current:
                current.pop("_active_list", None)
                seats.append(current)
            current = {"name": m.group(1).strip().strip('"').strip("'")}
            continue
        if current is None:
            continue
        # list item under a key (do_not_kill / consumers)
        m = re.match(r"^      - (.+)$", line)
        if m and current is not None:
            # attach to last list-valued key started with bare "key:" 
            list_key = current.get("_active_list")
            if list_key:
                current.setdefault(list_key, []).append(
                    m.group(1).strip().strip('"').strip("'")
                )
            continue
        m = re.match(r"^    ([a-z_]+):\s*(.*)$", line)
        if m:
            key, val = m.group(1), m.group(2).strip()
            current.pop("_active_list", None)
            if val == "" or val is None:
                current[key] = []
                current["_active_list"] = key
            elif val.startswith("[") and val.endswith("]"):
                inner = val[1:-1].strip()
                current[key] = [
                    x.strip().strip('"').strip("'") for x in inner.split(",") if x.strip()
                ]
            elif val in ("null", "Null", "~"):
                current[key] = None
            else:
                # strip inline comments
                if "  #" in val:
                    val = val.split("  #", 1)[0].strip()
                current[key] = val.strip('"').strip("'")
    if current:
        current.pop("_active_list", None)
        seats.append(current)
    return {"version": version, "plane": plane, "seats": seats}


def load_profile(path: Path | None = None) -> dict[str, Any]:
    if path is not None:
        if not path.exists():
            raise FileNotFoundError(f"seat profile not found: {path}")
        return _load_yaml_profile(path)
    for cand in _DEFAULT_PROFILE_CANDIDATES:
        if cand.exists():
            return _load_yaml_profile(cand)
    # Built-in: registry entries tagged hostkey/kai as seats if no profile
    reg = _load_registry()
    seats = []
    for name, entry in reg.items():
        tags = entry.get("tags") or []
        if isinstance(tags, str):
            tags = tags.split()
        if any(t in ("kai", "hostkey", "builder", "chat", "handoff") for t in tags):
            role = "build" if any(t in ("builder", "handoff", "build") for t in tags) else "chat"
            seats.append(
                {
                    "name": name,
                    "role": role,
                    "tmux_session": entry.get("session") or name,
                    "cwd": entry.get("cwd"),
                }
            )
    return {"version": 0, "plane": "registry-inferred", "seats": seats}


def seat_status_rows(profile: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    profile = profile or load_profile()
    live = {s["name"] for s in _live_sessions()}
    reg = _load_registry()
    rows = []
    for seat in profile.get("seats") or []:
        name = seat.get("name") or ""
        session = seat.get("tmux_session") or name
        registered = name in reg
        is_live = session in live
        stale = registered and not is_live
        rows.append(
            {
                "name": name,
                "role": seat.get("role") or "?",
                "session": session,
                "live": is_live,
                "registered": registered,
                "stale": stale,
                "cwd": seat.get("cwd") or (reg.get(name) or {}).get("cwd"),
                "linear": seat.get("linear"),
            }
        )
    return rows


def format_status(rows: list[dict[str, Any]], *, plane: str | None = None) -> str:
    lines = []
    if plane:
        lines.append(f"plane: {plane}")
    lines.append(f"{'name':<24} {'role':<8} {'live':<5} {'reg':<5} {'stale':<5} session")
    lines.append("-" * 72)
    for r in rows:
        lines.append(
            f"{r['name']:<24} {str(r['role']):<8} "
            f"{'yes' if r['live'] else 'no':<5} "
            f"{'yes' if r['registered'] else 'no':<5} "
            f"{'YES' if r['stale'] else 'no':<5} "
            f"{r['session']}"
        )
    return "\n".join(lines)


def prove_seats(profile: dict[str, Any] | None = None) -> tuple[bool, list[str]]:
    """Capture each live seat; fail if any profiled seat is missing or uncapturable."""
    profile = profile or load_profile()
    rows = seat_status_rows(profile)
    logs: list[str] = []
    ok = True
    for r in rows:
        name = r["name"]
        session = r["session"]
        if not r["live"]:
            logs.append(f"FAIL {name}: not live")
            ok = False
            continue
        if r["stale"]:
            logs.append(f"FAIL {name}: registered STALE")
            ok = False
            continue
        try:
            # Sync capture via tmux (session id preferred; registry name == session in profiles)
            code, out, err = _run_tmux(
                ["capture-pane", "-t", session, "-p", "-S", "-30"],
            )
            if code != 0:
                logs.append(f"FAIL {name}: capture exit={code} {err[:120]}")
                ok = False
                continue
            content = out or ""
            logs.append(f"ok   {name}: capture {len(content)} bytes")
        except Exception as e:
            logs.append(f"FAIL {name}: capture exception {e}")
            ok = False
    # concurrent still-live
    for r in seat_status_rows(profile):
        if not r["live"]:
            logs.append(f"FAIL {r['name']}: died during prove")
            ok = False
    if ok:
        logs.append("PROVE_OK")
    return ok, logs
