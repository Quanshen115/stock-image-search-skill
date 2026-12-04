"""Aggregate actual OHLC bars. Drop groups without all expected input bars."""
import argparse
from collections import defaultdict
from datetime import date, datetime, timedelta
import json
import math
from pathlib import Path
import re

from match import load_history


def minutes(frequency):
    match = re.fullmatch(r"([1-9][0-9]*)([mh])", frequency)
    if not match:
        raise ValueError(f"Unsupported intraday frequency: {frequency}")
    number, unit = match.groups()
    return int(number) * (60 if unit == "h" else 1)


def timestamp(day, minute):
    return f"{day.isoformat()}T{minute // 60:02d}:{minute % 60:02d}"


def quarter_index(day):
    return day.year * 4 + (day.month - 1) // 3


def quarter_start(index):
    year, offset = divmod(index, 4)
    return date(year, 3 * offset + 1, 1)


def daily_key(day, target):
    if target == "m":
        return day.year, day.month
    if target == "q":
        return quarter_index(day)
    year, week, _ = day.isocalendar()
    return year, week


def load_calendar(calendar_file):
    labels = json.loads(calendar_file.read_text(encoding="utf-8-sig"))
    if not isinstance(labels, list) or not all(isinstance(label, str) for label in labels):
        raise ValueError("Calendar must be a JSON array of ISO trading dates")
    days = [date.fromisoformat(label) for label in labels]
    if days != sorted(set(days)) or any(day.isoformat() != label for day, label in zip(days, labels)):
        raise ValueError("Calendar must contain sorted, unique YYYY-MM-DD trading dates")
    return days


def intraday_groups(dates, source_minutes, target, regular_cn, calendar):
    if not regular_cn:
        raise ValueError("Intraday aggregation requires explicit --cn-regular confirmation")
    clock = [datetime.fromisoformat(value) for value in dates]
    sessions = ((9 * 60 + 30, 11 * 60 + 30), (13 * 60, 15 * 60))
    if 120 % source_minutes:
        raise ValueError("Source interval must divide each 120-minute session")
    allowed_ends = {end for left, right in sessions
                    for end in range(left + source_minutes, right + 1, source_minutes)}
    if any(value.tzinfo is not None or value.second or value.microsecond or
           value.hour * 60 + value.minute not in allowed_ends for value in clock):
        raise ValueError("Expected regular mainland session bars with local close-time labels")
    if target == "d":
        target_minutes = 120
    else:
        target_minutes = minutes(target)
        if target_minutes <= source_minutes or target_minutes % source_minutes or 120 % target_minutes:
            raise ValueError("Target must be a larger whole multiple that divides one trading session")
    observed_days = {value.date() for value in clock}
    if calendar is not None and not observed_days.issubset(calendar):
        raise ValueError("Trading calendar must cover all source dates")
    for day in calendar if calendar is not None else sorted(observed_days):
        slots = []
        for left, right in sessions:
            for begin in range(left, right, target_minutes):
                slots.append([timestamp(day, end) for end in
                              range(begin + source_minutes, begin + target_minutes + 1, source_minutes)])
        if target == "d":
            yield str(day), [stamp for session in slots for stamp in session]
        else:
            for slot in slots:
                yield slot[-1], slot


def daily_groups(dates, target, calendar):
    if target not in ("w", "m", "q") or calendar is None:
        raise ValueError("Daily input needs --calendar and a weekly, monthly or quarterly target")
    calendar_labels = {day.isoformat() for day in calendar}
    if not set(dates).issubset(calendar_labels):
        raise ValueError("Trading calendar must cover all source dates")
    groups = defaultdict(list)
    for day in calendar:
        groups[daily_key(day, target)].append(day.isoformat())
    for labels in groups.values():
        yield labels[-1], labels


def quarterly_groups(dates, target):
    if target not in ("h", "y"):
        raise ValueError("Quarterly input can aggregate to a half-year or year")
    size = 2 if target == "h" else 4
    by_quarter = {quarter_index(date.fromisoformat(label)): label for label in dates}
    if len(by_quarter) != len(dates):
        raise ValueError("Expected one bar per calendar quarter")
    first, last = min(by_quarter), max(by_quarter)
    for start in range(first - first % size, last + 1, size):
        slots = range(max(start, first), min(start + size, last + 1))
        missing = [i for i in slots if i not in by_quarter]
        if missing:
            yield (quarter_start(start + size) - timedelta(days=1)).isoformat(), [], False
        else:
            labels = [by_quarter[i] for i in slots]
            yield labels[-1], labels, len(labels) < size


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("history", type=Path, help="One standard JSON, JSON.GZ or CSV history")
    parser.add_argument("--to", required=True, choices=["15m", "30m", "60m", "120m", "d", "w", "m", "q", "h", "y"])
    parser.add_argument("--cn-regular", action="store_true", help="Input uses local mainland regular-session close times")
    parser.add_argument("--calendar", type=Path, help="Complete trading dates for the requested range")
    parser.add_argument("--as-of", type=date.fromisoformat,
                        help="Cut off the daily or quarterly input on this date")
    parser.add_argument("--out", required=True, type=Path, help="Separate output JSON path")
    args = parser.parse_args()
    if args.history.resolve() == args.out.resolve() or args.out.suffix.lower() != ".json":
        parser.error("Output must be a separate JSON file")
    data, dates, bars = load_history(args.history, preserve_missing_volume=True)
    source = data.get("frequency") or ""
    if not dates:
        parser.error("No valid source bars")
    try:
        calendar = load_calendar(args.calendar) if args.calendar else None
        if args.as_of and source not in ("d", "q"):
            raise ValueError("--as-of here requires daily or quarterly input")
        cutoff = args.as_of.isoformat() if args.as_of else "9999-12-31"
        by_date = {label: bar for label, bar in zip(dates, bars) if label <= cutoff or source not in ("d", "q")}
        if not by_date:
            raise ValueError("No source bars through --as-of")
        partial_source = set((data.get("aggregation") or {}).get("partial_groups", []))
        suspended = set()
        if source == "d":
            fields = data.get("fields") or []
            if "tradestatus" in fields:
                status_index = fields.index("tradestatus")
                date_index = fields.index("date")
                suspended = {str(row[date_index]) for row in data["rows"]
                             if len(row) > status_index and str(row[status_index]) == "0"}
            def clipped_daily_groups():
                for _, labels in daily_groups(list(by_date), args.to, calendar):
                    observed = [label for label in labels if label <= cutoff]
                    if observed:
                        incomplete = len(observed) < len(labels)
                        if args.to == "q" and args.as_of:
                            current = quarter_index(args.as_of)
                            end = quarter_start(current + 1) - timedelta(days=1)
                            incomplete |= quarter_index(date.fromisoformat(observed[-1])) == current and args.as_of < end
                        yield observed[-1], observed, incomplete
            groups = clipped_daily_groups()
        elif source == "q":
            groups = quarterly_groups(list(by_date), args.to)
            partial_source.update(label for label in by_date if date.fromisoformat(label).month % 3)
            if args.as_of:
                index = quarter_index(args.as_of)
                quarter_end = quarter_start(index + 1) - timedelta(days=1)
                last_label = next(reversed(by_date))
                if quarter_index(date.fromisoformat(last_label)) == index and args.as_of < quarter_end:
                    partial_source.add(last_label)
        else:
            groups = ((label, expected, False) for label, expected in
                      intraday_groups(dates, minutes(source), args.to, args.cn_regular, calendar))
            normalized = [datetime.fromisoformat(value).isoformat(timespec="minutes") for value in dates]
            if len(set(normalized)) != len(normalized):
                raise ValueError("Duplicate local close-time labels")
            by_date = dict(zip(normalized, bars))
        rows, omitted, partial, no_trade = [], [], [], []
        excluded_suspended_days = 0
        for label, expected, is_partial in groups:
            if not expected or any(stamp not in by_date and stamp not in suspended for stamp in expected):
                omitted.append(label)
                continue
            traded = [stamp for stamp in expected if stamp not in suspended]
            excluded_suspended_days += len(expected) - len(traded)
            if not traded:
                no_trade.append(label)
                continue
            group = [by_date[stamp] for stamp in traded]
            volumes = [float(bar[4]) for bar in group]
            volume = sum(volumes) if all(math.isfinite(v) and v >= 0 for v in volumes) else None
            rows.append([label, float(group[0][0]), max(float(bar[1]) for bar in group),
                         min(float(bar[2]) for bar in group), float(group[-1][3]), volume])
            if is_partial or partial_source.intersection(expected):
                partial.append(label)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    output = {key: data[key] for key in ("code", "name", "market", "source", "adjustflag") if key in data}
    output.update(frequency=args.to, fields=["date", "open", "high", "low", "close", "volume"], rows=rows)
    output["aggregation"] = {"source_frequency": source, "input": str(args.history),
                             "calendar": str(args.calendar) if args.calendar else None,
                             "cn_regular": args.cn_regular, "omitted_groups": omitted,
                             "partial_groups": partial, "no_trade_groups": no_trade,
                             "excluded_suspended_days": excluded_suspended_days}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(output, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    print(f"{len(rows)} aggregated bars; {len(omitted)} incomplete groups omitted")


if __name__ == "__main__":
    main()
