"""Unit tests for next-generation Gemini model policy, guards and promotion gates."""
from __future__ import annotations

from datetime import date

import pytest

from src.agent.model_policy import (
    ENV_MODEL_PROFILE,
    active_profile,
    estimate_api_cost_usd,
    evaluate_promotion_gate,
    load_model_policy,
    resolve_model,
    validate_model_for_role,
    verify_cross_family,
)


def test_default_profile_stays_legacy_for_backward_compatibility(monkeypatch):
    """Verify default rollout_mode keeps legacy production baseline unchanged."""
    monkeypatch.delenv(ENV_MODEL_PROFILE, raising=False)
    policy = load_model_policy()
    assert active_profile(policy) == "legacy"

    rm = resolve_model("article_processor", runner="agy", repair_round=0, contract="v2", policy=policy)
    assert rm.model == "gemini-3.8-flash-low"
    assert rm.batch_size == 50

    sent = resolve_model("ops_sentinel", runner="agy", policy=policy)
    assert sent.model == "gemini-3.8-flash-low"


def test_nextgen_profile_tiered_routing_and_repair_escalation(monkeypatch):
    """Verify nextgen profile routes roles by tier and escalates repair round 2."""
    monkeypatch.delenv(ENV_MODEL_PROFILE, raising=False)
    policy = load_model_policy()

    r0 = resolve_model("article_processor", repair_round=0, contract="v2", profile="nextgen", policy=policy)
    r1 = resolve_model("article_processor", repair_round=1, contract="v2", profile="nextgen", policy=policy)
    r2 = resolve_model("article_processor", repair_round=2, contract="v2", profile="nextgen", policy=policy)
    assert r0.model == "gemini-4-hydrogen-low"
    assert r0.batch_size == 25
    assert r1.model == "gemini-4-hydrogen-low"
    assert r2.model == "gemini-4-hydrogen-medium"

    v3_r1 = resolve_model("article_processor", repair_round=1, contract="v3", profile="nextgen", policy=policy)
    assert v3_r1.model == "gemini-4-hydrogen-medium"

    assert resolve_model("ops_sentinel", profile="nextgen", policy=policy).model == "gemini-4-hydrogen-medium"
    assert resolve_model("entity_curator", profile="nextgen", policy=policy).model == "gemini-4-hydrogen-high"
    assert resolve_model("market_intel_deep", profile="nextgen", policy=policy).model == "gemini-4-neon-medium"
    assert resolve_model("adversarial_verifier", profile="nextgen", policy=policy).model == "gemini-4-neon-high"


def test_env_override_switches_profile(monkeypatch):
    """Verify NEWS_SCAPE_MODEL_PROFILE overrides config rollout_mode."""
    monkeypatch.setenv(ENV_MODEL_PROFILE, "canary")
    policy = load_model_policy()
    assert active_profile(policy) == "canary"
    assert resolve_model("ops_sentinel", policy=policy).model == "gemini-4-hydrogen-medium"
    assert resolve_model("article_processor", repair_round=0, policy=policy).batch_size == 25


@pytest.mark.parametrize(
    "bad_model",
    ["gemini-pro-orchestrator", "gemini-pro-orchestrator-neon", "gemini-pro-orchestrator-argon"],
)
def test_orchestrator_blocked_on_zero_tool_roles(bad_model):
    """Verify multi-phase Orchestrator models are rejected on zero-tool roles."""
    policy = load_model_policy()
    with pytest.raises(ValueError, match="zero-tool"):
        validate_model_for_role(bad_model, "article_processor_v2", policy)
    with pytest.raises(ValueError, match="zero-tool"):
        validate_model_for_role(bad_model, "ops_sentinel", policy)


def test_claude_blocked_on_article_processor():
    """Verify Claude models remain barred from Article Lane production per ADR-0026.D3."""
    policy = load_model_policy()
    with pytest.raises(ValueError, match="ADR-0026"):
        validate_model_for_role("claude-sonnet-5-5-medium", "article_processor_v2", policy)


def test_price_cliff_and_dominated_model_warnings():
    """Verify operational warnings fire for upcoming 2027 cliff and dominated Argon."""
    policy = load_model_policy()
    w_legacy = validate_model_for_role("gemini-3.8-flash-low", "article_processor_v2", policy, as_of=date(2026, 11, 27))
    assert any("price_cliff_upcoming" in w for w in w_legacy)

    w_passed = validate_model_for_role("gemini-3.8-flash-low", "article_processor_v2", policy, as_of=date(2027, 1, 2))
    assert any("price_cliff_passed" in w for w in w_passed)

    w_argon = validate_model_for_role("gemini-4-argon-low", "article_processor_v2", policy)
    assert any("dominated_model" in w for w in w_argon)


def test_cross_family_qa_verification():
    """Verify cross-family checker distinguishes same-family vs distinct-family QA."""
    policy = load_model_policy()
    same = verify_cross_family("gemini-4-hydrogen-low", "gemini-4-neon-high", policy)
    assert same.ok is False
    assert same.producer_family == "gemini-4"

    distinct = verify_cross_family("gemini-4-hydrogen-low", "claude-sonnet-5-5-medium", policy)
    assert distinct.ok is True
    assert distinct.verifier_family == "claude-5.5"


def test_cost_estimation_respects_cache_cliff_and_thinking_inclusion():
    """Verify USD estimator avoids double-counting agy thinking_tokens and applies discounts."""
    policy = load_model_policy()
    # agy reports output_tokens inclusive of thinking_tokens.
    usd_h4 = estimate_api_cost_usd(
        "gemini-4-hydrogen-low",
        input_tokens=1_000_000,
        cached_input_tokens=200_000,
        output_tokens=400_000,
        thinking_tokens=250_000,
        thinking_included_in_output=True,
        policy=policy,
    )
    # 0.8M * 1.50 + 0.2M * 0.075 + 0.4M * 7.50 = 1.20 + 0.015 + 3.00 = 4.215
    assert usd_h4 == pytest.approx(4.215, abs=1e-5)

    usd_h4_batch = estimate_api_cost_usd(
        "gemini-4-hydrogen-low",
        input_tokens=1_000_000,
        cached_input_tokens=200_000,
        output_tokens=400_000,
        batch_api=True,
        policy=policy,
    )
    assert usd_h4_batch == pytest.approx(2.1075, abs=1e-5)

    usd_38_now = estimate_api_cost_usd(
        "gemini-3.8-flash-low",
        input_tokens=1_000_000,
        output_tokens=300_000,
        use_post_cliff_pricing=False,
        policy=policy,
    )
    usd_38_2027 = estimate_api_cost_usd(
        "gemini-3.8-flash-low",
        input_tokens=1_000_000,
        output_tokens=300_000,
        use_post_cliff_pricing=True,
        policy=policy,
    )
    assert usd_38_2027 == pytest.approx(usd_38_now * 2.0, abs=1e-5)


def test_promotion_gate_verdicts():
    """Verify promotion gate returns HOLD without gold set, PROMOTE with it, REJECT on failure."""
    policy = load_model_policy()
    baseline = {"valid_rate": 0.78, "missing_rate": 0.20, "domain_error_rate": 0.02,
                "tokens_per_valid": 2100.0, "latency_per_article_s": 2.0}
    good_cand = {"valid_rate": 0.98, "missing_rate": 0.01, "domain_error_rate": 0.01,
                 "tokens_per_valid": 2300.0, "latency_per_article_s": 2.1}

    hold = evaluate_promotion_gate(good_cand, baseline, conformance=None, policy=policy)
    assert hold.verdict == "HOLD"
    assert any("gold_set_conformance_pending" in w for w in hold.warnings)

    gold_ok = {
        "records_rejected": 0, "missing_ids": 0,
        "agree_sn": 0.90, "baseline_agree_sn": 0.88,
        "agree_ts": 0.85, "baseline_agree_ts": 0.86,
        "tic_f1": 0.94, "baseline_tic_f1": 0.92,
    }
    promote = evaluate_promotion_gate(good_cand, baseline, conformance=gold_ok, policy=policy)
    assert promote.verdict == "PROMOTE"
    assert not promote.failed_checks

    bad_cand = {**good_cand, "valid_rate": 0.82, "missing_rate": 0.15}
    reject = evaluate_promotion_gate(bad_cand, baseline, conformance=gold_ok, policy=policy)
    assert reject.verdict == "REJECT"
    assert len(reject.failed_checks) >= 2
