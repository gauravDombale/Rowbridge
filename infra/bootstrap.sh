#!/usr/bin/env bash
# Prepares a new Ubuntu 26.04 server: Docker, gVisor, automatic security updates and
# /opt/rowbridge. Run it once as root in a Session Manager shell. Running it again is safe.
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
	echo "Run this as root: sudo bash bootstrap.sh"
	exit 1
fi

export DEBIAN_FRONTEND=noninteractive
arch=$(dpkg --print-architecture)
# shellcheck source=/dev/null
release=$(. /etc/os-release && echo "$VERSION_CODENAME")

apt-get update
apt-get install -y ca-certificates curl gnupg jq unattended-upgrades

echo "== Docker, from Docker's own repository"
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc
echo "deb [arch=$arch signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $release stable" \
	>/etc/apt/sources.list.d/docker.list

echo "== gVisor, from Google's repository"
curl -fsSL https://gvisor.dev/archive.key |
	gpg --dearmor --yes -o /usr/share/keyrings/gvisor-archive-keyring.gpg
echo "deb [arch=$arch signed-by=/usr/share/keyrings/gvisor-archive-keyring.gpg] https://storage.googleapis.com/gvisor/releases release main" \
	>/etc/apt/sources.list.d/gvisor.list

apt-get update
apt-get install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin
# After Docker, so that its installer finds Docker and registers itself there
apt-get install -y runsc
systemctl enable --now docker
systemctl reload docker
docker run --rm --runtime=runsc hello-world >/dev/null
echo "gVisor works."

echo "== Automatic security updates"
cat >/etc/apt/apt.conf.d/20auto-upgrades <<'CONF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
CONF
systemctl enable --now unattended-upgrades

echo "== /opt/rowbridge"
install -d -m 0755 /opt/rowbridge /opt/rowbridge/caddy
# Caddy runs as user 10002 and keeps its certificates here
install -d -m 0700 -o 10002 -g 10002 /opt/rowbridge/caddy/data /opt/rowbridge/caddy/config
if [ ! -f /opt/rowbridge/.env ]; then
	# New secrets, made on the server. Nobody has to see or copy them
	secret() { openssl rand -hex 32; }
	(
		umask 077
		cat >/opt/rowbridge/.env <<ENV
# Fill in the first two. The deployment sets IMAGE_TAG.
SITE_ADDRESS=
IMAGE_REPOSITORY=
IMAGE_TAG=
DOCKER_GID=$(getent group docker | cut -d: -f3)
POSTGRES_PASSWORD=$(secret)
SESSION_SECRET=$(secret)
ADMIN_TOKEN=$(secret)
IP_HASH_SALT=$(secret)
RUNNER_TOKEN=$(secret)

# fake runs without AI. For live, put your key in ANTHROPIC_API_KEY, GEMINI_API_KEY or GROQ_API_KEY
LLM_MODE=fake
ANTHROPIC_API_KEY=
GEMINI_API_KEY=
GROQ_API_KEY=
MAPPER_MODEL=openai/gpt-oss-120b
MAPPER_EFFORT=medium
DAILY_LLM_BUDGET_USD=3.00
IMPORT_LLM_BUDGET_USD=0.50
ALLOW_PYTHON_OPS=true

HUBSPOT_ENABLED=false
HUBSPOT_SERVICE_KEY=
HUBSPOT_API_VERSION=2026-09

MAX_UPLOAD_MB=2
MAX_ROWS=5000
MAX_COLUMNS=60
IMPORTS_PER_HOUR=5
IMPORTS_PER_DAY_PER_IP=20
RETENTION_HOURS=24
OTEL_EXPORTER_OTLP_ENDPOINT=
ENV
	)
fi
echo "Done. Next, fill in SITE_ADDRESS and IMAGE_REPOSITORY in /opt/rowbridge/.env"
