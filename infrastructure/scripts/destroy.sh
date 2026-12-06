#!/usr/bin/env bash
# Removes a deployed stack (everything it created, including its bucket).
#   Learner Lab:        ./scripts/destroy.sh
#   Personal account:   ./scripts/destroy.sh --personal --name steady1     (the --name you deployed with)
# Run it only after ./scripts/status.sh says "All done".
set -euo pipefail
cd "$(dirname "$0")/../terraform"

PERSONAL=0; NAME=""; YES=0
while [ $# -gt 0 ]; do
  case "$1" in
    --personal) PERSONAL=1 ;;
    --name) NAME="${2:?--name needs a value}"; shift ;;
    --yes) YES=1 ;;
    -h|--help) sed -n 2,5p "$0"; exit 0 ;;
    *) echo "Unknown option: $1 (try --help)"; exit 1 ;;
  esac
  shift
done

command -v terraform >/dev/null || { echo "Missing: terraform"; exit 1; }
aws sts get-caller-identity >/dev/null 2>&1 || { echo "AWS credentials not found or expired."; exit 1; }

args=()
if [ "$PERSONAL" = 1 ]; then
  [ -n "$NAME" ] || { echo "Personal mode needs --name (the one you deployed with, for example steady1)."; exit 1; }
  terraform init -input=false >/dev/null
  terraform workspace select "personal-$NAME" >/dev/null 2>&1 || { echo "No stack named '$NAME' was deployed from this folder."; exit 1; }
  account=$(aws sts get-caller-identity --query Account --output text)
  echo "This will delete stack 'finops-$NAME' in AWS account $account, including its data bucket."
  if [ "$YES" != 1 ]; then
    read -r -p "Continue? [y/N] " ans
    case "$ans" in y|Y|yes|YES) ;; *) echo "Cancelled."; exit 1 ;; esac
  fi
  args=(-var use_lab_role=false -var "name_prefix=finops-$NAME")
else
  terraform init -input=false >/dev/null
  terraform workspace select default >/dev/null 2>&1 || true
fi

terraform destroy -auto-approve -input=false ${args[@]+"${args[@]}"}

if [ "$PERSONAL" = 1 ]; then
  terraform workspace select default >/dev/null
  terraform workspace delete "personal-$NAME" >/dev/null && echo "Removed the saved state for '$NAME'."
fi
echo "Destroyed."
