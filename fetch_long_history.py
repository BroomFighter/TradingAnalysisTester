"""Download the longest free history for every symbol.

- Crypto H1: Binance, up to 200,000 candles (all available history).
- FX, metals, oil and indices H1: Dukascopy, 13 calendar years, monthly files.
  Files are cached under data/dukascopy_cache and reused on the next run.
- Stocks H1: Yahoo (about 730 days; the free limit for 1-hour bars).
- D1: Yahoo 10+ years for all symbols.

Gaps are kept as gaps. No candle is filled or invented.

Usage: .venv/Scripts/python.exe fetch_long_history.py [SYMBOL ...]
"""
from __future__ import annotations

import asyncio
import json
import sys
from datetime import date
from pathlib import Path

import httpx
import pandas as pd

from backend.config import load_config
from backend.data.dukascopy import (BASE, HEADERS, MAX_YEARS, decode_bi5,
                                   dukascopy_digits)
from backend.data.registry import DataRegistry
from backend.data.store import CandleStore
from backend.timeutil import now_utc

CACHE = Path("data/dukascopy_cache")


async def _download_one(client: httpx.AsyncClient, sem: asyncio.Semaphore,
                        url: str, path: Path, errors: list[str]) -> bytes | None:
    if path.exists() and path.stat().st_size > 0:
        return path.read_bytes()
    async with sem:
        for attempt in range(8):
            try:
                resp = await client.get(url, headers=HEADERS)
                if resp.status_code == 404:
                    return None
                if resp.status_code in {429, 503, 502, 504}:
                    await asyncio.sleep(min(30.0, 3.0 * (attempt + 1)))
                    continue
                if resp.status_code >= 400:
                    errors.append(f"{url}: HTTP {resp.status_code}")
                    await asyncio.sleep(3.0 + attempt)
                    continue
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(resp.content)
                return resp.content
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{url}: {type(exc).__name__}")
                await asyncio.sleep(min(20.0, 3.0 + attempt))
    errors.append(f"{url}: gave up after retries")
    return None


async def fetch_dukascopy_h1(spec, tf: str = "H1") -> tuple[pd.DataFrame, list[str]]:
    """Download from MAX_YEARS ago to the current month for one Dukascopy symbol."""
    now = now_utc()
    errors: list[str] = []
    months: list[date] = []
    cursor = date(now.year - MAX_YEARS, 1, 1)
    # Skip the current month: Dukascopy publishes it late or not at all. The
    # live source chain already supplies recent candles.
    end = date(now.year, now.month, 1) - pd.Timedelta(days=1)
    end = date(end.year, end.month, 1)
    while cursor <= end:
        months.append(cursor)
        cursor = date(cursor.year + (1 if cursor.month == 12 else 0),
                      1 if cursor.month == 12 else cursor.month + 1, 1)
    frames: list[pd.DataFrame] = []
    sem = asyncio.Semaphore(3)
    async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
        async def one(start: date):
            tag = f"{spec.name}_{start.year}_{start.month:02d}_{tf}.bi5"
            cache_path = CACHE / spec.name / tag
            url = (f"{BASE}/{spec.dukascopy}/{start.year}/{start.month - 1:02d}/"
                   "BID_candles_hour_1.bi5")
            raw = await _download_one(client, sem, url, cache_path, errors)
            if not raw:
                return None
            try:
                data = decode_bi5(raw, start, dukascopy_digits(spec), 3600,
                                  base=pd.Timestamp(start.year, start.month, 1, tz="UTC"))
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{spec.name} {start}: decode {exc}")
                return None
            return data
        results = await asyncio.gather(*(one(m) for m in reversed(months)))
    for df in results:
        if df is None or df.empty:
            continue
        frames.append(df)
    if not frames:
        return pd.DataFrame(), errors
    out = pd.concat(frames, ignore_index=True)
    out = out.drop_duplicates(subset=["time"], keep="last").sort_values("time")
    if tf == "H4":
        out = (out.set_index("time").resample("4h", label="left", closed="left", origin="epoch")
               .agg({"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"})
               .dropna(subset=["open", "high", "low", "close"]).reset_index())
    out = out[out["time"] + pd.Timedelta(minutes=60 if tf == "H1" else 240) <= pd.Timestamp(now)]
    return out.reset_index(drop=True), errors


async def main(names: list[str]) -> None:
    cfg = load_config()
    reg = DataRegistry(cfg)
    store: CandleStore = reg.store
    targets = [s.upper() for s in names] if names else list(cfg.symbols)
    try:
        for name in targets:
            if name not in cfg.symbols:
                print(name, "unknown symbol")
                continue
            spec = cfg.symbols[name]
            if spec.market == "crypto":
                limit = min(int(cfg.backtest.get("max_crypto_candles", 200000)), 200000)
                res = await reg.fetch_history(name, "H1", limit)
                print(f"{name} crypto fetch limit={limit} source={res.source} error={res.error}", flush=True)
            elif spec.dukascopy:
                df, errors = await fetch_dukascopy_h1(spec, "H1")
                if not df.empty:
                    # Rebuild from clean Dukascopy rows plus any newer live candles.
                    # This removes older stored flat weekend rows from a prior fetch.
                    old = store.load(name, "H1")
                    recent = old[old["time"] > df["time"].max()] if not old.empty else None
                    clean = pd.concat([df, recent], ignore_index=True) if recent is not None else df
                    clean = clean.drop_duplicates(subset=["time"], keep="last").sort_values("time")
                    store.replace(name, "H1", clean, "dukascopy+recent")
                    store.replace(name, "H4", store.resample(clean, "H4"), "resample:H1")
                print(f"{name} dukascopy rows={len(df)} errors={len(errors)} {errors[:2]}", flush=True)
            d1 = await reg.fetch_history(name, "D1", 10000)
            h1 = store.load(name, "H1")
            # Rebuild H4 from the full H1 series if it is not longer than H4.
            h4 = store.load(name, "H4")
            if not h1.empty and (h4.empty or len(h4) < len(h1) // 4 - 5):
                store.save(name, "H4", store.resample(h1, "H4"), "resample:H1")
            print(f"{name} stored H1={len(h1)} {str(h1['time'].iloc[0])[:16] if len(h1) else '-'}"
                  f"..{str(h1['time'].iloc[-1])[:16] if len(h1) else '-'} D1={len(store.load(name, 'D1'))}"
                  f" source={d1.source}", flush=True)
            # Keep a small progress record.
            (Path("data") / "history_fetch.json").write_text(
                json.dumps({"updated_at": now_utc().isoformat()}, indent=2), encoding="utf-8")
    finally:
        await reg.close()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
