"""Build a reusable provider-ready CSV of symbols before choosing a limited batch."""
import argparse
import csv
from pathlib import Path
import re
import socket


def get_symbols(market):
    if market=="CN":
        import baostock as bs
        socket.setdefaulttimeout(15)
        login=bs.login()
        if login.error_code!="0":
            raise RuntimeError(login.error_msg)
        try:
            query=bs.query_stock_basic()
            rows=[]
            while query.next():
                row=dict(zip(query.fields,query.get_row_data()))
                if row["type"]=="1" and row["status"]=="1" and re.match(r"^(sh\.(60|68)|sz\.(00|30))",row["code"]):
                    rows.append((row["code"],row["code_name"]))
            if query.error_code!="0":
                raise RuntimeError(query.error_msg)
            return rows
        finally:
            bs.logout()
    if market=="HK":
        import requests
        reply=requests.get("https://www.hkexnews.hk/ncms/script/eds/activestock_sehk_e.json",timeout=20)
        reply.raise_for_status()
        return [(str(row["c"]).zfill(5),row["n"]) for row in reply.json() if 0<int(row["c"])<10000]
    import akshare as ak
    if market=="ETF":
        data=ak.fund_etf_category_sina(symbol="ETF基金")
    elif market=="INDEX-CN":
        data=ak.index_zh_spot_sina()
    else:
        data=ak.stock_us_spot_em()
    return list(zip(data["代码"].astype(str),data["名称"].astype(str)))


def provider_symbol(market,provider,code):
    if market=="CN":
        return {"baostock":code,"tencent":code.replace(".",""),"eastmoney":code.split(".")[-1]}[provider]
    if market=="HK":
        return "hk"+code if provider=="tencent" else code
    if market=="US":
        return code
    return code[2:] if provider=="eastmoney" else code


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--market",required=True,choices=["CN","HK","US","ETF","INDEX-CN"])
    p.add_argument("--provider",required=True,choices=["baostock","tencent","sina-etf","eastmoney"])
    p.add_argument("--out",required=True,type=Path)
    args=p.parse_args()
    supported={"CN":{"baostock","tencent","eastmoney"},"HK":{"tencent","eastmoney"},
               "US":{"eastmoney"},"ETF":{"sina-etf","tencent","eastmoney"},"INDEX-CN":{"tencent","eastmoney"}}
    if args.provider not in supported[args.market]:
        p.error("This market/provider combination is unavailable")
    rows=get_symbols(args.market)
    if not rows:
        p.error("Source returned no entries")
    args.out.parent.mkdir(parents=True,exist_ok=True)
    with args.out.open("w",encoding="utf-8-sig",newline="") as handle:
        writer=csv.writer(handle)
        writer.writerow(["code","name","market","symbol"])
        for code,name in dict(rows).items():
            if args.market in ("ETF","INDEX-CN") and not re.fullmatch(r"(?:sh|sz)\d{6}",code):
                continue
            writer.writerow([code,name,args.market,provider_symbol(args.market,args.provider,code)])
    print(args.out)


if __name__=="__main__":
    main()
