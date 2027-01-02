#!/usr/bin/env python3
"""Operator-only preparation of separate AgentWorks Authentik identities.

Run inside the Authentik Django shell using the isolation guide. Staging
creates disabled users; binding only changes the Omnigent application.
No login, password, existing user or service is changed.
"""
import json
import os
import re

from django.db import transaction
from authentik.core.models import Application, Group, User
from authentik.policies.models import PolicyBinding

GROUP = "agentworks-workers"


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def bindings(app):
    return PolicyBinding.objects.filter(target_id=app.pk).order_by("order")


def binding_report(app):
    return {
        "application": app.slug,
        "mode": app.policy_engine_mode,
        "bindings": [
            {
                "order": b.order,
                "enabled": b.enabled,
                "negated": b.negate,
                "expiring": b.expiring,
                "dry_run": getattr(b, "dry_run", None),
                "failure_result": b.failure_result,
                "group": b.group.name if b.group_id else None,
                "user": b.user.username if b.user_id else None,
                "policy": b.policy.name if b.policy_id else None,
            }
            for b in bindings(app)
        ],
    }


def check_group(group, allowed_binding=None):
    require(not group.is_superuser, "Worker group is privileged")
    actual = set(PolicyBinding.objects.filter(group=group).values_list("pk", flat=True))
    expected = {allowed_binding.pk} if allowed_binding is not None else set()
    require(actual == expected, "Worker group has unexpected policy bindings")
    # Inherited group privileges and Authentik RBAC roles must be absent.
    for relation in ("parents", "children", "roles"):
        require(hasattr(group, relation), f"Unknown group schema: {relation}")
        require(not getattr(group, relation).exists(), f"Worker group has {relation}")


def check_user(user, group, email, membership):
    require(user.email == email and not user.is_active
            and not user.has_usable_password() and not user.is_superuser
            and user.type == "internal",
            "Existing identity differs from the disabled staging specification")
    require(set(getattr(user, membership).values_list("pk", flat=True)) == {group.pk},
            "Existing identity has unexpected groups")
    require(not PolicyBinding.objects.filter(user=user).exists(),
            "Existing identity has direct policy bindings")
    require(hasattr(user, "roles") and not user.roles.exists(),
            "Existing identity has direct roles or an unknown schema")


def parse_worker_emails(raw, legacy_domain="", legacy_users=""):
    require(not legacy_domain and not legacy_users,
            "Use AGENTWORKS_IDENTITY_EMAILS instead of the old domain/users variables")
    emails = {}
    for entry in raw.split(","):
        name, sep, domain = entry.strip().partition("@")
        domain = domain.lower()
        require(sep and re.fullmatch(r"ai-[a-z0-9][a-z0-9-]*", name)
                and name != "ai-chat"
                and re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+"
                                 r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", domain),
                "Supply comma-separated ai-* worker email addresses; not ai-chat")
        require(name not in emails, "Duplicate worker name")
        emails[name] = f"{name}@{domain}"
    return emails


def positive_group(binding, group_name):
    return (binding.enabled and not binding.negate and not binding.expiring
            and not getattr(binding, "dry_run", False)
            and not binding.failure_result and binding.group_id
            and binding.group.name == group_name and not binding.user_id
            and not binding.policy_id)


def binding_state(app, rows, operator_group):
    require(operator_group != GROUP, "Operator and worker groups must differ")
    require(bool(rows) and positive_group(rows[0], operator_group),
            "Omnigent operator binding differs from expected")
    if app.policy_engine_mode == "all" and len(rows) == 1:
        return None
    if (app.policy_engine_mode == "any" and len(rows) == 2
            and positive_group(rows[1], GROUP)
            and rows[1].order == rows[0].order + 10):
        return rows[1]
    raise RuntimeError("Omnigent bindings differ from the reviewed configuration")


def new_worker_binding(app, rows, group):
    # dry_run is present in newer releases, but not Authentik 2026.8.7.
    fields = {f.name for f in PolicyBinding._meta.get_fields()}
    optional = {"dry_run": False} if "dry_run" in fields else {}
    binding = PolicyBinding(target_id=app.pk, group=group,
                            order=rows[0].order + 10, enabled=True, negate=False,
                            expiring=False, failure_result=False, **optional)
    # Authentik's non-expiring policy bindings may have a nullable expires
    # field that Django full_clean nevertheless treats as required. Only omit
    # that unused field from validation when the installed model allows NULL.
    if binding.expires is None:
        require(not binding.expiring and PolicyBinding._meta.get_field("expires").null,
                "Unknown Authentik non-expiring binding schema")
        binding.full_clean(exclude=["expires"])
    else:
        binding.full_clean()
    return binding


def configure_binding(action, app, rows, group, worker_binding, operator_group):
    if action in ("bind-plan", "bind"):
        if worker_binding:
            print("BOUND: exact Omnigent worker binding already present; no changes")
            return
        print(json.dumps({"application": app.slug, "mode": "all -> any",
                          "preserve_group": operator_group, "add_group": GROUP,
                          "workers_active": False}))
        binding = new_worker_binding(app, rows, group)
        if action == "bind-plan":
            print("BIND PLAN: no changes; candidate model validation passed")
            return
        binding.save()
        app.policy_engine_mode = "any"
        app.save(update_fields=["policy_engine_mode"])
        require(binding_state(app, list(bindings(app)), operator_group).pk == binding.pk,
                "Unexpected binding after apply")
        check_group(group, binding)
    elif action == "unbind":
        if not worker_binding:
            print("UNBOUND: operator-only configuration already present; no changes")
            return
        # Restore the original semantics before removing the added positive binding.
        app.policy_engine_mode = "all"
        app.save(update_fields=["policy_engine_mode"])
        worker_binding.delete()
        require(binding_state(app, list(bindings(app)), operator_group) is None,
                "Unexpected binding after rollback")
        check_group(group)
    print("BINDING CHANGED: transaction will commit; workers remain disabled")


def run():
    action = os.environ.get("AGENTWORKS_IDENTITY_ACTION", "plan")
    require(action in ("plan", "stage", "bind-plan", "bind", "unbind"),
            "Use plan, stage, bind-plan, bind or unbind")
    emails = parse_worker_emails(os.environ.get("AGENTWORKS_IDENTITY_EMAILS", ""),
                                 os.environ.get("AGENTWORKS_IDENTITY_DOMAIN", ""),
                                 os.environ.get("AGENTWORKS_IDENTITY_USERS", ""))
    names = list(emails)
    operator_group = os.environ.get("AGENTWORKS_OPERATOR_GROUP", "omnigent-operators")

    with transaction.atomic():
        apps = list(Application.objects.all().order_by("slug"))
        for app in apps:
            print(json.dumps(binding_report(app)))
        app = Application.objects.select_for_update().get(slug="omnigent")
        rows = list(bindings(app).select_for_update())
        worker_binding = binding_state(app, rows, operator_group)
        require(Application.objects.filter(slug="agentworks-approval").exists(),
                "AgentWorks approval application not found")

        # Refuse unfamiliar ORM versions before attempting a write.
        membership = next((f.name for f in User._meta.get_fields()
                           if f.name in ("groups", "ak_groups") and f.many_to_many
                           and f.related_model is Group), None)
        require(membership is not None, "Unknown Authentik membership schema")
        require("internal" in dict(User._meta.get_field("type").flatchoices),
                "Unknown Authentik user type schema")

        group = Group.objects.select_for_update().filter(name=GROUP).first()
        existing = list(User.objects.select_for_update().filter(username__in=names))
        for name, email in emails.items():
            require(not User.objects.filter(email__iexact=email)
                    .exclude(username=name).exists(), "Worker address already in use")
        if group:
            check_group(group, worker_binding)
            require(set(u.username for u in existing) == set(names),
                    "Partial staging or pre-existing group: inspect manually")
            require(set(User.objects.filter(**{membership: group}).values_list("username", flat=True))
                    == set(names), "Worker group has unexpected members")
            for user in existing:
                check_user(user, group, emails[user.username], membership)
            if action in ("bind-plan", "bind", "unbind"):
                configure_binding(action, app, rows, group, worker_binding, operator_group)
                return
            print("STAGED: all requested identities already match; no changes")
            return
        require(action in ("plan", "stage") and worker_binding is None,
                "Stage disabled worker identities before configuring bindings")
        require(not existing, "Existing worker identities: refusing to adopt or change them")
        print(json.dumps({"action": action, "group": GROUP, "users": emails,
                          "active": False, "application_grants": []}))
        if action == "plan":
            print("PLAN: no changes")
            return
        group = Group(name=GROUP, is_superuser=False)
        group.full_clean()
        group.save()
        check_group(group)
        for name in names:
            user = User(username=name, name=name, email=emails[name],
                        type="internal", is_active=False)
            user.set_unusable_password()
            user.full_clean()
            user.save()
            getattr(user, membership).add(group)
            check_user(user, group, emails[name], membership)
    print("STAGED: disabled identities only; application access unchanged")


run()
