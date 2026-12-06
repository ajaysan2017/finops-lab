# What changed from the original VM Viewer, and why

**The short version.** The original app asks each customer to run a CloudFormation stack that creates an IAM role,
then logs in to their AWS account through that role to list their EC2 machines. AWS Academy Learner Lab accounts
cannot create IAM roles (tested: `iam:CreateRole` is denied for both the student login and `LabRole`), so that
design cannot work there. The experiment stack instead *sends* its data to your central bucket. This version
therefore reads that data and never logs in to anyone's account.

The original folder was not touched. Everything below describes the copy in `viewer/`.

| Original | Now | Why |
| --- | --- | --- |
| `cloudformation/readonly-role.yaml` (creates the role and a callback Lambda) | removed | Labs cannot create roles; nothing needs to be installed in a student account any more |
| `aws_client.py` (assumes each customer's role, scans every region, calls the Pricing API) | `dataset_client.py` (reads CSV files; prices come from `pricing/aws_list_prices.csv`) | The data is already collected centrally; labs only allow two regions and block the Pricing API |
| `app.py`: customers table in SQLite, External IDs, role ARNs, `/callback`, `/template.yaml`, paste-the-ARN form, delete button | `app.py`: login and session handling kept; the "customers" are now runs read from `runs.csv`; two JSON endpoints (`/api/runs/<id>/instances`, `/api/runs/<id>/summary`) | No database to keep; removing `/callback` also removes the only page that was open to the internet without a login |
| `deploy/` (Caddy, systemd) and `DEPLOY.md` (an EC2 server with a domain and HTTPS) | removed | The viewer runs on your own computer and listens on `127.0.0.1` only, so you need no server, domain or certificate |
| Sidebar "Customers" with an add form | Sidebar "Runs", one per student account, labelled by profile and the first 6 characters of the account's pseudonym | Accounts are pseudonymised in the dataset; names would not be |
| Table of every EC2 instance in the account, with public and private IP | Table of the stack's VM only; IP addresses are blank | The dataset is meant to be public, and IP addresses must not be |
| Monthly EC2 spend from Cost Explorer (the page code existed but the UI never called it) | Run summary: workload, progress, cost at list price, cost per simulated day and per service | Cost Explorer shows $0 in labs; list price is the ground truth |
| `static/style.css` | unchanged, plus a few lines at the end for the summary cards and the daily bars | |
| `static/app.js` | same table, filter, sort and detail panel; new summary loader; new empty-state text | |
| `requirements.txt`: flask, boto3, python-dotenv, gunicorn | flask, python-dotenv | No AWS library and no production web server needed |

## Things to do before sharing this with anyone

* The code is your friend's work. Ask them whether you may modify it, and for a licence, before publishing it or
  committing it to a public repository. Keep `viewer/` out of any public repo until then.
* `viewer/.env` holds your login. It is listed in `.gitignore`; check it never reaches GitHub.
