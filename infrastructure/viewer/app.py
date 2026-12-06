"""Dashboard over the experiment's dataset.

Adapted from a friend's "AWS VM Viewer". What changed (full list in CHANGES.md):
  * no AWS logins, no IAM roles, no CloudFormation link, no public callback endpoint;
  * the data comes from the CSV files in DATASET_DIR (see ../docs/SCHEMA.md);
  * "customers" are now experiment runs (one per student account, shown by workload profile).
Login, session handling and the page layout are the original ones.
"""
import hmac
import os
import re
from pathlib import Path

from dotenv import load_dotenv
from flask import Flask, abort, jsonify, redirect, render_template, request, session, url_for

import dataset_client

BASE = Path(__file__).parent
load_dotenv(BASE / ".env")
DATASET_DIR = Path(os.environ.get("DATASET_DIR", BASE.parent / "dataset")).expanduser()
PRICES_CSV = Path(os.environ.get("PRICES_CSV", BASE.parent / "pricing" / "aws_list_prices.csv")).expanduser()
ADMIN_USER = os.environ.get("ADMIN_USER", "admin")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
if not ADMIN_PASSWORD or not os.environ.get("SECRET_KEY"):
    raise SystemExit("Set ADMIN_PASSWORD and SECRET_KEY in .env (see .env.example)")

RUN_ID_RE = re.compile(r"^[a-f0-9]{12}-\d{9,11}$")
data = dataset_client.Dataset(DATASET_DIR, PRICES_CSV)

app = Flask(__name__)
app.config.update(
    SECRET_KEY=os.environ["SECRET_KEY"],
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("COOKIE_SECURE", "0") == "1",
)


@app.before_request
def require_login():
    if request.endpoint in ("login", "static") or session.get("user"):
        return None
    if request.path.startswith("/api/"):
        return jsonify(error="Not logged in"), 401
    return redirect(url_for("login", next=request.path))


@app.route("/login", methods=["GET", "POST"])
def login():
    error = ""
    if request.method == "POST":
        user_ok = hmac.compare_digest(request.form.get("username", ""), ADMIN_USER)
        pass_ok = hmac.compare_digest(request.form.get("password", ""), ADMIN_PASSWORD)
        if user_ok and pass_ok:
            session["user"] = ADMIN_USER
            nxt = request.args.get("next", "/")
            return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else "/")
        error = "Wrong username or password"
    return render_template("login.html", error=error)


@app.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.context_processor
def sidebar_runs():
    if not session.get("user"):
        return {}
    return {"runs": data.runs(), "dataset_dir": str(DATASET_DIR)}


def get_run(run_id):
    run = data.run(run_id) if RUN_ID_RE.match(run_id) else None
    if not run:
        abort(404)
    return run


@app.get("/")
def index():
    return render_template("index.html")


@app.get("/runs/<run_id>")
def run_page(run_id):
    return render_template("run.html", r=get_run(run_id))


@app.get("/api/runs/<run_id>/instances")
def api_instances(run_id):
    get_run(run_id)
    return jsonify(instances=data.instances(run_id), region_errors=[])


@app.get("/api/runs/<run_id>/summary")
def api_summary(run_id):
    get_run(run_id)
    return jsonify(data.summary(run_id))


if __name__ == "__main__":
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1", host="127.0.0.1", port=int(os.environ.get("PORT", "5000")))
