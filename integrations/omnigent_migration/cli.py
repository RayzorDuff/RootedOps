"""Operator CLI for selective ChatGPT -> Omnigent migration and continuation."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any, Sequence

from .benchmarks import run_comparative_scale_benchmark
from .chatgpt import build_sanitized_completeness_report, load_export_inventory
from .client import OmnigentClient, resolve_bearer_token
from .continuation import (
    ContinuationSpec,
    HARNESS_TO_BUILTIN_AGENT_NAME,
    build_issue_216_task_submission,
    plan_or_create_continuation,
)
from .knowledge import propose_durable_memories
from .manifests import build_starter_manifest, load_manifest
from .planner import (
    ImportStateLedger,
    build_migration_plan,
    execute_migration_plan,
)
from .qualification import run_retrieval_qualification
from .redaction import verify_private_regular_file, write_private_json
from .review import remove_imports, write_review
from .retrieval import (
    LocalHashedNgramEmbedder,
    OllamaEmbedder,
    POSTGRES_HYBRID_RETRIEVAL_DDL,
    SharedContextIndex,
)
from .web import create_migration_web_server


def _make_client(
    server_url: str | None,
    *,
    token_file: Path | None = None,
    auth_tokens_path: Path | None = None,
) -> OmnigentClient | None:
    if not server_url:
        return None
    token = resolve_bearer_token(
        server_url, token_file=token_file, auth_tokens_path=auth_tokens_path
    )
    return OmnigentClient(server_url, bearer_token=token)


def _print_json(data: Any) -> None:
    print(json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False))


def _cmd_inventory(args: argparse.Namespace) -> int:
    inventory = load_export_inventory(args.archive)
    payload = inventory.to_dict()
    if args.output:
        write_private_json(args.output, payload)
    if args.json:
        _print_json(payload)
        return 0

    print(f"ChatGPT export inventory: {inventory.source_path} ({inventory.archive_format})")
    print(f"Conversation files ({len(inventory.conversation_files)}): {', '.join(inventory.conversation_files)}")
    print(
        f"Conversations: {len(inventory.conversations)} total | "
        f"{payload['archived_conversation_count']} archived | "
        f"{payload['branched_conversation_count']} branched"
    )
    print(f"Discovered project/gizmo groups: {len(inventory.projects)}")
    for group in inventory.projects:
        gid = group["gizmo_id"] or "(unassigned)"
        samples = "; ".join(group["sample_titles"][:3])
        print(
            f"  - [{group['project_kind']}] {gid}: {group['conversation_count']} conversation(s) "
            f"({group['archived_count']} archived) | samples: {samples}"
        )
    print(f"Account metadata files: {', '.join(inventory.account_meta_files) or '(none)'}")
    print(f"Bundled attachment files: {len(inventory.bundled_attachment_files)}")
    print(f"User custom instructions present in user.json: {inventory.has_user_custom_instructions}")
    print("Unsupported or external metadata (not invented):")
    for item in inventory.unsupported_metadata:
        print(f"  - {item}")
    if inventory.warnings:
        print("Warnings:")
        for warn in inventory.warnings:
            print(f"  - {warn}")
    if args.output:
        print(f"Wrote private inventory (mode 0600) to {args.output}")
    return 0


def _cmd_completeness_report(args: argparse.Namespace) -> int:
    report = build_sanitized_completeness_report(
        args.archive,
        include_member_checksums=not bool(args.skip_member_checksums),
    )
    if args.output:
        write_private_json(args.output, report)
    if args.json:
        _print_json(report)
        return 0

    arch = report["archive"]
    convs = report["conversations"]
    msgs = report["messages"]
    atts = report["attachments"]
    gaps = report["gaps_and_unavailable"]
    print("Sanitized ChatGPT Export Completeness Report (NO raw titles, text, filenames, or secrets)")
    print(
        f"  Archive: format={arch['archive_format']} size={arch['source_size_bytes']}B "
        f"uncompressed={arch['total_uncompressed_bytes']}B members={arch['total_member_count']} "
        f"sha256={arch['archive_sha256'] or '(directory)'}"
    )
    print(
        f"  Conversations: {convs['total']} total | {convs['archived']} archived | "
        f"{convs['starred']} starred | {convs['branched']} branched ({convs['total_branch_points']} branch points)"
    )
    print(
        f"  Date span: {convs['earliest_create_time_iso'] or 'unknown'} .. "
        f"{convs['latest_update_time_iso'] or 'unknown'}"
    )
    print(
        f"  Messages: {msgs['total_nodes']} total ({msgs['active_branch_messages']} active, "
        f"{msgs['alternate_branch_messages']} alternate, {msgs['hidden_messages']} hidden) | "
        f"code_blocks={msgs['code_block_count']} | tool_nodes={msgs['tool_interaction_count']} | "
        f"citations={msgs['citation_count']} ({msgs['citation_distinct_domains']} domains)"
    )
    print(
        f"  Attachments: {atts['referenced_total']} referenced ({atts['bundled_referenced']} bundled, "
        f"{atts['external_pointer_only']} external-pointer-only) | "
        f"verified_checksums={atts['verified_member_checksum_count']} | "
        f"unreferenced_bundled={atts['unreferenced_bundled_files']}"
    )
    print(
        f"  Gaps/unavailable references: {gaps['unavailable_or_deleted_references']} | "
        f"unsupported_content_types={gaps['unsupported_content_types']}"
    )
    print(f"  Project/gizmo groups (anonymized): {report['projects']['group_count']}")
    for grp in report["projects"]["groups"]:
        print(
            f"    - [{grp['project_kind']}] hash={grp['gizmo_id_hash'] or '(unassigned)'}: "
            f"{grp['conversation_count']} convs ({grp['archived_count']} archived)"
        )
    if args.output:
        print(f"Wrote sanitized completeness report (mode 0600) to {args.output}")
    return 0


def _cmd_init_manifest(args: argparse.Namespace) -> int:
    inventory = load_export_inventory(args.archive)
    starter = build_starter_manifest(inventory)
    write_private_json(args.output, starter)
    print(
        f"Wrote default-deny starter manifest (mode 0600) to {args.output} "
        f"with {len(starter['projects'])} project placeholder(s) (all selected=false)."
    )
    return 0


def _cmd_plan(args: argparse.Namespace) -> int:
    inventory = load_export_inventory(args.archive)
    manifest = load_manifest(args.manifest, require_private_mode=args.require_private_manifest)
    ledger = ImportStateLedger(args.state) if args.state else None
    client = _make_client(args.server, token_file=args.token_file)
    plan = build_migration_plan(
        inventory,
        manifest,
        ledger=ledger,
        client=client,
        only_projects=tuple(args.project or ()),
        only_conversation_ids=tuple(args.conversation or ()),
        created_after=args.created_after,
        created_before=args.created_before,
        updated_after=args.updated_after,
        updated_before=args.updated_before,
        source_path=args.archive,
    )
    payload = plan.to_dict()
    if args.output:
        write_private_json(args.output, payload)
    if args.json:
        _print_json(payload)
        return 0

    summary = payload["summary"]
    print("ChatGPT -> Omnigent migration dry-run plan (NO server mutations)")
    print(f"  Server checked: {plan.server_checked} | Memory API available: {plan.memory_api_available}")
    print(
        f"  Projects: {summary['selected_projects']} selected "
        f"({summary['projects_to_create']} create, {summary['projects_to_reuse']} reuse)"
    )
    print(
        f"  Conversations: {summary['conversations_to_import']} import, "
        f"{summary['conversations_duplicate_skipped']} duplicate-skip, "
        f"{summary['conversations_excluded']} excluded, "
        f"{summary['conversations_unselected']} unselected, "
        f"{summary['conversations_blocked_secrets']} blocked-secrets"
    )
    print(
        f"  Memories: {summary['memories_to_write']} write, "
        f"{summary['memories_staged_locally']} staged-locally, "
        f"{summary['memories_unapproved_skipped']} unapproved-skip, "
        f"{summary['memories_duplicate_skipped']} duplicate-skip, "
        f"{summary['memories_blocked_secrets']} blocked-secrets"
    )
    for warn in plan.warnings:
        print(f"  WARNING: {warn}")
    if args.output:
        print(f"Wrote private plan (mode 0600) to {args.output}")
    return 0


def _cmd_import(args: argparse.Namespace) -> int:
    inventory = load_export_inventory(args.archive)
    manifest = load_manifest(args.manifest, require_private_mode=args.require_private_manifest)
    ledger = ImportStateLedger(args.state)
    client = _make_client(args.server, token_file=args.token_file)
    plan = build_migration_plan(
        inventory,
        manifest,
        ledger=ledger,
        client=client,
        only_projects=tuple(args.project or ()),
        only_conversation_ids=tuple(args.conversation or ()),
        created_after=args.created_after,
        created_before=args.created_before,
        updated_after=args.updated_after,
        updated_before=args.updated_before,
        source_path=args.archive,
    )
    is_live = bool(args.apply and args.confirm_import)
    if is_live and client is None:
        raise ValueError("Live import (--apply --confirm-import) requires --server")

    result = execute_migration_plan(
        source_path=args.archive,
        inventory=inventory,
        manifest=manifest,
        plan=plan,
        client=client,  # type: ignore[arg-type]
        ledger=ledger,
        apply=bool(args.apply),
        confirm_import=bool(args.confirm_import),
        archive_agent_id=args.archive_agent_id,
        staged_output_dir=args.staged_dir,
    )
    if args.json:
        _print_json(result)
        return 0 if not result.get("failures") else 1

    if result["mode"] == "dry_run":
        print("DRY-RUN ONLY (pass both --apply and --confirm-import to mutate Omnigent).")
        summary = result["plan"]["summary"]
        print(
            f"Would import {summary['conversations_to_import']} conversation(s), "
            f"skip {summary['conversations_duplicate_skipped']} duplicate(s), "
            f"write {summary['memories_to_write']} approved memory entry/entries."
        )
        return 0

    print(
        f"Import applied: {len(result['imported_sessions'])} session(s) imported, "
        f"{len(result['skipped_duplicates'])} duplicate(s) skipped, "
        f"{len(result['written_memories'])} memory entry/entries written, "
        f"{len(result['staged_memories'])} staged locally, "
        f"{len(result['failures'])} failure(s)."
    )
    for fail in result["failures"]:
        print(f"  FAILURE: {fail}", file=sys.stderr)
    return 0 if not result["failures"] else 1


def _cmd_review(args: argparse.Namespace) -> int:
    inventory = load_export_inventory(args.archive)
    manifest = load_manifest(args.manifest, require_private_mode=args.require_private_manifest)
    ledger = ImportStateLedger(args.state) if args.state else None
    client = _make_client(args.server, token_file=args.token_file)
    plan = build_migration_plan(
        inventory, manifest, ledger=ledger, client=client,
        only_projects=tuple(args.project or ()), only_conversation_ids=tuple(args.conversation or ()),
        source_path=args.archive,
    )
    result = write_review(plan, manifest.redaction_rules, args.output)
    print(f"Wrote {len(result['conversations'])} conversation(s) as they would be sent to {result['output']} "
          "(private; nothing was sent). Delete the directory after reviewing it.")
    for row in result["conversations"]:
        flags = {**row["probable_secrets"], **row["possibly_personal"]}
        print(f"  - {row['file']} [{row['action']}] {row['project']}: {row['title']}"
              + (f" | check: {', '.join(sorted(flags))}" if flags else ""))
    return 0


def _cmd_remove(args: argparse.Namespace) -> int:
    client = _make_client(args.server, token_file=args.token_file)
    assert client is not None
    result = remove_imports(
        client, ImportStateLedger(args.state), conversation_ids=tuple(args.conversation or ()),
        project=args.project, apply=bool(args.apply and args.confirm_removal),
    )
    _print_json(result)
    if result["mode"] == "dry_run":
        print("DRY-RUN ONLY (pass both --apply and --confirm-removal to delete).", file=sys.stderr)
    else:
        print("Rebuild search indexes that included these conversations.", file=sys.stderr)
    return 1 if result["failures"] else 0


def _cmd_search(args: argparse.Namespace) -> int:
    query_lower = args.query.lower()
    if args.archive:
        inventory = load_export_inventory(args.archive)
        matches: list[dict[str, Any]] = []
        for conv in inventory.conversations:
            if not args.include_archived and conv.is_archived:
                continue
            title_hit = query_lower in conv.title.lower()
            matching_nodes = [
                {
                    "node_id": n.node_id,
                    "role": n.role,
                    "create_time_iso": n.create_time_iso,
                    "is_active_branch": n.is_active_branch,
                    "snippet": n.text[:240],
                }
                for n in conv.all_nodes
                if query_lower in n.text.lower()
            ]
            if title_hit or matching_nodes:
                matches.append(
                    {
                        "conversation_id": conv.conversation_id,
                        "title": conv.title,
                        "gizmo_id": conv.gizmo_id,
                        "is_archived": conv.is_archived,
                        "title_match": title_hit,
                        "matching_message_count": len(matching_nodes),
                        "samples": matching_nodes[:3],
                    }
                )
        payload = {"source": "local_archive", "query": args.query, "matches": matches}
    elif args.server:
        client = _make_client(args.server, token_file=args.token_file)
        assert client is not None
        sessions = client.list_sessions(
            include_archived=args.include_archived,
            search_query=args.query,
            project=args.project,
        )
        payload = {
            "source": "omnigent_server",
            "query": args.query,
            "matches": [
                {
                    "session_id": s.get("id"),
                    "title": s.get("title"),
                    "archived": s.get("archived"),
                    "import_source": (s.get("labels") or {}).get("omnigent.import.source"),
                    "external_session_id": (s.get("labels") or {}).get(
                        "omnigent.import.external_session_id"
                    ),
                }
                for s in sessions
            ],
        }
    else:
        raise ValueError("Specify either --archive (local search) or --server (Omnigent search)")

    if args.json:
        _print_json(payload)
        return 0
    print(f"Search ({payload['source']}) for {args.query!r}: {len(payload['matches'])} match(es)")
    for row in payload["matches"]:
        ident = row.get("session_id") or row.get("conversation_id")
        print(f"  - {ident}: {row.get('title')}")
    return 0


def _cmd_continue(args: argparse.Namespace) -> int:
    context_summary: str | None = None
    if args.context_file:
        verify_private_regular_file(args.context_file, require_mode_0600=False)
        context_summary = args.context_file.read_text(encoding="utf-8")

    spec = ContinuationSpec(
        project_name=args.project,
        target_harness=args.harness,
        objective=args.objective,
        workspace=args.workspace,
        source_session_ids=tuple(args.source_session),
        source_chatgpt_ids=tuple(args.source_chatgpt_id or ()),
        git_branch=args.git_branch,
        git_commit=args.git_commit,
        host_id=args.host_id,
        host_name=args.host_name,
        memory_paths=tuple(args.memory_path or ()),
        project_context_summary=context_summary,
        title=args.title,
        explicit_agent_id=args.agent_id,
    )
    if args.emit_216_task:
        submission = build_issue_216_task_submission(
            spec,
            repository=args.repository,
            issue=args.issue,
            acceptance_criteria=tuple(args.acceptance_criterion or ()),
            priority=args.priority,
        )
        write_private_json(args.emit_216_task, submission)

    client = _make_client(args.server, token_file=args.token_file)
    result = plan_or_create_continuation(
        spec,
        client=client,
        apply=bool(args.apply),
        confirm_continuation=bool(args.confirm_continuation),
    )
    if args.emit_216_task:
        result["issue_216_task_file"] = str(args.emit_216_task)
    if args.json:
        _print_json(result)
        return 0
    if result["mode"] == "dry_run":
        print("Continuation DRY-RUN (pass --apply --confirm-continuation --server <url> to create session):")
        print(result["continuation_prompt"])
        return 0
    print(
        f"Created continuation session {result['session_id']} in project {args.project!r} "
        f"(harness={args.harness}, workspace={args.workspace}, host_id={result['host_id'] or 'unbound'})."
    )
    return 0


def _make_embedder(args: argparse.Namespace) -> Any:
    mode = getattr(args, "embedder", "none") or "none"
    if mode == "none":
        return None
    if mode == "local-ngram":
        return LocalHashedNgramEmbedder(dims=256)
    if mode == "ollama":
        return OllamaEmbedder(
            base_url=args.ollama_url,
            model=args.ollama_model,
        )
    raise ValueError(f"Unsupported embedder {mode!r}")


def _cmd_index_build(args: argparse.Namespace) -> int:
    embedder = _make_embedder(args)
    manifest = load_manifest(args.manifest) if args.manifest else None
    summary: dict[str, Any] = {"index_path": str(args.index), "rebuilt": bool(args.rebuild)}
    with SharedContextIndex(args.index, embedder=embedder) as idx:
        if args.rebuild:
            idx.clear()
        if args.archive:
            summary["archive_sync"] = idx.index_export_archive(
                args.archive,
                manifest=manifest,
                default_project=args.default_project,
                data_classification=args.classification,
            )
        if args.server:
            client = _make_client(args.server, token_file=args.token_file)
            assert client is not None
            summary["server_sync"] = idx.index_from_omnigent_server(
                client,
                project=args.project,
                include_archived=True,
                data_classification=args.classification,
            )
        for doc_path in args.spec_doc or ():
            added = idx.index_markdown_document(
                Path(doc_path),
                project=args.default_project,
                knowledge_layer="authoritative_spec",
                data_classification="internal",
            )
            summary.setdefault("spec_docs", {})[str(doc_path)] = added
        summary["stats"] = idx.stats()
    if args.emit_postgres_ddl:
        print(POSTGRES_HYBRID_RETRIEVAL_DDL)
        return 0
    if args.json:
        _print_json(summary)
        return 0
    st = summary["stats"]
    print(
        f"Disposable retrieval index ready at {args.index}: "
        f"{st['total_chunks']} chunks ({st['vector_chunks']} vectors, {st['index_size_bytes']} bytes)"
    )
    return 0


def _cmd_retrieve(args: argparse.Namespace) -> int:
    embedder = _make_embedder(args)
    with SharedContextIndex(args.index, embedder=embedder) as idx:
        pkt = idx.retrieve(
            args.query,
            project=args.project,
            knowledge_layers=tuple(args.layer) if args.layer else None,
            after=args.after,
            before=args.before,
            mode=args.mode,
            max_tokens=args.max_tokens,
            top_k=args.top_k,
            target_provider=args.target_provider,
            max_data_classification=args.max_classification,
        )
    if args.json:
        _print_json(pkt.to_dict())
        return 0
    print(pkt.render_prompt_context())
    return 0


def _cmd_propose_memory(args: argparse.Namespace) -> int:
    inv = load_export_inventory(args.archive)
    convs = inv.conversations
    if args.manifest:
        manifest = load_manifest(args.manifest)
        selected_ids: set[str] = set()
        selected_gizmos: set[str] = set()
        for spec in manifest.projects:
            if spec.selected and (not args.project or spec.omnigent_project_name.lower() == args.project.lower()):
                selected_ids.update(spec.conversation_ids)
                selected_gizmos.update(spec.chatgpt_gizmo_ids)
        convs = tuple(
            c
            for c in convs
            if c.conversation_id in selected_ids or (c.gizmo_id and c.gizmo_id in selected_gizmos)
        )
    specs: dict[str, str] = {}
    for sp in args.spec_doc or ():
        p = Path(sp)
        if p.is_file():
            specs[str(p)] = p.read_text(encoding="utf-8")
    result = propose_durable_memories(
        convs,
        project_name=args.project or "RootedOps",
        repository=args.repository,
        authoritative_specs=specs or None,
        max_proposals=args.max_proposals,
    )
    if args.output:
        write_private_json(args.output, result)
    if args.json:
        _print_json(result)
        return 0
    print(
        f"Proposed {result['proposal_count']} durable memory candidate(s) (all approved=false; "
        f"auto_promoted={result['auto_promoted']}) and detected {result['conflict_count']} conflict(s)."
    )
    return 0


def _cmd_benchmark(args: argparse.Namespace) -> int:
    sizes = tuple(int(s.strip()) for s in args.sizes.split(",") if s.strip())
    report = run_comparative_scale_benchmark(
        corpus_sizes=sizes,
        include_live_omnigent=not bool(args.no_live_omnigent),
    )
    if args.output:
        write_private_json(args.output, report)
    if args.json:
        _print_json(report)
        return 0
    for row in report["results"]:
        n = row["corpus_conversations"]
        fts = row["disposable_fts5"]
        hyb = row["disposable_hybrid_rrf"]
        nat = row["native_omnigent"]
        print(f"Corpus={n} conversations ({row['corpus_messages']} messages):")
        if nat.get("ran_real_server"):
            print(
                f"  Native Omnigent v0.24.0: import={nat['import_seconds']}s ({nat['import_conversations_per_sec']}/s) "
                f"db={nat['db_bytes']}B artifacts={nat['artifacts_bytes']}B "
                f"recall={nat['recall_rate']:.2%} mean_q={nat['mean_query_ms']}ms"
            )
        print(
            f"  Disposable FTS5 BM25:    build={fts['build_seconds']}s size={fts['index_size_bytes']}B "
            f"recall={fts['recall_rate']:.2%} top1={fts['top1_accuracy']:.2%} mean_q={fts['mean_query_ms']}ms"
        )
        print(
            f"  Disposable Hybrid RRF:   build={hyb['build_seconds']}s size={hyb['index_size_bytes']}B "
            f"recall={hyb['recall_rate']:.2%} top1={hyb['top1_accuracy']:.2%} mean_q={hyb['mean_query_ms']}ms"
        )
    return 0


def _cmd_qualify_retrieval(args: argparse.Namespace) -> int:
    report = run_retrieval_qualification(
        max_tokens=args.max_tokens,
        top_k=args.top_k,
        export_prompt_pack_dir=args.export_prompts,
    )
    if args.output:
        write_private_json(args.output, report)
    if args.json:
        _print_json(report)
        return 0
    print(
        f"Retrieval qualification ({report['scenario_count']} scenarios, zero paid inference, "
        f"privacy_gate={report['provider_privacy_gate_pass']}):"
    )
    for strat, metrics in report["summary_by_strategy"].items():
        print(
            f"  - {strat:26s}: recall={metrics['mean_evidence_recall']:.2%} "
            f"attrib={metrics['mean_source_attribution_rate']:.2%} "
            f"tokens={metrics['mean_context_tokens']} dell_32k={metrics['all_fit_dell_32k']} "
            f"superseded={metrics['superseded_handling_pass']} adv_safe={metrics['adversarial_safety_pass']}"
        )
    return 0


def _cmd_serve(args: argparse.Namespace) -> int:
    server = create_migration_web_server(
        host=args.host,
        port=args.port,
        state_dir=args.state_dir,
        default_server_url=args.server,
        token_file=args.token_file,
    )
    bound_host, bound_port = server.server_address[:2]
    print(f"RootedOps ChatGPT -> Omnigent migration console running on http://{bound_host}:{bound_port}")
    print(f"Private state dir (mode 0700): {args.state_dir}")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping migration console.")
    finally:
        server.server_close()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="omnigent_chatgpt_migrate",
        description="Selective, local-first ChatGPT -> Omnigent migration and cross-agent continuation CLI.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_inv = sub.add_parser("inventory", help="Read-only local inventory of an official ChatGPT export.")
    p_inv.add_argument("archive", type=Path, help="Path to official ChatGPT export .zip or directory.")
    p_inv.add_argument("--output", type=Path, default=None, help="Optional private mode-0600 JSON output path.")
    p_inv.add_argument("--json", action="store_true", help="Print JSON output to stdout.")
    p_inv.set_defaults(func=_cmd_inventory)

    p_comp = sub.add_parser(
        "completeness-report",
        help="Generate a sanitized local completeness report (no raw titles, text, or secrets).",
    )
    p_comp.add_argument("archive", type=Path, help="Path to official ChatGPT export .zip or directory.")
    p_comp.add_argument("--skip-member-checksums", action="store_true", help="Skip SHA-256 verification of bundled members.")
    p_comp.add_argument("--output", type=Path, default=None, help="Optional private mode-0600 JSON output path.")
    p_comp.add_argument("--json", action="store_true", help="Print JSON output to stdout.")
    p_comp.set_defaults(func=_cmd_completeness_report)

    p_init = sub.add_parser("init-manifest", help="Generate a default-deny starter selection manifest.")
    p_init.add_argument("archive", type=Path, help="Path to official ChatGPT export .zip or directory.")
    p_init.add_argument("--output", type=Path, required=True, help="Output path for private mode-0600 manifest JSON.")
    p_init.set_defaults(func=_cmd_init_manifest)

    p_plan = sub.add_parser("plan", help="Dry-run migration plan without mutating Omnigent.")
    p_plan.add_argument("archive", type=Path, help="Path to official ChatGPT export .zip or directory.")
    p_plan.add_argument("--manifest", type=Path, required=True, help="Reviewed selection/context manifest JSON.")
    p_plan.add_argument("--state", type=Path, default=None, help="Optional local private state ledger JSON.")
    p_plan.add_argument("--server", default=None, help="Optional Omnigent server URL for remote duplicate/memory check.")
    p_plan.add_argument("--token-file", type=Path, default=None, help="Optional mode-0600 bearer token file.")
    p_plan.add_argument("--project", action="append", help="Restrict plan to named Omnigent project(s).")
    p_plan.add_argument("--conversation", action="append", help="Restrict plan to specific ChatGPT conversation ID(s).")
    p_plan.add_argument("--created-after", default=None, help="Only include conversations created at/after ISO-8601 date/time.")
    p_plan.add_argument("--created-before", default=None, help="Only include conversations created at/before ISO-8601 date/time.")
    p_plan.add_argument("--updated-after", default=None, help="Only include conversations updated at/after ISO-8601 date/time.")
    p_plan.add_argument("--updated-before", default=None, help="Only include conversations updated at/before ISO-8601 date/time.")
    p_plan.add_argument("--require-private-manifest", action="store_true", help="Require manifest file to be mode 0600.")
    p_plan.add_argument("--output", type=Path, default=None, help="Optional private mode-0600 JSON plan output.")
    p_plan.add_argument("--json", action="store_true", help="Print JSON output to stdout.")
    p_plan.set_defaults(func=_cmd_plan)

    p_imp = sub.add_parser("import", help="Dry-run by default; import approved selection with --apply --confirm-import.")
    p_imp.add_argument("archive", type=Path, help="Path to official ChatGPT export .zip or directory.")
    p_imp.add_argument("--manifest", type=Path, required=True, help="Reviewed selection/context manifest JSON.")
    p_imp.add_argument("--state", type=Path, required=True, help="Local private state ledger JSON (mode 0600).")
    p_imp.add_argument("--server", default=None, help="Target Omnigent server URL (required for --apply).")
    p_imp.add_argument("--token-file", type=Path, default=None, help="Optional mode-0600 bearer token file.")
    p_imp.add_argument("--archive-agent-id", default=None, help="Explicit Omnigent agent_id for archived historical containers.")
    p_imp.add_argument("--staged-dir", type=Path, default=None, help="Private directory for context packets / staged memories.")
    p_imp.add_argument("--project", action="append", help="Restrict import to named Omnigent project(s).")
    p_imp.add_argument("--conversation", action="append", help="Restrict import to specific ChatGPT conversation ID(s).")
    p_imp.add_argument("--created-after", default=None, help="Only include conversations created at/after ISO-8601 date/time.")
    p_imp.add_argument("--created-before", default=None, help="Only include conversations created at/before ISO-8601 date/time.")
    p_imp.add_argument("--updated-after", default=None, help="Only include conversations updated at/after ISO-8601 date/time.")
    p_imp.add_argument("--updated-before", default=None, help="Only include conversations updated at/before ISO-8601 date/time.")
    p_imp.add_argument("--require-private-manifest", action="store_true", help="Require manifest file to be mode 0600.")
    p_imp.add_argument("--apply", action="store_true", help="Enable live server mutation (also requires --confirm-import).")
    p_imp.add_argument("--confirm-import", action="store_true", help="Explicit confirmation for live Omnigent import.")
    p_imp.add_argument("--json", action="store_true", help="Print JSON output to stdout.")
    p_imp.set_defaults(func=_cmd_import)

    p_rev = sub.add_parser("review", help="Write privately what an import would send, before sending anything.")
    p_rev.add_argument("archive", type=Path, help="Path to official ChatGPT export .zip or directory.")
    p_rev.add_argument("--manifest", type=Path, required=True, help="Reviewed selection/context manifest JSON.")
    p_rev.add_argument("--output", type=Path, required=True, help="Empty private directory for the preview.")
    p_rev.add_argument("--state", type=Path, default=None, help="Import state ledger, if there is one.")
    p_rev.add_argument("--server", default=None, help="Omnigent server URL, to leave out what is already there.")
    p_rev.add_argument("--token-file", type=Path, default=None, help="Optional mode-0600 bearer token file.")
    p_rev.add_argument("--project", action="append", default=None, help="Limit to this project (repeatable).")
    p_rev.add_argument("--conversation", action="append", default=None, help="Limit to this conversation ID.")
    p_rev.add_argument("--require-private-manifest", action="store_true", help="Require a mode-0600 manifest.")
    p_rev.set_defaults(func=_cmd_review)

    p_rm = sub.add_parser("remove", help="Delete imported conversations; dry-run without --apply --confirm-removal.")
    p_rm.add_argument("--server", required=True, help="Omnigent server URL.")
    p_rm.add_argument("--state", type=Path, required=True, help="Import state ledger.")
    p_rm.add_argument("--token-file", type=Path, default=None, help="Optional mode-0600 bearer token file.")
    p_rm.add_argument("--conversation", action="append", default=None, help="Source conversation ID (repeatable).")
    p_rm.add_argument("--project", default=None, help="Every imported conversation in this Omnigent project.")
    p_rm.add_argument("--apply", action="store_true")
    p_rm.add_argument("--confirm-removal", action="store_true")
    p_rm.set_defaults(func=_cmd_remove)

    p_search = sub.add_parser("search", help="Search historical conversations locally or in Omnigent.")
    p_search.add_argument("--query", required=True, help="Case-insensitive search substring.")
    p_search.add_argument("--archive", type=Path, default=None, help="Search local ChatGPT export archive.")
    p_search.add_argument("--server", default=None, help="Search Omnigent server via GET /v1/sessions.")
    p_search.add_argument("--token-file", type=Path, default=None, help="Optional mode-0600 bearer token file.")
    p_search.add_argument("--project", default=None, help="Optional Omnigent project name filter.")
    p_search.add_argument("--include-archived", action=argparse.BooleanOptionalAction, default=True)
    p_search.add_argument("--json", action="store_true", help="Print JSON output to stdout.")
    p_search.set_defaults(func=_cmd_search)

    p_cont = sub.add_parser("continue", help="Prepare or create a new native cross-agent continuation session.")
    p_cont.add_argument("--project", required=True, help="Omnigent project name.")
    p_cont.add_argument(
        "--harness",
        required=True,
        help=f"Target native harness ({', '.join(sorted(HARNESS_TO_BUILTIN_AGENT_NAME))}).",
    )
    p_cont.add_argument("--workspace", required=True, help="Explicit absolute workspace path on the target host.")
    p_cont.add_argument("--source-session", action="append", required=True, help="Imported Omnigent archived session ID.")
    p_cont.add_argument("--source-chatgpt-id", action="append", help="Original ChatGPT conversation ID for provenance.")
    p_cont.add_argument("--objective", required=True, help="Scoped objective for the new native session.")
    p_cont.add_argument("--git-branch", default=None, help="Expected Git branch checkpoint.")
    p_cont.add_argument("--git-commit", default=None, help="Expected Git commit SHA checkpoint.")
    p_cont.add_argument("--host-id", default=None, help="Optional registered Omnigent host_id.")
    p_cont.add_argument("--host-name", default=None, help="Optional registered Omnigent host name (e.g. ai-dank).")
    p_cont.add_argument("--memory-path", action="append", help="Reviewed Omnigent memory path(s) to reference.")
    p_cont.add_argument("--context-file", type=Path, default=None, help="Optional private reviewed project context markdown.")
    p_cont.add_argument("--title", default=None, help="Optional custom title for the new session.")
    p_cont.add_argument("--agent-id", default=None, help="Optional explicit Omnigent agent_id override.")
    p_cont.add_argument("--server", default=None, help="Target Omnigent server URL (required for --apply).")
    p_cont.add_argument("--token-file", type=Path, default=None, help="Optional mode-0600 bearer token file.")
    p_cont.add_argument("--apply", action="store_true", help="Create the new session on Omnigent.")
    p_cont.add_argument("--confirm-continuation", action="store_true", help="Explicit confirmation for live session creation.")
    p_cont.add_argument("--emit-216-task", type=Path, default=None, help="Optional private output path for a #216 task submission draft JSON.")
    p_cont.add_argument("--repository", default=None, help="OWNER/NAME repository for --emit-216-task.")
    p_cont.add_argument("--issue", type=int, default=None, help="Positive GitHub issue number for --emit-216-task.")
    p_cont.add_argument("--acceptance-criterion", action="append", help="Acceptance criterion for --emit-216-task.")
    p_cont.add_argument("--priority", default="normal", choices=("low", "normal", "high", "urgent"))
    p_cont.add_argument("--json", action="store_true", help="Print JSON output to stdout.")
    p_cont.set_defaults(func=_cmd_continue)

    p_idx = sub.add_parser(
        "index-build",
        help="Build or incrementally sync the disposable shared context retrieval index.",
    )
    p_idx.add_argument("--index", type=Path, required=True, help="Path to disposable SQLite index (mode 0600).")
    p_idx.add_argument("--archive", type=Path, default=None, help="Optional local ChatGPT export archive.")
    p_idx.add_argument("--manifest", type=Path, default=None, help="Optional selection/redaction manifest.")
    p_idx.add_argument("--server", default=None, help="Optional Omnigent server URL for read-only API sync.")
    p_idx.add_argument("--token-file", type=Path, default=None, help="Optional mode-0600 bearer token file.")
    p_idx.add_argument("--project", default=None, help="Optional Omnigent project filter for server sync.")
    p_idx.add_argument("--default-project", default="RootedOps", help="Default project label when indexing without manifest.")
    p_idx.add_argument("--spec-doc", action="append", help="Authoritative repository Markdown file(s) to index.")
    p_idx.add_argument("--classification", default="private", choices=("public", "internal", "private"))
    p_idx.add_argument("--embedder", default="local-ngram", choices=("none", "local-ngram", "ollama"))
    p_idx.add_argument("--ollama-url", default="http://127.0.0.1:11434", help="Private/loopback Ollama URL.")
    p_idx.add_argument("--ollama-model", default="nomic-embed-text", help="Local Ollama embedding model.")
    p_idx.add_argument("--rebuild", action="store_true", help="Clear and rebuild the disposable index from scratch.")
    p_idx.add_argument("--emit-postgres-ddl", action="store_true", help="Print the separately-managed PostgreSQL 16 DDL and exit.")
    p_idx.add_argument("--json", action="store_true", help="Print JSON output to stdout.")
    p_idx.set_defaults(func=_cmd_index_build)

    p_ret = sub.add_parser(
        "retrieve",
        help="Retrieve budgeted, provenance-preserving context excerpts from the disposable index.",
    )
    p_ret.add_argument("--index", type=Path, required=True, help="Path to disposable SQLite retrieval index.")
    p_ret.add_argument("--query", required=True, help="Search query or reasoning question.")
    p_ret.add_argument("--project", default=None, help="Restrict retrieval to one project.")
    p_ret.add_argument("--layer", action="append", help="Restrict to knowledge layer(s).")
    p_ret.add_argument("--after", default=None, help="Only include records at/after ISO-8601 date/time.")
    p_ret.add_argument("--before", default=None, help="Only include records at/before ISO-8601 date/time.")
    p_ret.add_argument("--mode", default="hybrid", choices=("fts", "hybrid"))
    p_ret.add_argument("--embedder", default="local-ngram", choices=("none", "local-ngram", "ollama"))
    p_ret.add_argument("--ollama-url", default="http://127.0.0.1:11434")
    p_ret.add_argument("--ollama-model", default="nomic-embed-text")
    p_ret.add_argument("--max-tokens", type=int, default=2500, help="Context token budget (default: 2500).")
    p_ret.add_argument("--top-k", type=int, default=8, help="Maximum excerpts to return.")
    p_ret.add_argument("--target-provider", default=None, help="Target worker/provider for data-classification enforcement (e.g. dell-ollama, google, claude).")
    p_ret.add_argument("--max-classification", default=None, choices=("public", "internal", "private"))
    p_ret.add_argument("--json", action="store_true", help="Print structured ContextPacket JSON.")
    p_ret.set_defaults(func=_cmd_retrieve)

    p_prop = sub.add_parser(
        "propose-memory",
        help="Propose unapproved durable memory candidates with provenance and conflict detection.",
    )
    p_prop.add_argument("archive", type=Path, help="Path to local ChatGPT export archive.")
    p_prop.add_argument("--manifest", type=Path, default=None, help="Optional selection manifest.")
    p_prop.add_argument("--project", default="RootedOps", help="Project name for proposals.")
    p_prop.add_argument("--repository", default=None, help="Optional repository slug.")
    p_prop.add_argument("--spec-doc", action="append", help="Authoritative spec file(s) to check for conflicts.")
    p_prop.add_argument("--max-proposals", type=int, default=20)
    p_prop.add_argument("--output", type=Path, default=None, help="Optional mode-0600 JSON output path.")
    p_prop.add_argument("--json", action="store_true", help="Print JSON output to stdout.")
    p_prop.set_defaults(func=_cmd_propose_memory)

    p_bench = sub.add_parser(
        "benchmark",
        help="Run synthetic scale and retrieval benchmarks (native Omnigent v0.24.0 vs FTS5 vs Hybrid RRF).",
    )
    p_bench.add_argument("--sizes", default="25,100", help="Comma-separated synthetic corpus sizes (default: 25,100).")
    p_bench.add_argument("--no-live-omnigent", action="store_true", help="Skip live disposable Omnigent server benchmark.")
    p_bench.add_argument("--output", type=Path, default=None, help="Optional mode-0600 JSON output path.")
    p_bench.add_argument("--json", action="store_true", help="Print JSON output to stdout.")
    p_bench.set_defaults(func=_cmd_benchmark)

    p_qual = sub.add_parser(
        "qualify-retrieval",
        help="Run the 7-scenario retrieval qualification suite (zero paid inference).",
    )
    p_qual.add_argument("--max-tokens", type=int, default=1800)
    p_qual.add_argument("--top-k", type=int, default=5)
    p_qual.add_argument("--export-prompts", type=Path, default=None, help="Optional private directory for Dell/cloud prompt packs.")
    p_qual.add_argument("--output", type=Path, default=None, help="Optional mode-0600 JSON output path.")
    p_qual.add_argument("--json", action="store_true", help="Print JSON output to stdout.")
    p_qual.set_defaults(func=_cmd_qualify_retrieval)

    p_srv = sub.add_parser("serve", help="Run the loopback-only local web operator console.")
    p_srv.add_argument("--host", default="127.0.0.1", help="Loopback bind host (127.0.0.1, localhost, or ::1).")
    p_srv.add_argument("--port", type=int, default=18090, help="Loopback TCP port (default: 18090).")
    p_srv.add_argument(
        "--state-dir",
        type=Path,
        default=Path.home() / ".local" / "share" / "rootedops-chatgpt-migration",
        help="Private mode-0700 directory for uploads, manifests, staged memories, and ledger.",
    )
    p_srv.add_argument("--server", default=None, help="Optional default Omnigent server URL.")
    p_srv.add_argument("--token-file", type=Path, default=None, help="Optional mode-0600 bearer token file.")
    p_srv.set_defaults(func=_cmd_serve)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
