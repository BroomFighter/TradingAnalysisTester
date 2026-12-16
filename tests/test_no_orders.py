"""Test 9: no order-placing call exists anywhere in the code."""
from __future__ import annotations

import re
from pathlib import Path

FORBIDDEN = [
    r"order_send", r"OrderSend", r"ordersend", r"place_order", r"submit_order",
    r"create_order", r"orderSend", r"new_order", r"/api/v3/order", r"/v2/orders",
    r"api/v1/orders", r"market_order", r"open_position\(",
]


def test_no_order_placing_code():
    root = Path(__file__).resolve().parent.parent
    offenders = []
    for path in root.rglob("*.py"):
        if any(part in {".venv", "node_modules", "tests", "__pycache__", "build", "dist"}
               for part in path.parts):
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        for pattern in FORBIDDEN:
            if re.search(pattern, text):
                offenders.append(f"{path.relative_to(root)}: {pattern}")
    assert not offenders, f"Order-placing code found: {offenders}"
