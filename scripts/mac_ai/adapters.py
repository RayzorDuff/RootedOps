"""Concrete provider adapters and default registry builder."""

from .antigravity import AntigravityAdapter
from .codex import NativeCodexAdapter
from .hosted import HostedOpenCodeAdapter
from .ollama_local import OllamaOpenCodeAdapter
from .providers import PlannedProviderAdapter, ProviderRegistry, builtin_capabilities


def build_default_registry(*, antigravity_transport: str = "acp") -> ProviderRegistry:
    """Construct the default provider registry with implemented and planned adapters."""
    registry = ProviderRegistry()
    for cap in builtin_capabilities():
        if cap.provider_id == "ollama":
            registry.register(OllamaOpenCodeAdapter(cap))
        elif cap.provider_id == "google-antigravity":
            registry.register(AntigravityAdapter(cap, transport=antigravity_transport))
        elif cap.provider_id == "openai-chatgpt":
            registry.register(NativeCodexAdapter(cap))
        elif cap.provider_id in ("opencode-hosted-free", "openrouter-free", "groq-free", "runcrate-free"):
            registry.register(HostedOpenCodeAdapter(cap))
        else:
            registry.register(PlannedProviderAdapter(cap))
    return registry
