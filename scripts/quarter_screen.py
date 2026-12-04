"""Compare the trend of real quarterly observations, retaining coverage and gaps."""
import argparse
from datetime import date
import json
from pathlib import Path

import numpy as np
from aggregate import quarter_index, quarter_start
from match import load_history


def screenshot_profile(bars):
    return [float((bar["open"] + bar["close"]) / 2) if bar.get("reliable") else None
            for bar in bars]


def align_trend(target, observed):
    """Align against an observed suffix without inserting price observations."""
    if len(observed) < 2 or np.ptp(observed) == 0:
        return None
    observed = (observed - observed.min()) / np.ptp(observed)
    length, size = len(target), len(observed)
    costs = np.full((length + 1, size + 1), np.inf)
    costs[0, :] = 0
    repeat_cost = .03
    for i, level in enumerate(target, 1):
        distances = np.abs(observed - level)
        seed = distances + np.minimum(costs[i-1, :-1], costs[i-1, 1:] + repeat_cost)
        chain = np.cumsum(distances + repeat_cost)
        costs[i, 1:] = chain + np.minimum.accumulate(seed-chain)

    i, j = length, size
    first = j
    while i > 0:
        first = min(first, j)
        choices = (costs[i-1, j-1], costs[i-1, j]+repeat_cost, costs[i, j-1]+repeat_cost)
        step = min(range(3), key=choices.__getitem__)
        if step != 2:
            i -= 1
        if step != 1:
            j -= 1
    first -= 1
    if np.ptp(observed[first:]) == 0:
        return None
    return first, 100 * max(0, 1-float(costs[length, size])/length)


def screen(data, dates, prices, target, lower, cutoff, reference):
    partial_labels = set((data.get("aggregation") or {}).get("partial_groups", []))
    dates = [date.fromisoformat(label[:10]) for label in dates]
    quarters = [quarter_index(day) for day in dates]
    if any(b <= a for a, b in zip(quarters, quarters[1:])):
        raise ValueError("Expected increasing quarterly periods with one candle per quarter")
    size = sum(day <= cutoff for day in dates) if cutoff else len(dates)
    latest = dates[size-1] if size else None
    row = {"code": data["code"], "name": data.get("name") or data["code"],
           "market": data.get("market"), "source": data.get("source"),
           "available_quarter_bars": size, "latest_observed": latest.isoformat() if latest else None,
           "first_observed": dates[0].isoformat() if size else None,
           "has_missing_quarters": size > 1 and quarters[size-1] - quarters[0] + 1 > size,
           "reaches_reference_date": latest >= reference if latest and reference else None,
           "in_requested_range": latest >= lower if latest and lower else bool(latest)}
    mids = (prices[:size, 0] + prices[:size, 3]) / 2
    aligned = align_trend(target, mids)
    if not aligned:
        row["trend_status"] = "insufficient_trend"
        return row
    first, score = aligned
    labels = [day.isoformat() for day in dates[first:size]]
    actual_quarters = set(quarters[first:size])
    missing = [f"{i//4}-Q{i%4+1}" for i in range(quarters[first], quarters[size-1]+1)
               if i not in actual_quarters]
    row.update(trend_status="compared", trend_score=score, quarter_bar_dates=labels,
               missing_quarters=missing, trend_quarter_bars=len(labels),
               partial_quarter_bar_dates=[label for label in labels if label in partial_labels],
               fine_search={"window_from":quarter_start(quarters[first]).isoformat(), "end_to":labels[-1],
                            "periods":["m","w","d","60m"], "pace_check_periods":["30m","15m"]})
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("template", type=Path)
    parser.add_argument("histories", nargs="+", type=Path, help="Quarterly quote files or directories")
    parser.add_argument("--end-from", type=date.fromisoformat, help="Earliest expected observation, for tagging older trends")
    parser.add_argument("--end-to", type=date.fromisoformat, help="Latest permissible observed date")
    parser.add_argument("--as-of", type=date.fromisoformat, help="Expected observation date and data cutoff")
    parser.add_argument("--top", type=int, default=20)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    template = json.loads(args.template.read_text(encoding="utf-8-sig"))
    bars = template["bars"]
    if args.top < 1:
        parser.error("--top must be positive")
    centers = screenshot_profile(bars)
    profile = np.asarray(centers, dtype=float)
    visible = profile[np.isfinite(profile)]
    if len(visible) < 2 or np.ptp(visible) == 0:
        parser.error("Need at least two distinct readable observations to compare a trend")
    target = (visible - visible.min()) / np.ptp(visible)
    cutoff = min((d for d in (args.as_of, args.end_to) if d), default=None)
    if args.end_from and cutoff and args.end_from > cutoff:
        parser.error("--end-from must precede the data cutoff")

    best, errors, coverage = [], [], []
    for root in args.histories:
        if not root.exists():
            parser.error(f"History path does not exist: {root}")
        paths = sorted(root.rglob("*")) if root.is_dir() else [root]
        for path in paths:
            if not path.is_file() or not path.name.endswith((".json", ".json.gz", ".csv")):
                continue
            try:
                data, dates, prices = load_history(path)
                if data.get("frequency") != "q":
                    continue
                row = screen(data, dates, prices, target, args.end_from, cutoff, cutoff)
                row["history_file"] = str(path)
                coverage.append({k: row[k] for k in
                                 ("code", "name", "market", "source", "history_file", "latest_observed",
                                  "first_observed", "has_missing_quarters", "available_quarter_bars",
                                  "reaches_reference_date", "in_requested_range", "trend_status")})
                if row["trend_status"] == "compared":
                    best = sorted(best + [row], key=lambda x: -x["trend_score"])[:args.top]
            except (KeyError, IndexError, OSError, TypeError, ValueError) as exc:
                errors.append({"file": str(path), "error": str(exc)})
    report = {"image_sha256": template.get("image_sha256"), "original_slots": len(bars),
              "profile": centers, "quarterly_files": len(coverage),
              "comparison_mode": "observed_trend", "reference_date": cutoff.isoformat() if cutoff else None,
              "ranked_histories": sum(row["trend_status"]=="compared" for row in coverage),
              "coverage": coverage, "candidates": best, "errors": errors}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    print(f"{len(coverage)} quarterly histories, {report['ranked_histories']} compared trends, {len(errors)} errors")


if __name__ == "__main__":
    main()
