(function () {
  const AUTH_URL = "https://8.154.33.143/api/auth/login";
  const QUANT_API = "https://8.154.33.143/api/desk/quant";
  const TRADING_HOST = "izu599vtldpfiiz";
  const ACCOUNTS = ["rx000", "rx222", "rc20"];
  const EMERGENCY_ACCOUNTS = ["rx000", "rx222", "rc20"];
  const NOT_FOLLOWED = { rx000: true, rx222: true, rc20: true };
  const SUGGESTED = ["rx313", "rx388", "rx391"];
  const STATUS_TEXT = { standby: "待命", running: "运行中", paused: "已暂停", done: "已结束", error: "异常" };
  const ACCOUNT_RE = /^[a-z][a-z0-9]{1,15}$/;

  const state = {
    token: "",
    user: "",
    account: "rx000",
    selected: "follow",
    runs: [],
    online: false,
    parsed: null,
    parsedText: "",
    scaleDirty: false,
    multipleDirty: false,
    ticksDirty: false,
    delayDirty: false,
    spDelayDirty: false,
    drafts: [],
    pendingSources: {},
    busy: false,
    pollTimer: 0,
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
    if (!token) return { ok: false, error: "量化通道没有打开，请重新登录" };
    const name = (typeof user.name === "string" && user.name.trim())
      || (typeof user.email === "string" && user.email.trim())
      || identifier;
    return { ok: true, token: token, name: name };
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
      state.token = "";
      storeSave("token", "");
      showLogin("请重新登录");
      return { ok: false, error: "请重新登录" };
    }
    if (!result.status && body != null) return { ok: false, error: "交易服务器没连上" };
    return payload;
  }

  function apiGet(path) { return api(path, null); }
  function apiPost(path, body) { return api(path, body || {}); }

  function isTradingServer(health) {
    const host = String((health && health.host) || "").toLowerCase();
    return health && health.service === "quant" && host === TRADING_HOST;
  }

  function accountName(value) {
    const name = String(value || "").trim().toLowerCase();
    return ACCOUNT_RE.test(name) ? name : "";
  }

  function emergencyAll() {
    try { return JSON.parse(storeLoad("emergency") || "{}") || {}; }
    catch (exc) { return {}; }
  }

  function emergencyState(account) {
    const row = emergencyAll()[account] || {};
    const restore = Array.isArray(row.restore) ? row.restore.map(String) : [];
    return { off: !!row.off, restore: restore };
  }

  function writeEmergency(account, off, restore) {
    const data = emergencyAll();
    data[account] = { off: !!off, restore: restore || [] };
    storeSave("emergency", JSON.stringify(data));
  }

  function runIsOn(run) {
    if (!run || !run.id) return false;
    if (run.strategy === "mirror") {
      if (!run.working) return false;
      if ("paused" in run) return !run.paused;
      return run.status === "running";
    }
    return run.status === "running";
  }

  function followRun() {
    return state.runs.find(function (run) { return run.strategy === "follow"; }) || null;
  }

  function runBySource(source) {
    return state.runs.find(function (run) {
      return run.strategy === "mirror" && (run.source || "rx000") === source;
    }) || null;
  }

  function runId(source) {
    return source === "rx000" ? "rx222-mirror" : "rx222-follow-" + source;
  }

  function followSources() {
    const found = [];
    if (state.account !== "rx222") return found;
    state.runs.forEach(function (run) {
      if (run.strategy !== "mirror") return;
      const name = accountName(run.source || "");
      if (name && name !== "rx222" && name !== "rc20" && found.indexOf(name) < 0) found.push(name);
    });
    Object.keys(state.pendingSources).forEach(function (name) {
      if (found.indexOf(name) < 0) found.push(name);
    });
    return found;
  }

  function currentSource() {
    if (state.account === "rx222" && String(state.selected).indexOf("src:") === 0) {
      return state.selected.slice(4);
    }
    return "";
  }

  function selectedRun() {
    if (String(state.selected).indexOf("draft:") === 0) {
      return { draft: true, id: state.selected, strategy: "mirror", status: "standby" };
    }
    if (String(state.selected).indexOf("src:") === 0) {
      return runBySource(state.selected.slice(4));
    }
    return followRun();
  }

  function visibleRuns() {
    const rows = state.runs.filter(function (run) {
      if (state.account !== "rx222" && run.strategy === "mirror") return false;
      return true;
    });
    if (state.account === "rx222") {
      state.drafts.forEach(function (draft) {
        rows.push({
          id: draft.id,
          strategy: "mirror",
          source: draft.source || "",
          status: "standby",
          draft: true,
          message: draft.source ? "正在加上 " + draft.source : "在参数里选账户",
        });
      });
    }
    return rows;
  }

  function savedScale(run) {
    run = run || followRun();
    let raw = run && run.signal_scale;
    if (raw == null) raw = state.account === "rx000" ? 4 : 1;
    let number = parseInt(raw, 10);
    if (!(number >= 1)) number = 1;
    if (number > 10) number = 10;
    return number;
  }

  function showNotice(text) {
    const box = $("notice");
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

  window.__onAndroidBack = function () {
    if (!$("dialog").classList.contains("hidden")) {
      $("dialog-cancel").click();
      return true;
    }
    return false;
  };

  function showLogin(message) {
    stopPoll();
    $("app").classList.add("hidden");
    $("login").classList.remove("hidden");
    $("login-error").textContent = message || "";
    $("login-btn").disabled = false;
    $("login-btn").textContent = "登录";
  }

  function showApp() {
    $("login").classList.add("hidden");
    $("app").classList.remove("hidden");
    $("who").textContent = state.user;
    $("login-pass").value = "";
    renderTabs();
    startPoll();
  }

  function renderTabs() {
    const nav = $("account-tabs");
    nav.innerHTML = "";
    ACCOUNTS.forEach(function (account) {
      const button = document.createElement("button");
      button.textContent = account;
      if (account === state.account) button.className = "active";
      button.onclick = function () {
        state.account = account;
        state.selected = account === "rx222" ? "src:rx000" : "follow";
        state.scaleDirty = false;
        state.multipleDirty = false;
        state.ticksDirty = false;
        state.delayDirty = false;
        state.spDelayDirty = false;
        $("signal-scale").value = String(account === "rx000" ? 4 : 1);
        renderTabs();
        refresh();
      };
      nav.appendChild(button);
    });
    $("run-account").textContent = state.account;
    renderStrategies();
  }

  function renderStrategies() {
    const box = $("strategy-actions");
    box.innerHTML = "";
    const items = [{ id: "follow", name: "跟日间信号" }];
    if (state.account === "rx222") {
      items.push({ id: "src:rx000", name: "跟 rx000" });
      followSources().forEach(function (source) {
        if (source !== "rx000") items.push({ id: "src:" + source, name: "跟 " + source });
      });
      items.push({ id: "account", name: "跟其他账户" });
    }
    items.forEach(function (item) {
      const button = document.createElement("button");
      button.textContent = item.name;
      const active = item.id === state.selected
        || (item.id === "account" && String(state.selected).indexOf("draft:") === 0);
      if (active) button.className = "primary";
      button.onclick = function () {
        if (item.id === "account") {
          const id = "draft:" + Date.now();
          state.drafts.push({ id: id, source: "" });
          state.selected = id;
        } else {
          state.selected = item.id;
        }
        state.multipleDirty = false;
        state.ticksDirty = false;
        state.delayDirty = false;
        state.spDelayDirty = false;
        render();
        renderStrategies();
      };
      box.appendChild(button);
    });
  }

  function paintSwitch(button, on) {
    button.textContent = on ? "开" : "关";
    button.classList.toggle("on", !!on);
  }

  function switchOn(button) {
    return button.textContent === "开";
  }

  function setLink() {
    const link = $("link");
    if (state.online) {
      link.textContent = "交易服务器已连接";
    } else if (!state.token) {
      link.textContent = "请重新登录";
    } else {
      link.textContent = "交易服务器未连接";
    }
  }

  function runTitle(run) {
    if (run.draft) return run.source ? "跟账户 · " + run.source : "跟账户";
    if (run.strategy === "mirror") return "跟账户 · " + (run.source || "rx000");
    return "跟日间信号";
  }

  function runSummary(run) {
    if (run.draft) {
      return {
        summary: run.source ? "正在加上 " + run.source : "还没选账户",
        when: run.source ? "只跟这之后的新成交" : "在下面参数里选一个账户",
      };
    }
    if (run.strategy === "mirror") {
      const source = run.source || "rx000";
      const multOn = run.multiple_on == null ? source === "rx000" : !!run.multiple_on;
      const tickOn = run.ticks_on == null ? source === "rx000" : !!run.ticks_on;
      const multiple = parseInt(run.multiple_set || run.multiple || 1, 10);
      let ticks = run.ticks_set != null ? run.ticks_set : run.ticks;
      ticks = ticks == null ? 3 : parseInt(ticks, 10);
      const summary = tickOn
        ? "跟 " + source + "。价差单等 " + ticks + " 跳有利再一起下"
        : "跟 " + source + "。跳数关，不按跳数让价";
      let when = multOn
        ? "倍数开 " + multiple + "：" + source + " 下 1 手，本账户下 " + multiple + " 手"
        : "倍数关：" + source + " 下 1 手，本账户下 1 手";
      const delayOn = run.delay_on == null ? true : !!run.delay_on;
      let delay = run.delay_set != null ? run.delay_set : run.delay;
      delay = delay == null ? 1 : parseInt(delay, 10);
      when += delayOn ? "。延迟 " + delay + " 秒" : "。延迟关";
      if (run.sp_on === false) when += "。不跟SP";
      else if (run.sp_delay_on) {
        let spDelay = run.sp_delay_set != null ? run.sp_delay_set : run.sp_delay;
        spDelay = spDelay == null ? 1 : parseInt(spDelay, 10);
        when += "。SP延迟 " + spDelay + " 秒";
      } else when += "。SP不延迟";
      return { summary: summary, when: when };
    }
    const signal = run.signal || {};
    if (signal.long && signal.short) {
      let when = signal.open_at + " 开      " + signal.close_at + " 平";
      const used = parseInt(signal.scale || 0, 10);
      if (used > 1) when = "这组按 " + used + " 倍      " + when;
      return {
        summary: "多 " + signal.long.name + " " + signal.long.display + " " + signal.long.lots
          + " 手     空 " + signal.short.name + " " + signal.short.display + " " + signal.short.lots + " 手",
        when: when,
      };
    }
    const scale = savedScale(run);
    return { summary: "还没有信号", when: "倍数 " + scale + "：信号 1 手，本账户下 " + scale + " 手" };
  }

  function renderRuns() {
    const box = $("runs");
    const rows = visibleRuns();
    box.innerHTML = "";
    if (!rows.length) {
      box.innerHTML = '<div class="muted">这一账户还没有策略。点“加入运行”后才会跑。</div>';
      return;
    }
    rows.forEach(function (run) {
      const card = document.createElement("div");
      const picked = (run.draft && state.selected === run.id)
        || (run.strategy === "mirror" && !run.draft && state.selected === "src:" + (run.source || ""))
        || (run.strategy !== "mirror" && state.selected === "follow");
      card.className = "run" + (picked ? " picked" : "");
      let status = STATUS_TEXT[run.status] || run.status || "";
      if (run.draft && run.source) status = "加上中";
      else if (run.draft) status = "未选账户";
      else if (run.strategy === "mirror" && run.status === "standby") status = "未运行";
      const info = runSummary(run);
      card.innerHTML = '<div class="head"><span></span><span class="status"></span></div>'
        + '<div class="summary"></div><div class="meta when"></div><div class="meta message"></div>';
      card.querySelector(".head span").textContent = runTitle(run);
      const statusEl = card.querySelector(".status");
      statusEl.textContent = status;
      statusEl.className = "status " + (run.status || "");
      card.querySelector(".summary").textContent = info.summary;
      card.querySelector(".when").textContent = info.when;
      card.querySelector(".message").textContent = run.message || "";
      card.onclick = function () {
        if (run.draft) state.selected = run.id;
        else if (run.strategy === "mirror") state.selected = "src:" + (run.source || "");
        else state.selected = "follow";
        render();
      };
      box.appendChild(card);
    });
  }

  function paintActions() {
    const run = selectedRun();
    const buttons = {};
    document.querySelectorAll("#run-actions [data-act]").forEach(function (button) {
      buttons[button.getAttribute("data-act")] = button;
    });
    const latched = emergencyState(state.account).off;
    buttons.create.disabled = state.account === "rx222" ? false : !!followRun();
    buttons.create.textContent = state.account === "rx222" && state.selected !== "follow" ? "加入跟单" : "加入运行";
    if (run && run.draft) {
      buttons.start.disabled = true;
      buttons.pause.disabled = true;
      buttons.resume.disabled = true;
      buttons.remove.disabled = false;
    } else if (run && run.strategy === "mirror") {
      const alive = !!run.working;
      const source = run.source || "rx000";
      const held = !!run.paused;
      if (source === "rx000") {
        buttons.start.disabled = !(alive && run.status !== "running");
        buttons.pause.disabled = !(alive && run.status === "running");
        buttons.resume.disabled = !(alive && run.status === "paused");
      } else {
        buttons.start.disabled = true;
        buttons.pause.disabled = !(alive && !held);
        buttons.resume.disabled = !(alive && held);
      }
      buttons.remove.disabled = true;
    } else {
      const status = run ? run.status : "";
      buttons.start.disabled = !(run && status !== "running") || latched;
      buttons.pause.disabled = status !== "running";
      buttons.resume.disabled = status !== "paused" || latched;
      buttons.remove.disabled = !run;
    }
    const armed = !!(run && run.signal && run.open_state !== "sent" && run.open_state !== "already");
    $("withdraw-btn").disabled = !armed;
    $("send-btn").disabled = latched;
    const emergency = $("emergency");
    if (latched) {
      emergency.textContent = "恢复 " + state.account;
      emergency.className = "primary";
    } else {
      emergency.textContent = "全停 " + state.account;
      emergency.className = "danger";
    }
  }

  function paintScale() {
    const saved = savedScale();
    if (!state.scaleDirty) $("signal-scale").value = String(saved);
    const typed = parseInt($("signal-scale").value, 10);
    if (state.scaleDirty && typed !== saved) {
      $("scale-hint").textContent = "框里的倍数还没应用，当前仍按 " + saved;
    } else {
      $("scale-hint").textContent = "信号 1 手，本账户下 " + saved + " 手";
    }
  }

  function paintMirror() {
    const source = currentSource();
    const run = source ? runBySource(source) : null;
    $("mirror-title").textContent = source ? "参数 · 跟账户 · " + source : "参数 · 跟账户";
    if (!source) {
      $("mirror-rules").textContent = "这一张还没选账户。选出要跟的账户后，rx222 才开始跟它的新成交。";
    } else if (source === "rx000") {
      $("mirror-rules").textContent = "在服务器上跟 rx000，不在这台手机上下单。启动时已经在簿上的单不跟。倍数开着才按倍数放大。跳数开着，单腿开仓才被动让这些跳。";
    } else {
      $("mirror-rules").textContent = "在服务器上跟 " + source + "，不在这台手机上下单。这一路按市价、1 手对 1 手复制新单。启动前已经在簿上的单不跟。";
    }
    $("source-input").value = source;
    const list = $("source-list");
    list.innerHTML = "";
    const names = SUGGESTED.concat(followSources());
    names.filter(function (name, index) { return names.indexOf(name) === index; }).forEach(function (name) {
      const option = document.createElement("option");
      option.value = name;
      list.appendChild(option);
    });
    if (run) {
      paintSwitch($("multiple-on"), run.multiple_on == null ? source === "rx000" : !!run.multiple_on);
      paintSwitch($("ticks-on"), run.ticks_on == null ? source === "rx000" : !!run.ticks_on);
      paintSwitch($("delay-on"), run.delay_on == null ? true : !!run.delay_on);
      paintSwitch($("sp-on"), run.sp_on == null ? true : !!run.sp_on);
      paintSwitch($("sp-delay-on"), !!run.sp_delay_on);
      if (!state.multipleDirty) $("multiple").value = String(parseInt(run.multiple_set || run.multiple || 1, 10));
      if (!state.ticksDirty) {
        const ticks = run.ticks_set != null ? run.ticks_set : run.ticks;
        $("ticks").value = String(ticks == null ? 3 : parseInt(ticks, 10));
      }
      if (!state.delayDirty) {
        const delay = run.delay_set != null ? run.delay_set : run.delay;
        $("delay").value = String(delay == null ? 1 : parseInt(delay, 10));
      }
      if (!state.spDelayDirty) {
        const spDelay = run.sp_delay_set != null ? run.sp_delay_set : run.sp_delay;
        $("sp-delay").value = String(spDelay == null ? 1 : parseInt(spDelay, 10));
      }
    }
    const multiple = parseInt($("multiple").value, 10) || 1;
    const ticks = parseInt($("ticks").value, 10);
    $("multiple-hint").textContent = switchOn($("multiple-on"))
      ? (source || "该账户") + " 下 1 手，本账户下 " + multiple + " 手"
      : "倍数关着：1 手对 1 手";
    $("ticks-hint").textContent = switchOn($("ticks-on"))
      ? "单腿被动 " + ticks + " 跳；价差有利 " + ticks + " 跳才一起下"
      : "跳数关着：不按跳数让价";
    $("delay-hint").textContent = switchOn($("delay-on"))
      ? "成交看到后等 " + ($("delay").value || "1") + " 秒再下"
      : "延迟关着：看到成交马上跟";
    $("sp-hint").textContent = switchOn($("sp-on")) ? "套利单一并跟" : "不跟套利单";
    $("sp-delay-hint").textContent = !switchOn($("sp-on"))
      ? "不跟套利单，延迟用不上"
      : (switchOn($("sp-delay-on"))
        ? "套利单成交看到后等 " + ($("sp-delay").value || "1") + " 秒再下"
        : "SP延迟关着：套利单看到成交马上跟");
  }

  function renderPreview() {
    const box = $("preview");
    box.innerHTML = "";
    const parsed = state.parsed;
    if (!parsed) return;
    function line(text, color) {
      const div = document.createElement("div");
      div.textContent = text;
      if (color) div.style.color = color;
      box.appendChild(div);
    }
    if (!parsed.ok) {
      if (parsed.error) line(parsed.error, "var(--up)");
      return;
    }
    const chosen = parsed.chosen;
    const scale = savedScale();
    const longFollow = chosen.long.lots * scale;
    const shortFollow = chosen.short.lots * scale;
    const openAt = SignalRules.parseWhen(chosen.open_at);
    const closeAt = SignalRules.parseWhen(chosen.close_at);
    line("交易日期  " + chosen.trade_date);
    if (scale === 1) {
      line("多头  " + chosen.long.name + " " + chosen.long.display + "  " + chosen.long.lots + " 手  买开", "var(--up)");
      line("空头  " + chosen.short.name + " " + chosen.short.display + "  " + chosen.short.lots + " 手  卖开", "var(--dn)");
    } else {
      line("多头  " + chosen.long.name + " " + chosen.long.display + "  信号 " + chosen.long.lots + " 手，本账户 " + longFollow + " 手  买开", "var(--up)");
      line("空头  " + chosen.short.name + " " + chosen.short.display + "  信号 " + chosen.short.lots + " 手，本账户 " + shortFollow + " 手  卖开", "var(--dn)");
      if (longFollow > SignalRules.MAX_LOTS || shortFollow > SignalRules.MAX_LOTS) {
        line("放大后超过 " + SignalRules.MAX_LOTS + " 手，这一组发不出去。", "var(--up)");
      }
    }
    line("开仓  " + SignalRules.weekdayName(openAt) + " " + chosen.open_at + "      平仓  " + SignalRules.weekdayName(closeAt) + " " + chosen.close_at + "  平今");
    if (chosen.mode === "full") {
      line("21:00 到 21:01 对着盘口开仓，3 秒不成交就再追。到 21:01 没建满就撤单平仓。交易日 14:55 平今。", "var(--teal)");
    } else {
      line("夜盘已过，不会补开仓。仓还在的话，只在平仓时间平今。", "var(--gold)");
    }
    (parsed.others || []).forEach(function (other) {
      line(other.trade_date + "  " + other.reason, "var(--muted)");
    });
  }

  function renderLog() {
    const run = selectedRun();
    const lines = (run && run.log) || [];
    $("log").textContent = lines.join("\n");
  }

  function render() {
    setLink();
    const mirrorMode = state.account === "rx222" && state.selected !== "follow";
    $("follow-panel").classList.toggle("hidden", mirrorMode);
    $("mirror-panel").classList.toggle("hidden", !mirrorMode);
    renderStrategies();
    renderRuns();
    paintActions();
    paintScale();
    if (mirrorMode) paintMirror();
    renderPreview();
    renderLog();
  }

  async function ensureServer() {
    if (!state.token) return false;
    for (let i = 0; i < 2; i++) {
      if (isTradingServer(await apiGet("/api/health"))) return true;
    }
    return false;
  }

  async function refresh() {
    if (!state.token || $("app").classList.contains("hidden")) return;
    const health = await apiGet("/api/health");
    const online = isTradingServer(health);
    let runs = [];
    if (online) {
      const payload = await apiGet("/api/runs?account=" + encodeURIComponent(state.account));
      runs = payload.runs || [];
      if (payload.runs && emergencyState(state.account).off) {
        await repause(state.account, runs);
        const again = await apiGet("/api/runs?account=" + encodeURIComponent(state.account));
        runs = again.runs || runs;
      }
      await holdOthers();
    }
    state.online = online;
    state.runs = runs;
    state.drafts = state.drafts.filter(function (draft) {
      return !draft.source || !runBySource(draft.source);
    });
    Object.keys(state.pendingSources).forEach(function (name) {
      if (runBySource(name)) delete state.pendingSources[name];
    });
    if (state.account !== "rx222") state.selected = "follow";
    else if (!(state.selected === "follow" || String(state.selected).indexOf("draft:") === 0 || String(state.selected).indexOf("src:") === 0)) {
      state.selected = "src:rx000";
    }
    render();
  }

  async function repause(account, runs) {
    if (!emergencyState(account).off) return;
    for (let i = 0; i < runs.length; i++) {
      if (runIsOn(runs[i])) await apiPost("/api/runs/" + runs[i].id + "/pause", {});
    }
  }

  async function holdOthers() {
    for (let i = 0; i < EMERGENCY_ACCOUNTS.length; i++) {
      const account = EMERGENCY_ACCOUNTS[i];
      if (account === state.account || !emergencyState(account).off) continue;
      const payload = await apiGet("/api/runs?account=" + account);
      if (payload.runs) await repause(account, payload.runs);
    }
  }

  function startPoll() {
    stopPoll();
    refresh();
    state.pollTimer = setInterval(refresh, 1500);
  }

  function stopPoll() {
    if (state.pollTimer) clearInterval(state.pollTimer);
    state.pollTimer = 0;
  }

  async function withServer(work) {
    if (state.busy) return;
    state.busy = true;
    try {
      if (!(await ensureServer())) {
        showNotice(state.token ? "交易服务器没连上" : "请重新登录后再连交易服务器");
        return;
      }
      await work();
      await refresh();
    } catch (exc) {
      showNotice(exc.message || String(exc));
    } finally {
      state.busy = false;
    }
  }

  async function stopAccount(account) {
    const payload = await apiGet("/api/runs?account=" + account);
    if (!payload.runs) return account + " 没读到策略列表，没有停止。";
    const runs = payload.runs || [];
    const copies = runs.filter(function (run) {
      return run.id === "rx222-mirror" || (run.strategy === "mirror" && (run.source || "rx000") === "rx000");
    });
    const others = runs.filter(function (run) { return copies.indexOf(run) < 0; });
    for (let i = 0; i < copies.length; i++) {
      if (runIsOn(copies[i])) await apiPost("/api/runs/" + copies[i].id + "/pause", {});
    }
    const restore = others.filter(runIsOn).map(function (run) { return String(run.id); });
    writeEmergency(account, true, restore);
    const failed = [];
    for (let i = 0; i < restore.length; i++) {
      const result = await apiPost("/api/runs/" + restore[i] + "/pause", {});
      if (!result.ok) failed.push(restore[i]);
    }
    let text = restore.length
      ? account + " 已全部停止。已经报出的单不会撤。"
      : account + " 当前没有在跑的策略，已锁住。再点一次才允许启动。";
    if (failed.length) text += "没停下：" + failed.join("、") + "。";
    return text;
  }

  async function restoreAccount(account) {
    const saved = emergencyState(account);
    writeEmergency(account, false, []);
    const restored = [];
    const failed = [];
    for (let i = 0; i < saved.restore.length; i++) {
      const runIdValue = saved.restore[i];
      if (runIdValue === "rx222-mirror") continue;
      const result = await apiPost("/api/runs/" + runIdValue + "/resume", {});
      if (result.ok) restored.push(runIdValue);
      else failed.push(runIdValue);
    }
    let text = restored.length ? account + " 已恢复。" : account + " 已解除紧急停止。";
    if (failed.length) text += "没恢复：" + failed.join("、") + "。";
    return text;
  }

  function bind() {
    $("login-name").value = storeLoad("identifier");
    $("login-btn").onclick = async function () {
      const identifier = $("login-name").value.trim();
      const password = $("login-pass").value;
      if (!identifier || !password) {
        $("login-error").textContent = "请输入账户名和密码";
        return;
      }
      $("login-btn").disabled = true;
      $("login-btn").textContent = "正在验证…";
      $("login-error").textContent = "";
      storeSave("identifier", identifier);
      const result = await login(identifier, password);
      if (!result.ok) {
        $("login-error").textContent = result.error;
        $("login-btn").disabled = false;
        $("login-btn").textContent = "登录";
        $("login-pass").value = "";
        return;
      }
      state.token = result.token;
      state.user = result.name;
      storeSave("token", result.token);
      storeSave("user", result.name);
      showApp();
    };
    $("login-pass").addEventListener("keydown", function (event) {
      if (event.key === "Enter") $("login-btn").click();
    });
    $("logout").onclick = function () {
      state.token = "";
      storeSave("token", "");
      showLogin("");
    };
    $("emergency").onclick = function () {
      const account = state.account;
      const turningOff = !emergencyState(account).off;
      confirmDialog(turningOff ? "全停 " + account : "恢复 " + account,
        turningOff
          ? account + " 会暂停当前策略。已经报出的单不会撤。确认全停？"
          : "解除 " + account + " 的紧急停止，并恢复刚才停下的策略？")
        .then(function (ok) {
          if (!ok) return;
          withServer(async function () {
            const text = turningOff ? await stopAccount(account) : await restoreAccount(account);
            showNotice(text);
          });
        });
    };
    document.querySelectorAll("#run-actions [data-act]").forEach(function (button) {
      button.onclick = function () { onAction(button.getAttribute("data-act")); };
    });
    $("signal-scale").oninput = function () { state.scaleDirty = true; paintScale(); };
    $("apply-scale").onclick = function () {
      const number = parseInt($("signal-scale").value, 10);
      if (!(number >= 1 && number <= 10)) {
        showNotice("倍数要是 1 到 10 的整数");
        return;
      }
      if (!followRun()) {
        showNotice("先把策略加入运行区");
        return;
      }
      withServer(async function () {
        const run = followRun();
        const payload = await apiPost("/api/runs/" + run.id + "/scale", { scale: number });
        if (!payload.ok) showNotice(payload.error || "倍数没有改成");
        else {
          state.scaleDirty = false;
          showNotice("倍数已改为 " + number + "。已经收下的这组不改手数。");
        }
      });
    };
    $("parse-btn").onclick = function () {
      const text = $("signal-box").value.trim();
      state.parsed = SignalRules.interpret(SignalRules.normalize(text));
      state.parsedText = text;
      renderPreview();
    };
    $("signal-box").oninput = function () {
      state.parsed = null;
      state.parsedText = "";
    };
    $("send-btn").onclick = sendSignal;
    $("withdraw-btn").onclick = withdrawSignal;
    $("bind-source").onclick = bindSource;
    $("multiple").oninput = function () { state.multipleDirty = true; paintMirror(); };
    $("ticks").oninput = function () { state.ticksDirty = true; paintMirror(); };
    $("delay").oninput = function () { state.delayDirty = true; paintMirror(); };
    $("sp-delay").oninput = function () { state.spDelayDirty = true; paintMirror(); };
    $("apply-multiple").onclick = function () { applyMirrorNumber("multiple", 1, 10, "倍数要是 1 到 10 的整数"); };
    $("apply-ticks").onclick = function () { applyMirrorNumber("ticks", 0, 10, "跳数要是 0 到 10 的整数"); };
    $("apply-delay").onclick = function () { applyMirrorNumber("delay", 0, 30, "延迟要是 0 到 30 的整数秒"); };
    $("apply-sp-delay").onclick = function () { applyMirrorDelaySp(); };
    $("multiple-on").onclick = function () { toggleSwitch("multiple", $("multiple-on")); };
    $("ticks-on").onclick = function () { toggleSwitch("ticks", $("ticks-on")); };
    $("delay-on").onclick = function () { toggleSwitch("delay", $("delay-on")); };
    $("sp-on").onclick = function () { toggleSwitch("sp", $("sp-on")); };
    $("sp-delay-on").onclick = function () { toggleSwitch("sp_delay", $("sp-delay-on")); };
  }

  function onAction(action) {
    if (action === "create") {
      if (state.account === "rx222" && state.selected !== "follow") {
        const id = "draft:" + Date.now();
        state.drafts.push({ id: id, source: "" });
        state.selected = id;
        showNotice("已放进运行区。再点一次再多一张。");
        render();
        return;
      }
      if (state.account === "rx222" && !followRun()) {
        withServer(async function () {
          const payload = await apiPost("/api/runs", { account: state.account, strategy: "follow" });
          showNotice(payload.ok ? (payload.already ? "这个账户已经挂着跟单策略" : "已放进运行区") : (payload.error || "没放进去"));
        });
        return;
      }
      if (followRun()) {
        showNotice("这个账户已经挂着跟单策略");
        return;
      }
      withServer(async function () {
        const payload = await apiPost("/api/runs", { account: state.account, strategy: "follow" });
        showNotice(payload.ok ? (payload.already ? "这个账户已经挂着跟单策略" : "已放进运行区") : (payload.error || "没放进去"));
      });
      return;
    }
    if (action === "remove") {
      if (String(state.selected).indexOf("draft:") === 0) {
        state.drafts = state.drafts.filter(function (row) { return row.id !== state.selected; });
        state.selected = "follow";
        render();
        return;
      }
      const run = selectedRun();
      if (!run) return;
      const held = (run.open_state === "sent" || run.open_state === "already") && run.close_state === "pending";
      confirmDialog("移除", held ? "已有开仓时，移除后不会自动平仓。确认从本账户移除？" : "从本账户移除这个策略？")
        .then(function (ok) {
          if (!ok) return;
          withServer(async function () {
            const payload = await apiPost("/api/runs/" + run.id + "/remove", {});
            showNotice(payload.ok ? (payload.message || "已移除") : (payload.error || "没有完成"));
          });
        });
      return;
    }
    const run = selectedRun();
    if (!run || run.draft) {
      showNotice("运行区里还没有策略");
      return;
    }
    if ((action === "start" || action === "resume") && emergencyState(state.account).off) {
      showNotice(state.account + " 紧急停止中，先点恢复 " + state.account);
      return;
    }
    withServer(async function () {
      const payload = await apiPost("/api/runs/" + run.id + "/" + action, {});
      showNotice(payload.ok ? (payload.message || "") : (payload.error || "没有完成"));
    });
  }

  async function sendSignal() {
    const text = $("signal-box").value.trim();
    if (!text || text !== state.parsedText || !state.parsed || !state.parsed.ok) {
      showNotice("先解析，确认下面这组单再发送");
      return;
    }
    const run = followRun();
    if (!run) {
      showNotice("先把策略加入运行区");
      return;
    }
    if (emergencyState(state.account).off) {
      showNotice(state.account + " 紧急停止中，先点恢复 " + state.account);
      return;
    }
    const chosen = state.parsed.chosen;
    const scale = savedScale(run);
    const longFollow = chosen.long.lots * scale;
    const shortFollow = chosen.short.lots * scale;
    if (longFollow > SignalRules.MAX_LOTS || shortFollow > SignalRules.MAX_LOTS) {
      showNotice("放大后超过 " + SignalRules.MAX_LOTS + " 手");
      return;
    }
    const plan = chosen.mode === "full"
      ? "会在 " + chosen.open_at + " 开仓，" + chosen.close_at + " 平今。"
      : "不会补开仓。若仓还在，会在 " + chosen.close_at + " 平今。";
    const extra = (state.parsed.others && state.parsed.others.length) ? "\n其余信号这次不提交。" : "";
    const size = scale === 1
      ? "多头 " + chosen.long.name + " " + chosen.long.display + " " + chosen.long.lots + " 手\n空头 "
        + chosen.short.name + " " + chosen.short.display + " " + chosen.short.lots + " 手"
      : "倍数 " + scale + "\n多头 " + chosen.long.name + " " + chosen.long.display + " 信号 " + chosen.long.lots
        + " 手，本账户 " + longFollow + " 手\n空头 " + chosen.short.name + " " + chosen.short.display + " 信号 "
        + chosen.short.lots + " 手，本账户 " + shortFollow + " 手";
    const ok = await confirmDialog("发送执行",
      "账户 " + state.account + "\n" + size + "\n\n" + plan + extra
      + "\n\n确认交给交易服务器？这组单不在这台手机上下。");
    if (!ok) return;
    withServer(async function () {
      const payload = await apiPost("/api/runs/" + run.id + "/signal", { text: SignalRules.normalize(text) });
      if (payload.ok) {
        showNotice("信号已交给交易服务器");
        state.parsed = null;
      } else {
        showNotice(payload.error || "没有送出");
      }
    });
  }

  async function withdrawSignal() {
    const run = followRun();
    if (!run || !run.signal) {
      showNotice("没有待执行的下单指令");
      return;
    }
    const signal = run.signal;
    const ok = await confirmDialog("撤回下单指令",
      "账户 " + state.account + "\n多 " + signal.long.display + " " + signal.long.lots
      + " 手，空 " + signal.short.display + " " + signal.short.lots + " 手\n开仓 " + signal.open_at
      + "\n平仓 " + signal.close_at + "\n\n撤回后这组指令不会再报单。确认撤回？");
    if (!ok) return;
    withServer(async function () {
      const payload = await apiPost("/api/runs/" + run.id + "/withdraw", {});
      showNotice(payload.ok ? "下单指令已撤回，不会报单" : (payload.error || "没有撤回"));
    });
  }

  async function bindSource() {
    if (state.account !== "rx222") return;
    const name = accountName($("source-input").value);
    if (!name) {
      showNotice("从下拉里选一个账户，或输入账户名");
      return;
    }
    if (name === "rx222" || name === "rc20") {
      showNotice("rx222 不跟 " + name);
      return;
    }
    const known = !!runBySource(name) || !!state.pendingSources[name];
    if (known) {
      state.selected = "src:" + name;
      render();
      return;
    }
    const ok = await confirmDialog("跟单账户",
      "rx222 会跟 " + name + "。\n只跟这之后的新成交，已经在簿上的单不跟。\n市价，1 手对 1 手。\n\n确认交给交易服务器？");
    if (!ok) return;
    withServer(async function () {
      state.pendingSources[name] = true;
      const payload = await apiPost("/api/runs", { account: "rx222", strategy: "mirror", source: name });
      if (payload.ok) {
        state.drafts.forEach(function (draft) {
          if (draft.id === state.selected) draft.source = name;
        });
        state.selected = "src:" + name;
        showNotice("已开始跟 " + name + "。选用前已经在簿上的单不跟。");
      } else {
        delete state.pendingSources[name];
        showNotice(payload.error || "这个账户没有加上");
      }
    });
  }

  function applyMirrorNumber(field, min, max, error) {
    const source = currentSource();
    if (!source) {
      showNotice("先选要跟的账户");
      return;
    }
    const number = parseInt($(field === "multiple" ? "multiple" : field).value, 10);
    if (!(number >= min && number <= max)) {
      showNotice(error);
      return;
    }
    withServer(async function () {
      const payload = await apiPost("/api/runs/" + runId(source) + "/" + field, field === "multiple" ? { multiple: number } : field === "ticks" ? { ticks: number } : { delay: number });
      if (!payload.ok) showNotice(payload.error || "没有改成");
      else {
        if (field === "multiple") state.multipleDirty = false;
        if (field === "ticks") state.ticksDirty = false;
        if (field === "delay") state.delayDirty = false;
        showNotice((payload.run && payload.run.message) || "已写在服务器上");
      }
    });
  }

  function applyMirrorDelaySp() {
    const source = currentSource();
    if (!source) {
      showNotice("先选要跟的账户");
      return;
    }
    const number = parseInt($("sp-delay").value, 10);
    if (!(number >= 0 && number <= 30)) {
      showNotice("延迟要是 0 到 30 的整数秒");
      return;
    }
    withServer(async function () {
      const payload = await apiPost("/api/runs/" + runId(source) + "/delay", { delay: number, kind: "sp" });
      if (!payload.ok) showNotice(payload.error || "SP延迟没有改成");
      else {
        state.spDelayDirty = false;
        showNotice((payload.run && payload.run.message) || "已写在服务器上");
      }
    });
  }

  function toggleSwitch(field, button) {
    const source = currentSource();
    if (!source) {
      showNotice("先选要跟的账户");
      return;
    }
    const turningOn = !switchOn(button);
    paintSwitch(button, turningOn);
    withServer(async function () {
      const payload = await apiPost("/api/runs/" + runId(source) + "/switch", { field: field, on: turningOn });
      if (!payload.ok) showNotice(payload.error || "开关没有改成");
      else showNotice((payload.run && payload.run.message) || "已写在服务器上");
    });
  }

  function boot() {
    bind();
    const token = storeLoad("token");
    const user = storeLoad("user");
    if (token) {
      state.token = token;
      state.user = user;
      showApp();
    } else {
      showLogin("");
    }
  }

  boot();
})();
