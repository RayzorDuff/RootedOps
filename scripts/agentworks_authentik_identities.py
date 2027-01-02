#!/usr/bin/env python3
"""Operator-only preparation of separate AgentWorks Authentik identities.

Run inside the Authentik Django shell using the isolation guide. No login,
password, application binding, existing identity or service is changed.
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
                "group": b.group.name if b.group_id else None,
                "user": b.user.username if b.user_id else None,
                "policy": b.policy.name if b.policy_id else None,
            }
            for b in bindings(app)
        ],
    }


def check_group(group):
    require(not group.is_superuser, "Worker group is privileged")
    require(not PolicyBinding.objects.filter(group=group).exists(),
            "Worker group already has policy bindings; use a separate reviewed procedure")
    # Inherited group privileges and Authentik RBAC roles must be absent.
    for relation in ("parents", "roles"):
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


def run():
    action = os.environ.get("AGENTWORKS_IDENTITY_ACTION", "plan")
    require(action in ("plan", "stage"), "Use plan or stage")
    emails = parse_worker_emails(os.environ.get("AGENTWORKS_IDENTITY_EMAILS", ""),
                                 os.environ.get("AGENTWORKS_IDENTITY_DOMAIN", ""),
                                 os.environ.get("AGENTWORKS_IDENTITY_USERS", ""))
    names = list(emails)
    operator_group = os.environ.get("AGENTWORKS_OPERATOR_GROUP", "omnigent-operators")

    with transaction.atomic():
        apps = list(Application.objects.all().order_by("slug"))
        for app in apps:
            print(json.dumps(binding_report(app)))
        app = Application.objects.get(slug="omnigent")
        rows = list(bindings(app))
        require(app.policy_engine_mode == "all" and len(rows) == 1,
                "Omnigent bindings differ from the initial operator-only setup")
        b = rows[0]
        require(b.enabled and not b.negate and b.group_id
                and b.group.name == operator_group and not b.user_id and not b.policy_id,
                "Omnigent operator binding differs from expected")
        require(Application.objects.filter(slug="agentworks-approval").exists(),
                "AgentWorks approval application not found")

        # Refuse unfamiliar ORM versions before attempting a write.
        membership = next((f.name for f in User._meta.get_fields()
                           if f.name in ("groups", "ak_groups") and f.many_to_many
                           and f.related_model is Group), None)
        require(membership is not None, "Unknown Authentik membership schema")
        require("internal" in dict(User._meta.get_field("type").flatchoices),
                "Unknown Authentik user type schema")

        group = Group.objects.filter(name=GROUP).first()
        existing = list(User.objects.filter(username__in=names))
        for name, email in emails.items():
            require(not User.objects.filter(email__iexact=email)
                    .exclude(username=name).exists(), "Worker address already in use")
        if group:
            check_group(group)
            require(set(u.username for u in existing) == set(names),
                    "Partial staging or pre-existing group: inspect manually")
            require(set(User.objects.filter(**{membership: group}).values_list("username", flat=True))
                    == set(names), "Worker group has unexpected members")
            for user in existing:
                check_user(user, group, emails[user.username], membership)
            print("STAGED: all requested identities already match; no changes")
            return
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
