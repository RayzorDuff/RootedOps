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

RUN ./env/bin/pip install --no-cache-dir --no-deps -e apps/rootedops_payroll -e apps/rootedops_commerce && \
    ./env/bin/python -c 'import importlib.metadata as m, pathlib, rootedops_commerce, rootedops_payroll; \
assert pathlib.Path(rootedops_commerce.__file__).resolve().is_relative_to(pathlib.Path("/home/frappe/frappe-bench/apps/rootedops_commerce")); \
assert pathlib.Path(rootedops_payroll.__file__).resolve().is_relative_to(pathlib.Path("/home/frappe/frappe-bench/apps/rootedops_payroll")); \
print("OVERLAY_VERIFIED", m.version("rootedops_commerce"), m.version("rootedops_payroll"))' && \
    ./env/bin/python -c 'import rootedops_commerce.live_order, rootedops_commerce.routine_order, rootedops_payroll.hooks'
