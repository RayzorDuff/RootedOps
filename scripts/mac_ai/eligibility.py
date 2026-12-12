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

AUTH_PROFILE_ACCOUNTS = {
    "edanks": "ai-edanks",
    "dank": "ai-dank",
    "rooted": "ai-rooted",
}

PROFILE_BENEFICIARIES = {
    "rooted": ELIGIBLE_BENEFICIARIES,
    "dank": (
        "mushroomprocess",
        "dank-mushrooms-only",
        "dank-mushrooms",
        "rootedops-shared-dank",
    ),
    "edanks": (
        "edanks",
        "personal",
        "commercial-only",
    ),
}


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


def evaluate_profile_eligibility(
    auth_profile: Optional[str],
    beneficiary: Optional[str],
    *,
    organization_restricted: bool,
    policy_scope: str,
    repository_name: Optional[str] = None,
) -> EligibilityDecision:
    """Evaluate beneficiary eligibility for an explicit authentication profile.

    Each organizational profile serves only its legitimate beneficiary; no
    account rotation is permitted. When auth_profile is unset or 'default',
    falls back to standard provider-level evaluate_eligibility.
    """
    if not auth_profile or auth_profile == "default":
        return evaluate_eligibility(
            organization_restricted=organization_restricted,
            policy_scope=policy_scope,
            beneficiary=beneficiary,
            repository_name=repository_name,
        )

    normalized_profile = auth_profile.strip().lower()
    normalized_beneficiary = normalize_beneficiary(beneficiary)
    if normalized_profile not in AUTH_PROFILE_ACCOUNTS:
        return EligibilityDecision(
            eligible=False,
            beneficiary=normalized_beneficiary,
            organization_restricted=True,
            policy_scope=f"profile:{normalized_profile}",
            reason=(
                f"Unknown authentication profile '{auth_profile}'; "
                f"expected one of {tuple(AUTH_PROFILE_ACCOUNTS)}"
            ),
            repository_name=repository_name,
        )

    allowed = PROFILE_BENEFICIARIES[normalized_profile]
    linux_account = AUTH_PROFILE_ACCOUNTS[normalized_profile]
    if normalized_beneficiary in allowed:
        return EligibilityDecision(
            eligible=True,
            beneficiary=normalized_beneficiary,
            organization_restricted=True,
            policy_scope=f"profile:{normalized_profile}",
            reason=(
                f"Beneficiary '{normalized_beneficiary}' is eligible for profile "
                f"'{normalized_profile}' ({linux_account})"
            ),
            repository_name=repository_name,
        )

    return EligibilityDecision(
        eligible=False,
        beneficiary=normalized_beneficiary,
        organization_restricted=True,
        policy_scope=f"profile:{normalized_profile}",
        reason=(
            f"Beneficiary '{normalized_beneficiary}' is not eligible for profile "
            f"'{normalized_profile}' ({linux_account}); no account rotation permitted"
        ),
        repository_name=repository_name,
    )
