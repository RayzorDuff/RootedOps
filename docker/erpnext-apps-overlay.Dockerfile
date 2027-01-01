# Overlay-only Dockerfile for baking RootedOps custom ERPNext apps into an existing
# verified ERPNext image WITHOUT upgrading Frappe, ERPNext, HRMS, or ESS.
ARG BASE_IMAGE=rootedops-erpnext:version-16
FROM ${BASE_IMAGE}

USER root
WORKDIR /home/frappe/frappe-bench

RUN rm -rf /home/frappe/frappe-bench/apps/rootedops_payroll /home/frappe/frappe-bench/apps/rootedops_commerce
COPY erpnext/apps/rootedops_payroll /home/frappe/frappe-bench/apps/rootedops_payroll
COPY erpnext/apps/rootedops_commerce /home/frappe/frappe-bench/apps/rootedops_commerce
RUN chown -R frappe /home/frappe/frappe-bench/apps/rootedops_payroll /home/frappe/frappe-bench/apps/rootedops_commerce

USER frappe

# 0755, not 0644: the mode also applies to the directory COPY creates.
COPY --chmod=0755 flit_core-3.12.0-py3-none-any.whl /opt/build-wheels/
RUN echo 'e7a0304069ea895172e3c7bb703292e992c5d1555dd1233ab7b5621b5b69e62c  /opt/build-wheels/flit_core-3.12.0-py3-none-any.whl' | sha256sum -c - && \
    PIP_NO_INDEX=1 PIP_FIND_LINKS=/opt/build-wheels ./env/bin/pip install --no-cache-dir --no-deps -e apps/rootedops_payroll -e apps/rootedops_commerce && \
    ./env/bin/python -c 'from pathlib import Path; p = Path("sites/apps.txt"); lines = [l.strip() for l in p.read_text().splitlines() if l.strip()] if p.exists() else []; [lines.append(a) for a in ("rootedops_payroll", "rootedops_commerce") if a not in lines]; p.write_text("\n".join(lines) + "\n")' && \
    ./env/bin/python -c 'import importlib.metadata as m, pathlib, rootedops_commerce, rootedops_payroll; \
assert pathlib.Path(rootedops_commerce.__file__).resolve().is_relative_to(pathlib.Path("/home/frappe/frappe-bench/apps/rootedops_commerce")); \
assert pathlib.Path(rootedops_payroll.__file__).resolve().is_relative_to(pathlib.Path("/home/frappe/frappe-bench/apps/rootedops_payroll")); \
apps_txt = pathlib.Path("sites/apps.txt").read_text().splitlines(); \
assert "rootedops_commerce" in apps_txt and "rootedops_payroll" in apps_txt; \
print("OVERLAY_VERIFIED", m.version("rootedops_commerce"), m.version("rootedops_payroll"))' && \
    ./env/bin/python -c 'import rootedops_commerce.live_order, rootedops_commerce.routine_order, rootedops_payroll.hooks'
