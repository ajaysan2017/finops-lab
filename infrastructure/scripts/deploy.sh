#!/usr/bin/env bash
# One command for students: ./scripts/deploy.sh
#
# Personal-account mode (a normal AWS account, NOT a Learner Lab). One run per command:
#   ./scripts/deploy.sh --personal --profile steady --seed 1
#   ./scripts/deploy.sh --personal --profile volatile --seed 3 --name vol3     (a second stack, side by side)
#   ./scripts/deploy.sh --personal --profile mid --seed 1 --workload encyclopedia   (the database-heavy second application)
# Options: --profile steady|mid|volatile   --seed N   --name NAME (default: profile+seed, "enc-" in front for the encyclopedia)
#          --workload ecommerce|encyclopedia (default ecommerce)   --article-kb N (encyclopedia article size, default 12)
#          --yes (no question)
set -euo pipefail
cd "$(dirname "$0")/../terraform"

PERSONAL=0; NAME=""; PROFILE=""; SEED=""; YES=0; WORKLOAD="ecommerce"; ARTICLE_KB=""
while [ $# -gt 0 ]; do
  case "$1" in
    --personal) PERSONAL=1 ;;
    --name) NAME="${2:?--name needs a value}"; shift ;;
    --profile) PROFILE="${2:?--profile needs a value}"; shift ;;
    --seed) SEED="${2:?--seed needs a value}"; shift ;;
    --workload) WORKLOAD="${2:?--workload needs a value}"; shift ;;
    --article-kb) ARTICLE_KB="${2:?--article-kb needs a value}"; shift ;;
    --yes) YES=1 ;;
    -h|--help) sed -n 2,12p "$0"; exit 0 ;;
    *) echo "Unknown option: $1 (try --help)"; exit 1 ;;
  esac
  shift
done

for tool in terraform aws; do
  command -v "$tool" >/dev/null || { echo "Missing: $tool (see README, 'What you need')"; exit 1; }
done
if ! aws sts get-caller-identity >/dev/null 2>&1; then
  if [ "$PERSONAL" = 1 ]; then
    echo "AWS credentials not found. For your personal account run:  export AWS_PROFILE=<your profile name>"
  else
    echo "AWS credentials not found or expired."
    echo "Open the lab, click 'AWS Details', copy the credentials into ~/.aws/credentials, then run this again."
  fi
  exit 1
fi

args=()
if [ "$PERSONAL" = 1 ]; then
  case "$PROFILE" in steady|mid|volatile) ;; *) echo "Personal mode needs --profile steady, mid or volatile."; exit 1 ;; esac
  case "$SEED" in ''|*[!0-9]*) echo "Personal mode needs --seed with a whole number, for example --seed 1."; exit 1 ;; esac
  case "$WORKLOAD" in ecommerce|encyclopedia) ;; *) echo "--workload must be ecommerce or encyclopedia."; exit 1 ;; esac
  DEFAULT_NAME="$PROFILE$SEED"; [ "$WORKLOAD" = encyclopedia ] && DEFAULT_NAME="enc-$PROFILE$SEED"
  NAME="${NAME:-$DEFAULT_NAME}"
  case "$NAME" in *[!a-z0-9-]*|'') echo "--name may only use lower-case letters, digits and dashes."; exit 1 ;; esac
  account=$(aws sts get-caller-identity --query Account --output text)
  echo "Personal mode: stack 'finops-$NAME', $WORKLOAD workload, traffic profile $PROFILE seed $SEED, in AWS account $account (region us-east-1)."
  echo "It costs a few cents: one small VM runs for about 6 hours. Cost Explorer must be switched on in this account."
  if [ "$YES" != 1 ]; then
    read -r -p "Is $account the account you want to deploy into? [y/N] " ans
    case "$ans" in y|Y|yes|YES) ;; *) echo "Cancelled."; exit 1 ;; esac
  fi
  args=(-var use_lab_role=false -var "name_prefix=finops-$NAME" -var "profile=$PROFILE" -var "seed=$SEED" -var "workload=$WORKLOAD")
  if [ -n "$ARTICLE_KB" ]; then args+=(-var "article_kb=$ARTICLE_KB"); fi
fi

terraform init -input=false
if [ "$PERSONAL" = 1 ]; then
  # Its own state, so it can never mix with a Learner Lab deploy made from this same folder.
  terraform workspace select "personal-$NAME" >/dev/null 2>&1 || terraform workspace new "personal-$NAME"
else
  # A Learner Lab deploy always uses the normal state, even if a personal stack was handled before.
  terraform workspace select default >/dev/null 2>&1 || true
fi
terraform apply -auto-approve -input=false ${args[@]+"${args[@]}"}
echo
if [ "$PERSONAL" = 1 ]; then
  echo "Deployed. Nothing else to do; progress: ./scripts/status.sh $NAME"
else
  echo "Deployed. Leave the lab open; progress: ./scripts/status.sh"
fi
