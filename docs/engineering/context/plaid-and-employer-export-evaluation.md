# Plaid profiles and Colorado wage exports: evaluation

Source review and synthetic tests of `main` at `29ed731735d34cceb110a6baedd737da80296bd5` for RootedOps #7 and #19. No bank, Plaid or state account was contacted, and no employer data was read. This is a software review, not tax, filing or financial advice.

## Multiple Plaid connection profiles (#7)

The credential boundary is built and in use. `tests/test_plaid_two_profiles.py` adds the missing end-to-end check with two profiles in different environments, from the profile record to the HTTP request.

| Criterion | State |
| --- | --- |
| Each Item uses only its profile's client and environment | Tested with two simultaneous profiles |
| A failing, disabled or unresolvable profile does not stop the other | Tested |
| Changing the default profile changes no Item | Tested |
| Link and token exchange stay in the selected profile | Tested |
| Independent cursors, overlap protection and reconciled transactions | Tested earlier in `test_plaid_production_sync.py` |
| Errors, plans and object text carry no credential or token | Tested |
| Historical import records its profile | Tested earlier in `test_plaid_history_profile.py` |
| Webhooks | No Plaid webhook handler exists; synchronization polls. Nothing to make profile-aware |
| Item removal | Only the historical import removes its temporary Item. There is no operator action for a live Item |
| A second credential set in production | Not established |

Gaps, in suggested order:

1. **A profile with linked Items can still be pointed elsewhere.** A System Manager can change its environment or credential references, which sends existing tokens to another credential context. Plaid refuses them, so this stops synchronization rather than mixing data. Refuse an environment change while Items are linked; allow a reference change only after a read-only check with the new values.
2. **HR Manager can read and export profiles.** They hold references, not credentials, but that role does not need them.
3. **No single status page** lists each profile, whether its credentials resolve and its number of Items. `get_plaid_profile_status` returns most of this.
4. **No controlled relink** between profiles. Until one exists, an Item moves only by linking again.

Before a second profile is enabled, an operator must confirm its Plaid account and terms, add its two secrets outside Git, link one Item, and run `production_sync_dry_run` before any import.

## Colorado wage exports (#19)

Two exporters exist: a UI staging file and the 35-column FAMLI file. Neither can be called over HTTP; both run from the bench. They had no tests. `tests/test_colorado_wage_exports.py` now covers contents, refusals, file privacy and output.

**Fixed.** Both accepted any absolute path, including a site's public files, where the web server would publish Social Security numbers. They now refuse public folders and assets, also through a link. The UI exporter now creates its folder as private, as the FAMLI exporter did.

Limits to settle before relying on a file without manual review:

- The UI file is a staging file and says so (`upload_ready: false`). It is not the state's upload layout.
- UI checks only that a number has nine digits. FAMLI also checks its format.
- Neither file detects two employees with the same number.
- The FAMLI file always states Colorado as the business state and never marks an amended return.
- UI splits the full name on spaces, so names with several parts can be wrong. FAMLI uses the separate name fields.
- Monthly employment flags come from slip periods and need review.

### Recommended download

Add one server method per file kind, and a button on the Quarterly Payroll Tax Report. Agree on it with the payroll work in #386 first, because that work changes the same application.

- POST only, for HR Manager or System Manager, with read access to that Company and every included Employee, and read access to the protected number's permission level.
- Build the file in a private temporary folder, send it as a download that is not cached, and delete it. Never create a File record.
- Record who, company, period, kind and row count in the native Access Log. Record no names, numbers or amounts.
- Test a user restricted to another company, a user without the permission level, a repeated request and a failure halfway.

Filing, payment and portal feedback stay manual. Keep filing history and evidence in the private register.

## Gates that remain

- **Private data:** a comparison with real quarters and portal acceptance, by the employer, outside this repository.
- **Operator:** a second Plaid credential set, and production verification that Items, cursors and transaction counts are unchanged.
- **Payroll 2027 (#359):** the January pay cycles are verified there, not here.
