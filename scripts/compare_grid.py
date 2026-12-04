"""Render the original and the three best actual-market windows."""
import argparse
import hashlib
import json
from pathlib import Path
from textwrap import wrap

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager
from matplotlib.patches import Rectangle
import numpy as np
from PIL import Image


def annotation_text(diff, chinese):
    stamp=diff["date"][5:].replace("T"," ")
    if diff["direction_diff"]:
        detail="这根K线涨跌不同" if chinese else "Different direction"
    else:
        key=(diff["field"],diff["fitted_price_above"])
        details={("high",True):"上影更高",("high",False):"上影更低",
                 ("low",True):"下影没探这么低",("low",False):"下影探得更低",
                 ("open",True):"开盘位置略高",("open",False):"开盘位置略低",
                 ("close",True):"收盘位置更高",("close",False):"收盘位置更低"}
        detail=details[key] if chinese else f"Different {diff['field']}"
    return f"{stamp}  {detail}"


def judgment(row, chinese):
    if row.get("judgment") and chinese:
        return "\n".join(wrap(row["judgment"],width=34))
    agree,total=row["direction_agree"],row["direction_total"]
    if not chinese:
        return f"{agree} of {total} readable candles agree in direction"
    if row["score"]>=95 and total and agree/total>=.95:
        return f"{agree}根可比K线同向，波峰和低点基本对得上。"
    if row["score"]>=85:
        return f"大体走势相近，{total-agree}处K线涨跌不同。" if agree<total else "大体走势相近，实体和影线仍有偏差。"
    return "部分走势相似，K线细节差异较明显。"


def mark_difference(ax,row,prices,bars,step,y1,bottom,top,chinese):
    if not row["differences"]:
        return
    diff=row["differences"][0]
    j=diff["index"]-row["first_index"]
    x=bars[diff["index"]-1]["x"]
    _,hi,lo,_=prices[j]
    y_high=max(top,y1-hi-3)
    y_low=min(bottom,y1-lo+3)
    if y_low<=y_high:
        return
    blue="#2b60ba"
    ax.add_patch(Rectangle((x-step*.43,y_high),step*.86,y_low-y_high,
                           fill=False,edgecolor=blue,linewidth=1.1,zorder=5))
    x_fraction=x/ax.get_xlim()[1]
    # Prefer room across the candle, and place the text clear of its body.
    left=x_fraction>.58
    text_x=max(.08,x_fraction-.18) if left else min(.73,x_fraction+.18)
    place_above=(y_high-top)/(bottom-top)>.28
    text_y=min(.91,1-(y_high-top)/(bottom-top)+.13) if place_above else max(.11,1-(y_low-top)/(bottom-top)-.15)
    ax.annotate(annotation_text(diff,chinese),xy=(x,y_high if place_above else y_low),
                xytext=(text_x,text_y),textcoords="axes fraction",
                ha="right" if left else "left",va="center",fontsize=8.5,color=blue,zorder=6,
                arrowprops={"arrowstyle":"->","color":blue,"lw":.9,"shrinkB":3},
                bbox={"facecolor":"white","edgecolor":"none","alpha":.94,"pad":2})


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("image",type=Path)
    p.add_argument("template",type=Path)
    p.add_argument("ranking",type=Path)
    p.add_argument("--out",type=Path,required=True)
    p.add_argument("--font",type=Path,help="Optional CJK font")
    args=p.parse_args()
    template=json.loads(args.template.read_text(encoding="utf-8-sig"))
    ranking=json.loads(args.ranking.read_text(encoding="utf-8-sig"))
    if hashlib.sha256(args.image.read_bytes()).hexdigest()!=template["image_sha256"] or ranking["image_sha256"]!=template["image_sha256"]:
        p.error("Image, template and ranking belong to different runs")
    font=args.font or next((Path(s) for s in ("C:/Windows/Fonts/msyh.ttc","/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc","/System/Library/Fonts/PingFang.ttc") if Path(s).is_file()),None)
    if font:
        font_manager.fontManager.addfont(font)
        plt.rcParams["font.family"]=font_manager.FontProperties(fname=font).get_name()
    original=Image.open(args.image).convert("RGB")
    y1=template["roi"][-1]
    bars=template["bars"]
    fig,axs=plt.subplots(2,2,figsize=(16,10),layout="constrained")
    candidates=ranking["candidates"][:3]
    bottom,top=original.height,0
    axs[0,0].imshow(original,extent=(0,original.width,original.height,0),aspect="auto")
    axs[0,0].set_title("原图" if font else "Original",loc="left",fontsize=11)
    axs[0,0].set_xlabel(("对照基准 · "+ranking.get("original_note","以截图可见K线为准")) if font else "Reference | Visible candles",fontsize=9)
    palette=("#ce414b","#208255") if template["colors"]=="red-up" else ("#208255","#ce414b")
    step=template["step"]
    for i,ax in enumerate(axs.flat):
        ax.set_xticks([])
        ax.set_yticks([])
        for spine in ax.spines.values():
            spine.set_color("#d4dbe5")
        if not i:
            ax.set_xlim(0,original.width)
            ax.set_ylim(bottom,top)
            continue
        if i>len(candidates):
            ax.text(.5,.5,"无可绘制候选" if font else "No available candidate",ha="center",va="center",transform=ax.transAxes)
            continue
        row=candidates[i-1]
        first=row["first_index"]-1
        prices=np.asarray(row["ohlc_fitted"])
        for j,(op,hi,lo,cl) in enumerate(prices):
            x=bars[first+j]["x"]
            color=palette[0 if cl>=op else 1]
            ax.plot([x,x],[y1-hi,y1-lo],lw=.9,color=color)
            ax.add_patch(Rectangle((x-step*.32,y1-max(op,cl)),step*.64,max(abs(op-cl),.7),
                                   color=color,alpha=.9))
        ax.set_xlim(0,original.width)
        ax.set_ylim(bottom,top)
        mark_difference(ax,row,prices,bars,step,y1,bottom,top,bool(font))
        name=row["name"] if font else row["code"]
        frequency=row["frequency"] or "?"
        if font:
            frequency={"d":"日线","w":"周线","m":"月线","q":"季线","h":"半年线","y":"年线",
                       "60m":"60分钟线","1h":"60分钟线","30m":"30分钟线","15m":"15分钟线"}.get(frequency,frequency)
        label=f"{name} ({row['code']})" if name!=row["code"] else name
        tag="匹配度 " if font else "Score "
        title=f"#{i}  {label}  |  {frequency}  |  {tag}{row['score']:.2f}/100"
        ax.set_title(title,loc="left",fontsize=11)
        start,end=(row[k].replace("T"," ") for k in ("start","end"))
        ax.set_xlabel(f"{start} — {end}\n"+judgment(row,bool(font)),fontsize=9.5,labelpad=7)
    fig.suptitle("图搜股票  |  蜡烛图与历史行情四宫格" if font else "Candlestick matching | Historical OHLC comparison",fontsize=17,fontweight="bold")
    args.out.parent.mkdir(parents=True,exist_ok=True)
    fig.savefig(args.out,dpi=165,facecolor="white")
    plt.close(fig)
    print(args.out)


if __name__=="__main__":
    main()
