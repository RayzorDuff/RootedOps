# Documentation authority and preservation

Status: editorial direction approved; completed reconciliation pending final operator review.

## Context

RootedOps accumulated useful engineering detail alongside dated deployment checkpoints, often in the same document. Readers had to reconstruct which command or acceptance statement was current. Moving every dated file or creating a second manual would preserve that confusion.

## Decision

Use a small human-facing entry surface: README, Getting started, INSTALL, root CHANGELOG and the task/reference/development pages indexed by `docs/README.md`. Maintain technical invariants separately under specifications. Preserve complete earlier source documents with original hashes/revision identities and mark their directory non-authoritative. Use a consolidated old-to-new archive lookup; update operational consumers atomically before removing retired paths. Preserve original tagged paths for immutable historical references. Keep LINODE_SETUP.md solely for the existing backup payload contract.

Keep runtime examples/manifests/fixtures beside code. Preserve published releases, archive identities and rollback metadata. Human release notes become the GitHub announcement; detailed closeout remains engineering context. No website, vector index or new documentation framework is needed.

## Consequences

A task should have one maintained procedure. Future work updates that guide and its relevant source contract instead of creating issue-specific instructions. Original history remains available for AI/developer investigation without dominating the administrator's reading path. Textual/dynamic path consumers must be reviewed before relocation; historical relative links resolve most reliably at the recorded original revision.

This decision changes documentation authority, not runtime behavior, installation state or production authorization.
