"""Unit tests for US-062: 3-provider failover, parked-wave provider switch, sentinel fallback, and agy v1.6.0 marker."""
from __future__ import annotations

from pathlib import Path

from src.agent.agy_runner import build_sandbox_profile
from src.ops import breakers as br
from src.ops import commands, sentinel
from src.ops.config import load_config, resolve_paths
from src.ops.daemon import OpsDaemon
from src.ops.order import PROVIDERS, StandingOrder, extend, load_order, save_order
from src.ops.store import OpsStore


def test_build_sandbox_profile_propagates_unified_session_marker(tmp_path: Path, monkeypatch):
    """Verify build_sandbox_profile copies the agy v1.6+ unified-session marker when present on host."""
    fake_home = tmp_path / "host_home"
    marker = fake_home / ".gemini" / "antigravity-unified-session"
    marker.parent.mkdir(parents=True)
    marker.write_bytes(b"")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))

    profile_dir = tmp_path / "worker_profile"
    build_sandbox_profile(profile_dir, "# CORE")
    assert (profile_dir / ".gemini" / "antigravity-unified-session").exists()


def test_providers_include_opencode_and_commands_accept_it(tmp_path: Path):
    """Verify PROVIDERS ranks agy -> opencode -> openrouter and commands accept opencode."""
    assert PROVIDERS == ("agy", "opencode", "openrouter")
    cfg = load_config()
    paths = resolve_paths(tmp_path / "data")
    paths.data_dir.mkdir(parents=True, exist_ok=True)
    store = OpsStore(paths.ops_db, log_dir=paths.log_dir)
    save_order(paths.standing_order, extend(StandingOrder(level="L1", provider="agy"), 7, 30))

    class _Ctl:
        def __init__(self):
            self.store = store
            self.paths = paths
            self.cfg = cfg
            self.breakers = br.Breakers(store, cfg["breaker"])

    ctl = _Ctl()
    reply = commands.execute("/provider opencode confirm", ctl)
    assert "opencode" in reply.text
    assert load_order(paths.standing_order).provider == "opencode"

    ctl.breakers.record("opencode", br.QUOTA)
    assert not ctl.breakers.allow("opencode")[0]
    reset_reply = commands.execute("/reset opencode", ctl)
    assert "opencode" in reset_reply.text
    assert ctl.breakers.allow("opencode")[0]


def test_daemon_fallback_chain_and_parked_wave_provider_switch(tmp_path: Path, monkeypatch):
    """Verify OpsDaemon walks agy -> opencode -> openrouter and rebinds parked waves on retry."""
    cfg = load_config()
    paths = resolve_paths(tmp_path / "data")
    paths.data_dir.mkdir(parents=True, exist_ok=True)
    save_order(
        paths.standing_order,
        extend(StandingOrder(level="L1", provider="agy", failover="auto"), 7, 30),
    )
    daemon = OpsDaemon(cfg, paths, {})

    daemon.breakers.record("agy", br.AUTH)
    assert daemon._pick_fallback_provider("agy") == "opencode"
    daemon.breakers.record("opencode", br.QUOTA)
    assert daemon._pick_fallback_provider("agy") == "openrouter"

    # Reset opencode and verify retry rebinds a PARKED agy wave to opencode.
    daemon.breakers.reset("opencode")
    daemon.store.upsert_wave(
        "W12171140",
        status="PARKED",
        target_date="2026-12-16",
        provider="agy",
        attempt=3,
        resume_on_breaker=1,
    )
    started: list = []
    from src.ops import dbos_flow

    monkeypatch.setattr(dbos_flow, "start_wave", lambda spec: started.append(spec))
    msg = daemon._retry_wave_locked("W12171140")
    assert "opencode" in msg
    assert len(started) == 1 and started[0].provider == "opencode"
    assert daemon.store.wave("W12171140")["provider"] == "opencode"


def test_sentinel_allows_opencode_and_falls_back_when_agy_fails(monkeypatch):
    """Verify ops-sentinel accepts opencode commands and falls back to call_opencode on agy error."""
    diag = sentinel.parse_diagnosis(
        '{"chan_doan":"agy loi","nguyen_nhan":["auth"],"lenh_de_xuat":"/provider opencode","ly_do":"chuyen"}',
        "W12171140",
    )
    assert diag.command == "/provider opencode"

    monkeypatch.setattr(sentinel, "call_agy", lambda prompt, timeout_s=240: (_ for _ in ()).throw(RuntimeError("auth")))
    monkeypatch.setattr(sentinel, "call_opencode", lambda prompt, timeout_s=240: '{"chan_doan":"ok"}')
    assert sentinel.call_sentinel("ctx") == '{"chan_doan":"ok"}'


def test_breaker_classifies_opencode_free_usage_limit_as_quota_and_sentinel_prefers_opencode(
    tmp_path: Path, monkeypatch
):
    """Verify breaker maps OpenCode free-tier limit to QUOTA and sentinel respects primary_provider."""
    err = "Free usage limit reached. Connect a provider or subscribe to OpenCode Go to keep going."
    assert br.classify(err) == br.QUOTA
    assert br.classify_batch("FATAL", err) == br.QUOTA

    called: list[str] = []
    monkeypatch.setattr(sentinel, "call_opencode", lambda prompt, timeout_s=240: (called.append("opencode"), '{"chan_doan":"oc"}')[1])
    monkeypatch.setattr(sentinel, "call_agy", lambda prompt, timeout_s=240: (called.append("agy"), '{"chan_doan":"agy"}')[1])
    assert sentinel.call_sentinel("ctx", primary_provider="opencode") == '{"chan_doan":"oc"}'
    assert called == ["opencode"]

    from src.ops.wave_flow import WaveSteps

    cfg = load_config()
    paths = resolve_paths(tmp_path / "data2")
    paths.data_dir.mkdir(parents=True, exist_ok=True)
    store = OpsStore(paths.ops_db, log_dir=paths.log_dir)
    task_dir = tmp_path / "tasks"
    out_dir = tmp_path / "out"
    task_dir.mkdir()
    out_dir.mkdir()
    (task_dir / "wave_W12220049.json").write_text('{"wave":"W12220049"}', encoding="utf-8")
    store.upsert_wave("W12220049", status="PARKED", target_date="2026-12-19", provider="opencode")
    steps = WaveSteps(store, cfg, paths, task_dir=task_dir, out_dir=out_dir)
    steps.salvage_parked_wave("W12220049", reason="test", refund_attempts=False)
    assert not (task_dir / "wave_W12220049.json").exists()
    assert (task_dir / "_cancelled" / "wave_W12220049.json").exists()
