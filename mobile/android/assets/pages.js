/* Observation pages: main book, options, VaR, MCR, sector, product, NAV, exposure. */
(function (root) {
  const C = root.MomCore;
  const B = root.MomBook;
  const R = root.MomRisk;
  const G = root.MomCharts;
  const ui = {
    mainTab: "positions",
    pickedAccount: "",
    allAccounts: false,
    optionQuery: "",
    optionAccount: "全部",
    optionDir: "合计",
    revealAccount: "",
    navAccount: "",
    navCompare: "",
    navRange: "month",
    navMode: "return",
    navCapital: "fixed",
    navBench: "none",
    navAlign: false,
    navCursor: null,
    exposureAccount: "",
    exposureBook: "",
    varView: "product",
    varSort: "marginal",
    sectorPnl: "total",
    productPnl: "total",
    openHold: {},
    opens: {},
    navBook: null,
    bench: {},
    mcrHistory: null,
    mcrGroup: "",
    mcrHistoryAt: 0,
    mcrHistoryBusy: "",
    mcrBars: [],
    mcrFull: "",
    navTape: {},
    navTapeDay: "",
    marketVol: {},
    loaded: {},
  };

  function emptyBook() {
    return !B.state.ok ? (B.state.error || "正在读取服务器融航…") : "";
  }

  function stampVar() {
    const accounts = C.filterGroup(B.state.accounts);
    const positions = C.filterGroup(B.state.positions);
    if (!R.model.ready) return;
    const found = R.componentVars(positions);
    const own = R.ownComponentVars(positions);
    if (!found) return;
    const names = accounts.map(function (row) { return row.account; });
    const share = R.shares(found.accounts, names);
    B.state.accounts.forEach(function (row) {
      if (!C.inGroup(row.account, C.state.group)) {
        delete row.var; delete row.var_share; delete row.own_var; delete row.own_var_share;
        return;
      }
      row.var = found.accounts[row.account] || 0;
      row.var_share = share[row.account] || 0;
      row.own_var = own[row.account] || 0;
      row.own_var_share = 1;
    });
    B.state.positions.forEach(function (row, index) {
      row.var = found.rows[index];
    });
  }

  function accountCells(row) {
    const equity = Number(row.equity) || 0;
    const margin = Number(row.margin) || 0;
    const risk = equity ? (margin + (Number(row.frozen_m) || 0)) / equity : 0;
    const ratio = margin ? (Number(row.pos) || 0) / margin : 0;
    const net = (Number(row.close) || 0) - (Number(row.fee) || 0);
    return {
      _key: row.account,
      _mark: (row.force > 0 && equity <= row.force) ? "danger" : (row.warn > 0 && equity <= row.warn) ? "warn" : "",
      _sort: {
        account: row.account,
        equity: equity,
        margin: margin,
        pos: Number(row.pos) || 0,
        close: Number(row.close) || 0,
        fee: Number(row.fee) || 0,
        available: Number(row.available) || 0,
        risk: risk,
        net: net,
        var: row.var == null ? null : Number(row.var),
        var_share: row.var_share == null ? null : Number(row.var_share),
        own_var: row.own_var == null ? null : Number(row.own_var),
      },
      account: row.account,
      equity: C.money(equity),
      margin: C.money(margin),
      pos: { text: C.money(row.pos), tone: C.tone(row.pos) },
      close: { text: C.money(row.close), tone: C.tone(row.close) },
      fee: C.money(row.fee),
      available: C.money(row.available),
      risk: C.pct(risk),
      net: { text: C.money(net), tone: C.tone(net) },
      var: row.var == null ? "" : C.money(row.var),
      var_share: row.var_share == null ? "" : C.pct(row.var_share),
      own_var: row.own_var == null ? "" : C.money(row.own_var),
    };
  }

  function sumField(rows, key) {
    return rows.reduce(function (sum, row) { return sum + (Number(row[key]) || 0); }, 0);
  }

  function sideLots(rows) {
    let buy = 0;
    let sell = 0;
    rows.forEach(function (row) {
      const volume = Number(row.volume) || 0;
      if (row.side === "买") buy += volume;
      else if (row.side === "卖") sell += volume;
    });
    return { buy: buy, sell: sell, text: "买:" + C.qty(buy) + " 卖:" + C.qty(sell) };
  }

  function accountTotal(rows) {
    const equity = sumField(rows, "equity");
    const margin = sumField(rows, "margin");
    const frozen = sumField(rows, "frozen_m");
    const pos = sumField(rows, "pos");
    const close = sumField(rows, "close");
    const risk = equity ? (margin + frozen) / equity : 0;
    const hasVar = rows.some(function (row) { return row.var != null; });
    return {
      account: "合计 " + rows.length,
      equity: C.money(equity),
      margin: C.money(margin),
      pos: { text: C.money(pos), tone: C.tone(pos) },
      close: { text: C.money(close), tone: C.tone(close) },
      fee: C.money(sumField(rows, "fee")),
      available: C.money(sumField(rows, "available")),
      risk: C.pct(risk),
      var: hasVar ? C.money(sumField(rows, "var")) : "",
      var_share: hasVar ? C.pct(sumField(rows, "var_share")) : "",
      own_var: hasVar ? C.money(sumField(rows, "own_var")) : "",
    };
  }

  function positionTotal(rows, showAccount) {
    const sides = sideLots(rows);
    const day = sumField(rows, "day_pnl");
    const trade = sumField(rows, "trade_pnl");
    const hasVar = rows.some(function (row) { return row.var != null; });
    return {
      account: showAccount ? "合计 " + rows.length : "",
      instrument: showAccount ? "" : "合计 " + rows.length,
      side: sides.text,
      volume: C.qty(sumField(rows, "volume")),
      last_price: "",
      day_pnl: { text: C.money(day), tone: C.tone(day) },
      trade_pnl: { text: C.money(trade), tone: C.tone(trade) },
      margin: C.money(sumField(rows, "margin")),
      var: hasVar ? C.money(sumField(rows, "var")) : "",
    };
  }

  function fillTotal(rows, showAccount) {
    const sides = sideLots(rows);
    return {
      account: showAccount ? "合计 " + rows.length : "",
      instrument: showAccount ? "" : "合计 " + rows.length,
      side: sides.text,
      volume: C.qty(sumField(rows, "volume")),
      open_price: "",
      last_price: "",
    };
  }

  function tradeTotal(rows, showAccount) {
    const sides = sideLots(rows);
    return {
      account: showAccount ? "合计 " + rows.length : "",
      instrument: showAccount ? "" : "合计 " + rows.length,
      side: sides.text,
      offset: "",
      price: "",
      volume: C.qty(sumField(rows, "volume")),
      when: "",
    };
  }

  function orderTotal(rows, showAccount) {
    return {
      account: showAccount ? "合计 " + rows.length : "",
      instrument: showAccount ? "" : "合计 " + rows.length,
      side: "",
      offset: "",
      price: "",
      original: C.qty(rows.reduce(function (sum, row) {
        return sum + (Number(row.original || row.volume) || 0);
      }, 0)),
      status: "",
      when: "",
    };
  }

  function positionCells(row, equity) {
    const last = Number(row.last_price) || 0;
    return {
      _key: row.account + "|" + row.instrument + "|" + row.side,
      _sort: {
        account: row.account,
        instrument: row.instrument,
        side: row.side,
        volume: Number(row.volume) || 0,
        last_price: last,
        day_pnl: Number(row.day_pnl) || 0,
        trade_pnl: Number(row.trade_pnl) || 0,
        margin: Number(row.margin) || 0,
        var: row.var == null ? null : Number(row.var),
      },
      account: row.account,
      instrument: row.instrument,
      name: row.name || B.state.names[row.instrument] || "",
      side: { text: row.side, tone: row.side === "买" ? "up" : row.side === "卖" ? "dn" : "" },
      volume: C.qty(row.volume),
      last_price: last ? C.money2(last) : "",
      day_pnl: { text: C.money(row.day_pnl), tone: C.tone(row.day_pnl) },
      trade_pnl: { text: C.money(row.trade_pnl), tone: C.tone(row.trade_pnl) },
      margin: C.money(row.margin),
      market_value: C.money(row.market_value),
      var: row.var == null ? "" : C.money(row.var),
    };
  }

  function keepScroll(host, paint) {
    const wrap = host.querySelector(".table-wrap");
    const top = wrap ? wrap.scrollTop : 0;
    const left = wrap ? wrap.scrollLeft : 0;
    paint();
    const next = host.querySelector(".table-wrap");
    if (next && next !== wrap) {
      next.scrollTop = top;
      next.scrollLeft = left;
    }
  }

  function jumpAccount(query, quiet) {
    const text = String(query || "").trim().toLowerCase();
    if (!text) return;
    const pool = B.state.accounts || [];
    const grouped = C.filterGroup(pool);
    function match(rows) {
      return rows.find(function (row) { return String(row.account).toLowerCase() === text; })
        || rows.find(function (row) { return String(row.account).toLowerCase().indexOf(text) === 0; })
        || rows.find(function (row) { return String(row.account).toLowerCase().indexOf(text) >= 0; });
    }
    let hit = match(grouped);
    if (!hit) {
      hit = match(pool);
      if (hit) {
        C.state.group = "all";
        C.storeSave("group", "all");
        document.querySelectorAll("#group-pick button").forEach(function (button) {
          button.classList.toggle("active", button.getAttribute("data-group") === "all");
        });
      }
    }
    if (!hit) {
      if (!quiet) C.showNotice("没有这个账号");
      return;
    }
    ui.pickedAccount = hit.account;
    ui.allAccounts = false;
    ui.revealAccount = hit.account;
    renderMain(true);
  }

  function ensurePicked(accounts) {
    if (accounts.length && (!ui.pickedAccount || !accounts.some(function (row) { return row.account === ui.pickedAccount; }))) {
      ui.pickedAccount = accounts[0].account;
    }
    if (!accounts.length) ui.pickedAccount = "";
  }

  function rowsForDetail(rows) {
    const grouped = C.filterGroup(rows);
    if (ui.allAccounts) return grouped;
    return grouped.filter(function (row) { return row.account === ui.pickedAccount; });
  }

  function detailAccountLabel() {
    if (!ui.allAccounts) return ui.pickedAccount || "";
    if (C.state.group === "rc") return "全部RC账户";
    if (C.state.group === "rx") return "全部RX账户";
    return "全部账户";
  }

  function lastPrices() {
    const prices = {};
    B.state.positions.forEach(function (row) {
      const price = Number(row.last_price) || 0;
      if (price) prices[row.instrument] = price;
    });
    return prices;
  }

  function fillFromPosition(pos) {
    const volume = Number(pos.volume) || 0;
    const today = pos.today_known ? Number(pos.today) : null;
    let kind = "";
    if (today === volume) kind = "今仓";
    else if (today === 0) kind = "昨仓";
    function real(price) {
      const value = Number(price);
      return value >= 0.01 && value < 1e7 ? value : 0;
    }
    return {
      account: pos.account,
      instrument: pos.instrument,
      side: pos.side,
      hedge: pos.hedge || "",
      volume: volume,
      open_price: real(pos.day_avg) || real(pos.trade_avg) || real(pos.avg_price),
      trade_id: "",
      margin: pos.margin,
      kind: kind,
      exchange: pos.exchange || B.state.exchanges[pos.instrument] || "",
      last_price: real(pos.last_price),
      name: pos.name || B.state.names[pos.instrument] || "",
    };
  }

  function visibleFills() {
    const fills = rowsForDetail(B.state.fills);
    const positions = rowsForDetail(B.state.positions);
    const covered = {};
    fills.forEach(function (row) { covered[row.account] = true; });
    const raws = fills.slice();
    positions.forEach(function (row) {
      if (!covered[row.account]) raws.push(fillFromPosition(row));
    });
    const prices = lastPrices();
    raws.forEach(function (row) {
      if (!row.last_price && prices[row.instrument]) row.last_price = prices[row.instrument];
      if (!row.name) row.name = B.state.names[row.instrument] || "";
    });
    return raws;
  }

  function renderMain(force) {
    stampVar();
    const host = C.$("main-body");
    const accountHost = C.$("main-accounts");
    const summary = C.$("main-summary");
    const paint = !!force;
    const accounts = C.filterGroup(B.state.accounts);
    ensurePicked(accounts);
    const equity = accounts.reduce(function (sum, row) { return sum + (Number(row.equity) || 0); }, 0);
    const margin = accounts.reduce(function (sum, row) { return sum + (Number(row.margin) || 0); }, 0);
    const pos = accounts.reduce(function (sum, row) { return sum + (Number(row.pos) || 0); }, 0);
    const close = accounts.reduce(function (sum, row) { return sum + (Number(row.close) || 0); }, 0);
    const book = R.liveBook(R.reportPositions(C.filterGroup(B.state.positions)));
    const varText = R.model.ready ? C.money(R.portfolioVar(book)) : "—";
    summary.textContent = emptyBook() || ("动态权益 " + C.money(equity) + "    保证金 " + C.money(margin)
      + "    持盈 " + C.money(pos) + "    平盈 " + C.money(close) + "    组合VaR " + varText);
    const fold = C.foldOpen();
    const accountCols = fold
      ? [
        { key: "account", title: "账号" }, { key: "equity", title: "动态权益", align: "e" },
        { key: "margin", title: "保证金", align: "e" }, { key: "pos", title: "持盈", align: "e" },
        { key: "close", title: "平盈", align: "e" }, { key: "available", title: "可用", align: "e" },
        { key: "risk", title: "风险度", align: "e" }, { key: "var", title: "母层VaR", align: "e" },
        { key: "var_share", title: "母层风贡", align: "e" }, { key: "own_var", title: "子层VaR", align: "e" },
      ]
      : [
        { key: "account", title: "账号" }, { key: "equity", title: "动态权益", align: "e" },
        { key: "margin", title: "保证金", align: "e" }, { key: "pos", title: "持盈", align: "e" },
        { key: "var_share", title: "母层风贡", align: "e" },
      ];
    const reveal = ui.revealAccount || "";
    ui.revealAccount = "";
    keepScroll(accountHost, function () {
      C.table(accountHost, accountCols, accounts.map(accountCells), {
        empty: emptyBook() || "没有符合条件的账户",
        picked: ui.allAccounts ? "" : ui.pickedAccount,
        total: accounts.length ? accountTotal(accounts) : null,
        sortId: "main-accounts",
        defaultSort: "var_share",
        defaultDir: -1,
        revealKey: reveal,
        force: paint,
        onPick: function (row) {
          ui.pickedAccount = row._key;
          ui.allAccounts = false;
          renderMain(true);
        },
      });
    });
    const tabs = [
      ["positions", "当前持仓"],
      ["fills", "持仓明细"],
      ["trades", "成交明细"],
      ["orders", "所有报单"],
      ["local", "本地报单"],
    ];
    const tabNames = {
      positions: "当前持仓", fills: "持仓明细", trades: "成交明细", orders: "所有报单", local: "本地报单",
    };
    if (!tabNames[ui.mainTab]) ui.mainTab = "positions";
    const nav = C.$("main-tabs");
    if (nav.getAttribute("data-ready") !== "1") {
      nav.innerHTML = "";
      tabs.forEach(function (item) {
        const button = document.createElement("button");
        button.textContent = item[1];
        button.setAttribute("data-tab", item[0]);
        button.onclick = function () { ui.mainTab = item[0]; renderMain(true); };
        nav.appendChild(button);
      });
      nav.setAttribute("data-ready", "1");
    }
    Array.prototype.forEach.call(nav.querySelectorAll("button"), function (button) {
      button.className = button.getAttribute("data-tab") === ui.mainTab ? "active" : "";
    });
    const caption = C.$("main-caption");
    const accountLabel = detailAccountLabel();
    caption.textContent = accountLabel ? (tabNames[ui.mainTab] + "　" + accountLabel) : tabNames[ui.mainTab];
    const allBtn = C.$("main-all");
    allBtn.classList.toggle("active", ui.allAccounts);
    const showAccount = ui.allAccounts;
    if (ui.mainTab === "positions") {
      const equityOf = {};
      B.state.accounts.forEach(function (row) { equityOf[row.account] = Number(row.equity) || 0; });
      const cols = fold
        ? [
          { key: "instrument", title: "合约" }, { key: "side", title: "买卖" },
          { key: "volume", title: "持仓量", align: "e" }, { key: "last_price", title: "最新价", align: "e" },
          { key: "day_pnl", title: "逐日浮盈", align: "e" }, { key: "trade_pnl", title: "逐笔浮盈", align: "e" },
          { key: "margin", title: "占用保证金", align: "e" }, { key: "var", title: "母层VaR", align: "e" },
        ]
        : [
          { key: "instrument", title: "合约" }, { key: "side", title: "买卖" },
          { key: "volume", title: "持仓", align: "e" }, { key: "day_pnl", title: "浮盈", align: "e" },
        ];
      if (showAccount) cols.unshift({ key: "account", title: "账号" });
      const positions = rowsForDetail(B.state.positions);
      keepScroll(host, function () {
        C.table(host, cols, positions.map(function (row) {
          return positionCells(row, equityOf[row.account]);
        }), {
          empty: emptyBook() || "没有持仓",
          total: positions.length ? positionTotal(positions, showAccount) : null,
          sortId: "main-positions",
          force: paint,
        });
      });
      return;
    }
    if (ui.mainTab === "fills") {
      const cols = [
        { key: "instrument", title: "合约" }, { key: "side", title: "方向" },
        { key: "volume", title: "手数", align: "e" }, { key: "open_price", title: "开仓价", align: "e" },
        { key: "last_price", title: "最新价", align: "e" },
      ];
      if (showAccount) cols.unshift({ key: "account", title: "账号" });
      const fills = visibleFills();
      keepScroll(host, function () {
        C.table(host, cols, fills.map(function (row) {
          return {
            account: row.account, instrument: row.instrument, side: row.side,
            volume: C.qty(row.volume), open_price: C.money2(row.open_price), last_price: C.money2(row.last_price),
            _sort: {
              account: row.account, instrument: row.instrument, side: row.side,
              volume: Number(row.volume) || 0, open_price: Number(row.open_price) || 0,
              last_price: Number(row.last_price) || 0,
            },
          };
        }), {
          empty: emptyBook() || "没有持仓明细",
          total: fills.length ? fillTotal(fills, showAccount) : null,
          sortId: "main-fills",
          force: paint,
        });
      });
      return;
    }
    if (ui.mainTab === "trades") {
      const cols = [
        { key: "instrument", title: "合约" }, { key: "side", title: "买卖" },
        { key: "offset", title: "开平" }, { key: "price", title: "成交价格", align: "e" },
        { key: "volume", title: "成交数量", align: "e" }, { key: "when", title: "成交时间" },
      ];
      if (showAccount) cols.unshift({ key: "account", title: "账号" });
      const trades = rowsForDetail(B.state.trades);
      keepScroll(host, function () {
        C.table(host, cols, trades.map(function (row) {
          return {
            account: row.account, instrument: row.instrument, side: row.side, offset: row.offset,
            price: C.money2(row.price), volume: C.qty(row.volume), when: row.when || "",
            _sort: {
              account: row.account, instrument: row.instrument, side: row.side, offset: row.offset,
              price: Number(row.price) || 0, volume: Number(row.volume) || 0, when: row.when || "",
            },
          };
        }), {
          empty: emptyBook() || "没有成交明细",
          total: trades.length ? tradeTotal(trades, showAccount) : null,
          sortId: "main-trades",
          force: paint,
        });
      });
      return;
    }
    const source = ui.mainTab === "orders" ? B.state.orders : B.state.localOrders;
    const cols = [
      { key: "instrument", title: "合约" }, { key: "side", title: "买卖" },
      { key: "offset", title: "开平" }, { key: "price", title: "价格", align: "e" },
      { key: "original", title: "数量", align: "e" }, { key: "status", title: "状态" }, { key: "when", title: "时间" },
    ];
    if (showAccount) cols.unshift({ key: "account", title: "账号" });
    const orders = rowsForDetail(source);
    keepScroll(host, function () {
      C.table(host, cols, orders.map(function (row) {
        return {
          account: row.account, instrument: row.instrument, side: row.side, offset: row.offset,
          price: C.money2(row.price), original: C.qty(row.original || row.volume), status: row.status || "",
          when: row.when || "",
          _sort: {
            account: row.account, instrument: row.instrument, side: row.side, offset: row.offset,
            price: Number(row.price) || 0, original: Number(row.original || row.volume) || 0,
            status: row.status || "", when: row.when || "",
          },
        };
      }), {
        empty: emptyBook() || "没有报单",
        total: orders.length ? orderTotal(orders, showAccount) : null,
        sortId: ui.mainTab === "orders" ? "main-orders" : "main-local",
        force: paint,
      });
    });
  }

  async function ensureOpens() {
    if (ui.loaded.opens) return;
    const payload = await C.siteGet("/ma/api/mom-analysis/option-positions");
    if (payload && payload.ok) ui.opens = R.packOpens(payload).book;
    ui.loaded.opens = true;
  }

  async function renderOption() {
    await ensureOpens();
    const host = C.$("option-body");
    const positions = C.filterGroup(B.state.positions);
    const fills = C.filterGroup(B.state.fills);
    let rows = R.buildOptionRows(positions, fills, ui.opens, C.sessionDay());
    const accounts = ["全部"].concat(Array.from(new Set(rows.map(function (row) { return row.account; }))).sort());
    const pick = C.$("option-account");
    if (pick && pick.getAttribute("data-ready") !== accounts.join(",")) {
      pick.innerHTML = "";
      accounts.forEach(function (name) {
        const option = document.createElement("option");
        option.value = name;
        option.textContent = name;
        pick.appendChild(option);
      });
      pick.value = accounts.indexOf(ui.optionAccount) >= 0 ? ui.optionAccount : "全部";
      pick.setAttribute("data-ready", accounts.join(","));
    }
    const query = (C.$("option-query").value || "").trim().toLowerCase();
    rows = rows.filter(function (row) {
      if (ui.optionAccount !== "全部" && row.account !== ui.optionAccount) return false;
      if (query && String(row.contract).toLowerCase().indexOf(query) < 0) return false;
      return true;
    });
    const pnl = rows.reduce(function (sum, row) { return sum + (Number(row.floating_pnl) || 0); }, 0);
    C.$("option-summary").textContent = emptyBook() || (rows.length + " 笔    浮动盈亏 " + C.money(pnl));
    paintOptionCharts(rows);
    const fold = C.foldOpen();
    C.table(host, fold ? [
      { key: "contract", title: "合约" }, { key: "account", title: "账户" },
      { key: "long_lots", title: "买持仓", align: "e" }, { key: "short_lots", title: "卖持仓", align: "e" },
      { key: "last", title: "现价", align: "e" }, { key: "trade_date", title: "成交日期" },
      { key: "margin", title: "保证金", align: "e" }, { key: "floating_pnl", title: "浮动盈亏", align: "e" },
    ] : [
      { key: "contract", title: "合约" }, { key: "account", title: "账户" },
      { key: "lots", title: "持仓", align: "e" }, { key: "last", title: "现价", align: "e" },
      { key: "floating_pnl", title: "浮盈", align: "e" },
    ], rows.map(function (row) {
      return {
        contract: row.contract,
        account: row.account,
        long_lots: C.qty(row.long_lots),
        short_lots: C.qty(row.short_lots),
        lots: C.qty(row.long_lots || row.short_lots),
        last: row.last ? C.money2(row.last) : "",
        trade_date: row.trade_date || "",
        margin: C.money(row.margin),
        floating_pnl: { text: row.floating_pnl == null ? "" : C.money(row.floating_pnl), tone: C.tone(row.floating_pnl) },
        _sort: {
          contract: row.contract, account: row.account,
          long_lots: Number(row.long_lots) || 0, short_lots: Number(row.short_lots) || 0,
          lots: Number(row.long_lots || row.short_lots) || 0,
          last: Number(row.last) || 0, trade_date: row.trade_date || "",
          margin: Number(row.margin) || 0,
          floating_pnl: row.floating_pnl == null ? null : Number(row.floating_pnl),
        },
      };
    }), {
      empty: emptyBook() || "没有期权持仓",
      sortId: "option-body",
      total: rows.length ? {
        contract: "合计",
        account: "",
        long_lots: C.qty(sumField(rows, "long_lots")),
        short_lots: C.qty(sumField(rows, "short_lots")),
        lots: C.qty(rows.reduce(function (sum, row) {
          return sum + (Number(row.long_lots) || Number(row.short_lots) || 0);
        }, 0)),
        last: "",
        trade_date: "",
        margin: C.money(sumField(rows, "margin")),
        floating_pnl: { text: C.money(pnl), tone: C.tone(pnl) },
      } : null,
    });
  }

  function optionPnlBars(rows, direction, kind) {
    const totals = {};
    const labels = {};
    rows.forEach(function (row) {
      if (direction === "买方" && !row.long_lots) return;
      if (direction === "卖方" && !row.short_lots) return;
      if (row.floating_pnl == null) return;
      let key;
      let label;
      if (kind === "account") {
        key = row.account || "";
        label = key;
      } else {
        key = String(row.product || "").toUpperCase();
        const name = row.product_name || C.PROD_NAMES[key] || "";
        label = name ? (key + " " + name) : key;
      }
      if (!key) return;
      totals[key] = (totals[key] || 0) + Math.round(Number(row.floating_pnl) || 0);
      labels[key] = label;
    });
    return Object.keys(totals).sort(function (a, b) { return totals[b] - totals[a]; }).map(function (key) {
      return [labels[key], totals[key]];
    });
  }

  function paintOptionCharts(rows) {
    const dirHost = C.$("option-dir");
    if (dirHost) {
      Array.prototype.forEach.call(dirHost.querySelectorAll("button"), function (button) {
        button.className = button.getAttribute("data-dir") === ui.optionDir ? "active" : "";
      });
    }
    const accounts = optionPnlBars(rows, ui.optionDir, "account");
    const products = optionPnlBars(rows, ui.optionDir, "product");
    const acctTotal = accounts.reduce(function (sum, item) { return sum + item[1]; }, 0);
    const prodTotal = products.reduce(function (sum, item) { return sum + item[1]; }, 0);
    const acctNode = C.$("option-acct-total");
    const prodNode = C.$("option-prod-total");
    if (acctNode) {
      acctNode.textContent = C.money(acctTotal);
      acctNode.style.color = acctTotal >= 0 ? "var(--up)" : "var(--dn)";
    }
    if (prodNode) {
      prodNode.textContent = C.money(prodTotal);
      prodNode.style.color = prodTotal >= 0 ? "var(--up)" : "var(--dn)";
    }
    G.vBars(C.$("option-acct-chart"), {
      categories: accounts.map(function (item) { return item[0]; }),
      series: [{
        values: accounts.map(function (item) { return item[1]; }),
        color: accounts.map(function (item) { return item[1] >= 0 ? "#d92d20" : "#079455"; }),
      }],
      signed: true,
      empty: "暂无期权浮动盈亏数据",
    });
    G.vBars(C.$("option-prod-chart"), {
      categories: products.map(function (item) { return item[0]; }),
      series: [{
        values: products.map(function (item) { return item[1]; }),
        color: products.map(function (item) { return item[1] >= 0 ? "#d92d20" : "#079455"; }),
      }],
      signed: true,
      empty: "暂无期权浮动盈亏数据",
    });
  }

  function sortVarBook(book, accounts, found) {
    const rows = book.slice();
    if (ui.varView === "account") {
      const list = accounts.slice();
      if (ui.varSort === "margin") list.sort(function (a, b) { return b.margin - a.margin; });
      else if (ui.varSort === "name") list.sort(function (a, b) { return String(a.account).localeCompare(String(b.account)); });
      else list.sort(function (a, b) { return Math.abs(found.accounts[b.account] || 0) - Math.abs(found.accounts[a.account] || 0); });
      return list;
    }
    if (ui.varSort === "mv_abs") rows.sort(function (a, b) { return Math.abs(b.mv) - Math.abs(a.mv); });
    else if (ui.varSort === "mv") rows.sort(function (a, b) { return b.mv - a.mv; });
    else if (ui.varSort === "sigma") rows.sort(function (a, b) {
      return (R.model.sigma[b.prod] || 0) - (R.model.sigma[a.prod] || 0);
    });
    else if (ui.varSort === "prod") rows.sort(function (a, b) { return a.prod.localeCompare(b.prod); });
    else {
      const weights = R.model.ready ? R.varPies(book).products : [];
      const share = {};
      weights.forEach(function (item) { share[item[2]] = item[1]; });
      rows.sort(function (a, b) { return (share[b.prod] || 0) - (share[a.prod] || 0) || Math.abs(b.mv) - Math.abs(a.mv); });
    }
    return rows;
  }

  function fillVarSort() {
    const pick = C.$("var-sort");
    if (!pick) return;
    const items = ui.varView === "account"
      ? [["marginal", "按账户边际贡献"], ["margin", "按保证金占用"], ["name", "账户名"]]
      : [["marginal", "按边际波动贡献"], ["mv_abs", "按持仓净市值"], ["mv", "按市值（多先）"], ["sigma", "按波动率"], ["prod", "按品种代码"]];
    const key = items.map(function (item) { return item[0]; }).join(",");
    if (pick.getAttribute("data-ready") !== ui.varView + key) {
      pick.innerHTML = "";
      items.forEach(function (item) {
        const option = document.createElement("option");
        option.value = item[0];
        option.textContent = item[1];
        pick.appendChild(option);
      });
      pick.setAttribute("data-ready", ui.varView + key);
    }
    if (items.every(function (item) { return item[0] !== ui.varSort; })) ui.varSort = "marginal";
    pick.value = ui.varSort;
    C.$("var-view-prod").className = ui.varView === "product" ? "active" : "";
    C.$("var-view-acct").className = ui.varView === "account" ? "active" : "";
  }

  function renderVar() {
    const positions = R.reportPositions(C.filterGroup(B.state.positions));
    const book = R.liveBook(positions);
    const accounts = R.liveAccounts(positions);
    const total = R.model.ready ? R.portfolioVar(book) : 0;
    C.$("var-summary").textContent = emptyBook()
      || ("模型 " + (R.model.asOf || "—") + "    1日VaR " + (R.model.ready ? C.money(total) : "—")
        + "    品种 " + book.length + "    账户 " + accounts.length);
    fillVarSort();
    const found = R.componentVars(positions) || { accounts: {} };
    const names = accounts.map(function (row) { return row.account; });
    const share = R.shares(found.accounts, names);
    const ordered = sortVarBook(book, accounts, found);
    if (ui.varView === "account") {
      G.sandboxBars(C.$("var-chart"), ordered, { mode: "account", empty: emptyBook() || "暂无账户保证金" });
    } else {
      G.sandboxBars(C.$("var-chart"), ordered.map(function (row) {
        return { prod: row.prod, label: C.productLabel(row.prod), mv: row.mv, lots: row.lots };
      }), { mode: "product", empty: emptyBook() || "暂无期货持仓" });
    }
    const pies = R.varPies(book);
    G.pie(C.$("var-prod-pie"), "品种边际波动贡献占比(%)（沙盒持仓）", pies.products.map(function (item) {
      return [item[0], item[1]];
    }), { override: C.productLabel("IM"), overrideColor: "#ef4444" });
    G.pie(C.$("var-sector-pie"), "板块边际波动贡献占比(%)（沙盒持仓）", pies.sectors, {
      override: "股指", overrideColor: "#ef4444",
    });
    C.table(C.$("var-body"), [
      { key: "prod", title: "品种" }, { key: "mv", title: "净市值", align: "e" },
      { key: "lots", title: "净手数", align: "e" }, { key: "sigma", title: "波动", align: "e" },
    ], book.map(function (row) {
      return {
        prod: C.productLabel(row.prod),
        mv: { text: C.money(row.mv), tone: C.tone(row.mv) },
        lots: C.qty(row.lots),
        sigma: R.model.sigma[row.prod] ? (R.model.sigma[row.prod] * 100).toFixed(2) + "%" : "",
        _sort: {
          prod: C.productLabel(row.prod), mv: Number(row.mv) || 0, lots: Number(row.lots) || 0,
          sigma: R.model.sigma[row.prod] || 0,
        },
      };
    }), { empty: emptyBook() || "没有期货持仓", sortId: "var-body" });
    C.table(C.$("var-accounts"), [
      { key: "account", title: "账户" }, { key: "margin", title: "保证金", align: "e" },
      { key: "var", title: "边际VaR", align: "e" }, { key: "share", title: "风贡", align: "e" },
    ], accounts.map(function (row) {
      return {
        account: row.account,
        margin: C.money(row.margin),
        var: C.money(found.accounts[row.account] || 0),
        share: C.pct(share[row.account] || 0),
        _sort: {
          account: row.account, margin: Number(row.margin) || 0,
          var: Number(found.accounts[row.account] || 0), share: Number(share[row.account] || 0),
        },
      };
    }), { empty: "没有账户", sortId: "var-accounts" });
  }

  const PRODUCT_SOFT = 30;
  const PRODUCT_HARD = 50;
  const SECTOR_SOFT = 50;
  const SECTOR_HARD = 65;
  const SHOW_FLOOR = 10;
  const PRODUCT_COLORS = {
    MA: "#1A365D", EG: "#2B6CB0", JD: "#DD6B20", JM: "#C53030",
    AU: "#B83280", L: "#6B46C1", LC: "#B45309", SF: "#975A16",
    M: "#0369A1", RB: "#4A5568", IM: "#9B2C2C", AP: "#C05621",
    CU: "#2B6CB0", AL: "#6B46C1", ZN: "#0369A1", NI: "#553C9A",
    SN: "#744210", CF: "#9B2C2C", SR: "#975A16", RM: "#B45309",
    OI: "#B7791F", P: "#C05621", Y: "#D69E2E", A: "#9A3412",
    C: "#B45309", CS: "#9A3412", LH: "#C05621", I: "#4A5568",
    HC: "#718096", J: "#1A202C", FG: "#3182CE", SA: "#2C5282",
    TA: "#2A4365", PP: "#553C9A", V: "#44337A", RU: "#702459",
    BU: "#1A365D", FU: "#2C5282", SC: "#1A365D", AG: "#718096",
    IF: "#C53030", IH: "#9B2C2C", IC: "#E53E3E", T: "#B45309",
    TF: "#9A3412", TL: "#9A3412", TS: "#EA580C", PB: "#4A5568",
    SS: "#718096", SP: "#2B6CB0", EB: "#6B46C1", PG: "#C05621",
    UR: "#0369A1", PF: "#B83280", PK: "#D69E2E", CJ: "#C05621",
    SM: "#4A5568", NR: "#553C9A", LU: "#2A4365", EC: "#0369A1",
  };
  const FALLBACK_COLORS = [
    "#1A365D", "#2B6CB0", "#DD6B20", "#C53030", "#B83280",
    "#6B46C1", "#B45309", "#975A16", "#0369A1", "#4A5568",
    "#9B2C2C", "#553C9A", "#2C5282",
  ];
  const SECTOR_COLORS = {
    能源化工: "#DD6B20", 有色: "#2B6CB0", 黑色: "#4A5568", 新能源: "#B45309",
    股指: "#C53030", 生鲜: "#D69E2E", 农产: "#0369A1", 贵金属: "#B83280",
    国债: "#6B46C1", 航运: "#975A16",
  };

  function luma(color) {
    const text = String(color || "").replace("#", "");
    if (text.length < 6) return 255;
    return 0.2126 * parseInt(text.slice(0, 2), 16) + 0.7152 * parseInt(text.slice(2, 4), 16) + 0.0722 * parseInt(text.slice(4, 6), 16);
  }

  function fitColor(color) {
    if (C.state.theme !== "dark" || luma(color) >= 120) return color;
    const text = color.replace("#", "");
    const lift = function (part) { return Math.round(part + (255 - part) * 0.55); };
    const r = lift(parseInt(text.slice(0, 2), 16));
    const g = lift(parseInt(text.slice(2, 4), 16));
    const b = lift(parseInt(text.slice(4, 6), 16));
    return "#" + [r, g, b].map(function (n) { return n.toString(16).padStart(2, "0"); }).join("");
  }

  function splitRanked(ranked, soft) {
    const highlighted = ranked.filter(function (item) { return item[2] >= soft; });
    const others = ranked.filter(function (item) { return item[2] < soft; });
    if (highlighted.length || !others.length || others[0][2] <= 0) return [highlighted, others];
    const cut = others[0][2] >= SHOW_FLOOR ? SHOW_FLOOR : others[0][2];
    return [others.filter(function (item) { return item[2] >= cut; }), others.filter(function (item) { return item[2] < cut; })];
  }

  function seriesPoints(dates, values) {
    return dates.map(function (day, index) { return { x: day, y: Number(values[index]) || 0 }; });
  }

  function productLines(dates, products) {
    const ranked = Object.keys(products || {}).map(function (code) {
      const values = products[code] || [];
      const peak = values.length ? Math.max.apply(null, values) : 0;
      return [code, values, peak];
    }).sort(function (a, b) { return b[2] - a[2]; });
    const split = splitRanked(ranked, PRODUCT_SOFT);
    const lines = [];
    split[0].forEach(function (item, index) {
      lines.push({
        name: C.productLabel(item[0]),
        color: fitColor(PRODUCT_COLORS[item[0]] || FALLBACK_COLORS[index % FALLBACK_COLORS.length]),
        points: seriesPoints(dates, item[1]),
        width: 1.7,
      });
    });
    split[1].forEach(function (item) {
      lines.push({
        name: C.productLabel(item[0]),
        legendName: "其余品种（从未到 30%）",
        color: C.state.theme === "dark" ? "#6b7785" : "#A0AEC0",
        points: seriesPoints(dates, item[1]),
        width: 1,
        legend: false,
        dot: false,
      });
    });
    if (split[1].length) lines[lines.length - split[1].length].legend = true;
    lines.push({
      name: "品种软预警 30%", color: C.state.theme === "dark" ? "#e6b15a" : "#C9A227",
      points: dates.map(function (day) { return { x: day, y: PRODUCT_SOFT }; }),
      width: 1.2, dash: [5, 3], dot: false, tip: false,
    });
    lines.push({
      name: "品种硬干预 50%", color: C.state.theme === "dark" ? "#f87171" : "#C53030",
      points: dates.map(function (day) { return { x: day, y: PRODUCT_HARD }; }),
      width: 1.3, dash: [1, 3], dot: false, tip: false,
    });
    return lines;
  }

  function sectorLines(dates, sectors) {
    const ranked = Object.keys(sectors || {}).map(function (name) {
      const values = sectors[name] || [];
      const peak = values.length ? Math.max.apply(null, values) : 0;
      return [name, values, peak];
    }).sort(function (a, b) { return b[2] - a[2]; });
    const split = splitRanked(ranked, SECTOR_SOFT);
    const lines = [];
    split[0].forEach(function (item, index) {
      lines.push({
        name: item[0],
        color: fitColor(SECTOR_COLORS[item[0]] || FALLBACK_COLORS[index % FALLBACK_COLORS.length]),
        points: seriesPoints(dates, item[1]),
        width: 1.7,
      });
    });
    split[1].forEach(function (item) {
      lines.push({
        name: item[0],
        legendName: "其余板块（从未到 50%）",
        color: C.state.theme === "dark" ? "#6b7785" : "#A0AEC0",
        points: seriesPoints(dates, item[1]),
        width: 1, legend: false, dot: false,
      });
    });
    if (split[1].length) lines[lines.length - split[1].length].legend = true;
    lines.push({
      name: "板块软预警 50%", color: C.state.theme === "dark" ? "#e6b15a" : "#C9A227",
      points: dates.map(function (day) { return { x: day, y: SECTOR_SOFT }; }),
      width: 1.2, dash: [5, 3], dot: false, tip: false,
    });
    lines.push({
      name: "板块硬干预 65%", color: C.state.theme === "dark" ? "#f87171" : "#C53030",
      points: dates.map(function (day) { return { x: day, y: SECTOR_HARD }; }),
      width: 1.3, dash: [1, 3], dot: false, tip: false,
    });
    return lines;
  }

  function withLiveHistory(history, snap) {
    const dates = (history.dates || []).map(function (day) { return String(day).slice(0, 10); })
      .filter(function (day) { return day >= "2025-08-06"; });
    const start = (history.dates || []).length - dates.length;
    const products = {};
    Object.keys(history.productData || {}).forEach(function (code) {
      products[code] = (history.productData[code] || []).slice(start, start + dates.length).map(function (value) {
        return Number(value) || 0;
      });
      while (products[code].length < dates.length) products[code].push(0);
    });
    const sectors = {};
    const rawSectors = history.sectorData || {};
    if (Object.keys(rawSectors).length) {
      Object.keys(rawSectors).forEach(function (name) {
        sectors[name] = (rawSectors[name] || []).slice(start, start + dates.length).map(function (value) {
          return Number(value) || 0;
        });
        while (sectors[name].length < dates.length) sectors[name].push(0);
      });
    } else {
      Object.keys(products).forEach(function (code) {
        const name = C.PROD_SECTOR[code] || "其他";
        const bucket = sectors[name] || (sectors[name] = dates.map(function () { return 0; }));
        products[code].forEach(function (value, index) { bucket[index] += value; });
      });
    }
    if (!snap) return { dates: dates, products: products, sectors: sectors };
    const day = C.sessionDay();
    if (!dates.length || dates[dates.length - 1] !== day) {
      dates.push(day);
      Object.keys(products).forEach(function (code) { products[code].push(0); });
      Object.keys(sectors).forEach(function (name) { sectors[name].push(0); });
    }
    const index = dates.length - 1;
    Object.keys(products).forEach(function (code) { products[code][index] = 0; });
    Object.keys(sectors).forEach(function (name) { sectors[name][index] = 0; });
    Object.keys(snap.product || {}).forEach(function (code) {
      if (!products[code]) products[code] = dates.map(function () { return 0; });
      products[code][index] = snap.product[code];
    });
    Object.keys(snap.sector || {}).forEach(function (name) {
      if (!sectors[name]) sectors[name] = dates.map(function () { return 0; });
      sectors[name][index] = snap.sector[name];
    });
    return { dates: dates, products: products, sectors: sectors };
  }

  function historyFromBars(bars) {
    const dates = [];
    const products = {};
    const sectors = {};
    (bars || []).forEach(function (bar) {
      dates.push(bar.t);
      Object.keys(bar.products || {}).forEach(function (code) {
        if (!products[code]) products[code] = dates.map(function () { return 0; }).slice(0, -1);
      });
      Object.keys(products).forEach(function (code) {
        products[code].push(Number((bar.products || {})[code]) || 0);
      });
      Object.keys(bar.sectors || {}).forEach(function (name) {
        if (!sectors[name]) sectors[name] = dates.map(function () { return 0; }).slice(0, -1);
      });
      Object.keys(sectors).forEach(function (name) {
        sectors[name].push(Number((bar.sectors || {})[name]) || 0);
      });
    });
    return { dates: dates, products: products, sectors: sectors };
  }

  const MCR_CHARTS = ["mcr-day-prod", "mcr-day-sector", "mcr-min-prod", "mcr-min-sector"];

  function mcrChartHeight(id) {
    const canvas = C.$(id);
    if (!canvas) return 260;
    if (ui.mcrFull === id) return Math.max(window.innerHeight - 56, 280);
    return canvas.classList.contains("tall") ? (document.body.classList.contains("fold") ? 280 : 260) : 220;
  }

  function paintMcrFull() {
    document.body.classList.toggle("chart-focus", !!ui.mcrFull);
    MCR_CHARTS.forEach(function (id) {
      const canvas = C.$(id);
      if (!canvas) return;
      const card = canvas.closest(".chart-card");
      const on = ui.mcrFull === id;
      if (card) card.classList.toggle("chart-full", on);
      const button = card && card.querySelector(".chart-full-btn");
      if (button) button.textContent = on ? "还原" : "全屏";
      canvas.style.height = "";
    });
  }

  function setMcrFull(id) {
    ui.mcrFull = ui.mcrFull === id ? "" : (id || "");
    paintMcrFull();
    if (C.state.view === "mcr") renderMcr();
  }

  function exitChartFull() {
    if (!ui.mcrFull) return false;
    ui.mcrFull = "";
    paintMcrFull();
    if (C.state.view === "mcr") renderMcr();
    return true;
  }

  async function ensureMcr() {
    const group = C.state.group === "rc" || C.state.group === "rx" ? C.state.group : "all";
    const fresh = ui.mcrHistory && ui.mcrGroup === group && Date.now() - (ui.mcrHistoryAt || 0) < 30 * 60 * 1000;
    if (fresh) return;
    if (ui.mcrHistoryBusy === group) return;
    ui.mcrHistoryBusy = group;
    const query = group === "rc" || group === "rx" ? "&book=" + group : "";
    try {
      const payload = await C.siteGet("/ma/api/mom-analysis/var-mcr-timeseries?volDays=20&corrDays=252" + query);
      if (payload && (payload.dates || payload.productData)) {
        ui.mcrHistory = payload;
        ui.mcrGroup = group;
        ui.mcrHistoryAt = Date.now();
      } else if (!ui.mcrHistory || ui.mcrGroup !== group) {
        ui.mcrHistory = payload;
        ui.mcrGroup = group;
        ui.mcrHistoryAt = Date.now() - 29 * 60 * 1000;
      } else {
        ui.mcrHistoryAt = Date.now() - 29 * 60 * 1000;
      }
    } catch (exc) {
      if (ui.mcrHistory && ui.mcrGroup === group) ui.mcrHistoryAt = Date.now() - 29 * 60 * 1000;
    } finally {
      if (ui.mcrHistoryBusy === group) ui.mcrHistoryBusy = "";
    }
  }

  async function renderMcr() {
    await ensureMcr();
    paintMcrFull();
    const snap = R.mcrSnapshot(C.filterGroup(B.state.positions));
    const daily = withLiveHistory(ui.mcrHistory || {}, snap);
    const minutes = historyFromBars(ui.mcrBars);
    const prefix = C.state.group === "rc" || C.state.group === "rx" ? C.state.group.toUpperCase() + " · " : "";
    C.$("mcr-summary").textContent = emptyBook()
      || ("今日最大品种风贡 " + (snap ? snap.maxProduct.toFixed(1) : "—") + "%    最大板块 "
        + (snap ? snap.maxSector.toFixed(1) : "—") + "%");
    MCR_CHARTS.forEach(function (id) { G.bindInspect(C.$(id)); });
    G.lines(C.$("mcr-day-prod"), {
      title: prefix + "全部品种的边际波动贡献占比 · 日频",
      series: productLines(daily.dates, daily.products),
      axisLabels: daily.dates,
      digits: 1,
      kind: "pct",
      inspect: true,
      height: mcrChartHeight("mcr-day-prod"),
      empty: "正在读取日频历史…",
    });
    G.lines(C.$("mcr-min-prod"), {
      title: prefix + "全部品种的边际波动贡献占比 · 5分钟",
      series: productLines(minutes.dates, minutes.products),
      axisLabels: minutes.dates,
      digits: 1,
      kind: "pct",
      inspect: true,
      height: mcrChartHeight("mcr-min-prod"),
      empty: "打开后开始记录，每 5 分钟一个点",
    });
    G.lines(C.$("mcr-day-sector"), {
      title: prefix + "全部板块的边际波动贡献占比 · 日频",
      series: sectorLines(daily.dates, daily.sectors),
      axisLabels: daily.dates,
      digits: 1,
      kind: "pct",
      inspect: true,
      height: mcrChartHeight("mcr-day-sector"),
      empty: "正在读取日频历史…",
    });
    G.lines(C.$("mcr-min-sector"), {
      title: prefix + "全部板块的边际波动贡献占比 · 5分钟",
      series: sectorLines(minutes.dates, minutes.sectors),
      axisLabels: minutes.dates,
      digits: 1,
      kind: "pct",
      inspect: true,
      height: mcrChartHeight("mcr-min-sector"),
      empty: "打开后开始记录，每 5 分钟一个点",
    });
    const rows = snap ? Object.keys(snap.product).sort(function (a, b) { return snap.product[b] - snap.product[a]; }) : [];
    C.table(C.$("mcr-body"), [
      { key: "prod", title: "品种" }, { key: "share", title: "今日风贡", align: "e" },
    ], rows.map(function (code) {
      return {
        prod: C.productLabel(code), share: snap.product[code].toFixed(2) + "%",
        _sort: { prod: C.productLabel(code), share: Number(snap.product[code]) || 0 },
      };
    }), { empty: emptyBook() || "还没有风贡", sortId: "mcr-body" });
    const sectors = snap ? Object.keys(snap.sector).sort(function (a, b) { return snap.sector[b] - snap.sector[a]; }) : [];
    C.table(C.$("mcr-sectors"), [
      { key: "sector", title: "板块" }, { key: "share", title: "今日风贡", align: "e" },
    ], sectors.map(function (name) {
      return {
        sector: name, share: snap.sector[name].toFixed(2) + "%",
        _sort: { sector: name, share: Number(snap.sector[name]) || 0 },
      };
    }), { empty: "", sortId: "mcr-sectors" });
  }

  async function ensureMarket() {
    if (ui.loaded.market) return;
    const payload = await C.siteGet("/ma/api/futures/sector-market-vol");
    const sector = (payload && payload.sector) || {};
    Object.keys(sector).forEach(function (name) {
      const series = sector[name] || [];
      for (let i = series.length - 1; i >= 0; i--) {
        if (series[i] == null) continue;
        ui.marketVol[name] = Number(series[i]);
        break;
      }
    });
    ui.loaded.market = true;
  }

  function holdingRows(lines, capital) {
    return lines.map(function (line) {
      const pnl = (line.long_pnl || 0) + (line.short_pnl || 0);
      return {
        name: line.sector,
        long_mv: C.money(line.long_mv),
        long_pct: capital ? (line.long_mv / capital * 100).toFixed(1) + "%" : "",
        short_mv: C.money(line.short_mv),
        short_pct: capital ? (line.short_mv / capital * 100).toFixed(1) + "%" : "",
        net: { text: C.money(line.direct), tone: C.tone(line.direct) },
        corr: line.corr == null ? "—" : C.money(line.corr),
        hold: line.hold == null ? "—" : line.hold.toFixed(1) + "%",
        market: line.market == null ? "—" : Number(line.market).toFixed(1) + "%",
        risk: line.risk == null ? "—" : line.risk.toFixed(1) + "%",
        pnl: { text: C.money(pnl), tone: C.tone(pnl) },
        _sort: {
          name: line.sector,
          long_mv: Number(line.long_mv) || 0,
          short_mv: Number(line.short_mv) || 0,
          net: Number(line.direct) || 0,
          corr: line.corr == null ? null : Number(line.corr),
          hold: line.hold == null ? null : Number(line.hold),
          market: line.market == null ? null : Number(line.market),
          risk: line.risk == null ? null : Number(line.risk),
          pnl: pnl,
        },
      };
    });
  }

  async function renderSector() {
    await ensureMarket();
    const lines = R.buildSectorView(C.filterGroup(B.state.positions), ui.marketVol);
    const capital = R.model.netCapital || 0;
    C.$("sector-summary").textContent = emptyBook() || ("总规模 " + C.money(capital) + "    模型 " + (R.model.asOf || "—"));
    const fold = C.foldOpen();
    C.table(C.$("sector-body"), fold ? [
      { key: "name", title: "板块" }, { key: "long_mv", title: "多头市值", align: "e" },
      { key: "short_mv", title: "空头市值", align: "e" }, { key: "net", title: "直接轧差", align: "e" },
      { key: "corr", title: "相关轧差", align: "e" }, { key: "hold", title: "持仓波动", align: "e" },
      { key: "market", title: "市场波动", align: "e" }, { key: "risk", title: "风险贡献", align: "e" },
      { key: "pnl", title: "当日盈亏", align: "e" },
    ] : [
      { key: "name", title: "板块" }, { key: "net", title: "轧差", align: "e" },
      { key: "risk", title: "风贡", align: "e" }, { key: "pnl", title: "当日盈亏", align: "e" },
    ], holdingRows(lines, capital), { empty: emptyBook() || "没有板块持仓", sortId: "sector-body" });
    paintHoldingCharts("sector", lines, capital);
  }

  function renderProduct() {
    const lines = R.buildProductView(C.filterGroup(B.state.positions));
    const capital = R.model.netCapital || 0;
    C.$("product-summary").textContent = emptyBook() || ("全部 " + lines.length + " 个品种    总规模 " + C.money(capital));
    const fold = C.foldOpen();
    C.table(C.$("product-body"), fold ? [
      { key: "name", title: "品种" }, { key: "long_mv", title: "多头市值", align: "e" },
      { key: "short_mv", title: "空头市值", align: "e" }, { key: "net", title: "直接轧差", align: "e" },
      { key: "hold", title: "品种波动", align: "e" }, { key: "risk", title: "风险贡献", align: "e" },
      { key: "pnl", title: "当日盈亏", align: "e" },
    ] : [
      { key: "name", title: "品种" }, { key: "net", title: "轧差", align: "e" },
      { key: "risk", title: "风贡", align: "e" }, { key: "pnl", title: "当日盈亏", align: "e" },
    ], holdingRows(lines, capital), { empty: emptyBook() || "没有品种持仓", sortId: "product-body" });
    paintHoldingCharts("product", lines, capital);
  }

  function contributing(lines) {
    const profit = lines.filter(function (line) { return ((line.long_pnl || 0) + (line.short_pnl || 0)) > 0.5; })
      .sort(function (a, b) {
        return ((b.long_pnl || 0) + (b.short_pnl || 0)) - ((a.long_pnl || 0) + (a.short_pnl || 0));
      }).slice(0, 3);
    const loss = lines.filter(function (line) { return ((line.long_pnl || 0) + (line.short_pnl || 0)) < -0.5; })
      .sort(function (a, b) {
        return ((a.long_pnl || 0) + (a.short_pnl || 0)) - ((b.long_pnl || 0) + (b.short_pnl || 0));
      }).slice(0, 3);
    return [profit, loss];
  }

  function holdKey(kind, sector, account) {
    return kind + "|" + sector + "|" + account;
  }

  function parseHoldKey(key) {
    const text = String(key || "");
    const first = text.indexOf("|");
    const last = text.lastIndexOf("|");
    if (first < 0 || last <= first) return null;
    return { kind: text.slice(0, first), sector: text.slice(first + 1, last), account: text.slice(last + 1) };
  }

  function accountRows(line, loss, kind) {
    const rows = Object.keys(line.accounts || {}).map(function (name) { return line.accounts[name]; })
      .filter(function (row) {
        if (kind && ui.openHold[holdKey(kind, line.sector, row.account)]) return true;
        return Math.abs(row.pnl) >= 0.5 || Math.abs(row.long_mv) >= 0.5 || Math.abs(row.short_mv) >= 0.5;
      });
    rows.sort(function (a, b) { return loss ? a.pnl - b.pnl : b.pnl - a.pnl; });
    return rows;
  }

  function pinOpenedLines(kind, lines, groups) {
    const profit = groups[0].slice();
    const loss = groups[1].slice();
    const seen = {};
    profit.concat(loss).forEach(function (line) { seen[line.sector] = true; });
    Object.keys(ui.openHold).forEach(function (key) {
      if (!ui.openHold[key]) return;
      const parsed = parseHoldKey(key);
      if (!parsed || parsed.kind !== kind || seen[parsed.sector]) return;
      const line = lines.filter(function (item) { return item.sector === parsed.sector; })[0];
      if (!line || !line.accounts || !line.accounts[parsed.account]) return;
      seen[parsed.sector] = true;
      if (linePnl(line) < 0) loss.push(line);
      else profit.push(line);
    });
    return [profit, loss];
  }

  function linePnl(line) {
    return (line.long_pnl || 0) + (line.short_pnl || 0);
  }

  function hasChartPnl(line) {
    const pnl = linePnl(line);
    return Math.abs(pnl) >= 0.5 || Math.abs(line.long_pnl || 0) >= 0.5 || Math.abs(line.short_pnl || 0) >= 0.5;
  }

  function byPnlDesc(a, b) {
    return linePnl(b) - linePnl(a);
  }

  function significantProductLines(lines) {
    const scored = lines.filter(hasChartPnl);
    if (!scored.length) return lines.slice();
    let peakProfit = 0;
    let peakLoss = 0;
    scored.forEach(function (line) {
      const pnl = linePnl(line);
      if (pnl > peakProfit) peakProfit = pnl;
      if (-pnl > peakLoss) peakLoss = -pnl;
    });
    const profitFloor = peakProfit * 0.1;
    const lossFloor = peakLoss * 0.1;
    const kept = scored.filter(function (line) {
      const pnl = linePnl(line);
      if (pnl > 0.5) return pnl >= profitFloor;
      if (pnl < -0.5) return -pnl >= lossFloor;
      return Math.abs(line.long_pnl || 0) >= Math.max(profitFloor, lossFloor, 0.5)
        || Math.abs(line.short_pnl || 0) >= Math.max(profitFloor, lossFloor, 0.5);
    });
    return dropSmallestPnl((kept.length ? kept : scored).sort(byPnlDesc), 4);
  }

  function dropSmallestPnl(lines, count) {
    if (lines.length <= count) return lines;
    const ranked = lines.map(function (line, index) {
      return { index: index, size: Math.abs(linePnl(line)) };
    }).sort(function (a, b) {
      return a.size - b.size || b.index - a.index;
    });
    const drop = {};
    ranked.slice(0, count).forEach(function (item) { drop[item.index] = true; });
    return lines.filter(function (_line, index) { return !drop[index]; });
  }

  function chartHoldingLines(kind, lines) {
    if (kind === "product") {
      if (!lines.some(hasChartPnl)) return [];
      return significantProductLines(lines);
    }
    return lines.filter(hasChartPnl).sort(byPnlDesc);
  }

  function paintHoldingCharts(kind, lines, capital) {
    const mode = kind === "sector" ? ui.sectorPnl : ui.productPnl;
    const modeHost = C.$(kind + "-pnl-mode");
    if (modeHost) {
      Array.prototype.forEach.call(modeHost.querySelectorAll("button"), function (button) {
        button.className = button.getAttribute("data-mode") === mode ? "active" : "";
      });
    }
    const pnlLines = chartHoldingLines(kind, lines);
    G.vBars(C.$(kind + "-mv"), {
      title: "期货市值占比（市值/总规模）",
      categories: pnlLines.map(function (line) { return line.sector; }),
      series: [
        { name: "多头", color: G.LONG_COLOR, values: pnlLines.map(function (line) { return capital ? line.long_mv / capital * 100 : 0; }) },
        { name: "空头", color: G.SHORT_COLOR, values: pnlLines.map(function (line) { return capital ? line.short_mv / capital * 100 : 0; }) },
      ],
      legend: [["多头", G.LONG_COLOR], ["空头", G.SHORT_COLOR]],
      signed: false,
      axis: function (value) { return value.toFixed(0) + "%"; },
      empty: emptyBook() || "这组账户没有期货持仓",
    });
    if (mode === "ls") {
      G.vBars(C.$(kind + "-pnl"), {
        categories: pnlLines.map(function (line) { return line.sector; }),
        series: [
          { name: "多头", color: G.LONG_COLOR, values: pnlLines.map(function (line) { return line.long_pnl; }) },
          { name: "空头", color: G.SHORT_COLOR, values: pnlLines.map(function (line) { return line.short_pnl; }) },
        ],
        legend: [["多头", G.LONG_COLOR], ["空头", G.SHORT_COLOR]],
        signed: true,
        empty: emptyBook() || "当日盈亏还是 0",
      });
    } else {
      G.vBars(C.$(kind + "-pnl"), {
        categories: pnlLines.map(function (line) { return line.sector; }),
        series: [{
          values: pnlLines.map(function (line) { return linePnl(line); }),
          color: pnlLines.map(function (line) {
            return linePnl(line) >= 0 ? "#d92d20" : "#079455";
          }),
        }],
        legend: [["盈利", "#d92d20"], ["亏损", "#079455"]],
        signed: true,
        empty: emptyBook() || "当日盈亏还是 0",
      });
    }
    paintContribAccounts(kind, lines, false);
  }

  function currentHoldingLines(kind) {
    if (kind === "sector") return R.buildSectorView(C.filterGroup(B.state.positions), ui.marketVol);
    return R.buildProductView(C.filterGroup(B.state.positions));
  }

  function paintContribAccounts(kind, lines, force) {
    const groups = pinOpenedLines(kind, lines, contributing(lines));
    const host = C.$(kind + "-accounts");
    const rows = [];
    [["盈利前三", groups[0], false], ["亏损前三", groups[1], true]].forEach(function (group) {
      rows.push({ name: group[0], account: "", pnl: "", share: "", long_mv: "", short_mv: "" });
      if (!group[1].length) {
        rows.push({ name: "没有", account: "", pnl: "", share: "", long_mv: "", short_mv: "" });
        return;
      }
      group[1].forEach(function (line) {
        const pnl = (line.long_pnl || 0) + (line.short_pnl || 0);
        const accounts = accountRows(line, group[2], kind);
        if (!accounts.length) {
          rows.push({
            name: line.sector, account: "—",
            pnl: { text: C.money(pnl), tone: C.tone(pnl) },
            share: "", long_mv: C.money(line.long_mv), short_mv: C.money(line.short_mv),
          });
          return;
        }
        accounts.forEach(function (row, index) {
          const key = holdKey(kind, line.sector, row.account);
          const opened = !!ui.openHold[key];
          rows.push({
            _key: key,
            name: index ? "" : line.sector,
            account: (row.holdings && row.holdings.length ? (opened ? "▾ " : "▸ ") : "") + row.account,
            pnl: { text: C.money(row.pnl), tone: C.tone(row.pnl) },
            share: pnl ? (row.pnl / pnl * 100).toFixed(1) + "%" : "",
            long_mv: C.money(row.long_mv),
            short_mv: C.money(row.short_mv),
          });
          if (!opened) return;
          (row.holdings || []).forEach(function (hold) {
            rows.push({
              name: "",
              account: hold.instrument + " " + hold.side,
              pnl: { text: C.money(hold.pnl), tone: C.tone(hold.pnl) },
              share: C.qty(hold.lots),
              long_mv: C.money(hold.mv),
              short_mv: "",
            });
          });
        });
      });
    });
    C.table(host, [
      { key: "name", title: kind === "sector" ? "板块" : "品种" },
      { key: "account", title: "账户" },
      { key: "pnl", title: "当日盈亏", align: "e" },
      { key: "share", title: kind === "sector" ? "占板块" : "占品种", align: "e" },
      { key: "long_mv", title: "多头市值", align: "e" },
      { key: "short_mv", title: "空头市值", align: "e" },
    ], rows, {
      empty: emptyBook() || "当日还没有盈亏",
      sortable: false,
      force: !!force,
      onPick: function (row) {
        if (!row._key) return;
        ui.openHold[row._key] = !ui.openHold[row._key];
        paintContribAccounts(kind, currentHoldingLines(kind), true);
      },
    });
  }

  function rangeStart(kind) {
    if (kind === "today") return C.sessionDay();
    const today = C.sessionDay();
    const day = new Date(today + "T00:00:00");
    if (kind === "week") day.setDate(day.getDate() - 7);
    else if (kind === "month") day.setMonth(day.getMonth() - 1);
    else if (kind === "quarter") day.setMonth(day.getMonth() - 3);
    else if (kind === "year") day.setFullYear(day.getFullYear() - 1);
    else if (kind === "all") return "";
    const month = String(day.getMonth() + 1).padStart(2, "0");
    const date = String(day.getDate()).padStart(2, "0");
    return day.getFullYear() + "-" + month + "-" + date;
  }

  function allNavLabel() {
    if (C.state.group === "rc") return "全部RC";
    if (C.state.group === "rx") return "全部RX";
    return "全部";
  }

  function isAllNav(value) {
    return value === "全部" || value === "全部RC" || value === "全部RX";
  }

  function capitalOf(nominal) {
    if (ui.navCapital === "nominal" && nominal > 0) return nominal;
    return 10000000;
  }

  function tapeDays(account) {
    const series = ui.navTape[String(account || "").toLowerCase()] || [];
    const days = [];
    series.forEach(function (row) {
      const prev = days.length ? days[days.length - 1].cum : 0;
      days.push({
        date: row.t,
        cum: row.pnl,
        pnl: row.pnl - prev,
        margin: row.margin,
        equity: row.equity,
      });
    });
    return days;
  }

  function rebaseDays(days) {
    if (!days.length || !days[0].cum) return days.slice();
    const base = days[0].cum;
    return days.map(function (day) {
      return { date: day.date, cum: day.cum - base, pnl: day.pnl, margin: day.margin, equity: day.equity };
    });
  }

  function alignPoints(dates, points) {
    const lookup = {};
    (points || []).forEach(function (item) { lookup[item.x] = item.y; });
    return dates.map(function (day) { return { x: day, y: lookup[day] }; });
  }

  function benchReturn(points, start) {
    const trimmed = (points || []).filter(function (item) { return !start || item[0] >= start; });
    if (!trimmed.length || !(trimmed[0][1] > 0)) return [];
    const base = trimmed[0][1];
    return trimmed.map(function (item) { return { x: item[0], y: (item[1] - base) / base * 100 }; });
  }

  function benchDrawdown(points, start) {
    const trimmed = (points || []).filter(function (item) { return !start || item[0] >= start; });
    if (!trimmed.length) return [];
    let peak = trimmed[0][1];
    return trimmed.map(function (item) {
      if (item[1] > peak) peak = item[1];
      return { x: item[0], y: peak > 0 ? (item[1] - peak) / peak * 100 : 0 };
    });
  }

  function navDays(account) {
    const series = ((ui.navBook && ui.navBook.series) || []).find(function (item) { return item.account === account; });
    const days = [];
    let cum = 0;
    ((series && series.data) || []).forEach(function (row) {
      const pnl = Number(row.cumPnl) || 0;
      const prev = days.length ? days[days.length - 1].cum : 0;
      days.push({
        date: row.date,
        cum: pnl,
        pnl: pnl - prev,
        margin: Number(row.margin) || 0,
        equity: Number(row.equity) || 0,
      });
      cum = pnl;
    });
    const live = B.state.accounts.find(function (row) { return row.account === account; });
    if (live) {
      const day = C.sessionDay();
      const pnl = (Number(live.close) || 0) + (Number(live.pos) || 0);
      if (days.length && days[days.length - 1].date === day) {
        const prev = days.length > 1 ? days[days.length - 2].cum : 0;
        days[days.length - 1] = { date: day, cum: prev + pnl, pnl: pnl, margin: Number(live.margin) || 0, equity: Number(live.equity) || 0 };
      } else if (!days.length || days[days.length - 1].date < day) {
        const prev = days.length ? days[days.length - 1].cum : 0;
        days.push({ date: day, cum: prev + pnl, pnl: pnl, margin: Number(live.margin) || 0, equity: Number(live.equity) || 0 });
      }
    }
    return days;
  }

  function windowDays(days, start) {
    let cum = 0;
    const out = [];
    days.forEach(function (day) {
      if (start && day.date < start) return;
      cum += day.pnl;
      out.push({ date: day.date, cum: cum, pnl: day.pnl, margin: day.margin, equity: day.equity });
    });
    return out;
  }

  function computeVol(days, capital, annual) {
    annual = annual || 252;
    if (capital <= 0 || days.length <= 20) return [];
    const out = [];
    for (let index = 20; index < days.length; index++) {
      const rets = [];
      for (let pos = index - 20; pos < index; pos++) rets.push((days[pos + 1].cum - days[pos].cum) / capital);
      const mean = rets.reduce(function (sum, value) { return sum + value; }, 0) / rets.length;
      const variance = rets.reduce(function (sum, value) { return sum + (value - mean) * (value - mean); }, 0) / (rets.length - 1);
      out.push({ x: days[index].date, y: Math.sqrt(variance * annual) * 100 });
    }
    return out;
  }

  function computeDrawdown(days, capital, fromFirst) {
    if (!days.length || capital <= 0) return [];
    let peak = fromFirst ? capital + days[0].cum : capital;
    if (peak <= 0) peak = capital;
    return days.map(function (day) {
      const value = capital + day.cum;
      if (value > peak) peak = value;
      return { x: day.date, y: peak > 0 ? (value - peak) / peak * 100 : 0 };
    });
  }

  function computeYield(days) {
    if (!days.some(function (day) { return day.margin > 0; })) return [];
    let total = 0;
    let count = 0;
    return days.map(function (day) {
      if (day.margin > 0) { total += day.margin; count += 1; }
      const average = count ? total / count : 0;
      return { x: day.date, y: average > 0 ? day.cum / average * 100 : 0 };
    });
  }

  function computeUtil(days, capital) {
    const fallback = capital > 0 ? capital : 10000000;
    return days.map(function (day) {
      const denom = day.equity > 0 ? day.equity : fallback;
      return { x: day.date, y: denom ? day.margin / denom * 100 : 0 };
    });
  }

  async function ensureNav() {
    if (ui.navBook) return;
    ui.navBook = await C.siteGet("/ma/api/mom-analysis/equity-curve");
    try {
      const bench = await C.siteGet("/ma/api/mom-analysis/benchmark?from=2020-01-01&codes=NHCI.NH,NHAI.NH,NHECI.NH,NHFI.NH,NHPMI.NH,NHNEI.NH,NHNFI.NH");
      ((bench && bench.series) || []).forEach(function (item) {
        ui.bench[item.code] = (item.data || []).map(function (row) { return [row.date, Number(row.close) || 0]; });
      });
    } catch (exc) { /* benchmark is optional */ }
  }

  function fillSelect(node, items, value) {
    if (!node) return;
    const key = items.map(function (item) { return item[0]; }).join(",");
    if (node.getAttribute("data-ready") !== key) {
      node.innerHTML = "";
      items.forEach(function (item) {
        const option = document.createElement("option");
        option.value = item[0];
        option.textContent = item[1];
        node.appendChild(option);
      });
      node.setAttribute("data-ready", key);
    }
    node.value = items.some(function (item) { return item[0] === value; }) ? value : items[0][0];
  }

  async function renderNav() {
    await ensureNav();
    const names = ((ui.navBook && ui.navBook.series) || []).map(function (item) { return item.account; })
      .filter(function (name) { return C.inGroup(name, C.state.group); }).sort();
    const allLabel = allNavLabel();
    const accountItems = [[allLabel, allLabel]].concat(names.map(function (name) { return [name, name]; }));
    if (!ui.navAccount || (ui.navAccount !== allLabel && names.indexOf(ui.navAccount) < 0)) ui.navAccount = names[0] || allLabel;
    fillSelect(C.$("nav-account"), accountItems, ui.navAccount);
    ui.navAccount = C.$("nav-account").value;
    const compareItems = [["", "无对比"]].concat(names.filter(function (name) { return name !== ui.navAccount; }).map(function (name) {
      return [name, name];
    }));
    fillSelect(C.$("nav-compare"), compareItems, ui.navCompare);
    ui.navCompare = C.$("nav-compare").value;
    fillSelect(C.$("nav-bench"), [
      ["none", "无基准"], ["NHCI.NH", "南华商品指数"], ["NHAI.NH", "南华农产品指数"],
      ["NHECI.NH", "南华能化指数"], ["NHFI.NH", "南华黑色指数"], ["NHPMI.NH", "南华贵金属指数"],
      ["NHNEI.NH", "南华新能源指数"], ["NHNFI.NH", "南华有色金属指数"],
    ], ui.navBench);
    ui.navBench = C.$("nav-bench").value;
    C.$("nav-bench").disabled = ui.navMode === "pnl" || ui.navRange === "today";
    const modeHost = C.$("nav-mode");
    Array.prototype.forEach.call(modeHost.querySelectorAll("button[data-mode]"), function (button) {
      button.className = button.getAttribute("data-mode") === ui.navMode ? "active" : "";
    });
    Array.prototype.forEach.call(modeHost.querySelectorAll("button[data-capital]"), function (button) {
      button.className = button.getAttribute("data-capital") === ui.navCapital ? "active" : "";
    });
    C.$("nav-align").className = ui.navAlign ? "active" : "";
    const ranges = C.$("nav-ranges");
    if (ranges && ranges.getAttribute("data-ready") !== "1") {
      ranges.innerHTML = "";
      [["today", "今日"], ["week", "近一周"], ["month", "近一月"], ["quarter", "近一季度"], ["year", "近一年"], ["all", "全部"]].forEach(function (item) {
        const button = document.createElement("button");
        button.textContent = item[1];
        button.setAttribute("data-range", item[0]);
        button.onclick = function () { ui.navRange = item[0]; renderNav(); };
        ranges.appendChild(button);
      });
      ranges.setAttribute("data-ready", "1");
    }
    Array.prototype.forEach.call(ranges.querySelectorAll("button"), function (button) {
      button.className = button.getAttribute("data-range") === ui.navRange ? "active" : "";
    });
    const today = ui.navRange === "today";
    let chosen = isAllNav(ui.navAccount) ? names.slice() : [ui.navAccount];
    if (!isAllNav(ui.navAccount) && ui.navCompare && ui.navCompare !== ui.navAccount && names.indexOf(ui.navCompare) >= 0) {
      chosen.push(ui.navCompare);
    }
    const prepared = [];
    chosen.forEach(function (name) {
      const series = ((ui.navBook && ui.navBook.series) || []).find(function (item) { return item.account === name; });
      const nominal = Number((series && series.nominalCapital) || 0);
      const opened = today ? tapeDays(name) : windowDays(navDays(name), rangeStart(ui.navRange));
      if (opened.length) prepared.push({ name: name, nominal: nominal, opened: opened });
    });
    let alignDate = "";
    if (ui.navAlign && prepared.length) {
      alignDate = prepared.reduce(function (best, item) {
        return !best || item.opened[0].date > best ? item.opened[0].date : best;
      }, "");
    }
    const display = [];
    prepared.forEach(function (item) {
      const shown = item.opened.filter(function (day) { return !alignDate || day.date >= alignDate; });
      if (shown.length) display.push({ name: item.name, nominal: item.nominal, opened: item.opened, shown: ui.navAlign ? rebaseDays(shown) : shown });
    });
    const dates = [];
    display.forEach(function (item) {
      item.shown.forEach(function (day) { if (dates.indexOf(day.date) < 0) dates.push(day.date); });
    });
    dates.sort();
    const last = display.length ? display[0].shown[display[0].shown.length - 1] : null;
    C.$("nav-summary").textContent = last
      ? ((isAllNav(ui.navAccount) ? allLabel : ui.navAccount) + "    累计盈亏 " + C.money(last.cum)
        + "    动态权益 " + C.money(last.equity) + "    保证金 " + C.money(last.margin))
      : (today ? "打开后开始记录，每分钟一个点" : "还没有净值");
    const colors = ["#ef4444", "#3b82f6", "#c026d3", "#f59e0b", "#a855f7", "#06b6d4", "#f97316", "#ec4899"];
    const showAll = isAllNav(ui.navAccount);
    const titleName = showAll ? allLabel : String(ui.navAccount || "").toUpperCase();
    function colorOf(name, index, single) {
      if (showAll) return colors[index % colors.length];
      if (name === ui.navCompare) return "#a855f7";
      return single;
    }
    const equityLines = display.map(function (item, index) {
      const capital = capitalOf(item.nominal);
      const values = item.shown.map(function (day) {
        return { x: day.date, y: ui.navMode === "return" ? (capital ? day.cum / capital * 100 : 0) : day.cum };
      });
      return { name: item.name.toUpperCase(), color: colorOf(item.name, index, "#3b82f6"), points: alignPoints(dates, values), width: showAll ? 1.5 : 2 };
    });
    const benchCode = today || ui.navMode !== "return" ? "none" : ui.navBench;
    const benchPoints = ui.bench[benchCode] || [];
    const accountStart = alignDate || (dates[0] || "");
    if (benchCode !== "none" && benchPoints.length && accountStart) {
      equityLines.push({
        name: C.$("nav-bench").selectedOptions[0].textContent, color: "#f97316",
        points: alignPoints(dates, benchReturn(benchPoints, accountStart)), width: 1.5, dash: [4, 3],
      });
    }
    const fill = !showAll && display.length === 1 && !ui.navCompare ? "rgba(59,130,246,0.9)" : "";
    const empty = today ? "打开后开始记录，每分钟一个点" : "这段日期里没有数据";
    G.lines(C.$("nav-return"), {
      title: "盘手" + (ui.navMode === "return" ? "收益率" : "盈亏") + "曲线（" + titleName + "）",
      series: equityLines, axisLabels: dates, digits: 2, fill: fill, includeZero: true, empty: empty, cursor: ui.navCursor,
    });
    const volLines = display.map(function (item, index) {
      let points = computeVol(item.opened, capitalOf(item.nominal), today ? 252 * 240 : 252);
      if (alignDate) points = points.filter(function (point) { return point.x >= alignDate; });
      return { name: item.name.toUpperCase(), color: colorOf(item.name, index, "#3b82f6"), points: alignPoints(dates, points), width: showAll ? 1.5 : 1.8 };
    });
    G.lines(C.$("nav-vol"), {
      title: today ? "滚动波动率（20分钟年化）" : "滚动波动率（20日年化）",
      series: volLines, axisLabels: dates, digits: 2,
      empty: dates.length ? (today ? "不足 21 分钟" : "不足 21 个交易日") : empty, cursor: ui.navCursor,
    });
    const ddLines = display.map(function (item, index) {
      return {
        name: item.name.toUpperCase(), color: colorOf(item.name, index, "#ef4444"),
        points: alignPoints(dates, computeDrawdown(item.shown, capitalOf(item.nominal), ui.navAlign)),
        width: showAll ? 1.5 : 1.8,
      };
    });
    if (benchCode !== "none" && benchPoints.length && accountStart) {
      ddLines.push({
        name: C.$("nav-bench").selectedOptions[0].textContent, color: "#f97316",
        points: alignPoints(dates, benchDrawdown(benchPoints, accountStart)), width: 1.5, dash: [4, 3],
      });
    }
    G.lines(C.$("nav-dd"), {
      title: "最大回撤曲线", series: ddLines, axisLabels: dates, digits: 2,
      fill: fill ? "rgba(239,68,68,0.9)" : "", includeZero: true, empty: empty, cursor: ui.navCursor,
    });
    G.lines(C.$("nav-yield"), {
      title: "保证金收益率（累计盈亏 / 日均占用）（" + titleName + "）",
      series: display.map(function (item, index) {
        return { name: item.name.toUpperCase(), color: colorOf(item.name, index, "#ea580c"), points: alignPoints(dates, computeYield(item.shown)), width: showAll ? 1.5 : 1.8 };
      }),
      axisLabels: dates, digits: 2, fill: fill ? "rgba(234,88,12,0.9)" : "", includeZero: true,
      empty: dates.length ? "没有保证金占用" : empty, cursor: ui.navCursor,
    });
    G.lines(C.$("nav-util"), {
      title: "保证金使用率（占用 / 权益）（" + titleName + "）",
      series: display.map(function (item, index) {
        return {
          name: item.name.toUpperCase(), color: colorOf(item.name, index, "#d97706"),
          points: alignPoints(dates, computeUtil(item.shown, capitalOf(item.nominal))), width: showAll ? 1.5 : 1.8,
        };
      }),
      axisLabels: dates, digits: 2, fill: fill ? "rgba(217,119,6,0.9)" : "", empty: empty, cursor: ui.navCursor,
    });
  }

  function renderExposure(kind) {
    const accounts = Array.from(new Set(C.filterGroup(B.state.positions).map(function (row) { return row.account; }))).sort();
    const pickId = kind === "parent" ? "parent-account" : "child-account";
    const pick = C.$(pickId);
    if (pick && pick.getAttribute("data-ready") !== accounts.join(",")) {
      pick.innerHTML = "";
      if (kind === "parent") {
        const all = document.createElement("option");
        all.value = "";
        all.textContent = "全部账户";
        pick.appendChild(all);
      }
      accounts.forEach(function (name) {
        const option = document.createElement("option");
        option.value = name;
        option.textContent = name;
        pick.appendChild(option);
      });
      if (kind !== "parent" && (!ui.exposureAccount || accounts.indexOf(ui.exposureAccount) < 0)) {
        const withOption = accounts.find(function (name) {
          return C.filterGroup(B.state.positions).some(function (row) {
            return row.account === name && C.isOption(row.instrument);
          });
        });
        ui.exposureAccount = withOption || accounts[0] || "";
      }
      pick.value = kind === "parent" ? (pick.value || "") : ui.exposureAccount;
      pick.setAttribute("data-ready", accounts.join(","));
    }
    const account = kind === "parent" ? (C.$("parent-account").value || "") : ui.exposureAccount;
    const book = R.exposureBook(C.filterGroup(B.state.positions), account);
    const summary = C.$(kind === "parent" ? "parent-summary" : "child-summary");
    summary.textContent = emptyBook()
      || ("Delta " + C.money(book.totals.delta) + "    Theta " + C.money(book.totals.theta)
        + "    Vega " + C.money(book.totals.vega) + "    Gamma " + C.money(book.totals.gamma));
    if (kind === "parent") {
      G.greeks(C.$("parent-greeks"), book.shock, account || "全部账户");
    } else {
      const books = R.exposureBooks(C.filterGroup(B.state.positions), account);
      const tabs = C.$("child-books");
      const key = books.map(function (item) { return item.key; }).join(",");
      if (tabs && tabs.getAttribute("data-ready") !== key) {
        tabs.innerHTML = "";
        books.forEach(function (item) {
          const button = document.createElement("button");
          button.textContent = item.underlying;
          button.setAttribute("data-book", item.key);
          button.onclick = function () { ui.exposureBook = item.key; renderExposure("child"); };
          tabs.appendChild(button);
        });
        tabs.setAttribute("data-ready", key);
      }
      if (books.length && (!ui.exposureBook || !books.some(function (item) { return item.key === ui.exposureBook; }))) {
        ui.exposureBook = books[0].key;
      }
      if (tabs) {
        Array.prototype.forEach.call(tabs.querySelectorAll("button"), function (button) {
          button.className = button.getAttribute("data-book") === ui.exposureBook ? "active" : "";
        });
      }
      const picked = books.find(function (item) { return item.key === ui.exposureBook; }) || null;
      G.payoff(C.$("child-payoff"), picked);
      G.greeks(C.$("child-greeks"), book.shock, account || "");
    }
    C.table(C.$(kind === "parent" ? "parent-body" : "child-body"), C.foldOpen() ? [
      { key: "account", title: "账户" }, { key: "contract", title: "合约" }, { key: "side", title: "买卖" },
      { key: "lots", title: "手数", align: "e" }, { key: "last", title: "现价", align: "e" },
      { key: "iv", title: "隐波", align: "e" }, { key: "delta", title: "Δ手", align: "e" },
      { key: "vega", title: "Vega", align: "e" }, { key: "theta", title: "Θ/日", align: "e" },
    ] : [
      { key: "contract", title: "合约" }, { key: "side", title: "买卖" }, { key: "lots", title: "手数", align: "e" },
      { key: "delta", title: "Δ手", align: "e" }, { key: "theta", title: "Θ/日", align: "e" },
    ], book.rows.map(function (row) {
      return {
        account: row.account,
        contract: row.contract,
        side: { text: row.side, tone: row.side === "买" ? "up" : "dn" },
        lots: C.qty(row.lots),
        last: row.last ? C.money2(row.last) : "",
        iv: row.iv ? (row.iv * 100).toFixed(1) + "%" : "",
        delta: row.delta.toFixed(2),
        vega: C.money(row.vega),
        theta: C.money(row.theta),
        _sort: {
          account: row.account, contract: row.contract, side: row.side,
          lots: Number(row.lots) || 0, last: Number(row.last) || 0, iv: Number(row.iv) || 0,
          delta: Number(row.delta) || 0, vega: Number(row.vega) || 0, theta: Number(row.theta) || 0,
        },
      };
    }), { empty: emptyBook() || "没有期权敞口", sortId: kind === "parent" ? "parent-body" : "child-body" });
  }

  function render(view, force) {
    if (view === "main") renderMain(force);
    else if (view === "option") renderOption();
    else if (view === "var") renderVar();
    else if (view === "mcr") renderMcr();
    else if (view === "sector") renderSector();
    else if (view === "product") renderProduct();
    else if (view === "nav") renderNav();
    else if (view === "parent_exposure") renderExposure("parent");
    else if (view === "exposure") renderExposure("child");
  }

  function loadTapes() {
    if (ui.loaded.tapes) return;
    try { ui.mcrBars = JSON.parse(C.storeLoad("mcr_bars") || "[]") || []; } catch (exc) { ui.mcrBars = []; }
    try {
      const tape = JSON.parse(C.storeLoad("nav_tape") || "{}") || {};
      ui.navTapeDay = tape.day || "";
      ui.navTape = tape.series || {};
    } catch (exc) {
      ui.navTape = {};
      ui.navTapeDay = "";
    }
    ui.loaded.tapes = true;
  }

  function minuteStamp(now) {
    const moment = now || new Date();
    const month = String(moment.getMonth() + 1).padStart(2, "0");
    const date = String(moment.getDate()).padStart(2, "0");
    const hour = String(moment.getHours()).padStart(2, "0");
    const minute = String(moment.getMinutes()).padStart(2, "0");
    return moment.getFullYear() + "-" + month + "-" + date + " " + hour + ":" + minute;
  }

  function bucket5(now) {
    const moment = now || new Date();
    const floored = new Date(moment.getTime());
    floored.setMinutes(Math.floor(moment.getMinutes() / 5) * 5, 0, 0);
    return minuteStamp(floored);
  }

  function noteBook() {
    loadTapes();
    if (!B.state.ok) return;
    const day = C.sessionDay();
    if (ui.navTapeDay !== day) {
      ui.navTape = {};
      ui.navTapeDay = day;
    }
    const stamp = minuteStamp();
    C.filterGroup(B.state.accounts).forEach(function (row) {
      const name = String(row.account || "").trim().toLowerCase();
      if (!name) return;
      const series = ui.navTape[name] || (ui.navTape[name] = []);
      const sample = {
        t: stamp,
        pnl: Math.round(((Number(row.close) || 0) + (Number(row.pos) || 0)) * 100) / 100,
        margin: Math.round((Number(row.margin) || 0) * 100) / 100,
        equity: Math.round((Number(row.equity) || 0) * 100) / 100,
      };
      if (series.length && series[series.length - 1].t === stamp) series[series.length - 1] = sample;
      else series.push(sample);
      if (series.length > 1500) series.splice(0, series.length - 1500);
    });
    C.storeSave("nav_tape", JSON.stringify({ day: ui.navTapeDay, series: ui.navTape }));
    const snap = R.mcrSnapshot(C.filterGroup(B.state.positions));
    if (snap) {
      const barT = bucket5();
      const last = ui.mcrBars.length ? ui.mcrBars[ui.mcrBars.length - 1] : null;
      const bar = { t: barT, products: snap.product, sectors: snap.sector };
      if (last && last.t === barT) ui.mcrBars[ui.mcrBars.length - 1] = bar;
      else ui.mcrBars.push(bar);
      if (ui.mcrBars.length > 800) ui.mcrBars.splice(0, ui.mcrBars.length - 800);
      C.storeSave("mcr_bars", JSON.stringify(ui.mcrBars));
    }
  }

  function bindNavCursor() {
    ["nav-return", "nav-vol", "nav-dd", "nav-yield", "nav-util"].forEach(function (id) {
      const canvas = C.$(id);
      if (!canvas || canvas.getAttribute("data-cursor") === "1") return;
      canvas.setAttribute("data-cursor", "1");
      canvas.addEventListener("pointermove", function (event) {
        const rect = canvas.getBoundingClientRect();
        const x = event.clientX - rect.left;
        const padL = 48;
        const padR = 10;
        const plotW = Math.max(rect.width - padL - padR, 1);
        const ratio = Math.max(0, Math.min(1, (x - padL) / plotW));
        ui.navCursor = ratio;
        if (C.state.view === "nav") renderNav();
      });
    });
  }

  function bind() {
    const query = C.$("option-query");
    if (query) query.oninput = function () { ui.optionQuery = query.value; renderOption(); };
    const optionAccount = C.$("option-account");
    if (optionAccount) optionAccount.onchange = function () { ui.optionAccount = optionAccount.value; renderOption(); };
    const optionDir = C.$("option-dir");
    if (optionDir) optionDir.onclick = function (event) {
      const button = event.target.closest("button");
      if (!button) return;
      ui.optionDir = button.getAttribute("data-dir") || "合计";
      renderOption();
    };
    const navAccount = C.$("nav-account");
    if (navAccount) navAccount.onchange = function () { ui.navAccount = navAccount.value; renderNav(); };
    const navCompare = C.$("nav-compare");
    if (navCompare) navCompare.onchange = function () { ui.navCompare = navCompare.value; renderNav(); };
    const navBench = C.$("nav-bench");
    if (navBench) navBench.onchange = function () { ui.navBench = navBench.value; renderNav(); };
    const navMode = C.$("nav-mode");
    if (navMode) navMode.onclick = function (event) {
      const button = event.target.closest("button");
      if (!button) return;
      if (button.id === "nav-align") ui.navAlign = !ui.navAlign;
      else if (button.getAttribute("data-mode")) ui.navMode = button.getAttribute("data-mode");
      else if (button.getAttribute("data-capital")) ui.navCapital = button.getAttribute("data-capital");
      renderNav();
    };
    const child = C.$("child-account");
    if (child) child.onchange = function () { ui.exposureAccount = child.value; renderExposure("child"); };
    const parent = C.$("parent-account");
    if (parent) parent.onchange = function () { renderExposure("parent"); };
    const allBtn = C.$("main-all");
    if (allBtn) allBtn.onclick = function () {
      ui.allAccounts = !ui.allAccounts;
      renderMain(true);
    };
    const accountSearch = C.$("account-search");
    if (accountSearch) {
      accountSearch.oninput = function () { jumpAccount(accountSearch.value, true); };
      accountSearch.onkeydown = function (event) {
        if (event.key === "Enter") jumpAccount(accountSearch.value);
      };
    }
    const varProd = C.$("var-view-prod");
    if (varProd) varProd.onclick = function () { ui.varView = "product"; ui.varSort = "marginal"; renderVar(); };
    const varAcct = C.$("var-view-acct");
    if (varAcct) varAcct.onclick = function () { ui.varView = "account"; ui.varSort = "marginal"; renderVar(); };
    const varSort = C.$("var-sort");
    if (varSort) varSort.onchange = function () { ui.varSort = varSort.value; renderVar(); };
    ["sector", "product"].forEach(function (kind) {
      const host = C.$(kind + "-pnl-mode");
      if (!host) return;
      host.onclick = function (event) {
        const button = event.target.closest("button");
        if (!button) return;
        if (kind === "sector") ui.sectorPnl = button.getAttribute("data-mode") || "total";
        else ui.productPnl = button.getAttribute("data-mode") || "total";
        if (kind === "sector") renderSector();
        else renderProduct();
      };
    });
    bindNavCursor();
    document.querySelectorAll(".chart-full-btn").forEach(function (button) {
      button.onclick = function (event) {
        event.preventDefault();
        event.stopPropagation();
        setMcrFull(button.getAttribute("data-chart") || "");
      };
    });
    window.addEventListener("resize", function () {
      if (ui.mcrFull && C.state.view === "mcr") renderMcr();
    });
  }

  root.MomPages = {
    ui: ui,
    bind: bind,
    render: render,
    stampVar: stampVar,
    noteBook: noteBook,
    exitChartFull: exitChartFull,
  };
})(window);
