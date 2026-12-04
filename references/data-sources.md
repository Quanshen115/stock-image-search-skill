# 数据源、接口与缓存

## 缓存或小样优先

直接读取 `work/pattern-search/cache/` 中已验证的行情时，只传相关子目录。前次项目缓存包含腾讯日/月线、部分不复权 BaoStock 周线、ETF与港股批次及新浪较早的ETF历史。文件夹里的历史长度、上市覆盖和复权方式不一，查看文件实际首尾，不从目录名推断完整覆盖。部分旧缓存无 market/name/source，可分批补全。市场和带交易所前缀的代码共同作为唯一标识，同一组数字可以对应不同交易所的标的。

本技能的批量下载入口读取 UTF-8 CSV，列为 `code,name,market,symbol`。名单可手工准备，也可运行 `python "<skill>/scripts/universe.py" --market ETF --provider sina-etf --out "<run>/universe.csv"`。code 为报告代码，symbol 为对应数据源代码。以沪市个股为例，BaoStock 用 `sh.XXXXXX`，腾讯用 `shXXXXXX`，东方财富用 `XXXXXX`。将占位符换成实际六位代码后再取数。同一标的跨数据源使用同一 report code。不要拿历史测试标的当新的筛选条件。名单生成不等于下载或扫描全名单，先根据用户线索挑选小样。

`python "<skill>/scripts/fetch.py" "<run>/universe.csv" --provider baostock --freq w --adjust qfq --start 2024-01-01 --end 2026-11-30 --limit 10 --out "<run>/cache"`

可选 provider 为 baostock、tencent、sina-etf、sina-hk-index、eastmoney。每批显式设上限；先取1至5个标的验证内容、日期与复权，再扩大。下载文件按来源、频率、请求复权、起止日缓存，状态见 `fetch-status.txt`。遇到限流停止该源，换已授权且独立的源，不连续重复请求。BaoStock 匿名连接不要多开彼此影响的登录会话。周月接口可能缺本周/本月未完成柱，可以取对应日线自行合成并注明。历史不足、空响应、权限错误和限流不可算作有效覆盖。

## 市场路由

| 市场 | 优先与备选 | 核验要点 |
| --- | --- | --- |
| 沪深A股 | 用 BaoStock `query_stock_basic` 核对上市日期。长期日线优先用能覆盖目标首尾并带交易状态的 BaoStock `query_history_k_data_plus`，以 `query_trade_dates` 校验交易日。腾讯长期日线及 AKShare 的新浪、东方财富接口可独立复核。 | BaoStock 的2为前复权、3为不复权。行情或证券名单缺北交所、退市股时单列；不同来源各自成序列。 |
| 内地 ETF | AKShare `fund_etf_category_sina(symbol="ETF基金")` 取名单；`fund_etf_hist_sina` 取长期原始日线；备选 `fund_etf_hist_em` 或腾讯。 | 新浪采用交易所前缀加证券代码。历史截图优先核对最早返回日期。不要拿基金净值代替交易OHLC。 |
| 港股／香港指数 | [港交所证券名单](https://www.hkexnews.hk/stocklist_active_main.htm) 或 AKShare `stock_hk_spot_sina`；腾讯港股代码格式为 `hkXXXXX`；备选 `stock_hk_hist_em`、`stock_hk_hist_sina`；香港指数可试 `index_hk_daily_sina`。 | 港股代码保留前导零，注意港股与内地不同的交易日、币种及复权。 |
| 内地指数 | AKShare `index_zh_spot_sina` 取名单，`index_zh_hist_em` 或腾讯取行情。 | 股指与同代码股票应区分；ETF与跟踪指数分开排名。 |
| 美股及ETF | AKShare `stock_us_spot_em` 获取带市场前缀的代码，`stock_us_hist_em` 拉历史，`stock_us_hist_sina` 作备选。 | 接口签名及历史覆盖每次先验证。美国日期使用交易所时区，核对拆股及盘前后。 |
| 季线 | 用已有的真实季K先比趋势。检查最新的实际观察日期，时间落后时可查询同一口径的最新行情。 | 缺季或历史较短的标的仍保留，记录原因和覆盖范围。 |
| 60分钟及换周期时的30、15分钟 | 查看 AKShare 当前 `stock_zh_a_hist_min_em`、`stock_hk_hist_min_em`、`stock_us_hist_min_em` 的参数和保留天数；需要更长历史时用用户有权访问的数据源或本地导出。 | 随附下载器只封装日周月。按入选季线区间准备对应周期真行情并报告数据缺口。 |
| 期货／期权／外汇／加密 | 仅当用户确认范围时使用。查 AKShare 的 [期货](https://akshare.akfamily.xyz/data/futures/futures.html)、[期权](https://akshare.akfamily.xyz/data/option/option.html)、[外汇](https://akshare.akfamily.xyz/data/fx/fx.html)，加密用交易所公开K线接口。如需成交量，先核实具体市场是否有可比口径。 | 首先做连通性小样。期货区分连续合约与实际合约；期权标明到期、行权价、方向；外汇明确报价币种和时区；加密明确交易所和交易对。当前随附下载器未封装这些市场。 |

技术参考为 [AKShare 行情文档](https://akshare.akfamily.xyz/data/stock/stock_quote.html)、[AKShare ETF 文档](https://akshare.akfamily.xyz/data/fund/fund_public.html) 与 [stock-tools](https://github.com/mkWuuu0211/stock-tools)。第三方接口会变动，按已安装版本检查签名、来源及实际返回。腾讯接口按约两年拆分日线请求并过滤额外返回的日期，仍需核对其 640 根上限、实际最早日期和调整价字段。沪深、香港、美国的 provider symbol 不通用。

## 季线初筛前核对覆盖

检查参考日是否已有可用交易行情，记录每个来源、标的和复权口径实际更新到的日期。当前未结束的季度按观察时点标记。若接口给的是自然季度末标签，先核对行情由哪一天更新，再判断够不够新。

保留实际首末日期、真实根数及缺少的季度。已有行情可以做趋势复核，缺口保持为空。需要专门恢复价格以核验细节时，可用 `fetch.py --provider baostock --freq d --with-tradestatus` 取同来源日线并与交易日历交叉核验；这是单独的行情核验步骤。

参考 [BaoStock 接口与交易状态示例](https://pypi.org/project/baostock/)。

## 统一行情格式

每个文件对应一个标的一种频率、复权和来源。JSON 也可 gzip 压缩。至少需要 `code,frequency,fields,rows`，尽量带上 `name,market,source,adjustflag`。每行以交易时间升序排列、同一时间只保留一根，字段名用 `date,open,high,low,close,volume`。成交量缺失可省略。CSV 表头用 `date,open,high,low,close,volume,code,name,market,frequency,source,adjustflag`。频率为 q（季）、m（月）、w（周）、d（日）、60m 或 1h、30m、15m，向上合成用 h（半年）、y（年）。相同历史从不同源交叉核验时保持为不同文件，不把来源混成同一价格序列。
