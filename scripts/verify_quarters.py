"""Compare every allowed period across the full intervals selected by quarter_screen."""
import argparse
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
import json
from pathlib import Path

from match import compare, load_history


PERIODS = ("m", "w", "d", "60m")
PACE_PERIODS = ("30m", "15m")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("template", type=Path)
    parser.add_argument("shortlist", type=Path, help="Quarterly shortlist from quarter_screen")
    parser.add_argument("histories", type=Path, nargs="+", help="Native fine-period quote files or directories")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--top", type=int, default=20)
    parser.add_argument("--period-hint", choices=PERIODS + PACE_PERIODS, help="Initial period guess, for reporting")
    parser.add_argument("--adjust-pace", action="store_true",
                        help="Also compare 30m and 15m when trends resemble but candle spacing differs")
    parser.add_argument("--end-from", default="", help="Apply only for a separately confirmed earliest end")
    parser.add_argument("--end-to", default="9999", help="Apply only for a separately confirmed latest end")
    args = parser.parse_args()
    template = json.loads(args.template.read_text(encoding="utf-8-sig"))
    coarse = json.loads(args.shortlist.read_text(encoding="utf-8-sig"))
    if template["image_sha256"] != coarse.get("image_sha256"):
        parser.error("The shortlist and template must refer to the same screenshot")
    if args.top < 1 or args.end_from > args.end_to:
        parser.error("Invalid top or end bounds")
    by_code = defaultdict(list)
    for row in coarse["candidates"]:
        by_code[row["code"]].append(row)
    if not by_code:
        parser.error("No selected quarter intervals; extend the quarter shortlist or verify a date anchor")

    periods = PERIODS + PACE_PERIODS if args.adjust_pace else PERIODS
    coverage = {period: Counter() for period in periods}
    paths, results, errors, checked = set(), {}, [], []
    for root in args.histories:
        if not root.exists():
            parser.error(f"History path does not exist: {root}")
        paths.update(path.resolve() for path in (root.rglob("*") if root.is_dir() else [root])
                     if path.is_file() and path.name.endswith((".json", ".json.gz", ".csv")))
    for path in sorted(paths):
        try:
            data, dates, prices = load_history(path)
            period = "60m" if data.get("frequency") == "1h" else data.get("frequency")
            if period not in coverage or data["code"] not in by_code:
                continue
            for selected in by_code[data["code"]]:
                if data.get("market") and selected.get("market") and data["market"] != selected["market"]:
                    continue
                interval = selected["fine_search"]
                left, right = interval["window_from"], interval["end_to"]
                right_limit = right + "~" if len(right) == 10 else right
                requested_limit = args.end_to + "~" if len(args.end_to) == 10 else args.end_to
                report_end = right if right_limit <= requested_limit else args.end_to
                if max(left, args.end_from) > report_end:
                    continue
                coverage[period]["file_intervals"] += 1
                observed = dates[bisect_left(dates, left):bisect_right(dates, min(right_limit, requested_limit))]
                checked.append({"code": data["code"], "market": selected.get("market") or data.get("market"),
                                "period": period, "quarter_interval": [left, right], "bars": len(observed),
                                "observed_from": observed[0] if observed else None,
                                "observed_through": observed[-1] if observed else None,
                                "source": data.get("source")})
                match = compare(template, data, dates, prices, max(left, args.end_from),
                                report_end, 0, window_from=left, full_template=True)
                if not match:
                    continue
                coverage[period]["scored_file_intervals"] += 1
                match.update(frequency=period, market=selected.get("market") or data.get("market"), history_file=str(path),
                             quarter_interval=[left, right], trend_score=selected.get("trend_score"))
                key = data.get("market") or selected.get("market"), data["code"], period, left, right
                if key not in results or match["score"] > results[key]["score"]:
                    results[key] = match
        except (KeyError, IndexError, OSError, TypeError, ValueError) as exc:
            errors.append({"file": str(path), "error": str(exc)})

    best = sorted(results.values(), key=lambda row:-row["score"])
    by_period = {period: next((row for row in best if row["frequency"] == period), None)
                 for period in periods}
    best_by_code = {}
    for row in best:
        best_by_code.setdefault((row["market"], row["code"]), row)
    report = {"image_sha256": template["image_sha256"], "period_hint": args.period_hint,
              "leading_period": best[0]["frequency"] if best else None,
              "period_evidence": "requires_confirmation", "pace_adjustment": args.adjust_pace,
              "coverage": coverage, "checked_intervals": checked, "best_by_period": by_period,
              "candidates": list(best_by_code.values())[:args.top], "errors": errors}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    print(f"{len(results)} scored windows by symbol, period and quarter interval")


if __name__ == "__main__":
    main()
