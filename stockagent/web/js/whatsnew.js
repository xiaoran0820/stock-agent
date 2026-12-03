// 新功能页的内容（版式在 views/whatsnew.js）。以后每一期在这里换掉 EDITION，id 换一个新的，
// 导航上的小点就会对看过旧一期的人重新出现。这一轮不改版本号，这一期按季节和名字标。
//
// 每条：id；title 一句话；text 两行以内的说明；needs 要后端已经有的功能（/api/status 的 features，没有就不显示）；
// go 和 action：「去试试」去哪、按钮上写什么（没有就不放按钮）；run 换成一段动作（比如重新打开引导）。
// 只写已经做好、能用的东西：后端还没接上的条目靠 needs 藏起来，不提前宣布。

export const EDITION = {
  id: "2026-winter",
  season: "2026 冬",
  name: "选股与策略",
  // 最要紧的几条（按顺序，看不到的跳过，最多 3 条）
  top: ["screen", "signals", "screen-track", "guide", "terms"],
  chapters: [
    {
      id: "screen", title: "选股",
      items: [
        { id: "screen", needs: "screen", title: "按规则选股", go: "#/screen", action: "去选股",
          text: "从沪深300、中证500、全部 A 股、港股主板或者你的自选股里，挑出符合一条规则的股票。每种现成的策略都写明了规则、为什么有人这么选、有什么局限。" },
        { id: "screen-custom", needs: "screen", title: "自己搭条件", run: "screen-custom", action: "去搭条件",
          text: "市盈率、换手率、近 N 日涨跌这些数据随意组合，同时满足的才算；还能加一条按日 K 判断的技术条件，比如收盘价站上 60 日均线。" },
        { id: "screen-track", needs: "screen", title: "选股记录和之后的涨跌", run: "screen-runs", action: "看选股记录",
          text: "每次选股都会记下来。过几天回来，能看到这批股票后来涨跌多少、和同期的指数比怎样；不复权、样本少这些说明都列在旁边。" },
        { id: "chat-screen", needs: "screen", title: "助手也会选股、看信号", go: "#/chat", action: "去助手",
          text: "接入 AI 助手以后，可以直接说「从沪深300 里按低估值选几只」「茅台现在各个策略是什么信号」，结果以卡片显示，点开是完整的规则和说明。" },
      ],
    },
    {
      id: "signals", title: "买卖策略",
      items: [
        { id: "signals", needs: "signals", title: "个股的策略信号", run: "signals", action: "看一只股票的信号",
          text: "个股详情里多了「策略信号」一栏：几种买卖规则按已经收盘的日 K 现在各是什么状态、从哪天开始，旁边是各自的历史回测和买入持有；点一行带着股票和策略去回测。" },
        { id: "watch-signals", needs: "signals", title: "自选股的信号视图", run: "watch-signals", action: "切到信号视图",
          text: "自选列表可以从「行情」切到「信号」：选一个策略，每只自选股现在是持有还是空仓、从哪天开始，最近一根日 K 上变了的排在前面。" },
      ],
    },
    {
      id: "ui", title: "界面",
      items: [
        { id: "guide", title: "从这里开始", run: "guide", action: "重新看一遍",
          text: "第一次打开时，行情页顶上列出几步：加一只自选股、看它的策略信号、跑一次选股、回测一个策略、接入助手。每步一个按钮，带你过去并填好例子，做完自动收起。" },
        { id: "today", title: "今日要点", go: "#/market", action: "去行情页",
          text: "行情页顶上最多四条，每条点了就过去：自选里信号刚变的、今天涨跌最大的、最近一次选股之后的涨跌、最新的重要快讯。哪条都没有就不显示。" },
        { id: "terms", title: "名词解释", go: "#/backtest", action: "去回测页看看",
          text: "夏普比率、最大回撤、换手率、市盈率这类词下面有虚线，点一下或者鼠标停一会儿，旁边出一句大白话的解释。" },
        { id: "footnotes", title: "脚注", go: "#/backtest", action: "去回测页看看",
          text: "回测结果里的口径、局限和数据说明排成带编号的脚注，放在结果末尾；正文里点 [1] 就能跳过去。" },
        { id: "layout", title: "新的版式",
          text: "每页一个大标题和一句话的状态；编号、脚注、目录用等宽字体；左侧导航带编号；按钮都写成要做的动作。" },
        { id: "whatsnew", title: "新功能页",
          text: "就是这一页。以后每一期的更新都列在这里；有没看过的，设置入口上会有一个小点。" },
      ],
    },
    {
      id: "fixes", title: "修正",
      items: [
        { id: "auth", title: "访问口令更可靠",
          text: "改了访问口令以后，之前登录过的设备都要重新登录；没设口令时只认本机地址，别的网页借浏览器读写的路被堵上了。" },
        { id: "startup", title: "启动设置的两处小毛病",
          text: "端口号超出 1~65535 时，提示直接说是端口的问题；设置里的数字写成 inf、nan 时退回默认值，不再让页面打不开。" },
        { id: "maclog", title: "Mac 版的出错记录",
          text: "从访达打开的 Mac 版启动失败时，出错窗口里说的 desktop.log 现在真的会写出来，方便查原因。" },
      ],
    },
  ],
};
