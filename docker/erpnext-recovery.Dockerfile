# Recovery-only candidate. Pass the exact recovered image ID/local pinned alias.
# Before building, compare ALL tracked commerce source bytes to the restored app
# volume. A mismatch requires review; do not silently upgrade restored code.
ARG RECOVERED_ERP_IMAGE
FROM ${RECOVERED_ERP_IMAGE}
USER root
COPY --chown=frappe:frappe erpnext/apps/rootedops_commerce /home/frappe/frappe-bench/apps/rootedops_commerce
RUN /home/frappe/frappe-bench/env/bin/python -c 'import sysconfig;from pathlib import Path;p=Path(sysconfig.get_path("purelib"))/"rootedops-commerce-volume.pth";p.write_text("/home/frappe/frappe-bench/apps/rootedops_commerce"+chr(10));p.chmod(0o644)'
USER frappe
