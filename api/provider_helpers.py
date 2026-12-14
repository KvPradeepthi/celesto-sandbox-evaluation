import os
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx

DEFAULT_CELESTO_BASE_URL = os.getenv("CELESTO_BASE_URL", "https://api.celesto.ai")
# Verified Micro tier rate from live smoke test deduction ($0.000020833 / ~3s = ~$0.025/hr)
MICRO_HOURLY_RATE_USD = Decimal("0.025")


class ProviderVerificationError(RuntimeError):
    """Raised when provider billing or computer listing API verification fails."""


def query_usage_overview(
    api_key: str, base_url: str | None = None
) -> dict[str, Any]:
    """Query official Celesto Cloud billing API; raise ProviderVerificationError on failure."""
    if not api_key:
        raise ProviderVerificationError("CELESTO_API_KEY is missing for billing verification.")
    target_url = base_url or os.getenv("CELESTO_BASE_URL", DEFAULT_CELESTO_BASE_URL)
    headers = {"Authorization": f"Bearer {api_key}"}
    try:
        with httpx.Client(base_url=target_url, timeout=15) as client:
            resp = client.get("/v1/billing/usage-overview", headers=headers)
    except Exception as exc:
        raise ProviderVerificationError(
            f"Network error querying /v1/billing/usage-overview: {exc}"
        ) from exc

    if resp.status_code != 200:
        raise ProviderVerificationError(
            f"Billing API returned HTTP {resp.status_code}: {resp.text[:300]}"
        )

    try:
        data = resp.json()
    except Exception as exc:
        raise ProviderVerificationError(f"Invalid JSON from billing API: {exc}") from exc

    if not isinstance(data, dict):
        raise ProviderVerificationError("Unexpected non-object payload from billing API.")
    if "error" in data:
        raise ProviderVerificationError(f"Billing API returned error payload: {data['error']}")
    return data


def list_active_computers(
    api_key: str, base_url: str | None = None
) -> list[dict[str, Any]]:
    """Query active computers via GET /v1/computers.

    Strictly requires HTTP 200 and valid JSON payload containing 'computers'.
    Never silently returns an empty list on API or network failures.
    """
    if not api_key:
        raise ProviderVerificationError("CELESTO_API_KEY is missing for computer verification.")
    target_url = base_url or os.getenv("CELESTO_BASE_URL", DEFAULT_CELESTO_BASE_URL)
    headers = {"Authorization": f"Bearer {api_key}"}
    try:
        with httpx.Client(base_url=target_url, timeout=15) as client:
            resp = client.get("/v1/computers", headers=headers)
    except Exception as exc:
        raise ProviderVerificationError(
            f"Network error querying /v1/computers: {exc}"
        ) from exc

    if resp.status_code != 200:
        raise ProviderVerificationError(
            f"Computers API returned HTTP {resp.status_code}: {resp.text[:300]}"
        )

    try:
        data = resp.json()
    except Exception as exc:
        raise ProviderVerificationError(f"Invalid JSON from computers API: {exc}") from exc

    if not isinstance(data, dict) or "computers" not in data or not isinstance(data["computers"], list):
        raise ProviderVerificationError("Malformed response from /v1/computers: missing 'computers' list.")
    return data["computers"]


def verify_computer_absent(
    api_key: str,
    computer_id: str,
    base_url: str | None = None,
) -> tuple[bool, str | None]:
    """Verify via provider API that computer_id is no longer active.

    Returns (True, None) only when HTTP 200 confirms computer_id is absent.
    Returns (False, reason) if still listed OR if verification API fails.
    """
    if not computer_id or computer_id == "mock":
        return False, f"Cannot verify absence for invalid/mock computer_id={computer_id!r}"

    try:
        active = list_active_computers(api_key, base_url=base_url)
    except ProviderVerificationError as exc:
        return False, str(exc)

    lingering = [c for c in active if c.get("id") == computer_id]
    if lingering:
        return False, f"Computer {computer_id} is still listed in /v1/computers"
    return True, None


def extract_micro_checkpointed_seconds(usage_payload: dict[str, Any]) -> int | None:
    """Extract provider-reported checkpointed_seconds for Micro tier if present."""
    direct = usage_payload.get("checkpointed_seconds")
    if isinstance(direct, int) and not isinstance(direct, bool):
        return direct
    usage_by_size = usage_payload.get("usage_by_size")
    if not isinstance(usage_by_size, list):
        return None
    for item in usage_by_size:
        if isinstance(item, dict) and item.get("size_id") == "micro":
            val = item.get("checkpointed_seconds")
            if isinstance(val, int) and not isinstance(val, bool):
                return val
    return None


def sanitize_billing_snapshot(payload: dict[str, Any]) -> dict[str, Any]:
    """Preserve all raw, non-sensitive provider billing fields without inference."""
    sensitive_markers = ("secret", "token", "password", "api_key", "authorization")
    sanitized: dict[str, Any] = {}
    for key, val in payload.items():
        if any(m in str(key).lower() for m in sensitive_markers):
            continue
        sanitized[key] = val

    ckpt = extract_micro_checkpointed_seconds(payload)
    sanitized["checkpointed_seconds"] = ckpt if ckpt is not None else "unavailable"
    return sanitized


def parse_credit_decimal(raw: Any, field_name: str = "trial_credit_remaining_usd") -> Decimal:
    """Validate and parse a credit USD value into a finite Decimal.

    Rejects missing, null, boolean, empty, non-numeric, NaN, and infinite values.
    """
    if raw is None or isinstance(raw, bool) or str(raw).strip() == "":
        raise ProviderVerificationError(
            f"Provider billing response missing or invalid {field_name!r}."
        )
    try:
        dec = Decimal(str(raw).strip())
    except (InvalidOperation, ValueError) as exc:
        raise ProviderVerificationError(f"Invalid credit decimal format: {exc}") from exc

    if not dec.is_finite():
        raise ProviderVerificationError(
            f"Non-finite credit decimal value in provider billing payload for {field_name!r}."
        )
    return dec


def validate_billing_preflight(
    billing_pre: dict[str, Any],
    required_slots: int = 1,
) -> Decimal:
    """Strictly validate pre-execution provider billing and quota fields before VM provisioning.

    Requires 'available' == True, valid finite 'trial_credit_remaining_usd' > 0,
    and sufficient remaining concurrency slots.
    """
    if not isinstance(billing_pre, dict) or "error" in billing_pre:
        raise ProviderVerificationError("Invalid preflight billing response.")

    if billing_pre.get("available") is not True:
        raise ProviderVerificationError(
            f"Celesto Cloud account is not available for provisioning (available={billing_pre.get('available')!r})."
        )

    credit_dec = parse_credit_decimal(
        billing_pre.get("trial_credit_remaining_usd"),
        field_name="trial_credit_remaining_usd",
    )
    if credit_dec <= Decimal("0"):
        raise ProviderVerificationError(
            f"Celesto Cloud account has non-positive trial credit balance: {credit_dec} USD."
        )

    running_cnt = billing_pre.get("running_count", 0)
    running_lim = billing_pre.get("running_limit", 10)
    if (
        isinstance(running_cnt, bool)
        or not isinstance(running_cnt, int)
        or isinstance(running_lim, bool)
        or not isinstance(running_lim, int)
    ):
        raise ProviderVerificationError("Malformed running_count or running_limit in billing preflight.")

    if running_cnt + required_slots > running_lim:
        raise ProviderVerificationError(
            f"Account running_limit={running_lim} (running_count={running_cnt}) cannot accommodate {required_slots} sandbox(es)."
        )
    return credit_dec


def compute_billing_delta(
    billing_pre: dict[str, Any],
    billing_post: dict[str, Any],
) -> dict[str, Any]:
    """Compute authoritative provider credit deduction while preserving raw non-sensitive fields."""
    if "error" in billing_pre or "error" in billing_post:
        raise ProviderVerificationError("Cannot compute billing delta from error payload.")

    pre_raw = billing_pre.get("trial_credit_remaining_usd")
    post_raw = billing_post.get("trial_credit_remaining_usd")
    pre_dec = parse_credit_decimal(pre_raw, field_name="trial_credit_remaining_usd")
    post_dec = parse_credit_decimal(post_raw, field_name="trial_credit_remaining_usd")

    deduction_dec = pre_dec - post_dec
    deduction_usd = float(deduction_dec)

    pre_ckpt = extract_micro_checkpointed_seconds(billing_pre)
    post_ckpt = extract_micro_checkpointed_seconds(billing_post)
    checkpointed_delta: int | str = (
        post_ckpt - pre_ckpt if (pre_ckpt is not None and post_ckpt is not None) else "unavailable"
    )

    auto_top_up = (
        billing_post.get("auto_top_up")
        if billing_post.get("auto_top_up") is not None
        else "unavailable_in_usage_overview_api"
    )

    return {
        "billing_pre_raw": sanitize_billing_snapshot(billing_pre),
        "billing_post_raw": sanitize_billing_snapshot(billing_post),
        "promotional_balance_pre_usd": str(pre_raw),
        "promotional_balance_post_usd": str(post_raw),
        "auto_top_up_api_observation": auto_top_up,
        "provider_reported_deduction_usd": deduction_usd,
        "provider_reported_deduction_exact_usd": str(deduction_dec),
        "provider_reported_checkpointed_seconds_pre": pre_ckpt if pre_ckpt is not None else "unavailable",
        "provider_reported_checkpointed_seconds_post": post_ckpt if post_ckpt is not None else "unavailable",
        "provider_reported_checkpointed_seconds_delta": checkpointed_delta,
        "billing_evidence_note": (
            "provider_reported_deduction_usd is authoritative from trial_credit_remaining_usd delta. "
            "Raw non-sensitive fields from /v1/billing/usage-overview are preserved verbatim; "
            "absent fields are recorded as 'unavailable' without inference."
        ),
    }
