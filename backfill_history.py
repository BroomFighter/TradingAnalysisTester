"""Download the longest history the free sources allow.

- Crypto H1: Binance paginates 5+ years (50,000 H1 candles is about 5.7 years).
- Daily D1: Yahoo range 10y returns true daily candles (about 10 years).
- FX, metals, indices and stocks H1: Yahoo refuses 1-hour data older than
  730 days. For 5+ years of H1 on those symbols, connect MT5 or import a
  SYMBOL_H1.csv archive into data/import/.

Usage: .venv/Scripts/python.exe backfill_history.py [SYMBOL ...]
"""
from __future__ import annotations

import asyncio
import sys

from backend.config import load_config
from backend.data.registry import DataRegistry


async def main(symbols: list[str]) -> None:
    cfg = load_config()
    registry = DataRegistry(cfg)
    names = [s.upper() for s in symbols] if symbols else list(cfg.symbols)
    try:
        for name in names:
            if name not in cfg.symbols:
                print(name, "unknown symbol")
                continue
            spec = cfg.symbols[name]
            if spec.market == "crypto":
                res = await registry.fetch_history(name, "H1", 50000)
                h1 = registry.store.load(name, "H1")
                if not h1.empty:
                    registry.store.save(name, "H4",
                                        registry.store.resample(h1, "H4"), res.source or "resample:H1")
                print(f"{name} H1 rows={len(h1)} source={res.source} "
                      f"first={h1['time'].min() if len(h1) else None} error={res.error}")
            d1 = await registry.fetch_history(name, "D1", 10000)
            daily = registry.store.load(name, "D1")
            print(f"{name} D1 rows={len(daily)} source={d1.source} "
                  f"first={daily['time'].min() if len(daily) else None} error={d1.error}")
    finally:
        await registry.close()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
