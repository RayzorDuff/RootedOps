ARG ERPNEXT_IMAGE_TAG=version-16
ARG ERPNEXT_BASE_IMAGE=frappe/erpnext:${ERPNEXT_IMAGE_TAG}
ARG ERPNEXT_HRMS_BRANCH=version-16
ARG ERPNEXT_ESS_BRANCH=version-16

FROM ${ERPNEXT_BASE_IMAGE} AS apps
ARG ERPNEXT_HRMS_BRANCH=version-16
ARG ERPNEXT_ESS_BRANCH=version-16

USER root
RUN apt-get update && apt-get install -y git && rm -rf /var/lib/apt/lists/*

WORKDIR /home/frappe/frappe-bench

# Copy local custom app into the image
COPY erpnext/apps/rootedops_payroll /home/frappe/frappe-bench/apps/rootedops_payroll
RUN chown -R frappe /home/frappe/frappe-bench/apps/rootedops_payroll

COPY erpnext/apps/rootedops_commerce /home/frappe/frappe-bench/apps/rootedops_commerce
RUN chown -R frappe /home/frappe/frappe-bench/apps/rootedops_commerce
COPY docker/fetch-frappe-app.sh /usr/local/bin/fetch-frappe-app.sh
COPY --chmod=0755 docker/erpnext-assets.sh docker/erpnext-entrypoint.sh /usr/local/bin/

USER frappe

# Refresh app repos that are not bundled the way you want
RUN rm -rf apps/hrms apps/employee_self_service && \
    bash /usr/local/bin/fetch-frappe-app.sh apps/hrms https://github.com/frappe/hrms.git "${ERPNEXT_HRMS_BRANCH:-version-16}" && \
    bash /usr/local/bin/fetch-frappe-app.sh apps/employee_self_service https://github.com/nesscale-com/employee_self_service.git "${ERPNEXT_ESS_BRANCH:-version-16}" && \
    ./env/bin/pip install --no-cache-dir -e apps/hrms -e apps/employee_self_service -e apps/rootedops_payroll -e apps/rootedops_commerce

# Bake custom app public asset symlinks into image-owned /home/frappe/frappe-bench/assets
# (frappe/erpnext v16 entrypoint.sh links sites/assets -> /home/frappe/frappe-bench/assets
# on every container startup, eliminating per-container anonymous assets volumes).
RUN if [ -d /home/frappe/frappe-bench/assets ]; then \
      for app in hrms employee_self_service rootedops_payroll rootedops_commerce; do \
        if [ -d "/home/frappe/frappe-bench/apps/${app}/${app}/public" ]; then \
          ln -sfn "/home/frappe/frappe-bench/apps/${app}/${app}/public" "/home/frappe/frappe-bench/assets/${app}"; \
        fi; \
      done; \
      test -d /home/frappe/frappe-bench/assets/rootedops_payroll/js && \
      test -d /home/frappe/frappe-bench/assets/rootedops_commerce/js; \
    fi

# Register all required apps in image sites/apps.txt and fail build before publication
# if any app is only present as source or fails zero-volume import.
RUN ./env/bin/python -c 'from pathlib import Path; p = Path("sites/apps.txt"); lines = [l.strip() for l in p.read_text().splitlines() if l.strip()] if p.exists() else []; [lines.append(a) for a in ("frappe", "erpnext", "hrms", "employee_self_service", "rootedops_payroll", "rootedops_commerce") if a not in lines]; p.write_text("\n".join(lines) + "\n")' && \
    ./env/bin/python -c 'import importlib, importlib.metadata as m, pathlib; apps = pathlib.Path("sites/apps.txt").read_text().splitlines(); required = ("frappe", "erpnext", "hrms", "employee_self_service", "rootedops_payroll", "rootedops_commerce"); [assert_app for a in required for assert_app in (None,) if (a not in apps and (_ for _ in ()).throw(AssertionError(f"Missing {a} in sites/apps.txt")))]; [ (mod := importlib.import_module(a), m.version(a), pathlib.Path(mod.__file__).resolve().is_relative_to(pathlib.Path("/home/frappe/frappe-bench/apps") / a) or (_ for _ in ()).throw(AssertionError(f"Unexpected import path for {a}: {mod.__file__}"))) for a in ("hrms", "employee_self_service", "rootedops_payroll", "rootedops_commerce") ]' && \
    ./env/bin/python -c 'import rootedops_commerce.live_order, rootedops_commerce.routine_order, rootedops_payroll.hooks'

# Front-end dependencies stay in this stage; only the built files reach the image (#369).
FROM apps AS assets
RUN erpnext-assets.sh build

FROM apps
COPY --from=assets --chown=frappe:frappe /home/frappe/frappe-bench/image-assets /home/frappe/frappe-bench/image-assets
RUN erpnext-assets.sh install
ENTRYPOINT ["/usr/local/bin/erpnext-entrypoint.sh"]
