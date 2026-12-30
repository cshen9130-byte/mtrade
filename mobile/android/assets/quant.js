/* Quant trading controls. Orders stay on the trading server. */
(function (root) {
  const C = root.MomCore;
  const ACCOUNTS = ["rx000", "rx222", "rc20"];
  const EMERGENCY_ACCOUNTS = ["rx000", "rx222", "rc20"];
  const SUGGESTED = ["rx313", "rx388", "rx391"];
  const NOT_FOLLOWED = { rx000: true, rx222: true, rc20: true };
  const COPY_ACCOUNTS = { rx222: true, rc20: true };
  const STATUS_TEXT = { standby: "待命", running: "运行中", paused: "已暂停", done: "已结束", error: "异常" };
  const ACCOUNT_RE = /^[a-z][a-z0-9]{1,15}$/;
  const RATIO_CHOICES = ["1/3", "1/2", "1", "2", "3", "4", "5", "6", "7", "8", "9", "10"];

  function parseRatio(value) {
    const text = String(value || "").trim();
    return RATIO_CHOICES.indexOf(text) >= 0 ? text : "";
  }

  function ratioOf(run) {
    return parseRatio(run && (run.ratio || run.multiple_set || run.multiple)) || "1";
  }

  function ratioHint(source, ratio) {
    if (ratio === "1/2" || ratio === "1/3") {
      return (source || "该账户") + " 按 " + ratio + " 跟。开仓向下取整，平仓按少开多平向上取整，且不超过已开手数。例如跟踪账户开 3 手，本账户开 1 手。";
    }
    return (source || "该账户") + " 下 1 手，本账户下 " + ratio + " 手";
  }

  const state = {
    active: false,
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
    sourceMenuOpen: false,
    sourceText: "",
    sourceFor: "",
    sourceFiltering: false,
  };

  const $ = C.$;

  function accountName(value) {
    const name = String(value || "").trim().toLowerCase();
    return ACCOUNT_RE.test(name) ? name : "";
  }

  function emergencyAll() {
    try { return JSON.parse(C.storeLoad("emergency") || "{}") || {}; }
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
    C.storeSave("emergency", JSON.stringify(data));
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

  function copiesAccount() {
    return !!COPY_ACCOUNTS[state.account];
  }

  function runId(source) {
    if (state.account === "rx222" && source === "rx000") return "rx222-mirror";
    return state.account + "-follow-" + source;
  }

  function followSources() {
    const found = [];
    if (!copiesAccount()) return found;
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

  function accountChoices() {
    const names = [];
    const rows = (root.MomBook && root.MomBook.state && root.MomBook.state.accounts) || [];
    rows.forEach(function (row) {
      const name = accountName(row && row.account);
      if (name && !NOT_FOLLOWED[name] && names.indexOf(name) < 0) names.push(name);
    });
    followSources().concat(SUGGESTED).forEach(function (raw) {
      const name = accountName(raw);
      if (name && !NOT_FOLLOWED[name] && names.indexOf(name) < 0) names.push(name);
    });
    names.sort();
    return names;
  }

  function filterAccounts(names, typed) {
    const text = String(typed || "").trim().toLowerCase();
    if (!text) return names.slice();
    return names.filter(function (name) { return name.indexOf(text) >= 0; });
  }

  function sourceEditing() {
    const input = $("source-input");
    return !!(input && (document.activeElement === input || state.sourceMenuOpen));
  }

  function rememberSourceCard() {
    if (state.sourceFor === state.selected) return;
    state.sourceFor = state.selected;
    state.sourceText = currentSource();
    state.sourceFiltering = false;
  }

  function chooseSource(name) {
    state.sourceFor = state.selected;
    state.sourceText = name;
    state.sourceFiltering = false;
    const input = $("source-input");
    if (input) input.value = name;
    closeSourceMenu();
  }

  function closeSourceMenu() {
    state.sourceMenuOpen = false;
    state.sourceFiltering = false;
    const menu = $("source-menu");
    if (menu) menu.classList.add("hidden");
  }

  function paintSourceMenu() {
    const menu = $("source-menu");
    const input = $("source-input");
    if (!menu || !input) return;
    const typed = state.sourceFiltering ? String(input.value || "").trim().toLowerCase() : "";
    const names = filterAccounts(accountChoices(), typed);
    const signature = names.join("\n");
    if (menu.getAttribute("data-names") === signature && menu.childElementCount) return;
    menu.setAttribute("data-names", signature);
    menu.innerHTML = "";
    if (!names.length) {
      const empty = document.createElement("div");
      empty.className = "source-empty";
      empty.textContent = accountChoices().length ? "没有匹配的账户" : "还没有账户名单";
      menu.appendChild(empty);
      return;
    }
    names.forEach(function (name) {
      const button = document.createElement("button");
      button.type = "button";
      button.setAttribute("data-name", name);
      button.textContent = name;
      menu.appendChild(button);
    });
  }

  function openSourceMenu() {
    state.sourceMenuOpen = true;
    const menu = $("source-menu");
    if (!menu) return;
    menu.classList.remove("hidden");
    paintSourceMenu();
  }

  function pickSourceEvent(event) {
    const menu = $("source-menu");
    const target = event.target;
    const button = target && target.closest ? target.closest("button") : null;
    if (!button || !menu || !menu.contains(button)) return;
    event.preventDefault();
    event.stopPropagation();
    chooseSource(button.getAttribute("data-name") || button.textContent);
  }

  function currentSource() {
    if (copiesAccount() && String(state.selected).indexOf("src:") === 0) {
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
      if (!copiesAccount() && run.strategy === "mirror") return false;
      return true;
    });
    if (copiesAccount()) {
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

  function renderTabs() {
    const nav = $("account-tabs");
    nav.innerHTML = "";
    ACCOUNTS.forEach(function (account) {
      const button = document.createElement("button");
      button.textContent = account;
      if (account === state.account) button.className = "active";
      button.onclick = function () {
        state.account = account;
        state.selected = "follow";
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
    if (copiesAccount()) {
      if (state.account === "rx222") items.push({ id: "src:rx000", name: "跟 rx000" });
      followSources().forEach(function (source) {
        if (source !== "rx000") items.push({ id: "src:" + source, name: "跟 " + source });
      });
      items.push({ id: "account", name: "跟账户" });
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
    const link = $("quant-link");
    if (!link) return;
    if (state.online) link.textContent = "交易服务器已连接";
    else if (!C.state.token) link.textContent = "请重新登录";
    else link.textContent = "交易服务器未连接";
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
      const multiple = ratioOf(run);
      let ticks = run.ticks_set != null ? run.ticks_set : run.ticks;
      ticks = ticks == null ? 3 : parseInt(ticks, 10);
      const summary = tickOn
        ? "跟 " + source + "。价差单等 " + ticks + " 跳有利再一起下"
        : "跟 " + source + "。跳数关，不按跳数让价";
      let when = multOn
        ? "倍数开 " + multiple + "：" + ratioHint(source, multiple)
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
    buttons.create.disabled = copiesAccount() ? false : !!followRun();
    buttons.create.textContent = copiesAccount() && state.selected !== "follow" ? "加入跟单" : "加入运行";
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
      buttons.remove.disabled = source === "rx000" || !run;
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
      $("mirror-rules").textContent = "这一张还没选账户。选出要跟的账户后，" + state.account + " 才开始跟它的新成交。";
    } else if (source === "rx000") {
      $("mirror-rules").textContent = "在服务器上跟 rx000，不在这台手机上下单。启动时已经在簿上的单不跟。要补这些单，点补录，只补这一次。倍数可选 1/3、1/2，或 1 到 10。分数倍开仓向下取整，平仓按少开多平。跳数开着，单腿开仓才被动让这些跳。";
    } else {
      $("mirror-rules").textContent = "在服务器上跟 " + source + "，不在这台手机上下单。这一路按市价复制新单。启动前已经在簿上的单不跟。要补这些单，点补录，只补这一次。倍数可选 1/3、1/2，或 1 到 10。分数倍按少开多平。";
    }
    rememberSourceCard();
    if (!sourceEditing()) $("source-input").value = state.sourceText;
    if (state.sourceMenuOpen) paintSourceMenu();
    if (run) {
      paintSwitch($("multiple-on"), run.multiple_on == null ? source === "rx000" : !!run.multiple_on);
      paintSwitch($("ticks-on"), run.ticks_on == null ? source === "rx000" : !!run.ticks_on);
      paintSwitch($("delay-on"), run.delay_on == null ? true : !!run.delay_on);
      paintSwitch($("sp-on"), run.sp_on == null ? true : !!run.sp_on);
      paintSwitch($("sp-delay-on"), !!run.sp_delay_on);
      if (!state.multipleDirty) $("multiple").value = ratioOf(run);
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
    const multiple = parseRatio($("multiple").value) || "1";
    const ticks = parseInt($("ticks").value, 10);
    $("multiple-hint").textContent = switchOn($("multiple-on"))
      ? ratioHint(source, multiple)
      : "倍数关着：1 手对 1 手";
    const seq = run ? parseInt(run.backfill_seq || 0, 10) : 0;
    $("backfill-hint").textContent = seq
      ? "已记下 " + seq + " 次补录。再点一次会先确认，确认后只再补一次。"
      : "点一次会先弹出确认。确认后才补这一次，会直接开仓。";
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
    const mirrorMode = copiesAccount() && state.selected !== "follow";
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
    if (!C.state.token) return false;
    for (let i = 0; i < 2; i++) {
      if (C.isTradingServer(await C.apiGet("/api/health"))) return true;
    }
    return false;
  }

  async function refresh() {
    if (!C.state.token || !state.active) return;
    const health = await C.apiGet("/api/health");
    const online = C.isTradingServer(health);
    let runs = [];
    if (online) {
      const payload = await C.apiGet("/api/runs?account=" + encodeURIComponent(state.account));
      runs = payload.runs || [];
      if (payload.runs && emergencyState(state.account).off) {
        await repause(state.account, runs);
        const again = await C.apiGet("/api/runs?account=" + encodeURIComponent(state.account));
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
    if (!copiesAccount()) state.selected = "follow";
    else if (!(state.selected === "follow" || String(state.selected).indexOf("draft:") === 0 || String(state.selected).indexOf("src:") === 0)) {
      state.selected = "follow";
    } else if (String(state.selected).indexOf("src:") === 0 && state.selected !== "src:rx000" && !runBySource(state.selected.slice(4))) {
      const left = followSources();
      state.selected = left.length ? "src:" + left[0] : "follow";
    }
    render();
  }

  async function repause(account, runs) {
    if (!emergencyState(account).off) return;
    for (let i = 0; i < runs.length; i++) {
      if (runIsOn(runs[i])) await C.apiPost("/api/runs/" + runs[i].id + "/pause", {});
    }
  }

  async function holdOthers() {
    for (let i = 0; i < EMERGENCY_ACCOUNTS.length; i++) {
      const account = EMERGENCY_ACCOUNTS[i];
      if (account === state.account || !emergencyState(account).off) continue;
      const payload = await C.apiGet("/api/runs?account=" + account);
      if (payload.runs) await repause(account, payload.runs);
    }
  }

  function start() {
    state.active = true;
    stopPoll();
    renderTabs();
    refresh();
    state.pollTimer = setInterval(refresh, 1500);
  }

  function stopPoll() {
    if (state.pollTimer) clearInterval(state.pollTimer);
    state.pollTimer = 0;
  }

  function stop() {
    state.active = false;
    stopPoll();
  }

  async function withServer(work) {
    if (state.busy) return;
    state.busy = true;
    try {
      if (!(await ensureServer())) {
        C.showNotice(C.state.token ? "交易服务器没连上" : "请重新登录后再连交易服务器");
        return;
      }
      await work();
      await refresh();
    } catch (exc) {
      C.showNotice(exc.message || String(exc));
    } finally {
      state.busy = false;
    }
  }

  async function stopAccount(account) {
    const payload = await C.apiGet("/api/runs?account=" + account);
    if (!payload.runs) return account + " 没读到策略列表，没有停止。";
    const runs = payload.runs || [];
    const copies = runs.filter(function (run) {
      return run.id === "rx222-mirror" || (run.strategy === "mirror" && (run.source || "rx000") === "rx000");
    });
    const others = runs.filter(function (run) { return copies.indexOf(run) < 0; });
    for (let i = 0; i < copies.length; i++) {
      if (runIsOn(copies[i])) await C.apiPost("/api/runs/" + copies[i].id + "/pause", {});
    }
    const restore = others.filter(runIsOn).map(function (run) { return String(run.id); });
    writeEmergency(account, true, restore);
    const failed = [];
    for (let i = 0; i < restore.length; i++) {
      const result = await C.apiPost("/api/runs/" + restore[i] + "/pause", {});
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
      const result = await C.apiPost("/api/runs/" + runIdValue + "/resume", {});
      if (result.ok) restored.push(runIdValue);
      else failed.push(runIdValue);
    }
    let text = restored.length ? account + " 已恢复。" : account + " 已解除紧急停止。";
    if (failed.length) text += "没恢复：" + failed.join("、") + "。";
    return text;
  }

  function bind() {
    $("emergency").onclick = function () {
      const account = state.account;
      const turningOff = !emergencyState(account).off;
      C.confirmDialog(turningOff ? "全停 " + account : "恢复 " + account,
        turningOff
          ? account + " 会暂停当前策略。已经报出的单不会撤。确认全停？"
          : "解除 " + account + " 的紧急停止，并恢复刚才停下的策略？")
        .then(function (ok) {
          if (!ok) return;
          withServer(async function () {
            const text = turningOff ? await stopAccount(account) : await restoreAccount(account);
            C.showNotice(text);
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
        C.showNotice("倍数要是 1 到 10 的整数");
        return;
      }
      if (!followRun()) {
        C.showNotice("先把策略加入运行区");
        return;
      }
      withServer(async function () {
        const run = followRun();
        const payload = await C.apiPost("/api/runs/" + run.id + "/scale", { scale: number });
        if (!payload.ok) C.showNotice(payload.error || "倍数没有改成");
        else {
          state.scaleDirty = false;
          C.showNotice("倍数已改为 " + number + "。已经收下的这组不改手数。");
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
    $("source-input").onfocus = function () {
      state.sourceFiltering = false;
      const menu = $("source-menu");
      if (menu) menu.removeAttribute("data-names");
      openSourceMenu();
    };
    $("source-input").oninput = function () {
      state.sourceFor = state.selected;
      state.sourceText = this.value;
      state.sourceFiltering = true;
      const menu = $("source-menu");
      if (menu) menu.removeAttribute("data-names");
      openSourceMenu();
    };
    const sourceMenu = $("source-menu");
    sourceMenu.addEventListener("pointerdown", pickSourceEvent);
    sourceMenu.addEventListener("mousedown", pickSourceEvent);
    sourceMenu.addEventListener("touchstart", pickSourceEvent, { passive: false });
    $("source-input").onkeydown = function (event) {
      if (event.key === "Escape") {
        closeSourceMenu();
        $("source-input").blur();
      }
      if (event.key === "Enter") {
        event.preventDefault();
        closeSourceMenu();
        bindSource();
      }
    };
    document.addEventListener("click", function (event) {
      const pick = document.querySelector(".source-pick");
      if (!pick || pick.contains(event.target)) return;
      closeSourceMenu();
    });
    $("multiple").onchange = function () { state.multipleDirty = true; paintMirror(); };
    $("ticks").oninput = function () { state.ticksDirty = true; paintMirror(); };
    $("delay").oninput = function () { state.delayDirty = true; paintMirror(); };
    $("sp-delay").oninput = function () { state.spDelayDirty = true; paintMirror(); };
    $("apply-multiple").onclick = function () { applyMirrorRatio(); };
    $("backfill").onclick = function () { applyBackfill(); };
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
      if (copiesAccount() && state.selected !== "follow") {
        const id = "draft:" + Date.now();
        state.drafts.push({ id: id, source: "" });
        state.selected = id;
        C.showNotice("已放进运行区。再点一次再多一张。");
        render();
        return;
      }
      if (copiesAccount() && !followRun()) {
        withServer(async function () {
          const payload = await C.apiPost("/api/runs", { account: state.account, strategy: "follow" });
          C.showNotice(payload.ok ? (payload.already ? "这个账户已经挂着跟单策略" : "已放进运行区") : (payload.error || "没放进去"));
        });
        return;
      }
      if (followRun()) {
        C.showNotice("这个账户已经挂着跟单策略");
        return;
      }
      withServer(async function () {
        const payload = await C.apiPost("/api/runs", { account: state.account, strategy: "follow" });
        C.showNotice(payload.ok ? (payload.already ? "这个账户已经挂着跟单策略" : "已放进运行区") : (payload.error || "没放进去"));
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
      const source = run.strategy === "mirror" ? (run.source || currentSource()) : "";
      if (source === "rx000") {
        C.showNotice("rx000 跟单不能从这里移除");
        return;
      }
      const held = (run.open_state === "sent" || run.open_state === "already") && run.close_state === "pending";
      const question = source
        ? "移除后 " + state.account + " 不再跟 " + source + " 的新成交。已经跟上的仓不会自动平。确认移除？"
        : (held ? "已有开仓时，移除后不会自动平仓。确认从本账户移除？" : "从本账户移除这个策略？");
      C.confirmDialog("移除", question)
        .then(function (ok) {
          if (!ok) return;
          withServer(async function () {
            const payload = await C.apiPost("/api/runs/" + run.id + "/remove", {});
            if (payload.ok && source) state.selected = "follow";
            C.showNotice(payload.ok ? (payload.message || "已移除") : (payload.error || "没有完成"));
          });
        });
      return;
    }
    const run = selectedRun();
    if (!run || run.draft) {
      C.showNotice("运行区里还没有策略");
      return;
    }
    if ((action === "start" || action === "resume") && emergencyState(state.account).off) {
      C.showNotice(state.account + " 紧急停止中，先点恢复 " + state.account);
      return;
    }
    withServer(async function () {
      const payload = await C.apiPost("/api/runs/" + run.id + "/" + action, {});
      C.showNotice(payload.ok ? (payload.message || "") : (payload.error || "没有完成"));
    });
  }

  async function sendSignal() {
    const text = $("signal-box").value.trim();
    if (!text || text !== state.parsedText || !state.parsed || !state.parsed.ok) {
      C.showNotice("先解析，确认下面这组单再发送");
      return;
    }
    const run = followRun();
    if (!run) {
      C.showNotice("先把策略加入运行区");
      return;
    }
    if (emergencyState(state.account).off) {
      C.showNotice(state.account + " 紧急停止中，先点恢复 " + state.account);
      return;
    }
    const chosen = state.parsed.chosen;
    const scale = savedScale(run);
    const longFollow = chosen.long.lots * scale;
    const shortFollow = chosen.short.lots * scale;
    if (longFollow > SignalRules.MAX_LOTS || shortFollow > SignalRules.MAX_LOTS) {
      C.showNotice("放大后超过 " + SignalRules.MAX_LOTS + " 手");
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
    const ok = await C.confirmDialog("发送执行",
      "账户 " + state.account + "\n" + size + "\n\n" + plan + extra
      + "\n\n确认交给交易服务器？这组单不在这台手机上下。");
    if (!ok) return;
    withServer(async function () {
      const payload = await C.apiPost("/api/runs/" + run.id + "/signal", { text: SignalRules.normalize(text) });
      if (payload.ok) {
        C.showNotice("信号已交给交易服务器");
        state.parsed = null;
      } else {
        C.showNotice(payload.error || "没有送出");
      }
    });
  }

  async function withdrawSignal() {
    const run = followRun();
    if (!run || !run.signal) {
      C.showNotice("没有待执行的下单指令");
      return;
    }
    const signal = run.signal;
    const ok = await C.confirmDialog("撤回下单指令",
      "账户 " + state.account + "\n多 " + signal.long.display + " " + signal.long.lots
      + " 手，空 " + signal.short.display + " " + signal.short.lots + " 手\n开仓 " + signal.open_at
      + "\n平仓 " + signal.close_at + "\n\n撤回后这组指令不会再报单。确认撤回？");
    if (!ok) return;
    withServer(async function () {
      const payload = await C.apiPost("/api/runs/" + run.id + "/withdraw", {});
      C.showNotice(payload.ok ? "下单指令已撤回，不会报单" : (payload.error || "没有撤回"));
    });
  }

  async function bindSource() {
    if (!copiesAccount()) return;
    const name = accountName($("source-input").value);
    if (!name) {
      C.showNotice("从下拉里选一个账户，或输入账户名");
      return;
    }
    if (NOT_FOLLOWED[name] || name === state.account) {
      C.showNotice(state.account + " 不跟 " + name);
      return;
    }
    const known = !!runBySource(name) || !!state.pendingSources[name];
    if (known) {
      state.selected = "src:" + name;
      render();
      return;
    }
    const ok = await C.confirmDialog("跟单账户",
      state.account + " 会跟 " + name + "。\n只跟这之后的新成交，已经在簿上的单不跟。\n市价，1 手对 1 手。\n\n确认交给交易服务器？");
    if (!ok) return;
    withServer(async function () {
      state.pendingSources[name] = true;
      const payload = await C.apiPost("/api/runs", { account: state.account, strategy: "mirror", source: name });
      if (payload.ok) {
        state.drafts.forEach(function (draft) {
          if (draft.id === state.selected) draft.source = name;
        });
        state.selected = "src:" + name;
        C.showNotice("已开始跟 " + name + "。选用前已经在簿上的单不跟。");
      } else {
        delete state.pendingSources[name];
        C.showNotice(payload.error || "这个账户没有加上");
      }
    });
  }

  function applyMirrorRatio() {
    const source = currentSource();
    if (!source) {
      C.showNotice("先选要跟的账户");
      return;
    }
    const ratio = parseRatio($("multiple").value);
    if (!ratio) {
      C.showNotice("倍数可选 1/3、1/2，或 1 到 10 的整数");
      return;
    }
    withServer(async function () {
      const payload = await C.apiPost("/api/runs/" + runId(source) + "/multiple", { multiple: ratio });
      if (!payload.ok) C.showNotice(payload.error || "没有改成");
      else {
        state.multipleDirty = false;
        C.showNotice((payload.run && payload.run.message) || "已写在服务器上");
      }
    });
  }

  function applyBackfill() {
    const source = currentSource();
    if (!source) {
      C.showNotice("先选要跟的账户");
      return;
    }
    C.confirmDialog("确认补录", "将按 " + source + " 当前持仓补一次。确认后会直接开仓，把启动前已经在簿上、还没跟上的仓位补上。只补这一次。点取消不会下单。")
      .then(function (ok) {
        if (!ok) return;
        withServer(async function () {
          const payload = await C.apiPost("/api/runs/" + runId(source) + "/backfill", {});
          if (!payload.ok) C.showNotice(payload.error || "补录没有记下");
          else C.showNotice(payload.message || "已记下这次补录");
        });
      });
  }

  function applyMirrorNumber(field, min, max, error) {
    const source = currentSource();
    if (!source) {
      C.showNotice("先选要跟的账户");
      return;
    }
    const number = parseInt($(field === "multiple" ? "multiple" : field).value, 10);
    if (!(number >= min && number <= max)) {
      C.showNotice(error);
      return;
    }
    withServer(async function () {
      const payload = await C.apiPost("/api/runs/" + runId(source) + "/" + field, field === "multiple" ? { multiple: number } : field === "ticks" ? { ticks: number } : { delay: number });
      if (!payload.ok) C.showNotice(payload.error || "没有改成");
      else {
        if (field === "multiple") state.multipleDirty = false;
        if (field === "ticks") state.ticksDirty = false;
        if (field === "delay") state.delayDirty = false;
        C.showNotice((payload.run && payload.run.message) || "已写在服务器上");
      }
    });
  }

  function applyMirrorDelaySp() {
    const source = currentSource();
    if (!source) {
      C.showNotice("先选要跟的账户");
      return;
    }
    const number = parseInt($("sp-delay").value, 10);
    if (!(number >= 0 && number <= 30)) {
      C.showNotice("延迟要是 0 到 30 的整数秒");
      return;
    }
    withServer(async function () {
      const payload = await C.apiPost("/api/runs/" + runId(source) + "/delay", { delay: number, kind: "sp" });
      if (!payload.ok) C.showNotice(payload.error || "SP延迟没有改成");
      else {
        state.spDelayDirty = false;
        C.showNotice((payload.run && payload.run.message) || "已写在服务器上");
      }
    });
  }

  function toggleSwitch(field, button) {
    const source = currentSource();
    if (!source) {
      C.showNotice("先选要跟的账户");
      return;
    }
    const turningOn = !switchOn(button);
    paintSwitch(button, turningOn);
    withServer(async function () {
      const payload = await C.apiPost("/api/runs/" + runId(source) + "/switch", { field: field, on: turningOn });
      if (!payload.ok) C.showNotice(payload.error || "开关没有改成");
      else C.showNotice((payload.run && payload.run.message) || "已写在服务器上");
    });
  }

  root.MomQuant = {
    state: state,
    bind: bind,
    start: start,
    stop: stop,
    render: render,
  };
})(window);
