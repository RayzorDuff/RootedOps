#!/usr/bin/env bash
# Publish the image's built assets before the service starts (#369, #425).
# An image that declares sites/assets a volume gives every container its own copy, and Compose
# carries that copy over to the next image. Files are copied, not linked, so that an older
# image started on the same volume still finds everything the copy refers to.
set -euo pipefail
bench_dir=/home/frappe/frappe-bench
staged=$bench_dir/image-assets
assets=$bench_dir/sites/assets

if [ -d "$staged" ] && [ ! -d "$bench_dir/assets" ] && [ -d "$assets" ]; then
  for app in hrms employee_self_service rootedops_payroll rootedops_commerce; do
    rm -rf "$assets/.$app.new"
    cp -a "$staged/$app" "$assets/.$app.new"
    rm -rf "${assets:?}/$app"
    mv "$assets/.$app.new" "$assets/$app"
  done
  for file in assets.json assets-rtl.json; do
    [ ! -f "$staged/$file" ] || { cp "$staged/$file" "$assets/.$file.new" && mv "$assets/.$file.new" "$assets/$file"; }
  done
fi
# The shared apps volume hides the image's copy of the /hrms and /roster pages.
if [ -w "$bench_dir/apps/hrms/hrms/www" ]; then
  for page in "$staged"/www/*.html; do
    [ -f "$page" ] || continue
    target=$bench_dir/apps/hrms/hrms/www/$(basename "$page")
    cmp -s "$page" "$target" || { cp "$page" "$target.$$" && mv "$target.$$" "$target"; }
  done
fi

# Setting an entrypoint clears the base image's command; restore it when none is given.
if [ $# -eq 0 ]; then
  if command -v start.sh >/dev/null; then
    set -- start.sh
  else
    set -- "$bench_dir/env/bin/gunicorn" "--chdir=$bench_dir/sites" --bind=0.0.0.0:8000 --threads=4 \
      --workers=2 --worker-class=gthread --worker-tmp-dir=/dev/shm --timeout=120 --preload frappe.app:application
  fi
fi
# Newer base images have an entrypoint of their own.
[ ! -x /usr/local/bin/entrypoint.sh ] || exec /usr/local/bin/entrypoint.sh "$@"
exec "$@"
