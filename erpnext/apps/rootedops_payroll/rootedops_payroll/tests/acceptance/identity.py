"""Which payroll code a process runs: the image, the apps volume, the backend and the workers."""

import hashlib
import pathlib
import sys
import time


def code_identity(root=None):
    root = pathlib.Path(root) if root else pathlib.Path(__file__).resolve().parents[2]
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
            digest.update(f"{path.relative_to(root).as_posix()}\0".encode())
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def verify_workers(site, expected):
    """Ask each queue's running worker which code it loaded from."""
    import frappe

    frappe.init(site=site)
    frappe.connect()
    doctype = "RootedOps Salary Slip Notification"
    assert frappe.db.exists("DocType", doctype) and frappe.db.table_exists(doctype), f"{doctype} was not migrated"
    print(f"PASS {doctype} is migrated")
    for queue in ("short", "long"):
        job = frappe.enqueue("rootedops_payroll.tests.acceptance.identity.code_identity", queue=queue)
        for _attempt in range(120):
            if job.get_status(refresh=True) in ("finished", "failed"):
                break
            time.sleep(1)
        assert job.get_status() == "finished", (queue, job.get_status())
        assert job.return_value() == expected, (queue, job.return_value(), expected)
        print(f"PASS a worker on the {queue} queue runs {expected[:12]}")
    frappe.destroy()


if __name__ == "__main__":
    if len(sys.argv) > 2:
        verify_workers(*sys.argv[1:])
    else:
        print(code_identity(*sys.argv[1:]))
