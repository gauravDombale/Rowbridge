#!/usr/bin/env bash
# Moves the server to one version, and back to the previous one when the new one does not work.
# Runs as root in /opt/rowbridge: bash infra/deploy.sh <image tag>
set -euo pipefail

tag=${1:?Give the image tag, for example a commit}
cd "$(dirname "$0")/.."

compose() { docker compose --file compose.prod.yaml "$@"; }
setting() { sed -n "s/^$1=//p" .env | tail -n 1; }

use_tag() {
	sed -i "s/^IMAGE_TAG=.*/IMAGE_TAG=$1/" .env
}

fetch() {
	local sandbox
	sandbox="$(setting IMAGE_REPOSITORY)/sandbox:$1"
	# The runner starts boxes from the fixed local name
	compose pull --quiet && docker pull --quiet "$sandbox" && docker tag "$sandbox" rowbridge-sandbox
}

start() {
	compose up --detach --remove-orphans --wait --wait-timeout 180 "$@" &&
		compose exec -T caddy caddy reload --config /etc/caddy/Caddyfile
}

is_ready() {
	# Through Caddy on this server, so the certificate and the routing are tested as well
	site=$(setting SITE_ADDRESS)
	for _ in $(seq 1 30); do
		if curl --fail --silent --show-error --max-time 5 --resolve "$site:443:127.0.0.1" \
			"https://$site/api/v1/readyz" >/dev/null; then
			return 0
		fi
		sleep 2
	done
	return 1
}

for name in SITE_ADDRESS IMAGE_REPOSITORY POSTGRES_PASSWORD DOCKER_GID; do
	if [ -z "$(setting $name)" ]; then
		echo "$name is empty in /opt/rowbridge/.env"
		exit 1
	fi
done

previous=$(setting IMAGE_TAG)
use_tag "$tag"
if fetch "$tag" && start && is_ready; then
	echo "Version $tag is running."
	# Keeps the disk from filling up, and the previous version at hand
	docker image ls --format '{{.Repository}}:{{.Tag}}' "$(setting IMAGE_REPOSITORY)/*" |
		grep --invert-match --extended-regexp ":($tag|${previous:-$tag})\$" |
		xargs --no-run-if-empty docker image rm >/dev/null || true
	exit 0
fi

compose ps --all
compose logs --tail 30 migrate api worker runner web caddy || true
if [ -z "$previous" ] || [ "$previous" = "$tag" ]; then
	echo "Version $tag does not work, and there is no earlier one to go back to."
	exit 1
fi
echo "Version $tag does not work. Going back to $previous."
use_tag "$previous"
# Without the migrate step, because the older version does not know a newer database. So every
# migration has to leave a database that the version before it can still use
fetch "$previous" && start --no-deps db runner api worker web caddy && is_ready &&
	echo "Version $previous is running again."
exit 1
