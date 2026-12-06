"""The dashboard reads a dataset folder; check it end to end on the made-up demo data."""
import importlib.util
import os
import sys

import pytest

pytest.importorskip("flask")
pytest.importorskip("dotenv")

import demo_dataset  # noqa: E402  (scripts/ is on the path via conftest)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture
def client(tmp_path, monkeypatch):
    out = tmp_path / "ds"
    assert demo_dataset.main(["--out", str(out), "--hours", "72"]) == 0
    monkeypatch.setenv("ADMIN_PASSWORD", "pw")
    monkeypatch.setenv("SECRET_KEY", "k")
    monkeypatch.setenv("DATASET_DIR", str(out))
    monkeypatch.syspath_prepend(os.path.join(ROOT, "viewer"))
    sys.modules.pop("dataset_client", None)
    spec = importlib.util.spec_from_file_location("viewer_app", os.path.join(ROOT, "viewer", "app.py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod  # Flask finds templates relative to the module's file
    spec.loader.exec_module(mod)
    c = mod.app.test_client()
    return c, mod


def login(c):
    return c.post("/login", data={"username": "admin", "password": "pw"})


def test_everything_needs_a_login(client):
    c, _ = client
    assert c.get("/").status_code == 302
    assert c.get("/api/runs/aaaaaaaaaaaa-1234567890/instances").status_code == 401
    assert c.post("/login", data={"username": "admin", "password": "wrong"}).status_code == 200  # form again, no session
    assert c.get("/").status_code == 302


def test_runs_vm_and_summary(client):
    c, mod = client
    assert login(c).status_code == 302
    runs = mod.data.runs()
    assert [r["profile"] for r in runs] == ["steady", "mid", "volatile"]
    page = c.get("/").get_data(as_text=True)
    assert all(r["label"] in page for r in runs)
    rid = runs[0]["run_id"]
    assert c.get(f"/runs/{rid}").status_code == 200
    vm = c.get(f"/api/runs/{rid}/instances").get_json()["instances"]
    assert len(vm) == 1 and vm[0]["type"] == "t3.micro" and vm[0]["vcpus"] == 2 and vm[0]["memory_gib"] == 1.0
    assert vm[0]["public_ip"] == "" and vm[0]["private_ip"] == ""
    assert vm[0]["hourly_usd"] == pytest.approx(0.0104) and vm[0]["monthly_usd"] == pytest.approx(7.59)
    s = c.get(f"/api/runs/{rid}/summary").get_json()
    assert s["ticks_done"] == 72 and s["has_cost"] and s["total_usd"] > 0 and len(s["daily_usd"]) == 3
    assert set(s["parts"]) == {"Lambda", "API Gateway", "DynamoDB", "S3", "VM", "Disk"}
    assert s["total_usd"] == pytest.approx(sum(s["parts"].values()))


def test_bad_or_unknown_run_ids_are_404(client):
    c, _ = client
    login(c)
    for bad in ("../etc", "nothex-123", "aaaaaaaaaaaa-1234567890"):
        assert c.get(f"/runs/{bad}").status_code == 404
        assert c.get(f"/api/runs/{bad}/summary").status_code == 404


def test_empty_dataset_folder_is_handled(tmp_path, monkeypatch):
    monkeypatch.setenv("ADMIN_PASSWORD", "pw")
    monkeypatch.setenv("SECRET_KEY", "k")
    monkeypatch.setenv("DATASET_DIR", str(tmp_path / "nothing-here"))
    monkeypatch.syspath_prepend(os.path.join(ROOT, "viewer"))
    sys.modules.pop("dataset_client", None)
    spec = importlib.util.spec_from_file_location("viewer_app2", os.path.join(ROOT, "viewer", "app.py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod  # Flask finds templates relative to the module's file
    spec.loader.exec_module(mod)
    c = mod.app.test_client()
    login(c)
    assert "No data yet" in c.get("/").get_data(as_text=True)
