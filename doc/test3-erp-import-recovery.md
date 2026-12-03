# Test3 ERP import recovery

The recovered ERP image could not import rootedops_commerce, although its restored
source matched every tracked repository file. The recovery candidate derives from
the exact recovered image and adds the matching source plus persistent Python
import registration. It performs no dependency downloads or migrations.

The candidate passed Frappe, ERPNext, HRMS, payroll and commerce imports without
mounted volumes or network access. After adoption by the isolated ERP web services,
native read-only database access listed all installed applications, including
commerce. HTTP now returns the expected maintenance response rather than the
missing-import error. Maintenance mode and paused scheduling remain enabled;
scheduler and queue workers remain stopped. Normal-mode web acceptance is pending.

Use docker/erpnext-recovery.Dockerfile only after reviewing the source comparison.
Prepare a build context containing that Dockerfile and only Git-tracked commerce
source at its repository-relative path. Pass RECOVERED_ERP_IMAGE as the exact local
image ID or a verified alias, and build with --network=none --pull=false. Verify
imports without mounts before changing generated test configuration. Preserve the
original configuration and images for rollback; adopt the resulting image ID only
in the marked isolated deployment. Never include private configuration or recovered
volume contents in the build context or publish them as evidence.

The regular custom ERP Dockerfile already installs commerce for future normal
builds. This separate recipe retains the recovered dependency baseline during
restoration acceptance. No production deployment or issue completion is implied.
