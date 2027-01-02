"""Deleting an Omnigent session ends the access bound to it (RootedOps #368; pinned to 0.24.0).

Every deletion path goes through the conversation store's ``delete_conversation``, which is wrapped. An intent is
written to disk *before* the rows are removed, and dropped only after the broker has answered, so a crash or a
broker outage cannot lose a revocation. Only a recorded deletion ever revokes: a session that is merely missing, as
after restoring an older or empty database, is reported for the operator to judge, never revoked. Stop,
disconnects and restarts are not deletions and change nothing.

Archive is reported once the session is still archived after the Undo window and no turn is running, from the
persisted flag alone. The broker acts on it only where the operator turned that on.

Retries run as tasks of the server process with a bounded backoff; there is no new service or timer. What is still
pending after that is replayed at the next start, deletion or launch request.
"""

import asyncio
import json
import logging
import os
from pathlib import Path
import re

LOG = logging.getLogger("rootedops.enforcement")
SESSION = re.compile(r"[A-Za-z0-9_-]{4,128}")
BACKOFF = (5, 15, 60, 300, 900, 1800)
ARCHIVE_DELAY = 30          # well past Omnigent's 8 second Undo window
ARCHIVE_WAIT = 3600         # as upstream: a session archiving itself may finish its turn
MAX_WATCHING = 200          # any request can start a look, so their number is bounded
DEFAULT_STATE = "/data/rootedops-lifecycle"


class Outbox:
    """One small file per deletion that the broker has not yet acknowledged."""

    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        probe = self.directory / ".writable"
        probe.write_text("")  # fail at start-up, not at the first deletion
        probe.unlink()

    def put(self, session_id, ids, confirmed):
        path = self.directory / f"{session_id}.json"
        temporary = self.directory / f".{session_id}.new"
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump({"session_id": session_id, "session_ids": ids, "confirmed": confirmed}, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)

    def drop(self, session_id):
        (self.directory / f"{session_id}.json").unlink(missing_ok=True)

    def pending(self):
        found = []
        for path in sorted(self.directory.glob("*.json")):
            try:
                entry = json.loads(path.read_text(encoding="utf-8"))
                if SESSION.fullmatch(entry["session_id"]):
                    found.append(entry)
            except (OSError, ValueError, KeyError, TypeError):
                LOG.error("unreadable lifecycle record %s: revoke its session by hand", path.name)
        return found


class Lifecycle:
    def __init__(self, store, outbox, call, *, backoff=BACKOFF, archive_delay=ARCHIVE_DELAY):
        """``call(op, args)`` asks the broker's launcher socket and returns its reply."""
        self.store, self.outbox, self.call, self.backoff = store, outbox, call, backoff
        self.tasks = set()
        self.busy = set()  # deletions in progress here: a replay must not drop their intent
        self.archive_delay, self.watching = archive_delay, set()

    async def _broker(self, op, args):
        reply = await asyncio.to_thread(self.call, op, args)
        if not reply.get("ok"):
            raise OSError(reply.get("error") or "refused")
        return reply["result"]

    def subtree(self, session_id):
        found, pending = [session_id], [session_id]
        while pending:
            page = self.store.list_conversations(parent_conversation_id=pending.pop(), kind=None, limit=1000,
                                                 include_archived=True)
            for child in page.data:
                if child.id not in found:
                    found.append(child.id)
                    pending.append(child.id)
        return found

    def wrap(self):
        delete = self.store.delete_conversation

        async def delete_conversation(session_id, *args, **kwargs):
            if not SESSION.fullmatch(session_id or ""):
                return await delete(session_id, *args, **kwargs)
            try:
                ids = await asyncio.to_thread(self.subtree, session_id)
            except Exception:  # noqa: BLE001 - the session itself is what access is bound to
                LOG.exception("could not list the sub-agents of %s", session_id)
                ids = [session_id]
            self.busy.add(session_id)
            try:
                # Before the rows go: if this cannot be written, the deletion fails and can be retried.
                self.outbox.put(session_id, ids, False)
                deleted = await delete(session_id, *args, **kwargs)
                if not deleted:
                    self.outbox.drop(session_id)
                    return deleted
                self.outbox.put(session_id, ids, True)
            finally:
                self.busy.discard(session_id)
            if not await self.send(session_id, ids):
                self.spawn(self.retry(session_id, ids))
            return deleted

        self.store.delete_conversation = delete_conversation

    async def send(self, session_id, ids):
        try:
            result = await self._broker("launch-session-ended", {"session_ids": ids})
        except (OSError, ValueError) as exc:
            LOG.error("access for deleted session %s is NOT yet confirmed revoked: %s", session_id, exc)
            return False
        for receipt in result.get("ended", []):
            LOG.warning("session %s deleted: assignment %s is %s, unconfirmed token revocations: %s", session_id,
                        receipt["id"], receipt["state"], receipt["unconfirmed_revocations"])
        self.outbox.drop(session_id)
        return True

    async def retry(self, session_id, ids):
        for delay in self.backoff:
            await asyncio.sleep(delay)
            if await self.send(session_id, ids):
                return
        LOG.error("giving up for now on session %s; it is retried at the next start or launch request", session_id)

    def watch(self, session_id):
        """Look at one session again after the Undo window. Safe to call for any request about it."""
        if (session_id in self.watching or len(self.watching) >= MAX_WATCHING  # reconciliation finds the rest
                or not SESSION.fullmatch(session_id or "")):
            return
        self.watching.add(session_id)
        self.spawn(self.archived(session_id))

    def running(self, session_id):
        activity = getattr(self.store, "get_session_activity", None)
        row = activity([session_id]).get(session_id) if activity else None
        return getattr(row, "live_status", None) == "running"

    async def archived(self, session_id):
        try:
            waited = 0
            while True:
                await asyncio.sleep(self.archive_delay)
                waited += self.archive_delay
                found = await asyncio.to_thread(self.store.get_conversation, session_id)
                if found is None or not getattr(found, "archived", False):
                    return
                if waited >= ARCHIVE_WAIT or not await asyncio.to_thread(self.running, session_id):
                    break
            result = await self._broker("launch-session-archived", {"session_ids": [session_id]})
            for receipt in result.get("ended", []):
                LOG.warning("session %s archived: assignment %s is %s, unconfirmed token revocations: %s",
                            session_id, receipt["id"], receipt["state"], receipt["unconfirmed_revocations"])
        except Exception as exc:  # noqa: BLE001 - the next reconciliation looks again
            LOG.error("access for archived session %s is NOT yet confirmed revoked: %s", session_id, exc)
        finally:
            self.watching.discard(session_id)

    def spawn(self, coroutine):
        task = asyncio.get_running_loop().create_task(coroutine)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def reconcile(self):
        """Replay unacknowledged deletions, then report bound sessions that Omnigent no longer has."""
        for entry in await asyncio.to_thread(self.outbox.pending):
            session_id = entry["session_id"]
            if session_id in self.busy:
                continue
            if not entry.get("confirmed"):
                # Interrupted between intent and deletion: only the store knows which happened.
                if await asyncio.to_thread(self.store.get_conversation, session_id) is not None:
                    self.outbox.drop(session_id)
                    continue
            await self.send(session_id, entry.get("session_ids") or [session_id])
        try:
            bound = (await self._broker("launch-bound-sessions", {}))["sessions"]
            missing = []
            for session_id in bound:
                found = await asyncio.to_thread(self.store.get_conversation, session_id)
                if found is None:
                    missing.append(session_id)
                elif getattr(found, "archived", False):  # archived while this server was down, or unnoticed
                    self.watch(session_id)
            if missing:
                LOG.error("access is bound to sessions Omnigent does not have: %s. Nothing was revoked; if they "
                          "were deleted, run: rootedops-github end-session SESSION_ID", ", ".join(missing))
                await self._broker("launch-orphans", {"session_ids": missing})
        except Exception as exc:  # noqa: BLE001 - reporting must never take the server down
            LOG.warning("access reconciliation was not possible: %s", exc)
