"""Find inclusive matcher boundaries for an earlier block of real candle closes."""
import argparse
from bisect import bisect_left
from datetime import datetime
import json
from pathlib import Path

from match import load_history


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("history", type=Path, help="Reference history in the intended market and period")
    parser.add_argument("--before", required=True, help="Exclusive ISO date or timestamp")
    parser.add_argument("--bars", required=True, type=int, help="Number of earlier right-edge candles")
    args = parser.parse_args()
    if args.bars < 1:
        parser.error("--bars must be positive")

    try:
        data, dates, _ = load_history(args.history)
        if not data.get("frequency"):
            raise ValueError("Reference history must identify its candle period")
        timestamps = [datetime.fromisoformat(label) for label in dates]
        if timestamps != sorted(set(timestamps)):
            raise ValueError("Reference candles must have unique, increasing timestamps")
        boundary = bisect_left(timestamps, datetime.fromisoformat(args.before))
    except (KeyError, IndexError, OSError, TypeError, ValueError) as exc:
        parser.error(str(exc))

    selected = dates[max(0, boundary - args.bars):boundary]
    result = {
        "frequency": data["frequency"],
        "before": args.before,
        "requested_bars": args.bars,
        "actual_bars": len(selected),
        "end_from": selected[0] if selected else None,
        "end_to": selected[-1] if selected else None,
    }
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
