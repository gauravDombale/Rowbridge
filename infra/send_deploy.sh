#!/usr/bin/env bash
# Sends the deployment files to the server and runs deploy.sh there, without SSH.
# Used by deploy.yml: bash infra/send_deploy.sh <instance id> <image tag>
set -euo pipefail

instance=${1:?Give the instance id}
tag=${2:?Give the image tag}
[[ "$tag" =~ ^[A-Za-z0-9._-]+$ ]] || { echo "That is not an image tag."; exit 1; }
cd "$(dirname "$0")/.."

files=$(tar --create --gzip compose.prod.yaml infra/Caddyfile infra/deploy.sh | base64 --wrap=0)
command="set -e
cd /opt/rowbridge
echo $files | base64 --decode | tar --extract --gzip --no-same-owner
bash infra/deploy.sh $tag"

parameters=$(jq --null-input --arg command "$command" \
	'{commands: [$command], executionTimeout: ["900"]}')
id=$(aws ssm send-command --instance-ids "$instance" --document-name AWS-RunShellScript \
	--comment "Rowbridge $tag" --parameters "$parameters" \
	--query Command.CommandId --output text)

status=Pending
for _ in $(seq 1 180); do
	sleep 5
	status=$(aws ssm get-command-invocation --command-id "$id" --instance-id "$instance" \
		--query Status --output text 2>/dev/null || echo Pending)
	case "$status" in Pending | InProgress | Delayed) ;; *) break ;; esac
done

aws ssm get-command-invocation --command-id "$id" --instance-id "$instance" \
	--query '[StandardOutputContent, StandardErrorContent]' --output text
echo "The server says: $status"
[ "$status" = Success ]
