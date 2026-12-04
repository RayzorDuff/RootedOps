"""Organization eligibility evaluation for provider allowances."""

from dataclasses import asdict, dataclass
from typing import Any, Optional


ELIGIBLE_BENEFICIARIES = (
    "rooted-psyche",
    "signaturegate-nonprofit",
    "rootedops-shared-rooted-psyche",
    "opsworks-shared-rooted-psyche",
)

EXCLUDED_BENEFICIARIES = (
    "mushroomprocess",
    "dank-mushrooms-only",
    "personal",
    "commercial-only",
)

UNKNOWN_BENEFICIARY = "unknown"


@dataclass(frozen=True)
class EligibilityDecision:
    """Outcome of evaluating organization allowance eligibility."""

    eligible: bool
    beneficiary: str
    organization_restricted: bool
    policy_scope: str
    reason: str
    repository_name: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def normalize_beneficiary(value: Optional[str]) -> str:
    """Normalize a beneficiary string without inferring from repository names."""
    if not isinstance(value, str) or not value.strip():
        return UNKNOWN_BENEFICIARY
    return value.strip().lower()


def evaluate_eligibility(
    *,
    organization_restricted: bool,
    policy_scope: str,
    beneficiary: Optional[str],
    repository_name: Optional[str] = None,
) -> EligibilityDecision:
    """Determine eligibility from intended task beneficiary, never repo name alone.

    Unknown or missing beneficiaries fail closed for organization-restricted providers.
    """
    normalized = normalize_beneficiary(beneficiary)
    if not organization_restricted:
        return EligibilityDecision(
            eligible=True,
            beneficiary=normalized,
            organization_restricted=False,
            policy_scope=policy_scope,
            reason="Provider is not organization-restricted",
            repository_name=repository_name,
        )

    if normalized in ELIGIBLE_BENEFICIARIES:
        return EligibilityDecision(
            eligible=True,
            beneficiary=normalized,
            organization_restricted=True,
            policy_scope=policy_scope,
            reason=f"Beneficiary '{normalized}' is eligible under {policy_scope}",
            repository_name=repository_name,
        )

    if normalized in EXCLUDED_BENEFICIARIES:
        return EligibilityDecision(
            eligible=False,
            beneficiary=normalized,
            organization_restricted=True,
            policy_scope=policy_scope,
            reason=f"Beneficiary '{normalized}' is excluded from {policy_scope}",
            repository_name=repository_name,
        )

    return EligibilityDecision(
        eligible=False,
        beneficiary=normalized,
        organization_restricted=True,
        policy_scope=policy_scope,
        reason=f"Unknown or unverified beneficiary '{normalized}' fails closed for {policy_scope}",
        repository_name=repository_name,
    )
