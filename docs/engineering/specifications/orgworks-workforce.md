# OrgWorks workforce specification

Status: synthetic only. No adapter for ERPNext, Documenso, a calendar or
notifications exists, and nothing is deployed.

These modules extend the [OrgWorks ledger](orgworks.md) with employee
onboarding ([#186](https://github.com/RayzorDuff/RootedOps/issues/186)),
self-service attendance and salary slips
([#185](https://github.com/RayzorDuff/RootedOps/issues/185)), ten-minute reviews
([#184](https://github.com/RayzorDuff/RootedOps/issues/184)) and
organization-owned calendars
([#164](https://github.com/RayzorDuff/RootedOps/issues/164)). Rooted Psyche
booking and polls ([#17](https://github.com/RayzorDuff/RootedOps/issues/17))
are unchanged.

## Structure

| Topic | Design |
| --- | --- |
| Source | `integrations/orgworks/workforce/`, applied after the OrgWorks migrations and never by them |
| Reused from #178 | `person`, `identity`, `membership`, `step_state` and the claim, lease and finish pattern |
| New state | Schema `orgworks_workforce`. The #178 tables and functions are unchanged |
| Execution | n8n claims one step, calls a provider adapter and records a typed outcome |
| Service access | The gateway role calls actor functions. `orgworks_workforce_worker` calls worker functions. Neither can read tables |
| Individual access | The gateway resolves the actor from issuer and subject. Every function then checks role and membership |

The #178 request table is not reused because it requires a mailbox address and
approval reserves that mailbox.

## Roles

| Role | Organization | Can |
| --- | --- | --- |
| `employee` | Dank Mushrooms | Punch, request corrections, read own attendance and slips |
| `practitioner` | Rooted Psyche | Take part in own reviews |
| `reviewer` | Both | Schedule reviews and read those they take part in |
| `hr_admin` | Dank Mushrooms | Submit onboarding; decide onboarding and corrections |
| `payroll_admin` | Dank Mushrooms | Confirm payroll setup. Cannot read slips here |
| `calendar_admin` | Dank Mushrooms | Turn publication on or off for each calendar |

An OrgWorks provisioning administrator has none of these roles. The deployment
operator writes grants from approved Authentik groups
([#139](https://github.com/RayzorDuff/RootedOps/issues/139)). Ending the #178
membership stops access and unclaimed work immediately. It does not disable the
ERPNext user; that needs its own adapter.

## Rules by module

**Onboarding.** A second HR administrator approves. Work waits until the person
has a linked identity. Steps create the ERPNext employee and user, then send the
agreement and withholding form through Documenso. Only a worker can record a
signature, and only for the document that request sent. Payroll setup and final
readiness are manual checkpoints. No function accepts tax, bank or form content.

**Attendance.** ERPNext owns check-ins. The server sets the punch time. A
correction needs approval from someone else and carries the version the employee
saw. The ERPNext adapter must check, in one transaction, that:

1. the check-in belongs to the employee;
2. neither the old nor the new local date is in processed payroll;
3. the version is current; and
4. no other check-in has the same time.

A refusal is recorded as `not_owner`, `payroll_locked`, `stale_record` or
`duplicate_record`, and HR can retry after review.

**Salary slips.** OrgWorks stores no slip or attendance history. The gateway
issues a ticket that lasts one minute and works once. The adapter redeems it and
queries ERPNext by both employee and slip, so another employee's slip looks the
same as a missing one.

**Reviews.** `review_authority` names the one system that sends reminders and
accepts submissions. It starts as `mushroomprocess` for Dank Mushrooms and unset
for Rooted Psyche, which keeps this module closed. Only the two participants can
read notes; HR cannot. Notes never reach n8n.

**Calendars.** One source system owns each purpose. Events have a stable source
ID and an increasing version, so repeats and late arrivals are harmless. Events
are `forecast`, `confirmed` or `cancelled`, and no field accepts free text, which
keeps customer details out. Publication is off until the calendar administrator
enables it. Calendars are never the record for inventory or finance.

## Worker contract

- The payload from `claim()` is all an adapter receives. It excludes names,
  correction reasons and review notes.
- Use the request ID and step name as the provider idempotency key. Look up an
  existing result before creating anything.
- A lease lasts five minutes. A late result is rejected. After five attempts
  the step needs a person.
- A calendar adapter must refuse to replace a newer version with an older one.
- Restores arrive without service grants. Review open work before granting them.

## Before live use

| Gate | Needed |
| --- | --- |
| Foundation | #178 accepted and merged, with Authentik groups mapped to these roles (#139) |
| Interface | Gateway routes and Appsmith pages, including mobile checks |
| ERPNext | An adapter with a dedicated integration identity, tested on a disposable site |
| Payroll lock | Owner decision on which Payroll Entry and Salary Slip states lock a date, and how night shifts that cross a cycle are treated |
| ERPNext settings | Site time zone and the company holiday list, which #185 reports missing |
| Documenso | Templates, signing webhook verification and retention rules |
| Reviews | Inventory of the MushroomProcess workflow, then migration, rollback and a single cutover of `review_authority` |
| Calendars | Backend choice after testing Google and CalDAV sharing, time zones, token refresh and cancellation |
| Privacy | Retention period for correction reasons and review notes |

## Verify

The suite starts a disposable PostgreSQL. Set `ORGWORKS_PG_BIN` if the server
binaries are not under `/usr/lib/postgresql`. The n8n test needs Docker and is
required in CI.

```bash
python3 tests/orgworks/test_workforce.py
```
