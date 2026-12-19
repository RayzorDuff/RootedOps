# No pinned Omnigent agents

The Omnigent service mounts this empty directory at `/etc/omnigent/agents` when `OMNIGENT_AGENT_SPEC_DIR` is unset, so no pinned agents are seeded. Rendered agent specs are generated deployment files and stay outside Git; see the pinned-agent procedure in [Omnigent operations](../../docs/operations/omnigent.md).
