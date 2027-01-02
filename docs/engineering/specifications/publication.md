# Publication contracts

BookWorks owns canonical content and approval. RootedOps transports, validates and stages approved artifacts into WordPress. An artifact receipt binds reviewed content/checksums; media roles and source identity must survive transport. Installation of a renderer/plugin is not approval to publish content or change menus.

Draft staging preserves managed page identity and refuses unrelated/unauthorized collisions. Published-page promotion/adoption is a separate reviewed operation with prior-state preservation and rollback. A workflow that only supports drafts must not be used to replace a published page. Concurrent writes, manual edits and repeated promotions must not silently lose state.

The original-HTML renderer uses a controlled same-origin iframe and simple basename; it does not accept arbitrary remote/path input. Only approved HTML is safe in that trust boundary. A separately bound original-HTML approval receipt is required by the opt-in deployment path.

## Original-HTML lifecycle

`scripts/bookworks_original_html.py` validates the release (`scripts/bookworks_release.py`), then sends the validated bytes to `scripts/bookworks_original_html.php`, one process inside the WordPress container. The `deploy_` and `promote_` shell commands limit which modes can be used. A release's own `deploy.sh` can call the Python program through `BOOKWORKS_DEPLOY_COMMAND`.

- **Validation:** payload, media manifest, every media file, HTML and both approval receipts must agree on checksums, publication, source commit and slug. Only the HTML file is served, so relative images or stylesheets are reported.
- **Identity:** a page is managed through `_bookworks_original_key` and must hold exactly the renderer shortcode for its slug. `stage` changes drafts only; `promote` and `rollback` change published pages only. Nothing changes a page's ID, slug, title, content or status.
- **Order of a change:** under a lock, the old and new files are stored by checksum, the change is announced in `_bookworks_original_pending`, one rename replaces the file, and a `_bookworks_original_event` row records it. After an interruption the served file is always one complete version, and the next change completes or discards the announcement.
- **Record:** each event holds the action, new and previous checksums and source commits, approval receipt checksum, operator and time. The last event states what should be served; any other file is refused as an outside change.
- **Rollback** accepts only a version this page has served. Replaced files are in `bookworks/.approved-history/SLUG/`, denied to web requests by `.htaccess`. Candidates for preview are kept apart from them and are served only to a user who may edit the page.
- **Renderer:** replacing an installed plugin that differs from the checkout needs `--update-plugin`, because it affects published pages.

`tests/test_bookworks_original_html.py` runs the lifecycle, including adoption, conflicts and a process that ends at each step of a change, against a small fake WordPress. `tests/bookworks_original_html_acceptance.py` runs the same cases against a disposable WordPress on a GitHub-hosted runner and adds page rendering, preview permissions and container replacement. Require the second before relying on a change to the helper or the renderer.

Protected board publication additionally enforces application/file authorization; ordinary public media URLs are not a confidential storage mechanism. Public fundraising widgets and presentation remain separate from canonical BookWorks body content.

Sources: `wordpress/`, `scripts/deploy_bookworks_*`, `scripts/promote_bookworks_*`, approval/check helpers and BookWorks artifact contracts. Earlier adapter-specific detail remains in [source records](../archive/README.md). Current tasks: [websites and publication](../../operations/websites-and-publication.md).
