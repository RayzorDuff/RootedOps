"""Selective, upstream-compatible ChatGPT migration tooling for RootedOps Omnigent.

Parses official ChatGPT account exports locally, preserves historical message trees
and provenance without fabricating native harness sessions, manages reviewed project
context and durable Omnigent memory, and creates separate cross-agent continuation
sessions over supported Omnigent v0.24.0 HTTP APIs.
"""

from __future__ import annotations

__all__ = ["SCHEMA_VERSION"]

SCHEMA_VERSION = "chatgpt-v1"
