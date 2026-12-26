// 新功能页的内容（版式在 views/whatsnew.js）。以后每一期在这里换掉 EDITION，id 换一个新的，
// 导航上的小点就会对看过旧一期的人重新出现。这一轮不改版本号，这一期按季节和名字标。
//
// 每条：id；title 一句话；text 两行以内的说明；needs 要后端已经有的功能（/api/status 的 features，没有就不显示）；
// go 和 action：「去试试」去哪、按钮上写什么（没有就不放按钮）；run 换成一段动作（比如重新打开引导）。
// 只写已经做好、能用的东西：后端还没接上的条目靠 needs 藏起来，不提前宣布。
// 说法照 CLAUDE.md「不下单、不荐股」那条：只说"符合条件 / 按规则 / 提醒"；默认关着的、没连过真服务的照实写。
// 每条的地址都在页面上打开过，说法对过页面上的字和各会话的 notes（核对记录在 docs/terminal-ui-notes.md 3.15）。

export const EDITION = {
  // 12-09 补全这一轮各模块时换了 id（原来是 2026-winter-terminal，只有三章）：看过旧一版的人小点再出现一次。
  // 12-19 又换了一次：加了第一章「这次新加的」（盘面、复盘和体检、6 个指标、三家通知渠道、自选表导入导出、改名），
  // 后面几章还是终端版那一轮的，没动。
  // 12-26 再换一次：最前面加一章「这次新加的」（按当时的成分股的股票池、回测结果带上记录），12-19 那一章改叫「12 月 19 日加的」。
  id: "2026-winter-terminal-4",
  season: "2026 冬",
  name: "终端版",
  // 开场那句话里说这一期加了什么（看不到的跳过）
  lede: [["pulse", "盘面"], ["review", "复盘和个股体检"], ["market", "看板"], ["chart", "图表工作台"], ["pa", "价格行为分析"],
    ["research", "研究"], ["runtime", "Python 运行环境"]],
  // 最要紧的几条（按顺序，看不到的跳过，最多 3 条）
  top: ["hist-pools", "records", "review", "pulse", "review-stock", "board", "chart", "pa", "workspace", "palette", "shell"],
  chapters: [
    {
      // 2026-12-26 这一轮（docs/qpan-plan.md 6.3）。数和说法对过 README「研究」一节和 docs/qpan-records-notes.md
      id: "dec26", title: "这次新加的",
      items: [
        { id: "hist-pools", needs: "research", title: "研究：按当时的成分股算", go: "#/quant/data", action: "去数据仓",
          text: "上证50、沪深300、中证500 各多了一个「按当时的成分股」的股票池：退市、被调出的股票也在里面，每天只有当天名单里的参加排名和选股。"
            + "只用今天的名单回测过去偏乐观：同一个规格在上证50 上的历史回测，今天的名单年化 14.3%，当时的名单 4.2%。"
            + "名单取自 Baostock，要先自己装它的客户端，安装包里没有带。" },
        { id: "records", title: "回测结果带上了记录", go: "#/backtest", action: "去回测",
          text: "回测结果末尾多了几条：是哪个程序算的、用的是哪份行情（附一个摘要，行情变了它就变）、这只股票的这个策略到现在试过几组，"
            + "以及按试过的组数折算以后的夏普。试得越多，最好的那组越可能只是运气。这本账从装上这一版以后的第一次回测起记，以前跑过的没有算进去。" },
        { id: "records-runs", needs: "research", title: "研究的运行记录写明是哪个程序算的", go: "#/quant/runs", action: "去运行记录",
          text: "每次运行记下当时的程序：版本、提交号、有没有没提交的改动、代码摘要；在 Colab 上跑的，记的是导出笔记本时的那一份。"
            + "「按当时的成分股」的池，数据指纹把每天的名单也算进去。" },
      ],
    },
    {
      // 2026-12-19 这一轮（docs/qpan-plan.md）。每条的说法对过各会话的记录（docs/qpan-*-notes.md）和页面上的字
      id: "dec19", title: "12 月 19 日加的",
      items: [
        { id: "rename", title: "改名叫 QPan金融终端",
          text: "以前叫「看盘助手」。改的只是名字：自选股、对话、回测记录、接入的 AI 设置都还在原来的地方，不用搬。" },
        { id: "review", needs: "review", title: "每日复盘", go: "#/review", action: "看复盘",
          text: "收盘后按写明的规则汇总一份：指数、涨跌家数、行业、盘面、自选股和策略信号有没有变、触发过的警报、之后 7 天的事件。"
            + "能翻以前的、能转成 Markdown，也能用定时任务每天发到通知渠道。不用模型，不打分，不下结论。" },
        { id: "pulse", needs: "pulse", title: "盘面：涨停梯队、龙虎榜、资金流向", go: "#/pulse", action: "去盘面",
          text: "A 股某一天涨停、跌停、炸板各多少只，连板一级一级排；龙虎榜上榜的股票和买卖席位；板块和个股的主力资金净流入。"
            + "口径和局限写在脚注里，都是已经发生的事实，不是推荐。" },
        { id: "review-stock", needs: "review", title: "个股体检", go: "#/review/stock", action: "去体检",
          text: "一只股票的走势位置、各内置策略现在的信号、价格行为、估值和财务、盘面、之后的事件、新闻汇在一页，最后是一张核对清单："
            + "每条是写明的条件和取到的数，结果只有是、否、没取到、不适用。行情页的「体检」按钮也能进来。" },
        { id: "bull-bear", needs: "review", title: "助手自带的技能「多空对照」", go: "#/agent/skills", action: "看技能",
          text: "接入模型以后，在体检页点「多空对照」：助手先用工具把事实取齐，再把支持看多的事实、支持看空的事实、分歧和还要核对的事分开写，"
            + "不给买卖结论。只对本机的模拟模型试过，还没有连过真的模型。" },
        { id: "chart-cn", needs: "chart", title: "图表多了 6 个指标", go: "#/chart/600519.SH", action: "去图表",
          text: "多空指标 BBI、神奇九转、MACD 背离、RSI 背离、涨跌停价位线、筹码分布。每个的算法、依据和局限写在参数浮层里；"
            + "筹码分布是按换手率估的，不是真实持仓。" },
        { id: "notify-cn", needs: "agent", title: "通知可以发到钉钉、企业微信和邮箱", go: "#/agent/notify", action: "去设通知",
          text: "加上原来的 Telegram、飞书、Discord、PushPlus 一共七家。邮件只走加密连接。新加的这三家只对本机的模拟服务试过，还没有连过真的。" },
        { id: "watch-io", needs: "market", title: "自选表能导入、导出", go: "#/board/lists", action: "看自选表",
          text: "粘贴一串代码或名称，或者选一个 CSV：先列出认出来的和没认出来的，核对后再加进表里。也能把一个表导出成 CSV。" },
        { id: "desktop-save", needs: "market", title: "电脑版里「导出」「下载」能存下文件了",
          text: "以前在电脑版的窗口里点导出，文件存不下来，窗口还会跳到文件内容那一页。现在会弹出系统的保存框。"
            + "在 Mac 上验过，Windows 版还没有在真的电脑上试过。" },
      ],
    },
    {
      id: "board", title: "看板",
      items: [
        { id: "board", needs: "market", title: "五个市场的行情一页看完", go: "#/board/cn", action: "去看板",
          text: "A 股、港股、美股、全球、加密货币各一栏。股票市场有指数、涨跌家数分布和涨跌榜，A 股和美股还有热力图；"
            + "全球一栏是外盘指数、汇率和商品，加密货币一栏是币安现货。" },
        { id: "board-events", needs: "market", title: "事件日历", go: "#/board/events", action: "看事件",
          text: "财报、分红送转、限售解禁、宏观和财经事件按天排，可以只看重要的；也可以按自选表看，只列表里那些股票的。" },
        { id: "board-lists", needs: "market", title: "多个自选表", go: "#/board/lists", action: "看自选表",
          text: "可以建好几个自选表，表里再分组、拖动排序、一次加一批；原来的自选股就是其中的「默认自选」，和行情页是同一份。" },
        { id: "board-formula", needs: "market", title: "用一句公式选股", go: "#/board/formula", action: "去写公式",
          text: "比如「市净率 < 2 and 总市值 > 100亿」，在沪深300、全部 A 股、港股主板这些池里筛，边写边查错；列出的是符合条件的，不是推荐。" },
        { id: "sources", needs: "market", title: "数据源一览", go: "#/board/sources", action: "看数据源",
          text: "用到的 23 个公开接口最近成没成、失败的原因，可以测一下。另有十家能自己打开的数据源（Yahoo Finance、CoinGecko、Tushare、IB……），"
            + "默认都关着；要密钥的几家和券商的本机程序（只取行情）都还没有真的连过。" },
      ],
    },
    {
      id: "chart", title: "图表",
      items: [
        { id: "chart", needs: "chart", title: "图表工作台", go: "#/chart/600519.SH", action: "去图表",
          text: "16 种图表类型、51 个指标、13 种画线，最多 8 格一起看，股票、十字线、时间范围可以分别同步；还有回放、对比、模板、截图和导出。" },
        { id: "chart-alerts", needs: "chart", title: "图表警报", go: "#/chart/alert", action: "设警报",
          text: "价格穿过画的线、涨跌幅、成交量、指标或公式到了某个值（几个条件可以一起用），到了在页面上弹出来、响一声。每 30 秒查一次，只在软件开着的时候查。" },
        { id: "chart-crypto", needs: "chart", title: "加密货币和衍生品指标", go: "#/chart/BTCUSDT", action: "看一下",
          text: "对 USDT 的交易对（比如 BTCUSDT）也能画，K 线来自币安现货、只有最近 1000 根；另有资金费率、未平仓合约量、期现基差三个指标。" },
      ],
    },
    {
      id: "pa", title: "价格行为",
      items: [
        { id: "pa", needs: "pa", title: "按写明的规则看最后一根 K 线", go: "#/pa", action: "去分析",
          text: "选一只股票，看它在六个诊断问题、四道闸门上走到哪一步，每一步的依据都列出来；结论只有按规则成立、观察、不做三种。"
            + "成立时给出入场、止损、止盈和按你设的单笔风险额度算出的仓位上限，画在 K 线上。" },
        { id: "pa-stance", needs: "pa", title: "四档交易倾向", go: "#/pa", action: "去看看",
          text: "保守、均衡、激进、极度激进：每一档改了哪几条门槛都写明，四档都一样的硬规则不变。极度激进在硬规则没过时也给一份草案，标明卡在哪一条。" },
        { id: "pa-predict", needs: "pa", title: "下一根 K 线和下一段行情的历史频率", go: "#/pa", action: "去分析",
          text: "按这只股票自己的历史，同样的条件下下一根收阳、收阴的频率，和不分条件时的基准放在一起；以前的预测对过答案的，列出命中率和对照。这是历史频率，不是买卖依据。" },
        { id: "pa-records", needs: "pa", title: "分析记录和后来怎样", go: "#/pa/records", action: "看记录",
          text: "每次分析存一条。有计划的过几天回来看，是先到了止盈还是先打到止损；经验库按周期位置把这些结果汇总起来。" },
      ],
    },
    {
      id: "quant", title: "研究",
      items: [
        { id: "quant", needs: "research", title: "因子、模型、组合回测", go: "#/quant/data", action: "去研究",
          text: "先把一个股票池的日线存到本机，再在上面评估因子和模型、做组合回测、参数扫描和稳健性检查；每个结果写明样本内还是样本外、一共试过几组参数。" },
        { id: "quant-colab", needs: "research", title: "要训练的放到 Colab 上跑", go: "#/quant/colab", action: "去看看",
          text: "模型、深度学习模板、强化学习调参可以导出成 Colab 笔记本，在 Colab 上跑完把结果导回来，核对过才记下；文件里不带密钥。还没有在真的 Colab 上跑过。" },
      ],
    },
    {
      id: "agent", title: "助手",
      items: [
        { id: "agent-tiers", needs: "agent", title: "助手动手之前先问你", go: "#/agent", action: "去设权限档",
          text: "接入自己的模型以后，每段对话可以选权限档：只读（改动、删除、跑代码、往外发都先问）、自动（出厂的这一档，跑代码、删除先问）、完全（都不问）。"
            + "要问时出一张卡片，你批准了才做。" },
        { id: "agent-plan", needs: "agent", title: "计划模式、撤销、从这里改", run: "assist", action: "打开助手",
          text: "开了计划模式，助手先查清楚、写出计划，你同意了才动手。每一轮后面能撤销、重做、从这里改或分叉；输入框里能附文件、@ 一只股票、打 / 用命令和技能。" },
        { id: "agent-settings", needs: "agent", title: "Bot、定时任务、通知、知识库", go: "#/agent/bots", action: "去看看",
          text: "助手设置页里有 Bot（定时或图表警报触发时醒来做事）、定时任务、通知渠道、记忆、知识库、技能、联网搜索和用量上限。"
            + "这几样都只对本机模拟的模型和服务试过，没接过真的。" },
      ],
    },
    {
      id: "runtime", title: "运行环境",
      items: [
        { id: "runtime", needs: "runtime", title: "在软件里写 Python", go: "#/runtime", action: "去看看",
          text: "笔记本一格一格地跑，变量留在内核里接着用，文件是标准的 .ipynb；也能装包、从文件装模块，图表和研究里用 Python 写的指标、策略也靠它。"
            + "默认关着：打开后代码以你的用户身份运行，没有沙箱。" },
      ],
    },
    {
      id: "tools", title: "工具和外部 AI",
      items: [
        { id: "mcp", needs: "tools", title: "让 Claude Code 这类外部 AI 调用 QPan金融终端", go: "#/tools/mcp", action: "看怎么接",
          text: "「工具和调用记录」页里有 MCP 地址和一行接入命令。只读的工具外部 AI 直接能调，会改东西的要你先批准。还没有真的接过一个 MCP 客户端，只用测试验过。" },
        { id: "calls", needs: "tools", title: "工具调用记录", go: "#/tools/calls", action: "看记录",
          text: "助手和外部 AI 每调用一次工具都记一条：谁调的、成没成、参数，留 30 天。工具目录里写着每个工具会做什么、外部 AI 能不能直接调。" },
      ],
    },
    {
      id: "ui", title: "界面",
      items: [
        { id: "shell", title: "终端式的外壳", go: "#/market", action: "去行情页",
          text: "右边是助手面板，可以一边看行情、回测一边问，窗口不够宽时收成抽屉；再窄就一次一页，顶上一排是各个模块，手机上是底部的标签栏。" },
        { id: "workspace", needs: "workspace", title: "工作区：几个模块拼在一起看",
          text: "窗口够宽时顶栏是工作区的标签。工作区里可以把模块拖成左右、上下几块（标签上右键也能拆），存起来下次接着用，几个窗口、几台设备看到的是同一份。" },
        { id: "palette", title: "命令面板", run: "palette", action: "打开命令面板",
          text: "按 Ctrl K（Mac 上是 ⌘K）打开，输入名称、代码或拼音，跳到任何一页、任何一只股票，把模块加进工作区，或者做当前页能做的事。" },
        { id: "context", title: "带着正在看的东西问助手",
          text: "在行情、回测、价格行为这些页上打开助手，它知道你正在看哪只股票、哪次结果；输入框上方写着这次带了什么。" },
        { id: "look", title: "重新定过的深浅色",
          text: "颜色、字号、间距按一套终端的规范重新定过，深色、浅色两套都单独核对过文字的对比度。" },
      ],
    },
  ],
};
