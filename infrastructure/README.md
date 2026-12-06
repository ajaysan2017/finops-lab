> **Status note (December 2026):** this version of the lab was used for all 49 runs of the dissertation, in a personal AWS account. The status text below was written before those runs. Never commit `terraform/ingest.auto.tfvars`: it holds the key of your central store.

# FinOps lab experiment

A small serverless web application that is deployed to many AWS Academy Learner Lab accounts at once,
driven by Locust shoppers replaying real traffic curves on a **simulated clock**, and measured. Everything it records is
shipped to one central store and can be published as an open dataset of *cloud usage with a known price*.

It supports the MSc dissertation *Autonomous FinOps Governance Through Usage Forecasting: Predictive vs
Static Threshold Enforcement* (NCI Dublin). The question: does a guardrail that forecasts usage beat a
fixed threshold, and does the gap grow as the workload gets less predictable?

**Status: 0.4.1 (Cost Explorer pull now excludes credits and refunds; settings ce_interval_hours and ce_followup_days; version 0.4.0 added a second application, a database-heavy encyclopedia, `--workload encyclopedia`; the rest is as in 0.3.1: traffic comes from Locust visitors on the VM, following real traffic curves from the Azure Functions 2019 trace; new: a personal-account mode, `./scripts/deploy.sh --personal`, see docs/RUNBOOK.md Part C2), not yet run in a real account.** The code passes its local tests (see Testing);
`terraform validate` and a live deployment have not been run yet, and the lab's permission to start a stopped VM is unverified. Please report what breaks.

---

## For students: run it in your lab account

You need Terraform 1.5+ (or OpenTofu), the AWS CLI v2 and git. Nothing else, and nothing to edit.

1. Start your lab and wait for the green dot.
2. In the lab page choose **AWS Details**, copy the credentials into `~/.aws/credentials` (the `[default]` profile).
3. Deploy:
   ```bash
   git clone <this repository>
   cd finops-lab-experiment
   ./scripts/deploy.sh          # same as: cd terraform && terraform init && terraform apply -auto-approve
   ```
4. **Leave the lab open.** Every open minute plays one *simulated hour* of traffic, so the full 14-day
   run needs about 336 minutes of open lab, spread over as many sessions as you like. When a session
   ends, the run pauses by itself. When you open the lab again it carries on. You do not need to run anything again.
5. Look at progress any time (needs fresh credentials in an open lab): `./scripts/status.sh`
6. When it says **All done**, you may run `cd terraform && terraform destroy`.

Cost: about 200,000 requests per run; the VM adds a few cents of real lab spend. At list price a run comes to roughly $4–5, most of it the always-on VM, because the VM is charged on simulated hours. The lab budget is $50. Traffic is capped
(`max_requests_per_tick`) and the API is throttled, so it cannot run away.
Cost Explorer data appears many hours late, so open the lab again on the following days; the collector uploads it then.

If uploads fail for some reason, `./scripts/export_local.sh` dumps your run to a file you can send to the project owner.

## For the project owner: set up the central store once

In your **personal, always-on AWS account**:

```bash
cd central
terraform init && terraform apply                       # bucket, upload API, shared key, optional budget alert
terraform output -raw student_tfvars > ../terraform/ingest.auto.tfvars
git add ../terraform/ingest.auto.tfvars && git commit -m "Point students at the central store" && git push
```

Keep the repository **private** while the key is in it. Rotate it after collection
(`terraform apply -replace=random_password.ingest_key`), and only then make anything public.

Collect and process the data:

```bash
aws s3 sync s3://$(cd central && terraform output -raw bucket)/raw ./raw
python3 scripts/build_dataset.py --raw ./raw --out ./dataset
python3 scripts/list_cost.py --dataset ./dataset --prices pricing/aws_list_prices.csv --out ./dataset
```

## What is in here

| Path | What it is |
| --- | --- |
| `terraform/` | The stack each student deploys: API Gateway, three Lambda functions, two DynamoDB tables, an S3 bucket, one small EC2 VM, two EventBridge schedules |
| `lambda/` | `app.py` the workload, `gen.py` the conductor (run setup, VM start/stop), `driver.py` + `shopper.py` the Locust load that runs on the VM, `collect.py` the uploader, `profiles.py` the demand curves (`data/demand_series.csv`), `state.py` helpers |
| `central/` | The collection stack for the owner's personal account: S3, upload API, balanced assignment of profiles |
| `scripts/` | `deploy.sh`, `status.sh`, `export_local.sh` for students; `build_dataset.py`, `list_cost.py` for analysis |
| `pricing/` | Published list prices used for ground truth, with source and verification status |
| `viewer/` | A dashboard over the finished dataset (adapted from a friend's VM Viewer; runs on your own computer) |
| `docs/SCHEMA.md` | Every dataset table and column, and the ground-truth rules |
| `docs/RUNBOOK.md` | Step-by-step instructions for the project owner, from first deploy to dashboard |
| `tests/` | Unit and end-to-end tests |

## How a run works, in short

* **Simulated clock.** One tick = one simulated hour = one minute of open lab. The VM plays the hours, and the
  lab only keeps the VM running while a session is open, so the clock stands still when the lab is closed.
  If a session ends in the middle of an hour, that hour is played again from its start.
* **Demand curve (real traffic).** How many requests an hour should see comes from a **real** 14-day traffic
  curve of an HTTP-triggered app in the public Azure Functions 2019 trace (CC-BY 4.0), shipped in
  `lambda/data/demand_series.csv` (built by `scripts/make_demand_series.py`). The curves are grouped by
  measured variability into `steady`, `mid` and `volatile` (12 curves each). The central store hands out the next
  balanced class and seed, and the seed picks the curve, so students replay different real curves.
* **User behaviour (Locust).** The VM runs [Locust](https://locust.io/) shoppers (`lambda/shopper.py`): buyers
  who place an order and look it up while they wait, returning customers who check on earlier orders, and
  impulse buyers who order and leave, all with human-like pauses. Each simulated hour the driver sets how many
  shoppers are active so that about the curve's number of requests happens; the exact counts that really
  happened are recorded (`planned` is what the curve asked for, `attempted` what the shoppers did).
* **The VM.** Each stack launches one small EC2 instance (t3.micro by default). It is the fixed-capacity resource
  of the study and it also hosts the load driver, so its CPU metrics reflect the load tool, not the app. It reads
  and writes the stack's tables through the lab's ready-made `LabInstanceProfile`. The lab stops it when a session
  ends and a small function starts it again. Simulated time only passes while it runs, so it is charged for
  every simulated hour played. An hourly snapshot records its type, vCPU, RAM, disk and state.
* **What each request does.** `POST /order`: one DynamoDB write, one read and (about a fifth of orders) a 2 KB
  receipt in S3. `GET /order/<id>`: one DynamoDB read. Every request is one API Gateway request and one Lambda
  run. That unit of work is what the cost model prices.
* **Data.** Per-hour workload log, one-minute CloudWatch metrics for every resource, and Cost Explorer
  snapshots, uploaded every 10 minutes with deterministic batch ids, so retries never duplicate.
* **Ground truth.** Metered usage multiplied by published list price, checked against CloudWatch and
  Cost Explorer usage. The Learner Lab shows usage but **$0 cost**, so list price is the only way to get a bill.

## Testing

```bash
pip install pytest moto boto3 locust flask
python3 -m pytest tests          # about two minutes (it plays real seconds of Locust traffic)
```

Covers the real demand curves, the Locust driver (including a lab stopping mid-hour), the conductor function, the uploader
(including an unreachable store), the central API, the dataset builder, the cost calculation, and a static
check that every Terraform reference is declared. It does **not** replace `terraform validate`
or a deployment in a real lab account.

## Known limits

* Storage cost over real time cannot be measured in a compressed run; S3 storage is charged on simulated time.
* The collector can only upload while the lab is open, so the last day of Cost Explorer data needs one more session.
* Lambda concurrency limits of Learner Lab accounts are unverified.
* The licence for code and data has not been chosen yet.

## Credits

The demand curves in `lambda/data/demand_series.csv` are derived from the Azure Functions 2019 trace, released by
Microsoft under CC-BY 4.0: Mohammad Shahrad, Rodrigo Fonseca, Inigo Goiri, Gohar Chaudhry, Paul Batum, Jason Cooke,
Eduardo Laureano, Colby Tresness, Mark Russinovich and Ricardo Bianchini, "Serverless in the Wild: Characterizing and
Optimizing the Serverless Workload at a Large Cloud Provider", USENIX ATC 2020.
Only hourly request counts of HTTP-triggered apps are used, rescaled to this experiment's size.
