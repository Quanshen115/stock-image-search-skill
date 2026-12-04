"""Fetch selected public histories. Importing cached data needs no network."""
import argparse
import csv
from datetime import date
import gzip
import json
from pathlib import Path
import re
import socket
import time

import pandas as pd

FIELDS=["date","open","high","low","close","volume"]
PERIODS={"d":"daily","w":"weekly","m":"monthly"}
FUNCTIONS={"CN":"stock_zh_a_hist_em","HK":"stock_hk_hist_em","US":"stock_us_hist_em",
           "ETF":"fund_etf_hist_em","INDEX-CN":"index_zh_hist_em"}
TENCENT="https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get"


def request_tencent(symbol,freq,start,end,adjust,session):
    period={"d":"day","w":"week","m":"month"}[freq]
    mode="" if adjust=="raw" else adjust
    finish=date.fromisoformat(end)
    dates=[date.fromisoformat(start)]
    # Bound each request below the provider's 640-bar cap. Filter extra rows returned by provider.
    if freq=="d":
        dates += [date(y,1,1) for y in range(dates[0].year+2,finish.year+1,2)]
    collected={}
    chosen_keys=set()
    for i,begin in enumerate(dates):
        stop=(date.fromordinal(dates[i+1].toordinal()-1) if i+1<len(dates) else finish)
        reply=session.get(TENCENT,params={"param":f"{symbol},{period},{begin},{stop},640,{mode}"},timeout=15)
        reply.raise_for_status()
        data=reply.json()
        if data.get("code")!=0:
            raise ValueError(str(data.get("msg") or "Tencent rejected the request"))
        item=data.get("data",{}).get(symbol,{})
        desired=mode+period
        key=desired if desired in item else period
        bars=item.get(key) or []
        if bars:
            chosen_keys.add(key)
        for bar in bars:
            if len(bar)>=6 and str(begin)<=bar[0]<=str(stop):
                d,o,c,h,l,v=bar[:6]
                collected[d]=[d,o,h,l,c,v]
    actual=adjust if not mode or chosen_keys=={mode+period} else ("raw" if chosen_keys=={period} else "unknown")
    return [collected[d] for d in sorted(collected)],actual


def fetch_one(item,args,backend):
    symbol=item["symbol"]
    if args.provider=="baostock":
        flag={"raw":"3","qfq":"2","hfq":"1"}[args.adjust]
        fields=FIELDS+["tradestatus"] if getattr(args,"with_tradestatus",False) else FIELDS
        result=backend.query_history_k_data_plus(symbol,",".join(fields),start_date=args.start,
                  end_date=args.end,frequency=args.freq,adjustflag=flag)
        rows=[]
        while result.next():
            rows.append(result.get_row_data())
        if result.error_code!="0":
            raise ValueError(result.error_code+" "+result.error_msg)
        return rows,args.adjust
    if args.provider=="tencent":
        return request_tencent(symbol,args.freq,args.start,args.end,args.adjust,backend)
    if args.provider=="sina-etf":
        frame=backend.fund_etf_hist_sina(symbol=symbol)
        actual="raw"
    elif args.provider=="sina-hk-index":
        frame=backend.index_hk_daily_sina(symbol=symbol)
        actual="raw"
    else:
        market=item["market"]
        method=getattr(backend,FUNCTIONS[market])
        params={"symbol":symbol,"period":PERIODS[args.freq],"start_date":args.start.replace("-",""),
                "end_date":args.end.replace("-","")}
        actual=args.adjust if market!="INDEX-CN" else "raw"
        if market!="INDEX-CN":
            params["adjust"]="" if actual=="raw" else actual
        frame=method(**params)
    if frame.empty:
        return [],actual
    frame=frame.rename(columns={"日期":"date","开盘":"open","最高":"high","最低":"low","收盘":"close","成交量":"volume"})
    frame=frame.copy()
    frame["date"]=pd.to_datetime(frame["date"]).dt.strftime("%Y-%m-%d")
    frame=frame[frame.date.between(args.start,args.end)].dropna(subset=FIELDS[:5])
    if "volume" not in frame:
        frame["volume"]=None
    frame["volume"]=frame["volume"].astype(object).where(frame["volume"].notna(), None)
    return frame.sort_values("date")[FIELDS].values.tolist(),actual


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("universe",type=Path,help="CSV with code,name,market,symbol")
    p.add_argument("--provider",required=True,choices=["baostock","tencent","sina-etf","sina-hk-index","eastmoney"])
    p.add_argument("--freq",required=True,choices=PERIODS)
    p.add_argument("--adjust",choices=["raw","qfq","hfq"],default="raw")
    p.add_argument("--start",required=True)
    p.add_argument("--end",required=True)
    p.add_argument("--out",required=True,type=Path)
    p.add_argument("--limit",type=int,required=True,help="Positive cap per batch")
    p.add_argument("--with-tradestatus",action="store_true",help="Keep BaoStock daily trading/suspension status")
    args=p.parse_args()
    if date.fromisoformat(args.start)>date.fromisoformat(args.end) or args.limit<1:
        p.error("Invalid date bounds or limit")
    if args.provider.startswith("sina-") and (args.freq!="d" or args.adjust!="raw"):
        p.error("This Sina adapter exports raw daily history")
    if args.with_tradestatus and (args.provider!="baostock" or args.freq!="d"):
        p.error("--with-tradestatus requires BaoStock daily input")
    with args.universe.open(encoding="utf-8-sig",newline="") as handle:
        entries=list(csv.DictReader(handle))[:args.limit]
    for item in entries:
        if not item.get("market") or any(not re.fullmatch(r"[A-Za-z0-9_.^=-]+",item.get(k,"")) for k in ("code","symbol","market")):
            p.error("Invalid code, provider symbol, or market in CSV")
    if args.provider=="baostock":
        import baostock as backend
        socket.setdefaulttimeout(15)
        login=backend.login()
        if login.error_code!="0":
            p.error(login.error_msg)
    elif args.provider=="tencent":
        import requests
        backend=requests.Session()
    else:
        import akshare as backend
    status_suffix="-tradestatus" if args.with_tradestatus else ""
    fields=FIELDS+["tradestatus"] if args.with_tradestatus else FIELDS
    folder=args.out/args.provider/f"{args.freq}-{args.adjust}-{args.start}-{args.end}{status_suffix}"
    folder.mkdir(exist_ok=True,parents=True)
    summary={"provider":args.provider,"frequency":args.freq,"requested":len(entries),
             "downloaded":0,"cached":0,"empty":[],"errors":[]}
    try:
        for item in entries:
            dest=folder/f"{item['market']}_{item['code']}.json.gz"
            if dest.is_file():
                summary["cached"]+=1
                continue
            try:
                rows,actual=fetch_one(item,args,backend)
                if not rows:
                    summary["empty"].append(item["code"])
                    continue
                data={**item,"source":args.provider,"frequency":args.freq,"adjustflag":actual,
                      "fields":fields,"rows":rows,"requested_dates":[args.start,args.end]}
                temp=dest.with_suffix(".temp")
                with gzip.open(temp,"wt",encoding="utf-8") as handle:
                    json.dump(data,handle,ensure_ascii=False,allow_nan=False)
                temp.replace(dest)
                summary["downloaded"]+=1
            except Exception as exc:
                error=str(exc)
                summary["errors"].append({"code":item["code"],"error":type(exc).__name__+": "+error})
                if any(key in (type(exc).__name__+" "+error).lower() for key in ("ratelimit","rate limit","429","http 403","10001001","用户未登录")):
                    summary["stopped"]="provider rejected or limited current session"
                    break
            finally:
                time.sleep(.2)
    finally:
        if args.provider=="baostock":
            backend.logout()
        elif args.provider=="tencent":
            backend.close()
        report=folder/"fetch-status.txt"
        report.write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps(summary,ensure_ascii=False))


if __name__=="__main__":
    main()
