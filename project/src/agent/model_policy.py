"""Resolve next-generation Gemini model policy, safety guards and promotion gates."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MODELS_CONFIG = PROJECT_ROOT / "config" / "models.yaml"
ENV_MODEL_PROFILE = "NEWS_SCAPE_MODEL_PROFILE"
ENV_MODELS_CONFIG = "NEWS_SCAPE_MODELS_CONFIG"

VALID_PROFILES = ("legacy", "canary", "nextgen")
DEFAULT_FALLBACK_MODEL = "gemini-3.8-flash-low"


@dataclass(frozen=True)
class ResolvedModel:
    """Resolved model assignment for one cognitive role and execution round.

    Attributes:
        role: Logical role identifier from `config/models.yaml`.
        profile: Active rollout profile (`legacy`, `canary`, or `nextgen`).
        model: Selected model identifier.
        batch_size: Recommended batch size for the role, or None when not batched.
        fallbacks: Ordered fallback model identifiers.
        warnings: Non-blocking operational warnings (price cliff, dominated model, unlisted model).
    """

    role: str
    profile: str
    model: str
    batch_size: int | None = None
    fallbacks: tuple[str, ...] = field(default_factory=tuple)
    warnings: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class CrossFamilyCheck:
    """Result of checking whether a QA verifier uses a distinct family from the producer.

    Attributes:
        ok: True when producer and verifier belong to different model families.
        producer_family: Family label of the producing model.
        verifier_family: Family label of the verifying model.
        note: Explanation of the evaluation outcome.
    """

    ok: bool
    producer_family: str
    verifier_family: str
    note: str


@dataclass(frozen=True)
class GateDecision:
    """Outcome of evaluating a candidate model against the promotion gate thresholds.

    Attributes:
        verdict: One of `PROMOTE`, `HOLD`, or `REJECT`.
        passed_checks: Criteria satisfied by the candidate arm.
        failed_checks: Blocking criteria violated by the candidate arm.
        warnings: Non-blocking observations for operator review.
    """

    verdict: str
    passed_checks: tuple[str, ...] = field(default_factory=tuple)
    failed_checks: tuple[str, ...] = field(default_factory=tuple)
    warnings: tuple[str, ...] = field(default_factory=tuple)


def load_model_policy(config_path: Path | None = None) -> dict[str, Any]:
    """Load the model policy manifest from `config/models.yaml`.

    Args:
        config_path: Explicit path to a models YAML file; falls back to
            `NEWS_SCAPE_MODELS_CONFIG` and then `project/config/models.yaml`.

    Returns:
        Parsed policy dictionary. Returns a minimal legacy default if the file is absent.
    """
    env_path = os.environ.get(ENV_MODELS_CONFIG)
    path = config_path or (Path(env_path) if env_path else DEFAULT_MODELS_CONFIG)
    if not path.exists():
        return {
            "version": 1,
            "rollout_mode": "legacy",
            "zero_tool_roles": ["article_processor_v2", "article_processor_v3", "ops_sentinel"],
            "catalog": {},
            "profiles": {
                "legacy": {
                    "roles": {
                        "article_processor_v2": {"model": DEFAULT_FALLBACK_MODEL, "batch_size": 50},
                        "article_processor_v3": {"model": DEFAULT_FALLBACK_MODEL, "batch_size": 50},
                        "ops_sentinel": {"model": DEFAULT_FALLBACK_MODEL},
                    }
                }
            },
            "promotion_gates": {},
        }
    loaded = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(loaded, dict):
        raise ValueError(f"Invalid models policy structure in {path}")
    return loaded


def active_profile(policy: dict[str, Any] | None = None, explicit_profile: str | None = None) -> str:
    """Return the active rollout profile after applying CLI and environment overrides.

    Args:
        policy: Loaded model policy dictionary; loaded from disk when None.
        explicit_profile: Profile passed via CLI flag, taking top precedence.

    Returns:
        Validated profile name (`legacy`, `canary`, or `nextgen`).

    Raises:
        ValueError: If the resolved profile is not declared in the policy.
    """
    cfg = load_model_policy() if policy is None else policy
    raw = explicit_profile or os.environ.get(ENV_MODEL_PROFILE) or cfg.get("rollout_mode") or "legacy"
    prof = str(raw).strip().lower()
    profiles = cfg.get("profiles") or {}
    if prof not in profiles:
        known = ", ".join(sorted(profiles)) or ", ".join(VALID_PROFILES)
        raise ValueError(f"Unknown model profile {prof!r}; expected one of: {known}")
    return prof


def _catalog_entry(model: str, policy: dict[str, Any]) -> dict[str, Any] | None:
    """Return the catalog metadata dict for `model`, or None when unlisted.

    Args:
        model: Model identifier string.
        policy: Loaded model policy dictionary.

    Returns:
        Catalog entry dictionary, or None if not present.
    """
    catalog = policy.get("catalog") or {}
    entry = catalog.get(model)
    return entry if isinstance(entry, dict) else None


def validate_model_for_role(
    model: str,
    role: str,
    policy: dict[str, Any] | None = None,
    *,
    as_of: date | None = None,
) -> list[str]:
    """Check structural invariants for assigning `model` to `role` and return warnings.

    Rejects multi-phase Orchestrator models and any model marked `zero_tool_safe: false`
    on zero-tool single-turn roles. Rejects Claude models on Article Lane production
    roles per ADR-0026.D3.

    Args:
        model: Candidate model identifier.
        role: Target role name.
        policy: Loaded model policy dictionary; loaded from disk when None.
        as_of: Reference date for price-cliff warnings; defaults to today.

    Returns:
        List of non-blocking operational warnings.

    Raises:
        ValueError: If the model violates a hard architectural invariant for the role.
    """
    cfg = load_model_policy() if policy is None else policy
    zero_tool_roles = set(cfg.get("zero_tool_roles") or ())
    entry = _catalog_entry(model, cfg)
    model_lower = model.strip().lower()

    if role in zero_tool_roles:
        if "orchestrator" in model_lower or (entry is not None and entry.get("zero_tool_safe") is False):
            raise ValueError(
                f"Model {model!r} is forbidden for zero-tool single-turn role {role!r}: "
                "Orchestrator models break the turns_per_batch=1 invariant."
            )

    if role.startswith("article_processor") and (
        "claude" in model_lower or (entry is not None and entry.get("status") == "qa_cross_family_only")
    ):
        raise ValueError(
            f"Model {model!r} is not permitted on Article Lane production role {role!r} (ADR-0026.D3)."
        )

    warnings: list[str] = []
    if entry is None:
        warnings.append(f"unlisted_model:{model}")
        return warnings

    status = str(entry.get("status") or "")
    if status == "dominated":
        warnings.append(f"dominated_model:{model}:prefer_gemini_4_hydrogen_or_neon")
    elif status == "specialist_only" and role.startswith("article_processor"):
        warnings.append(f"heavy_specialist_on_bulk:{model}:high_latency_risk")
    elif status == "api_only":
        warnings.append(f"api_only_model:{model}:unavailable_in_agy_cli")

    cliff_raw = entry.get("price_cliff_date")
    if cliff_raw:
        ref = as_of or date.today()
        try:
            cliff = date.fromisoformat(str(cliff_raw))
            days_left = (cliff - ref).days
            if days_left <= 0:
                warnings.append(f"price_cliff_passed:{model}:{cliff_raw}")
            elif days_left <= 45:
                warnings.append(f"price_cliff_upcoming:{model}:{cliff_raw}:{days_left}d")
        except ValueError:
            pass
    return warnings


def resolve_model(
    role: str,
    *,
    runner: str = "agy",
    repair_round: int = 0,
    contract: str = "v2",
    profile: str | None = None,
    explicit_model: str | None = None,
    policy: dict[str, Any] | None = None,
    as_of: date | None = None,
) -> ResolvedModel:
    """Resolve the model, batch size and fallbacks for a cognitive pipeline role.

    Args:
        role: Logical role name (or `article_processor` to expand using `contract`).
        runner: Active runner identifier (`agy`, `openrouter`, `opencode`, `gemini_api`).
        repair_round: Repair pass number (0 for initial pass, 1+ for repair rounds).
        contract: Article Lane contract version (`v2` or `v3`) when `role == 'article_processor'`.
        profile: Explicit profile override (`legacy`, `canary`, `nextgen`).
        explicit_model: Explicit CLI model override, still checked by safety invariants.
        policy: Loaded policy dictionary; loaded from disk when None.
        as_of: Reference date for price-cliff checks.

    Returns:
        ResolvedModel containing the selected model, batch size, fallbacks and warnings.

    Raises:
        ValueError: If the role or profile is unknown or the chosen model fails safety guards.
    """
    cfg = load_model_policy() if policy is None else policy
    prof = active_profile(cfg, explicit_profile=profile)
    effective_role = f"article_processor_{contract}" if role == "article_processor" else role

    roles_map = (cfg.get("profiles") or {}).get(prof, {}).get("roles") or {}
    if effective_role not in roles_map:
        known = ", ".join(sorted(roles_map))
        raise ValueError(f"Unknown model role {effective_role!r} in profile {prof!r}; expected one of: {known}")

    spec = roles_map[effective_role]
    batch_size = int(spec["batch_size"]) if spec.get("batch_size") is not None else None
    fallbacks = tuple(str(x) for x in (spec.get("fallbacks") or ()))

    if explicit_model:
        chosen = explicit_model.strip()
    elif repair_round > 0 and isinstance(spec.get("repair_models"), dict):
        rmap = {int(k): str(v) for k, v in spec["repair_models"].items()}
        chosen = rmap.get(repair_round) or rmap.get(max(rmap)) or str(spec["model"])
    else:
        chosen = str(spec["model"])

    warnings = validate_model_for_role(chosen, effective_role, cfg, as_of=as_of)
    if runner == "agy":
        entry = _catalog_entry(chosen, cfg)
        if entry is not None and entry.get("runner") == "gemini_api":
            warnings.append(f"runner_mismatch:{chosen}:requires_gemini_api_not_agy")

    return ResolvedModel(
        role=effective_role,
        profile=prof,
        model=chosen,
        batch_size=batch_size,
        fallbacks=fallbacks,
        warnings=tuple(warnings),
    )


def verify_cross_family(
    producer_model: str,
    verifier_model: str,
    policy: dict[str, Any] | None = None,
) -> CrossFamilyCheck:
    """Verify whether a QA verifier comes from a distinct model family than the producer.

    Args:
        producer_model: Model identifier that generated the article records.
        verifier_model: Model identifier used for adversarial QA or blind review.
        policy: Loaded policy dictionary; loaded from disk when None.

    Returns:
        CrossFamilyCheck describing family separation.
    """
    cfg = load_model_policy() if policy is None else policy
    p_entry = _catalog_entry(producer_model, cfg)
    v_entry = _catalog_entry(verifier_model, cfg)
    p_fam = str((p_entry or {}).get("family") or producer_model.split("-")[0])
    v_fam = str((v_entry or {}).get("family") or verifier_model.split("-")[0])
    distinct = p_fam != v_fam
    if distinct:
        note = f"Distinct families ({p_fam} vs {v_fam}); reduced self-confirmation bias."
    else:
        note = (
            f"Shared family ({p_fam}); prefer cross-family verifier such as "
            "claude-sonnet-5-5-medium or upgrade verifier to gemini-4-neon-high."
        )
    return CrossFamilyCheck(ok=distinct, producer_family=p_fam, verifier_family=v_fam, note=note)


def estimate_api_cost_usd(
    model: str,
    *,
    input_tokens: int,
    cached_input_tokens: int = 0,
    output_tokens: int = 0,
    thinking_tokens: int = 0,
    thinking_included_in_output: bool = True,
    batch_api: bool = False,
    use_post_cliff_pricing: bool = False,
    policy: dict[str, Any] | None = None,
) -> float | None:
    """Estimate direct Gemini API cost in USD for one run from catalog unit rates.

    Thinking tokens are billed at the output token rate per Google Gemini API pricing.
    Antigravity CLI reports `output_tokens` inclusive of `thinking_tokens`, so
    `thinking_included_in_output` defaults to True to prevent double-counting.

    Args:
        model: Model identifier in `config/models.yaml`.
        input_tokens: Total input tokens (including cached tokens when `cached_input_tokens > 0`).
        cached_input_tokens: Subset of `input_tokens` served from context cache.
        output_tokens: Output tokens reported by the runner.
        thinking_tokens: Reasoning output tokens, billed at the output rate.
        thinking_included_in_output: When True, `output_tokens` already includes `thinking_tokens`.
        batch_api: Apply the 50 percent Batch API discount when True.
        use_post_cliff_pricing: Use post-cliff pricing if declared for the model.
        policy: Loaded policy dictionary; loaded from disk when None.

    Returns:
        Estimated USD cost rounded to 6 decimals, or None if pricing is unavailable.
    """
    cfg = load_model_policy() if policy is None else policy
    entry = _catalog_entry(model, cfg)
    if entry is None:
        return None
    rates = (
        entry.get("pricing_post_cliff_usd_per_1m")
        if use_post_cliff_pricing and entry.get("pricing_post_cliff_usd_per_1m")
        else entry.get("pricing_usd_per_1m")
    )
    if not isinstance(rates, dict):
        return None

    cached = max(0, min(cached_input_tokens, input_tokens))
    uncached = max(0, input_tokens - cached)
    billed_out = (
        max(0, output_tokens)
        if thinking_included_in_output
        else max(0, output_tokens) + max(0, thinking_tokens)
    )
    usd = (
        (uncached / 1_000_000.0) * float(rates.get("input", 0.0))
        + (cached / 1_000_000.0) * float(rates.get("cached_input", rates.get("input", 0.0)))
        + (billed_out / 1_000_000.0) * float(rates.get("output", 0.0))
    )
    if batch_api:
        usd *= 0.5
    return round(usd, 6)


def evaluate_promotion_gate(
    candidate: dict[str, Any],
    baseline: dict[str, Any],
    *,
    conformance: dict[str, Any] | None = None,
    policy: dict[str, Any] | None = None,
) -> GateDecision:
    """Evaluate whether a benchmarked candidate model passes the promotion criteria.

    Args:
        candidate: Summary metrics dict for the candidate arm (`valid_rate`, `missing_rate`,
            `domain_error_rate`, `tokens_per_valid`, `latency_per_article_s`).
        baseline: Summary metrics dict for the baseline arm with the same keys.
        conformance: Optional ADR-0017 D7 gold-set comparison dict (`agree_sn`, `agree_ts`,
            `tic_f1`, `baseline_agree_sn`, `baseline_agree_ts`, `baseline_tic_f1`, `missing_ids`,
            `records_rejected`).
        policy: Loaded policy dictionary; loaded from disk when None.

    Returns:
        GateDecision with verdict `PROMOTE`, `HOLD`, or `REJECT`.
    """
    cfg = load_model_policy() if policy is None else policy
    gates = cfg.get("promotion_gates") or {}
    min_valid = float(gates.get("min_first_pass_valid_rate", 0.90))
    max_missing = float(gates.get("max_missing_ids_rate", 0.02))
    max_err = float(gates.get("max_domain_error_rate", 0.05))
    max_tok_ratio = float(gates.get("max_tokens_per_valid_ratio", 1.35))
    max_lat_ratio = float(gates.get("max_latency_ratio", 1.50))
    margin = float(gates.get("conformance_margin", 0.05))

    passed: list[str] = []
    failed: list[str] = []
    warnings: list[str] = []

    c_valid = float(candidate.get("valid_rate", 0.0))
    if c_valid >= min_valid:
        passed.append(f"first_pass_valid_rate={c_valid:.3f} >= {min_valid:.3f}")
    else:
        failed.append(f"first_pass_valid_rate={c_valid:.3f} < {min_valid:.3f}")

    c_miss = float(candidate.get("missing_rate", 1.0))
    if c_miss <= max_missing:
        passed.append(f"missing_rate={c_miss:.3f} <= {max_missing:.3f}")
    else:
        failed.append(f"missing_rate={c_miss:.3f} > {max_missing:.3f}")

    c_err = float(candidate.get("domain_error_rate", 0.0))
    if c_err <= max_err:
        passed.append(f"domain_error_rate={c_err:.3f} <= {max_err:.3f}")
    else:
        failed.append(f"domain_error_rate={c_err:.3f} > {max_err:.3f}")

    b_tok = float(baseline.get("tokens_per_valid") or 0.0)
    c_tok = float(candidate.get("tokens_per_valid") or 0.0)
    if b_tok > 0 and c_tok > 0:
        tok_ratio = c_tok / b_tok
        if tok_ratio <= max_tok_ratio:
            passed.append(f"tokens_per_valid_ratio={tok_ratio:.2f}x <= {max_tok_ratio:.2f}x")
        else:
            failed.append(f"tokens_per_valid_ratio={tok_ratio:.2f}x > {max_tok_ratio:.2f}x")
    else:
        warnings.append("tokens_per_valid_ratio_unavailable")

    b_lat = float(baseline.get("latency_per_article_s") or 0.0)
    c_lat = float(candidate.get("latency_per_article_s") or 0.0)
    if b_lat > 0 and c_lat > 0:
        lat_ratio = c_lat / b_lat
        if lat_ratio <= max_lat_ratio:
            passed.append(f"latency_ratio={lat_ratio:.2f}x <= {max_lat_ratio:.2f}x")
        else:
            warnings.append(f"latency_ratio={lat_ratio:.2f}x > {max_lat_ratio:.2f}x")

    if conformance is None:
        warnings.append("gold_set_conformance_pending:ADR-0017_D7")
    else:
        if int(conformance.get("records_rejected", 0)) > 0:
            failed.append(f"conformance_rejected={conformance['records_rejected']}")
        if int(conformance.get("missing_ids", 0)) > 0:
            failed.append(f"conformance_missing_ids={conformance['missing_ids']}")
        for metric in ("agree_sn", "agree_ts", "tic_f1"):
            c_val = float(conformance.get(metric, 0.0))
            b_val = float(conformance.get(f"baseline_{metric}", 0.0))
            floor = b_val - margin
            if c_val >= floor:
                passed.append(f"conformance_{metric}={c_val:.3f} >= {floor:.3f}")
            else:
                failed.append(f"conformance_{metric}={c_val:.3f} < {floor:.3f}")

    if failed:
        verdict = "REJECT"
    elif conformance is None:
        verdict = "HOLD"
    else:
        verdict = "PROMOTE"

    return GateDecision(
        verdict=verdict,
        passed_checks=tuple(passed),
        failed_checks=tuple(failed),
        warnings=tuple(warnings),
    )
