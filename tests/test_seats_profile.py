"""Seat profile parser (handoff procedure dogfood)."""
from pathlib import Path

from emux.seats import _parse_simple_seat_yaml, load_profile

ROOT = Path(__file__).resolve().parents[1]
PROFILE = ROOT / "docs" / "seat-profiles" / "hostkey-kai.yaml"


def test_hostkey_profile_parses():
    d = _parse_simple_seat_yaml(PROFILE.read_text())
    assert d["plane"] == "hostkey-e1"
    assert len(d["seats"]) == 2
    assert d["seats"][0]["name"] == "hostkey-kai"
    assert d["seats"][0]["role"] == "chat"
    assert d["seats"][1]["name"] == "hostkey-kai-handoff"
    assert d["seats"][1]["role"] == "build"
    assert "hostkey-kai" in (d["seats"][1].get("do_not_kill") or [])


def test_load_profile_path():
    p = load_profile(PROFILE)
    assert p["seats"][0]["tmux_session"] == "hostkey-kai"
