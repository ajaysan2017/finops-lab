# Runbook: from first deploy to dashboard

For the project owner. Read it top to bottom once; each part says what you should see, so you know when something is wrong.

**The picture in five lines**

1. Each student's lab account runs the stack in `terraform/`: an app (API Gateway, Lambda, DynamoDB, S3), one small VM that runs Locust shoppers as the load, a conductor function and a collector.
2. The VM plays one simulated hour of traffic per minute the lab is open, following a real traffic curve; the collector sends everything to your personal account every 10 minutes.
3. Your personal account holds the always-on store in `central/` (an upload API and a bucket). It also hands out the workload profile (steady, mid or volatile) so the mix stays balanced.
4. You download the bucket, turn it into clean CSV tables, price them at list price, and look at them in the viewer.
5. Nothing on the student side needs IAM roles, which the labs forbid.

**Use two terminal windows and never mix them.** *Terminal P* talks to your personal account. *Terminal L* talks to a lab account. Lab credentials expire when the lab stops; personal ones do not.

---

## Part A. One-time tools (Mac)

```bash
brew install awscli git python@3.12
brew tap hashicorp/tap && brew install hashicorp/tap/terraform     # or: brew install opentofu
aws --version && terraform version && git --version
```
You should see version numbers for all three. (You already have Terraform; just check it is 1.5 or newer.)

## Part B. The central store, in your personal account (Terminal P)

1. Give the terminal your personal credentials. In the AWS console go to IAM, create a user with an access key (do not use the root user), then:
   ```bash
   aws configure --profile personal        # paste the key, the secret; region: eu-west-1; output: json
   export AWS_PROFILE=personal
   aws sts get-caller-identity
   ```
   The `Account` number must be your personal account, not the lab's. Keep this terminal window for personal work only.
2. Deploy it:
   ```bash
   cd central
   terraform init
   terraform apply                       # type yes. Add  -var alert_email=you@example.com  for the budget alert
   ```
   Expect `Apply complete! Resources: ... added` and a few outputs. If AWS refuses a service, you are probably on the Free plan and that service is blocked: upgrade to the Paid plan (your credits stay) and run it again.
3. Write the upload address and key into the student stack:
   ```bash
   terraform output -raw student_tfvars > ../terraform/ingest.auto.tfvars
   cat ../terraform/ingest.auto.tfvars    # two lines: ingest_url and ingest_key, both filled in
   ```
4. Check the front door rejects strangers (this does not store anything):
   ```bash
   curl -s -X POST "$(terraform output -raw ingest_url)/ingest" -H 'x-api-key: wrong'
   ```
   You should see `{"error": "bad or missing key"}`.

## Part C. Dry run in your own lab account (Terminal L), the real test

**If you already have an older version deployed in your lab (0.2.x), remove it first.** The traffic now comes from a different
program on the VM, so the old run's data would not match. In the lab terminal, from the old repository folder:
```bash
cd terraform && terraform destroy -auto-approve && cd ..
```
(If it says the stack is already gone or half-gone, read the output; send it to me if it stops with an error.) Then replace the
folder with the new version and continue below. The first dry run's data stays in the central store; it is a valid but
formula-based run (`demand_source` empty or `formula`), so keep it separate from the real ones.

**One check before deploying.** The VM needs the lab's ready-made instance profile. In the lab terminal:
```bash
aws iam get-instance-profile --instance-profile-name LabInstanceProfile --query 'InstanceProfile.Roles[].RoleName' --output text
```
You should see `LabRole`. If AWS says access denied for this call, that alone does not mean the profile cannot be used; just continue and see whether the apply succeeds.

Do this before sharing anything. It answers the questions that cannot be tested from here.

1. Open a new terminal. Make sure no personal profile is active: `unset AWS_PROFILE`. Start your lab, click **AWS Details**, and paste the credentials into `~/.aws/credentials` under `[default]`.
   ```bash
   aws sts get-caller-identity       # the Arn should contain  assumed-role/voclabs
   ```
2. From the repository root:
   ```bash
   ./scripts/deploy.sh
   ```
   It takes two to four minutes and ends with `Apply complete!` and `Deployed.`
   If it fails, the table at the end of this file lists the likely causes; send me the exact message.
3. Wait two minutes, then:
   ```bash
   ./scripts/status.sh
   ```
   You should see a run id, a workload profile (assigned by `central`) with a `demand curve: azure2019:...` label, and a `VM:` line with an instance id, `t3.micro` and `running`.
   **The first hours take longer than the rest:** on its first boot the VM installs Python and Locust, which takes about 3 minutes, so `Progress` stays at hour 0 for a few minutes and then moves by one every minute. A `Last hour:` line then shows what the curve asked for and what the shoppers did.
   To watch the VM boot, in another minute run: `aws ec2 get-console-output --instance-id $(cd terraform && terraform output -raw vm_instance_id) --latest --output text | tail -30`. The last lines should say `finops bootstrap: done` and then one line per played hour.
4. **Test the VM restart** (the most important unknown). Stop the VM the way the lab does when a session ends:
   ```bash
   aws ec2 stop-instances --instance-ids $(cd terraform && terraform output -raw vm_instance_id)
   ```
   Within about two minutes `./scripts/status.sh` should show the VM `running` again, and about a minute after that the hour counter should move again (the driver carries on from the last recorded hour; the hour that was in progress is played again from its start). The first dry run already showed that the lab lets us start a stopped VM.
5. Wait about ten minutes, then look at your central bucket from Terminal P:
   ```bash
   aws s3 ls "s3://$(cd central && terraform output -raw bucket)/raw/" --recursive | head
   ```
   You should see objects under `dataset=runs`, `dataset=resources`, `dataset=ticks`, `dataset=metrics` and `dataset=ec2_inventory`.
   `./scripts/status.sh` should say `Uploaded: N of N finished hours reach the central store`.
6. Look at the logs if anything is off:
   ```bash
   aws logs tail /aws/lambda/finops-lab-collector --since 20m
   aws logs tail /aws/lambda/finops-lab-generator --since 20m
   ```
7. When you are satisfied, either let it finish (336 minutes of open lab; it then counts as one of the runs) or remove it: `cd terraform && terraform destroy`. Data already uploaded stays in the central bucket either way. If you destroy early, its partial rows are still in the bucket; delete them from `raw/` if you do not want them (the folder name contains your account's pseudonym).

## Part C2. Run it in your own personal AWS account instead of a lab

Use this when the labs are down, or when you want runs that are not cut short by a 4-hour session. The stack is the same. The only difference is that a normal AWS account lets Terraform create its own small permissions (`terraform/iam.tf`), so it does not need the lab's `LabRole`. Each run is marked `environment = personal_account` in the data, so you can always tell these runs from student runs.

**Before the first run (once)**

1. Open a terminal and pick your personal account: `export AWS_PROFILE=personal` (use the profile name you created). Then check `aws sts get-caller-identity`: it must show **your personal account number**, not a lab.
2. Cost Explorer must be switched on in this account (console, Billing and Cost Management, Cost Explorer, "Launch"). The first time it can take up to 24 hours before it has data. Without it the stack still plays and uploads everything except the Cost Explorer tables.
3. The stack deploys to **us-east-1** (same as the labs, so prices are comparable). It uses that region's default network. Check it exists: `aws ec2 describe-vpcs --region us-east-1 --filters Name=isDefault,Values=true --query 'Vpcs[].VpcId' --output text` should print a `vpc-...` id.
4. New accounts have small limits (for example 10 Lambda calls at once, and a few vCPUs of VMs). Start with **one** stack. Raise it to two or three at the same time only after the first one behaves.

**Run one**

```bash
./scripts/deploy.sh --personal --profile mid --seed 1
```

It asks you to confirm the account number, builds the stack (about 3 minutes), and prints the name to watch (`mid1`). Then there is nothing to keep open:

```bash
./scripts/status.sh mid1
```

The 336 simulated hours take about 5.6 hours of real time. When the run is finished the VM stops by itself. The stack stays for about 4 more days so the late Cost Explorer numbers can be collected and uploaded. When `status.sh` says **All done**, remove it:

```bash
./scripts/destroy.sh --personal --name mid1
```

**More runs side by side:** give each its own profile and seed, for example `--profile volatile --seed 3` (its name becomes `volatile3`; add `--name something` to choose another). In personal mode you must always give `--profile` and `--seed`, because the central store would otherwise hand the same answer to every stack in the same account.

**What it costs:** roughly one dollar per run: about 200,000 API requests, a few hours of a t3.micro, a small disk for a few days, and about 30 Cost Explorer queries (one cent each). Your free-credit plan covers it. Check **Billing, Cost Explorer** the next day: it is also real bill data for your thesis.

**Good to know**

* The Learner Lab and personal modes keep separate saved state (Terraform "workspaces"), so deploying one never touches the other, even from the same folder.
* The first apply waits about 25 seconds on purpose, so the new permissions are active before the first function runs.
* If something fails, send me the first error message in full. Do not delete things by hand.

**The second application (encyclopedia, version 0.4.0; `--article-kb N` makes the articles bigger, so the database is a bigger part of the bill):** add `--workload encyclopedia` to the same command, for example `./scripts/deploy.sh --personal --profile mid --seed 1 --workload encyclopedia` (its name becomes `enc-mid1`). It fills a DynamoDB table with 2,000 made-up articles of about 12 KB when the stack is built (adds about a minute), then plays the same real traffic curves, but each visit reads articles instead of placing orders. Everything else (status, destroy, dataset build) works the same; use the same `--name` with `status.sh` and `destroy.sh`. The cost per run is slightly higher because every page is a big database read.

**Many runs in a row (the queue):** `python3 scripts/queue_runs.py` starts the shop runs (seeds 1 to 12 of steady, mid and volatile, minus the ones already done) and keeps 4 going at once, using `caffeinate -i python3 scripts/queue_runs.py` on a Mac so the laptop stays awake. It counts this project's running VMs, deploys the next run when there is a free place, and stops at the first failed deploy. Started runs live in AWS, so closing the laptop does not stop them; run the same command again to carry on. Try `--dry-run` first to see the plan. Runs are named `loc-<class><seed>` (`loc-steady3`, `loc-mid5`, `loc-vol7`).

## Part D. Put it on GitHub

1. On github.com create a new **private** repository named `finops-lab-experiment`, with no README.
2. From the repository root:
   ```bash
   git add terraform/ingest.auto.tfvars
   git commit -m "Point students at the central store"
   git remote add origin https://github.com/<your-username>/finops-lab-experiment.git
   git branch -M main
   git push -u origin main
   ```
3. The upload key is now inside the repository, so keep it **private** and add the students under Settings, then Collaborators. After collection, rotate the key (`terraform apply -replace=random_password.ingest_key` in `central/`) before making anything public.
4. Keep `viewer/` out of any public copy until your friend agrees to share their code (see `viewer/CHANGES.md`).

## Part E. What the students do (send them this)

> 1. Install Terraform (or OpenTofu), the AWS CLI and git.
> 2. Start your Learner Lab. When the dot is green click **AWS Details** and copy the credentials into `~/.aws/credentials` (the `[default]` profile).
> 3. `git clone <the repository address>` then `cd finops-lab-experiment` then `./scripts/deploy.sh`
> 4. Leave the lab open as much as you can. A full run needs about 336 minutes of open lab, split over as many sessions as you like. Each time you start the lab it carries on by itself.
> 5. Check progress any time with `./scripts/status.sh`. When it says **All done**, run `cd terraform && terraform destroy`.

They need nothing else. The lab budget is $50; a run uses well under $1 of it (about 200,000 capped requests, plus a few cents for the VM).

## Part F. While the data comes in

* Count the accounts that have joined (Terminal P):
  ```bash
  aws dynamodb scan --table-name finops-central-assignments --select COUNT
  ```
  Subtract 1 for the counter row. Profiles are handed out steady, mid, volatile, steady, ... so the mix stays balanced.
* Watch the budget alert email, and `aws s3 ls --summarize --human-readable --recursive s3://<bucket>/raw/ | tail -2` for the size.
* Remind students that Cost Explorer data lags by many hours, so they should open the lab again the day after finishing.

## Part G. Build the dataset and look at it (Terminal P)

```bash
aws s3 sync "s3://$(cd central && terraform output -raw bucket)/raw" ./raw
python3 scripts/build_dataset.py --raw ./raw --out ./dataset
python3 scripts/list_cost.py --dataset ./dataset --prices pricing/aws_list_prices.csv --out ./dataset
```
Check `dataset/MANIFEST.json` for row counts, and `list_cost_by_run.csv`: the `*_diff_pct` columns compare what the tick log says with what CloudWatch counted and should be close to 0.

Then the viewer:
```bash
cd viewer
python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt
cp .env.example .env          # edit: set ADMIN_PASSWORD and SECRET_KEY
DATASET_DIR=../dataset python3 app.py        # open http://127.0.0.1:5000
```
To rehearse before any real data exists: `python3 scripts/demo_dataset.py` (made-up data, three accounts) and use `DATASET_DIR=../dataset-demo`.

## Part H. Your friend's app, in plain words

Your friend's app logs in to a student's account through a role the student creates with a CloudFormation link. Lab accounts cannot create roles, so that can never work for you. Our stack sends its data out instead, and the adapted viewer reads the downloaded data. The full list is in `viewer/CHANGES.md`. Your friend's original folder is unchanged.

## Troubleshooting

| What you see | Likely cause | What to do |
| --- | --- | --- |
| `deploy.sh`: credentials not found or expired | Lab closed or credentials stale | Open the lab, copy **AWS Details** again |
| `terraform init` cannot download providers | No internet or a proxy | Try another network; send me the message |
| Apply fails on `aws_instance` with a message about `iam:PassRole`, `InstanceProfile` or `UnauthorizedOperation` | The lab does not let Terraform attach `LabInstanceProfile` to the VM | Send me the exact message. Do not work around it by hand: the VM needs that profile to reach the tables |
| Apply fails: `reading S3 Bucket ... object lock configuration ... explicit deny in a service control policy` | Some lab accounts deny a setting Terraform's `aws_s3_bucket` always reads (found in the first dry run, 24 Oct) | Fixed in 0.2.1: the bucket is now created by a small function. If a failed apply left a half-made stack: `cd terraform && terraform state rm aws_s3_bucket.data && terraform destroy`, then `./scripts/deploy.sh` again. The partial stack kept playing hours against an incomplete app, so start clean |
| Apply fails: instance type not allowed | Lab type limits | `-var ec2_instance_type=t3.nano` |
| Personal mode: `AccessDenied` on `iam:CreateRole` or similar | `deploy.sh` is pointed at a Learner Lab account, or the account has a permissions boundary | `aws sts get-caller-identity`: is it your personal account? Learner Lab accounts cannot use `--personal` |
| Personal mode: `VcpuLimitExceeded` or `RequestLimitExceeded` | New-account limits | Remove other stacks first, or ask AWS support for a higher vCPU limit |
| Personal mode: `status.sh` says "No progress recorded" | Wrong account or no stack name | `export AWS_PROFILE=...`, then `./scripts/status.sh mid1` (the name you deployed with) |
| `status.sh`: `Progress` stays at hour 0 for more than 10 open-lab minutes | The VM's first-boot setup failed (no internet, a package missing, no permission) | `aws ec2 get-console-output --instance-id $(cd terraform && terraform output -raw vm_instance_id) --latest --output text \| tail -60` and send me the end of it. Also check the conductor: `aws logs tail /aws/lambda/finops-lab-generator --since 10m` |
| Progress moves, but `Last hour:` shows many server errors or `users` stuck at 600 | The shoppers cannot keep up, or the API is throttling | `terraform apply -var load_scale=0.5` and tell me |
| `Uploaded: 0 of N` for a long time | Upload address or key wrong, or the central API rejects batches | Check `terraform/ingest.auto.tfvars` is filled in; `aws logs tail /aws/lambda/finops-lab-collector --since 20m` |
| VM stays stopped while the lab is open | The conductor function is failing | `aws logs tail /aws/lambda/finops-lab-generator --since 10m` |
| Viewer says "No data yet" | `DATASET_DIR` wrong, or `runs.csv` missing | Point it at the folder that contains `runs.csv` |

## What has been tested, and what has not

* Tested here: the conductor, the Locust driver (real Locust against the real app code on a fake AWS, including a stop and restart), the collector, central API, dataset builder, cost calculation and viewer (about 36 automated tests).
* **Not tested anywhere yet:** `terraform validate` or `plan` for either stack (including the new personal-account mode and its IAM policies, `terraform/iam.tf`); a deployment in a real lab; whether `LabInstanceProfile` can be attached to the VM by Terraform, whether the VM can install Python and Locust (internet) and run for hours on a t3.micro, whether `LabRole` can read CloudWatch for the VM; the Lambda concurrency limit in labs; whether your personal account's plan allows every service in `central/`.
* Prices: Lambda, API Gateway, DynamoDB and the S3 request and storage prices still need a primary-source check; the VM prices come from a third-party page. See the `verification` column in `pricing/aws_list_prices.csv`.
