# Experiment viewer

A local dashboard over the finished dataset: one entry per student run, showing its workload profile, progress,
cost at list price (per service and per simulated day) and its virtual machine (type, vCPU, RAM, disk, state).

It is adapted from a friend's "AWS VM Viewer". It does **not** talk to AWS: it only reads the CSV files that
`scripts/build_dataset.py` and `scripts/list_cost.py` write. What changed and why is in [CHANGES.md](CHANGES.md).

## Run it (on your own computer)

```bash
cd viewer
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env            # then edit .env: set ADMIN_PASSWORD and SECRET_KEY to your own values
DATASET_DIR=../dataset python3 app.py        # http://127.0.0.1:5000
```

No data yet? Make made-up sample data first and point the viewer at it:

```bash
python3 scripts/demo_dataset.py --out ./dataset-demo      # from the repository root
cd viewer && DATASET_DIR=../dataset-demo python3 app.py
```

It listens only on `127.0.0.1`, so nobody else on the network can open it. Do not put it on a public server.
