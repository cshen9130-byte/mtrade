/* Live Ronghang book from the Shanghai trading server. */
(function (root) {
  const C = root.MomCore;
  const book = {
    ok: false,
    error: "",
    asOf: 0,
    elapsed: 0,
    accounts: [],
    positions: [],
    fills: [],
    trades: [],
    orders: [],
    localOrders: [],
    names: {},
    mults: {},
    exchanges: {},
    expiries: {},
    listeners: [],
    timer: 0,
    busy: false,
    contractsBusy: false,
  };

  function takeContracts(contracts) {
    if (!contracts || typeof contracts !== "object") return;
    const names = contracts.names && typeof contracts.names === "object" ? contracts.names : {};
    const mults = contracts.mults && typeof contracts.mults === "object" ? contracts.mults : {};
    const exchanges = contracts.exchanges && typeof contracts.exchanges === "object" ? contracts.exchanges : {};
    const expiries = contracts.expiries && typeof contracts.expiries === "object" ? contracts.expiries : {};
    Object.keys(names).forEach(function (key) { book.names[key] = String(names[key]); });
    Object.keys(mults).forEach(function (key) { book.mults[key] = Number(mults[key]) || 0; });
    Object.keys(exchanges).forEach(function (key) { book.exchanges[key] = String(exchanges[key]); });
    Object.keys(expiries).forEach(function (key) { book.expiries[key] = Number(expiries[key]) || 0; });
  }

  function stamp(rows) {
    (rows || []).forEach(function (row) {
      const inst = row.instrument || "";
      if (!row.mult && book.mults[inst]) row.mult = book.mults[inst];
      if (!row.exchange && book.exchanges[inst]) row.exchange = book.exchanges[inst];
      if (!row.expiry && book.expiries[inst]) row.expiry = book.expiries[inst];
      if (!row.name && book.names[inst]) row.name = book.names[inst];
    });
  }

  function notify() {
    book.listeners.forEach(function (fn) {
      try { fn(book); } catch (exc) { console.error(exc); }
    });
  }

  async function loadContracts() {
    if (!C.state.token || book.contractsBusy) return;
    if (Object.keys(book.names).length) return;
    book.contractsBusy = true;
    try {
      const payload = await C.contractsGet();
      if (payload && payload.contracts) takeContracts(payload.contracts);
      else if (payload && payload.names) takeContracts(payload);
      stamp(book.positions);
      stamp(book.fills);
      stamp(book.trades);
      stamp(book.orders);
      stamp(book.localOrders);
      if (Object.keys(book.names).length) notify();
    } finally {
      book.contractsBusy = false;
    }
  }

  async function refresh() {
    if (!C.state.token || book.busy) return book;
    book.busy = true;
    try {
      if (!Object.keys(book.names).length) loadContracts();
      const payload = await C.bookGet();
      if (payload && payload.ok && payload.accounts) {
        book.ok = true;
        book.error = "";
        book.asOf = Number(payload.as_of) || Date.now() / 1000;
        book.elapsed = Number(payload.elapsed) || 0;
        takeContracts(payload.contracts);
        book.accounts = payload.accounts || [];
        if (payload.positions) book.positions = payload.positions;
        if (payload.fills) book.fills = payload.fills;
        if (payload.trades) book.trades = payload.trades;
        if (payload.orders) book.orders = payload.orders;
        if (payload.local_orders) book.localOrders = payload.local_orders;
        stamp(book.positions);
        stamp(book.fills);
        stamp(book.trades);
        stamp(book.orders);
        stamp(book.localOrders);
      } else {
        book.ok = false;
        book.error = (payload && payload.error) || "服务器融航还没有数据";
      }
      notify();
    } finally {
      book.busy = false;
    }
    return book;
  }

  function start() {
    stop();
    loadContracts();
    refresh();
    book.timer = setInterval(refresh, 100);
  }

  function stop() {
    if (book.timer) clearInterval(book.timer);
    book.timer = 0;
  }

  function onChange(fn) {
    book.listeners.push(fn);
  }

  function accounts() {
    return C.filterGroup(book.accounts);
  }

  function positions() {
    return C.filterGroup(book.positions);
  }

  function accountMap() {
    const found = {};
    book.accounts.forEach(function (row) { found[row.account] = row; });
    return found;
  }

  root.MomBook = {
    state: book,
    refresh: refresh,
    start: start,
    stop: stop,
    onChange: onChange,
    accounts: accounts,
    positions: positions,
    accountMap: accountMap,
  };
})(window);
