"""Rank fixed-width OHLC matches from local JSON, JSON.GZ or CSV histories."""
import argparse
import csv
import gzip
import json
from collections import Counter
from datetime import date
from pathlib import Path

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view


def load_history(path, *, preserve_missing_volume=False):
    if path.suffix == ".csv":
        with path.open(encoding="utf-8-sig", newline="") as handle:
            records = list(csv.DictReader(handle))
        if not records:
            raise ValueError("empty CSV")
        data = {k: records[0].get(k,"") for k in ("code","name","market","frequency","source","adjustflag")}
        data["rows"] = [[r[k] for k in ("date","open","high","low","close")] +
                        [r.get("volume")] for r in records]
    else:
        opener = gzip.open if path.suffix == ".gz" else open
        with opener(path,"rt",encoding="utf-8-sig") as handle:
            data = json.load(handle)
    fields = data.get("fields") or ["date","open","high","low","close","volume"]
    keys = [fields.index(c) for c in ("date","open","high","low","close")]
    vol = fields.index("volume") if "volume" in fields else None
    dates, bars = [], []
    for row in data["rows"]:
        date, *prices = [row[i] for i in keys]
        if any(value in (None,"") for value in prices):
            continue
        price = [float(v) for v in prices]
        if not all(np.isfinite(price)):
            continue
        # OHLC order is open, high, low, close.
        if price[1] < max(price[0],price[3]) or price[2] > min(price[0],price[3]):
            continue
        raw_volume = row[vol] if vol is not None and vol < len(row) else None
        missing_volume = np.nan if preserve_missing_volume else 0.0
        volume = missing_volume if raw_volume in (None, "") else float(raw_volume)
        dates.append(str(date))
        bars.append([*price,volume])
    if dates != sorted(set(dates)):
        raise ValueError("duplicate or unsorted timestamps")
    data.setdefault("code",path.name.split(".json")[0].removesuffix(".csv"))
    return data, dates, np.asarray(bars,float).reshape(-1,5)


def compare(template, data, dates, array, start, end, shortlist, *, window_from="", full_template=False):
    if not len(array):
        return None
    observed = template["bars"]
    positions = np.array([i for i,r in enumerate(observed) if r.get("reliable")])
    if len(positions)<6:
        raise ValueError("Need at least six reliable candles")
    # Keep all internal gaps on the same time lattice.
    first,last = (0, len(observed)-1) if full_template else (int(positions[0]),int(positions[-1]))
    segment = observed[first:last+1]
    n = len(segment)
    if n > len(array):
        return None
    price = np.array([[r.get(k,np.nan) for k in ("open","high","low","close")] for r in segment])
    mid = (price[:,0]+price[:,3])/2
    use = positions-first
    wanted = mid[use]
    scale = float(np.nanmax(price[use])-np.nanmin(price[use]))
    if scale <= 0 or np.ptp(wanted)<=0:
        return None
    cand_mid = (array[:,0]+array[:,3])/2
    windows = sliding_window_view(cand_mid,n)
    mids = windows[:,use]
    cent = mids-mids.mean(axis=1,keepdims=True)
    tc = wanted-wanted.mean()
    denom = np.linalg.norm(cent,axis=1)*np.linalg.norm(tc)
    corr = (cent@tc)/np.maximum(denom,1e-12)
    signs = sliding_window_view(array[:,3]-array[:,0],n)[:,use]
    target_delta = price[use,3]-price[use,0]
    known_direction = abs(target_delta)>=2
    sign_match = (signs[:,known_direction]*target_delta[known_direction])>0
    direction = sign_match.mean(axis=1) if known_direction.any() else np.zeros(len(windows))
    window_dates=np.asarray(dates[n-1:])
    upper=end+"~" if len(end)==10 else end
    within_bounds=(window_dates>=start)&(window_dates<=upper)&(corr>0)&(denom>0)
    if data.get("frequency") == "q":
        days = [date.fromisoformat(label[:10]) for label in dates]
        quarters = np.asarray([day.year * 4 + (day.month - 1) // 3 for day in days])
        if np.any(np.diff(quarters) <= 0):
            raise ValueError("Expected one candle per consecutive calendar quarter")
        within_bounds &= quarters[n-1:] - quarters[:len(windows)] == n-1
    if window_from:
        within_bounds &= np.asarray(dates[:len(windows)]) >= window_from
    aggregation = data.get("aggregation") or {}
    omitted = aggregation.get("omitted_groups", []) + aggregation.get("no_trade_groups", [])
    gap_through_bar=None
    if omitted:
        gaps=np.asarray(sorted(omitted))
        gap_before_bar=np.searchsorted(gaps, dates, side="left")
        gap_through_bar=np.searchsorted(gaps, dates, side="right")
        within_bounds &= gap_before_bar[:len(windows)] == gap_through_bar[n-1:]
    allowed=np.flatnonzero(within_bounds)
    if not len(allowed):
        return None
    # Broad search uses a bounded shortlist. Pass --windows 0 to rerank every eligible window.
    prefilter=.8*corr+.2*direction
    order=allowed[np.argsort(prefilter[allowed])[::-1]]
    if shortlist:
        order=order[:shortlist]
    mask=np.zeros(price.shape,dtype=bool)
    mask[use]=True
    for i,r in enumerate(segment):
        if r.get("high_censored"):
            mask[i,1]=False
        if r.get("low_censored"):
            mask[i,2]=False
    score_best=None
    for k in order:
        raw=array[k:k+n,:4]
        slope=float(cent[k]@tc/(cent[k]@cent[k]))
        intercept=float(wanted.mean()-slope*mids[k].mean())
        fitted=raw*slope+intercept
        residual=(fitted-price)/scale
        rmse=float(np.sqrt(np.mean(residual[mask]**2)))
        parts=[(.50,float(corr[k])),(.30,float(np.exp(-12*rmse)))]
        if known_direction.any():
            parts.append((.15,float(direction[k])))
        aux={}
        vol=np.asarray([r.get("volume_relative",np.nan) for r in segment],float)
        actual_volume=array[k:k+n,4]
        vol_ok=np.isfinite(vol)&np.isfinite(actual_volume)&(actual_volume>0)
        if vol_ok.sum()>=10 and np.ptp(vol[vol_ok]) and np.ptp(actual_volume[vol_ok]):
            def ranks(values):
                return np.asarray([np.mean(np.flatnonzero(np.sort(values)==value)) for value in values])
            vr=float(np.corrcoef(ranks(vol[vol_ok]),ranks(actual_volume[vol_ok]))[0,1])
            aux["relative_volume_rank_correlation"]=vr
            parts.append((.05,max(0,vr)))
        averages={}
        for period in template.get("ma_periods",[]):
            period=int(period)
            if period<2:
                continue
            field=f"ma{period}"
            observed_ma=np.asarray([r.get(field,np.nan) for r in segment],float)
            predicted=np.full(n,np.nan)
            for j in range(n):
                stop=k+j+1
                if stop>=period and (gap_through_bar is None or
                        gap_before_bar[stop-period] == gap_through_bar[stop-1]):
                    predicted[j]=array[stop-period:stop,3].mean()*slope+intercept
            valid=np.isfinite(observed_ma)&np.isfinite(predicted)
            if valid.sum()>=8:
                averages[field]=float(np.sqrt(np.mean(((predicted[valid]-observed_ma[valid])/scale)**2)))
        if averages:
            aux["ma_relative_rmse"]=averages
            parts.append((.12,float(np.exp(-15*np.mean(list(averages.values()))))))
        score=100*sum(w*v for w,v in parts)/sum(w for w,_ in parts)
        if score_best is not None and score<=score_best["score"]:
            continue
        clean=np.where(mask,residual,0)
        differences=[]
        fields=["open","high","low","close"]
        for j in use:
            direction_diff=bool(abs(target_delta[np.searchsorted(use,j)])>=2 and
                (raw[j,3]-raw[j,0])*(price[j,3]-price[j,0])<=0)
            field=int(np.argmax(abs(clean[j])))
            err=float(abs(clean[j,field]))
            if direction_diff or err>=.025:
                differences.append({"index":int(first+j+1),"date":dates[k+j],
                    "direction_diff":direction_diff,"field":fields[field],
                    "relative_error":err,"fitted_price_above":bool(clean[j,field]>0)})
        differences.sort(key=lambda d:(d["direction_diff"],d["relative_error"]),reverse=True)
        score_best={"code":data["code"],"name":data.get("name") or data["code"],
            "market":data.get("market") or None,"frequency":data.get("frequency") or None,
            "source":data.get("source") or None,"adjustment":data.get("adjustflag") or None,
            "start":dates[k],"end":dates[k+n-1],"score":float(score),"pearson":float(corr[k]),
            "relative_ohlc_rmse":rmse,"direction_agree":int(sign_match[k].sum()),
            "direction_total":int(known_direction.sum()),"aligned_bars":n,
            "evaluated_windows":len(order),"eligible_windows":len(allowed),
            "first_index":first+1,"ohlc_fitted":fitted.tolist(),"candle_dates":dates[k:k+n],
            "differences":differences,"optional_evidence":aux}
    return score_best


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("template",type=Path)
    p.add_argument("histories",nargs="+",type=Path,help="Files or directories of histories")
    p.add_argument("--out",required=True,type=Path)
    p.add_argument("--end-from",default="")
    p.add_argument("--end-to",default="9999")
    p.add_argument("--window-from",default="",help="Earliest timestamp of the first candle in a matched window")
    p.add_argument("--full-template",action="store_true",help="Keep unreadable positions at both ends of the template")
    p.add_argument("--period",choices=["q","m","w","d","60m","30m","15m","h","y"],help="Only read this comparison period")
    p.add_argument("--windows",type=int,default=8,help="Windows reranked per history, 0 for all")
    p.add_argument("--top",type=int,default=20)
    p.add_argument("--names",type=Path,help="Optional JSON mapping of code to name")
    p.add_argument("--market",help="Default market for a homogeneous batch with missing metadata")
    p.add_argument("--source",help="Default source for a homogeneous batch with missing metadata")
    args=p.parse_args()
    if args.windows<0 or args.top<1 or args.end_from>args.end_to or args.window_from>args.end_to:
        p.error("Invalid windows, top, or end date bounds")
    template=json.loads(args.template.read_text(encoding="utf-8-sig"))
    if sum(r.get("reliable",False) for r in template["bars"])<6:
        p.error("Review extraction and supply at least six reliable candles")
    names=json.loads(args.names.read_text(encoding="utf-8-sig")) if args.names else {}
    paths=set()
    for path in args.histories:
        if not path.exists():
            p.error(f"History path does not exist: {path}")
        paths.update(x.resolve() for x in (path.rglob("*") if path.is_dir() else [path])
                     if x.is_file() and x.name.endswith((".json",".json.gz",".csv")))
    ranked,errors,loaded,scanned={},[],Counter(),Counter()
    usable=set()
    for path in sorted(paths):
        try:
            data,dates,bars=load_history(path)
            period = "60m" if data.get("frequency") == "1h" else data.get("frequency")
            if args.period and period != args.period:
                continue
            data["market"]=data.get("market") or args.market
            data["source"]=data.get("source") or args.source
            data["name"]=names.get(data["code"], data.get("name") or data["code"])
            group=f"{data['market'] or 'unknown'}:{data.get('frequency') or 'unknown'}"
            loaded[group]+=1
            result=compare(template,data,dates,bars,args.end_from,args.end_to,args.windows,
                           window_from=args.window_from,full_template=args.full_template)
            if result:
                scanned[group]+=1
                key=(data["market"],data["code"])
                usable.add(key)
                result["history_file"]=str(path)
                if key not in ranked or result["score"]>ranked[key]["score"]:
                    ranked[key]=result
        except (ValueError,TypeError,KeyError,OSError,IndexError) as exc:
            errors.append({"file":str(path),"error":str(exc)})
    top=sorted(ranked.values(),key=lambda row:row["score"],reverse=True)[:args.top]
    args.out.parent.mkdir(parents=True,exist_ok=True)
    summary={"image_sha256":template["image_sha256"],"history_files":len(paths),
        "loaded":dict(loaded),"scored":dict(scanned),"distinct_scored":len(usable),
        "end_bounds":[args.end_from,args.end_to],"windows_per_history":args.windows,
        "first_bar_from":args.window_from or None,"period_filter":args.period,
        "errors":errors,"candidates":top}
    args.out.write_text(json.dumps(summary,ensure_ascii=False,indent=2,allow_nan=False),encoding="utf-8")
    print(f"{len(paths)} files, {len(usable)} distinct scored, {len(errors)} errors, {len(top)} returned")


if __name__ == "__main__":
    main()
