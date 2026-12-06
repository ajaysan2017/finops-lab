#!/usr/bin/env bash
# Shows how far this account's experiment has got. Safe to run any time the lab is open.
set -uo pipefail
REGION="${AWS_REGION:-${AWS_DEFAULT_REGION:-us-east-1}}"
# Learner Lab: no argument. Personal-account stack: the --name you deployed with (for example: steady1).
ARG="${1:-}"
case "$ARG" in
  "") TABLE="finops-lab-state" ;;
  *-state) TABLE="$ARG" ;;
  *) TABLE="finops-$ARG-state" ;;
esac
PREFIX="${TABLE%-state}"
export AWS_PAGER=""

cfg=$(aws dynamodb get-item --region "$REGION" --table-name "$TABLE" --key '{"pk":{"S":"cfg"}}' \
  --query 'Item.[status.S,next_tick.N,total_ticks.N,profile.S,seed.N,assignment_source.S,run_id.S,demand_source.S]' --output text 2>&1)
if [ $? -ne 0 ] || [ -z "$cfg" ] || [ "$cfg" = "None" ]; then
  echo "No progress recorded yet."
  echo "  - Learner Lab: is the lab open (green dot)? Nothing runs while it is closed."
  echo "  - Personal account: is AWS_PROFILE set to the right account, and did you give the stack name (./scripts/status.sh steady1)?"
  echo "  - If you just ran terraform apply, wait two minutes and try again."
  [ -n "$cfg" ] && echo "  (aws said: $cfg)"
  exit 0
fi
read -r status next total profile seed source run demand <<<"$cfg"
echo "Run:       $run"
echo "Workload:  $profile (seed $seed, assigned by: $source)   demand curve: ${demand:-formula}"
echo "Progress:  simulated hour $next of $total  (day $((next / 24 + 1)) of $((total / 24)))   status: $status"
if [ "$status" = "done" ]; then
  echo "The traffic is finished. Cost Explorer data arrives late: keep the stack (and, in a Learner Lab, keep reopening the lab) for about 4 more days. It uploads by itself."
else
  echo "Each minute (of open lab, or of running time in a personal account) plays one simulated hour. About $(( (total - next) )) more minutes are needed."
fi
if [ "$next" -gt 0 ]; then
  last=$(printf 'tick#%06d' $((next - 1)))
  row=$(aws dynamodb get-item --region "$REGION" --table-name "$TABLE" --key "{\"pk\":{\"S\":\"$last\"}}" \
    --query 'Item.[planned.N,users.N,attempted.N,ok.N,http_5xx.N,p95_ms.N]' --output text 2>/dev/null)
  if [ -n "$row" ] && [ "$row" != "None" ]; then
    read -r planned users attempted okc err p95 <<<"$row"
    echo "Last hour: curve asked for $planned requests; $users shoppers made $attempted ($okc ok, $err server errors, 95% answered within $p95 ms)"
  fi
elif [ "$status" = "running" ]; then
  echo "Nothing played yet. The VM needs about 3 minutes after it starts to install the load tool (first boot only)."
  echo "If this stays at 0 after 10 open-lab minutes, see the Troubleshooting table in docs/RUNBOOK.md."
fi

vm=$(aws ec2 describe-instances --region "$REGION" --filters "Name=tag:Name,Values=${PREFIX}-vm" "Name=instance-state-name,Values=pending,running,stopping,stopped" \
  --query 'Reservations[].Instances[].[InstanceId,InstanceType,State.Name]' --output text 2>/dev/null)
if [ -n "$vm" ]; then
  echo "VM:        $vm   (runs the load; if it gets stopped it is started again within a minute)"
else
  echo "VM:        none found (not created yet, or the run is over and it was removed)"
fi

col=$(aws dynamodb get-item --region "$REGION" --table-name "$TABLE" --key '{"pk":{"S":"collector"}}' \
  --query 'Item.[ticks_cursor.N,last_ce_pull.N,final.N]' --output text 2>/dev/null)
if [ -n "$col" ] && [ "$col" != "None" ]; then
  read -r uploaded ce final <<<"$col"
  echo "Uploaded:  $uploaded of $next finished hours reach the central store"
  [ "$ce" = "0" ] && echo "Cost Explorer: not pulled yet" || echo "Cost Explorer: last pulled $(date -u -d @"$ce" 2>/dev/null || date -u -r "$ce" 2>/dev/null)"
  [ "$final" = "1" ] && echo "All done: nothing more is needed. You may now remove the stack (./scripts/destroy.sh)."
else
  echo "Uploaded:  collector has not run yet (it runs every 10 minutes)"
fi
