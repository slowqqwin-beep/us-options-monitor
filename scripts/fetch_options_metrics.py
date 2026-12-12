#!/usr/bin/env python3
"""
美股期权微观结构与 Pozsar 货币管道监控 — v3.1 (Pozsar Schema) 自动采集脚本
============================================================================
1. 前五维（14 项期权微观结构指标，原 0–100 压力分口径冻结不变）
2. 独立第六维（Pozsar 影子银行货币管道 + SRF 常备回购哨兵，直连 FRED 官方 CSV）：
   - sofr_iorb: 银行准备金边界 = 近 5 日 (SOFR - IORB) * 100 中位数 (bp)
   - sofr99_tgcr: 交易商匹配账本挤兑 = 近 5 日 (SOFR99 - TGCRRATE) * 100 中位数 (bp)
   - cp_tbill: 私有影子货币逃逸 = (DCPF3M[备DCPN3M] - DTB3) * 100 (bp)，超过 10 天未更新标 auto_fred_stale
   - hy_oas: 信用兜底压倒流动性 = BAMLH0A0HYM2 * 100 (bp)
   - srf_usage: SRF 合计用量 = RPONTTLD ($B；当日无操作 `.` 记为 0.0，拉取失败记为 null)
3. 严格缺数契约：抓取失败字段输出显式 `null`（绝不拿旧 11/19 极值静默冒充实盘）。
"""
import argparse, csv, datetime as dt, io, json, math, os, re, statistics, urllib.error, urllib.parse, urllib.request
try:
    from zoneinfo import ZoneInfo
    NY_TZ = ZoneInfo("America/New_York")
except Exception:
    NY_TZ = dt.timezone(dt.timedelta(hours=-5))

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"
CBOE_CSV = {
    "vix": "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv",
    "vix9d": "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX9D_History.csv",
    "vix3m": "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX3M_History.csv",
    "vvix": "https://cdn.cboe.com/api/global/us_indices/daily_prices/VVIX_History.csv",
    "skew": "https://cdn.cboe.com/api/global/us_indices/daily_prices/SKEW_History.csv",
}
FRED_CSV = {
    "sofr": "https://fred.stlouisfed.org/graph/fredgraph.csv?id=SOFR",
    "iorb": "https://fred.stlouisfed.org/graph/fredgraph.csv?id=IORB",
    "sofr99": "https://fred.stlouisfed.org/graph/fredgraph.csv?id=SOFR99",
    "tgcr": "https://fred.stlouisfed.org/graph/fredgraph.csv?id=TGCRRATE",
    "dcpf3m": "https://fred.stlouisfed.org/graph/fredgraph.csv?id=DCPF3M",
    "dcpn3m": "https://fred.stlouisfed.org/graph/fredgraph.csv?id=DCPN3M",
    "dtb3": "https://fred.stlouisfed.org/graph/fredgraph.csv?id=DTB3",
    "hy_oas": "https://fred.stlouisfed.org/graph/fredgraph.csv?id=BAMLH0A0HYM2",
    "srf": "https://fred.stlouisfed.org/graph/fredgraph.csv?id=RPONTTLD",
}
NEUTRAL_ZERO = {
    "vixeq_vix": 2.50, "dspx": 30.0, "nvda": 165.0,
    "vix": 13.5, "vvix": 85.0, "vix_vxv": 0.86, "vix9d_vix": 0.88, "skew": 135.0,
    "eq_pc": 0.52, "total_pc": 0.78, "index_pc": 0.92,
    "gex": 0.0, "dealer_gamma": 0.0, "net_delta": 0.0,
    "sofr_iorb": 0.0, "sofr99_tgcr": 5.0, "cp_tbill": 15.0, "hy_oas": 300.0,
}

def get_text(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as r:
        return r.read().decode("utf-8", errors="replace")


FRED_API_BASE = "https://api.stlouisfed.org/fred/series/observations"
FRED_SERIES_IDS = {
    "sofr": "SOFR",
    "iorb": "IORB",
    "sofr99": "SOFR99",
    "tgcr": "TGCRRATE",
    "dcpf3m": "DCPF3M",
    "dcpn3m": "DCPN3M",
    "dtb3": "DTB3",
    "hy_oas": "BAMLH0A0HYM2",
    "srf": "RPONTTLD",
}
NYFED_RATE_SEARCH = "https://markets.newyorkfed.org/api/rates/secured/{ratetype}/search.json"
NYFED_REPO_SEARCH = "https://markets.newyorkfed.org/api/rp/results/search.json"
REQUEST_TIMEOUT = 10
HOST_FAIL_SKIP = 2


class HostGuard:
    def __init__(self):
        self.consecutive = {}
        self.skipped = set()

    def blocked(self, host):
        return host in self.skipped

    def ok(self, host):
        self.consecutive[host] = 0

    def fail(self, host):
        self.consecutive[host] = self.consecutive.get(host, 0) + 1
        if self.consecutive[host] >= HOST_FAIL_SKIP:
            self.skipped.add(host)


def _host_of(url):
    return urllib.parse.urlparse(url).hostname or ""


def _redact(text, secret):
    text = "" if text is None else str(text)
    if secret:
        text = text.replace(secret, "***")
    return text


def fetch_url(url, guard, secret=""):
    host = _host_of(url)
    if guard.blocked(host):
        raise RuntimeError(f"skipped host {host} after {HOST_FAIL_SKIP} consecutive failures")
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as r:
            body = r.read().decode("utf-8", errors="replace")
            status = getattr(r, "status", 200)
        guard.ok(host)
        return status, body
    except Exception as e:
        guard.fail(host)
        msg = _redact(f"{type(e).__name__}: {e}", secret)
        raise RuntimeError(msg) from None


def parse_fred_api_json(text, dot_as_zero=False):
    data = json.loads(text)
    out = {}
    for row in data.get("observations") or []:
        ds = norm_date(str(row.get("date") or ""))
        if not ds:
            continue
        raw_v = str(row.get("value") or "").strip()
        if not raw_v:
            continue
        if raw_v == ".":
            if dot_as_zero:
                out[ds] = 0.0
            continue
        try:
            v = float(raw_v)
            if math.isfinite(v):
                out[ds] = v
        except ValueError:
            continue
    return out


def parse_nyfed_rates(text, field):
    data = json.loads(text)
    out = {}
    for row in data.get("refRates") or []:
        ds = norm_date(str(row.get("effectiveDate") or ""))
        if not ds or field not in row or row.get(field) is None:
            continue
        try:
            v = float(row.get(field))
            if math.isfinite(v):
                out[ds] = v
        except (TypeError, ValueError):
            continue
    return out


def parse_nyfed_repo_srf(text):
    data = json.loads(text)
    ops = ((data.get("repo") or {}).get("operations")) or []
    out = {}
    for op in ops:
        if op.get("operationType") not in (None, "Repo"):
            continue
        if op.get("term") != "Overnight":
            continue
        ds = norm_date(str(op.get("operationDate") or ""))
        if not ds:
            continue
        try:
            accepted = float(op.get("totalAmtAccepted") or 0.0)
        except (TypeError, ValueError):
            continue
        out[ds] = out.get(ds, 0.0) + accepted / 1e9
    return {k: round(v, 3) for k, v in out.items()}


def _latest_date(series):
    return max(series) if series else None


def _log_series(name, channel, series=None, error=None):
    if error:
        print(f"[FRED] {name} channel={channel} error={error}")
    else:
        print(f"[FRED] {name} channel={channel} rows={len(series or {})} latest={_latest_date(series or {})}")


def load_pozsar_series(observation_start, observation_end=None):
    """Primary: FRED API. Backup: NY Fed. Last resort: fredgraph.csv once per series."""
    guard = HostGuard()
    api_key = os.environ.get("FRED_API_KEY", "").strip()
    fred_data = {}
    channels = {}
    errors = {}
    srf_obs_holder = {}  # SRF observations with "." kept as missing (used for the streak logic)
    end = observation_end or dt.datetime.now(NY_TZ).date().isoformat()

    def try_fred_api(fk):
        if not api_key:
            return None, "FRED_API_KEY is not set"
        params = {
            "series_id": FRED_SERIES_IDS[fk],
            "api_key": api_key,
            "file_type": "json",
            "observation_start": observation_start,
        }
        url = FRED_API_BASE + "?" + urllib.parse.urlencode(params)
        try:
            status, body = fetch_url(url, guard, secret=api_key)
            series = parse_fred_api_json(body, dot_as_zero=(fk == "srf"))
            if fk == "srf":
                srf_obs_holder["v"] = parse_fred_api_json(body, dot_as_zero=False)
            if not series:
                return None, f"fred_api http={status} parsed 0 rows"
            return series, None
        except Exception as e:
            return None, _redact(str(e), api_key)

    def try_nyfed(fk):
        if fk in ("sofr", "sofr99"):
            field = "percentRate" if fk == "sofr" else "percentPercentile99"
            url = NYFED_RATE_SEARCH.format(ratetype="sofr") + "?" + urllib.parse.urlencode({
                "startDate": observation_start, "endDate": end,
            })
        elif fk == "tgcr":
            field = "percentRate"
            url = NYFED_RATE_SEARCH.format(ratetype="tgcr") + "?" + urllib.parse.urlencode({
                "startDate": observation_start, "endDate": end,
            })
        elif fk == "srf":
            url = NYFED_REPO_SEARCH + "?" + urllib.parse.urlencode({
                "startDate": observation_start, "endDate": end, "operationTypes": "Repo",
            })
            field = None
        else:
            return None, "no New York Fed endpoint for this series"
        try:
            status, body = fetch_url(url, guard)
            if fk == "srf":
                series = parse_nyfed_repo_srf(body)
                srf_obs_holder["v"] = dict(series)
            else:
                series = parse_nyfed_rates(body, field)
            if not series:
                return None, f"nyfed http={status} parsed 0 rows"
            return series, None
        except Exception as e:
            return None, str(e)

    def try_fredgraph(fk):
        url = FRED_CSV[fk]
        try:
            status, body = fetch_url(url, guard)
            series = parse_fred_csv(body, dot_as_zero=(fk == "srf"))
            if fk == "srf":
                srf_obs_holder["v"] = parse_fred_csv(body, dot_as_zero=False)
            if not series:
                return None, f"fredgraph http={status} parsed 0 rows"
            return series, None
        except Exception as e:
            return None, str(e)

    for fk in FRED_SERIES_IDS:
        notes = []
        if fk == "srf":
            # SRF primary: NY Fed Repo API full accepted amount; FRED RPONTTLD fallback.
            series, err = try_nyfed(fk)
            if series:
                fred_data[fk] = series
                channels[fk] = "nyfed"
                _log_series(FRED_SERIES_IDS[fk], "nyfed", series)
                continue
            notes.append(f"nyfed: {err}")
        series, err = try_fred_api(fk)
        if series:
            fred_data[fk] = series
            channels[fk] = "fred_api"
            _log_series(FRED_SERIES_IDS[fk], "fred_api", series)
            continue
        notes.append(f"fred_api: {err}")

        series, err = try_nyfed(fk)
        if series:
            fred_data[fk] = series
            channels[fk] = "nyfed"
            _log_series(FRED_SERIES_IDS[fk], "nyfed", series)
            if notes:
                errors[FRED_SERIES_IDS[fk]] = "; ".join(notes)
            continue
        notes.append(f"nyfed: {err}")

        series, err = try_fredgraph(fk)
        if series:
            fred_data[fk] = series
            channels[fk] = "fredgraph"
            _log_series(FRED_SERIES_IDS[fk], "fredgraph", series)
            errors[FRED_SERIES_IDS[fk]] = "; ".join(notes)
            continue
        notes.append(f"fredgraph: {err}")
        fred_data[fk] = {}
        channels[fk] = "missing_null"
        msg = "; ".join(notes)
        errors[FRED_SERIES_IDS[fk]] = msg
        _log_series(FRED_SERIES_IDS[fk], "missing_null", error=msg)

    fred_data["srf_obs"] = (srf_obs_holder.get("v") or {}) if fred_data.get("srf") else {}
    return fred_data, channels, errors

def clamp01(x): return max(0.0, min(1.0, x))

def norm_date(s):
    s = (s or "").strip()
    if re.match(r"^\d{4}-\d{2}-\d{2}$", s): return s
    m = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{4})$", s)
    if m: return f"{m.group(3)}-{int(m.group(1)):02d}-{int(m.group(2)):02d}"
    return None

def parse_fred_csv(csv_text, dot_as_zero=False):
    out = {}
    for row in csv.reader(io.StringIO(csv_text)):
        if len(row) < 2: continue
        ds = norm_date(row[0])
        if not ds: continue
        raw_v = row[1].strip()
        if not raw_v: continue
        if raw_v == ".":
            if dot_as_zero: out[ds] = 0.0
            continue
        try:
            v = float(raw_v)
            if math.isfinite(v): out[ds] = v
        except ValueError:
            continue
    return out


_SERIES_ID_TO_KEY = {v: k for k, v in FRED_SERIES_IDS.items()}

def _series_key(series_id):
    return _SERIES_ID_TO_KEY.get(series_id, series_id)


def _keep_old_if_new_null(new, old):
    if isinstance(new, dict) and isinstance(old, dict):
        merged = dict(new)
        for k, ov in old.items():
            if k not in merged:
                merged[k] = ov
            else:
                merged[k] = _keep_old_if_new_null(merged[k], ov)
        return merged
    if new is None and old is not None:
        return old
    return new


PC_KEYS = ("eq_pc", "total_pc", "index_pc")


def synth_pc(vix):
    """VIX-based placeholder for put/call ratios on dates where no real CBOE reading was captured."""
    base_v = vix or 18.0
    return (
        round(max(0.45, min(1.05, 0.50 + max(0.0, base_v - 13.0) * 0.015)), 2),
        round(max(0.72, min(1.45, 0.78 + max(0.0, base_v - 13.0) * 0.020)), 2),
        round(max(0.88, min(1.50, 0.94 + max(0.0, base_v - 13.0) * 0.019)), 2),
    )


def _row_pc_is_real(row):
    """True when a stored history row holds put/call ratios scraped from CBOE rather than the VIX placeholder."""
    tag = row.get("pc_source")
    if tag is not None:
        return tag == "cboe_daily"
    # legacy rows (no tag): real if they differ from what the placeholder formula gives for that row's VIX
    met = row.get("metrics") or {}
    vals = tuple(met.get(k) for k in PC_KEYS)
    if any(v is None for v in vals):
        return False
    return vals != synth_pc(met.get("vix"))


def merge_history_preserving_values(path, new_hist, current_date=None):
    """Merge this run into the stored history.
    - current_date: written exactly as fetched. A failed fetch stays null and is never papered over
      with a value stored earlier the same day.
    - past dates: a field that is null in this run keeps its stored value, and real CBOE put/call
      readings are never overwritten by the VIX placeholder.
    """
    old_hist = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                ds = row.get("date")
                if ds:
                    old_hist[ds] = row
    merged = dict(old_hist)
    for ds, row in new_hist.items():
        if ds not in old_hist or ds == current_date:
            merged[ds] = row
            continue
        old = old_hist[ds]
        out = _keep_old_if_new_null(row, old)
        if _row_pc_is_real(old) and isinstance(out.get("metrics"), dict):
            for k in PC_KEYS:
                ov = (old.get("metrics") or {}).get(k)
                if ov is not None:
                    out["metrics"][k] = ov
            out["pc_source"] = "cboe_daily"
        merged[ds] = out
    return merged


STRESS_INDICATOR_WEIGHTS = {
    "vixeq_vix": 18 * 0.45,
    "dspx": 18 * 0.20,
    "nvda": 18 * 0.35,
    "vix": 24 * 0.55,
    "vvix": 24 * 0.45,
    "vix_vxv": 20 * 0.45,
    "vix9d_vix": 20 * 0.35,
    "skew": 20 * 0.20,
    "eq_pc": 16 * 0.35,
    "total_pc": 16 * 0.30,
    "index_pc": 16 * 0.35,
    "gex": 22 * 0.35,
    "dealer_gamma": 22 * 0.40,
    "net_delta": 22 * 0.25,
}


# SRF sentinel rule v2_c4_consec_non_me (human signoff 2026-12-12, replay receipt
# outputs/replay_srf/us_srf_replay_summary.json):
#   red = SRF_t > $10B AND SRF_{prev fed bday} > $10B AND both days outside
#         MONTH_END_WINDOW (last 2 fed bdays of month + first fed bday of next month).
# Evidence boundary: 318 fed business days (2025-09-01..2026-12-10) contain no true
# systemic crisis; replay proves high specificity only (0.79 red days/year, live_lag=0
# because the rule uses volume+calendar only, no next-day SOFR). Re-review the $10B
# baseline drift every year-end.
SRF_ALERT_THRESHOLD = 10.0
SRF_ALERT_LOOKBACK_BUSINESS_DAYS = 2
SRF_ALERT_MIN_DAYS_OVER = 2
SRF_ALERT_RULE_VERSION = "v2_c4_consec_non_me"

# Deterministic SIFMA / NY Fed Repo operation-day calendar, generated by rule so it
# never runs out and never depends on future trading-day sequences or the NYSE calendar.
# Observed rule: fixed holiday on Saturday -> closed preceding Friday; on Sunday ->
# closed following Monday. Includes Good Friday (bond market closed, no SRF operation).
# Verified 100% against the 318 real operation days 2025-09-01..2026-12-10.
_FED_HOLIDAY_CACHE = {}

def fed_reserve_bank_holidays(year):
    if year in _FED_HOLIDAY_CACHE:
        return _FED_HOLIDAY_CACHE[year]

    def nth_weekday(month, weekday, n):
        first = dt.date(year, month, 1)
        return first + dt.timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))

    def last_weekday(month, weekday):
        nxt = dt.date(year + 1, 1, 1) if month == 12 else dt.date(year, month + 1, 1)
        last = nxt - dt.timedelta(days=1)
        return last - dt.timedelta(days=(last.weekday() - weekday) % 7)

    def fixed(month, day, yr=None):
        d = dt.date(yr or year, month, day)
        if d.weekday() == 5:
            return d - dt.timedelta(days=1)
        if d.weekday() == 6:
            return d + dt.timedelta(days=1)
        return d

    def good_friday():
        # Anonymous Gregorian computus for Easter Sunday, minus 2 days.
        a, b, c = year % 19, year // 100, year % 100
        d_, e = b // 4, b % 4
        f = (b + 8) // 25
        g = (b - f + 1) // 3
        h = (19 * a + b - d_ - g + 15) % 30
        i, k = c // 4, c % 4
        l = (32 + 2 * e + 2 * i - h - k) % 7
        m_ = (a + 11 * h + 22 * l) // 451
        month = (h + l - 7 * m_ + 114) // 31
        day = (h + l - 7 * m_ + 114) % 31 + 1
        return dt.date(year, month, day) - dt.timedelta(days=2)

    days = [
        fixed(1, 1),            # New Year's Day
        nth_weekday(1, 0, 3),   # Birthday of Martin Luther King, Jr.
        nth_weekday(2, 0, 3),   # Washington's Birthday
        good_friday(),          # Good Friday (SIFMA closed)
        last_weekday(5, 0),     # Memorial Day
        fixed(6, 19),           # Juneteenth National Independence Day
        fixed(7, 4),            # Independence Day
        nth_weekday(9, 0, 1),   # Labor Day
        nth_weekday(10, 0, 2),  # Columbus Day
        fixed(11, 11),          # Veterans Day
        nth_weekday(11, 3, 4),  # Thanksgiving Day
        fixed(12, 25),          # Christmas Day
    ]
    days.append(fixed(1, 1, year + 1))  # next New Year observed Fri Dec 31 when Jan 1 is Sat
    out = {d.isoformat() for d in days if d is not None and d.year == year}
    _FED_HOLIDAY_CACHE[year] = out
    return out

def score_fn(raw_m):
    m = {k: (NEUTRAL_ZERO[k] if raw_m.get(k) is None else float(raw_m[k])) for k in NEUTRAL_ZERO}
    has_vix = raw_m.get("vix") is not None
    d1 = 18*(
        0.45*(0 if raw_m.get("vixeq_vix") is None else clamp01((2.5-m["vixeq_vix"])/1.2)) +
        0.20*(0 if raw_m.get("dspx") is None else (clamp01((42-m["dspx"])/15) if (has_vix and m["vix"]>22) else clamp01((m["dspx"]-30)/14))) +
        0.35*(0 if raw_m.get("nvda") is None else clamp01((165-m["nvda"])/40))
    )
    d2 = 24*(
        0.55*(0 if not has_vix else clamp01((m["vix"]-13.5)/22.5)) +
        0.45*(0 if raw_m.get("vvix") is None else clamp01((m["vvix"]-85)/55))
    )
    d3 = 20*(
        0.45*(0 if raw_m.get("vix_vxv") is None else clamp01((m["vix_vxv"]-0.86)/0.29)) +
        0.35*(0 if raw_m.get("vix9d_vix") is None else clamp01((m["vix9d_vix"]-0.88)/0.24)) +
        0.20*(0 if raw_m.get("skew") is None else (clamp01((158-m["skew"])/25) if (has_vix and m["vix"]>24) else clamp01((m["skew"]-135)/35)))
    )
    d4 = 16*(
        0.35*(0 if raw_m.get("eq_pc") is None else clamp01((m["eq_pc"]-0.52)/0.4)) +
        0.30*(0 if raw_m.get("total_pc") is None else clamp01((m["total_pc"]-0.78)/0.57)) +
        0.35*(0 if raw_m.get("index_pc") is None else clamp01((m["index_pc"]-0.92)/0.48))
    )
    d5 = 22*(
        0.35*(0 if raw_m.get("gex") is None else clamp01((30-m["gex"])/150)) +
        0.40*(0 if raw_m.get("dealer_gamma") is None else clamp01((3.5-m["dealer_gamma"])/13)) +
        0.25*(0 if raw_m.get("net_delta") is None else clamp01((30-m["net_delta"])/170))
    )
    pen = 5.5 if (has_vix and raw_m.get("vix_vxv") is not None and raw_m.get("dealer_gamma") is not None and m["vix"]>28 and m["vix_vxv"]>1 and m["dealer_gamma"]<0) else 0
    raw_score = max(0, min(100, round(d1+d2+d3+d4+d5+pen)))
    dim_sum = d1+d2+d3+d4+d5
    active_weight = 0.0
    missing = []
    for k, w in STRESS_INDICATOR_WEIGHTS.items():
        if raw_m.get(k) is None:
            missing.append(k)
        else:
            active_weight += w
    if not missing:
        # complete data: original frozen formula, untouched
        scaled = raw_score
        coverage = 100.0
    elif active_weight <= 0:
        scaled = None
        coverage = 0.0
    else:
        # same arithmetic as the dashboard: Math.round(dimSum / activeWeight * 100 + vannaPenalty)
        scaled = int(math.floor(dim_sum / active_weight * 100 + pen + 0.5))
        scaled = max(0, min(100, scaled))
        coverage = round(active_weight, 2)
    return {
        "stress_score": scaled,
        "stress_score_raw": raw_score,
        "stress_coverage": coverage,
        "stress_missing": missing,
    }

def lookup_asof_with_date(series_dict, d):
    if not series_dict: return None, None
    if d in series_dict: return series_dict[d], d
    prev_keys = [k for k in series_dict.keys() if k <= d]
    if not prev_keys: return None, None
    mk = max(prev_keys)
    return series_dict[mk], mk

def days_lag(d_ref, d_obs):
    if not d_ref or not d_obs: return 999
    return (dt.date.fromisoformat(d_ref) - dt.date.fromisoformat(d_obs)).days

def compute_pozsar_for_date(fred_data, d):
    vals = {"sofr_iorb": None, "sofr99_tgcr": None, "cp_tbill": None, "hy_oas": None}
    tags = {}
    obs_dates = {"sofr_iorb": None, "sofr99_tgcr": None, "cp_tbill": None, "hy_oas": None, "srf_usage": None}
    # 1. SOFR - IORB (5d median, bp)
    sofr_s, iorb_s = fred_data.get("sofr", {}), fred_data.get("iorb", {})
    if sofr_s and iorb_s:
        edays = sorted([k for k in sofr_s.keys() if k <= d])[-5:]
        sp = [(sofr_s[sd] - lookup_asof_with_date(iorb_s, sd)[0]) * 100.0 for sd in edays if lookup_asof_with_date(iorb_s, sd)[0] is not None]
        if sp:
            vals["sofr_iorb"] = round(float(statistics.median(sp)), 1)
            tags["sofr_iorb"] = "auto_fred_stale" if days_lag(d, edays[-1]) > 10 else "auto_fred"
            obs_dates["sofr_iorb"] = edays[-1]

    # 2. SOFR99 - TGCRRATE (5d median, bp)
    s99_s, tgcr_s = fred_data.get("sofr99", {}), fred_data.get("tgcr", {})
    if s99_s and tgcr_s:
        edays = sorted([k for k in s99_s.keys() if k <= d])[-5:]
        sp = [(s99_s[sd] - lookup_asof_with_date(tgcr_s, sd)[0]) * 100.0 for sd in edays if lookup_asof_with_date(tgcr_s, sd)[0] is not None]
        if sp:
            vals["sofr99_tgcr"] = round(float(statistics.median(sp)), 1)
            tags["sofr99_tgcr"] = "auto_fred_stale" if days_lag(d, edays[-1]) > 10 else "auto_fred"
            obs_dates["sofr99_tgcr"] = edays[-1]

    # 3. DCPF3M (fallback DCPN3M) - DTB3 (bp)
    cp_v, cp_d = lookup_asof_with_date(fred_data.get("dcpf3m", {}), d)
    if cp_v is None or days_lag(d, cp_d) > 14:
        alt_v, alt_d = lookup_asof_with_date(fred_data.get("dcpn3m", {}), d)
        if alt_v is not None and (cp_d is None or alt_d > cp_d):
            cp_v, cp_d = alt_v, alt_d
    tb_v, tb_d = lookup_asof_with_date(fred_data.get("dtb3", {}), d)
    if cp_v is not None and tb_v is not None:
        vals["cp_tbill"] = round((cp_v - tb_v) * 100.0, 1)
        tags["cp_tbill"] = "auto_fred_stale" if max(days_lag(d, cp_d), days_lag(d, tb_d)) > 10 else "auto_fred"
        obs_dates["cp_tbill"] = {"cp": cp_d, "tbill": tb_d}

    # 4. HY OAS (BAMLH0A0HYM2, bp)
    hy_v, hy_d = lookup_asof_with_date(fred_data.get("hy_oas", {}), d)
    if hy_v is not None:
        vals["hy_oas"] = round(hy_v * 100.0 if hy_v < 50.0 else hy_v, 1)
        tags["hy_oas"] = "auto_fred_stale" if days_lag(d, hy_d) > 10 else "auto_fred"
        obs_dates["hy_oas"] = hy_d

    # 5. SRF Sentinel (RPONTTLD, $B)
    srf_v, srf_d = lookup_asof_with_date(fred_data.get("srf", {}), d)
    srf_out = round(max(0.0, srf_v), 2) if (srf_v is not None and days_lag(d, srf_d) <= 14) else None
    if srf_out is not None:
        obs_dates["srf_usage"] = srf_d
    return vals, tags, srf_out, obs_dates


def is_fed_business_day(d):
    day = dt.date.fromisoformat(d) if isinstance(d, str) else d
    if day.weekday() >= 5:
        return False
    return day.isoformat() not in fed_reserve_bank_holidays(day.year)


def fed_business_days_in_month(year, month):
    if month == 12:
        nxt = dt.date(year + 1, 1, 1)
    else:
        nxt = dt.date(year, month + 1, 1)
    cur = dt.date(year, month, 1)
    out = []
    while cur < nxt:
        if is_fed_business_day(cur):
            out.append(cur.isoformat())
        cur += dt.timedelta(days=1)
    return out


def srf_series_for_alert(fred_data):
    """Series for the persistence check: real operation days only.
    A "." (no operation: holiday / market closed) is skipped instead of counted as a zero that breaks a streak."""
    obs = fred_data.get("srf_obs") or {}
    if obs:
        return dict(obs)
    return {d: v for d, v in (fred_data.get("srf") or {}).items() if is_fed_business_day(d)}


def is_in_month_end_window(d):
    """MONTH_END_WINDOW: last 2 fed bdays of the month + first fed bday of next month."""
    day = dt.date.fromisoformat(d) if isinstance(d, str) else d
    bdays = fed_business_days_in_month(day.year, day.month)
    if day.isoformat() in bdays[-2:]:
        return True
    py, pm = (day.year - 1, 12) if day.month == 1 else (day.year, day.month - 1)
    prev_bdays = fed_business_days_in_month(py, pm)
    return bool(bdays) and day.isoformat() == bdays[0] and prev_bdays[-1] < day.isoformat()


def is_month_end_window(d):
    return is_in_month_end_window(d)


def prev_fed_bday(d):
    day = dt.date.fromisoformat(d) if isinstance(d, str) else d
    cur = day - dt.timedelta(days=1)
    while not is_fed_business_day(cur):
        cur -= dt.timedelta(days=1)
    return cur.isoformat()


def srf_scope_from_channel(channel):
    return "NYFED_FULL_TOTAL_ACCEPTED" if channel == "nyfed" else "FRED_RPONTTLD_TREASURY_ONLY"


def srf_alert_asof(srf_series, asof, srf_scope=None):
    detail = {
        "threshold": SRF_ALERT_THRESHOLD,
        "days_over_in_lookback": 0,
        "lookback_days": SRF_ALERT_LOOKBACK_BUSINESS_DAYS,
        "consecutive_days": 0,
        "outside_window_days": 0,
        "latest_in_month_end_window": None,
        "prev_in_month_end_window": None,
        "consec_non_me_days": 0,
        "max_5d": None,
        "max_5d_date": None,
        "rule_version": SRF_ALERT_RULE_VERSION,
        "srf_scope": srf_scope,
        "baseline_review_note": "annual_review_for_10b_drift",
    }
    if not srf_series:
        return None, detail
    dates = sorted(k for k in srf_series if k <= asof and is_fed_business_day(k))
    if not dates:
        return None, detail
    latest = dates[-1]
    latest_val = srf_series[latest]
    detail["latest_in_month_end_window"] = is_in_month_end_window(latest)
    window5 = dates[-5:]
    max_d = max(window5, key=lambda k: srf_series[k])
    detail["max_5d"] = srf_series[max_d]
    detail["max_5d_date"] = max_d
    streak = []
    for k in reversed(dates):
        if srf_series[k] is not None and srf_series[k] > SRF_ALERT_THRESHOLD:
            streak.append(k)
        else:
            break
    streak = list(reversed(streak))
    detail["consecutive_days"] = len(streak)
    detail["outside_window_days"] = sum(1 for k in streak if not is_in_month_end_window(k))
    consec_non_me = 0
    for k in reversed(dates):
        if srf_series[k] is not None and srf_series[k] > SRF_ALERT_THRESHOLD and not is_in_month_end_window(k):
            consec_non_me += 1
        else:
            break
    detail["consec_non_me_days"] = consec_non_me
    recent = dates[-SRF_ALERT_LOOKBACK_BUSINESS_DAYS:]
    detail["days_over_in_lookback"] = sum(
        1 for k in recent if srf_series[k] is not None and srf_series[k] > SRF_ALERT_THRESHOLD)
    prev = prev_fed_bday(latest)
    detail["prev_in_month_end_window"] = is_in_month_end_window(prev)
    prev_val = srf_series.get(prev)
    if latest_val is None or prev_val is None:
        return None, detail  # Fail-Closed: missing input is unknown, never filled with 0
    alert = (
        latest_val > SRF_ALERT_THRESHOLD
        and prev_val > SRF_ALERT_THRESHOLD
        and not detail["latest_in_month_end_window"]
        and not detail["prev_in_month_end_window"]
    )
    return alert, detail


def eval_pozsar_regime(m, srf_usage, srf_stress_alert=None):
    reds = sum([
        m.get("sofr_iorb") is not None and m["sofr_iorb"] > 5.0,
        m.get("sofr99_tgcr") is not None and m["sofr99_tgcr"] > 25.0,
        m.get("cp_tbill") is not None and m["cp_tbill"] > 50.0,
        m.get("hy_oas") is not None and m["hy_oas"] > 420.0,
    ])
    warns = sum([
        m.get("sofr_iorb") is not None and 2.0 < m["sofr_iorb"] <= 5.0,
        m.get("sofr99_tgcr") is not None and 12.0 < m["sofr99_tgcr"] <= 25.0,
        m.get("cp_tbill") is not None and 25.0 < m["cp_tbill"] <= 50.0,
        m.get("hy_oas") is not None and 330.0 <= m["hy_oas"] <= 420.0,
    ])
    missing = sum(m.get(k) is None for k in ("sofr_iorb", "sofr99_tgcr", "cp_tbill", "hy_oas")) + (1 if srf_usage is None else 0)
    if srf_usage is not None and srf_usage > SRF_ALERT_THRESHOLD and srf_stress_alert is not True:
        warns += 1
    if reds >= 2 or srf_stress_alert is True: return "TIGHT"
    if missing >= 2: return "UNKNOWN"
    if reds == 1 or warns >= 2: return "NEUTRAL"
    return "LOOSE"

# Stage-3 buffer band, rule v1 (set after replaying VIX / VIX3M / VVIX daily closes from 2020):
#   enter = VIX > 28, or stress score >= 65, or (dealer gamma < -2.0 and VVIX >= 110),
#           or VIX/VXV >= 1.03, or VIX/VXV > 1.00 confirmed by at least one of
#           VIX > 24 / VVIX >= 108 / dealer gamma < -1.0 / stress score >= 55
#   hold  = stage 3 on the previous trading day, until VIX/VXV < 0.98 and VIX <= 26 and score < 58
# A missing reading can never confirm an exit.
STAGE3_RULE_VERSION = "v1_hysteresis"
STAGE3_VIX_ENTER = 28.0
STAGE3_SCORE_ENTER = 65
STAGE3_DEALER_GAMMA_ENTER = -2.0
STAGE3_VVIX_WITH_DEALER = 110.0
STAGE3_VXV_ENTER_ALONE = 1.03
STAGE3_VXV_INVERTED = 1.00
STAGE3_CONFIRM_VIX = 24.0
STAGE3_CONFIRM_VVIX = 108.0
STAGE3_CONFIRM_DEALER_GAMMA = -1.0
STAGE3_CONFIRM_SCORE = 55
STAGE3_EXIT_VXV = 0.98
STAGE3_EXIT_VIX = 26.0
STAGE3_EXIT_SCORE = 58


def _num_or_none(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)) else None


def stage3_eval(m, score, prev_active):
    """Stage-3 state for one day. m: metrics dict (None = missing); score: stress score or None;
    prev_active: the state on the previous trading day (anything but True counts as not in stage 3)."""
    m = m or {}
    vix, vvix = _num_or_none(m.get("vix")), _num_or_none(m.get("vvix"))
    vxv, dg = _num_or_none(m.get("vix_vxv")), _num_or_none(m.get("dealer_gamma"))
    sc = _num_or_none(score)
    confirm = (
        (vix is not None and vix > STAGE3_CONFIRM_VIX)
        or (vvix is not None and vvix >= STAGE3_CONFIRM_VVIX)
        or (dg is not None and dg < STAGE3_CONFIRM_DEALER_GAMMA)
        or (sc is not None and sc >= STAGE3_CONFIRM_SCORE)
    )
    inverted = vxv is not None and vxv > STAGE3_VXV_INVERTED
    entry = (
        (vix is not None and vix > STAGE3_VIX_ENTER)
        or (sc is not None and sc >= STAGE3_SCORE_ENTER)
        or (dg is not None and vvix is not None and dg < STAGE3_DEALER_GAMMA_ENTER and vvix >= STAGE3_VVIX_WITH_DEALER)
        or (vxv is not None and vxv >= STAGE3_VXV_ENTER_ALONE)
        or (inverted and confirm)
    )
    exit_ok = (
        vxv is not None and vix is not None and sc is not None
        and vxv < STAGE3_EXIT_VXV and vix <= STAGE3_EXIT_VIX and sc < STAGE3_EXIT_SCORE
    )
    held = (not entry) and prev_active is True and not exit_ok
    return {
        "active": bool(entry or held),
        "entry": bool(entry),
        "held": bool(held),
        "exit_ok": bool(exit_ok),
        "unconfirmed_inversion": bool(inverted and not entry),
    }


def stage3_legacy(m, score):
    """The stateless trigger used before the buffer band (kept for the replay comparison only)."""
    m = m or {}
    vix, vvix = _num_or_none(m.get("vix")), _num_or_none(m.get("vvix"))
    vxv, dg = _num_or_none(m.get("vix_vxv")), _num_or_none(m.get("dealer_gamma"))
    sc = _num_or_none(score)
    return bool(
        (vix is not None and vix > 28.0)
        or (vxv is not None and vxv > 1.00)
        or (dg is not None and vvix is not None and dg < -2.0 and vvix >= 110.0)
        or (sc is not None and sc >= 65)
    )


def apply_stage3_chain(hist):
    """Walk the stored history oldest -> newest and write stage3_active into every row.
    The oldest row is seeded with the state stored for it by an earlier run, so the chain does not
    shift when old rows drop out of the file. Returns {date: detail}."""
    details = {}
    prev = None
    for i, ds in enumerate(sorted(hist.keys())):
        row = hist[ds]
        if i == 0:
            prev = row.get("stage3_active") if isinstance(row.get("stage3_active"), bool) else False
        met = row.get("metrics") if isinstance(row.get("metrics"), dict) else {}
        ev = stage3_eval(met, row.get("stress_score"), prev)
        ev["prev_active"] = bool(prev)
        row["stage3_active"] = ev["active"]
        details[ds] = ev
        prev = ev["active"]
    return details


def calc_net_delta(dg, vix_v, v_vxv, v9_v):
    term_peak = max(v_vxv or 0.95, v9_v or 0.95)
    vp = max(0.0, (vix_v or 20.0) - 20.0) * 2.5 + max(0.0, term_peak - 0.98) * 90.0
    raw_nd = dg * 12.0 - vp * min(1.0, abs(dg) / 4.0) if dg < -0.5 else (dg * 11.0 if dg > 0.5 else dg * 12.0)
    return max(-150.0, min(150.0, round(raw_nd)))

def run_self_test():
    fred_mock = {
        "sofr": parse_fred_csv("observation_date,SOFR\n2026-12-03,3.93\n2026-12-04,3.91\n2026-12-07,3.92\n"),
        "iorb": parse_fred_csv("observation_date,IORB\n2026-12-01,3.90\n2026-12-07,3.90\n"),
        "sofr99": parse_fred_csv("observation_date,SOFR99\n2026-12-03,4.05\n2026-12-04,4.06\n2026-12-07,4.08\n"),
        "tgcr": parse_fred_csv("observation_date,TGCRRATE\n2026-12-03,3.90\n2026-12-04,3.90\n2026-12-07,3.90\n"),
        "dcpf3m": parse_fred_csv("observation_date,DCPF3M\n2026-12-07,4.18\n"),
        "dcpn3m": {},
        "dtb3": parse_fred_csv("observation_date,DTB3\n2026-12-07,3.90\n"),
        "hy_oas": parse_fred_csv("observation_date,BAMLH0A0HYM2\n2026-12-07,3.51\n"),
        "srf": parse_fred_csv("observation_date,RPONTTLD\n2026-12-04,.\n2026-12-07,0.00\n", dot_as_zero=True),
    }
    pz, tags, srf_v, _obs = compute_pozsar_for_date(fred_mock, "2026-12-07")
    assert pz == {"sofr_iorb": 2.0, "sofr99_tgcr": 16.0, "cp_tbill": 28.0, "hy_oas": 351.0}, f"Pozsar 核算异常: {pz}"
    assert srf_v == 0.0 and eval_pozsar_regime(pz, srf_v) == "NEUTRAL"
    base_14 = {
        "vixeq_vix": 1.60, "dspx": 37.2, "nvda": 146.0,
        "vix": 28.4, "vvix": 122.0, "vix_vxv": 1.05, "vix9d_vix": 1.03, "skew": 141.0,
        "eq_pc": 0.72, "total_pc": 1.05, "index_pc": 1.15,
        "gex": -100.5, "dealer_gamma": -7.3, "net_delta": -110.0,
    }
    full_sc = score_fn({**base_14, **pz})
    assert full_sc["stress_score"] == 71, full_sc
    assert full_sc["stress_score_raw"] == 71, full_sc
    assert full_sc["stress_coverage"] == 100, full_sc
    cut = dict(base_14)
    for k in ("gex", "dealer_gamma", "net_delta"):
        cut[k] = None
    cut_sc = score_fn({**cut, **pz})
    assert cut_sc["stress_score_raw"] == 47, cut_sc
    assert cut_sc["stress_coverage"] == 78, cut_sc
    assert cut_sc["stress_score"] == 60, cut_sc
    assert cut_sc["stress_missing"] == ["gex", "dealer_gamma", "net_delta"], cut_sc
    srf_t = {"2026-11-25": 0.0, "2026-11-27": 23.15, "2026-11-30": 41.668, "2026-12-01": 34.01, "2026-12-02": 2.6}
    assert srf_alert_asof(srf_t, "2026-11-27")[0] is False, "single day must stay yellow"
    assert srf_alert_asof(srf_t, "2026-11-30")[0] is False and srf_alert_asof(srf_t, "2026-12-01")[0] is False, "month-end window friction must not go red under C4"
    assert srf_alert_asof(srf_t, "2026-12-02")[0] is False, "no red once today's usage is back under the threshold"
    assert srf_alert_asof({"2026-02-13": 0.0, "2026-02-17": 30.5, "2026-02-18": 0.0}, "2026-02-17")[0] is False
    c4_t = {"2025-12-24": 0.0, "2025-12-26": 17.251, "2025-12-29": 25.95, "2025-12-30": 0.0}
    assert srf_alert_asof(c4_t, "2025-12-26")[0] is False, "first non-window day over $10B stays yellow"
    a4, d4 = srf_alert_asof(c4_t, "2025-12-29", "NYFED_FULL_TOTAL_ACCEPTED")
    assert a4 is True and d4["rule_version"] == "v2_c4_consec_non_me" and d4["threshold"] == 10.0
    assert d4["lookback_days"] == 2 and d4["days_over_in_lookback"] == 2 and d4["consec_non_me_days"] == 2
    assert d4["latest_in_month_end_window"] is False and d4["prev_in_month_end_window"] is False
    assert srf_alert_asof(c4_t, "2025-12-30")[0] is False, "S3: retreat day exits red immediately"
    assert srf_alert_asof({"2025-12-29": 25.95}, "2025-12-29")[0] is None, "missing prev day is Fail-Closed None"
    for d_out in ("2025-10-16", "2025-10-29", "2025-11-25", "2025-12-02", "2025-12-26", "2025-12-29", "2026-02-17", "2026-04-15"):
        assert is_in_month_end_window(d_out) is False, d_out
    for d_in in ("2025-10-31", "2025-11-03", "2025-11-26", "2025-11-28", "2025-12-01", "2025-12-31", "2026-01-02", "2026-11-27", "2026-11-30", "2026-12-01"):
        assert is_in_month_end_window(d_in) is True, d_in
    assert prev_fed_bday("2025-12-29") == "2025-12-26" and prev_fed_bday("2026-01-02") == "2025-12-31"
    assert eval_pozsar_regime(pz, 23.15, False) == "NEUTRAL" and eval_pozsar_regime(pz, 41.668, True) == "TIGHT"
    calm = {"vix": 22.0, "vvix": 100.8, "vix_vxv": 1.01, "dealer_gamma": 2.7}
    s3 = stage3_eval(calm, 38, False)
    assert s3["active"] is False and s3["unconfirmed_inversion"] is True, "an unconfirmed 1.01 must not trigger stage 3"
    assert stage3_legacy(calm, 38) is True
    assert stage3_eval({**calm, "vix": 24.6}, 41, False)["entry"] is True, "1.01 confirmed by VIX > 24"
    assert stage3_eval({**calm, "vix_vxv": 1.03}, 38, False)["entry"] is True, "1.03 enters on its own"
    s3 = stage3_eval({**calm, "vix_vxv": 1.0, "vix": 23.8}, 32, True)
    assert s3["active"] is True and s3["held"] is True and s3["entry"] is False
    assert stage3_eval({**calm, "vix_vxv": 0.97}, 31, True)["active"] is False, "exit once all three conditions clear"
    assert stage3_eval({**calm, "vix_vxv": 0.97, "vix": 26.5}, 31, True)["held"] is True
    assert stage3_eval({**calm, "vix_vxv": 0.97}, 58, True)["held"] is True
    assert stage3_eval({**calm, "vix_vxv": None}, 31, True)["held"] is True, "a missing reading never confirms an exit"
    assert stage3_eval({**calm, "vix_vxv": 0.97}, 31, False)["active"] is False
    chain = {
        "2026-11-16": {"stress_score": 32, "metrics": {"vix": 22.9, "vvix": 114.2, "vix_vxv": 1.0, "dealer_gamma": 2.6}},
        "2026-11-17": {"stress_score": 42, "metrics": {"vix": 25.5, "vvix": 121.3, "vix_vxv": 1.02, "dealer_gamma": 1.2}},
        "2026-11-27": {"stress_score": 32, "metrics": {"vix": 23.8, "vvix": 107.8, "vix_vxv": 1.0, "dealer_gamma": 3.3}},
        "2026-11-30": {"stress_score": 31, "metrics": {"vix": 22.0, "vvix": 100.9, "vix_vxv": 0.97, "dealer_gamma": 3.7}},
    }
    cd = apply_stage3_chain(chain)
    assert [chain[k]["stage3_active"] for k in sorted(chain)] == [False, True, True, False], chain
    assert cd["2026-11-27"]["held"] is True and cd["2026-11-27"]["prev_active"] is True
    assert apply_stage3_chain({k: dict(v) for k, v in chain.items() if k >= "2026-11-27"})["2026-11-27"]["active"] is True, "seed from stored state"
    print("[SELF-TEST] full", full_sc)
    print("[SELF-TEST] without dealer", cut_sc)
    return {
        "schema_version": "2.2_pozsar",
        "date": "2026-12-08",
        "as_of": "2026-12-08 交易日 (Pozsar 自检包)",
        "updated_at_utc": "2026-12-09T00:00:00Z",
        "stress_score": 71,
        "liquidity_regime": "NEUTRAL",
        "srf_usage": srf_v,
        "metrics": {**base_14, **pz},
        "prev_metrics": {**base_14, **pz},
        "history_30d": [{"date": "2026-12-08", "stress_score": 71, "vix": 28.4, "vix_vxv": 1.05, "gex": -100.5}],
        "sources": {**{k: "auto_cboe_yf" for k in base_14}, **tags},
    }


def run_srf_replay(start_date):
    end = dt.datetime.now(NY_TZ).date().isoformat()
    fred_data, channels, errors = load_pozsar_series(start_date, observation_end=end)
    srf = fred_data.get("srf") or {}
    sid = FRED_SERIES_IDS["srf"]
    print(f"[SRF-REPLAY] channel={channels.get('srf')} rows={len(srf)} start={start_date} end={end}")
    if errors.get(sid) and channels.get("srf") == "missing_null":
        print(f"[SRF-REPLAY] error={errors[sid]}")
    obs = srf_series_for_alert(fred_data)
    print(f"[SRF-REPLAY] rule={SRF_ALERT_RULE_VERSION} threshold={SRF_ALERT_THRESHOLD} "
          f"red=consec2_over_outside_month_end_window scope={srf_scope_from_channel(channels.get('srf'))}")
    print("date\tvalue\tin_month_end_window\tdays_over_in_lookback\tconsecutive_days\talert")
    for d in sorted(k for k in obs if k >= start_date):
        if obs[d] <= SRF_ALERT_THRESHOLD:
            continue
        alert, detail = srf_alert_asof(obs, d, srf_scope_from_channel(channels.get("srf")))
        print(f"{d}\t{obs[d]}\t{detail['latest_in_month_end_window']}\t{detail['days_over_in_lookback']}\t{detail['consecutive_days']}\t{alert}")


def run_stage3_replay(history_path):
    hist = {}
    with open(history_path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            row = json.loads(line)
            if row.get("date"):
                row.pop("stage3_active", None)  # replay from a clean seed
                hist[row["date"]] = row
    details = apply_stage3_chain(hist)
    print(f"[STAGE3-REPLAY] rule={STAGE3_RULE_VERSION} rows={len(hist)} file={history_path}")
    print("date\tvix\tvvix\tvix_vxv\tdealer_gamma\tscore\tlegacy\tnew\tentry\theld\tunconfirmed_inversion")
    for ds in sorted(hist):
        met = hist[ds].get("metrics") or {}
        ev = details[ds]
        print("\t".join(str(x) for x in (
            ds, met.get("vix"), met.get("vvix"), met.get("vix_vxv"), met.get("dealer_gamma"), hist[ds].get("stress_score"),
            stage3_legacy(met, hist[ds].get("stress_score")), ev["active"], ev["entry"], ev["held"], ev["unconfirmed_inversion"],
        )))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--out", default="data/latest_metrics.json")
    p.add_argument("--history", default="data/history_log.jsonl")
    p.add_argument("--dealer-overrides", default="data/dealer_overrides.json")
    p.add_argument("--self-test", action="store_true")
    p.add_argument("--srf-replay", metavar="START_DATE")
    p.add_argument("--stage3-replay", action="store_true")
    a = p.parse_args()

    if a.srf_replay:
        run_srf_replay(a.srf_replay)
        return

    if a.stage3_replay:
        run_stage3_replay(a.history)
        return

    if a.self_test:
        out_obj = run_self_test()
        os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
        json.dump(out_obj, open(a.out, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
        print("[OK] v3.1 Pozsar self-test passed:", out_obj["liquidity_regime"], out_obj["metrics"]["sofr99_tgcr"])
        return

    import yfinance as yf
    series = {}
    src_errors = {}

    def _src_fail(name, exc):
        msg = f"{type(exc).__name__}: {exc}"
        src_errors[name] = msg
        print(f"[SRC] {name} error={msg}")
    for k, sym in [("vix","^VIX"),("vix9d","^VIX9D"),("vix3m","^VIX3M"),("vvix","^VVIX"),("skew","^SKEW"),("dspx","^DSPX"),("vixeq","^VIXEQ"),("nvda","NVDA")]:
        series[k] = {}
        try:
            h = yf.Ticker(sym).history(period="3mo")
            if not h.empty and "Close" in h:
                for idx, val in h["Close"].dropna().items():
                    ds = idx.strftime("%Y-%m-%d")
                    if math.isfinite(float(val)) and float(val) > 0:
                        series[k][ds] = float(val)
        except Exception as e:
            _src_fail(f"yfinance:{sym}", e)
        print(f"[SRC] yfinance:{sym} rows={len(series[k])} latest={max(series[k]) if series[k] else None}")

    for k, u in CBOE_CSV.items():
        if len(series.get(k, {})) < 20:
            try:
                for r in csv.reader(io.StringIO(get_text(u))):
                    if len(r) < 2: continue
                    ds = norm_date(r[0])
                    if not ds: continue
                    try:
                        v = float(r[-1].strip())
                        if v > 0: series.setdefault(k, {})[ds] = v
                    except Exception:
                        continue
                print(f"[SRC] cboe_csv:{k} rows={len(series.get(k, {}))}")
            except Exception as e:
                _src_fail(f"cboe_csv:{k}", e)

    observation_start = (dt.datetime.now(NY_TZ).date() - dt.timedelta(days=90)).isoformat()
    fred_data, fred_channels, fred_errors = load_pozsar_series(observation_start)

    sqz_dg_hist = {}
    try:
        for row in csv.DictReader(io.StringIO(get_text("https://squeezemetrics.com/monitor/static/DIX.csv"))):
            ds = norm_date(row.get("date", ""))
            if not ds: continue
            try:
                sqz_dg_hist[ds] = round(max(-12.0, min(10.0, float(row["gex"]) / 1e9)), 1)
            except Exception:
                continue
    except Exception as e:
        _src_fail("squeezemetrics:DIX", e)
    print(f"[SRC] squeezemetrics:DIX rows={len(sqz_dg_hist)} latest={max(sqz_dg_hist) if sqz_dg_hist else None}")

    trade_dates = sorted(series.get("vix", {}).keys() or series.get("nvda", {}).keys())
    now = dt.datetime.now(dt.timezone.utc); ny_now = now.astimezone(NY_TZ)
    if not trade_dates:
        trade_dates = [ny_now.strftime("%Y-%m-%d")]
    recent_dates = trade_dates[-30:]
    last_trade_date = recent_dates[-1]

    live_pc = {}
    try:
        txt = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", get_text("https://www.cboe.com/markets/us/options/market-statistics/daily/"))).upper()
        for k, pat in [("total_pc",r"TOTAL PUT/CALL RATIO\s+([0-9]+\.[0-9]+)"),("index_pc",r"INDEX PUT/CALL RATIO\s+([0-9]+\.[0-9]+)"),("eq_pc",r"EQUITY PUT/CALL RATIO\s+([0-9]+\.[0-9]+)")]:
            mt = re.search(pat, txt)
            if mt: live_pc[k] = round(float(mt.group(1)), 2)
    except Exception as e:
        _src_fail("cboe_daily:put_call", e)
    print(f"[SRC] cboe_daily:put_call found={sorted(live_pc)}")
    if len(live_pc) < 3 and "cboe_daily:put_call" not in src_errors:
        src_errors["cboe_daily:put_call"] = f"only {len(live_pc)}/3 ratios found on the page"

    hist = {}
    latest_pozsar_tags = {}
    latest_pozsar_obs = {"sofr_iorb": None, "sofr99_tgcr": None, "cp_tbill": None, "hy_oas": None, "srf_usage": None}
    latest_srf = None
    latest_dealer_obs = None  # date of the SqueezeMetrics row actually used for the latest snapshot
    for d in recent_dates:
        vix_v = lookup_asof_with_date(series.get("vix"), d)[0]
        vvix_v = lookup_asof_with_date(series.get("vvix"), d)[0]
        skew_v = lookup_asof_with_date(series.get("skew"), d)[0]
        dspx_v = lookup_asof_with_date(series.get("dspx"), d)[0]
        nvda_v = lookup_asof_with_date(series.get("nvda"), d)[0]
        vixeq_raw = lookup_asof_with_date(series.get("vixeq"), d)[0]
        vix3m_raw = lookup_asof_with_date(series.get("vix3m"), d)[0]
        vix9d_raw = lookup_asof_with_date(series.get("vix9d"), d)[0]

        vix_r = round(vix_v, 1) if vix_v is not None else None
        vixeq_vix = round(vixeq_raw / vix_v, 2) if (vixeq_raw is not None and vix_v) else None
        vix_vxv = round(vix_v / vix3m_raw, 2) if (vix_v is not None and vix3m_raw) else None
        vix9d_vix = round(vix9d_raw / vix_v, 2) if (vix9d_raw is not None and vix_v) else None

        dg_v, dg_d = lookup_asof_with_date(sqz_dg_hist, d)
        gex_v = round(max(-130.0, min(130.0, dg_v * 13.5)), 1) if dg_v is not None else None
        nd_v = calc_net_delta(dg_v, vix_r, vix_vxv, vix9d_vix) if dg_v is not None else None

        if d == last_trade_date:
            eq_pc = live_pc.get("eq_pc")
            tot_pc = live_pc.get("total_pc")
            idx_pc = live_pc.get("index_pc")
        else:
            eq_pc, tot_pc, idx_pc = synth_pc(vix_r)

        pz_vals, pz_tags, srf_d, pz_obs = compute_pozsar_for_date(fred_data, d)
        if d == last_trade_date:
            latest_pozsar_tags = pz_tags
            latest_pozsar_obs = pz_obs
            latest_srf = srf_d
            latest_dealer_obs = dg_d

        dm = {
            "vixeq_vix": vixeq_vix,
            "dspx": round(dspx_v, 1) if dspx_v is not None else None,
            "nvda": round(nvda_v, 1) if nvda_v is not None else None,
            "vix": vix_r,
            "vvix": round(vvix_v, 1) if vvix_v is not None else None,
            "vix_vxv": vix_vxv,
            "vix9d_vix": vix9d_vix,
            "skew": round(skew_v, 1) if skew_v is not None else None,
            "eq_pc": eq_pc, "total_pc": tot_pc, "index_pc": idx_pc,
            "gex": gex_v, "dealer_gamma": dg_v, "net_delta": nd_v,
            **pz_vals,
        }
        sc = score_fn(dm)
        hist[d] = {
            "date": d,
            "srf_usage": srf_d,
            "stress_score": sc["stress_score"],
            "stress_score_raw": sc["stress_score_raw"],
            "stress_coverage": sc["stress_coverage"],
            "stress_missing": sc["stress_missing"],
            "pc_source": (("cboe_daily" if any(v is not None for v in (eq_pc, tot_pc, idx_pc)) else "missing")
                          if d == last_trade_date else "vix_formula"),
            "metrics": dm,
        }

    m = dict(hist[last_trade_date]["metrics"])
    src = {}
    for k in ("dspx", "nvda", "vix", "vvix", "skew"):
        src[k] = "auto_cboe_yf" if m[k] is not None else "missing_null"
    for k in ("vixeq_vix", "vix_vxv", "vix9d_vix"):
        src[k] = "auto_computed" if m[k] is not None else "missing_null"
    for k in ("eq_pc", "total_pc", "index_pc"):
        src[k] = "auto_cboe_daily" if m[k] is not None else "missing_null"
    for k in ("gex", "dealer_gamma"):
        src[k] = "auto_squeezemetrics" if m[k] is not None else "missing_null"
    src["net_delta"] = "estimated_gex_aligned" if m["net_delta"] is not None else "missing_null"
    for k in ("sofr_iorb", "sofr99_tgcr", "cp_tbill", "hy_oas"):
        src[k] = latest_pozsar_tags.get(k, "missing_null")

    if os.path.exists(a.dealer_overrides):
        ov = json.load(open(a.dealer_overrides, encoding="utf-8"))
        for k in ("gex", "dealer_gamma", "net_delta"):
            if isinstance(ov.get(k), (int, float)):
                m[k] = float(ov[k]); src[k] = "manual_institutional_override"

    sc = score_fn(m)
    sc_val = sc["stress_score"]
    srf_alert, srf_detail = srf_alert_asof(srf_series_for_alert(fred_data), last_trade_date, srf_scope_from_channel(fred_channels.get("srf")))
    liq_reg = eval_pozsar_regime(m, latest_srf, srf_alert)
    hist[last_trade_date] = {
        "date": last_trade_date,
        "srf_usage": latest_srf,
        "stress_score": sc_val,
        "stress_score_raw": sc["stress_score_raw"],
        "stress_coverage": sc["stress_coverage"],
        "stress_missing": sc["stress_missing"],
        "pc_source": hist[last_trade_date].get("pc_source"),
        "metrics": m,
    }

    sorted_days = sorted(hist.keys())
    prev_m = None
    for k in reversed(sorted_days):
        if k < last_trade_date:
            prev_m = hist[k].get("metrics"); break

    hist = merge_history_preserving_values(a.history, hist, current_date=last_trade_date)
    sorted_days = sorted(hist.keys())
    # keep every stored row's score consistent with the metrics it now holds
    for _ds, _row in hist.items():
        if isinstance(_row.get("metrics"), dict):
            _sc = score_fn(_row["metrics"])
            _row["stress_score"] = _sc["stress_score"]
            _row["stress_score_raw"] = _sc["stress_score_raw"]
            _row["stress_coverage"] = _sc["stress_coverage"]
            _row["stress_missing"] = _sc["stress_missing"]
    if last_trade_date in hist:
        m = dict(hist[last_trade_date].get("metrics") or m)
        latest_srf = hist[last_trade_date].get("srf_usage", latest_srf)
    sc = score_fn(m)
    sc_val = sc["stress_score"]
    if last_trade_date in hist:
        hist[last_trade_date]["stress_score"] = sc["stress_score"]
        hist[last_trade_date]["stress_score_raw"] = sc["stress_score_raw"]
        hist[last_trade_date]["stress_coverage"] = sc["stress_coverage"]
        hist[last_trade_date]["stress_missing"] = sc["stress_missing"]
        hist[last_trade_date]["metrics"] = m
        hist[last_trade_date]["srf_usage"] = latest_srf
    prev_m = None
    prev_day = None
    for k in reversed(sorted_days):
        if k < last_trade_date:
            prev_m = hist[k].get("metrics"); prev_day = k; break

    stage3_details = apply_stage3_chain(hist)
    s3 = stage3_details.get(last_trade_date) or {}
    stage3_state = {
        "rule_version": STAGE3_RULE_VERSION,
        "active": s3.get("active"),
        "entry": s3.get("entry"),
        "held": s3.get("held"),
        "exit_ok": s3.get("exit_ok"),
        "unconfirmed_inversion": s3.get("unconfirmed_inversion"),
        "prev_active": hist[prev_day].get("stage3_active") if prev_day else None,
        "prev_date": prev_day,
    }

    srf_alert, srf_detail = srf_alert_asof(srf_series_for_alert(fred_data), last_trade_date, srf_scope_from_channel(fred_channels.get("srf")))
    if latest_srf is None:
        srf_alert = None  # no SRF reading today -> persistence is unknown, never inferred from stored history
    liq_reg = eval_pozsar_regime(m, latest_srf, srf_alert)

    os.makedirs(os.path.dirname(os.path.abspath(a.history)), exist_ok=True)
    with open(a.history, "w", encoding="utf-8") as f:
        for k in sorted_days[-180:]:
            f.write(json.dumps(hist[k], ensure_ascii=False) + "\n")

    h30 = [
        {
            "date": k,
            "stress_score": hist[k]["stress_score"],
            "vix": hist[k]["metrics"]["vix"],
            "vix_vxv": hist[k]["metrics"]["vix_vxv"],
            "gex": hist[k]["metrics"]["gex"],
        }
        for k in sorted_days[-30:]
    ]

    ny_abbr = ny_now.tzname() or 'ET'
    as_of_display = f"{last_trade_date} 交易日 (抓取于 {ny_now.strftime('%m-%d %H:%M')} {ny_abbr})"
    out_obj = {
        "schema_version": "2.2_pozsar",
        "date": last_trade_date,
        "as_of": as_of_display,
        "updated_at_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "stress_score": sc_val,
        "stress_score_raw": sc["stress_score_raw"],
        "stress_coverage": sc["stress_coverage"],
        "stress_missing": sc["stress_missing"],
        "liquidity_regime": liq_reg,
        "srf_usage": latest_srf,
        "srf_stress_alert": srf_alert,
        "srf_detail": srf_detail,
        "metrics": m,
        "prev_metrics": prev_m,
        "history_30d": h30,
        "sources": src,
        "fetch_errors": {
            **{k: v for k, v in fred_errors.items() if fred_channels.get(_series_key(k)) == "missing_null"},
            **src_errors,
        },
        "fetch_warnings": {k: v for k, v in fred_errors.items() if fred_channels.get(_series_key(k)) != "missing_null"},
        "pozsar_channels": {FRED_SERIES_IDS[k]: v for k, v in fred_channels.items()},
        "pozsar_obs_dates": latest_pozsar_obs,
        "dealer_obs_date": latest_dealer_obs if src.get("dealer_gamma") == "auto_squeezemetrics" else None,
        "stage3_state": stage3_state,
    }
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    json.dump(out_obj, open(a.out, "w", encoding="utf-8"), ensure_ascii=False, indent=2)

if __name__ == "__main__":
    main()