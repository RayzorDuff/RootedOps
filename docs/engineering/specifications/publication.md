# Publication contracts

BookWorks owns canonical content and approval. RootedOps transports, validates and stages approved artifacts into WordPress. An artifact receipt binds reviewed content/checksums; media roles and source identity must survive transport. Installation of a renderer/plugin is not approval to publish content or change menus.

Draft staging preserves managed page identity and refuses unrelated/unauthorized collisions. Published-page promotion/adoption is a separate reviewed operation with prior-state preservation and rollback. A workflow that only supports drafts must not be used to replace a published page. Concurrent writes, manual edits and repeated promotions must not silently lose state.

The original-HTML renderer uses a controlled same-origin iframe and simple basename; it does not accept arbitrary remote/path input. Only approved HTML is safe in that trust boundary. A separately bound original-HTML approval receipt is required by the opt-in deployment path. Plugin activation/manual page setup and complete relative asset packaging must be checked against the selected adapter; they are not implicitly handled by copying the HTML.

Protected board publication additionally enforces application/file authorization; ordinary public media URLs are not a confidential storage mechanism. Public fundraising widgets and presentation remain separate from canonical BookWorks body content.

Sources: `wordpress/`, `scripts/deploy_bookworks_*`, `scripts/promote_bookworks_*`, approval/check helpers and BookWorks artifact contracts. Earlier adapter-specific detail remains in [source records](../archive/README.md). Current tasks: [websites and publication](../../operations/websites-and-publication.md).
