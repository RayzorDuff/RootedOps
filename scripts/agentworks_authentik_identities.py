#!/usr/bin/env python3
"""Operator-only preparation and activation of separate AgentWorks Authentik identities.

Run inside the Authentik Django shell as the isolation guide shows. One action per run, in one transaction:

  plan, status, access, bind-plan, claims-plan   read-only
  stage          create disabled users with unusable passwords in a nonprivileged group
  bind, unbind   let that group into the Omnigent application, or take it out again
  claims         make the Omnigent provider able to report a verified address
  set-password   one disabled worker; the password is read from standard input
  activate       one worker, only after every access check passes
  deactivate     one worker; also ends its Authentik sessions and tokens

Users are never adopted or matched by address alone: a worker is its username, and set-password and activate
also require its immutable Authentik UUID as shown by status. No mailbox is needed or created.
"""
import json
import os
import re
import sys

from django.db import transaction
from django.test import RequestFactory
from authentik.core.models import Application, AuthenticatedSession, Group, Source, Token, User
from authentik.policies.engine import PolicyEngine
from authentik.policies.models import PolicyBinding
from authentik.providers.oauth2.models import (AccessToken, AuthorizationCode, OAuth2Provider, RefreshToken,
                                               ScopeMapping)

GROUP = "agentworks-workers"
APPLICATION = "omnigent"
MARKER = "email_verified_address"
STOCK_EMAIL_MAPPING = "goauthentik.io/providers/oauth2/scope-email"
MAPPING_NAME = "RootedOps - Omnigent verified email"
# Must equal config/authentik/omnigent_verified_email.py; a test compares them.
MAPPING = """address = request.user.attributes.get("email_verified_address", "")
return {"email": request.user.email, "email_verified": bool(address) and address == request.user.email}"""
MIN_PASSWORD = 24
ACTIONS = ("plan", "stage", "bind-plan", "bind", "unbind", "status", "access", "claims-plan", "claims",
           "set-password", "activate", "deactivate")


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
    require(user.email == email and not user.is_superuser and user.type == "internal",
            "Existing identity differs from the staging specification")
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


def state_of(user):
    if user.is_active:
        return "active"
    return "disabled, password set" if user.has_usable_password() else "staged"


def describe(user):
    return {"user": user.username, "email": user.email, "uuid": str(user.uuid), "state": state_of(user),
            "verified_marker": user.attributes.get(MARKER) == user.email}


def selected(users):
    """The one worker a credential or activation action names, pinned to its immutable identifier."""
    name = os.environ.get("AGENTWORKS_IDENTITY_USER", "")
    require(name in users, "Set AGENTWORKS_IDENTITY_USER to one of the listed workers")
    return users[name]


def pinned(user):
    require(os.environ.get("AGENTWORKS_IDENTITY_UUID", "") == str(user.uuid),
            "Set AGENTWORKS_IDENTITY_UUID to the UUID that status shows for this worker")
    return user


def provider_of(app):
    provider = OAuth2Provider.objects.filter(application=app).first()
    require(provider is not None, "The Omnigent application has no OAuth2 provider")
    return provider


def email_mappings(provider):
    return list(ScopeMapping.objects.filter(provider=provider, scope_name="email"))


def claim_request(user):
    request = RequestFactory().get("/")
    request.user = user
    return request


def verified_claim(provider, user):
    """What the Omnigent provider would say about this user's address, by running its installed mappings.

    The marker activation records is set on this in-memory copy only, unless activation saves it.
    """
    mappings = email_mappings(provider)
    if len(mappings) != 1:
        return False, f"{len(mappings)} email mappings on the provider; exactly one is supported"
    before = dict(user.attributes)
    user.attributes = dict(before, **{MARKER: user.email})
    try:
        claims = mappings[0].evaluate(user=user, request=claim_request(user), provider=provider) or {}
    finally:
        user.attributes = before
    if claims.get("email") != user.email or claims.get("email_verified") is not True:
        return False, f"mapping {mappings[0].name!r} does not report this address as verified"
    if not getattr(provider, "include_claims_in_id_token", True):
        return False, "the provider leaves claims out of the ID token"
    return True, mappings[0].name


def admitted(user):
    """Applications this user passes. One with no bindings admits everybody."""
    found = []
    for app in Application.objects.all().order_by("slug"):
        engine = PolicyEngine(app, user)
        engine.use_cache = False
        engine.build()
        if engine.passing:
            found.append(app.slug)
    return found


def self_service(user):
    """Identity fields the user could change for themselves. The address is the Omnigent identity."""
    from authentik.tenants.utils import get_current_tenant
    tenant = get_current_tenant()
    attributes = {}
    for group in user.all_groups():
        attributes.update(group.attributes)
    attributes.update(user.attributes)
    return [field for field in ("email", "username")
            if attributes.get(f"goauthentik.io/user/can-change-{field}",
                              getattr(tenant, f"default_user_change_{field}"))]


def linking_sources():
    accepted = set(filter(None, os.environ.get("AGENTWORKS_ACCEPT_SOURCE_LINKING", "").split(",")))
    return sorted(source.slug for source in Source.objects.filter(enabled=True)
                  if str(source.user_matching_mode).startswith(("email_link", "username_link"))
                  and source.slug not in accepted)


def readiness(provider, user):
    """Everything that must hold before this worker may sign in. An empty list means ready."""
    problems = []
    apps = admitted(user)
    if apps != [APPLICATION]:
        extra = sorted(set(apps) - {APPLICATION})
        problems.append("also admitted to: " + ", ".join(extra) if extra else "not admitted to Omnigent")
    if user.is_superuser or user.has_perm("authentik_rbac.access_admin_interface"):
        problems.append("has administrative access to Authentik")
    changeable = self_service(user)
    if changeable:
        problems.append("can change its own " + " and ".join(changeable))
    sources = linking_sources()
    if sources:
        problems.append("sources that link accounts by matching address or name: " + ", ".join(sources))
    verified, why = verified_claim(provider, user)
    if not verified:
        problems.append(why)
    return problems


def claims(action, provider, users, operator_group):
    mappings = email_mappings(provider)
    if all(verified_claim(provider, user)[0] for user in users.values()):
        print("CLAIMS: the installed mapping already reports verified workers; no changes")
        return
    require([m.managed for m in mappings] == [STOCK_EMAIL_MAPPING],
            "The Omnigent provider has its own email mapping, which may carry your operator login. It was not "
            "replaced: make it report email_verified when the attribute email_verified_address equals the "
            "user's email, as config/authentik/omnigent_verified_email.py does, then run access")
    operators = list(User.objects.filter(is_active=True, **{f"{membership_field()}__name": operator_group}))
    before = {u.pk: mappings[0].evaluate(user=u, request=claim_request(u), provider=provider) for u in operators}
    print(json.dumps({"provider": provider.name, "replace": mappings[0].name, "with": MAPPING_NAME}))
    if action == "claims-plan":
        print("CLAIMS PLAN: no changes")
        return
    mapping = ScopeMapping.objects.filter(name=MAPPING_NAME).first()
    if mapping is None:
        mapping = ScopeMapping(name=MAPPING_NAME, scope_name="email", expression=MAPPING)
        mapping.save()
    require(mapping.scope_name == "email" and mapping.expression.strip() == MAPPING,
            "A mapping of that name exists with other content")
    provider.property_mappings.remove(mappings[0])
    provider.property_mappings.add(mapping)
    for user in operators:  # nobody who could sign in may stop being able to
        after = mapping.evaluate(user=user, request=claim_request(user), provider=provider)
        require(after["email"] == before[user.pk].get("email")
                and (after["email_verified"] or not before[user.pk].get("email_verified")),
                "The replacement would change an operator's claims")
    print("CLAIMS CHANGED: the stock mapping was replaced on the Omnigent provider only")


def set_password(user):
    require(not user.is_active, "Deactivate the worker before replacing its password")
    password = sys.stdin.readline().rstrip("\n")
    require(len(password) >= MIN_PASSWORD and password == password.strip(),
            f"Supply a generated password of at least {MIN_PASSWORD} characters on standard input")
    for other in User.objects.filter(**{f"{membership_field()}__name": GROUP}).exclude(pk=user.pk):
        require(not other.has_usable_password() or not other.check_password(password),
                "Each worker needs its own password")
    user.set_password(password)
    user.save()
    print(f"PASSWORD SET: {user.username} stays disabled")


def activate(app, provider, user):
    require(user.has_usable_password(), "Run set-password first")
    problems = readiness(provider, user)
    require(not problems, f"{user.username} is not ready: " + "; ".join(problems))
    user.attributes = dict(user.attributes, **{MARKER: user.email})
    user.is_active = True
    user.save()
    print(f"ACTIVATED: {user.username} may sign in to Omnigent and no other application")


def deactivate(user):
    """Deliberately tolerant of drift: this is how access is taken away when something is wrong."""
    user.is_active = False
    user.attributes = {k: v for k, v in user.attributes.items() if k != MARKER}
    user.save()
    for model in (AuthorizationCode, AccessToken, RefreshToken, Token):
        model.objects.filter(user=user).delete()
    for session in AuthenticatedSession.objects.filter(user=user):
        session.session.delete()
    print(f"DEACTIVATED: {user.username}. Sessions Omnigent already issued last until they expire; "
          "rotate its cookie secret to end them now")


def membership_field():
    # Refuse unfamiliar ORM versions before attempting a write.
    found = next((f.name for f in User._meta.get_fields()
                  if f.name in ("groups", "ak_groups") and f.many_to_many and f.related_model is Group), None)
    require(found is not None, "Unknown Authentik membership schema")
    return found


def run():
    action = os.environ.get("AGENTWORKS_IDENTITY_ACTION", "plan")
    require(action in ACTIONS, "Use one of: " + ", ".join(ACTIONS))
    emails = parse_worker_emails(os.environ.get("AGENTWORKS_IDENTITY_EMAILS", ""),
                                 os.environ.get("AGENTWORKS_IDENTITY_DOMAIN", ""),
                                 os.environ.get("AGENTWORKS_IDENTITY_USERS", ""))
    names = list(emails)
    operator_group = os.environ.get("AGENTWORKS_OPERATOR_GROUP", "omnigent-operators")

    if action == "deactivate":
        with transaction.atomic():
            name = os.environ.get("AGENTWORKS_IDENTITY_USER", "")
            user = User.objects.select_for_update().filter(username=name).first()
            # Not by address, which may be what went wrong: a listed name that is still in the worker group,
            # or that the operator pins by UUID.
            require(name in emails and user is not None
                    and (os.environ.get("AGENTWORKS_IDENTITY_UUID", "") == str(user.uuid)
                         or User.objects.filter(pk=user.pk, **{f"{membership_field()}__name": GROUP}).exists()),
                    "That is not one of the listed workers")
            deactivate(user)
        return

    with transaction.atomic():
        if action in ("plan", "stage", "bind-plan", "bind", "unbind"):
            for app in Application.objects.all().order_by("slug"):
                print(json.dumps(binding_report(app)))
        app = Application.objects.select_for_update().get(slug=APPLICATION)
        rows = list(bindings(app).select_for_update())
        worker_binding = binding_state(app, rows, operator_group)
        require(Application.objects.filter(slug="agentworks-approval").exists(),
                "AgentWorks approval application not found")

        membership = membership_field()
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
            users = {user.username: user for user in existing}
            if action in ("bind-plan", "bind", "unbind"):
                require(action == "bind-plan" or (action == "bind" and worker_binding)
                        or not any(u.is_active for u in existing), "Deactivate every worker first")
                configure_binding(action, app, rows, group, worker_binding, operator_group)
            elif action in ("plan", "stage"):
                print("STAGED: all requested identities already match; no changes")
            elif action == "status":
                print(json.dumps({"workers": [describe(users[n]) for n in names],
                                  "bound": worker_binding is not None}))
            else:
                require(worker_binding is not None, "Bind the worker group to Omnigent first")
                provider = provider_of(app)
                if action == "access":
                    report = {n: readiness(provider, users[n]) for n in names}
                    print(json.dumps({"access": report}))
                    print("ACCESS: READY" if not any(report.values()) else "ACCESS: BLOCKED")
                elif action in ("claims-plan", "claims"):
                    claims(action, provider, users, operator_group)
                elif action == "set-password":
                    set_password(pinned(selected(users)))
                else:
                    activate(app, provider, pinned(selected(users)))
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
