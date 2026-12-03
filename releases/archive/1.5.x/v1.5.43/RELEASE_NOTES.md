# RootedOps 1.5.43 — orchestration review and scoped application adapters

Development phase for issue #175 / draft PR #176; no tag or merge.

Correct controller state/receipt locking races, preserve a host-wide offline guest
reservation across interruption, reject guest automatic restart, check host RAM,
and extend explicitly bounded startup/readiness waits. Startup hooks run once,
after stopped-writer data audit. Existing restorer failures remain preserved.

Add nine scoped application contracts, direct bridges to existing MailFlow/Woo
probes and an ERP synthetic login/metadata/logout probe. Synthetic contract
receipts cannot pass native application acceptance. Native fixture requirements,
predecessor revisions and future executable systemd acceptance are documented.

Repository tests do not certify native application recovery. Active Test3 and
production remain untouched. Keep all predecessors and this PR unmerged pending
review, final native B/C results and separate orchestration acceptance.
