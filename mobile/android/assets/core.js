/* Shared login, HTTPS, formatting, tables, and charts for the phone desk. */
(function (root) {
  const AUTH_URL = "https://8.154.33.143/api/auth/login";
  const QUANT_API = "https://8.154.33.143/api/desk/quant";
  const BOOK_API = "https://47.102.251.152/api/tick";
  const HEALTH_API = "https://47.102.251.152/api/health";
  const CONTRACT_API = "https://47.102.251.152/api/contracts";
  const RADAR_API = "https://47.102.251.152/api/radar";
  const SITE = "https://8.154.33.143";
  const TRADING_HOST = "izu599vtldpfiiz";
  const OPTION_RE = /^[A-Za-z]{1,3}\d{3,4}(?:[CP]\d+|-[CP]-\d+)$/;

  const PROD_NAMES = {
    C: "玉米", CS: "淀粉", WH: "强麦", PM: "普麦", RR: "粳米", RI: "早籼稻", JR: "粳稻", LR: "晚籼稻",
    A: "黄大豆1号", B: "黄大豆2号", M: "豆粕", Y: "豆油", RM: "菜籽粕", OI: "菜籽油", RS: "油菜籽", PK: "花生", P: "棕榈油",
    SR: "白糖", CF: "棉花", CY: "棉纱", LG: "原木", SP: "纸浆", OP: "双胶纸",
    AP: "苹果", CJ: "红枣", LH: "生猪", JD: "鸡蛋",
    AU: "黄金", AG: "白银", PT: "铂", PD: "钯",
    CU: "沪铜", BC: "国际铜", AL: "沪铝", AO: "氧化铝", AD: "铝合金", ZN: "沪锌", PB: "沪铅", NI: "沪镍", SN: "沪锡",
    LC: "碳酸锂", PS: "多晶硅", SI: "工业硅",
    I: "铁矿石", SF: "硅铁", SM: "锰硅", RB: "螺纹钢", HC: "热卷", SS: "不锈钢", WR: "线材",
    JM: "焦煤", J: "煤炭", ZC: "动力煤", FG: "玻璃", BB: "胶合板", FB: "纤维板",
    SC: "原油", FU: "燃料油", LU: "低硫燃料油", PG: "液化石油气", BU: "沥青",
    TA: "PTA", EG: "乙二醇", PF: "短纤", PR: "瓶片", PL: "丙烯", PP: "聚丙烯", L: "塑料",
    BZ: "纯苯", PX: "对二甲苯", EB: "苯乙烯",
    RU: "天然橡胶", BR: "丁二烯橡胶", NR: "20号胶",
    SA: "纯碱", SH: "烧碱", V: "PVC", UR: "尿素", MA: "甲醇",
    EC: "航运指数",
    IH: "上证50", IF: "沪深300", IC: "中证500", IM: "中证1000", MO: "中证1000期权",
    IO: "沪深300期权", HO: "上证50期权",
    TS: "2年期国债", TF: "5年期国债", T: "10年期国债", TL: "30年期国债",
  };
  const PROD_SECTOR = {
    C: "农产", CS: "农产", WH: "农产", PM: "农产", RR: "农产", RI: "农产", JR: "农产", LR: "农产",
    A: "农产", B: "农产", M: "农产", Y: "农产", RM: "农产", OI: "农产", RS: "农产", PK: "农产", P: "农产",
    SR: "农产", CF: "农产", CY: "农产", LG: "农产", SP: "农产", OP: "农产",
    AP: "生鲜", CJ: "生鲜", LH: "生鲜", JD: "生鲜",
    AU: "贵金属", AG: "贵金属", PT: "贵金属", PD: "贵金属",
    CU: "有色", BC: "有色", AL: "有色", AO: "有色", AD: "有色", ZN: "有色", PB: "有色", NI: "有色", SN: "有色",
    LC: "新能源", PS: "新能源", SI: "新能源",
    I: "黑色", SF: "黑色", SM: "黑色", RB: "黑色", HC: "黑色", SS: "黑色", WR: "黑色",
    JM: "黑色", J: "黑色", ZC: "黑色", FG: "黑色", BB: "黑色", FB: "黑色",
    SC: "能源化工", FU: "能源化工", LU: "能源化工", PG: "能源化工", BU: "能源化工",
    TA: "能源化工", EG: "能源化工", PF: "能源化工", PR: "能源化工", PL: "能源化工", PP: "能源化工", L: "能源化工",
    BZ: "能源化工", PX: "能源化工", EB: "能源化工",
    RU: "能源化工", BR: "能源化工", NR: "能源化工",
    SA: "能源化工", SH: "能源化工", V: "能源化工", UR: "能源化工", MA: "能源化工",
    EC: "航运",
    IH: "股指", IF: "股指", IC: "股指", IM: "股指", MO: "股指",
    TS: "国债", TF: "国债", T: "国债", TL: "国债",
  };

  const state = {
    token: "",
    user: "",
    identifier: "",
    theme: "light",
    group: "all",
    view: "main",
    noticeTimer: 0,
  };

  const $ = (id) => document.getElementById(id);

  function nativeAvailable() {
    return typeof window.MomNative !== "undefined";
  }

  function storeSave(key, value) {
    if (nativeAvailable()) window.MomNative.save(key, value == null ? "" : String(value));
    else localStorage.setItem(key, value == null ? "" : String(value));
  }

  function storeLoad(key) {
    if (nativeAvailable()) return window.MomNative.load(key) || "";
    return localStorage.getItem(key) || "";
  }

  const pendingHttp = {};
  let httpSeq = 0;
  window.__onNativeHttp = function (id, status, body) {
    const waiter = pendingHttp[id];
    if (!waiter) return;
    delete pendingHttp[id];
    waiter({ status: status, body: body || "" });
  };

  function nativeHttp(method, url, headers, body) {
    return new Promise(function (resolve) {
      const id = String(++httpSeq);
      pendingHttp[id] = resolve;
      window.MomNative.http(id, method, url, JSON.stringify(headers || {}), body || "");
    });
  }

  async function request(method, url, headers, body) {
    if (nativeAvailable()) return nativeHttp(method, url, headers, body);
    try {
      const response = await fetch(url, {
        method: method,
        headers: headers,
        body: body || undefined,
      });
      return { status: response.status, body: await response.text() };
    } catch (exc) {
      return { status: 0, body: JSON.stringify({ ok: false, error: "无法连接投研系统" }) };
    }
  }

  function parseBody(raw) {
    try {
      const payload = JSON.parse(raw || "{}");
      return payload && typeof payload === "object" ? payload : {};
    } catch (exc) {
      return {};
    }
  }

  function errorText(status, payload) {
    if (payload && typeof payload.error === "string" && payload.error.trim()) {
      return payload.error.trim().slice(0, 80);
    }
    if (status === 401) return "账号或密码错误";
    if (status >= 500) return "投研系统暂时不可用";
    if (!status) return "无法连接母基金AI投研系统";
    return "投研系统拒绝了这次登录";
  }

  function tradingAllowed(user) {
    if (!user || typeof user !== "object") return false;
    if (user.role === "admin") return true;
    return user.permissions && user.permissions.tradingDesk === true;
  }

  async function login(identifier, password) {
    const loginRes = await request("POST", AUTH_URL, {
      "Content-Type": "application/json",
      Accept: "application/json",
    }, JSON.stringify({ identifier: identifier, password: password, client: "trading-desk" }));
    const loginPayload = parseBody(loginRes.body);
    if (loginRes.status !== 200) return { ok: false, error: errorText(loginRes.status, loginPayload) };
    const user = loginPayload.user;
    if (loginPayload.ok !== true || !user || typeof user !== "object") {
      return { ok: false, error: "投研系统未授权该账户" };
    }
    if (!tradingAllowed(user)) return { ok: false, error: "该账户没有交易权限" };
    const sessionRes = await request("POST", QUANT_API + "/session", {
      "Content-Type": "application/json",
      Accept: "application/json",
    }, JSON.stringify({ identifier: identifier, password: password }));
    const sessionPayload = parseBody(sessionRes.body);
    const token = sessionPayload && sessionPayload.ok === true && typeof sessionPayload.token === "string"
      ? sessionPayload.token.trim() : "";
    if (!token) {
      if (sessionRes.status !== 200) {
        return { ok: false, error: errorText(sessionRes.status, sessionPayload) };
      }
      return { ok: false, error: "量化通道没有打开，请重新登录" };
    }
    const name = (typeof user.name === "string" && user.name.trim())
      || (typeof user.email === "string" && user.email.trim())
      || identifier;
    return { ok: true, token: token, name: name };
  }

  function onAuthLost() {
    state.token = "";
    storeSave("token", "");
    if (root.MomApp && root.MomApp.showLogin) root.MomApp.showLogin("请重新登录");
  }

  async function api(path, body) {
    if (!state.token) return { ok: false, error: "请重新登录" };
    const headers = {
      Authorization: "Bearer " + state.token,
      Accept: "application/json",
    };
    if (body != null) headers["Content-Type"] = "application/json";
    const result = await request(body != null ? "POST" : "GET", QUANT_API + path, headers, body != null ? JSON.stringify(body) : "");
    const payload = parseBody(result.body);
    if (result.status === 401) {
      onAuthLost();
      return { ok: false, error: "请重新登录" };
    }
    if (!result.status && body != null) return { ok: false, error: "交易服务器没连上" };
    if (!result.status) return { ok: false, error: payload.error || "交易服务器没连上" };
    return payload;
  }

  async function siteGet(path) {
    const result = await request("GET", SITE + path, { Accept: "application/json" }, "");
    const payload = parseBody(result.body);
    if (!result.status) return { ok: false, error: "投研系统没连上" };
    return payload;
  }

  async function bookGet() {
    if (!state.token) return { ok: false, error: "请重新登录" };
    const asOf = root.MomBook && root.MomBook.state ? Number(root.MomBook.state.asOf) || 0 : 0;
    const ready = root.MomBook && root.MomBook.state && (root.MomBook.state.accounts || []).length;
    const url = BOOK_API + "?delta=1" + (asOf && ready ? "&as_of=" + encodeURIComponent(String(asOf)) : "");
    const result = await request("GET", url, {
      Authorization: "Bearer " + state.token,
      Accept: "application/json",
    }, "");
    const payload = parseBody(result.body);
    if (result.status === 401) {
      onAuthLost();
      return { ok: false, error: "请重新登录" };
    }
    if (!result.status) return { ok: false, error: payload.error || "交易服务器没连上" };
    return payload;
  }

  async function radarGet(group, after) {
    if (!state.token) return { ok: false, error: "请重新登录" };
    const url = RADAR_API + "?group=" + encodeURIComponent(group || "all")
      + "&after=" + encodeURIComponent(String(after || 0));
    const result = await request("GET", url, {
      Authorization: "Bearer " + state.token,
      Accept: "application/json",
    }, "");
    const payload = parseBody(result.body);
    if (result.status === 401) {
      onAuthLost();
      return { ok: false, error: "请重新登录" };
    }
    if (!result.status) return { ok: false, error: payload.error || "交易服务器没连上" };
    return payload;
  }

  async function healthGet() {
    if (!state.token) return { ok: false, error: "请重新登录" };
    const result = await request("GET", HEALTH_API, {
      Authorization: "Bearer " + state.token,
      Accept: "application/json",
    }, "");
    const payload = parseBody(result.body);
    if (result.status === 401) {
      onAuthLost();
      return { ok: false, error: "请重新登录" };
    }
    if (!result.status) return { ok: false, error: payload.error || "交易服务器没连上" };
    return payload;
  }

  async function contractsGet() {
    if (!state.token) return { ok: false, error: "请重新登录" };
    const result = await request("GET", CONTRACT_API, {
      Authorization: "Bearer " + state.token,
      Accept: "application/json",
    }, "");
    const payload = parseBody(result.body);
    if (result.status === 401) {
      onAuthLost();
      return { ok: false, error: "请重新登录" };
    }
    if (!result.status) return { ok: false, error: payload.error || "交易服务器没连上" };
    return payload;
  }

  function apiGet(path) { return api(path, null); }
  function apiPost(path, body) { return api(path, body || {}); }

  function isTradingServer(health) {
    const host = String((health && health.host) || "").toLowerCase();
    return health && health.service === "quant" && host === TRADING_HOST;
  }

  function showNotice(text) {
    const box = $("notice");
    if (!box) return;
    if (!text) {
      box.classList.add("hidden");
      return;
    }
    box.textContent = text;
    box.classList.remove("hidden");
    clearTimeout(state.noticeTimer);
    state.noticeTimer = setTimeout(function () { box.classList.add("hidden"); }, 4200);
  }

  function confirmDialog(title, body) {
    return new Promise(function (resolve) {
      $("dialog-title").textContent = title;
      $("dialog-body").textContent = body;
      $("dialog").classList.remove("hidden");
      const done = function (ok) {
        $("dialog").classList.add("hidden");
        $("dialog-ok").onclick = null;
        $("dialog-cancel").onclick = null;
        resolve(ok);
      };
      $("dialog-ok").onclick = function () { done(true); };
      $("dialog-cancel").onclick = function () { done(false); };
    });
  }

  function money(value) {
    if (value == null || value === "") return "";
    const number = Number(value);
    if (!isFinite(number)) return "";
    return number.toLocaleString("zh-CN", { maximumFractionDigits: 0 });
  }

  function money2(value) {
    if (value == null || value === "") return "";
    const number = Number(value);
    if (!isFinite(number)) return "";
    return number.toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }

  function qty(value) {
    if (value == null || value === "") return "";
    const number = Number(value);
    if (!isFinite(number)) return "";
    return String(Math.round(number));
  }

  function pct(value) {
    if (value == null || !isFinite(value)) return "";
    return (value * 100).toFixed(2) + "%";
  }

  function pct4(value) {
    if (value == null || !isFinite(value)) return "";
    return (value * 100).toFixed(4) + "%";
  }

  function tone(value) {
    const number = Number(value);
    if (!isFinite(number) || number === 0) return "";
    return number > 0 ? "up" : "dn";
  }

  function jsRound(value) {
    return Math.floor(Number(value) + 0.5);
  }

  function isOption(instrument) {
    return OPTION_RE.test(String(instrument || ""));
  }

  function productOf(instrument) {
    const text = String(instrument || "");
    let end = 0;
    while (end < text.length && /[A-Za-z]/.test(text[end])) end += 1;
    return text.slice(0, end).toUpperCase();
  }

  function productLabel(code) {
    const name = PROD_NAMES[code] || "";
    return name ? code + " " + name : code;
  }

  function inGroup(account, group) {
    const name = String(account || "").trim().toLowerCase();
    if (group === "rc" || group === "rx") return name.indexOf(group) === 0;
    return true;
  }

  function filterGroup(rows, group) {
    group = group || state.group;
    if (group !== "rc" && group !== "rx") return rows || [];
    return (rows || []).filter(function (row) { return inGroup(row.account, group); });
  }

  function sessionDay(now) {
    const moment = now || new Date();
    const day = new Date(moment.getFullYear(), moment.getMonth(), moment.getDate());
    if (moment.getHours() >= 21) day.setDate(day.getDate() + 1);
    while (day.getDay() === 0 || day.getDay() === 6) day.setDate(day.getDate() + 1);
    const month = String(day.getMonth() + 1).padStart(2, "0");
    const date = String(day.getDate()).padStart(2, "0");
    return day.getFullYear() + "-" + month + "-" + date;
  }

  function foldOpen() {
    return window.innerWidth >= 680;
  }

  function applyFold() {
    document.body.classList.toggle("fold", foldOpen());
    document.body.classList.toggle("phone", !foldOpen());
  }

  function applyTheme(name) {
    state.theme = name === "dark" ? "dark" : "light";
    document.body.classList.toggle("dark", state.theme === "dark");
    storeSave("theme", state.theme);
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute("content", state.theme === "dark" ? "#0f141b" : "#b42318");
  }

  const tableSorts = {};
  const TEXT_SORT = {
    account: 1, instrument: 1, side: 1, contract: 1, name: 1, status: 1,
    when: 1, offset: 1, kind: 1, sector: 1, prod: 1, hedge: 1, trade_date: 1,
  };
  let sortClick = false;

  function cellText(cell) {
    if (cell && typeof cell === "object") return cell.text == null ? "" : String(cell.text);
    return cell == null ? "" : String(cell);
  }

  function cellTone(cell) {
    return cell && typeof cell === "object" && cell.tone ? cell.tone : "";
  }

  function sortValue(row, key) {
    if (row._sort && Object.prototype.hasOwnProperty.call(row._sort, key)) {
      const raw = row._sort[key];
      if (raw == null || raw === "") return null;
      return raw;
    }
    const text = cellText(row[key]).trim();
    if (!text || text === "—" || text === "-") return null;
    const cleaned = text.replace(/,/g, "").replace(/%/g, "");
    if (/^[+-]?\d+(\.\d+)?$/.test(cleaned)) return Number(cleaned);
    return text;
  }

  function sortRows(rows, key, dir) {
    return rows.map(function (row, index) { return { row: row, index: index }; }).sort(function (a, b) {
      const av = sortValue(a.row, key);
      const bv = sortValue(b.row, key);
      if (av == null && bv == null) return a.index - b.index;
      if (av == null) return 1;
      if (bv == null) return -1;
      let cmp = 0;
      if (typeof av === "number" && typeof bv === "number") cmp = av - bv;
      else cmp = String(av).localeCompare(String(bv), "zh");
      if (cmp === 0) return a.index - b.index;
      return dir < 0 ? -cmp : cmp;
    }).map(function (item) { return item.row; });
  }

  function syncWrapScroll(wrap) {
    if (!wrap) return;
    wrap.classList.toggle("can-scroll-y", wrap.scrollHeight - wrap.clientHeight > 2);
  }

  function pageScroller(from) {
    let node = from && from.parentElement;
    while (node && node !== document.body && node !== document.documentElement) {
      const overflowY = window.getComputedStyle(node).overflowY;
      if ((overflowY === "auto" || overflowY === "scroll" || overflowY === "overlay") && node.scrollHeight - node.clientHeight > 2) {
        return node;
      }
      node = node.parentElement;
    }
    return document.scrollingElement || document.documentElement;
  }

  let pageTouch = 0;
  let pageScrolledAt = 0;
  let pageHoldBound = false;

  function markPageScroll() {
    pageScrolledAt = Date.now();
  }

  function bindPageHold() {
    if (pageHoldBound) return;
    pageHoldBound = true;
    const hold = function () { pageTouch += 1; };
    const release = function () {
      pageTouch = Math.max(0, pageTouch - 1);
      markPageScroll();
    };
    document.addEventListener("touchstart", hold, { passive: true, capture: true });
    document.addEventListener("touchend", release, { passive: true, capture: true });
    document.addEventListener("touchcancel", release, { passive: true, capture: true });
    document.addEventListener("scroll", markPageScroll, { passive: true, capture: true });
    window.addEventListener("scroll", markPageScroll, { passive: true });
  }

  function pageHeld() {
    if (pageTouch > 0) return true;
    return Date.now() - pageScrolledAt < 800;
  }

  function bindWrap(wrap) {
    if (!wrap || wrap.dataset.bound === "1") return;
    wrap.dataset.bound = "1";
    const hold = function () { wrap.dataset.hold = "1"; };
    const release = function () {
      wrap.dataset.hold = "0";
      wrap.dataset.scrolled = String(Date.now());
    };
    wrap.addEventListener("scroll", function () {
      wrap.dataset.scrolled = String(Date.now());
    }, { passive: true });
    wrap.addEventListener("touchstart", hold, { passive: true });
    wrap.addEventListener("touchend", release, { passive: true });
    wrap.addEventListener("touchcancel", release, { passive: true });
    wrap.addEventListener("pointerdown", hold);
    wrap.addEventListener("pointerup", release);
    wrap.addEventListener("pointercancel", release);
    window.addEventListener("pointerup", release);
    window.addEventListener("touchend", release, { passive: true });
    bindPageScroll(wrap);
    syncWrapScroll(wrap);
    if (window.ResizeObserver) {
      const observer = new ResizeObserver(function () { syncWrapScroll(wrap); });
      observer.observe(wrap);
      if (wrap.firstElementChild) observer.observe(wrap.firstElementChild);
    }
  }

  function bindPageScroll(wrap) {
    let startX = 0;
    let startY = 0;
    let lastY = 0;
    let lastT = 0;
    let axis = "";
    let parent = null;
    let parentOrigin = 0;
    let forwardY = 0;
    let forwardParent = 0;
    let forwarding = false;
    let parentMoved = false;

    function atTop() { return wrap.scrollTop <= 1; }
    function atBottom() { return wrap.scrollTop + wrap.clientHeight >= wrap.scrollHeight - 1; }

    wrap.addEventListener("touchstart", function (event) {
      if (!event.touches || !event.touches[0]) return;
      const touch = event.touches[0];
      startX = touch.clientX;
      startY = lastY = touch.clientY;
      lastT = Date.now();
      axis = "";
      parent = pageScroller(wrap);
      parentOrigin = parent ? parent.scrollTop : 0;
      forwarding = false;
      parentMoved = false;
      syncWrapScroll(wrap);
    }, { passive: true });

    wrap.addEventListener("touchmove", function (event) {
      if (!event.touches || !event.touches[0] || !parent) return;
      const touch = event.touches[0];
      const dx = touch.clientX - startX;
      const dy = touch.clientY - startY;
      if (!axis && (Math.abs(dx) > 8 || Math.abs(dy) > 8)) {
        axis = Math.abs(dy) >= Math.abs(dx) ? "y" : "x";
      }
      lastY = touch.clientY;
      lastT = Date.now();
      if (axis !== "y") return;
      if (!forwarding && Math.abs(parent.scrollTop - parentOrigin) > 1) parentMoved = true;
      const canY = wrap.classList.contains("can-scroll-y");
      const towardTop = dy > 0;
      const towardBottom = dy < 0;
      const trapped = !canY || (towardTop && atTop()) || (towardBottom && atBottom());
      if (!trapped) {
        forwarding = false;
        parentOrigin = parent.scrollTop;
        return;
      }
      if (parentMoved) return;
      if (!forwarding) {
        forwarding = true;
        forwardY = touch.clientY;
        forwardParent = parent.scrollTop;
      }
      parent.scrollTop = forwardParent - (touch.clientY - forwardY);
      wrap.dataset.scrolled = String(Date.now());
    }, { passive: true });

    wrap.addEventListener("touchend", function () { forwarding = false; }, { passive: true });
    wrap.addEventListener("touchcancel", function () { forwarding = false; }, { passive: true });
  }

  function tableHeld(host) {
    const wrap = host && host.querySelector ? host.querySelector(".table-wrap") : host;
    if (!wrap || !wrap.classList || !wrap.classList.contains("table-wrap")) return false;
    if (wrap.dataset.hold === "1") return true;
    return Date.now() - Number(wrap.dataset.scrolled || 0) < 800;
  }

  function fillCell(td, cell, align) {
    td.textContent = cellText(cell);
    td.className = "";
    const toneName = cellTone(cell);
    if (toneName) td.classList.add(toneName);
    if (align === "e") td.classList.add("num");
  }

  function columnStamp(columns) {
    return columns.map(function (col) { return col.key + ":" + col.title + ":" + (col.align || ""); }).join("|");
  }

  function paintHead(headRow, columns, sortState, sortable, onSort) {
    headRow.innerHTML = "";
    columns.forEach(function (col) {
      const th = document.createElement("th");
      const active = sortable && sortState && sortState.key === col.key;
      th.textContent = col.title + (active ? (sortState.dir < 0 ? " ▼" : " ▲") : "");
      th.className = (col.align === "e" ? "num" : "") + (sortable ? " sortable" : "") + (active ? " sorted" : "");
      if (sortable) {
        th.onclick = function (event) {
          event.stopPropagation();
          onSort(col.key);
        };
      }
      headRow.appendChild(th);
    });
  }

  function paintBody(tbody, columns, rows, options) {
    tbody.innerHTML = "";
    if (!rows.length) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = columns.length;
      td.className = "empty";
      td.textContent = options.empty || "没有数据";
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }
    rows.forEach(function (row, index) {
      const tr = document.createElement("tr");
      if (row._mark) tr.className = row._mark;
      if (options.picked && options.picked === row._key) tr.classList.add("picked");
      if (row._key) tr.setAttribute("data-key", row._key);
      columns.forEach(function (col) {
        const td = document.createElement("td");
        fillCell(td, row[col.key], col.align);
        tr.appendChild(td);
      });
      if (options.onPick) {
        tr.onclick = function () { options.onPick(row, index); };
      }
      tbody.appendChild(tr);
    });
  }

  function paintFoot(tableEl, columns, rows, options) {
    const old = tableEl.querySelector("tfoot");
    if (old) old.remove();
    if (!(options.total && rows.length)) return;
    const tfoot = document.createElement("tfoot");
    const tr = document.createElement("tr");
    tr.className = "total";
    columns.forEach(function (col) {
      const td = document.createElement("td");
      fillCell(td, options.total[col.key], col.align);
      tr.appendChild(td);
    });
    tfoot.appendChild(tr);
    tableEl.appendChild(tfoot);
  }

  function table(host, columns, rows, options) {
    options = options || {};
    if (!options.force && !sortClick && tableHeld(host)) return;
    const sortId = options.sortId || host.id || "";
    const sortable = options.sortable !== false && !!sortId;
    const sourceRows = rows;
    let sortState = null;
    if (sortable) {
      sortState = tableSorts[sortId];
      if (!sortState) {
        const key = options.defaultSort || "";
        sortState = {
          key: key,
          dir: options.defaultDir == null ? (key && TEXT_SORT[key] ? 1 : -1) : options.defaultDir,
        };
        tableSorts[sortId] = sortState;
      }
      if (sortState.key) rows = sortRows(sourceRows, sortState.key, sortState.dir);
    }
    const stamp = columnStamp(columns) + "|" + (options.onPick ? "p" : "") + "|" + (sortable ? "s" : "");
    let wrap = host.querySelector(".table-wrap");
    let tableEl = wrap && wrap.querySelector("table.grid");
    const reuse = wrap && tableEl && wrap.getAttribute("data-stamp") === stamp;
    if (!reuse) {
      host.innerHTML = "";
      wrap = document.createElement("div");
      wrap.className = "table-wrap";
      wrap.setAttribute("data-stamp", stamp);
      tableEl = document.createElement("table");
      tableEl.className = options.onPick ? "grid pickable" : "grid";
      const thead = document.createElement("thead");
      thead.appendChild(document.createElement("tr"));
      tableEl.appendChild(thead);
      tableEl.appendChild(document.createElement("tbody"));
      wrap.appendChild(tableEl);
      host.appendChild(wrap);
    } else {
      tableEl.className = options.onPick ? "grid pickable" : "grid";
    }
    bindWrap(wrap);
    const headRow = tableEl.querySelector("thead tr");
    paintHead(headRow, columns, sortState, sortable, function (key) {
      if (sortState.key === key) sortState.dir = -sortState.dir;
      else {
        sortState.key = key;
        sortState.dir = TEXT_SORT[key] ? 1 : -1;
      }
      sortClick = true;
      table(host, columns, host._tableRows || sourceRows, host._tableOptions || options);
      sortClick = false;
    });
    paintBody(tableEl.querySelector("tbody"), columns, rows, options);
    paintFoot(tableEl, columns, rows, options);
    syncWrapScroll(wrap);
    host._tableRows = sourceRows;
    host._tableOptions = options;
    if (options.revealKey) {
      const picked = tableEl.querySelector('tr[data-key="' + options.revealKey + '"]');
      if (picked) {
        const head = tableEl.querySelector("thead");
        const foot = tableEl.querySelector("tfoot");
        const headH = head ? head.offsetHeight : 0;
        const footH = foot ? foot.offsetHeight : 0;
        const top = picked.offsetTop - headH;
        const bottom = picked.offsetTop + picked.offsetHeight + footH;
        if (top < wrap.scrollTop) wrap.scrollTop = Math.max(0, top);
        else if (bottom > wrap.scrollTop + wrap.clientHeight) wrap.scrollTop = bottom - wrap.clientHeight;
      }
    }
  }

  function lineChart(canvas, series, options) {
    options = options || {};
    const ctx = canvas.getContext("2d");
    const width = canvas.clientWidth || 320;
    const height = canvas.clientHeight || 180;
    const ratio = window.devicePixelRatio || 1;
    canvas.width = Math.floor(width * ratio);
    canvas.height = Math.floor(height * ratio);
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    ctx.clearRect(0, 0, width, height);
    const pad = { l: 44, r: 10, t: 12, b: 24 };
    const plotW = width - pad.l - pad.r;
    const plotH = height - pad.t - pad.b;
    const ink = getComputedStyle(document.body).getPropertyValue("--ink").trim() || "#1c2430";
    const muted = getComputedStyle(document.body).getPropertyValue("--muted").trim() || "#667085";
    const line = getComputedStyle(document.body).getPropertyValue("--line").trim() || "#e3e8ef";
    let min = Infinity;
    let max = -Infinity;
    let count = 0;
    series.forEach(function (item) {
      (item.points || []).forEach(function (point) {
        if (point.y == null || !isFinite(point.y)) return;
        min = Math.min(min, point.y);
        max = Math.max(max, point.y);
        count += 1;
      });
    });
    if (!count) {
      ctx.fillStyle = muted;
      ctx.font = "12px Microsoft YaHei, sans-serif";
      ctx.fillText(options.empty || "还没有曲线", pad.l, height / 2);
      return;
    }
    if (min === max) {
      min -= 1;
      max += 1;
    }
    const span = max - min;
    min -= span * 0.08;
    max += span * 0.08;
    ctx.strokeStyle = line;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(pad.l, pad.t);
    ctx.lineTo(pad.l, pad.t + plotH);
    ctx.lineTo(pad.l + plotW, pad.t + plotH);
    ctx.stroke();
    ctx.fillStyle = muted;
    ctx.font = "10px Microsoft YaHei, sans-serif";
    ctx.fillText(max.toFixed(options.digits == null ? 1 : options.digits), 4, pad.t + 8);
    ctx.fillText(min.toFixed(options.digits == null ? 1 : options.digits), 4, pad.t + plotH);
    series.forEach(function (item) {
      const points = item.points || [];
      if (points.length < 2) return;
      ctx.strokeStyle = item.color || "#c81e1e";
      ctx.lineWidth = item.width || 1.6;
      ctx.beginPath();
      points.forEach(function (point, index) {
        const x = pad.l + (points.length === 1 ? 0 : index / (points.length - 1) * plotW);
        const y = pad.t + (1 - (point.y - min) / (max - min)) * plotH;
        if (index === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      });
      ctx.stroke();
    });
    ctx.fillStyle = ink;
  }

  function barChart(canvas, rows, options) {
    options = options || {};
    const ctx = canvas.getContext("2d");
    const width = canvas.clientWidth || 320;
    const height = Math.max(canvas.clientHeight || 180, rows.length * 22 + 16);
    const ratio = window.devicePixelRatio || 1;
    canvas.width = Math.floor(width * ratio);
    canvas.height = Math.floor(height * ratio);
    canvas.style.height = height + "px";
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    ctx.clearRect(0, 0, width, height);
    if (!rows.length) return;
    const max = Math.max.apply(null, rows.map(function (row) { return Math.abs(row.value); }).concat([1]));
    const left = 78;
    rows.forEach(function (row, index) {
      const y = 8 + index * 22;
      ctx.fillStyle = getComputedStyle(document.body).getPropertyValue("--muted").trim();
      ctx.font = "11px Microsoft YaHei, sans-serif";
      ctx.fillText(row.label, 4, y + 12);
      const barW = Math.max(2, Math.abs(row.value) / max * (width - left - 56));
      ctx.fillStyle = row.value >= 0 ? "#d92d20" : "#079455";
      ctx.fillRect(left, y, barW, 14);
      ctx.fillStyle = getComputedStyle(document.body).getPropertyValue("--ink").trim();
      ctx.fillText(options.format ? options.format(row.value) : String(Math.round(row.value)), left + barW + 6, y + 12);
    });
  }

  root.MomCore = {
    AUTH_URL: AUTH_URL,
    QUANT_API: QUANT_API,
    BOOK_API: BOOK_API,
    CONTRACT_API: CONTRACT_API,
    RADAR_API: RADAR_API,
    SITE: SITE,
    TRADING_HOST: TRADING_HOST,
    PROD_NAMES: PROD_NAMES,
    PROD_SECTOR: PROD_SECTOR,
    state: state,
    $: $,
    storeSave: storeSave,
    storeLoad: storeLoad,
    request: request,
    parseBody: parseBody,
    login: login,
    api: api,
    apiGet: apiGet,
    apiPost: apiPost,
    bookGet: bookGet,
    healthGet: healthGet,
    radarGet: radarGet,
    contractsGet: contractsGet,
    siteGet: siteGet,
    isTradingServer: isTradingServer,
    showNotice: showNotice,
    confirmDialog: confirmDialog,
    money: money,
    money2: money2,
    qty: qty,
    pct: pct,
    pct4: pct4,
    tone: tone,
    jsRound: jsRound,
    isOption: isOption,
    productOf: productOf,
    productLabel: productLabel,
    inGroup: inGroup,
    filterGroup: filterGroup,
    sessionDay: sessionDay,
    foldOpen: foldOpen,
    applyFold: applyFold,
    applyTheme: applyTheme,
    table: table,
    tableHeld: tableHeld,
    bindPageHold: bindPageHold,
    pageHeld: pageHeld,
    lineChart: lineChart,
    barChart: barChart,
  };
})(window);
