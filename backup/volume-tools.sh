#!/usr/bin/env bash
# Source-only helpers; DOCKER_BIN follows the existing backup script convention.
resolve_mounted_volume() {
  local container="$1" destination="$2"
  $DOCKER_BIN inspect --format '{{json .Mounts}}' "$container" | python3 -c '
import json,sys
mounts=json.load(sys.stdin)
matches=[m for m in mounts if m.get("Destination")==sys.argv[1]]
if len(matches)!=1 or matches[0].get("Type")!="volume" or not matches[0].get("Name"):
    raise SystemExit("Expected exactly one named volume at configured container mount")
print(matches[0]["Name"])
' "$destination"
}

validate_volume_archive() {
  python3 - "$1" "${2:-required}" <<'PY'
import posixpath,re,sys,tarfile
archive_name=posixpath.basename(sys.argv[1])
# Frappe creates these exact absolute asset links inside the sites volume
# (v16 entrypoint.sh links sites/assets -> /home/frappe/frappe-bench/assets;
# earlier releases link assets/frappe and assets/erpnext inside sites).
# Allow them only in that archive, at these exact paths and targets.
frappe_asset_links={
    'assets': '/home/frappe/frappe-bench/assets',
    'assets/frappe': '/home/frappe/frappe-bench/apps/frappe/frappe/public',
    'assets/erpnext': '/home/frappe/frappe-bench/apps/erpnext/erpnext/public',
} if archive_name=='erpnext_sites.tgz' else {}
frappe_app_links={
    'frappe/frappe/public/node_modules': '/home/frappe/frappe-bench/apps/frappe/node_modules',
    'erpnext/erpnext/public/node_modules': '/home/frappe/frappe-bench/apps/erpnext/node_modules',
} if archive_name=='erpnext_apps.tgz' else {}
frappe_nested_asset_links={}
if re.fullmatch(r'erpnext_assets_[0-9]{2}\.tgz',archive_name):
    # These exact public asset links intentionally point into the restored apps
    # volume outside this child archive. No other escaping links are permitted.
    for app in ('frappe','erpnext','hrms','employee_self_service','rootedops_payroll','rootedops_commerce'):
        frappe_nested_asset_links[app]={
            '/home/frappe/frappe-bench/apps/'+app+'/'+app+'/public',
            '../../apps/'+app+'/'+app+'/public',
        }
with tarfile.open(sys.argv[1],'r:gz') as archive:
    members=archive.getmembers()
    # Authentik creates a /data/media -> /media redirect in its optional
    # application-data volume. Allow only that exact link in that archive.
    # No member may live underneath it: extraction must never write through
    # the link to the container's absolute /media directory.
    if archive_name == 'erpnext_sites.tgz' and any(
        posixpath.normpath(m.name) == 'assets' and m.issym() and m.linkname == '/home/frappe/frappe-bench/assets'
        for m in members
    ) and any(posixpath.normpath(m.name).startswith('assets/') for m in members):
        raise SystemExit('Unsafe archive member underneath ERPNext v16 assets symlink')
    if archive_name == 'authentik_data.tgz' and any(
        posixpath.normpath(m.name) == 'media' and m.issym() and m.linkname == '/media'
        for m in members
    ) and any(posixpath.normpath(m.name).startswith('media/') for m in members):
        raise SystemExit('Unsafe archive member underneath Authentik media symlink')
    if sys.argv[2]!='allow-empty' and not any(m.isfile() and m.size>0 for m in members):
        raise SystemExit('Refusing empty volume archive: no nonempty regular files')
    for member in members:
        name=posixpath.normpath(member.name)
        if member.name.startswith('/') or name=='..' or name.startswith('../'):
            raise SystemExit('Unsafe archive path: '+member.name)
        if member.isdev() or member.isfifo():
            raise SystemExit('Unsafe archive special file in '+archive_name+': '+member.name)
        if member.issym() or member.islnk():
            target=posixpath.normpath(posixpath.join(posixpath.dirname(name) if member.issym() else '',member.linkname))
            if target.startswith('/') or target=='..' or target.startswith('../'):
                if not (member.issym() and (frappe_asset_links.get(name)==member.linkname or frappe_app_links.get(name)==member.linkname or member.linkname in frappe_nested_asset_links.get(name,set()) or (archive_name=='authentik_data.tgz' and name=='media' and member.linkname=='/media'))):
                    raise SystemExit('Unsafe archive link: '+member.name+' -> '+member.linkname)
PY
}

# Cache, optional Authentik media/certificates, unused Mongo configdb and upload/log
# directories can be empty. Authentik's authoritative database is dumped separately;
# the named media/cert volumes are still archived and checked for unsafe paths.
# Primary MongoDB/Appsmith/n8n/scheduling databases must contain real files.
validate_managed_volume_archive() {
  # A declared assets child may be empty or contain only public asset symlinks.
  if [[ "${1##*/}" =~ ^erpnext_assets_[0-9]{2}\.tgz$ ]]; then
    validate_volume_archive "$1" allow-empty
    return
  fi
  case "${1##*/}" in
    authentik_data.tgz|authentik_certs.tgz|omnigent_data.tgz|erpnext_redis_cache_data.tgz|erpnext_redis_queue_data.tgz|librechat-data.tgz|librechat-uploads.tgz|librechat-logs.tgz|librechat-kids-data.tgz|librechat-kids-uploads.tgz|librechat-kids-logs.tgz|librechat-mongodb-config.tgz|librechat-kids-mongodb-config.tgz)
      validate_volume_archive "$1" allow-empty ;;
    *) validate_volume_archive "$1" ;;
  esac
}
