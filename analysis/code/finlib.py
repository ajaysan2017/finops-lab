"""Shared forecasting code, copied from the friend's notebook (FinOps_Forecasting_Analysis.ipynb)
so that the extra runs (SARIMA, Auto-ARIMA, cross-validation) use exactly the same protocol.
Changes vs the notebook: parameterised ids instead of globals; no GRU."""
import json, warnings, logging
import numpy as np
import pandas as pd
from pathlib import Path
from statsmodels.tsa.holtwinters import ExponentialSmoothing
from statsmodels.tsa.arima.model import ARIMA
from statsmodels.tsa.statespace.sarimax import SARIMAX
from pmdarima import auto_arima
from prophet import Prophet
from xgboost import XGBRegressor

logging.getLogger("cmdstanpy").setLevel(logging.ERROR)
logging.getLogger("prophet").setLevel(logging.ERROR)
warnings.filterwarnings("ignore")

SEED = 42
MODEL_RESOURCES = ["function", "api", "db", "storage"]
ALL_RESOURCES = MODEL_RESOURCES + ["vm", "disk"]
HORIZONS = [24, 48, 72, 96, 120, 144, 168]
DAYS = list(range(1, 8))

series_by_run = {}
meta_by_id = {}
fit_failures = []


def init(data_dir):
    """Same preparation as notebook cells 4 and 6."""
    data_dir = Path(data_dir)
    long = pd.read_csv(data_dir / "cost_timeseries_long.csv", parse_dates=["timestamp"])
    runs = pd.read_csv(data_dir / "runs_summary.csv")
    split = pd.read_csv(data_dir / "suggested_split.csv")
    primary = runs[(runs.run_status == "complete") & (runs.traffic_source == "azure_curve")
                   & (runs.article_kb.fillna(48) != 12)].copy()
    primary = primary.merge(split[["traffic_curve", "split"]], on="traffic_curve", how="left", validate="many_to_one")
    assert len(primary) == 48 and primary.split.notna().all()
    long_main = long[long.run_id.isin(primary.run_id)].copy()
    series_by_run.clear()
    for rid, g in long_main.groupby("run_id"):
        w = g.pivot(index="timestamp", columns="resource", values="cost_usd").sort_index()
        assert len(w) == 336 and set(ALL_RESOURCES).issubset(w.columns)
        series_by_run[rid] = {r: w[r].to_numpy(float) for r in ALL_RESOURCES}
        series_by_run[rid]["total_usage_priced"] = sum((series_by_run[rid][r] for r in MODEL_RESOURCES), np.zeros(336))
    meta_by_id.clear()
    meta_by_id.update(primary.set_index("run_id").to_dict("index"))
    return primary


# ---------- notebook cell 6 ----------
def scale_for_run(y):
    s = float(np.mean(y[:168]))
    return s if np.isfinite(s) and s > 1e-12 else 1.0


def weekly_naive(hist, h=168):
    return np.resize(np.asarray(hist[-168:], float), h) if len(hist) >= 168 else np.repeat(hist[-1], h)


def metric_row(y, p, train_hist):
    y = np.asarray(y, float); p = np.asarray(p, float); e = y - p
    den = np.abs(y) + np.abs(p)
    scale = float(np.mean(np.abs(train_hist[24:] - train_hist[:-24]))) if len(train_hist) > 24 else np.nan
    return {"MAE": float(np.mean(np.abs(e))), "RMSE": float(np.sqrt(np.mean(e ** 2))),
            "sMAPE_pct": float(np.mean(np.divide(2 * np.abs(e), den, out=np.zeros_like(e), where=den > 0)) * 100),
            "MASE_daily": float(np.mean(np.abs(e)) / scale) if np.isfinite(scale) and scale > 1e-15 else np.nan}


def baseline_forecast(hist, model, h=168):
    hist = np.asarray(hist, float)
    if model == "weekly_seasonal": return weekly_naive(hist, h)
    if model == "daily_seasonal": return np.resize(hist[-24:], h)
    if model == "last_value": return np.repeat(hist[-1], h)
    if model == "mean_24h": return np.repeat(np.mean(hist[-24:]), h)
    raise KeyError(model)


def safe_blend(forecast, hist, blend, model, rid, resource, phase):
    weekly = weekly_naive(hist, len(forecast))
    pred = (1 - blend) * np.asarray(forecast, float) + blend * weekly
    bad = (not np.isfinite(pred).all())
    runaway = (resource == "storage" and np.isfinite(hist).any() and np.nanmax(pred) > 3 * max(float(np.nanmax(hist)), 1e-12))
    if bad or runaway:
        fit_failures.append({"phase": phase, "run_id": rid, "model": model, "resource": resource,
                             "reason": "nonfinite forecast" if bad else "storage forecast exceeded 3x training maximum"})
        return weekly
    return np.maximum(pred, 0)


# ---------- notebook cell 8 ----------
def run_forecast(model_name, hist, h, cfg, rid, resource, phase="validation"):
    hist = np.asarray(hist, float); weekly = weekly_naive(hist, h)
    try:
        if model_name == "ETS":
            seas = cfg["seasonal"]
            m = ExponentialSmoothing(hist, trend="add", damped_trend=True,
                                     seasonal=("add" if seas else None), seasonal_periods=(24 if seas else None),
                                     initialization_method="estimated").fit(optimized=True, use_brute=False)
            raw = np.asarray(m.forecast(h), float)
        elif model_name == "ARIMA":
            raw = np.asarray(ARIMA(hist, order=tuple(cfg["order"]), trend="n").fit().forecast(h), float)
        elif model_name == "SARIMA":
            m = SARIMAX(hist, order=tuple(cfg["order"]), seasonal_order=tuple(cfg["seasonal_order"]),
                        enforce_stationarity=False, enforce_invertibility=False).fit(disp=False, maxiter=60)
            raw = np.asarray(m.forecast(h), float)
        elif model_name == "AutoARIMA":
            m = auto_arima(hist, seasonal=True, m=24, max_p=5, max_q=5, max_P=2, max_Q=2,
                           stepwise=True, error_action="ignore", suppress_warnings=True, trace=False,
                           maxiter=50, information_criterion="aicc")
            raw = np.asarray(m.predict(n_periods=h), float)
        elif model_name == "Prophet":
            ds = pd.date_range("2026-01-05", periods=len(hist), freq="h")
            frame = pd.DataFrame({"ds": ds, "y": hist})
            m = Prophet(daily_seasonality=True, weekly_seasonality=False, yearly_seasonality=False,
                        changepoint_prior_scale=cfg["changepoint_prior"], uncertainty_samples=0)
            m.add_seasonality(name="weekly", period=7, fourier_order=3, prior_scale=cfg["weekly_prior"])
            with warnings.catch_warnings():
                warnings.simplefilter("ignore"); m.fit(frame)
            future = pd.DataFrame({"ds": pd.date_range(ds[-1] + pd.Timedelta(hours=1), periods=h, freq="h")})
            raw = m.predict(future).yhat.to_numpy(float)
        else:
            raise KeyError(model_name)
        return safe_blend(raw, hist, cfg.get("weekly_blend", 0), model_name, rid, resource, phase)
    except Exception as e:
        fit_failures.append({"phase": phase, "run_id": rid, "model": model_name, "resource": resource, "reason": str(e)[:240]})
        return weekly


def score_val_config(model_name, cfg, val_ids):
    local = []
    for rid in val_ids:
        scale = scale_for_run(series_by_run[rid]["total_usage_priced"])
        for res in MODEL_RESOURCES:
            raw = series_by_run[rid][res]; norm = raw / scale
            pred = run_forecast(model_name, norm[:168], 168, cfg, rid, res, "validation") * scale
            for h in HORIZONS:
                local.append(metric_row(raw[168:168 + h], pred[:h], raw[:168])["MAE"])
    return float(np.mean(local)) if local else np.inf


GRIDS = {
    "ETS": [{"seasonal": s, "weekly_blend": b} for s in [False, True] for b in [0.0, 0.5]],
    "ARIMA": [{"order": o, "weekly_blend": b} for o in [(1, 0, 0), (1, 1, 1)] for b in [0.25, 0.5, 0.75]],
    "Prophet": [{"weekly_prior": w, "changepoint_prior": c, "weekly_blend": 0.0} for w, c in [(0.1, .05), (1.0, .05), (5.0, .2)]],
}
SARIMA_CFG = {"order": (1, 0, 0), "seasonal_order": (1, 0, 0, 24), "weekly_blend": 0.0}
XGB_GRID = [{"max_depth": d, "n_estimators": n, "learning_rate": lr} for d, n, lr in [(2, 120, .04), (3, 120, .04), (2, 220, .03)]]


def tune(model_name, val_ids, tuning_rows=None):
    best = (np.inf, None)
    for cfg in GRIDS[model_name]:
        s = score_val_config(model_name, cfg, val_ids)
        if tuning_rows is not None:
            tuning_rows.append({"model": model_name, "setting": json.dumps(cfg, sort_keys=True), "validation_mean_MAE": s})
        if s < best[0]: best = (s, cfg)
    return best[1]


# ---------- notebook cell 14 (XGBoost) ----------
def category_features(meta):
    app = [1.0 if meta["workload"] == "ecommerce" else 0.0, 1.0 if meta["workload"] == "encyclopedia" else 0.0]
    cls = [1.0 if meta["traffic_class"] == k else 0.0 for k in ["steady", "mid", "volatile"]]
    return app + cls


def xgb_row(history, t, meta):
    lags = [history[t - k] if t - k >= 0 else np.nan for k in range(1, 49)]
    lag168 = history[t - 168] if t - 168 >= 0 else np.nan
    hour = t % 24; dow = (t // 24) % 7
    cyc = [np.sin(2 * np.pi * hour / 24), np.cos(2 * np.pi * hour / 24), np.sin(2 * np.pi * dow / 7), np.cos(2 * np.pi * dow / 7)]
    return lags + [lag168] + cyc + category_features(meta)


def fit_xgb(train_ids, cfg, resource, n_jobs=2):
    xx = []; yy = []
    for rid in train_ids:
        raw = series_by_run[rid][resource]; scale = scale_for_run(series_by_run[rid]["total_usage_priced"])
        y = raw / scale; m = meta_by_id[rid]
        for t in range(168, 336): xx.append(xgb_row(y, t, m)); yy.append(y[t])
    model = XGBRegressor(n_estimators=cfg["n_estimators"], max_depth=cfg["max_depth"], learning_rate=cfg["learning_rate"],
                         subsample=.85, colsample_bytree=.9, reg_lambda=2, objective="reg:squarederror",
                         n_jobs=n_jobs, random_state=SEED)
    model.fit(np.asarray(xx), np.asarray(yy))
    return model


def xgb_predict(model, hist_norm, h, meta):
    history = list(np.asarray(hist_norm, float)); pred = []
    for _ in range(h):
        t = len(history); v = float(model.predict(np.asarray(xgb_row(history, t, meta), float).reshape(1, -1))[0])
        v = max(0.0, v); pred.append(v); history.append(v)
    return np.asarray(pred)


def tune_xgb(fit_ids, val_ids, n_jobs=2, tuning_rows=None):
    best = (np.inf, None)
    for cfg in XGB_GRID:
        per = []
        for res in MODEL_RESOURCES:
            model = fit_xgb(fit_ids, cfg, res, n_jobs)
            for rid in val_ids:
                scale = scale_for_run(series_by_run[rid]["total_usage_priced"]); raw = series_by_run[rid][res]
                pred = xgb_predict(model, raw[:168] / scale, 168, meta_by_id[rid]) * scale
                for h in HORIZONS: per.append(metric_row(raw[168:168 + h], pred[:h], raw[:168])["MAE"])
        s = float(np.mean(per))
        if tuning_rows is not None:
            tuning_rows.append({"model": "XGBoost", "setting": json.dumps(cfg, sort_keys=True), "validation_mean_MAE": s})
        if s < best[0]: best = (s, cfg)
    return best[1]


# ---------- notebook cell 20/22 (predictions and metrics), GRU removed ----------
def _rows(rid, model, res, actual_week2, pred):
    meta = meta_by_id[rid]
    return [{"run_id": rid, "workload": meta["workload"], "traffic_class": meta["traffic_class"],
             "refused_pct": meta["refused_pct"], "model": model, "resource": res, "hour_ahead": s + 1,
             "actual_usd": float(actual_week2[s]), "forecast_usd": float(pred[s])} for s in range(168)]


def predict_run(rid, models, settings, xgb_models=None, phase="test"):
    """Forecast week 2 of one run from week 1 for the requested models. Returns prediction rows."""
    meta = meta_by_id[rid]; scale_total = scale_for_run(series_by_run[rid]["total_usage_priced"])
    actuals = {r: series_by_run[rid][r] for r in MODEL_RESOURCES}
    actuals["total_usage_priced"] = series_by_run[rid]["total_usage_priced"]
    out = []
    for model in models:
        if model in ("last_value", "daily_seasonal", "weekly_seasonal", "mean_24h"):
            for res in MODEL_RESOURCES + ["total_usage_priced"]:
                a = actuals[res]; out += _rows(rid, model, res, a[168:], baseline_forecast(a[:168], model, 168))
            continue
        parts = {}
        for res in MODEL_RESOURCES:
            raw = actuals[res]; hist_norm = raw[:168] / scale_total
            if model == "XGBoost":
                pred = xgb_predict(xgb_models[res], hist_norm, 168, meta) * scale_total
            else:
                pred = run_forecast(model, hist_norm, 168, settings[model], rid, res, phase) * scale_total
            parts[res] = pred
            out += _rows(rid, model, res, raw[168:], pred)
        total = sum((parts[r] for r in MODEL_RESOURCES), np.zeros(168))
        out += _rows(rid, model, "total_usage_priced", actuals["total_usage_priced"][168:], total)
    return out


def metrics_from_predictions(predictions):
    metric_rows = []; day_rows = []
    for (rid, model, res), g in predictions.groupby(["run_id", "model", "resource"]):
        g = g.sort_values("hour_ahead"); y = g.actual_usd.to_numpy(); p = g.forecast_usd.to_numpy()
        hist = series_by_run[rid][res][:168]; meta = meta_by_id[rid]
        for h in HORIZONS:
            metric_rows.append({"run_id": rid, "workload": meta["workload"], "traffic_class": meta["traffic_class"],
                                "refused_pct": meta["refused_pct"], "model": model, "resource": res, "horizon": h,
                                **metric_row(y[:h], p[:h], hist)})
        for day in DAYS:
            lo = (day - 1) * 24; hi = day * 24
            day_rows.append({"run_id": rid, "workload": meta["workload"], "traffic_class": meta["traffic_class"],
                             "model": model, "resource": res, "day": day, **metric_row(y[lo:hi], p[lo:hi], hist)})
    return pd.DataFrame(metric_rows), pd.DataFrame(day_rows)
