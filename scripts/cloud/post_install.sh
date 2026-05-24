#!/usr/bin/env bash
# Nextcloud first-boot hook — runs *once* after the official entrypoint
# has finished installing the schema. The Nextcloud Docker image looks
# at ``/docker-entrypoint-hooks.d/post-installation/`` and executes any
# scripts it finds there with ``set -e``.
#
# What we do:
#   1. Enable the bundled ``encryption`` app and the default encryption
#      module (per-user keys; master-key off so the server cannot
#      decrypt files without the user's session).
#   2. Set the system-wide default quota to 2 GB so every user we
#      later provision via the OCS API inherits that ceiling without
#      a per-user PUT.
#   3. Add a couple of trusted-domains so the bot's WebDAV calls
#      resolve cleanly inside the kus-internal bridge.
#   4. Tighten a few sensible-default config keys (tempdir, logfile).
#
# Idempotent — every operation tolerates "already enabled / already
# set" and exits 0 so the hook never blocks a restart.

set -euo pipefail

OCC=(runuser -u www-data -- php /var/www/html/occ)

echo "[kycai] Configuring Nextcloud post-install …"

# --- encryption ---------------------------------------------------------------
"${OCC[@]}" app:enable encryption || true
# --no-interaction avoids the "Are you sure?" prompt on master-key disable.
"${OCC[@]}" encryption:enable || true
"${OCC[@]}" encryption:disable-master-key -y || true
"${OCC[@]}" encryption:set-default-module OC_DEFAULT_MODULE || true

# --- per-user defaults --------------------------------------------------------
"${OCC[@]}" config:app:set files default_quota --value="2 GB" || true

# Disable the skeleton directory so newly provisioned users don't
# inherit the default Nextcloud welcome files (Documents/, Photos/,
# Manual.pdf, ...). We want every user account to start completely
# empty — the bot owns what's in there.
"${OCC[@]}" config:system:set skeletondirectory --value="" || true

# --- trusted domains ----------------------------------------------------------
# The Docker image already adds the value of NEXTCLOUD_TRUSTED_DOMAINS;
# this is a belt-and-braces in case the env-driven path is skipped on
# a re-run of the hook.
"${OCC[@]}" config:system:set trusted_domains 0 --value="nextcloud" || true
"${OCC[@]}" config:system:set trusted_domains 1 --value="localhost" || true
"${OCC[@]}" config:system:set trusted_domains 2 --value="127.0.0.1" || true
"${OCC[@]}" config:system:set trusted_domains 3 --value="kyc-nextcloud" || true

# --- noisy defaults ----------------------------------------------------------
"${OCC[@]}" config:system:set logtimezone --value="UTC" || true
"${OCC[@]}" config:system:set log_type --value="file" || true

echo "[kycai] Nextcloud post-install hooks complete."
