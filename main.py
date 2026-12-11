import os
import sys
from dotenv import load_dotenv
load_dotenv()

import json

import time

import random

import threading

from datetime import datetime, timedelta

from zoneinfo import ZoneInfo

from contextlib import contextmanager

from concurrent.futures import ThreadPoolExecutor, as_completed

from urllib.parse import quote



import numpy as np

import pandas as pd

import requests

import psycopg2

from psycopg2 import errors

from psycopg2.extras import RealDictCursor, Json

from psycopg2.pool import ThreadedConnectionPool

from flask import Flask

# Optional Guardian observer. It must never control or modify trading decisions.
_GUARDIAN_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "Trading-AII-Guardian")
if _GUARDIAN_DIR not in sys.path:
    sys.path.insert(0, _GUARDIAN_DIR)
try:
    from guardian.bridge import new_signal_trace_id, record_stage, data_fingerprint, trace_function, get_active_trace_id, get_active_symbol, get_active_timeframe
    GUARDIAN_OBSERVER_AVAILABLE = True
except Exception as _guardian_import_error:
    GUARDIAN_OBSERVER_AVAILABLE = False
    print(f"Guardian observer unavailable: {type(_guardian_import_error).__name__}")
    def trace_function(_component):
        return lambda _function: _function
    def get_active_trace_id():
        return None
    def get_active_symbol():
        return None
    def get_active_timeframe():
        return None






# ============================================================

# CONFIGURATION

# ============================================================

#

# ARCHITECTURE OVERVIEW

#

#   PostgreSQL long-term history (unlimited, never deleted)

#       -> Fast Historical Filter (indexed SQL, LIMIT-bounded)

#       -> Feature Similarity (weighted distance)

#       -> Top Relevant Trades (rank + cap)

#       -> Recency-weighted Statistics (per-trade age + similarity weight)

#       -> Historical Evidence (own layer, own status)

#

#   ML Prediction (separate, trained only on strictly-past completed

#   trades, own layer, own status)

#

#   Indicator Confidence (existing weighted-vote engine, own layer,

#   own status)

#

#   Final Decision Engine combines the three layers, weighting only the

#   layers that are actually available/sufficient, and can output

#   BUY / SELL / NO_TRADE.

#

# RULES THAT APPLY EVERYWHERE IN THIS FILE:

#

# 1. Only CLOSED 1-minute candles are used for analysis.

# 2. A signal generated during minute X is for minute X+1.

# 3. Indicator Confidence is NOT a probability of winning.

# 4. Historical Evidence is NOT the same statistic as Indicator

#    Confidence, and is NOT the same statistic as an ML probability.

# 5. Historical setups must: belong to the SAME market, SAME timeframe,

#    SAME direction, have sufficiently SIMILAR setup features, and have

#    been COMPLETED strictly before the current setup (no lookahead).

# 6. Indicator weights/learning, and ML models, are MARKET-SPECIFIC.

#    EUR/USD learning never changes GBP/USD weights or models.

# 7. Trade history in PostgreSQL is permanent. Nothing is ever deleted,

#    truncated, or capped for "storage" reasons. Any LIMIT used when

#    reading history is a *processing* limit for a single decision, not

#    a retention limit -- the rest stays in the database untouched.

# 8. Zero relevant historical trades, or an untrained ML model, is a

#    normal, valid state -- never an error, and never a reason to

#    fabricate a win rate or a probability.

#

# ============================================================





BD_TZ = ZoneInfo("Asia/Dhaka")

TD_TZ = "Asia/Dhaka"

INTERVAL = "1min"

TIMEFRAME = INTERVAL  # explicit timeframe dimension, used by history/ML layers





SYMBOLS = [

     "GBP/AUD", "ETH/USD",

]





# ============================================================

# MARKET-SPECIFIC INDICATOR WEIGHTS

# ============================================================

#

# Every symbol gets its own copy of these in the database. Learning is

# performed with WHERE symbol=<symbol> AND name=<indicator>, so one

# market can never modify another market's weights.

#

# ============================================================



DEFAULT_WEIGHTS = {

    "trend": 15.0, "rsi": 10.0, "bb": 10.0, "volume": 7.0,

    "adx": 8.0, "ema": 10.0, "macd": 15.0, "vwap": 10.0, "candle": 10.0,

}





# All credentials are supplied by the deployment environment; never commit secrets.
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
if not DATABASE_URL:
    raise RuntimeError("DATABASE_URL is required; configure it in the host secret manager.")

API_KEYS = [
    ((os.getenv(f"TWELVE_DATA_API_KEY_{index}") or os.getenv(f"TWELVE_KEY_{index}") or "").strip())
    for index in range(1, 7)
]
API_KEYS = [key for key in API_KEYS if key]
if not API_KEYS:
    raise RuntimeError("At least TWELVE_DATA_API_KEY_1 must be configured.")

TELEGRAM_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()

RESULT_KEY_ENTRY = (os.getenv("RESULT_KEY_ENTRY") or API_KEYS[0]).strip()
RESULT_KEY_EXIT = os.getenv(
    "RESULT_KEY_EXIT"
) or (API_KEYS[1] if len(API_KEYS) > 1 else API_KEYS[0])
RESULT_KEY_EXIT = RESULT_KEY_EXIT.strip()





# ============================================================

# SIGNAL FILTERS (Indicator layer)

# ============================================================



MIN_TRADE_CONFIDENCE = float(os.getenv("MIN_TRADE_CONFIDENCE", "60"))

STRONG_CONFIDENCE = float(os.getenv("STRONG_CONFIDENCE", "80"))

MIN_DIRECTIONAL_VOTES = max(1, int(os.getenv("MIN_DIRECTIONAL_VOTES", "4")))

MAX_DIRECTIONAL_CONFLICT = float(os.getenv("MAX_DIRECTIONAL_CONFLICT", "0.45"))





# ============================================================

# API SETTINGS

# ============================================================



API_RETRIES = max(0, int(os.getenv("API_RETRIES", "2")))

RESULT_MAX_RETRIES = max(1, int(os.getenv("RESULT_MAX_RETRIES", "4")))

RESULT_RETRY_SECONDS = max(1, int(os.getenv("RESULT_RETRY_SECONDS", "30")))

API_TIMEOUT = max(1, int(os.getenv("API_TIMEOUT", "15")))

BATCH_API_TIMEOUT = max(1, int(os.getenv("BATCH_API_TIMEOUT", "30")))





# ============================================================

# HISTORICAL EVIDENCE PIPELINE SETTINGS

# ============================================================

#

#   Stage 1/2 - Fast Historical Filter: bounded, index-backed SQL query

#               (HISTORICAL_LOOKBACK candidates at most). This is a

#               *processing* cap, not a retention limit -- everything

#               else stays in PostgreSQL untouched.

#   Stage 3   - Feature Similarity: weighted distance vs current setup.

#   Stage 4   - Top Relevant Trades: closest HISTORICAL_TOP_N kept.

#   Stage 5   - Recency-weighted statistics + effective sample size.

#

# ============================================================



# Minimum number of *effective* samples before Historical Win Rate is

# considered statistically usable (Stage 3 "minimum useful sample").

HISTORICAL_MIN_SAMPLES = max(10, int(os.getenv("HISTORICAL_MIN_SAMPLES", "20")))



# Effective sample size at/above which historical evidence is "STRONG".

HISTORICAL_STRONG_SAMPLE_MIN = max(

    HISTORICAL_MIN_SAMPLES, float(os.getenv("HISTORICAL_STRONG_SAMPLE_MIN", "100"))

)



# Stage 4: how many closest-matching historical trades to actually use.

# This is the "Top 500" processing limit from the architecture spec.

HISTORICAL_TOP_N = max(1, int(os.getenv("HISTORICAL_TOP_N", "500")))



# Stage 1/2: SQL candidate pool size, must be able to hold at least

# HISTORICAL_TOP_N candidates. Bounded so a single decision never needs

# to scan or load the full table, no matter how large it grows.

HISTORICAL_LOOKBACK = max(

    HISTORICAL_TOP_N, int(os.getenv("HISTORICAL_LOOKBACK", "5000"))

)



# Smaller distance = more similar. Below this, a historical setup is

# considered a genuine match at all.

HISTORICAL_DISTANCE_THRESHOLD = float(os.getenv("HISTORICAL_DISTANCE_THRESHOLD", "0.42"))



# Half-life (in days) used for the recency weighting of historical

# trades: a trade exactly this many days old gets half the weight of a

# brand-new trade with identical similarity.

HISTORICAL_RECENCY_HALF_LIFE_DAYS = max(

    0.1, float(os.getenv("HISTORICAL_RECENCY_HALF_LIFE_DAYS", "30"))

)



# Minimum *effective* sample size before the historical win rate is

# allowed to influence expiry sizing (a conservative, non-guaranteeing

# adjustment only -- see _choose_expiry).

HISTORICAL_CONFIDENCE_MIN_SAMPLES = max(

    HISTORICAL_MIN_SAMPLES, int(os.getenv("HISTORICAL_CONFIDENCE_MIN_SAMPLES", "30"))

)





# ============================================================

# ML PREDICTION LAYER SETTINGS

# ============================================================



ML_ENABLED = os.getenv("ML_ENABLED", "true").strip().lower() not in {"0", "false", "no"}

ML_MIN_TRAINING_SAMPLES = max(10, int(os.getenv("ML_MIN_TRAINING_SAMPLES", "50")))

ML_RETRAIN_COOLDOWN_MINUTES = max(1, int(os.getenv("ML_RETRAIN_COOLDOWN_MINUTES", "30")))

ML_L2_REG = max(0.0, float(os.getenv("ML_L2_REG", "0.01")))

ML_LEARNING_RATE = max(1e-4, float(os.getenv("ML_LEARNING_RATE", "0.1")))

ML_TRAIN_ITERATIONS = max(50, int(os.getenv("ML_TRAIN_ITERATIONS", "300")))

ML_TRAIN_HISTORY_LIMIT = max(

    ML_MIN_TRAINING_SAMPLES, int(os.getenv("ML_TRAIN_HISTORY_LIMIT", "20000"))

)





# ============================================================

# FINAL DECISION ENGINE SETTINGS

# ============================================================



FINAL_WEIGHT_INDICATOR = max(0.0, float(os.getenv("FINAL_WEIGHT_INDICATOR", "0.5")))

FINAL_WEIGHT_HISTORICAL = max(0.0, float(os.getenv("FINAL_WEIGHT_HISTORICAL", "0.3")))

FINAL_WEIGHT_ML = max(0.0, float(os.getenv("FINAL_WEIGHT_ML", "0.2")))

FINAL_MIN_COMBINED_CONFIDENCE = float(

    os.getenv("FINAL_MIN_COMBINED_CONFIDENCE", str(MIN_TRADE_CONFIDENCE))

)

# If historical evidence is STRONG and clearly says this setup loses,

# veto the trade regardless of indicator/ML opinion.

FINAL_HISTORICAL_VETO_WIN_RATE = float(os.getenv("FINAL_HISTORICAL_VETO_WIN_RATE", "35"))





# ============================================================

# EXPIRY LIMITS

# ============================================================



MIN_EXPIRY_MINUTES = max(1, int(os.getenv("MIN_EXPIRY_MINUTES", "5")))

MAX_EXPIRY_MINUTES = max(MIN_EXPIRY_MINUTES, int(os.getenv("MAX_EXPIRY_MINUTES", "15")))

MAX_CANDLE_AGE_MINUTES = max(1, int(os.getenv("MAX_CANDLE_AGE_MINUTES", "3")))

FINAL_CANDIDATE_COUNT = max(1, int(os.getenv("FINAL_CANDIDATE_COUNT", "5")))

RESULT_PROCESSING_TIMEOUT_MINUTES = max(1, int(os.getenv("RESULT_PROCESSING_TIMEOUT_MINUTES", "10")))





# ============================================================

# HISTORICAL SETUP FEATURES

# ============================================================



FEATURE_NAMES = [

    "rsi_norm", "adx_norm", "bb_position", "ema_spread_norm",

    "macd_hist_norm", "vwap_distance_norm", "volume_ratio_norm",

    "atr_pct_norm", "sma20_sma50_norm", "price_sma20_norm",

    "candle_strength", "trend_strength", "directional_confidence_norm",

    "buy_vote_ratio", "sell_vote_ratio",

]





# ============================================================

# SIMILARITY WEIGHTS (feature-similarity only, NOT indicator votes)

# ============================================================



SIMILARITY_WEIGHTS = {

    "rsi_norm": 1.00, "adx_norm": 0.70, "bb_position": 0.90,

    "ema_spread_norm": 1.00, "macd_hist_norm": 1.00,

    "vwap_distance_norm": 0.90, "volume_ratio_norm": 0.50,

    "atr_pct_norm": 0.60, "sma20_sma50_norm": 0.90,

    "price_sma20_norm": 0.70, "candle_strength": 0.50,

    "trend_strength": 0.70, "directional_confidence_norm": 0.80,

    "buy_vote_ratio": 0.70, "sell_vote_ratio": 0.70,

}





# ============================================================

# GENERAL HELPERS

# ============================================================



def get_now():

    return datetime.now(BD_TZ)





def _guardian_compact(value):
    """Recursively bound numeric evidence while retaining shapes and fingerprints."""
    try:
        if isinstance(value, dict):
            return {str(k): _guardian_compact(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            if len(value) > 100:
                return {"item_count": len(value), "fingerprint": data_fingerprint(value),
                        "trace_completeness": "HASH_ONLY"}
            return [_guardian_compact(v) for v in value]
        if isinstance(value, pd.DataFrame):
            numeric = value.select_dtypes(include=[np.number])
            return {
                "type": "DataFrame", "rows": int(len(value)),
                "columns": [str(x) for x in value.columns],
                "numeric_min": _json_safe(numeric.min().to_dict()) if len(numeric.columns) else {},
                "numeric_max": _json_safe(numeric.max().to_dict()) if len(numeric.columns) else {},
                "tail": _json_safe(value.tail(5).to_dict(orient="records")),
                "fingerprint": data_fingerprint(value),
                "trace_completeness": "SUMMARY_WITH_FINGERPRINT",
            }
        if isinstance(value, pd.Series):
            numeric = pd.to_numeric(value, errors="coerce")
            return {
                "type": "Series", "count": int(len(value)),
                "min": _safe_float(numeric.min(), None),
                "max": _safe_float(numeric.max(), None),
                "head": _json_safe(value.head(3).tolist()),
                "tail": _json_safe(value.tail(5).tolist()),
                "fingerprint": data_fingerprint(value.to_frame()),
                "trace_completeness": "SUMMARY_WITH_FINGERPRINT",
            }
        if isinstance(value, np.ndarray):
            flat = value.reshape(-1)
            return {
                "type": "ndarray", "shape": list(value.shape), "dtype": str(value.dtype),
                "count": int(value.size), "fingerprint": data_fingerprint(value),
                "head": _json_safe(flat[:5].tolist()), "tail": _json_safe(flat[-5:].tolist()),
                "min": _safe_float(np.nanmin(value), None) if value.size else None,
                "max": _safe_float(np.nanmax(value), None) if value.size else None,
                "trace_completeness": "SUMMARY_WITH_FINGERPRINT",
            }
        return _json_safe(value)
    except Exception as exc:
        return {"trace_completeness": "INCOMPLETE", "summary_error": type(exc).__name__}


def _guardian_formula_trace(component, operation, *, inputs=None, parameters=None,
                            intermediates=None, outputs=None, decision=None,
                            data_quality=None, status="ok", symbol=None):
    """Best-effort formula-step audit. It cannot alter the trading result."""
    if not GUARDIAN_OBSERVER_AVAILABLE:
        return
    trace_id = get_active_trace_id()
    if not trace_id:
        return
    try:
        record_stage(
            trace_id=trace_id, component=component, operation=operation,
            symbol=symbol or get_active_symbol(), timeframe=get_active_timeframe() or TIMEFRAME,
            inputs=_guardian_compact(inputs or {}),
            parameters=_guardian_compact(parameters or {}),
            intermediates=_guardian_compact(intermediates or {}),
            outputs=_guardian_compact(outputs or {}),
            decision=_guardian_compact(decision or {}),
            data_quality={"trace_completeness": "FORMULA_STEP", **(data_quality or {})},
            status=status,
        )
    except Exception:
        # Auditing is strictly observational.
        pass


def _safe_float(value, default=np.nan):

    try:

        x = float(value)

        return x if np.isfinite(x) else default

    except (TypeError, ValueError):

        return default





def _clamp(value, low=0.0, high=1.0):

    try:

        return float(max(low, min(high, value)))

    except (TypeError, ValueError):

        return low





def _opinion(signal, strength=0.0, reason=""):

    return {

        "signal": signal if signal in {"BUY", "SELL", "HOLD"} else "HOLD",

        "strength": round(_clamp(strength), 4),

        "reason": str(reason),

    }





def _json_safe(value):

    if isinstance(value, dict):

        return {str(k): _json_safe(v) for k, v in value.items()}

    if isinstance(value, (list, tuple)):

        return [_json_safe(v) for v in value]

    if isinstance(value, (np.floating, np.integer)):

        value = value.item()

    if isinstance(value, float):

        return None if not np.isfinite(value) else value

    if isinstance(value, datetime):

        return value.isoformat()

    return value





# ============================================================

# DATABASE

# ============================================================



_pool = ThreadedConnectionPool(minconn=2, maxconn=10, dsn=DATABASE_URL)





@contextmanager

def db_conn():

    conn = _pool.getconn()

    try:

        yield conn

    except Exception:

        conn.rollback()

        raise

    finally:

        _pool.putconn(conn)





def init_db():

    with db_conn() as conn:

        cur = conn.cursor()



        cur.execute(

            """

            CREATE TABLE IF NOT EXISTS trading_stats (

                id SERIAL PRIMARY KEY,

                total_trades INTEGER NOT NULL DEFAULT 0,

                wins INTEGER NOT NULL DEFAULT 0,

                losses INTEGER NOT NULL DEFAULT 0

            );



            CREATE TABLE IF NOT EXISTS trades (

                id SERIAL PRIMARY KEY,

                symbol TEXT NOT NULL,

                entry_price DOUBLE PRECISION,

                signal_price DOUBLE PRECISION,

                side TEXT NOT NULL CHECK (side IN ('BUY','SELL')),

                start_time TIMESTAMPTZ NOT NULL,

                expiry_time TIMESTAMPTZ NOT NULL,

                rec_time INTEGER NOT NULL,

                indicators_status JSONB NOT NULL DEFAULT '{}'::jsonb,

                indicator_opinions JSONB NOT NULL DEFAULT '{}'::jsonb,

                setup_features JSONB NOT NULL DEFAULT '{}'::jsonb,

                indicator_confidence DOUBLE PRECISION,

                historical_count INTEGER NOT NULL DEFAULT 0,

                historical_wins INTEGER NOT NULL DEFAULT 0,

                historical_losses INTEGER NOT NULL DEFAULT 0,

                historical_win_rate DOUBLE PRECISION,

                historical_distance DOUBLE PRECISION,

                status TEXT NOT NULL DEFAULT 'ACTIVE',

                result TEXT NOT NULL DEFAULT 'PENDING',

                retry_count INTEGER NOT NULL DEFAULT 0,

                next_retry_time TIMESTAMPTZ,

                msg_sent BOOLEAN NOT NULL DEFAULT FALSE,

                result_sent BOOLEAN NOT NULL DEFAULT FALSE,

                entry_message TEXT,

                result_message TEXT,

                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()

            );



            CREATE TABLE IF NOT EXISTS indicator_weights (

                symbol TEXT NOT NULL,

                name TEXT NOT NULL,

                weight DOUBLE PRECISION NOT NULL,

                accuracy_factor DOUBLE PRECISION NOT NULL DEFAULT 1.0,

                PRIMARY KEY (symbol, name)

            );



            -- Market-specific ML models (logistic regression), separate

            -- per symbol AND side, so learning never crosses markets.

            CREATE TABLE IF NOT EXISTS ml_models (

                symbol TEXT NOT NULL,

                side TEXT NOT NULL CHECK (side IN ('BUY','SELL')),

                weights JSONB NOT NULL,

                bias DOUBLE PRECISION NOT NULL,

                feature_names JSONB NOT NULL,

                training_samples INTEGER NOT NULL DEFAULT 0,

                train_accuracy DOUBLE PRECISION,

                trained_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

                PRIMARY KEY (symbol, side)

            );



            -- Migration-safe additive columns (existing deployments keep

            -- their data; nothing here ever deletes or truncates rows).

            ALTER TABLE trades ADD COLUMN IF NOT EXISTS setup_features JSONB NOT NULL DEFAULT '{}'::jsonb;

            ALTER TABLE trades ADD COLUMN IF NOT EXISTS indicator_confidence DOUBLE PRECISION;

            ALTER TABLE trades ADD COLUMN IF NOT EXISTS historical_count INTEGER NOT NULL DEFAULT 0;

            ALTER TABLE trades ADD COLUMN IF NOT EXISTS historical_wins INTEGER NOT NULL DEFAULT 0;

            ALTER TABLE trades ADD COLUMN IF NOT EXISTS historical_losses INTEGER NOT NULL DEFAULT 0;

            ALTER TABLE trades ADD COLUMN IF NOT EXISTS historical_win_rate DOUBLE PRECISION;

            ALTER TABLE trades ADD COLUMN IF NOT EXISTS historical_distance DOUBLE PRECISION;

            ALTER TABLE trades ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ NOT NULL DEFAULT NOW();

            ALTER TABLE trades ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW();

            ALTER TABLE trades ADD COLUMN IF NOT EXISTS result_sent BOOLEAN NOT NULL DEFAULT FALSE;

            ALTER TABLE trades ADD COLUMN IF NOT EXISTS msg_sent BOOLEAN NOT NULL DEFAULT FALSE;

            ALTER TABLE trades ADD COLUMN IF NOT EXISTS entry_delivery_claimed_at TIMESTAMPTZ;
            ALTER TABLE trades ADD COLUMN IF NOT EXISTS result_delivery_claimed_at TIMESTAMPTZ;
            ALTER TABLE trades ADD COLUMN IF NOT EXISTS entry_delivery_attempts INTEGER NOT NULL DEFAULT 0;
            ALTER TABLE trades ADD COLUMN IF NOT EXISTS result_delivery_attempts INTEGER NOT NULL DEFAULT 0;

            ALTER TABLE trades ADD COLUMN IF NOT EXISTS signal_price DOUBLE PRECISION;

            ALTER TABLE trades ADD COLUMN IF NOT EXISTS entry_message TEXT;

            ALTER TABLE trades ADD COLUMN IF NOT EXISTS result_message TEXT;

            ALTER TABLE trades ADD COLUMN IF NOT EXISTS retry_count INTEGER NOT NULL DEFAULT 0;

            ALTER TABLE trades ADD COLUMN IF NOT EXISTS next_retry_time TIMESTAMPTZ;

            ALTER TABLE trades ADD COLUMN IF NOT EXISTS indicator_opinions JSONB NOT NULL DEFAULT '{}'::jsonb;



            -- New columns for the layered Historical Evidence / ML / Final

            -- Decision architecture.

            ALTER TABLE trades ADD COLUMN IF NOT EXISTS timeframe TEXT NOT NULL DEFAULT '1min';

            ALTER TABLE trades ADD COLUMN IF NOT EXISTS historical_weighted_win_rate DOUBLE PRECISION;

            ALTER TABLE trades ADD COLUMN IF NOT EXISTS historical_effective_sample_size DOUBLE PRECISION;

            ALTER TABLE trades ADD COLUMN IF NOT EXISTS historical_similarity_strength DOUBLE PRECISION;

            ALTER TABLE trades ADD COLUMN IF NOT EXISTS historical_evidence_status TEXT;

            ALTER TABLE trades ADD COLUMN IF NOT EXISTS ml_probability DOUBLE PRECISION;

            ALTER TABLE trades ADD COLUMN IF NOT EXISTS ml_status TEXT;

            ALTER TABLE trades ADD COLUMN IF NOT EXISTS final_decision_meta JSONB NOT NULL DEFAULT '{}'::jsonb;



            INSERT INTO trading_stats(total_trades, wins, losses)

            SELECT 0, 0, 0

            WHERE NOT EXISTS (SELECT 1 FROM trading_stats);



            CREATE INDEX IF NOT EXISTS idx_trades_result_queue

                ON trades(status, next_retry_time, id);



            CREATE INDEX IF NOT EXISTS idx_trades_expiry

                ON trades(status, expiry_time);



            CREATE INDEX IF NOT EXISTS idx_trades_history

                ON trades(symbol, side, status, result, start_time);



            -- Timeframe-aware composite index backing the Fast Historical

            -- Filter stage; keeps the candidate lookup index-supported as

            -- the table grows into the millions of rows.

            CREATE INDEX IF NOT EXISTS idx_trades_history_tf

                ON trades(symbol, timeframe, side, status, result, start_time DESC);



            CREATE UNIQUE INDEX IF NOT EXISTS uq_one_live_trade

                ON trades((1))

                WHERE status IN ('ACTIVE', 'PENDING_RESULT', 'RESULT_PROCESSING');

            """

        )



        for symbol in SYMBOLS:

            for name, weight in DEFAULT_WEIGHTS.items():

                cur.execute(

                    """

                    INSERT INTO indicator_weights(symbol, name, weight)

                    VALUES(%s, %s, %s)

                    ON CONFLICT(symbol, name) DO NOTHING

                    """,

                    (symbol, name, weight),

                )



        conn.commit()

        cur.close()





def get_stats():

    try:

        with db_conn() as conn:

            cur = conn.cursor(cursor_factory=RealDictCursor)

            cur.execute(

                "SELECT total_trades, wins, losses FROM trading_stats ORDER BY id LIMIT 1"

            )

            row = cur.fetchone()

            cur.close()

            return dict(row) if row else {"total_trades": 0, "wins": 0, "losses": 0}

    except Exception as exc:

        print(f"Get Stats Error: {exc}")

        return {"total_trades": 0, "wins": 0, "losses": 0}





# ============================================================

# MARKET-SPECIFIC WEIGHTS

# ============================================================



def get_weights(symbol):

    try:

        with db_conn() as conn:

            cur = conn.cursor(cursor_factory=RealDictCursor)

            cur.execute(

                "SELECT name, weight, accuracy_factor FROM indicator_weights WHERE symbol=%s",

                (symbol,),

            )

            rows = cur.fetchall()

            cur.close()



        weights = {}

        for row in rows:

            name = row["name"]

            weight = _safe_float(row["weight"], DEFAULT_WEIGHTS.get(name, 0.0))

            accuracy = _safe_float(row["accuracy_factor"], 1.0)

            weights[name] = weight * accuracy



        for name, default in DEFAULT_WEIGHTS.items():

            weights.setdefault(name, default)



        return weights

    except Exception as exc:

        print(f"Get Weights Error: {exc}")

        return DEFAULT_WEIGHTS.copy()





# ============================================================

# WEB / TELEGRAM

# ============================================================



app = Flask(__name__)





@app.route("/")

def home():

    return "Trading AI Bot is running!"





def run_web():

    port = int(os.environ.get("PORT", "10000"))

    app.run(host="0.0.0.0", port=port, threaded=True)





_telegram_lock = threading.Lock()





def send_telegram_msg(message, trace_id=None, trade_id=None, message_type="unknown"):

    def _trace_delivery(operation, status, outputs=None, reason=None):

        if not (GUARDIAN_OBSERVER_AVAILABLE and trace_id):

            return

        try:

            record_stage(

                trace_id=trace_id, component="notification.telegram",

                operation=operation,

                inputs={"trade_id": trade_id, "message_type": message_type,

                        "message_length": len(message) if isinstance(message, str) else None},

                outputs=outputs or {},

                decision={"delivery_status": status, "failure_reason": reason},

                data_quality={"message_body_logged": False, "credentials_or_chat_id_logged": False},

                status=status,

            )

        except Exception:

            pass



    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:

        print("Telegram configuration missing; message not sent.")

        _trace_delivery("telegram_delivery_skipped", "not_configured", reason="missing_configuration")

        return False



    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"



    with _telegram_lock:

        try:

            response = requests.post(

                url,

                json={"chat_id": TELEGRAM_CHAT_ID, "text": message},

                timeout=10,

            )

            response.raise_for_status()

            data = response.json()



            if not data.get("ok"):

                print("Telegram API Error: response was not accepted")

                _trace_delivery("telegram_delivery_rejected", "failed", reason="provider_rejected")

                return False



            _trace_delivery("telegram_delivery_accepted", "sent",

                            outputs={"http_status": response.status_code, "provider_accepted": True})

            return True

        except Exception as exc:

            print(f"Telegram Send Error: {type(exc).__name__}")

            _trace_delivery("telegram_delivery_failed", "failed",

                            reason=type(exc).__name__)

            # Provider outcome is ambiguous; keep the lease until expiry.
            return None





# ============================================================

# TWELVE DATA API

# ============================================================



def _request_json(url, timeout, retries=API_RETRIES):

    last_error = None
    retry_reasons = []
    final_http_status = None
    provider_error_code = None
    attempt_count = 0

    for attempt in range(retries + 1):
        attempt_count = attempt + 1
        response = None

        try:

            response = requests.get(url, timeout=timeout)



            final_http_status = response.status_code
            if response.status_code == 429:

                if attempt < retries:
                    retry_reasons.append({"attempt": attempt + 1, "reason": "http_429"})

                    retry_after = response.headers.get("Retry-After")

                    try:

                        wait = float(retry_after)

                    except (TypeError, ValueError):

                        wait = min(30.0, 2.0 ** attempt)

                    time.sleep(wait)

                    continue

                raise RuntimeError("Twelve Data rate limit (HTTP 429).")



            if response.status_code in {500, 502, 503, 504} and attempt < retries:
                retry_reasons.append({"attempt": attempt + 1, "reason": f"http_{response.status_code}"})
                time.sleep(min(10.0, 1.5 ** attempt + random.random()))

                continue



            response.raise_for_status()

            data = response.json()



            if isinstance(data, dict) and data.get("status") == "error":

                code = data.get("code")
                provider_error_code = code

                message = data.get("message", data)



                if code in {400, 401, 403, 404}:

                    raise RuntimeError(f"Twelve Data error {code}: {message}")



                if attempt < retries:

                    time.sleep(min(10.0, 1.5 ** attempt + random.random()))

                    continue



                raise RuntimeError(f"Twelve Data error: {message}")



            _guardian_formula_trace(
                "market_data.http", "provider_http_request_success",
                inputs={"timeout_seconds": timeout, "maximum_retries": retries},
                intermediates={"attempt_count": attempt_count, "retry_reasons": retry_reasons},
                outputs={"http_status": final_http_status,
                         "provider_error_code": provider_error_code,
                         "response_type": type(data).__name__},
                decision={"request_succeeded": True},
            )
            return data



        except (requests.Timeout, requests.ConnectionError) as exc:

            last_error = exc
            retry_reasons.append({"attempt": attempt + 1, "reason": type(exc).__name__})

            if attempt < retries:

                time.sleep(min(10.0, 1.5 ** attempt + random.random()))



        except (requests.HTTPError, ValueError, RuntimeError) as exc:

            last_error = exc

            status = getattr(response, "status_code", None)
            final_http_status = status
            retry_reasons.append({"attempt": attempt + 1, "reason": type(exc).__name__,
                                  "http_status": status})



            if isinstance(exc, requests.HTTPError) and status not in {429, 500, 502, 503, 504}:

                break



            if "Twelve Data error 4" in str(exc):

                break



            if attempt < retries:

                time.sleep(min(10.0, 1.5 ** attempt + random.random()))



    _guardian_formula_trace(
        "market_data.http", "provider_http_request_failed",
        inputs={"timeout_seconds": timeout, "maximum_retries": retries},
        intermediates={"attempt_count": attempt_count,
                       "retry_reasons": retry_reasons},
        outputs={"http_status": final_http_status,
                 "provider_error_code": provider_error_code,
                 "error_type": type(last_error).__name__ if last_error else "UnknownError"},
        decision={"request_succeeded": False},
        status="error",
    )
    print(f"Market API Error: {type(last_error).__name__ if last_error else 'UnknownError'}")

    return None





@trace_function("market_data.extract_values")
def _extract_values(data, symbol):
    if not isinstance(data, dict):
        _guardian_formula_trace("market_data.extract_values", "provider_response_shape_gate",
            inputs={"symbol": symbol, "response_type": type(data).__name__},
            decision={"accepted": False, "reason": "response_not_dictionary"})
        return None
    if isinstance(data.get("values"), list):
        values = data["values"]
        _guardian_formula_trace("market_data.extract_values", "single_symbol_values_extraction",
            inputs={"symbol": symbol}, outputs={"candle_count": len(values)},
            decision={"accepted": True, "response_shape": "single_symbol"})
        return values
    symbol_data = data.get(symbol)
    if isinstance(symbol_data, dict):
        if symbol_data.get("status") == "error":
            _guardian_formula_trace("market_data.extract_values", "provider_symbol_error",
                inputs={"symbol": symbol, "provider_status": symbol_data.get("status")},
                outputs={"provider_error_message": str(symbol_data.get("message", ""))[:300]},
                decision={"accepted": False, "reason": "provider_symbol_error"}, status="error")
            print(f"Batch symbol error for {symbol}: {symbol_data.get('message', symbol_data)}")
            return None
        if isinstance(symbol_data.get("values"), list):
            values = symbol_data["values"]
            _guardian_formula_trace("market_data.extract_values", "batch_symbol_values_extraction",
                inputs={"symbol": symbol}, outputs={"candle_count": len(values)},
                decision={"accepted": True, "response_shape": "symbol_keyed_batch"})
            return values
    _guardian_formula_trace("market_data.extract_values", "missing_symbol_values",
        inputs={"symbol": symbol, "response_keys": list(data.keys())[:50]},
        decision={"accepted": False, "reason": "no_values_for_symbol"})
    return None





def _api_url(symbol, api_key, outputsize=None, start_dt=None, end_dt=None):

    params = [

        f"symbol={quote(symbol, safe='/')}",

        f"interval={INTERVAL}",

        f"timezone={quote(TD_TZ, safe='')}",

        f"apikey={quote(api_key.strip(), safe='')}",

    ]



    if outputsize is not None:

        params.append(f"outputsize={int(outputsize)}")



    if start_dt is not None:

        params.append(

            "start_date=" + quote(start_dt.astimezone(BD_TZ).strftime("%Y-%m-%dT%H:%M:%S"), safe="")

        )



    if end_dt is not None:

        params.append(

            "end_date=" + quote(end_dt.astimezone(BD_TZ).strftime("%Y-%m-%dT%H:%M:%S"), safe="")

        )



    return "https://api.twelvedata.com/time_series?" + "&".join(params)





@trace_function("market_data.single_request")
def get_market_data(symbol, api_key, outputsize=100):

    if not api_key:
        _guardian_formula_trace(
            "market_data.single_request", "missing_api_key_gate",
            inputs={"symbol": symbol},
            decision={"request_sent": False, "reason": "api_key_not_configured"},
            status="error",
        )
        return None

    data = _request_json(_api_url(symbol, api_key, outputsize=outputsize), API_TIMEOUT)
    values = _extract_values(data, symbol)
    _guardian_formula_trace(
        "market_data.single_request", "provider_request_and_extraction",
        inputs={"symbol": symbol, "interval": INTERVAL, "outputsize": int(outputsize),
                "timezone": TD_TZ, "timeout_seconds": API_TIMEOUT},
        intermediates={"response_type": type(data).__name__,
                       "provider_status": data.get("status") if isinstance(data, dict) else None,
                       "provider_code": data.get("code") if isinstance(data, dict) else None},
        outputs={"candle_count": len(values) if values else 0},
        decision={"request_succeeded": bool(values),
                  "failure_reason": None if values else "request_or_value_extraction_failed"},
        status="ok" if values else "error",
    )
    return values





@trace_function("market_data.window_request")
def get_market_data_window(symbol, api_key, start_dt, end_dt):

    if not api_key:
        _guardian_formula_trace(
            "market_data.window_request", "missing_api_key_gate",
            inputs={"symbol": symbol, "start_time": start_dt, "end_time": end_dt},
            decision={"request_sent": False, "reason": "api_key_not_configured"},
            status="error",
        )
        return None

    data = _request_json(
        _api_url(symbol, api_key, start_dt=start_dt, end_dt=end_dt), API_TIMEOUT
    )
    values = _extract_values(data, symbol)
    _guardian_formula_trace(
        "market_data.window_request", "provider_window_request_and_extraction",
        inputs={"symbol": symbol, "start_time": start_dt, "end_time": end_dt,
                "interval": INTERVAL, "timezone": TD_TZ, "timeout_seconds": API_TIMEOUT},
        intermediates={"response_type": type(data).__name__,
                       "provider_status": data.get("status") if isinstance(data, dict) else None,
                       "provider_code": data.get("code") if isinstance(data, dict) else None},
        outputs={"candle_count": len(values) if values else 0},
        decision={"request_succeeded": bool(values),
                  "failure_reason": None if values else "request_or_value_extraction_failed"},
        status="ok" if values else "error",
    )
    return values





@trace_function("market_data.batch_request")
def get_batch_market_data(symbols_list, api_key, outputsize=100):

    if not api_key or not symbols_list:
        _guardian_formula_trace(
            "market_data.batch_request", "batch_request_precondition_gate",
            inputs={"symbol_count": len(symbols_list or []), "api_key_configured": bool(api_key)},
            decision={"request_sent": False,
                      "reason": "missing_api_key" if not api_key else "empty_symbol_list"},
            status="error",
        )
        return {}

    symbol_param = quote(",".join(symbols_list), safe=",/")

    url = (

        "https://api.twelvedata.com/time_series?"

        f"symbol={symbol_param}&interval={INTERVAL}&outputsize={int(outputsize)}"

        f"&timezone={quote(TD_TZ, safe='')}&apikey={quote(api_key.strip(), safe='')}"

    )



    data = _request_json(url, BATCH_API_TIMEOUT)

    if not isinstance(data, dict):
        _guardian_formula_trace(
            "market_data.batch_request", "batch_provider_response_shape_gate",
            inputs={"symbol_count": len(symbols_list), "interval": INTERVAL,
                    "outputsize": int(outputsize), "timezone": TD_TZ},
            intermediates={"response_type": type(data).__name__},
            outputs={"successful_symbol_count": 0},
            decision={"accepted": False, "reason": "provider_response_not_dictionary"},
            status="error",
        )
        return {}

    result = {}
    candle_counts = {}
    for symbol in symbols_list:
        values = _extract_values(data, symbol)
        if values:
            result[symbol] = values
            candle_counts[symbol] = len(values)

    missing_symbols = [symbol for symbol in symbols_list if symbol not in result]
    _guardian_formula_trace(
        "market_data.batch_request", "batch_symbol_extraction_summary",
        inputs={"requested_symbols": symbols_list, "interval": INTERVAL,
                "outputsize": int(outputsize), "timezone": TD_TZ,
                "timeout_seconds": BATCH_API_TIMEOUT},
        intermediates={"candle_counts_by_symbol": candle_counts},
        outputs={"requested_symbol_count": len(symbols_list),
                 "successful_symbol_count": len(result),
                 "missing_symbols": missing_symbols},
        decision={"all_symbols_succeeded": len(result) == len(symbols_list)},
        status="ok" if result else "error",
    )
    return result





@trace_function("candles.parse_datetime")
def _parse_candle_datetime(text):
    if not text:
        _guardian_formula_trace("candles.parse_datetime", "empty_timestamp_input",
            inputs={"timestamp": text}, decision={"parsed": False, "reason": "empty"})
        return None
    try:
        dt = datetime.strptime(str(text), "%Y-%m-%d %H:%M:%S")
        result = dt.replace(tzinfo=BD_TZ)
        _guardian_formula_trace("candles.parse_datetime", "parse_provider_timestamp",
            inputs={"timestamp_text": str(text)},
            parameters={"format": "%Y-%m-%d %H:%M:%S", "timezone": "Asia/Dhaka"},
            outputs={"parsed_datetime": result}, decision={"parsed": True})
        return result
    except (TypeError, ValueError) as exc:
        _guardian_formula_trace("candles.parse_datetime", "timestamp_parse_failure",
            inputs={"timestamp_text": str(text)[:100]},
            outputs={"error_type": type(exc).__name__},
            decision={"parsed": False, "reason": "format_or_value_error"}, status="error")
        return None





@trace_function("candles.sort")
def _sort_values_chronologically(values):

    rows = {}
    invalid_rows = 0
    invalid_timestamps = 0
    duplicate_timestamps = 0
    for item in values or []:
        if not isinstance(item, dict):
            invalid_rows += 1
            continue
        dt = _parse_candle_datetime(item.get("datetime"))
        if dt is not None:
            if dt in rows:
                duplicate_timestamps += 1
            rows[dt] = item
        else:
            invalid_timestamps += 1
    sorted_rows = [item for _, item in sorted(rows.items(), key=lambda x: x[0])]
    _guardian_formula_trace("candles.sort", "timestamp_sort_and_duplicate_resolution",
        inputs={"input_rows": len(values or [])},
        intermediates={"invalid_non_dictionary_rows": invalid_rows,
                       "invalid_timestamp_rows": invalid_timestamps,
                       "duplicate_timestamps_overwritten": duplicate_timestamps,
                       "unique_timestamp_count": len(rows)},
        outputs={"sorted_rows": len(sorted_rows),
                 "first_timestamp": (sorted_rows[0].get("datetime") if sorted_rows else None),
                 "last_timestamp": (sorted_rows[-1].get("datetime") if sorted_rows else None)},
        decision={"sort_order": "ascending", "duplicate_policy": "last input row wins"})
    return sorted_rows





@trace_function("candles.closed_selection")
def _closed_candles(values, now=None):

    now = now or get_now()

    current_minute = now.replace(second=0, microsecond=0)

    rows = []
    excluded_current_or_future = 0
    for item in _sort_values_chronologically(values):
        dt = _parse_candle_datetime(item.get("datetime"))
        if dt is not None and dt < current_minute:
            rows.append(item)
        else:
            excluded_current_or_future += 1
    _guardian_formula_trace("candles.closed_selection", "closed_candle_only_filter",
        inputs={"input_rows": len(values or []), "current_minute_floor": current_minute},
        parameters={"rule": "candle_datetime < current_minute_floor"},
        intermediates={"excluded_current_or_future_or_invalid": excluded_current_or_future},
        outputs={"closed_candle_count": len(rows),
                 "latest_closed_datetime": (rows[-1].get("datetime") if rows else None)},
        decision={"closed_only_rule_applied": True})
    return rows





# ============================================================

# INDICATOR CALCULATIONS

# ============================================================



@trace_function("indicator.rsi.wilder_series")
def _wilder_rsi_series(prices, period=14):

    deltas = prices.diff()

    gains = deltas.clip(lower=0.0)

    losses = -deltas.clip(upper=0.0)



    avg_gain = gains.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()

    avg_loss = losses.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()



    rs = avg_gain / avg_loss.replace(0, np.nan)

    rsi = 100.0 - (100.0 / (1.0 + rs))



    rsi_before_edge_cases = rsi.copy()
    no_loss_gain = avg_loss.eq(0) & avg_gain.gt(0)
    no_loss_no_gain = avg_loss.eq(0) & avg_gain.eq(0)
    rsi = rsi.where(~no_loss_gain, 100.0)
    rsi = rsi.where(~no_loss_no_gain, 50.0)
    _guardian_formula_trace("indicator.rsi.wilder_series", "wilder_rsi_formula",
        inputs={"close": prices}, parameters={"period": period, "alpha": 1 / period, "adjust": False},
        intermediates={"deltas": deltas, "gains": gains, "losses": losses, "avg_gain": avg_gain,
                       "avg_loss": avg_loss, "relative_strength": rs,
                       "rsi_before_edge_cases": rsi_before_edge_cases,
                       "zero_loss_positive_gain_mask": no_loss_gain,
                       "zero_loss_zero_gain_mask": no_loss_no_gain},
        outputs={"rsi": rsi},
        data_quality={"edge_case_overrides_applied": int(no_loss_gain.sum() + no_loss_no_gain.sum())})
    return rsi





@trace_function("indicator.adx.wilder_components")
def _wilder_adx_components(df, period=14):

    high = df["high"].to_numpy(dtype=float)

    low = df["low"].to_numpy(dtype=float)

    close = df["close"].to_numpy(dtype=float)



    if len(df) < 2 * period + 2:
        _guardian_formula_trace("indicator.adx.wilder_components", "minimum_history_gate",
            inputs={"row_count": len(df)}, parameters={"minimum_rows": 2 * period + 2, "period": period},
            decision={"accepted": False, "reason": "insufficient_adx_history"})
        return (np.nan, np.nan, np.nan)



    prev_close = close[:-1]

    tr = np.maximum(

        high[1:] - low[1:],

        np.maximum(np.abs(high[1:] - prev_close), np.abs(low[1:] - prev_close)),

    )



    up = high[1:] - high[:-1]

    down = low[:-1] - low[1:]



    plus_dm = np.where((up > down) & (up > 0), up, 0.0)

    minus_dm = np.where((down > up) & (down > 0), down, 0.0)
    _guardian_formula_trace("indicator.adx.wilder_components", "true_range_and_directional_movement",
        inputs={"high": high, "low": low, "close": close}, parameters={"period": period},
        intermediates={"previous_close": prev_close, "true_range": tr, "up_move": up,
                       "down_move": down, "plus_directional_movement": plus_dm,
                       "minus_directional_movement": minus_dm})
    atr_sm = float(np.sum(tr[:period]))

    plus_sm = float(np.sum(plus_dm[:period]))

    minus_sm = float(np.sum(minus_dm[:period]))
    _guardian_formula_trace(
        "indicator.adx.wilder_components", "initial_wilder_smoothing_sums",
        parameters={"period": period, "initial_window": "first_period_observations"},
        intermediates={"initial_true_range_sum": atr_sm,
                       "initial_plus_dm_sum": plus_sm,
                       "initial_minus_dm_sum": minus_sm},
        decision={"initial_atr_positive": atr_sm > 0},
    )

    dx_values, plus_di_values, minus_di_values = [], [], []
    atr_sm_values, plus_sm_values, minus_sm_values = [], [], []
    zero_atr_skips = 0
    zero_directional_total = 0
    smoothing_iterations = 0
    for i in range(period, len(tr)):
        smoothing_iterations += 1

        atr_sm = atr_sm - atr_sm / period + tr[i]

        plus_sm = plus_sm - plus_sm / period + plus_dm[i]

        minus_sm = minus_sm - minus_sm / period + minus_dm[i]
        atr_sm_values.append(atr_sm)
        plus_sm_values.append(plus_sm)
        minus_sm_values.append(minus_sm)
        if atr_sm <= 0:
            zero_atr_skips += 1
            continue



        plus_di = 100.0 * plus_sm / atr_sm

        minus_di = 100.0 * minus_sm / atr_sm

        total = plus_di + minus_di

        if total <= 0:
            zero_directional_total += 1
        dx = 100.0 * abs(plus_di - minus_di) / total if total > 0 else 0.0



        dx_values.append(dx)

        plus_di_values.append(plus_di)

        minus_di_values.append(minus_di)



    if len(dx_values) < period:
        _guardian_formula_trace("indicator.adx.wilder_components", "adx_insufficient_dx",
            parameters={"period": period},
            intermediates={"dx_values": np.asarray(dx_values),
                           "plus_di_values": np.asarray(plus_di_values),
                           "minus_di_values": np.asarray(minus_di_values)},
            decision={"required_dx_values": period, "available_dx_values": len(dx_values),
                      "accepted": False},
            outputs={"adx": None, "plus_di": None, "minus_di": None})
        return (np.nan, np.nan, np.nan)
    adx = float(np.mean(dx_values[:period]))
    adx_initial_mean = adx
    adx_smoothing_updates = 0

    for value in dx_values[period:]:
        adx = ((period - 1) * adx + value) / period
        adx_smoothing_updates += 1



    result = (adx, float(plus_di_values[-1]), float(minus_di_values[-1]))
    _guardian_formula_trace("indicator.adx.wilder_components", "wilder_adx_smoothing",
        parameters={"period": period},
        intermediates={"dx_values": np.asarray(dx_values),
                       "plus_di_values": np.asarray(plus_di_values),
                       "minus_di_values": np.asarray(minus_di_values),
                       "smoothed_true_range": np.asarray(atr_sm_values),
                       "smoothed_plus_dm": np.asarray(plus_sm_values),
                       "smoothed_minus_dm": np.asarray(minus_sm_values),
                       "initial_adx_mean": adx_initial_mean,
                       "adx_smoothing_updates": adx_smoothing_updates},
        outputs={"adx": result[0], "plus_di": result[1], "minus_di": result[2]},
        data_quality={"smoothing_iterations": smoothing_iterations,
                      "zero_atr_skips": zero_atr_skips,
                      "zero_directional_total_count": zero_directional_total,
                      "valid_dx_count": len(dx_values),
                      "valid_di_count": len(plus_di_values)})
    return result





@trace_function("indicator.atr.series")
def _atr_series(df, period=14):

    prev_close = df["close"].shift(1)
    invalid_ohlc_rows = int(df[["high", "low", "close"]].isna().any(axis=1).sum())

    tr = pd.concat(

        [

            df["high"] - df["low"],

            (df["high"] - prev_close).abs(),

            (df["low"] - prev_close).abs(),

        ],

        axis=1,

    ).max(axis=1)
    atr = tr.rolling(period).mean()
    _guardian_formula_trace("indicator.atr.series", "true_range_and_simple_atr",
        inputs={"high": df["high"], "low": df["low"], "close": df["close"]},
        parameters={"period": period, "rolling_window": period},
        intermediates={"previous_close": prev_close, "true_range": tr,
                       "rolling_atr_window": tr.rolling(period).mean()},
        outputs={"atr": atr},
        data_quality={"row_count": len(df), "invalid_ohlc_rows": invalid_ohlc_rows,
                      "true_range_valid_count": int(tr.notna().sum()),
                      "atr_warmup_or_invalid_count": int(atr.isna().sum())})
    return tr, atr





# ------------------------------------------------------------

# TREND

# ------------------------------------------------------------



@trace_function("indicator.trend")
def indicator_trend(df):

    close = df["close"]

    sma20 = close.rolling(20).mean()

    sma50 = close.rolling(50).mean()



    if any(pd.isna(x) for x in [sma20.iloc[-2], sma20.iloc[-1], sma50.iloc[-2], sma50.iloc[-1]]):
        _guardian_formula_trace("indicator.trend", "sma_history_availability_gate",
            inputs={"candle_count": len(df)}, parameters={"sma_fast": 20, "sma_slow": 50},
            decision={"signal": "HOLD", "accepted": False, "reason": "sma_values_unavailable"})
        return _opinion("HOLD", 0.0, "Not enough SMA20/SMA50 data"), {}



    price = float(close.iloc[-1])

    s20, s50 = float(sma20.iloc[-1]), float(sma50.iloc[-1])

    p20, p50 = float(sma20.iloc[-2]), float(sma50.iloc[-2])
    bullish = price > s20 and s20 > s50 and s20 >= p20 and s50 >= p50
    bearish = price < s20 and s20 < s50 and s20 <= p20 and s50 <= p50
    _guardian_formula_trace("indicator.trend", "sma20_sma50_alignment",
        inputs={"close": close},
        parameters={"sma_fast": 20, "sma_slow": 50, "rolling_min_periods": "pandas default"},
        intermediates={"sma20_series": sma20, "sma50_series": sma50,
                       "latest_close": price, "sma20_current": s20, "sma50_current": s50,
                       "sma20_previous": p20, "sma50_previous": p50,
                       "price_above_sma20": price > s20, "sma20_above_sma50": s20 > s50,
                       "sma20_non_decreasing": s20 >= p20, "sma50_non_decreasing": s50 >= p50},
        decision={"bullish_alignment": bullish, "bearish_alignment": bearish},
        data_quality={"row_count": len(df),
                      "sma20_missing_count": int(sma20.isna().sum()),
                      "sma50_missing_count": int(sma50.isna().sum())})



    if bullish:

        strength = min(1.0, 0.65 + abs(price - s20) / max(abs(s20), 1e-12) * 20)
        _guardian_formula_trace("indicator.trend", "bullish_sma_alignment_decision",
            inputs={"price": price, "sma20": s20, "sma50": s50},
            intermediates={"distance_from_sma20": abs(price - s20),
                           "strength": strength},
            decision={"signal": "BUY", "accepted": True})
        return (

            _opinion("BUY", strength, "Price above rising SMA20; SMA20 above SMA50"),

            {"trend_state": 1.0, "trend_strength": strength},

        )



    if bearish:

        strength = min(1.0, 0.65 + abs(price - s20) / max(abs(s20), 1e-12) * 20)
        _guardian_formula_trace("indicator.trend", "bearish_sma_alignment_decision",
            inputs={"price": price, "sma20": s20, "sma50": s50},
            intermediates={"distance_from_sma20": abs(price - s20),
                           "strength": strength},
            decision={"signal": "SELL", "accepted": True})
        return (

            _opinion("SELL", strength, "Price below falling SMA20; SMA20 below SMA50"),

            {"trend_state": -1.0, "trend_strength": strength},

        )



    _guardian_formula_trace("indicator.trend", "unaligned_sma_decision",
        inputs={"price": price, "sma20": s20, "sma50": s50},
        decision={"signal": "HOLD", "accepted": False, "reason": "alignment_conditions_not_met"})
    return (

        _opinion("HOLD", 0.0, "SMA20/SMA50 and price are not fully aligned"),

        {"trend_state": 0.0, "trend_strength": 0.0},

    )





# ------------------------------------------------------------

# RSI

# ------------------------------------------------------------



@trace_function("indicator.rsi")
def indicator_rsi(df):

    series = _wilder_rsi_series(df["close"], 14)

    rsi = _safe_float(series.iloc[-1])

    prev = _safe_float(series.iloc[-2])



    if not np.isfinite(rsi):
        _guardian_formula_trace("indicator.rsi", "rsi_availability_gate",
            inputs={"rsi": rsi, "previous_rsi": prev},
            decision={"signal": "HOLD", "reason": "RSI unavailable"})
        return _opinion("HOLD", 0.0, "RSI unavailable"), np.nan
    if rsi <= 30 and np.isfinite(prev) and rsi >= prev:
        strength = min(1.0, 0.70 + (30 - rsi) / 60)
        _guardian_formula_trace("indicator.rsi", "oversold_recovery_rule",
            inputs={"rsi": rsi, "previous_rsi": prev}, parameters={"oversold_threshold": 30},
            intermediates={"strength_formula": "min(1, 0.70 + (30-rsi)/60)", "strength": strength},
            decision={"signal": "BUY", "accepted": True})
        return (_opinion("BUY", strength, f"RSI oversold and recovering ({rsi:.1f})"), rsi)
    if rsi >= 70 and np.isfinite(prev) and rsi <= prev:
        strength = min(1.0, 0.70 + (rsi - 70) / 60)
        _guardian_formula_trace("indicator.rsi", "overbought_falling_rule",
            inputs={"rsi": rsi, "previous_rsi": prev}, parameters={"overbought_threshold": 70},
            intermediates={"strength_formula": "min(1, 0.70 + (rsi-70)/60)", "strength": strength},
            decision={"signal": "SELL", "accepted": True})
        return (_opinion("SELL", strength, f"RSI overbought and falling ({rsi:.1f})"), rsi)



    if 50 < rsi < 70 and rsi > prev:
        _guardian_formula_trace("indicator.rsi", "bullish_momentum_rule",
            inputs={"rsi": rsi, "previous_rsi": prev},
            decision={"signal": "BUY", "accepted": True, "rule": "50 < rsi < 70 and rsi > previous"})
        return _opinion("BUY", 0.60, f"RSI bullish momentum ({rsi:.1f})"), rsi



    if 30 < rsi < 50 and rsi < prev:
        _guardian_formula_trace("indicator.rsi", "bearish_momentum_rule",
            inputs={"rsi": rsi, "previous_rsi": prev},
            decision={"signal": "SELL", "accepted": True, "rule": "30 < rsi < 50 and rsi < previous"})
        return _opinion("SELL", 0.60, f"RSI bearish momentum ({rsi:.1f})"), rsi



    _guardian_formula_trace("indicator.rsi", "no_rsi_rule_matched",
        inputs={"rsi": rsi, "previous_rsi": prev},
        decision={"signal": "HOLD", "accepted": False, "reason": "no_directional_rule_matched"})
    return _opinion("HOLD", 0.0, f"RSI not decisive ({rsi:.1f})"), rsi





# ------------------------------------------------------------

# BOLLINGER BANDS

# ------------------------------------------------------------



@trace_function("indicator.bollinger")
def indicator_bollinger(df):

    close = df["close"]

    mid = close.rolling(20).mean()

    std = close.rolling(20).std(ddof=0)



    if pd.isna(mid.iloc[-1]) or pd.isna(std.iloc[-1]):
        _guardian_formula_trace("indicator.bollinger", "rolling_window_availability_gate",
            inputs={"row_count": len(df)}, parameters={"period": 20},
            decision={"accepted": False, "reason": "rolling_mean_or_std_unavailable"})
        return _opinion("HOLD", 0.0, "Bollinger data unavailable"), np.nan, np.nan, np.nan



    m, s = float(mid.iloc[-1]), float(std.iloc[-1])

    price = float(close.iloc[-1])

    upper, lower = m + 2 * s, m - 2 * s
    width = max(upper - lower, 1e-12)
    position = (price - lower) / width
    prev_price = float(close.iloc[-2])
    _guardian_formula_trace("indicator.bollinger", "bollinger_band_formula",
        inputs={"close": close},
        parameters={"period": 20, "standard_deviation_multiplier": 2, "ddof": 0},
        intermediates={"middle_band": mid, "rolling_std": std, "middle_latest": m,
                       "std_latest": s, "band_width": width,
                       "upper_band_formula": "middle + 2 * std",
                       "lower_band_formula": "middle - 2 * std",
                       "position_formula": "(price - lower) / max(upper - lower, 1e-12)",
                       "previous_close": prev_price,
                       "price_change": price - prev_price},
        outputs={"upper": upper, "lower": lower, "position": position, "latest_price": price},
        data_quality={"middle_missing_count": int(mid.isna().sum()),
                      "std_missing_count": int(std.isna().sum())})



    if price <= lower and price >= prev_price:
        _guardian_formula_trace("indicator.bollinger", "lower_band_recovery_decision",
            inputs={"price": price, "lower_band": lower, "previous_price": prev_price},
            decision={"signal": "BUY", "accepted": True})
        return _opinion("BUY", 0.82, "Lower Bollinger touch with bullish reaction"), upper, lower, position



    if price >= upper and price <= prev_price:
        _guardian_formula_trace("indicator.bollinger", "upper_band_rejection_decision",
            inputs={"price": price, "upper_band": upper, "previous_price": prev_price},
            decision={"signal": "SELL", "accepted": True})
        return _opinion("SELL", 0.82, "Upper Bollinger touch with bearish reaction"), upper, lower, position



    if position > 0.80 and price > prev_price and price > m:
        _guardian_formula_trace("indicator.bollinger", "upper_half_momentum_decision",
            inputs={"position": position, "price": price, "previous_price": prev_price,
                    "middle_band": m},
            decision={"signal": "BUY", "accepted": True})
        return _opinion("BUY", 0.55, "Upper-half Bollinger momentum"), upper, lower, position



    if position < 0.20 and price < prev_price and price < m:
        _guardian_formula_trace("indicator.bollinger", "lower_half_momentum_decision",
            inputs={"position": position, "price": price, "previous_price": prev_price,
                    "middle_band": m},
            decision={"signal": "SELL", "accepted": True})
        return _opinion("SELL", 0.55, "Lower-half Bollinger momentum"), upper, lower, position



    _guardian_formula_trace("indicator.bollinger", "no_bollinger_rule_matched",
        inputs={"position": position, "price": price, "previous_price": prev_price,
                "middle_band": m, "upper_band": upper, "lower_band": lower},
        decision={"signal": "HOLD", "accepted": False})
    return _opinion("HOLD", 0.0, "Bollinger position not decisive"), upper, lower, position





# ------------------------------------------------------------

# VOLUME

# ------------------------------------------------------------



@trace_function("indicator.volume")
def indicator_volume(df):

    raw_volume = pd.to_numeric(df["volume"], errors="coerce")
    invalid_volume_count = int(raw_volume.isna().sum())
    negative_volume_count = int((raw_volume < 0).sum())
    volume = raw_volume.fillna(0.0)
    _guardian_formula_trace(
        "indicator.volume", "volume_input_sanitization",
        inputs={"row_count": len(raw_volume)},
        intermediates={"invalid_volume_count": invalid_volume_count,
                       "negative_volume_count": negative_volume_count},
        outputs={"usable_nonzero_volume_count": int((volume > 0).sum())},
        data_quality={"invalid_values_replaced_with_zero": invalid_volume_count,
                      "negative_values_retained_as_supplied": negative_volume_count},
    )

    if len(volume) < 20:
        _guardian_formula_trace("indicator.volume", "minimum_volume_history_gate",
            inputs={"volume_rows": len(volume)}, parameters={"minimum_rows": 20},
            decision={"accepted": False, "reason": "not_enough_volume_data"})
        return _opinion("HOLD", 0.0, "Not enough volume data"), 1.0



    avg = float(volume.rolling(20).mean().iloc[-1])

    current = float(volume.iloc[-1])



    if avg <= 0:
        _guardian_formula_trace("indicator.volume", "positive_average_volume_gate",
            inputs={"rolling_average_volume": avg, "current_volume": current},
            decision={"accepted": False, "reason": "zero_or_negative_average_volume"})
        return _opinion("HOLD", 0.0, "No usable volume"), 1.0



    ratio = current / avg
    _guardian_formula_trace("indicator.volume", "volume_expansion_ratio",
        inputs={"volume": volume}, parameters={"average_period": 20, "expansion_threshold": 1.5},
        intermediates={"rolling_average": avg, "current_volume": current},
        outputs={"volume_ratio": ratio},
        decision={"expansion_threshold_passed": ratio >= 1.5})
    if ratio < 1.5:
        _guardian_formula_trace("indicator.volume", "no_volume_expansion_decision",
            inputs={"volume_ratio": ratio}, parameters={"minimum_expansion_ratio": 1.5},
            decision={"signal": "HOLD", "accepted": False})
        return _opinion("HOLD", 0.0, f"No significant volume expansion ({ratio:.2f}x)"), ratio



    o, c = float(df["open"].iloc[-1]), float(df["close"].iloc[-1])

    strength = min(1.0, 0.65 + min(ratio - 1.5, 2) / 5)



    if c > o:
        _guardian_formula_trace("indicator.volume", "bullish_volume_expansion_decision",
            inputs={"open": o, "close": c, "volume_ratio": ratio},
            intermediates={"strength": strength},
            decision={"signal": "BUY", "accepted": True})
        return _opinion("BUY", strength, f"Volume expansion with bullish candle ({ratio:.2f}x)"), ratio



    if c < o:
        _guardian_formula_trace("indicator.volume", "bearish_volume_expansion_decision",
            inputs={"open": o, "close": c, "volume_ratio": ratio},
            intermediates={"strength": strength},
            decision={"signal": "SELL", "accepted": True})
        return _opinion("SELL", strength, f"Volume expansion with bearish candle ({ratio:.2f}x)"), ratio



    _guardian_formula_trace("indicator.volume", "neutral_candle_volume_decision",
        inputs={"open": o, "close": c, "volume_ratio": ratio},
        decision={"signal": "HOLD", "accepted": False})
    return _opinion("HOLD", 0.0, "Volume expansion without directional candle"), ratio





# ------------------------------------------------------------

# ADX

# ------------------------------------------------------------



@trace_function("indicator.adx")
def indicator_adx(df):

    adx, plus_di, minus_di = _wilder_adx_components(df, 14)



    if not all(np.isfinite(x) for x in [adx, plus_di, minus_di]):
        _guardian_formula_trace("indicator.adx", "adx_availability_gate",
            inputs={"adx": adx, "plus_di": plus_di, "minus_di": minus_di},
            decision={"signal": "HOLD", "accepted": False, "reason": "non_finite_adx_components"})
        return _opinion("HOLD", 0.0, "ADX unavailable"), np.nan, np.nan, np.nan



    if adx < 20:
        _guardian_formula_trace("indicator.adx", "weak_trend_gate",
            inputs={"adx": adx, "plus_di": plus_di, "minus_di": minus_di},
            parameters={"minimum_trend_strength": 20},
            decision={"signal": "HOLD", "accepted": False, "reason": "adx_below_minimum"})
        return _opinion("HOLD", 0.0, f"Weak trend (ADX {adx:.1f})"), adx, plus_di, minus_di



    gap = abs(plus_di - minus_di) / max(plus_di + minus_di, 1e-12)
    _guardian_formula_trace("indicator.adx", "adx_directional_strength_gate",
        inputs={"adx": adx, "plus_di": plus_di, "minus_di": minus_di},
        parameters={"minimum_trend_strength": 20, "directional_signal_threshold": 25},
        intermediates={"directional_gap": gap},
        decision={"weak_trend": adx < 20,
                  "bullish_condition": adx >= 25 and plus_di > minus_di,
                  "bearish_condition": adx >= 25 and minus_di > plus_di})
    if adx >= 25 and plus_di > minus_di:
        strength = min(1.0, 0.60 + gap)
        _guardian_formula_trace("indicator.adx", "positive_directional_index_decision",
            inputs={"adx": adx, "plus_di": plus_di, "minus_di": minus_di},
            intermediates={"directional_gap": gap, "strength": strength},
            decision={"signal": "BUY", "accepted": True})
        return _opinion("BUY", strength, f"+DI above -DI; ADX {adx:.1f}"), adx, plus_di, minus_di



    if adx >= 25 and minus_di > plus_di:
        strength = min(1.0, 0.60 + gap)
        _guardian_formula_trace("indicator.adx", "negative_directional_index_decision",
            inputs={"adx": adx, "plus_di": plus_di, "minus_di": minus_di},
            intermediates={"directional_gap": gap, "strength": strength},
            decision={"signal": "SELL", "accepted": True})
        return _opinion("SELL", strength, f"-DI above +DI; ADX {adx:.1f}"), adx, plus_di, minus_di



    _guardian_formula_trace("indicator.adx", "directional_index_not_decisive",
        inputs={"adx": adx, "plus_di": plus_di, "minus_di": minus_di, "directional_gap": gap},
        decision={"signal": "HOLD", "accepted": False})
    return _opinion("HOLD", 0.0, f"ADX direction not decisive ({adx:.1f})"), adx, plus_di, minus_di





# ------------------------------------------------------------

# EMA

# ------------------------------------------------------------



@trace_function("indicator.ema")
def indicator_ema(df):

    close = df["close"]

    ema5 = close.ewm(span=5, adjust=False).mean()

    ema13 = close.ewm(span=13, adjust=False).mean()



    diff = float(ema5.iloc[-1] - ema13.iloc[-1])
    prev = float(ema5.iloc[-2] - ema13.iloc[-2])
    _guardian_formula_trace("indicator.ema", "ema_cross_formula",
        inputs={"close": close}, parameters={"fast_span": 5, "slow_span": 13, "adjust": False},
        intermediates={"ema5": ema5, "ema13": ema13},
        outputs={"current_spread": diff, "previous_spread": prev,
                 "bullish_cross": diff > 0 and prev <= 0,
                 "bearish_cross": diff < 0 and prev >= 0})



    if diff > 0:
        strength = 1.0 if prev <= 0 else 0.65
        _guardian_formula_trace("indicator.ema", "bullish_spread_decision",
            inputs={"current_spread": diff, "previous_spread": prev},
            intermediates={"strength": strength},
            decision={"signal": "BUY", "fresh_cross": prev <= 0})

        reason = "EMA5 above EMA13" + (" with fresh bullish crossover" if prev <= 0 else "")

        return _opinion("BUY", strength, reason)



    if diff < 0:
        strength = 1.0 if prev >= 0 else 0.65
        _guardian_formula_trace("indicator.ema", "bearish_spread_decision",
            inputs={"current_spread": diff, "previous_spread": prev},
            intermediates={"strength": strength},
            decision={"signal": "SELL", "fresh_cross": prev >= 0})

        reason = "EMA5 below EMA13" + (" with fresh bearish crossover" if prev >= 0 else "")

        return _opinion("SELL", strength, reason)



    _guardian_formula_trace("indicator.ema", "neutral_spread_decision",
        inputs={"current_spread": diff, "previous_spread": prev},
        decision={"signal": "HOLD", "reason": "ema_spreads_equal"})
    return _opinion("HOLD", 0.0, "EMA5 and EMA13 are equal")





# ------------------------------------------------------------

# MACD

# ------------------------------------------------------------



@trace_function("indicator.macd")
def indicator_macd(df):

    close = df["close"]

    ema12 = close.ewm(span=12, adjust=False).mean()

    ema26 = close.ewm(span=26, adjust=False).mean()

    macd = ema12 - ema26

    signal = macd.ewm(span=9, adjust=False).mean()

    hist = macd - signal



    current, previous = float(hist.iloc[-1]), float(hist.iloc[-2])
    _guardian_formula_trace("indicator.macd", "macd_histogram_formula",
        inputs={"close": close},
        parameters={"fast_span": 12, "slow_span": 26, "signal_span": 9, "adjust": False},
        intermediates={"ema12": ema12, "ema26": ema26, "macd_line": macd,
                       "signal_line": signal, "histogram": hist},
        outputs={"current_histogram": current, "previous_histogram": previous,
                 "bullish_cross": current > 0 and previous <= 0,
                 "bearish_cross": current < 0 and previous >= 0})
    if current > 0:
        strength = 1.0 if previous <= 0 else (0.72 if current > previous else 0.62)
        _guardian_formula_trace("indicator.macd", "bullish_histogram_decision",
            inputs={"current_histogram": current, "previous_histogram": previous},
            intermediates={"strength": strength},
            decision={"signal": "BUY", "fresh_cross": previous <= 0})

        reason = "MACD histogram bullish" + (" with bullish cross" if previous <= 0 else "")

        return _opinion("BUY", strength, reason)



    if current < 0:
        strength = 1.0 if previous >= 0 else (0.72 if current < previous else 0.62)
        _guardian_formula_trace("indicator.macd", "bearish_histogram_decision",
            inputs={"current_histogram": current, "previous_histogram": previous},
            intermediates={"strength": strength},
            decision={"signal": "SELL", "fresh_cross": previous >= 0})

        reason = "MACD histogram bearish" + (" with bearish cross" if previous >= 0 else "")

        return _opinion("SELL", strength, reason)



    _guardian_formula_trace("indicator.macd", "neutral_histogram_decision",
        inputs={"current_histogram": current, "previous_histogram": previous},
        decision={"signal": "HOLD", "reason": "histogram_equal_zero"})
    return _opinion("HOLD", 0.0, "MACD histogram neutral")





# ------------------------------------------------------------

# VWAP

# ------------------------------------------------------------



@trace_function("indicator.vwap")
def indicator_vwap(df):

    raw_volume = pd.to_numeric(df["volume"], errors="coerce")
    invalid_volume_count = int(raw_volume.isna().sum())
    negative_volume_count = int((raw_volume < 0).sum())
    volume = raw_volume.fillna(0.0)
    total = float(volume.sum())
    _guardian_formula_trace(
        "indicator.vwap", "volume_input_sanitization",
        inputs={"row_count": len(raw_volume)},
        intermediates={"invalid_volume_count": invalid_volume_count,
                       "negative_volume_count": negative_volume_count},
        outputs={"total_volume": total, "usable_nonzero_volume_count": int((volume > 0).sum())},
        data_quality={"invalid_values_replaced_with_zero": invalid_volume_count,
                      "negative_values_retained_as_supplied": negative_volume_count},
    )



    if total <= 0:
        _guardian_formula_trace("indicator.vwap", "positive_total_volume_gate",
            inputs={"total_volume": total}, decision={"accepted": False, "reason": "no_usable_volume"})
        return _opinion("HOLD", 0.0, "No usable volume for VWAP"), np.nan, np.nan



    typical = (df["high"] + df["low"] + df["close"]) / 3.0

    vwap = float((typical * volume).sum() / total)

    price = float(df["close"].iloc[-1])

    distance = (price - vwap) / max(abs(vwap), 1e-12)
    _guardian_formula_trace("indicator.vwap", "volume_weighted_average_price",
        inputs={"high": df["high"], "low": df["low"], "close": df["close"], "volume": volume},
        parameters={"typical_price_formula": "(high + low + close) / 3"},
        intermediates={"typical_price": typical, "volume_sum": total,
                       "weighted_price_sum": float((typical * volume).sum())},
        outputs={"vwap": vwap, "latest_price": price, "relative_distance": distance})
    if price > vwap:
        strength = min(1.0, 0.60 + abs(distance) * 20)
        _guardian_formula_trace("indicator.vwap", "price_above_vwap_decision",
            inputs={"price": price, "vwap": vwap, "relative_distance": distance},
            intermediates={"strength": strength}, decision={"signal": "BUY", "accepted": True})
        return _opinion("BUY", strength, "Price above VWAP"), vwap, distance



    if price < vwap:
        strength = min(1.0, 0.60 + abs(distance) * 20)
        _guardian_formula_trace("indicator.vwap", "price_below_vwap_decision",
            inputs={"price": price, "vwap": vwap, "relative_distance": distance},
            intermediates={"strength": strength}, decision={"signal": "SELL", "accepted": True})
        return _opinion("SELL", strength, "Price below VWAP"), vwap, distance



    _guardian_formula_trace("indicator.vwap", "price_at_vwap_decision",
        inputs={"price": price, "vwap": vwap, "relative_distance": distance},
        decision={"signal": "HOLD", "accepted": False})
    return _opinion("HOLD", 0.0, "Price at VWAP"), vwap, distance





# ------------------------------------------------------------

# CANDLE PATTERN

# ------------------------------------------------------------



@trace_function("indicator.candle")
def indicator_candle(df):

    if len(df) < 3:
        _guardian_formula_trace("indicator.candle", "minimum_pattern_history_gate",
            inputs={"candle_count": len(df)}, parameters={"minimum_candles": 3},
            decision={"accepted": False, "reason": "not_enough_candles"})
        return _opinion("HOLD", 0.0, "Not enough candles"), 0.0



    rows = df.iloc[-3:]

    o1, h1, l1, c1 = [float(rows.iloc[0][x]) for x in ("open", "high", "low", "close")]

    o2, h2, l2, c2 = [float(rows.iloc[1][x]) for x in ("open", "high", "low", "close")]

    o3, h3, l3, c3 = [float(rows.iloc[2][x]) for x in ("open", "high", "low", "close")]



    body3 = abs(c3 - o3)

    range3 = max(h3 - l3, 1e-12)

    body2 = abs(c2 - o2)



    upper3 = max(0.0, h3 - max(o3, c3))

    lower3 = max(0.0, min(o3, c3) - l3)



    doji = body3 / range3 < 0.10

    bullish_pin = not doji and lower3 >= 2 * max(body3, 1e-12) and upper3 <= body3

    bearish_pin = not doji and upper3 >= 2 * max(body3, 1e-12) and lower3 <= body3



    bullish_engulfing = c2 < o2 and c3 > o3 and o3 <= c2 and c3 >= o2

    bearish_engulfing = c2 > o2 and c3 < o3 and o3 >= c2 and c3 <= o2



    first_body = abs(c1 - o1)

    morning_star = (

        c1 < o1 and first_body > 0 and body2 < first_body * 0.30

        and c3 > o3 and c3 > (o1 + c1) / 2

    )

    evening_star = (

        c1 > o1 and first_body > 0 and body2 < first_body * 0.30

        and c3 < o3 and c3 < (o1 + c1) / 2

    )



    bullish = bullish_pin or bullish_engulfing or morning_star
    bearish = bearish_pin or bearish_engulfing or evening_star
    _guardian_formula_trace("indicator.candle", "three_candle_pattern_rules",
        inputs={"last_three_candles": rows},
        intermediates={"body_latest": body3, "range_latest": range3,
                       "upper_wick": upper3, "lower_wick": lower3,
                       "body_previous": body2, "first_body": first_body,
                       "doji": doji, "bullish_pin": bullish_pin, "bearish_pin": bearish_pin,
                       "bullish_engulfing": bullish_engulfing,
                       "bearish_engulfing": bearish_engulfing,
                       "morning_star": morning_star, "evening_star": evening_star},
        decision={"bullish_pattern": bullish, "bearish_pattern": bearish})

    strength = min(1.0, 0.65 + body3 / range3 * 0.35)



    if bullish and not bearish:
        names = [n for n, f in (("bullish pin", bullish_pin), ("bullish engulfing", bullish_engulfing), ("morning star", morning_star)) if f]
        _guardian_formula_trace("indicator.candle", "bullish_pattern_decision",
            inputs={"bullish_patterns": names, "bearish_pattern": bearish},
            intermediates={"body_to_range_strength": body3 / range3, "strength": strength},
            decision={"signal": "BUY", "accepted": True})
        return _opinion("BUY", strength, ", ".join(names)), strength



    if bearish and not bullish:
        names = [n for n, f in (("bearish pin", bearish_pin), ("bearish engulfing", bearish_engulfing), ("evening star", evening_star)) if f]
        _guardian_formula_trace("indicator.candle", "bearish_pattern_decision",
            inputs={"bearish_patterns": names, "bullish_pattern": bullish},
            intermediates={"body_to_range_strength": body3 / range3, "strength": strength},
            decision={"signal": "SELL", "accepted": True})
        return _opinion("SELL", strength, ", ".join(names)), strength



    _guardian_formula_trace("indicator.candle", "no_decisive_pattern",
        decision={"signal": "HOLD", "accepted": False,
                  "bullish_pattern": bullish, "bearish_pattern": bearish})
    return _opinion("HOLD", 0.0, "No decisive candle pattern"), 0.0





# ------------------------------------------------------------

# ATR CONTEXT

# ------------------------------------------------------------



@trace_function("indicator.atr_context")
def indicator_atr_context(df):

    tr, atr = _atr_series(df, 14)

    atr_now = _safe_float(atr.iloc[-1])

    tr_now = _safe_float(tr.iloc[-1])



    if not np.isfinite(atr_now) or atr_now <= 0 or not np.isfinite(tr_now):
        _guardian_formula_trace("indicator.atr_context", "valid_atr_gate",
            inputs={"atr": atr_now, "true_range": tr_now},
            decision={"accepted": False, "reason": "atr_or_true_range_unavailable"})
        return {"state": "UNKNOWN", "atr": np.nan, "ratio": np.nan, "reason": "ATR unavailable"}



    ratio = tr_now / atr_now
    _guardian_formula_trace("indicator.atr_context", "atr_volatility_ratio",
        inputs={"latest_true_range": tr_now, "latest_atr": atr_now},
        parameters={"period": 14, "high_ratio_threshold": 2.5, "low_ratio_threshold": 0.35},
        outputs={"true_range_to_atr_ratio": ratio})
    if ratio > 2.5:

        state, reason = "HIGH", "Current true range is unusually large"

    elif ratio < 0.35:

        state, reason = "LOW", "Current true range is unusually small"

    else:

        state, reason = "NORMAL", "Current volatility is within normal range"

    _guardian_formula_trace("indicator.atr_context", "volatility_regime_decision",
        inputs={"latest_true_range": tr_now, "latest_atr": atr_now,
                "true_range_to_atr_ratio": ratio},
        parameters={"high_ratio_threshold": 2.5, "low_ratio_threshold": 0.35},
        decision={"volatility_state": state, "reason": reason,
                  "high_volatility": ratio > 2.5, "low_volatility": ratio < 0.35,
                  "normal_volatility": 0.35 <= ratio <= 2.5})

    return {"state": state, "atr": atr_now, "ratio": ratio, "reason": reason}





# ============================================================

# FEATURE NORMALIZATION

# ============================================================



@trace_function("features.normalize")
def _normalise_feature(name, value):
    x = _safe_float(value, 0.0)
    formula = "identity"
    bounds = None
    if name == "rsi_norm":
        formula, bounds = "(x - 50) / 50", [-1.0, 1.0]
        result = _clamp((x - 50.0) / 50.0, -1.0, 1.0)
    elif name == "adx_norm":
        formula, bounds = "x / 50", [0.0, 2.0]
        result = _clamp(x / 50.0, 0.0, 2.0)
    elif name in {"bb_position", "buy_vote_ratio", "sell_vote_ratio"}:
        formula, bounds = "clamp(x)", [0.0, 1.0]
        result = _clamp(x, 0.0, 1.0)
    elif name in {"ema_spread_norm", "macd_hist_norm", "vwap_distance_norm",
                  "sma20_sma50_norm", "price_sma20_norm"}:
        formula, bounds = "clamp(x)", [-1.0, 1.0]
        result = _clamp(x, -1.0, 1.0)
    elif name == "volume_ratio_norm":
        formula, bounds = "(x - 1) / 2", [0.0, 2.0]
        result = _clamp((x - 1.0) / 2.0, 0.0, 2.0)
    elif name == "atr_pct_norm":
        formula, bounds = "x / 0.5", [0.0, 3.0]
        result = _clamp(x / 0.5, 0.0, 3.0)
    elif name in {"candle_strength", "trend_strength", "directional_confidence_norm"}:
        formula, bounds = "clamp(x)", [0.0, 1.0]
        result = _clamp(x, 0.0, 1.0)
    else:
        result = x
    _guardian_formula_trace("features.normalize", "named_feature_normalization",
        inputs={"feature_name": name, "raw_value": value, "safe_numeric_value": x},
        parameters={"formula": formula, "clamp_bounds": bounds},
        intermediates={"was_clamped": result != x, "pre_clamp_value": (
            (x - 50.0) / 50.0 if name == "rsi_norm" else
            x / 50.0 if name == "adx_norm" else
            (x - 1.0) / 2.0 if name == "volume_ratio_norm" else
            x / 0.5 if name == "atr_pct_norm" else x)},
        outputs={"normalized_value": result},
        data_quality={"safe_numeric_fallback_used": not np.isfinite(_safe_float(value, np.nan))})
    return result


# ============================================================

# BUILD HISTORICAL SETUP FEATURES

# ============================================================



@trace_function("features.setup_build")
def build_setup_features(df, ind):

    close = df["close"]

    price = float(close.iloc[-1])

    sma20 = float(close.rolling(20).mean().iloc[-1])

    sma50 = float(close.rolling(50).mean().iloc[-1])

    ema5 = float(close.ewm(span=5, adjust=False).mean().iloc[-1])

    ema13 = float(close.ewm(span=13, adjust=False).mean().iloc[-1])

    ema_spread = (ema5 - ema13) / max(abs(price), 1e-12)



    ema12 = close.ewm(span=12, adjust=False).mean()

    ema26 = close.ewm(span=26, adjust=False).mean()

    macd_line = ema12 - ema26

    signal = macd_line.ewm(span=9, adjust=False).mean()

    hist_value = float((macd_line - signal).iloc[-1])



    tr, atr = _atr_series(df, 14)

    atr_value = _safe_float(atr.iloc[-1], 0.0)

    atr_pct = atr_value / max(price, 1e-12) * 100.0



    volume_ratio = 1.0

    if "volume" in df.columns and float(df["volume"].sum()) > 0:

        avg_vol = float(df["volume"].rolling(20).mean().iloc[-1])

        if avg_vol > 0:

            volume_ratio = float(df["volume"].iloc[-1]) / avg_vol



    vwap = ind.get("vwap", np.nan)

    vwap_distance = (price - vwap) / max(abs(vwap), 1e-12) if np.isfinite(vwap) else 0.0



    bb_upper, bb_lower = ind.get("upper", np.nan), ind.get("lower", np.nan)

    if np.isfinite(bb_upper) and np.isfinite(bb_lower):

        bb_position = (price - bb_lower) / max(bb_upper - bb_lower, 1e-12)

    else:

        bb_position = 0.5



    votes = ind["directional_votes"]

    total_votes = max(votes["BUY"] + votes["SELL"], 1)



    raw = {

        "rsi_norm": ind.get("rsi", 50.0),

        "adx_norm": ind.get("adx_val", 0.0),

        "bb_position": bb_position,

        "ema_spread_norm": ema_spread,

        "macd_hist_norm": hist_value / max(abs(price), 1e-12) * 100.0,

        "vwap_distance_norm": vwap_distance,

        "volume_ratio_norm": volume_ratio,

        "atr_pct_norm": atr_pct,

        "sma20_sma50_norm": (sma20 - sma50) / max(abs(price), 1e-12),

        "price_sma20_norm": (price - sma20) / max(abs(price), 1e-12),

        "candle_strength": ind.get("candle_strength", 0.0),

        "trend_strength": ind.get("trend_strength", 0.0),

        "directional_confidence_norm": ind["confidence"] / 100.0,

        "buy_vote_ratio": votes["BUY"] / total_votes,

        "sell_vote_ratio": votes["SELL"] / total_votes,

    }



    normalized = {name: _normalise_feature(name, raw.get(name, 0.0)) for name in FEATURE_NAMES}
    _guardian_formula_trace("features.setup_build", "raw_feature_construction_and_normalization",
        inputs={"latest_price": price, "indicator_keys": list(ind.keys())},
        parameters={"feature_names": FEATURE_NAMES},
        intermediates={"sma20": sma20, "sma50": sma50, "ema5": ema5, "ema13": ema13,
                       "ema_spread": ema_spread, "ema12": ema12, "ema26": ema26,
                       "macd_line": macd_line, "macd_signal": signal, "macd_histogram": hist_value,
                       "true_range": tr, "atr_series": atr, "atr_value": atr_value,
                       "atr_percent": atr_pct, "volume_ratio": volume_ratio,
                       "vwap_distance": vwap_distance, "bollinger_position": bb_position,
                       "buy_vote_count": votes["BUY"], "sell_vote_count": votes["SELL"],
                       "total_directional_votes": total_votes, "raw_features": raw},
        outputs={"normalized_features": normalized},
        data_quality={"feature_count": len(normalized), "all_feature_names_present":
                      all(name in normalized for name in FEATURE_NAMES)})
    return normalized





# ============================================================

# FEATURE DISTANCE

# ============================================================



def _feature_distance(a, b, _evidence=None):

    if not isinstance(a, dict) or not isinstance(b, dict):
        _guardian_formula_trace("historical.feature_distance", "invalid_feature_inputs",
            inputs={"left_type": type(a).__name__, "right_type": type(b).__name__},
            decision={"accepted": False, "reason": "features must both be dictionaries"})
        return np.inf
    total, weight_sum = 0.0, 0.0
    feature_terms = []
    for name, weight in SIMILARITY_WEIGHTS.items():

        av = _safe_float(a.get(name), np.nan)

        bv = _safe_float(b.get(name), np.nan)



        if not np.isfinite(av) or not np.isfinite(bv):
            feature_terms.append({"feature": name, "left": av, "right": bv,
                                  "weight": weight, "used": False,
                                  "reason": "non_finite_feature"})
            continue
        absolute_difference = abs(av - bv)
        weighted_contribution = weight * absolute_difference
        feature_terms.append({"feature": name, "left": av, "right": bv,
                              "weight": weight, "absolute_difference": absolute_difference,
                              "weighted_contribution": weighted_contribution, "used": True})
        total += weighted_contribution
        weight_sum += weight
    if weight_sum <= 0:
        if _evidence is not None:
            _evidence.extend(feature_terms)
        else:
            _guardian_formula_trace("historical.feature_distance", "weighted_distance_aggregation",
                intermediates={"feature_terms": feature_terms, "weighted_sum": total, "weight_sum": weight_sum},
                outputs={"distance": None}, decision={"accepted": False, "reason": "no_valid_features"})
        return np.inf
    distance = total / weight_sum
    if _evidence is not None:
        _evidence.extend(feature_terms)
    else:
        _guardian_formula_trace("historical.feature_distance", "weighted_distance_aggregation",
            inputs={"left_feature_count": len(a), "right_feature_count": len(b)},
            parameters={"similarity_weights": SIMILARITY_WEIGHTS},
            intermediates={"feature_terms": feature_terms, "weighted_sum": total, "weight_sum": weight_sum},
            outputs={"distance": distance},
            decision={"threshold": HISTORICAL_DISTANCE_THRESHOLD,
                      "within_threshold": distance <= HISTORICAL_DISTANCE_THRESHOLD})
    return distance





# ============================================================

# HISTORICAL EVIDENCE PIPELINE

# ============================================================

#

#   Stage 1/2: _fast_historical_filter   -- indexed SQL, bounded LIMIT

#   Stage 3:   _rank_by_similarity       -- weighted feature distance

#   Stage 4:   _select_top_relevant      -- keep closest HISTORICAL_TOP_N

#   Stage 5:   _recency_weighted_statistics -- age+similarity weighting

#              _classify_evidence_status -- INSUFFICIENT/WEAK/MODERATE/STRONG

#

#   find_similar_historical_setups() orchestrates all of the above and is

#   the single entry point the rest of the bot uses -- there is exactly

#   one historical-similarity engine in this codebase.

#

# ============================================================



@trace_function("historical.candidate_filter")
def _fast_historical_filter(symbol, side, timeframe, start_time):
    """Fetch a bounded pool of completed, same-market past outcomes."""
    try:
        with db_conn() as conn:
            cur = conn.cursor(cursor_factory=RealDictCursor)
            cur.execute(
                """
                SELECT id, result, setup_features, start_time
                FROM trades
                WHERE symbol=%s
                  AND timeframe=%s
                  AND side=%s
                  AND status='COMPLETED'
                  AND result IN ('WIN','LOSS')
                  AND start_time < %s
                  AND setup_features <> '{}'::jsonb
                ORDER BY start_time DESC
                LIMIT %s
                """,
                (symbol, timeframe, side, start_time, HISTORICAL_LOOKBACK),
            )
            rows = cur.fetchall()
            cur.close()
        _guardian_formula_trace(
            "historical.candidate_filter", "sql_candidate_selection",
            inputs={"symbol": symbol, "side": side, "timeframe": timeframe,
                    "start_time_exclusive": start_time},
            parameters={"lookback_limit": HISTORICAL_LOOKBACK,
                        "result_filter": ["WIN", "LOSS"], "status_filter": "COMPLETED",
                        "setup_features_required": True},
            outputs={"candidate_count": len(rows),
                     "candidate_ids_sample": [row.get("id") for row in rows[:50]],
                     "candidate_id_fingerprint": data_fingerprint([row.get("id") for row in rows])},
            decision={"strict_past_only": True,
                      "candidate_ids_not_shown_after_first_50": max(0, len(rows) - 50)},
        )
        return rows
    except Exception as exc:
        _guardian_formula_trace(
            "historical.candidate_filter", "sql_candidate_selection_error",
            inputs={"symbol": symbol, "side": side, "timeframe": timeframe},
            outputs={"error_type": type(exc).__name__},
            decision={"query_succeeded": False}, status="error",
        )
        print(f"Fast Historical Filter Error: {exc}")
        return []


@trace_function("historical.similarity_rank")
def _rank_by_similarity(features, candidates):

    """Stage 3 - Feature Similarity. Only trades within the distance

    threshold are considered a genuine match at all."""

    ranked = []
    candidate_evidence = []
    feature_detail_by_candidate = {}
    for row in candidates:

        fs = row.get("setup_features")



        if isinstance(fs, str):
            try:
                fs = json.loads(fs)
            except (TypeError, ValueError):
                candidate_evidence.append({"candidate_id": row.get("id"), "accepted": False,
                                           "distance": None, "reason": "invalid_feature_json"})
                continue
        if not isinstance(fs, dict):
            candidate_evidence.append({"candidate_id": row.get("id"), "accepted": False,
                                       "distance": None, "reason": "features_not_dictionary"})
            continue



        feature_terms = []
        distance = _feature_distance(features, fs, _evidence=feature_terms)
        accepted = bool(np.isfinite(distance) and distance <= HISTORICAL_DISTANCE_THRESHOLD)
        candidate_evidence.append({"candidate_id": row.get("id"), "result": row.get("result"),
                                   "distance": (float(distance) if np.isfinite(distance) else None),
                                   "accepted": accepted,
                                   "reason": "within_distance_threshold" if accepted else
                                             ("non_finite_distance" if not np.isfinite(distance) else "above_threshold")})
        if accepted:
            ranked.append((distance, row))
            feature_detail_by_candidate[row.get("id")] = feature_terms
    ranked.sort(key=lambda x: x[0])
    # Candidate-level decisions are chunked to keep each audit event bounded.
    for offset in range(0, len(candidate_evidence), 50):
        chunk = candidate_evidence[offset:offset + 50]
        _guardian_formula_trace("historical.similarity_rank", "candidate_distance_and_threshold_batch",
            inputs={"candidate_offset": offset, "candidate_count": len(candidates)},
            parameters={"distance_threshold": HISTORICAL_DISTANCE_THRESHOLD,
                        "chunk_size": 50},
            intermediates={"candidate_results": chunk},
            outputs={"chunk_rows": len(chunk), "accepted_in_chunk": sum(1 for x in chunk if x["accepted"])},
            data_quality={"trace_completeness": "FORMULA_STEP",
                          "candidate_decisions_included": True})
    detailed_top = [{"candidate_id": row.get("id"), "distance": float(distance),
                     "feature_contributions": feature_detail_by_candidate.get(row.get("id"), [])}
                    for distance, row in ranked[:20]]
    _guardian_formula_trace("historical.similarity_rank", "top_candidate_feature_contributions",
        inputs={"ranked_candidate_count": len(ranked)},
        outputs={"top_candidates": detailed_top},
        data_quality={"trace_completeness": "FORMULA_STEP",
                      "detailed_feature_breakdown_count": len(detailed_top)})
    return ranked





@trace_function("historical.top_selection")
def _select_top_relevant(ranked):
    """Stage 4 - Top Relevant Trades. A processing cap, not a retention
    limit: everything not selected here simply isn't used for *this*
    decision, it still exists permanently in PostgreSQL."""
    selected = ranked[:HISTORICAL_TOP_N]
    for offset in range(0, len(selected), 50):
        chunk = selected[offset:offset + 50]
        _guardian_formula_trace("historical.top_selection", "top_n_selection_batch",
            inputs={"ranked_count": len(ranked), "selected_offset": offset},
            parameters={"top_n": HISTORICAL_TOP_N, "chunk_size": 50},
            intermediates={"selected_candidates": [
                {"rank": offset + index + 1, "candidate_id": row.get("id"),
                 "distance": float(distance), "result": row.get("result")}
                for index, (distance, row) in enumerate(chunk)]},
            outputs={"selected_in_chunk": len(chunk)},
            decision={"excluded_by_processing_cap": max(0, len(ranked) - len(selected))})
    return selected





def _recency_weight(age_days):
    non_negative_age = max(0.0, age_days)
    weight = 0.5 ** (non_negative_age / HISTORICAL_RECENCY_HALF_LIFE_DAYS)
    return weight





def _similarity_weight(distance):
    denominator = max(HISTORICAL_DISTANCE_THRESHOLD, 1e-9)
    raw_weight = 1.0 - (distance / denominator)
    weight = _clamp(raw_weight, 0.05, 1.0)
    return weight





@trace_function("historical.recency_statistics")
def _recency_weighted_statistics(selected, now):

    """

    Stage 5 - combines recency and similarity into one per-trade weight,

    then produces weighted win/loss statistics plus an effective sample

    size (Kish's ESS = (sum w)^2 / sum(w^2)), so a handful of heavily

    weighted trades cannot masquerade as a large, reliable sample.



    An empty `selected` list is a normal, valid state and returns a

    neutral/insufficient result -- never a fabricated win rate.

    """

    if not selected:

        return {

            "weighted_wins": 0.0,

            "weighted_losses": 0.0,

            "recent_weighted_win_rate": None,

            "effective_sample_size": 0.0,

            "average_similarity": None,

            "best_similarity": None,

        }



    weights, outcomes, similarities = [], [], []
    per_trade_evidence = []
    for distance, row in selected:

        start_time = row.get("start_time")

        age_days = (

            max(0.0, (now - start_time).total_seconds() / 86400.0)

            if isinstance(start_time, datetime)

            else 0.0

        )



        recency_weight = _recency_weight(age_days)
        similarity_denominator = max(HISTORICAL_DISTANCE_THRESHOLD, 1e-9)
        raw_similarity_weight = 1.0 - (distance / similarity_denominator)
        similarity_weight = _clamp(raw_similarity_weight, 0.05, 1.0)
        combined_weight = recency_weight * similarity_weight
        outcome = 1.0 if row.get("result") == "WIN" else 0.0
        similarity_score = 1.0 - _clamp(distance / similarity_denominator, 0.0, 1.0)
        weights.append(combined_weight)
        outcomes.append(outcome)
        similarities.append(similarity_score)
        per_trade_evidence.append({
            "trade_id": row.get("id"), "result": row.get("result"), "age_days": age_days,
            "distance": float(distance), "recency_weight": recency_weight,
            "similarity_denominator": similarity_denominator,
            "raw_similarity_weight": raw_similarity_weight,
            "similarity_weight": similarity_weight, "combined_weight": combined_weight,
            "similarity_score": similarity_score,
        })



    weights_arr = np.array(weights, dtype=float)

    outcomes_arr = np.array(outcomes, dtype=float)



    total_weight = float(weights_arr.sum())

    weighted_wins = float((weights_arr * outcomes_arr).sum())

    weighted_losses = float(total_weight - weighted_wins)



    recent_weighted_win_rate = weighted_wins / total_weight * 100.0 if total_weight > 0 else None



    sq_sum = float((weights_arr ** 2).sum())

    effective_sample_size = (total_weight ** 2) / sq_sum if sq_sum > 0 else 0.0
    for offset in range(0, len(per_trade_evidence), 50):
        chunk = per_trade_evidence[offset:offset + 50]
        _guardian_formula_trace("historical.recency_statistics", "per_trade_weight_calculations",
            inputs={"selected_trade_count": len(selected), "trade_offset": offset},
            parameters={"half_life_days": HISTORICAL_RECENCY_HALF_LIFE_DAYS,
                        "distance_threshold": HISTORICAL_DISTANCE_THRESHOLD},
            intermediates={"trade_weights": chunk},
            data_quality={"trace_completeness": "FORMULA_STEP",
                          "all_selected_trade_weights_included": True})
    _guardian_formula_trace("historical.recency_statistics", "weighted_statistics_and_effective_sample_size",
        intermediates={"weights": weights_arr, "outcomes": outcomes_arr,
                       "total_weight": total_weight, "weighted_wins": weighted_wins,
                       "weighted_losses": weighted_losses, "squared_weight_sum": sq_sum},
        outputs={"recent_weighted_win_rate": recent_weighted_win_rate,
                 "effective_sample_size": effective_sample_size,
                 "average_similarity": float(np.mean(similarities)) if similarities else None},
        decision={"ess_formula": "(sum(weights) ** 2) / sum(weights ** 2)"})
    return {

        "weighted_wins": weighted_wins,

        "weighted_losses": weighted_losses,

        "recent_weighted_win_rate": recent_weighted_win_rate,

        "effective_sample_size": effective_sample_size,

        "average_similarity": float(np.mean(similarities)),

        "best_similarity": float(np.max(similarities)),

    }





@trace_function("historical.evidence_classification")
def _classify_evidence_status(effective_sample_size):
    if effective_sample_size <= 0:
        status = "INSUFFICIENT"
    elif effective_sample_size < HISTORICAL_MIN_SAMPLES:
        status = "WEAK"
    elif effective_sample_size < HISTORICAL_STRONG_SAMPLE_MIN:
        status = "MODERATE"
    else:
        status = "STRONG"
    _guardian_formula_trace("historical.evidence_classification", "effective_sample_size_thresholds",
        inputs={"effective_sample_size": effective_sample_size},
        parameters={"minimum_samples": HISTORICAL_MIN_SAMPLES,
                    "strong_sample_minimum": HISTORICAL_STRONG_SAMPLE_MIN},
        outputs={"evidence_status": status})
    return status





@trace_function("historical.pipeline")
def find_similar_historical_setups(symbol, side, features, start_time, timeframe=TIMEFRAME):

    """

    Historical Evidence layer -- the single entry point used everywhere

    else in the bot. Zero relevant historical trades is a normal, valid

    state: it returns evidence_status="INSUFFICIENT" and win rates of

    None, never a fabricated percentage, and never raises.

    """

    result = {

        "count": 0,

        "wins": 0,

        "losses": 0,

        "win_rate": None,

        "best_distance": None,

        "average_distance": None,

        "weighted_wins": 0.0,

        "weighted_losses": 0.0,

        "recent_weighted_win_rate": None,

        "effective_sample_size": 0.0,

        "average_similarity": None,

        "best_similarity": None,

        "status": "INSUFFICIENT_DATA",

        "evidence_status": "INSUFFICIENT",

    }



    try:

        candidates = _fast_historical_filter(symbol, side, timeframe, start_time)
        ranked = _rank_by_similarity(features, candidates)
        selected = _select_top_relevant(ranked)
        _guardian_formula_trace("historical.pipeline", "historical_candidate_pipeline_counts",
            inputs={"symbol": symbol, "side": side, "timeframe": timeframe,
                    "strict_start_time_cutoff": start_time},
            intermediates={"sql_candidates": len(candidates), "similarity_matches": len(ranked),
                           "selected_after_top_n": len(selected)},
            outputs={"selected_wins": sum(1 for _, row in selected if row.get("result") == "WIN"),
                     "selected_losses": sum(1 for _, row in selected if row.get("result") == "LOSS")},
            decision={"lookahead_prevention": "start_time < current setup",
                      "top_n_processing_limit": HISTORICAL_TOP_N})



        result["count"] = len(selected)

        result["wins"] = sum(1 for _, row in selected if row["result"] == "WIN")

        result["losses"] = sum(1 for _, row in selected if row["result"] == "LOSS")



        if selected:

            distances = [float(d) for d, _ in selected]

            result["best_distance"] = distances[0]

            result["average_distance"] = sum(distances) / len(distances)



        if result["count"] >= HISTORICAL_MIN_SAMPLES:

            result["win_rate"] = result["wins"] / result["count"] * 100.0

            result["status"] = "VALID"



        result.update(_recency_weighted_statistics(selected, get_now()))

        result["evidence_status"] = _classify_evidence_status(result["effective_sample_size"])



        return result



    except Exception as exc:

        _guardian_formula_trace("historical.pipeline", "historical_pipeline_exception",
            inputs={"symbol": symbol, "side": side, "timeframe": timeframe},
            outputs={"error_type": type(exc).__name__},
            decision={"pipeline_completed": False}, status="error")
        print(f"Historical Evidence Pipeline Error: {exc}")
        return result





# ============================================================

# ML PREDICTION LAYER

# ============================================================

#

# A separate, independent evidence layer. Trained only on trades that

# are already COMPLETED with start_time strictly before the moment of

# training/prediction -- the eventual result of the *current* trade is

# never available yet, so there is no leakage into its own prediction.

# Models are per (symbol, side), matching the market-isolation rule used

# for indicator weights. An untrained or under-trained model reports

# UNAVAILABLE / INSUFFICIENT_TRAINING_DATA and never fabricates a

# probability.

#

# ============================================================



@trace_function("ml.sigmoid")
def _sigmoid(z):
    original_z = np.asarray(z, dtype=float)
    clipped_z = np.clip(original_z, -30, 30)
    exp_negative_logit = np.exp(-clipped_z)
    result = 1.0 / (1.0 + exp_negative_logit)
    _guardian_formula_trace("ml.sigmoid", "logistic_sigmoid",
        inputs={"logit": original_z},
        parameters={"clip_min": -30, "clip_max": 30},
        intermediates={"clipped_logit": clipped_z, "exp_negative_logit": exp_negative_logit},
        outputs={"probability": result})
    return result





@trace_function("ml.logistic_fit")
def _fit_logistic_regression(X, y, l2=ML_L2_REG, lr=ML_LEARNING_RATE, iterations=ML_TRAIN_ITERATIONS):

    """

    Dependency-free (numpy only) L2-regularised logistic regression via

    batch gradient descent. Features are standardised for training

    stability, then the standardisation is folded back into a single

    raw-feature weight vector + bias so prediction time is a plain dot

    product against the untouched setup_features.

    """

    n_samples, n_features = X.shape
    mean = X.mean(axis=0)

    std = X.std(axis=0)

    std[std < 1e-9] = 1.0

    X_std = (X - mean) / std



    weights = np.zeros(n_features, dtype=float)
    bias = 0.0
    iteration_evidence = []
    for iteration in range(iterations):

        preds = _sigmoid(X_std @ weights + bias)

        error = preds - y



        grad_w = (X_std.T @ error) / n_samples + l2 * weights

        grad_b = float(error.mean())
        iteration_evidence.append({
            "iteration": iteration + 1,
            "prediction_mean": float(preds.mean()),
            "prediction_min": float(preds.min()),
            "prediction_max": float(preds.max()),
            "error_mean": float(error.mean()),
            "gradient_weight_l2_norm": float(np.linalg.norm(grad_w)),
            "gradient_bias": grad_b,
            "gradient_weights": grad_w.tolist(),
            "weights_l2_norm_before_update": float(np.linalg.norm(weights)),
            "bias_before_update": float(bias),
        })
        weights -= lr * grad_w
        bias -= lr * grad_b
        iteration_evidence[-1]["weights_after_update"] = weights.tolist()
        iteration_evidence[-1]["bias_after_update"] = float(bias)



    preds = _sigmoid(X_std @ weights + bias)
    train_accuracy = float(((preds >= 0.5).astype(float) == y).mean())
    for offset in range(0, len(iteration_evidence), 50):
        chunk = iteration_evidence[offset:offset + 50]
        _guardian_formula_trace("ml.logistic_fit", "gradient_descent_iteration_batch",
            inputs={"iteration_offset": offset, "total_iterations": len(iteration_evidence)},
            parameters={"learning_rate": lr, "l2_regularization": l2},
            intermediates={"iterations": chunk},
            data_quality={"trace_completeness": "FORMULA_STEP",
                          "gradient_and_parameter_updates_included": True})



    raw_weights = weights / std
    raw_bias = float(bias - float((mean * raw_weights).sum()))
    _guardian_formula_trace("ml.logistic_fit", "standardization_gradient_descent_and_unscale",
        inputs={"training_features": X, "labels": y},
        parameters={"samples": n_samples, "features": n_features, "l2": l2,
                    "learning_rate": lr, "iterations": iterations},
        intermediates={"feature_mean": mean, "feature_std_after_floor": std,
                       "standardized_features": X_std, "iteration_evidence": iteration_evidence,
                       "standardized_weights": weights, "standardized_bias": bias,
                       "raw_weight_conversion": "weights / std",
                       "raw_bias_conversion": "bias - dot(mean, raw_weights)"},
        outputs={"raw_weights": raw_weights, "raw_bias": raw_bias,
                 "train_accuracy": train_accuracy},
        data_quality={"metric_scope": "in_sample_training_only",
                      "out_of_sample_validation": "NOT_IMPLEMENTED",
                      "iteration_count_captured": len(iteration_evidence)})
    return raw_weights, raw_bias, train_accuracy





def _get_ml_model(symbol, side):

    try:

        with db_conn() as conn:

            cur = conn.cursor(cursor_factory=RealDictCursor)

            cur.execute(

                """

                SELECT weights, bias, feature_names, training_samples,

                       train_accuracy, trained_at

                FROM ml_models

                WHERE symbol=%s AND side=%s

                """,

                (symbol, side),

            )

            row = cur.fetchone()

            cur.close()

        return dict(row) if row else None

    except Exception as exc:

        print(f"Get ML Model Error: {exc}")

        return None





def _save_ml_model(symbol, side, weights, bias, feature_names, n_samples, train_accuracy):

    try:

        with db_conn() as conn:

            cur = conn.cursor()

            cur.execute(

                """

                INSERT INTO ml_models(

                    symbol, side, weights, bias, feature_names,

                    training_samples, train_accuracy, trained_at

                )

                VALUES(%s,%s,%s,%s,%s,%s,%s,NOW())

                ON CONFLICT(symbol, side) DO UPDATE SET

                    weights=EXCLUDED.weights,

                    bias=EXCLUDED.bias,

                    feature_names=EXCLUDED.feature_names,

                    training_samples=EXCLUDED.training_samples,

                    train_accuracy=EXCLUDED.train_accuracy,

                    trained_at=NOW()

                """,

                (

                    symbol, side,

                    Json(_json_safe(list(weights))),

                    float(bias),

                    Json(list(feature_names)),

                    int(n_samples),

                    float(train_accuracy),

                ),

            )

            conn.commit()

            cur.close()

        return True

    except Exception as exc:

        print(f"Save ML Model Error: {exc}")

        return False





@trace_function("ml.training_data")
def _fetch_ml_training_data(symbol, side, now):
    """Fetch completed WIN/LOSS examples strictly before the training cutoff."""
    try:
        with db_conn() as conn:
            cur = conn.cursor(cursor_factory=RealDictCursor)
            cur.execute(
                """
                SELECT setup_features, result
                FROM trades
                WHERE symbol=%s
                  AND timeframe=%s
                  AND side=%s
                  AND status='COMPLETED'
                  AND result IN ('WIN','LOSS')
                  AND start_time < %s
                  AND setup_features <> '{}'::jsonb
                ORDER BY start_time DESC
                LIMIT %s
                """,
                (symbol, TIMEFRAME, side, now, ML_TRAIN_HISTORY_LIMIT),
            )
            rows = cur.fetchall()
            cur.close()
        _guardian_formula_trace(
            "ml.training_data", "past_completed_trade_selection",
            inputs={"symbol": symbol, "side": side, "cutoff_time": now,
                    "timeframe": TIMEFRAME},
            parameters={"minimum_training_samples": ML_MIN_TRAINING_SAMPLES,
                        "history_limit": ML_TRAIN_HISTORY_LIMIT},
            outputs={"rows_selected": len(rows),
                     "win_rows": sum(1 for row in rows if row.get("result") == "WIN"),
                     "loss_rows": sum(1 for row in rows if row.get("result") == "LOSS")},
            decision={"strictly_before_cutoff": True, "query_scope": "completed WIN/LOSS only"},
        )
        return rows
    except Exception as exc:
        _guardian_formula_trace(
            "ml.training_data", "past_completed_trade_selection_error",
            inputs={"symbol": symbol, "side": side, "cutoff_time": now},
            outputs={"error_type": type(exc).__name__},
            decision={"query_succeeded": False}, status="error",
        )
        print(f"Fetch ML Training Data Error: {exc}")
        return []


@trace_function("ml.train")
def _train_ml_model(symbol, side, now):

    rows = _fetch_ml_training_data(symbol, side, now)
    if len(rows) < ML_MIN_TRAINING_SAMPLES:
        _guardian_formula_trace("ml.train", "minimum_query_training_rows_gate",
            inputs={"selected_rows": len(rows)},
            parameters={"minimum_training_samples": ML_MIN_TRAINING_SAMPLES},
            decision={"accepted": False, "reason": "insufficient_query_rows"})
        return {"status": "INSUFFICIENT_TRAINING_DATA", "samples": len(rows)}



    X_list, y_list = [], []
    skipped_invalid_json = 0
    skipped_non_dictionary = 0
    skipped_non_finite = 0
    for row in rows:

        fs = row.get("setup_features")



        if isinstance(fs, str):

            try:

                fs = json.loads(fs)

            except (TypeError, ValueError):
                skipped_invalid_json += 1
                continue
        if not isinstance(fs, dict):
            skipped_non_dictionary += 1
            continue
        vector = [_safe_float(fs.get(name), 0.0) for name in FEATURE_NAMES]
        if not all(np.isfinite(v) for v in vector):
            skipped_non_finite += 1
            continue



        X_list.append(vector)

        y_list.append(1.0 if row["result"] == "WIN" else 0.0)



    if len(X_list) < ML_MIN_TRAINING_SAMPLES:
        _guardian_formula_trace("ml.train", "training_sample_gate",
            outputs={"valid_feature_rows": len(X_list)},
            parameters={"minimum_training_samples": ML_MIN_TRAINING_SAMPLES},
            decision={"accepted": False, "reason": "insufficient_valid_feature_rows"})
        return {"status": "INSUFFICIENT_TRAINING_DATA", "samples": len(X_list)}
    X = np.array(X_list, dtype=float)
    y = np.array(y_list, dtype=float)
    _guardian_formula_trace("ml.train", "training_feature_row_validation",
        inputs={"query_rows": len(rows)},
        intermediates={"skipped_invalid_json": skipped_invalid_json,
                       "skipped_non_dictionary": skipped_non_dictionary,
                       "skipped_non_finite": skipped_non_finite,
                       "valid_rows": len(X_list)},
        outputs={"valid_feature_matrix_shape": list(X.shape)},
        decision={"minimum_valid_samples_met": len(X_list) >= ML_MIN_TRAINING_SAMPLES})
    _guardian_formula_trace("ml.train", "training_matrix_construction",
        inputs={"rows_returned_from_query": len(rows)},
        parameters={"feature_names": FEATURE_NAMES, "timeframe": TIMEFRAME,
                    "history_limit": ML_TRAIN_HISTORY_LIMIT},
        intermediates={"feature_matrix": X, "label_vector": y},
        outputs={"sample_count": len(X), "feature_count": int(X.shape[1]),
                 "win_labels": int(np.sum(y == 1)), "loss_labels": int(np.sum(y == 0))},
        data_quality={"training_cutoff_strictly_before_now": True})



    class_counts = {"WIN": int(np.sum(y == 1)), "LOSS": int(np.sum(y == 0))}
    if len(np.unique(y)) < 2:
        _guardian_formula_trace("ml.train", "training_class_diversity_gate",
            inputs={"valid_training_rows": len(X_list), "class_counts": class_counts},
            decision={"accepted": False, "reason": "both_WIN_and_LOSS_required"})
        return {"status": "INSUFFICIENT_CLASS_DIVERSITY", "samples": len(X_list)}

    _guardian_formula_trace("ml.train", "training_class_diversity_check",
        inputs={"valid_training_rows": len(X_list), "class_counts": class_counts},
        decision={"accepted": True, "both_classes_present": True})

    weights, bias, train_accuracy = _fit_logistic_regression(X, y)
    persisted = _save_ml_model(symbol, side, weights, bias, FEATURE_NAMES, len(X_list), train_accuracy)
    _guardian_formula_trace("ml.train", "trained_model_persistence_result",
        inputs={"symbol": symbol, "side": side, "samples": len(X_list),
                "train_accuracy": train_accuracy},
        outputs={"database_persistence_succeeded": bool(persisted)},
        decision={"model_available_for_live_prediction": bool(persisted),
                  "status": "TRAINED" if persisted else "TRAINED_NOT_PERSISTED"},
        status="ok" if persisted else "error")
    if not persisted:
        return {"status": "TRAINED_NOT_PERSISTED", "samples": len(X_list),
                "train_accuracy": train_accuracy, "persisted": False}
    return {"status": "TRAINED", "samples": len(X_list),
            "train_accuracy": train_accuracy, "persisted": True}





_ml_model_cache = {}

_ml_cache_lock = threading.Lock()

_ml_last_train_attempt = {}

_ml_train_lock = threading.Lock()





@trace_function("ml.predict")
def ml_predict(symbol, side, features):

    """

    Separate ML Prediction layer. Never fabricates a probability: an

    absent or under-trained model reports its status explicitly and

    probability=None, which the Final Decision engine treats as "this

    layer contributes nothing" rather than as a value to trust.

    """

    if not ML_ENABLED:
        _guardian_formula_trace("ml.predict", "ml_enabled_gate",
            inputs={"ml_enabled": ML_ENABLED},
            decision={"prediction_available": False, "reason": "ml_disabled"})
        return {"status": "DISABLED", "probability": None}



    cache_key = (symbol, side)



    with _ml_cache_lock:

        model = _ml_model_cache.get(cache_key)



    if model is None:

        model = _get_ml_model(symbol, side)

        if model is not None:

            with _ml_cache_lock:

                _ml_model_cache[cache_key] = model



    if model is None:
        _guardian_formula_trace("ml.predict", "model_availability_gate",
            inputs={"symbol": symbol, "side": side, "cache_hit": False},
            decision={"prediction_available": False, "reason": "model_not_found"})
        return {"status": "UNAVAILABLE", "probability": None}



    training_samples = int(model.get("training_samples", 0))
    if training_samples < ML_MIN_TRAINING_SAMPLES:
        _guardian_formula_trace("ml.predict", "minimum_model_training_samples_gate",
            inputs={"training_samples": training_samples},
            parameters={"minimum_training_samples": ML_MIN_TRAINING_SAMPLES},
            decision={"prediction_available": False, "reason": "insufficient_training_samples"})
        return {"status": "INSUFFICIENT_TRAINING_DATA", "probability": None}



    weights_raw = model.get("weights")

    if isinstance(weights_raw, str):

        try:

            weights_raw = json.loads(weights_raw)

        except (TypeError, ValueError) as exc:
            _guardian_formula_trace("ml.predict", "model_weight_json_validation",
                outputs={"error_type": type(exc).__name__},
                decision={"prediction_available": False, "reason": "invalid_weight_json"},
                status="error")
            return {"status": "UNAVAILABLE", "probability": None}



    feature_names = model.get("feature_names") or FEATURE_NAMES

    if isinstance(feature_names, str):

        try:

            feature_names = json.loads(feature_names)

        except (TypeError, ValueError):

            feature_names = FEATURE_NAMES



    try:

        weights = np.array([float(w) for w in weights_raw], dtype=float)

        vector = np.array([_safe_float(features.get(name), 0.0) for name in feature_names], dtype=float)

        bias = float(model.get("bias", 0.0))
        weighted_features = vector * weights
        z = float(vector @ weights + bias)
        probability = float(_sigmoid(np.array([z]))[0]) * 100.0
        _guardian_formula_trace("ml.predict", "linear_logit_and_sigmoid_prediction",
            inputs={"feature_names": feature_names, "features": vector, "weights": weights,
                    "bias": bias},
            intermediates={"weighted_feature_contributions": weighted_features,
                           "dot_product": float(weighted_features.sum()),
                           "logit": z, "sigmoid_probability_0_to_1": probability / 100.0},
            outputs={"probability_percent": probability},
            data_quality={"probability_calibration": "NOT_ESTABLISHED",
                          "train_accuracy_is_not_out_of_sample_accuracy": True})

    except Exception as exc:
        _guardian_formula_trace("ml.predict", "prediction_vector_or_formula_failure",
            inputs={"symbol": symbol, "side": side,
                    "feature_count": len(feature_names) if isinstance(feature_names, (list, tuple)) else None},
            outputs={"error_type": type(exc).__name__},
            decision={"prediction_available": False, "reason": "invalid_model_or_feature_vector"},
            status="error")
        print(f"ML Predict Error: {type(exc).__name__}")
        return {"status": "UNAVAILABLE", "probability": None}



    return {

        "status": "AVAILABLE",

        "probability": probability,

        "training_samples": int(model.get("training_samples", 0)),

        "train_accuracy": _safe_float(model.get("train_accuracy"), None),

    }





@trace_function("ml.retrain_scheduler")
def maybe_retrain_ml_models(now):
    """Retrain at most one due market/side model, preserving the cooldown rule."""
    if not ML_ENABLED:
        _guardian_formula_trace("ml.retrain_scheduler", "ml_disabled_gate",
            inputs={"ml_enabled": ML_ENABLED}, decision={"training_started": False})
        return

    with _ml_train_lock:
        cooldown_skips = []
        for symbol in SYMBOLS:
            for side in ("BUY", "SELL"):
                key = (symbol, side)
                last_attempt = _ml_last_train_attempt.get(key)
                if (last_attempt is not None
                        and (now - last_attempt).total_seconds() < ML_RETRAIN_COOLDOWN_MINUTES * 60):
                    remaining_seconds = ML_RETRAIN_COOLDOWN_MINUTES * 60 - (now - last_attempt).total_seconds()
                    cooldown_skips.append({"symbol": symbol, "side": side,
                                            "last_attempt": last_attempt,
                                            "remaining_cooldown_seconds": max(0.0, remaining_seconds)})
                    continue

                _ml_last_train_attempt[key] = now
                _guardian_formula_trace("ml.retrain_scheduler", "retraining_eligibility_gate",
                    inputs={"symbol": symbol, "side": side, "now": now,
                            "last_attempt": last_attempt},
                    parameters={"cooldown_minutes": ML_RETRAIN_COOLDOWN_MINUTES},
                    intermediates={"prior_cooldown_skips": cooldown_skips},
                    decision={"eligible": True, "selected_market_side": [symbol, side]},
                    symbol=symbol)
                outcome = _train_ml_model(symbol, side, now)
                if GUARDIAN_OBSERVER_AVAILABLE:
                    record_stage(
                        trace_id=new_signal_trace_id(), component="ml.training",
                        operation="train_market_side_model", symbol=symbol,
                        inputs={"side": side, "as_of": str(now),
                                "training_sample_limit": ML_TRAIN_HISTORY_LIMIT},
                        parameters={"iterations": ML_TRAIN_ITERATIONS, "learning_rate": ML_LEARNING_RATE,
                                    "l2_regularization": ML_L2_REG},
                        outputs=outcome,
                        data_quality={"metric_scope": "in-sample training only",
                                      "out_of_sample_validation": "not yet implemented",
                                      "trace_completeness": "INCOMPLETE"},
                    )
                cache_invalidated = outcome.get("status") == "TRAINED"
                if cache_invalidated:
                    with _ml_cache_lock:
                        _ml_model_cache.pop(key, None)
                    print(
                        f"[ML] Retrained {symbol} {side}: {outcome['samples']} samples, "
                        f"train_accuracy={outcome.get('train_accuracy', 0):.3f}"
                    )
                _guardian_formula_trace("ml.retrain_scheduler", "retraining_attempt_result",
                    inputs={"symbol": symbol, "side": side, "cooldown_skips": cooldown_skips},
                    outputs={"training_outcome": outcome, "model_cache_invalidated": cache_invalidated},
                    decision={"one_model_per_call_limit_respected": True}, symbol=symbol)
                return

        _guardian_formula_trace("ml.retrain_scheduler", "no_model_due_for_retraining",
            inputs={"now": now}, intermediates={"cooldown_skips": cooldown_skips},
            decision={"training_started": False, "reason": "all_market_side_models_in_cooldown"})


# ============================================================

# FINAL DECISION ENGINE

# ============================================================

#

# Combines three independent evidence layers -- Indicator Confidence,

# Historical Evidence, ML Prediction -- without ever conflating them.

# A layer that is unavailable/insufficient contributes zero weight (never

# a fabricated value); the remaining weights are renormalised across

# whatever evidence actually exists. Output is always BUY / SELL /

# NO_TRADE, never a crash, regardless of which layers are available.

#

# ============================================================



@trace_function("decision.final")
def make_final_decision(side, indicator_confidence, historical_evidence, ml_result):
    indicator_value = _clamp(indicator_confidence, 0.0, 100.0)
    components = [("indicator", indicator_value, FINAL_WEIGHT_INDICATOR)]
    component_evidence = [{
        "layer": "indicator", "status": "AVAILABLE",
        "raw_value": indicator_confidence, "clamped_value": indicator_value,
        "configured_weight": FINAL_WEIGHT_INDICATOR, "included": True,
        "exclusion_reason": None,
    }]

    hist_status = historical_evidence.get("evidence_status", "INSUFFICIENT")
    hist_rate = historical_evidence.get("recent_weighted_win_rate")
    hist_eligible = hist_status in {"MODERATE", "STRONG"} and hist_rate is not None
    hist_value = _clamp(hist_rate, 0.0, 100.0) if hist_eligible else None
    hist_reason = None if hist_eligible else (
        "historical_rate_missing" if hist_rate is None else "evidence_status_below_MODERATE"
    )
    components.append(("historical", hist_value,
                       FINAL_WEIGHT_HISTORICAL if hist_eligible else 0.0))
    component_evidence.append({
        "layer": "historical", "status": hist_status, "raw_value": hist_rate,
        "clamped_value": hist_value, "configured_weight": FINAL_WEIGHT_HISTORICAL,
        "included": hist_eligible, "exclusion_reason": hist_reason,
    })

    ml_status = ml_result.get("status")
    ml_probability = ml_result.get("probability")
    ml_eligible = ml_status == "AVAILABLE" and ml_probability is not None
    ml_value = _clamp(ml_probability, 0.0, 100.0) if ml_eligible else None
    ml_reason = None if ml_eligible else (
        "probability_missing" if ml_probability is None else "ml_status_not_AVAILABLE"
    )
    components.append(("ml", ml_value, FINAL_WEIGHT_ML if ml_eligible else 0.0))
    component_evidence.append({
        "layer": "ml", "status": ml_status, "raw_value": ml_probability,
        "clamped_value": ml_value, "configured_weight": FINAL_WEIGHT_ML,
        "included": ml_eligible, "exclusion_reason": ml_reason,
    })

    total_weight = sum(weight for _, value, weight in components if value is not None)
    weighted_terms = [
        {"layer": name, "value": value, "configured_weight": weight,
         "used": value is not None,
         "weighted_value": value * weight if value is not None else None}
        for name, value, weight in components
    ]
    weighted_numerator = sum(value * weight for _, value, weight in components
                             if value is not None)
    if total_weight <= 0:
        combined_confidence = indicator_value
        aggregation_mode = "indicator_fallback_no_available_weight"
    else:
        combined_confidence = weighted_numerator / total_weight
        aggregation_mode = "renormalized_available_evidence"

    veto = (hist_status == "STRONG" and hist_rate is not None
            and hist_rate < FINAL_HISTORICAL_VETO_WIN_RATE)
    confidence_passed = combined_confidence >= FINAL_MIN_COMBINED_CONFIDENCE
    decision = side if (not veto and confidence_passed) else "NO_TRADE"
    if veto:
        decision_reason = "strong_historical_evidence_veto"
    elif not confidence_passed:
        decision_reason = "combined_confidence_below_minimum"
    else:
        decision_reason = "confidence_passed_and_no_veto"

    _guardian_formula_trace("decision.final", "weighted_evidence_aggregation_and_veto",
        inputs={"requested_side": side, "indicator_confidence": indicator_confidence,
                "historical_status": hist_status, "historical_rate": hist_rate,
                "ml_status": ml_status, "ml_probability": ml_probability},
        parameters={"indicator_weight": FINAL_WEIGHT_INDICATOR,
                    "historical_weight": FINAL_WEIGHT_HISTORICAL, "ml_weight": FINAL_WEIGHT_ML,
                    "minimum_combined_confidence": FINAL_MIN_COMBINED_CONFIDENCE,
                    "historical_veto_threshold": FINAL_HISTORICAL_VETO_WIN_RATE},
        intermediates={"component_eligibility": component_evidence,
                       "weighted_components": weighted_terms,
                       "weighted_numerator": weighted_numerator,
                       "total_available_weight": total_weight,
                       "aggregation_mode": aggregation_mode,
                       "veto_condition": "STRONG historical evidence and win rate below veto threshold",
                       "historical_veto": veto, "combined_confidence_unrounded": combined_confidence},
        outputs={"decision": decision, "combined_confidence": round(float(combined_confidence), 2)},
        decision={"reason": decision_reason, "vetoed": veto,
                  "confidence_gate_passed": confidence_passed,
                  "trade_allowed": decision != "NO_TRADE"})
    return {
        "decision": decision,
        "combined_confidence": round(float(combined_confidence), 2),
        "historical_vetoed": bool(veto),
        "components": {name: (round(value, 2) if value is not None else None)
                       for name, value, _ in components},
    }





# ============================================================

# INDICATOR ENGINE

# ============================================================



@trace_function("indicator.pipeline")
def calculate_indicators(values, symbol="EUR/USD", trace_id=None):
    trace_id = trace_id or (new_signal_trace_id() if GUARDIAN_OBSERVER_AVAILABLE else None)

    if not values:
        _guardian_formula_trace("indicator.pipeline", "input_data_gate",
            inputs={"received_rows": 0}, decision={"accepted": False, "reason": "no_market_data"})
        return None
    closed_values = _closed_candles(values)
    if len(closed_values) < 80:
        _guardian_formula_trace("indicator.pipeline", "minimum_closed_candle_gate",
            inputs={"received_rows": len(values), "closed_rows": len(closed_values)},
            parameters={"minimum_closed_rows": 80},
            decision={"accepted": False, "reason": "insufficient_closed_candles"})
        return None



    latest_closed_time = _parse_candle_datetime(closed_values[-1].get("datetime"))

    current_time = get_now()

    if latest_closed_time is None:
        _guardian_formula_trace("indicator.pipeline", "latest_candle_timestamp_gate",
            inputs={"latest_datetime_text": closed_values[-1].get("datetime")},
            decision={"accepted": False, "reason": "timestamp_parse_failed"})
        return None
    candle_age_minutes = (current_time - latest_closed_time).total_seconds() / 60.0
    if candle_age_minutes < 0 or candle_age_minutes > MAX_CANDLE_AGE_MINUTES:
        _guardian_formula_trace("indicator.pipeline", "candle_freshness_gate",
            inputs={"latest_closed_time": latest_closed_time, "current_time": current_time,
                    "candle_age_minutes": candle_age_minutes},
            parameters={"maximum_candle_age_minutes": MAX_CANDLE_AGE_MINUTES},
            decision={"accepted": False, "reason": "future_or_stale_candle"})
        return None



    df = pd.DataFrame(closed_values)

    required = ["open", "high", "low", "close"]



    for col in required:

        if col not in df.columns:
            _guardian_formula_trace("indicator.pipeline", "required_ohlc_column_gate",
                inputs={"available_columns": list(df.columns), "missing_column": col},
                decision={"accepted": False, "reason": "required_column_missing"})
            return None
        df[col] = pd.to_numeric(df[col], errors="coerce")



    if "volume" in df.columns:
        raw_volume = pd.to_numeric(df["volume"], errors="coerce")
        invalid_volume_count = int(raw_volume.isna().sum())
        negative_volume_count = int((raw_volume < 0).sum())
        df["volume"] = raw_volume.fillna(0.0)
        volume_available = bool(df["volume"].sum() > 0)
        volume_source_present = True
    else:
        invalid_volume_count = len(df)
        negative_volume_count = 0
        df["volume"] = 0.0
        volume_available = False
        volume_source_present = False
    _guardian_formula_trace(
        "indicator.pipeline", "volume_column_validation",
        inputs={"row_count": len(df), "volume_column_present": volume_source_present},
        intermediates={"invalid_volume_count": invalid_volume_count,
                       "negative_volume_count": negative_volume_count},
        outputs={"total_volume": float(df["volume"].sum()),
                 "positive_volume_rows": int((df["volume"] > 0).sum()),
                 "volume_available": volume_available},
        data_quality={"invalid_values_replaced_with_zero": invalid_volume_count,
                      "negative_values_retained_as_supplied": negative_volume_count},
    )



    rows_before_validation = len(df)
    df.dropna(subset=required, inplace=True)
    rows_after_required_numeric = len(df)
    positive_price_mask = (df["open"] > 0) & (df["high"] > 0) & (df["low"] > 0) & (df["close"] > 0)
    df = df[positive_price_mask]
    rows_after_positive_prices = len(df)
    candle_geometry_mask = (df["high"] >= df[["open", "close"]].max(axis=1)) & (df["low"] <= df[["open", "close"]].min(axis=1))
    df = df[candle_geometry_mask]
    rows_after_geometry = len(df)
    df.reset_index(drop=True, inplace=True)
    _guardian_formula_trace("indicator.pipeline", "ohlcv_validation_and_cleaning",
        inputs={"raw_closed_rows": len(closed_values), "rows_before_validation": rows_before_validation},
        intermediates={"rows_after_required_numeric": rows_after_required_numeric,
                       "rows_after_positive_prices": rows_after_positive_prices,
                       "rows_after_candle_geometry": rows_after_geometry,
                       "removed_missing_or_non_numeric": rows_before_validation - rows_after_required_numeric,
                       "removed_non_positive_prices": rows_after_required_numeric - rows_after_positive_prices,
                       "removed_invalid_candle_geometry": rows_after_positive_prices - rows_after_geometry},
        outputs={"valid_rows": len(df), "volume_available": volume_available},
        decision={"minimum_rows_required": 80, "accepted": len(df) >= 80})
    if len(df) < 80:
        _guardian_formula_trace("indicator.pipeline", "minimum_valid_ohlc_gate",
            inputs={"valid_rows": len(df)}, parameters={"minimum_rows": 80},
            decision={"accepted": False, "reason": "insufficient_valid_ohlc_rows"})
        return None



    trend, trend_meta = indicator_trend(df)

    rsi, rsi_value = indicator_rsi(df)

    bb, upper, lower, bb_position = indicator_bollinger(df)



    if volume_available:

        volume, volume_ratio = indicator_volume(df)

    else:

        volume = _opinion("HOLD", 0.0, "Volume unavailable")

        volume_ratio = 1.0



    adx, adx_value, plus_di, minus_di = indicator_adx(df)

    ema = indicator_ema(df)

    macd = indicator_macd(df)



    if volume_available:

        vwap, vwap_value, vwap_distance = indicator_vwap(df)

    else:

        vwap = _opinion("HOLD", 0.0, "Volume unavailable for VWAP")

        vwap_value, vwap_distance = np.nan, 0.0



    candle, candle_strength = indicator_candle(df)

    atr_context = indicator_atr_context(df)

    # One event per real indicator function call. Input candles are fingerprinted.
    if GUARDIAN_OBSERVER_AVAILABLE:
        _input_evidence = {
            "candle_count": int(len(df)),
            "candle_fingerprint": data_fingerprint(df),
            "last_candle_time": str(closed_values[-1].get("datetime")),
            "last_20_ohlcv": df.tail(20)[["open", "high", "low", "close", "volume"]].to_dict("records"),
        }
        _indicator_records = [
            ("indicator.trend", trend, trend_meta, {"sma_fast": 20, "sma_slow": 50}),
            ("indicator.rsi", rsi, {"rsi": rsi_value}, {"period": 14, "method": "Wilder EMA"}),
            ("indicator.bollinger", bb, {"upper": upper, "lower": lower, "position": bb_position}, {"period": 20, "stddev": 2, "ddof": 0}),
            ("indicator.volume", volume, {"volume_ratio": volume_ratio}, {"average_period": 20, "expansion_threshold": 1.5}),
            ("indicator.adx", adx, {"adx": adx_value, "plus_di": plus_di, "minus_di": minus_di}, {"period": 14}),
            ("indicator.ema", ema, {}, {"fast_span": 5, "slow_span": 13}),
            ("indicator.macd", macd, {}, {"fast_span": 12, "slow_span": 26, "signal_span": 9}),
            ("indicator.vwap", vwap, {"vwap": vwap_value, "distance": vwap_distance}, {"method": "volume-weighted typical price"}),
            ("indicator.candle", candle, {"candle_strength": candle_strength}, {"lookback_candles": 3}),
            ("indicator.atr_context", {"state": atr_context.get("state"), "reason": atr_context.get("reason")}, {"atr": atr_context.get("atr"), "ratio": atr_context.get("ratio")}, {"period": 14}),
        ]
        for _component, _opinion, _metrics, _params in _indicator_records:
            record_stage(
                trace_id=trace_id, component=_component, operation="existing_indicator_function",
                symbol=symbol, timeframe=TIMEFRAME, inputs=_input_evidence,
                parameters=_params, outputs={"opinion": _opinion, "metrics": _metrics},
                decision={"side": _opinion.get("signal") if isinstance(_opinion, dict) else None,
                          "strength": _opinion.get("strength") if isinstance(_opinion, dict) else None,
                          "reason": _opinion.get("reason") if isinstance(_opinion, dict) else None},
                data_quality={"input_rows": int(len(df)), "closed_candle_only": True,
                              "trace_completeness": "INCOMPLETE"},
            )

    opinions = {

        "trend": trend, "rsi": rsi, "bb": bb, "volume": volume, "adx": adx,

        "ema": ema, "macd": macd, "vwap": vwap, "candle": candle,

    }



    weights = get_weights(symbol)



    buy_score, sell_score, available_weight = 0.0, 0.0, 0.0
    vote_contributions = {}

    for name, opinion in opinions.items():

        weight = float(weights.get(name, 0.0))

        if weight <= 0:

            continue



        available_weight += weight

        strength = _clamp(opinion.get("strength", 0.0))



        contribution = weight * strength
        vote_contributions[name] = {"signal": opinion["signal"], "weight": weight,
                                    "strength": strength, "contribution": contribution}
        if opinion["signal"] == "BUY":
            buy_score += contribution
        elif opinion["signal"] == "SELL":
            sell_score += contribution



    _guardian_formula_trace("indicator_engine.weighted_aggregation", "weighted_indicator_contributions",
        inputs={"opinions": opinions, "market_weights": weights},
        intermediates={"contributions_by_indicator": vote_contributions,
                       "buy_score": buy_score, "sell_score": sell_score,
                       "available_weight": available_weight})
    directional_total = buy_score + sell_score



    if directional_total <= 0:

        final_side, directional_confidence = "HOLD", 0.0

    elif buy_score > sell_score:

        final_side = "BUY"

        directional_confidence = buy_score / directional_total * 100.0

    elif sell_score > buy_score:

        final_side = "SELL"

        directional_confidence = sell_score / directional_total * 100.0

    else:

        final_side, directional_confidence = "HOLD", 0.0



    directional_votes = {

        "BUY": sum(1 for x in opinions.values() if x["signal"] == "BUY"),

        "SELL": sum(1 for x in opinions.values() if x["signal"] == "SELL"),

        "HOLD": sum(1 for x in opinions.values() if x["signal"] == "HOLD"),

    }



    total_directional = directional_votes["BUY"] + directional_votes["SELL"]

    conflict_ratio = (

        min(directional_votes["BUY"], directional_votes["SELL"]) / total_directional

        if total_directional else 0.0

    )



    vote_support = directional_votes.get(final_side, 0)

    vote_bonus = min(8.0, max(0, vote_support - 1) * 1.5)



    confidence_unclamped = directional_confidence - conflict_ratio * 10.0 + vote_bonus
    confidence = max(
        0.0,
        min(99.0, confidence_unclamped),
    )



    gate_results = {
        "direction_is_buy_or_sell": final_side in {"BUY", "SELL"},
        "minimum_directional_votes": vote_support >= MIN_DIRECTIONAL_VOTES,
        "minimum_confidence": confidence >= MIN_TRADE_CONFIDENCE,
        "maximum_conflict": conflict_ratio <= MAX_DIRECTIONAL_CONFLICT,
        "atr_not_high": atr_context["state"] != "HIGH",
    }
    tradable = all(gate_results.values())
    _guardian_formula_trace("indicator_engine.weighted_aggregation", "confidence_and_tradability_gates",
        inputs={"side": final_side, "buy_score": buy_score, "sell_score": sell_score,
                "directional_confidence": directional_confidence, "vote_support": vote_support,
                "conflict_ratio": conflict_ratio, "atr_state": atr_context["state"]},
        parameters={"confidence_conflict_penalty": 10.0, "vote_bonus_cap": 8.0,
                    "vote_bonus_per_extra_vote": 1.5,
                    "minimum_directional_votes": MIN_DIRECTIONAL_VOTES,
                    "minimum_trade_confidence": MIN_TRADE_CONFIDENCE,
                    "maximum_directional_conflict": MAX_DIRECTIONAL_CONFLICT},
        intermediates={"directional_total": directional_total, "vote_bonus": vote_bonus,
                       "confidence_before_clamp": confidence_unclamped,
                       "gate_results": gate_results},
        outputs={"confidence": confidence, "tradable": tradable},
        decision={"passed_gates": [k for k, v in gate_results.items() if v],
                  "failed_gates": [k for k, v in gate_results.items() if not v]})



    latest_trend_state = float(trend_meta.get("trend_state", 0.0))
    if not np.isfinite(adx_value):
        market_regime = "UNKNOWN"
    elif adx_value >= 25:
        market_regime = (
            "TRENDING_BULLISH" if latest_trend_state > 0 else
            "TRENDING_BEARISH" if latest_trend_state < 0 else
            "TRENDING_UNALIGNED"
        )
    elif adx_value < 20:
        market_regime = "RANGING_OR_WEAK_TREND"
    else:
        market_regime = "TRANSITIONAL"
    _guardian_formula_trace(
        "market_regime.classification", "adx_trend_regime_rule",
        inputs={"adx": adx_value, "trend_state": latest_trend_state},
        parameters={"weak_trend_below": 20, "strong_trend_at_or_above": 25},
        decision={"market_regime": market_regime,
                  "classification_basis": "ADX strength plus SMA trend direction"},
    )

    result = {

        "curr_p": float(df["close"].iloc[-1]),

        "side": final_side,

        "confidence": float(confidence),

        "directional_confidence": float(directional_confidence),

        "buy_score": float(buy_score),

        "sell_score": float(sell_score),

        "available_weight": float(available_weight),

        "directional_votes": directional_votes,

        "conflict_ratio": float(conflict_ratio),

        "tradable": bool(tradable),

        "opinions": opinions,

        "weights": weights,

        "atr_context": atr_context,

        "market_regime": market_regime,

        "rsi": float(rsi_value) if np.isfinite(rsi_value) else np.nan,

        "upper": float(upper) if np.isfinite(upper) else np.nan,

        "lower": float(lower) if np.isfinite(lower) else np.nan,

        "bb_position": float(bb_position) if np.isfinite(bb_position) else 0.5,

        "adx_val": float(adx_value) if np.isfinite(adx_value) else np.nan,

        "plus_di": float(plus_di) if np.isfinite(plus_di) else np.nan,

        "minus_di": float(minus_di) if np.isfinite(minus_di) else np.nan,

        "vwap": float(vwap_value) if np.isfinite(vwap_value) else np.nan,

        "vwap_distance": float(vwap_distance) if np.isfinite(vwap_distance) else 0.0,

        "volume_ratio": float(volume_ratio),

        "candle_strength": float(candle_strength),

        "trend_strength": float(trend_meta.get("trend_strength", 0.0)),

        "trend_state": float(trend_meta.get("trend_state", 0.0)),

        "sma_20": float(df["close"].rolling(20).mean().iloc[-1]),

        "sma_50": float(df["close"].rolling(50).mean().iloc[-1]),

        "last_closed_candle_time": _parse_candle_datetime(closed_values[-1].get("datetime")),
        "guardian_trace_id": trace_id,
    }

    result["setup_features"] = build_setup_features(df, result)
    if GUARDIAN_OBSERVER_AVAILABLE:
        record_stage(trace_id=trace_id, component="features.setup_normalization",
                     operation="build_setup_features", symbol=symbol, timeframe=TIMEFRAME,
                     inputs={"indicator_snapshot": {k: result.get(k) for k in
                             ("rsi", "adx_val", "bb_position", "vwap", "volume_ratio",
                              "candle_strength", "trend_strength", "confidence",
                              "directional_votes")}},
                     outputs={"setup_features": result["setup_features"]},
                     data_quality={"trace_completeness": "INCOMPLETE",
                                   "normalization_intermediates_not_all_captured": True})
    if GUARDIAN_OBSERVER_AVAILABLE:
        record_stage(
            trace_id=trace_id, component="indicator_engine.weighted_aggregation",
            operation="existing_weighted_vote_and_gates", symbol=symbol, timeframe=TIMEFRAME,
            inputs={"indicator_opinions": opinions, "weights": weights},
            parameters={"min_directional_votes": MIN_DIRECTIONAL_VOTES,
                        "min_trade_confidence": MIN_TRADE_CONFIDENCE,
                        "max_directional_conflict": MAX_DIRECTIONAL_CONFLICT,
                        "high_atr_rejected": True},
            intermediates={"vote_contributions": vote_contributions,
                           "buy_score": buy_score, "sell_score": sell_score,
                           "directional_total": directional_total,
                           "directional_confidence": directional_confidence,
                           "conflict_ratio": conflict_ratio, "vote_bonus": vote_bonus},
            outputs={"side": final_side, "confidence": confidence, "tradable": tradable},
            decision={"vote_support": vote_support, "atr_state": atr_context["state"],
                      "passed": bool(tradable)},
            data_quality={"closed_candle_count": int(len(df)), "trace_completeness": "INCOMPLETE"},
        )
    return result





# ============================================================

# TRADE STORAGE

# ============================================================



def save_active_trade(trade):

    try:

        with db_conn() as conn:

            cur = conn.cursor(cursor_factory=RealDictCursor)



            cur.execute(

                """

                INSERT INTO trades(

                    symbol, entry_price, signal_price, side, start_time, expiry_time, rec_time,

                    timeframe,

                    indicators_status, indicator_opinions, setup_features,

                    indicator_confidence,

                    historical_count, historical_wins, historical_losses,

                    historical_win_rate, historical_distance,

                    historical_weighted_win_rate, historical_effective_sample_size,

                    historical_similarity_strength, historical_evidence_status,

                    ml_probability, ml_status, final_decision_meta,

                    entry_message, result_message, status, next_retry_time

                )

                VALUES(

                    %s,%s,%s,%s,%s,%s,%s,

                    %s,

                    %s,%s,%s,

                    %s,

                    %s,%s,%s,

                    %s,%s,

                    %s,%s,

                    %s,%s,

                    %s,%s,%s,

                    %s,%s,

                    'ACTIVE',

                    %s

                )

                RETURNING id

                """,

                (

                    trade["symbol"],

                    trade.get("entry_price"),

                    trade.get("signal_price", trade.get("entry_price")),

                    trade["side"],

                    trade["start_time"],

                    trade["expiry_time"],

                    trade["rec_time"],

                    trade.get("timeframe", TIMEFRAME),

                    Json(_json_safe(trade["indicators_status"])),

                    Json(_json_safe(trade["indicator_opinions"])),

                    Json(_json_safe(trade["setup_features"])),

                    trade["indicator_confidence"],

                    trade["historical"]["count"],

                    trade["historical"]["wins"],

                    trade["historical"]["losses"],

                    trade["historical"]["win_rate"],

                    trade["historical"]["best_distance"],

                    trade["historical"].get("recent_weighted_win_rate"),

                    trade["historical"].get("effective_sample_size"),

                    trade["historical"].get("average_similarity"),

                    trade["historical"].get("evidence_status"),

                    trade.get("ml_probability"),

                    trade.get("ml_status"),

                    Json(_json_safe(trade.get("final_decision_meta", {}))),

                    trade.get("entry_message"),

                    trade.get("result_message"),

                    trade["expiry_time"] + timedelta(seconds=30),

                ),

            )



            row = cur.fetchone()

            conn.commit()

            cur.close()

            return row["id"] if row else None



    except errors.UniqueViolation:

        print("Trade creation rejected: another live trade exists.")

        return None

    except Exception as exc:

        print(f"Save Trade Error: {exc}")

        return None





def has_active_trade():

    try:

        with db_conn() as conn:

            cur = conn.cursor()

            cur.execute(

                """

                SELECT EXISTS(

                    SELECT 1 FROM trades

                    WHERE status IN ('ACTIVE','PENDING_RESULT','RESULT_PROCESSING')

                )

                """

            )

            row = cur.fetchone()

            cur.close()

            return bool(row[0]) if row else True

    except Exception as exc:

        print(f"Active Trade Check Error: {exc}")

        return True





def recover_stale_result_processing():

    cutoff = get_now() - timedelta(minutes=RESULT_PROCESSING_TIMEOUT_MINUTES)

    try:
        with db_conn() as conn:
            cur = conn.cursor(cursor_factory=RealDictCursor)
            cur.execute(
                """
                UPDATE trades
                SET status='PENDING_RESULT', updated_at=NOW()
                WHERE status='RESULT_PROCESSING'
                  AND updated_at < %s
                RETURNING id, symbol, final_decision_meta
                """,
                (cutoff,),
            )
            recovered = cur.fetchall()
            conn.commit()
            cur.close()

        # Emit only after the source DB commit; missing legacy IDs remain explicitly uncorrelated.
        if GUARDIAN_OBSERVER_AVAILABLE:
            for row in recovered:
                meta = row.get("final_decision_meta") or {}
                if isinstance(meta, str):
                    try:
                        meta = json.loads(meta)
                    except (TypeError, ValueError):
                        meta = {}
                trace_id = meta.get("guardian_trace_id") if isinstance(meta, dict) else None
                if not trace_id:
                    trace_id = new_signal_trace_id()
                try:
                    record_stage(
                        trace_id=trace_id, component="outcome.recovery",
                        operation="requeue_stale_result_processing",
                        symbol=row.get("symbol"), timeframe=TIMEFRAME,
                        inputs={"trade_id": row.get("id"),
                                "timeout_minutes": RESULT_PROCESSING_TIMEOUT_MINUTES},
                        outputs={"new_status": "PENDING_RESULT",
                                 "source_transaction_committed": True},
                        data_quality={"recovery_policy": "requeue_for_reverification",
                                      "not_marked_completed": True},
                        status="ok",
                    )
                except Exception:
                    pass
        return len(recovered)

    except Exception as exc:
        print(f"Stale Result Recovery Error: {type(exc).__name__}")
        return 0



def update_expired_trades():

    now = get_now()

    try:

        with db_conn() as conn:

            cur = conn.cursor()

            cur.execute(

                """

                UPDATE trades

                SET status='PENDING_RESULT',

                    next_retry_time=COALESCE(next_retry_time, expiry_time),

                    updated_at=NOW()

                WHERE status='ACTIVE' AND expiry_time<=%s

                """,

                (now,),

            )

            count = cur.rowcount

            conn.commit()

            cur.close()

            return count

    except Exception as exc:

        print(f"Expired Trade Update Error: {exc}")

        return 0





def claim_next_pending_trade(now):

    try:

        with db_conn() as conn:

            cur = conn.cursor(cursor_factory=RealDictCursor)

            cur.execute(

                """

                SELECT * FROM trades

                WHERE status='PENDING_RESULT'

                  AND COALESCE(next_retry_time, expiry_time)<=%s

                ORDER BY id

                FOR UPDATE SKIP LOCKED

                LIMIT 1

                """,

                (now,),

            )

            trade = cur.fetchone()



            if not trade:

                conn.commit()

                cur.close()

                return None



            cur.execute(

                "UPDATE trades SET status='RESULT_PROCESSING', updated_at=NOW() WHERE id=%s AND status='PENDING_RESULT'",

                (trade["id"],),

            )

            conn.commit()

            cur.close()

            return dict(trade)

    except Exception as exc:

        print(f"Claim Result Error: {exc}")

        return None





# ============================================================

# RESULT VERIFICATION

# ============================================================



@trace_function("outcome.price_lookup")
def get_candle_at_time(symbol, target_time, api_key, field="open"):
    if field not in {"open", "high", "low", "close"}:
        _guardian_formula_trace("outcome.price_lookup", "requested_price_field_gate",
            inputs={"symbol": symbol, "field": field},
            decision={"accepted": False, "reason": "unsupported_price_field"}, symbol=symbol)
        return None

    if isinstance(target_time, (int, float)):
        target = datetime.fromtimestamp(target_time, BD_TZ)
        conversion = "unix_timestamp"
    elif isinstance(target_time, datetime):
        target = target_time if target_time.tzinfo else target_time.replace(tzinfo=BD_TZ)
        target = target.astimezone(BD_TZ)
        conversion = "datetime_timezone_normalization"
    else:
        _guardian_formula_trace("outcome.price_lookup", "target_time_type_gate",
            inputs={"symbol": symbol, "target_time_type": type(target_time).__name__},
            decision={"accepted": False, "reason": "unsupported_target_time_type"}, symbol=symbol)
        return None

    target = target.replace(second=0, microsecond=0)
    _guardian_formula_trace("outcome.price_lookup", "target_time_normalization",
        inputs={"target_time": target_time, "target_time_type": type(target_time).__name__},
        intermediates={"conversion": conversion, "timezone": "Asia/Dhaka"},
        outputs={"normalized_target_minute": target}, symbol=symbol)

    values = get_market_data_window(symbol, api_key, target, target + timedelta(minutes=1))
    if not values:
        _guardian_formula_trace("outcome.price_lookup", "price_candle_data_gate",
            inputs={"symbol": symbol, "target_minute": target, "field": field},
            decision={"found": False, "reason": "no_candle_data"}, symbol=symbol)
        return None

    sorted_values = _sort_values_chronologically(values)
    for candle in sorted_values:
        dt = _parse_candle_datetime(candle.get("datetime"))
        if dt and dt.replace(second=0, microsecond=0) == target:
            price = _safe_float(candle.get(field), None)
            _guardian_formula_trace("outcome.price_lookup", "exact_minute_price_extraction",
                inputs={"symbol": symbol, "target_minute": target, "field": field,
                        "candle_datetime": dt},
                outputs={"price": price},
                decision={"found": price is not None, "exact_minute_match": True},
                symbol=symbol)
            return price

    _guardian_formula_trace("outcome.price_lookup", "exact_minute_price_not_found",
        inputs={"symbol": symbol, "target_minute": target, "field": field,
                "available_candles": len(sorted_values)},
        decision={"found": False, "reason": "no_exact_minute_match"}, symbol=symbol)
    return None


def _mark_trade_retry(trade_id, retry_count, now):

    new_retry = retry_count + 1

    if new_retry >= RESULT_MAX_RETRIES:

        return False



    try:

        with db_conn() as conn:

            cur = conn.cursor()

            cur.execute(

                """

                UPDATE trades

                SET status='PENDING_RESULT', retry_count=%s, next_retry_time=%s, updated_at=NOW()

                WHERE id=%s AND status='RESULT_PROCESSING'

                """,

                (new_retry, now + timedelta(seconds=RESULT_RETRY_SECONDS), trade_id),

            )

            conn.commit()

            cur.close()

            return True

    except Exception as exc:

        print(f"Retry Update Error: {exc}")

        return False





def _mark_unavailable(trade_id):

    try:

        with db_conn() as conn:

            cur = conn.cursor()

            cur.execute(

                "UPDATE trades SET status='FAILED', result='UNAVAILABLE', updated_at=NOW() WHERE id=%s AND status='RESULT_PROCESSING'",

                (trade_id,),

            )

            conn.commit()

            cur.close()

    except Exception as exc:

        print(f"Unavailable Update Error: {exc}")





# ============================================================

# MARKET-SPECIFIC INDICATOR LEARNING

# ============================================================



def _guardian_outcome_transaction_trace(trace_id, trade_id, symbol, result,
                                        trade_side=None, learning_update_count=0,
                                        update_attempt_count=0, status="ok", reason=None):
    """Record committed outcome state without allowing Guardian to affect trading."""
    if not (GUARDIAN_OBSERVER_AVAILABLE and trace_id):
        return
    try:
        record_stage(
            trace_id=trace_id, component="outcome.transaction",
            operation="persist_outcome_and_learning",
            symbol=symbol, timeframe=TIMEFRAME, status=status,
            inputs={"trade_id": trade_id, "result": result, "trade_side": trade_side},
            outputs={"source_transaction_committed": status == "ok",
                     "learning_update_count": learning_update_count,
                     "learning_update_attempt_count": update_attempt_count},
            data_quality={"transaction_boundary": "after_source_db_commit",
                          "reason": reason},
        )
    except Exception:
        # Guardian trace failure must never alter an already committed trade.
        pass


def complete_trade_and_learn(trade_id, symbol, result, entry_price, indicator_opinions, trace_id=None):
    learning_updates = []
    trade_side = None
    try:
        with db_conn() as conn:
            cur = conn.cursor()
            cur.execute(
                """
                UPDATE trades
                SET status='COMPLETED', result=%s, entry_price=%s, updated_at=NOW()
                WHERE id=%s AND status='RESULT_PROCESSING'
                RETURNING side
                """,
                (result, entry_price, trade_id),
            )
            row = cur.fetchone()
            if row is None:
                conn.rollback()
                cur.close()
                return False

            trade_side = row[0]
            if result == "WIN":
                cur.execute("UPDATE trading_stats SET total_trades=total_trades+1, wins=wins+1")
            elif result == "LOSS":
                cur.execute("UPDATE trading_stats SET total_trades=total_trades+1, losses=losses+1")

            if result in {"WIN", "LOSS"}:
                for name, opinion in (indicator_opinions or {}).items():
                    if name not in DEFAULT_WEIGHTS or not isinstance(opinion, dict):
                        continue
                    signal = opinion.get("signal")
                    if signal not in {"BUY", "SELL"}:
                        continue
                    correct = signal == trade_side
                    delta = 0.03 if ((result == "WIN" and correct) or
                                     (result == "LOSS" and not correct)) else -0.03
                    cur.execute(
                        """
                        UPDATE indicator_weights
                        SET accuracy_factor=LEAST(GREATEST(accuracy_factor + %s, 0.50), 1.50)
                        WHERE symbol=%s AND name=%s
                        """,
                        (delta, symbol, name),
                    )
                    if cur.rowcount > 0:
                        learning_updates.append({
                            "indicator": name, "signal": signal,
                            "trade_side": trade_side, "correct": correct,
                            "accuracy_factor_delta": delta,
                            "rows_updated": cur.rowcount,
                        })
                    else:
                        learning_updates.append({
                            "indicator": name, "signal": signal,
                            "trade_side": trade_side, "correct": correct,
                            "accuracy_factor_delta": 0.0,
                            "rows_updated": 0,
                            "update_status": "no_matching_market_weight_row",
                        })

            conn.commit()
            cur.close()

        # This audit event is emitted only after the source DB commit succeeded.
        _guardian_outcome_transaction_trace(
            trace_id, trade_id, symbol, result, trade_side,
            learning_update_count=sum(int(item.get("rows_updated", 0)) for item in learning_updates),
            update_attempt_count=len(learning_updates), status="ok",
        )
        if GUARDIAN_OBSERVER_AVAILABLE and trace_id and learning_updates:
            try:
                record_stage(
                    trace_id=trace_id, component="learning.indicator_weights",
                    operation="apply_market_specific_accuracy_updates", symbol=symbol,
                    inputs={"trade_id": trade_id, "result": result, "trade_side": trade_side},
                    outputs={"updates": learning_updates, "update_attempt_count": len(learning_updates),
                             "rows_updated": sum(int(item.get("rows_updated", 0)) for item in learning_updates)},
                    data_quality={"market_scoped_updates": True,
                                  "source_transaction_committed": True},
                )
            except Exception:
                pass
        return True
    except Exception as exc:
        _guardian_outcome_transaction_trace(
            trace_id, trade_id, symbol, result, trade_side,
            learning_update_count=sum(int(item.get("rows_updated", 0)) for item in learning_updates),
            update_attempt_count=len(learning_updates), status="error",
            reason=type(exc).__name__,
        )
        print(f"Complete/Learn Transaction Error: {type(exc).__name__}")
        return False



def store_trade_message(trade_id, message_type, message):

    column = "entry_message" if message_type == "entry" else "result_message"

    if column not in {"entry_message", "result_message"}:

        return False

    try:

        with db_conn() as conn:

            cur = conn.cursor()

            cur.execute(f"UPDATE trades SET {column}=%s, updated_at=NOW() WHERE id=%s", (message, trade_id))

            conn.commit()

            cur.close()

            return True

    except Exception as exc:

        print(f"Message Store Error: {exc}")

        return False





def claim_message_delivery(trade_id, message_type, lease_minutes=10):
    """Atomically claim one pending Telegram delivery across all bot workers."""
    if message_type not in {"entry", "result"}:
        return False
    flag = "msg_sent" if message_type == "entry" else "result_sent"
    message_col = "entry_message" if message_type == "entry" else "result_message"
    claimed_col = "entry_delivery_claimed_at" if message_type == "entry" else "result_delivery_claimed_at"
    attempts_col = "entry_delivery_attempts" if message_type == "entry" else "result_delivery_attempts"
    try:
        with db_conn() as conn:
            cur = conn.cursor()
            sql = ("UPDATE trades SET " + claimed_col + "=NOW(), " + attempts_col + "=" + attempts_col + "+1, updated_at=NOW() "
                   "WHERE id=%s AND " + flag + "=FALSE AND " + message_col + " IS NOT NULL "
                   "AND (" + claimed_col + " IS NULL OR " + claimed_col + " < NOW() - make_interval(mins => %s)) RETURNING id")
            cur.execute(sql, (trade_id, lease_minutes))
            claimed = cur.fetchone() is not None
            conn.commit()
            cur.close()
            return claimed
    except Exception as exc:
        print(f"Message Claim Error: {type(exc).__name__}")
        return False


def release_message_delivery(trade_id, message_type):
    """Release a lease only after a definite provider rejection/failure."""
    if message_type not in {"entry", "result"}:
        return False
    claimed_col = "entry_delivery_claimed_at" if message_type == "entry" else "result_delivery_claimed_at"
    try:
        with db_conn() as conn:
            cur = conn.cursor()
            cur.execute("UPDATE trades SET " + claimed_col + "=NULL WHERE id=%s", (trade_id,))
            conn.commit()
            cur.close()
            return True
    except Exception as exc:
        print(f"Message Lease Release Error: {type(exc).__name__}")
        return False


def deliver_trade_message(trade_id, message_type, message, trace_id=None, trace_message_type=None):
    """Claim -> provider send -> persist acceptance; retain lease on uncertain outcome."""
    if not claim_message_delivery(trade_id, message_type):
        return False
    accepted = send_telegram_msg(message, trace_id=trace_id, trade_id=trade_id,
                                 message_type=trace_message_type or message_type)
    if accepted is None:
        # Ambiguous provider outcome: retain lease until it expires.
        return False
    if accepted is False:
        release_message_delivery(trade_id, message_type)
        return False
    # Keep the lease after provider acceptance if the DB flag write fails.
    # Telegram has no idempotency key: exactly-once delivery cannot be guaranteed.
    return mark_message_sent(trade_id, message_type)


def retry_unsent_messages():
    try:
        with db_conn() as conn:
            cur = conn.cursor(cursor_factory=RealDictCursor)
            cur.execute("SELECT id, msg_sent, result_sent, entry_message, result_message, final_decision_meta "
                        "FROM trades WHERE (msg_sent=FALSE AND entry_message IS NOT NULL) "
                        "OR (result_sent=FALSE AND result_message IS NOT NULL) ORDER BY id LIMIT 20")
            rows = cur.fetchall()
            cur.close()
    except Exception as exc:
        print(f"Message Retry Query Error: {type(exc).__name__}")
        return

    for row in rows:
        decision_meta = row.get("final_decision_meta") or {}
        if isinstance(decision_meta, str):
            try:
                decision_meta = json.loads(decision_meta)
            except (TypeError, ValueError):
                decision_meta = {}
        trace_id = decision_meta.get("guardian_trace_id") if isinstance(decision_meta, dict) else None
        if not row.get("msg_sent") and row.get("entry_message"):
            deliver_trade_message(row["id"], "entry", row["entry_message"], trace_id=trace_id, trace_message_type="entry_retry")
        if not row.get("result_sent") and row.get("result_message"):
            deliver_trade_message(row["id"], "result", row["result_message"], trace_id=trace_id, trace_message_type="result_retry")


def mark_message_sent(trade_id, message_type):

    if message_type not in {"entry", "result"}:
        return False

    column = "msg_sent" if message_type == "entry" else "result_sent"



    try:

        with db_conn() as conn:

            cur = conn.cursor()

            claimed_column = "entry_delivery_claimed_at" if message_type == "entry" else "result_delivery_claimed_at"
            cur.execute("UPDATE trades SET " + column + "=TRUE, " + claimed_column + "=NULL, updated_at=NOW() WHERE id=%s", (trade_id,))

            conn.commit()

            cur.close()

            return True

    except Exception as exc:

        print(f"Message Flag Error: {exc}")

        return False





# ============================================================

# RESULT CHECKER

# ============================================================



def check_result():

    update_expired_trades()



    while True:

        trade = claim_next_pending_trade(get_now())

        if not trade:

            break



        trade_id = trade["id"]

        symbol = trade["symbol"]

        side = trade["side"]

        start_time = trade["start_time"]

        expiry = trade["expiry_time"]

        retry_count = int(trade["retry_count"] or 0)



        entry_price = get_candle_at_time(symbol, start_time, RESULT_KEY_ENTRY, "open")

        exit_price = get_candle_at_time(symbol, expiry, RESULT_KEY_EXIT, "open")



        if entry_price is None or exit_price is None:

            if retry_count + 1 < RESULT_MAX_RETRIES:

                _mark_trade_retry(trade_id, retry_count, get_now())

            else:

                _mark_unavailable(trade_id)

                send_telegram_msg(

                    f"⚠️ RESULT UNAVAILABLE\n\nAsset: {symbol}\n"

                    f"Could not verify result after {RESULT_MAX_RETRIES} attempts."

                )

            continue



        if side == "BUY":
            result = "WIN" if exit_price > entry_price else "LOSS" if exit_price < entry_price else "DRAW"
        elif side == "SELL":
            result = "WIN" if exit_price < entry_price else "LOSS" if exit_price > entry_price else "DRAW"
        else:
            _mark_unavailable(trade_id)
            continue

        _decision_meta = trade.get("final_decision_meta") or {}
        if isinstance(_decision_meta, str):
            try:
                _decision_meta = json.loads(_decision_meta)
            except (TypeError, ValueError):
                _decision_meta = {}
        _trace_id = _decision_meta.get("guardian_trace_id")

        indicator_opinions = trade.get("indicator_opinions") or {}

        if isinstance(indicator_opinions, str):

            try:

                indicator_opinions = json.loads(indicator_opinions)

            except (TypeError, ValueError):

                indicator_opinions = {}



        if not complete_trade_and_learn(trade_id, symbol, result, entry_price, indicator_opinions, trace_id=_trace_id):

            continue



        # Record a verified outcome only after the source trading DB commit succeeds.
        if GUARDIAN_OBSERVER_AVAILABLE and _trace_id:
            record_stage(
                trace_id=_trace_id, component="outcome.verification",
                operation="twelve_data_expiry_open_comparison", symbol=symbol,
                timeframe=trade.get("timeframe", TIMEFRAME),
                inputs={"side": side, "timeframe": trade.get("timeframe", TIMEFRAME),
                        "entry_time": str(start_time), "expiry_time": str(expiry),
                        "entry_price": entry_price, "exit_price": exit_price,
                        "indicator_confidence": _decision_meta.get("indicator_confidence"),
                        "ml_status": _decision_meta.get("ml_status"),
                        "historical_evidence_status": _decision_meta.get("historical_evidence_status"),
                        "market_condition": _decision_meta.get("market_condition"),
                        "market_regime": _decision_meta.get("market_regime"),
                        "volatility_state": _decision_meta.get("volatility_state"),
                        "price_source": "Twelve Data candle open"},
                outputs={"result": result, "market_condition": _decision_meta.get("market_condition"),
                         "market_regime": _decision_meta.get("market_regime"),
                         "volatility_state": _decision_meta.get("volatility_state")},
                decision={"comparison": "BUY: exit>entry; SELL: exit<entry",
                          "draw_when_equal": True},
                data_quality={"entry_observed": True, "exit_observed": True,
                              "source_trade_commit_succeeded": True,
                              "platform_quote_mismatch_possible": True},
            )



        stats = get_stats()

        win_rate = stats["wins"] / stats["total_trades"] * 100 if stats["total_trades"] else 0.0

        result_emoji = {"WIN": "✅ WIN", "LOSS": "❌ LOSS", "DRAW": "➖ DRAW"}[result]



        msg = (

            "🏁 TRADE RESULT\n\n"

            f"📊 Asset: {symbol}\n"

            f"🏆 Result: {result_emoji}\n"

            f"🚀 Entry: {entry_price:.8f}\n"

            f"🕒 Entry Time: {start_time.astimezone(BD_TZ).strftime('%H:%M')}\n\n"

            f"🏁 Exit: {exit_price:.8f}\n"

            f"🕒 Expiry Time: {expiry.astimezone(BD_TZ).strftime('%H:%M')}\n"

            f"📈 Overall Win Rate: {win_rate:.1f}%"

        )



        store_trade_message(trade_id, "result", msg)

        deliver_trade_message(trade_id, "result", msg, trace_id=_trace_id)



        print(f"[{get_now().strftime('%H:%M:%S')}] Verified Result: {symbol} - {result_emoji}")





# ============================================================

# SCANNER

# ============================================================



def fetch_and_analyze_batch(symbols_chunk, api_key):

    batch = get_batch_market_data(symbols_chunk, api_key, outputsize=100)

    results = []



    for symbol in symbols_chunk:
        trace_id = new_signal_trace_id() if GUARDIAN_OBSERVER_AVAILABLE else None
        values = batch.get(symbol)
        if not values:
            if GUARDIAN_OBSERVER_AVAILABLE:
                record_stage(trace_id=trace_id, component="market_data.batch_response",
                             operation="symbol_missing_from_batch", symbol=symbol,
                             status="error", data_quality={"missing_symbol_data": True})
            continue
        if GUARDIAN_OBSERVER_AVAILABLE:
            record_stage(trace_id=trace_id, component="market_data.batch_response",
                         operation="symbol_candles_received", symbol=symbol,
                         inputs={"requested_candles": 100},
                         outputs={"received_candles": len(values), "fingerprint": data_fingerprint(values)},
                         data_quality={"has_values": True})
        ind = calculate_indicators(values, symbol, trace_id=trace_id)

        if not ind:
            if GUARDIAN_OBSERVER_AVAILABLE:
                record_stage(trace_id=trace_id, component="indicator_engine.validation",
                             operation="analysis_rejected", symbol=symbol,
                             inputs={"received_candles": len(values)},
                             outputs={"candidate": None},
                             decision={"reason": "A validation, candle-age or minimum-data gate returned no analysis; exact return gate still needs instrumentation."},
                             data_quality={"trace_completeness": "INCOMPLETE"})
            continue

        if ind["side"] not in {"BUY", "SELL"}:
            if GUARDIAN_OBSERVER_AVAILABLE:
                record_stage(trace_id=trace_id, component="indicator_engine.no_direction",
                             operation="no_directional_candidate", symbol=symbol,
                             outputs={"side": ind.get("side"), "confidence": ind.get("confidence"),
                                      "tradable": ind.get("tradable")},
                             decision={"reason": "No BUY/SELL directional candidate."})
            continue



        results.append({"symbol": symbol, **ind})



    return results





_last_scan_slot = None

_scan_lock = threading.Lock()





def _get_scan_slot(now):

    return now.strftime("%Y-%m-%d %H:%M")





@trace_function("signal.selection")
def _choose_best_signal(results):

    tradable = [x for x in results if x["tradable"]]

    if not tradable:
        _guardian_formula_trace("signal.selection", "no_tradable_candidate",
            inputs={"candidate_count": len(results)},
            decision={"selected": False, "reason": "no_candidate_passed_tradable_gate"})
        return None
    ranked = sorted(
        tradable,
        key=lambda x: (
            x["confidence"],
            x["directional_votes"][x["side"]],
            x["buy_score"] if x["side"] == "BUY" else x["sell_score"],
        ),
        reverse=True,
    )
    _guardian_formula_trace("signal.selection", "candidate_priority_ranking",
        inputs={"candidate_count": len(results), "tradable_count": len(tradable)},
        parameters={"sort_keys": ["confidence", "directional_votes_for_side", "side_score"],
                    "sort_direction": "descending"},
        intermediates={"ranked_candidates": [
            {"symbol": x.get("symbol"), "side": x.get("side"), "confidence": x.get("confidence"),
             "side_votes": x["directional_votes"][x["side"]],
             "side_score": x["buy_score"] if x["side"] == "BUY" else x["sell_score"]}
            for x in ranked[:50]]},
        outputs={"selected_symbol": ranked[0].get("symbol"), "selected_side": ranked[0].get("side")},
        decision={"selected": True, "ranked_candidate_count": len(ranked)})
    return ranked[0]





def _format_opinion_line(name, opinion):

    return f"{name.upper()}: {opinion.get('signal', 'HOLD')} ({opinion.get('reason', '')})"





@trace_function("signal.expiry")
def _choose_expiry(confidence, atr_pct, historical):

    """Historical evidence only nudges expiry conservatively -- it is

    never treated as a guaranteed outcome. Requires both a MODERATE/STRONG

    evidence_status AND an effective sample size past

    HISTORICAL_CONFIDENCE_MIN_SAMPLES before it is allowed to move

    anything, otherwise a thin sample cannot sway trade duration."""



    if atr_pct > 0.30:

        base = 5 if confidence < STRONG_CONFIDENCE else 7

    elif atr_pct > 0.10:

        base = 8 if confidence < STRONG_CONFIDENCE else 10

    else:

        base = 12 if confidence < STRONG_CONFIDENCE else 15



    base_before_historical = base
    historical_adjustment = "not_applied"
    if (
        historical.get("evidence_status") in {"MODERATE", "STRONG"}
        and historical.get("effective_sample_size", 0) >= HISTORICAL_CONFIDENCE_MIN_SAMPLES
    ):

        historical_rate = historical.get("recent_weighted_win_rate") or 0



        if historical_rate < 50:
            base = max(MIN_EXPIRY_MINUTES, base - 2)
            historical_adjustment = "minus_2_minutes_if_above_minimum"
        elif historical_rate >= 65:
            base = min(MAX_EXPIRY_MINUTES, base + 1)
            historical_adjustment = "plus_1_minute_if_below_maximum"
    final_expiry = int(max(MIN_EXPIRY_MINUTES, min(MAX_EXPIRY_MINUTES, base)))
    _guardian_formula_trace("signal.expiry", "volatility_and_historical_expiry_rules",
        inputs={"confidence": confidence, "atr_percent": atr_pct,
                "historical_evidence_status": historical.get("evidence_status"),
                "historical_win_rate": historical.get("recent_weighted_win_rate"),
                "historical_effective_sample_size": historical.get("effective_sample_size", 0)},
        parameters={"strong_confidence_threshold": STRONG_CONFIDENCE,
                    "minimum_expiry": MIN_EXPIRY_MINUTES, "maximum_expiry": MAX_EXPIRY_MINUTES,
                    "historical_minimum_ess": HISTORICAL_CONFIDENCE_MIN_SAMPLES},
        intermediates={"base_expiry_before_historical": base_before_historical,
                       "historical_adjustment": historical_adjustment,
                       "expiry_before_final_clamp": base},
        outputs={"expiry_minutes": final_expiry})
    return final_expiry





# ============================================================

# MAIN SCANNER

# ============================================================



def run_scanner():

    global _last_scan_slot



    signal_now = get_now()

    if not (0 <= signal_now.second <= 15):

        return



    slot = _get_scan_slot(signal_now)

    target_start = signal_now.replace(second=0, microsecond=0) + timedelta(minutes=1)



    with _scan_lock:

        if slot == _last_scan_slot:

            return

        _last_scan_slot = slot



    if has_active_trade():

        print(f"[{signal_now.strftime('%H:%M:%S')}] Active trade in progress. Scanning skipped.")

        return



    print(f"[{signal_now.strftime('%H:%M:%S')}] Scanning markets for independent indicator signals...")



    chunks = [SYMBOLS[i:i + 3] for i in range(0, len(SYMBOLS), 3)]

    all_results = []



    with ThreadPoolExecutor(max_workers=min(7, len(chunks))) as executor:

        futures = {

            executor.submit(fetch_and_analyze_batch, chunk, API_KEYS[i % len(API_KEYS)]): chunk

            for i, chunk in enumerate(chunks)

        }

        for future in as_completed(futures):

            try:

                result = future.result()

                if result:

                    all_results.extend(result)

            except Exception as exc:

                print(f"Thread Error: {exc}")



    if get_now() >= target_start:

        print("Signal deadline missed; no trade created.")

        return



    print(f"[{get_now().strftime('%H:%M:%S')}] Analyzed {len(all_results)} candidate symbols")

    if not all_results or has_active_trade():

        return



    candidates = sorted(

        [x for x in all_results if x["tradable"]],

        key=lambda x: (

            x["confidence"],

            x["directional_votes"][x["side"]],

            x["buy_score"] if x["side"] == "BUY" else x["sell_score"],

        ),

        reverse=True,

    )[:FINAL_CANDIDATE_COUNT]



    if not candidates:

        print("No signal passed independent-indicator agreement filters.")

        return



    evaluated = []

    for candidate in candidates:

        if get_now() >= target_start:

            print("Signal deadline missed during layered evaluation; no trade created.")

            return



        conf = round(float(candidate["confidence"]), 1)
        _trace_id = candidate.get("guardian_trace_id")
        historical = find_similar_historical_setups(

            symbol=candidate["symbol"],

            side=candidate["side"],

            features=candidate["setup_features"],

            start_time=target_start,

            timeframe=TIMEFRAME,
            _guardian_trace_id=_trace_id,
            _guardian_symbol=candidate["symbol"],
        )
        ml_result = ml_predict(candidate["symbol"], candidate["side"], candidate["setup_features"],
                               _guardian_trace_id=_trace_id, _guardian_symbol=candidate["symbol"])
        final = make_final_decision(candidate["side"], conf, historical, ml_result,
                                    _guardian_trace_id=_trace_id, _guardian_symbol=candidate["symbol"])
        if GUARDIAN_OBSERVER_AVAILABLE and _trace_id:
            record_stage(trace_id=_trace_id, component="evidence.historical",
                         operation="historical_similarity_pipeline", symbol=candidate["symbol"],
                         inputs={"setup_features": candidate["setup_features"], "as_of": str(target_start)},
                         outputs=historical, data_quality={"lookahead_guard": "start_time < current setup",
                                                   "trace_completeness": "INCOMPLETE",
                                                   "candidate_distance_rows_captured": False})
            record_stage(trace_id=_trace_id, component="evidence.ml",
                         operation="ml_predict", symbol=candidate["symbol"],
                         inputs={"side": candidate["side"], "features": candidate["setup_features"]},
                         outputs=ml_result, data_quality={"trace_completeness": "INCOMPLETE",
                                                      "model_logit_and_training_gradient_steps_captured": False})
            record_stage(trace_id=_trace_id, component="decision.final",
                         operation="make_final_decision", symbol=candidate["symbol"],
                         inputs={"side": candidate["side"], "indicator_confidence": conf,
                                 "historical": historical, "ml": ml_result},
                         outputs=final, decision={"final_decision": final.get("decision")})
        if final["decision"] == candidate["side"]:

            candidate = dict(candidate)

            candidate["historical"] = historical

            candidate["ml_result"] = ml_result

            candidate["final"] = final
            candidate["guardian_trace_id"] = _trace_id
            evaluated.append(candidate)



    if not evaluated:

        print("No candidate passed the layered final decision.")

        return



    best = max(evaluated, key=lambda x: x["final"]["combined_confidence"])

    if get_now() >= target_start:

        print("Signal deadline missed before trade creation; no trade created.")

        return



    conf = round(float(best["confidence"]), 1)

    historical = best["historical"]

    ml_result = best["ml_result"]

    final = best["final"]



    price = best["curr_p"]

    atr = best["atr_context"]["atr"]

    atr_pct = atr / price * 100.0 if (price > 0 and np.isfinite(atr)) else 0.0

    rec_time = _choose_expiry(final["combined_confidence"], atr_pct, historical,
                              _guardian_trace_id=_trace_id, _guardian_symbol=best["symbol"])

    start = target_start

    expiry = start + timedelta(minutes=rec_time)



    votes = best["directional_votes"]

    msg_lines = [

        f"🚨 {best['symbol']} → {best['side']}",

        f"Indicator Confidence: {conf:.1f}%",

        f"Independent Votes: BUY {votes['BUY']} | SELL {votes['SELL']} | HOLD {votes['HOLD']}",

        f"Entry Time: {start.strftime('%H:%M')}",

        f"Expiry: {rec_time} Min",

        "",

    ]

    for name, opinion in best["opinions"].items():

        msg_lines.append(_format_opinion_line(name, opinion))



    msg_lines.extend(["", "Market-Specific Indicator Scores:"])

    for name, weight in best["weights"].items():

        msg_lines.append(f"{name.upper()}: {weight:.2f}")



    msg_lines.extend([

        "",

        f"ATR Context: {best['atr_context']['state']} ({best['atr_context']['reason']})",

        "",

        f"📚 Historical Evidence: {historical['evidence_status']}",

        f"Relevant Trades: {historical['count']} (WIN {historical['wins']} / LOSS {historical['losses']})",

        f"Effective Sample Size: {historical['effective_sample_size']:.1f}",

    ])

    if historical.get("recent_weighted_win_rate") is not None:

        msg_lines.append(f"Recency-Weighted Win Rate: {historical['recent_weighted_win_rate']:.1f}%")

    else:

        msg_lines.append("Recency-Weighted Win Rate: Insufficient Data")



    msg_lines.extend(["", f"🤖 ML Prediction: {ml_result.get('status')}"])

    if ml_result.get("status") == "AVAILABLE":

        msg_lines.append(

            f"{best['side']}-side probability: {ml_result['probability']:.1f}% "

            f"(trained on {ml_result.get('training_samples', 0)} samples)"

        )

    else:

        msg_lines.append("No usable ML probability yet.")



    comps = final["components"]

    comp_str = ", ".join(

        f"{k}={v:.1f}%" if v is not None else f"{k}=n/a" for k, v in comps.items()

    )

    msg_lines.extend([

        "",

        f"🎯 Final Decision: {final['decision']} (combined confidence {final['combined_confidence']:.1f}%)",

        f"Components: {comp_str}",

        "",

        "⚠️ Indicator Confidence, Historical Evidence and ML Prediction are separate statistics.",

        "Historical setups are matched within the same market, timeframe and direction using setup feature similarity, weighted by recency.",

        "Place trade exactly at the start of the next minute (00s).",

    ])

    entry_message = "\n".join(msg_lines)



    trade = {

        "symbol": best["symbol"],

        "entry_price": None,

        "signal_price": price,

        "side": best["side"],

        "start_time": start,

        "expiry_time": expiry,

        "rec_time": rec_time,

        "timeframe": TIMEFRAME,

        "indicator_confidence": conf,

        "historical": historical,

        "ml_status": ml_result.get("status"),

        "ml_probability": ml_result.get("probability"),

        "final_decision_meta": {
            **final,
            "guardian_trace_id": best.get("guardian_trace_id"),
            "indicator_confidence": conf,
            "ml_status": ml_result.get("status"),
            "historical_evidence_status": historical.get("evidence_status"),
            "volatility_state": (best.get("atr_context") or {}).get("state", "UNKNOWN"),
            "market_condition": "ATR_VOLATILITY_" + str((best.get("atr_context") or {}).get("state", "UNKNOWN")),
            "market_regime": best.get("market_regime", "UNKNOWN"),
        },

        "indicators_status": {

            name: opinion["signal"] == best["side"] for name, opinion in best["opinions"].items()

        },

        "indicator_opinions": best["opinions"],

        "setup_features": best["setup_features"],

        "entry_message": entry_message,

    }



    saved_id = save_active_trade(trade)

    if not saved_id:
        return

    _trace_id = best.get("guardian_trace_id")
    if GUARDIAN_OBSERVER_AVAILABLE and _trace_id:
        record_stage(
            trace_id=_trace_id, component="signal.output",
            operation="trade_record_saved", symbol=best["symbol"],
            inputs={"side": best["side"], "entry_time": str(start), "expiry_time": str(expiry),
                    "entry_price_source": "signal candle close", "signal_price": price},
            outputs={"trade_id": saved_id, "signal_message_prepared": True},
            decision={"final_decision": final.get("decision"), "signal_created": True},
        )

    deliver_trade_message(saved_id, "entry", entry_message, trace_id=_trace_id)





# ============================================================

# MAIN

# ============================================================



if __name__ == "__main__":

    init_db()



    threading.Thread(target=run_web, daemon=True).start()



    print("Trading AI Bot is running with:")

    print("- Closed-candle analysis")

    print("- Next-minute signals")

    print("- Market-specific indicator learning")

    print("- Layered Historical Evidence (fast filter -> similarity -> top-N -> recency weighting)")

    print("- Market-specific ML Prediction (logistic regression, trained on strictly-past trades)")

    print("- Final Decision engine combining Indicator / Historical / ML evidence (BUY/SELL/NO_TRADE)")



    while True:

        try:

            recover_stale_result_processing()

            check_result()

            retry_unsent_messages()

            run_scanner()

            maybe_retrain_ml_models(get_now())

        except Exception as exc:

            print(f"System Error: {exc}")



        time.sleep(1)

# Guardian notification traces are observational and never affect signal decisions.
