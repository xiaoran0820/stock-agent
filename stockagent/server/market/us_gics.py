"""美股热力图（标普500 成分股）按行业分组用的 GICS 一级行业（11 个）。

来源：维基百科 List of S&P 500 companies（修订号 1384572480，页面最后编辑 2026-11-08）里 constituents 表的
Symbol、GICS Sector 两列，503 行，2026-12-09 读取。和 backtest/rl_universe.json 的标普500 名单出自同一个修订号，
代码逐个对得上（tests/test_market2_overview.py 核对）。取法：
https://en.wikipedia.org/w/index.php?title=List_of_S%26P_500_companies&oldid=1384572480&action=raw 取 wikitext，
按表格的行（|-）和格（||）拆开，取第 1、3 格。成分股换了的时候，名单和这里要用同一个修订号一起换。
和 TalyxTerminal（Apache-2.0）modules/market/backend/sp500_constituents.py 的表对过：两边都有的 480 只里有 2 只不同
（APP 这里是通信服务、Talyx 是信息技术；DD 这里是工业、Talyx 是原材料），照维基这一版。
中文名照 Talyx 的 modules/market/locales/zh-CN.json。
放在 .py 里不放 .json：电脑版安装包只带 .py 源码和登记过的几个数据文件（packaging/desktop/kanpan.spec）。
"""

NAMES = {
    "Information Technology": "信息技术",
    "Health Care": "医疗保健",
    "Financials": "金融",
    "Consumer Discretionary": "可选消费",
    "Communication Services": "通信服务",
    "Industrials": "工业",
    "Consumer Staples": "必需消费",
    "Energy": "能源",
    "Utilities": "公用事业",
    "Real Estate": "房地产",
    "Materials": "原材料",
}

_BY_SECTOR = {
    "Information Technology": (
        "AAPL", "ACN", "ADBE", "ADI", "ADSK", "AKAM", "AMAT", "AMD", "ANET", "APH", "AVGO", "CDNS", "CDW", "CIEN",
        "COHR", "CRM", "CRWD", "CSCO", "CTSH", "DDOG", "DELL", "FFIV", "FICO", "FLEX", "FSLR", "FTNT", "GDDY", "GEN",
        "GLW", "HPE", "HPQ", "IBM", "INTC", "INTU", "IT", "JBL", "KEYS", "KLAC", "LITE", "LRCX", "MCHP", "MPWR", "MRVL",
        "MSFT", "MSI", "MU", "NOW", "NTAP", "NVDA", "NXPI", "OKTA", "ON", "ORCL", "P", "PANW", "PLTR", "PTC", "Q",
        "QCOM", "ROP", "SMCI", "SNDK", "SNPS", "STX", "SWKS", "TDY", "TEL", "TER", "TRMB", "TWLO", "TXN", "TYL", "VRSN",
        "WDAY", "WDC", "ZBRA"
    ),
    "Health Care": (
        "A", "ABBV", "ABT", "ALGN", "AMGN", "BAX", "BDX", "BIIB", "BMY", "BSX", "CAH", "CI", "CNC", "COO", "COR", "CRL",
        "CVS", "DGX", "DHR", "DVA", "DXCM", "ELV", "EW", "GEHC", "GILD", "HCA", "HSIC", "HUM", "IDXX", "ILMN", "INCY",
        "IQV", "ISRG", "JNJ", "LH", "LLY", "MCK", "MDT", "MRK", "MRNA", "MTD", "PFE", "PODD", "REGN", "RMD", "RVTY",
        "SOLV", "STE", "SYK", "TECH", "TMO", "UHS", "UNH", "VEEV", "VRTX", "VTRS", "WAT", "WST", "ZBH", "ZTS"
    ),
    "Financials": (
        "ACGL", "AFL", "AIG", "AIZ", "AJG", "ALL", "AMP", "AON", "APO", "ARES", "AXP", "BAC", "BEN", "BLK", "BNY",
        "BRK.B", "BRO", "BX", "C", "CB", "CBOE", "CFG", "CINF", "CME", "COF", "COIN", "CPAY", "EG", "ERIE", "FDS",
        "FIS", "FISV", "FITB", "GL", "GPN", "GS", "HBAN", "HIG", "HOOD", "IBKR", "ICE", "IVZ", "JKHY", "JPM", "KEY",
        "KKR", "L", "MA", "MCO", "MET", "MRSH", "MS", "MSCI", "MTB", "NDAQ", "NTRS", "PFG", "PGR", "PNC", "PRU", "PYPL",
        "RF", "RJF", "SCHW", "SPGI", "STT", "SYF", "TFC", "TROW", "TRV", "USB", "V", "WFC", "WRB", "WTW", "XYZ"
    ),
    "Consumer Discretionary": (
        "ABNB", "AMZN", "APTV", "AZO", "BBY", "BKNG", "CCL", "CMG", "CVNA", "DASH", "DECK", "DHI", "DPZ", "DRI", "EBAY",
        "EXPE", "F", "GM", "GPC", "GRMN", "HAS", "HD", "HLT", "LEN", "LOW", "LULU", "LVS", "MAR", "MCD", "MGM", "NCLH",
        "NKE", "NVR", "ORLY", "PHM", "RCL", "RL", "ROST", "SBUX", "TJX", "TPR", "TSCO", "TSLA", "ULTA", "WSM", "WYNN",
        "YUM"
    ),
    "Communication Services": (
        "APP", "CHTR", "CMCSA", "DIS", "ECHO", "FOX", "FOXA", "GOOG", "GOOGL", "LYV", "META", "NFLX", "NWS", "NWSA",
        "OMC", "RDDT", "SKYD", "T", "TKO", "TMUS", "TTWO", "VZ"
    ),
    "Industrials": (
        "ADP", "ALLE", "AME", "AOS", "AXON", "BA", "BE", "BR", "CARR", "CAT", "CHRW", "CMI", "CPRT", "CSX", "CTAS",
        "DAL", "DD", "DE", "DOV", "EFX", "EME", "EMR", "ETN", "EXPD", "FAST", "FDX", "FDXF", "FERG", "FIX", "FTV", "GD",
        "GE", "GEV", "GNRC", "GWW", "HII", "HON", "HONA", "HUBB", "HWM", "IEX", "IR", "ITW", "J", "JBHT", "JCI", "LDOS",
        "LHX", "LII", "LMT", "LUV", "MAS", "MMM", "NDSN", "NOC", "NSC", "ODFL", "OTIS", "PAYX", "PCAR", "PH", "PNR",
        "PWR", "ROK", "ROL", "RSG", "RTX", "SNA", "SWK", "TDG", "TT", "TXT", "UAL", "UBER", "UNP", "UPS", "URI", "VLTO",
        "VRSK", "VRT", "WAB", "WM", "XYL"
    ),
    "Consumer Staples": (
        "ADM", "BF.B", "BG", "CASY", "CHD", "CL", "CLX", "COST", "DG", "DLTR", "EL", "GIS", "HRL", "HSY", "KDP", "KHC",
        "KMB", "KO", "KR", "MDLZ", "MKC", "MNST", "MO", "PEP", "PG", "PM", "SJM", "STZ", "SYY", "TGT", "TSN", "VYLR",
        "WMT"
    ),
    "Energy": (
        "APA", "BKR", "COP", "CVX", "DVN", "EOG", "EQT", "EXE", "FANG", "HAL", "KMI", "MPC", "OKE", "OXY", "PSX", "SLB",
        "TPL", "TRGP", "VLO", "WMB", "XOM"
    ),
    "Utilities": (
        "AEE", "AEP", "AES", "ATO", "AWK", "CEG", "CMS", "CNP", "D", "DTE", "DUK", "ED", "EIX", "ES", "ETR", "EVRG",
        "EXC", "FE", "LNT", "NEE", "NI", "NRG", "PCG", "PEG", "PNW", "PPL", "SO", "SRE", "VST", "WEC", "XEL"
    ),
    "Real Estate": (
        "AMT", "ARE", "BXP", "CBRE", "CCI", "CPT", "CSGP", "DLR", "DOC", "EQIX", "ESS", "EXR", "FRT", "HST", "INVH",
        "IRM", "KIM", "MAA", "O", "PLD", "PSA", "REG", "SBAC", "SPG", "UDR", "VICI", "VMRK", "VTR", "WELL", "WY"
    ),
    "Materials": (
        "ALB", "AMCR", "APD", "AVY", "BALL", "CF", "CRH", "DOW", "ECL", "FCX", "IFF", "IP", "LIN", "LYB", "MLM", "MOS",
        "NEM", "NUE", "PKG", "PPG", "SHW", "STLD", "SW", "VMC"
    ),
}

# 代码（和 rl_universe.json 的写法一样，如 BRK.B）→ GICS 行业的英文名
SECTOR = {code: sector for sector, codes in _BY_SECTOR.items() for code in codes}
