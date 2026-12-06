"""Provider capability metadata, adapter interface, and explicit registry."""

from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from typing import Any, Optional

from .continuation import ContinuationRecord
from .eligibility import ELIGIBLE_BENEFICIARIES, EligibilityDecision
from .schema import ContractError, ExecutionReceipt, OperationalAuthorization, TaskSpec


@dataclass(frozen=True)
class ProviderCapability:
    """Declarative capability and eligibility metadata for an AI provider."""

    provider_id: str
    display_name: str
    execution_agent: str
    inference_provider: str
    execution_location: str
    auth_mechanism: str
    implementation_status: str  # "implemented" | "planned"
    organization_restricted: bool
    policy_scope: str
    allowed_beneficiaries: tuple[str, ...] = ()
    requires_local_only: bool = False
    supports_paid_spending: bool = False
    supports_stream_json: bool = False
    supports_conversation_id: bool = False
    supports_token_usage: bool = False
    supports_continuation: bool = False
    supports_async_submission: bool = False
    default_model: Optional[str] = None
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["allowed_beneficiaries"] = list(self.allowed_beneficiaries)
        return data


@dataclass(frozen=True)
class DoctorRequest:
    """Read-only prerequisite check parameters."""

    provider_id: str
    model: Optional[str] = None
    beneficiary: Optional[str] = None
    context_budget: int = 16384
    auth_profile: str = "default"
    execution_mode: str = "tools"  # "text-only" | "tools" | "workspace-write"


@dataclass(frozen=True)
class DoctorReport:
    """Structured result of a read-only provider doctor check."""

    provider_id: str
    healthy: bool
    status: str  # "ready" | "unhealthy" | "unimplemented" | "ineligible"
    summary: str
    checks: tuple[str, ...] = ()
    capability: Optional[dict[str, Any]] = None
    eligibility: Optional[dict[str, Any]] = None
    allowance: Optional[dict[str, Any]] = None
    available_models: Optional[list[dict[str, Any]]] = None

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "provider_id": self.provider_id,
            "healthy": self.healthy,
            "status": self.status,
            "summary": self.summary,
            "checks": list(self.checks),
            "capability": self.capability,
            "eligibility": self.eligibility,
        }
        if self.allowance is not None:
            payload["allowance"] = self.allowance
        if self.available_models is not None:
            payload["available_models"] = list(self.available_models)
        return payload


@dataclass
class ExecutionOutcome:
    """Result of executing a task through a ProviderAdapter."""

    exit_code: int
    receipt: ExecutionReceipt
    messages: list[str] = field(default_factory=list)
    continuation: Optional[ContinuationRecord] = None
    diagnostic: Optional[str] = None


class ProviderAdapter(ABC):
    """Abstract provider-neutral adapter interface."""

    @property
    @abstractmethod
    def capability(self) -> ProviderCapability:
        """Return declarative capability metadata for this provider."""

    @abstractmethod
    def doctor(self, request: DoctorRequest) -> DoctorReport:
        """Perform a read-only prerequisite check without mutating configuration."""

    @abstractmethod
    def execute(
        self,
        task: TaskSpec,
        authorization: OperationalAuthorization,
        eligibility: EligibilityDecision,
    ) -> ExecutionOutcome:
        """Execute a task under explicit authorization and eligibility decisions."""


class PlannedProviderAdapter(ProviderAdapter):
    """Fail-closed adapter placeholder for documented future providers."""

    def __init__(self, cap: ProviderCapability) -> None:
        if cap.implementation_status != "planned":
            raise ContractError("PlannedProviderAdapter requires implementation_status='planned'")
        self._capability = cap

    @property
    def capability(self) -> ProviderCapability:
        return self._capability

    def doctor(self, request: DoctorRequest) -> DoctorReport:
        return DoctorReport(
            provider_id=self._capability.provider_id,
            healthy=False,
            status="unimplemented",
            summary=f"Provider '{self._capability.provider_id}' is registered as planned and not implemented in this increment.",
            checks=("capability-registered", "adapter-unimplemented"),
            capability=self._capability.to_dict(),
        )

    def execute(
        self,
        task: TaskSpec,
        authorization: OperationalAuthorization,
        eligibility: EligibilityDecision,
    ) -> ExecutionOutcome:
        raise ContractError(
            f"Provider '{self._capability.provider_id}' is planned and not implemented; no silent fallback is permitted."
        )


def builtin_capabilities() -> tuple[ProviderCapability, ...]:
    """Return the documented provider inventory metadata."""
    return (
        ProviderCapability(
            provider_id="ollama",
            display_name="OpenCode + local Ollama",
            execution_agent="opencode",
            inference_provider="ollama",
            execution_location="local-mac",
            auth_mechanism="none-local",
            implementation_status="implemented",
            organization_restricted=False,
            policy_scope="local-only",
            requires_local_only=True,
            supports_paid_spending=False,
            supports_stream_json=True,
            supports_conversation_id=True,
            supports_continuation=False,
            default_model="qwen2.5-coder:7b",
            notes="Verified local-only OpenCode 2.4.4 + Ollama adapter with macOS sandbox-exec.",
        ),
        ProviderCapability(
            provider_id="openai-chatgpt",
            display_name="OpenAI Codex (ChatGPT auth)",
            execution_agent="codex-cli",
            inference_provider="openai-chatgpt",
            execution_location="remote-linode",
            auth_mechanism="chatgpt-oauth",
            implementation_status="implemented",
            organization_restricted=True,
            policy_scope="profile-isolated-remote",
            supports_paid_spending=False,
            supports_stream_json=True,
            supports_token_usage=True,
            supports_continuation=True,
            default_model="gpt-5.3-codex",
            notes="SSH-based remote Codex CLI (0.174.0) with explicit profile isolation; no supported quota interface.",
        ),
        ProviderCapability(
            provider_id="runcrate-free",
            display_name="OpenCode + Runcrate free DeepSeek (operator-attested)",
            execution_agent="opencode",
            inference_provider="runcrate-free",
            execution_location="local-mac",
            auth_mechanism="api-key-free-tier",
            implementation_status="implemented",
            organization_restricted=False,
            policy_scope="free-tier-only",
            supports_paid_spending=False,
            notes="Exact DeepSeek model; free_tier catalog flag; Extra usage disabled and unfunded balance attested; native acceptance pending.",
        ),
        ProviderCapability(
            provider_id="groq-free",
            display_name="OpenCode + Groq Free plan (operator-attested)",
            execution_agent="opencode",
            inference_provider="groq-free",
            execution_location="local-mac",
            auth_mechanism="api-key-free-tier",
            implementation_status="implemented",
            organization_restricted=False,
            policy_scope="free-tier-only",
            supports_paid_spending=False,
            notes="Explicit selection; exact active model; Free plan attestation; native acceptance pending.",
        ),
        ProviderCapability(
            provider_id="openrouter-free",
            display_name="OpenCode + approved free OpenRouter",
            execution_agent="opencode",
            inference_provider="openrouter-free",
            execution_location="local-mac",
            auth_mechanism="api-key-free-tier",
            implementation_status="implemented",
            organization_restricted=False,
            policy_scope="free-tier-only",
            supports_paid_spending=False,
            notes="Bounded OpenCode engine; exact live zero-price catalog validation; native acceptance required.",
        ),
        ProviderCapability(
            provider_id="opencode-hosted-free",
            display_name="OpenCode + approved free hosted models",
            execution_agent="opencode",
            inference_provider="opencode-hosted-free",
            execution_location="local-mac",
            auth_mechanism="opencode-free-tier",
            implementation_status="implemented",
            organization_restricted=False,
            policy_scope="free-tier-only",
            supports_paid_spending=False,
            notes="Bounded official OpenCode client; signed-out free tier, catalog and native acceptance required.",
        ),
        ProviderCapability(
            provider_id="google-antigravity",
            display_name="Google Antigravity CLI",
            execution_agent="antigravity-cli",
            inference_provider="google-antigravity",
            execution_location="remote-linode",
            auth_mechanism="google-oauth",
            implementation_status="implemented",
            organization_restricted=True,
            policy_scope="rooted-psyche-google-allowance",
            allowed_beneficiaries=ELIGIBLE_BENEFICIARIES,
            supports_paid_spending=False,
            supports_stream_json=True,
            supports_conversation_id=True,
            supports_token_usage=True,
            supports_continuation=True,
            default_model="default",
            notes="SSH-based remote Antigravity CLI (agy) with explicit profile isolation and agy protocol parser.",
        ),
        ProviderCapability(
            provider_id="google-gemini-api",
            display_name="Google Gemini Developer API",
            execution_agent="gemini-api",
            inference_provider="google-gemini-api",
            execution_location="cloud-hosted",
            auth_mechanism="gemini-api-key",
            implementation_status="planned",
            organization_restricted=True,
            policy_scope="rooted-psyche-google-allowance",
            allowed_beneficiaries=ELIGIBLE_BENEFICIARIES,
            supports_paid_spending=False,
            notes="Future adapter; requires free-tier/allowance guard and Rooted Psyche eligibility.",
        ),
    )


class ProviderRegistry:
    """Explicit registry of provider adapters with no silent fallback."""

    def __init__(self) -> None:
        self._adapters: dict[str, ProviderAdapter] = {}

    def register(self, adapter: ProviderAdapter) -> None:
        provider_id = adapter.capability.provider_id
        if not provider_id or not provider_id.strip():
            raise ContractError("Adapter provider_id must be nonempty")
        self._adapters[provider_id] = adapter

    def get(self, provider_id: str) -> ProviderAdapter:
        if provider_id not in self._adapters:
            raise ContractError(
                f"Unknown or unregistered provider '{provider_id}'. Explicit provider selection is required."
            )
        return self._adapters[provider_id]

    def list_capabilities(self) -> list[ProviderCapability]:
        return [self._adapters[k].capability for k in sorted(self._adapters)]
