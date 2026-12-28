"""Gemini Provider integration tests."""
import unittest
from unittest.mock import patch
import os
import sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
from mac_ai.providers import ProviderRegistry, builtin_capabilities
from mac_ai.hosted import HostedOpenCodeAdapter

class TestGeminiProvider(unittest.TestCase):
    def test_gemini_provider_registration(self):
        registry = ProviderRegistry()
        caps = {c.provider_id: c for c in builtin_capabilities()}
        gemini_cap = caps.get("google-gemini-api")
        self.assertIsNotNone(gemini_cap)
        self.assertEqual(gemini_cap.provider_id, "google-gemini-api")
        self.assertEqual(gemini_cap.default_model, "gemini-3.1-flash-lite")
        self.assertEqual(gemini_cap.implementation_status, "implemented")

    def test_gemini_provider_adapter_creation(self):
        cap = next(c for c in builtin_capabilities() if c.provider_id == "google-gemini-api")
        adapter = HostedOpenCodeAdapter(cap)
        self.assertEqual(adapter.capability.provider_id, "google-gemini-api")

if __name__ == '__main__':
    unittest.main()
