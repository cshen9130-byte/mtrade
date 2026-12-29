/* 边际雷达: recent contribution-line events from the trading server. */
(function (root) {
  const C = root.MomCore;
  const B = root.MomBook;
  const R = root.MomRisk;
  const G = root.MomCharts;
  const ui = {
    payload: null,
    seq: 0,
    seen: 0,
    picked: "",
    busy: false,
    timer: 0,
    running: false,
    orderMode: "product",
    orderOpen: {},
  };

  function group() {
    return C.state.group === "rc" || C.state.group === "rx" ? C.state.group : "all";
  }

  function groupLabel() {
    return group() === "all" ? "全部" : group().toUpperCase();
  }

  function actionText(event) {
    if (event.action === "cross_up") return event.level === "hard" ? "越过硬线" : "越过软线";
    return event.level === "hard" ? "硬线回落" : "回到线下";
  }

  function causeText(event) {
    if (event.cause === "holding") return "持仓变动";
    if (event.cause === "mixed") return "持仓+价格";
    return "价格变动";
  }

  function lineSeries(dates, value, name, color, dash) {
    return {
      name: name,
      color: color,
      points: dates.map(function (day) { return { x: day, y: value }; }),
      width: 1.2,
      dash: dash,
      dot: false,
      tip: false,
    };
  }

  function watchSeries(tape, table, labels) {
    const dates = tape.t || [];
    const lines = [];
    Object.keys(table || {}).forEach(function (key, index) {
      const values = table[key] || [];
      lines.push({
        name: labels ? C.productLabel(key) : key,
        color: ["#C53030", "#DD6B20", "#2B6CB0", "#B83280", "#0369A1", "#6B46C1"][index % 6],
        points: dates.map(function (day, i) { return { x: day, y: Number(values[i]) || 0 }; }),
        width: 1.7,
      });
    });
    return lines;
  }

  function pickedEvent(events) {
    if (!events.length) return null;
    return events.find(function (item) { return item.id === ui.picked; }) || events[events.length - 1];
  }

  function shareText(value) {
    return (Number(value) || 0).toFixed(2) + "%";
  }

  function paintOrderMode() {
    document.querySelectorAll("#radar-order-mode button").forEach(function (button) {
      button.classList.toggle("active", button.getAttribute("data-mode") === ui.orderMode);
    });
  }

  function clockRank(when) {
    const text = String(when || "");
    const match = text.match(/(\d{1,2}):(\d{2}):(\d{2})/);
    if (!match) return -1;
    const clock = Number(match[1]) * 3600 + Number(match[2]) * 60 + Number(match[3]);
    return clock < 6 * 3600 ? clock + 86400 : clock;
  }

  function laterClock(left, right) {
    if (!left) return right || "";
    if (!right) return left;
    return clockRank(right) >= clockRank(left) ? right : left;
  }

  function dateText(raw) {
    const text = String(raw || "").replace(/\D/g, "");
    if (text.length === 8) return text.slice(4, 6) + "-" + text.slice(6, 8);
    return String(raw || "");
  }

  function fillStamp(row) {
    const account = String(row.account || "");
    const instrument = String(row.instrument || "");
    const side = String(row.side || "");
    let clock = "";
    (B.state.trades || []).forEach(function (trade) {
      if (String(trade.account || "") !== account || String(trade.instrument || "") !== instrument) return;
      if (side && trade.side && String(trade.side) !== side) return;
      const offset = String(trade.offset || "");
      if (offset && offset !== "开仓" && offset !== "强平") return;
      clock = laterClock(clock, String(trade.when || ""));
    });
    if (!clock) {
      (B.state.orders || []).concat(B.state.localOrders || []).forEach(function (order) {
        if (String(order.account || "") !== account || String(order.instrument || "") !== instrument) return;
        if (side && order.side && String(order.side) !== side) return;
        const offset = String(order.offset || "");
        if (offset && offset !== "开仓" && offset !== "强平") return;
        const status = String(order.status || "");
        if (status && status.indexOf("成交") < 0) return;
        clock = laterClock(clock, String(order.dealt || order.updated || order.when || ""));
      });
    }
    let opened = "";
    (B.state.fills || []).forEach(function (fill) {
      if (String(fill.account || "") !== account || String(fill.instrument || "") !== instrument) return;
      if (side && fill.side && String(fill.side) !== side) return;
      const day = String(fill.open_date || "");
      if (day && (!opened || day > opened)) opened = day;
    });
    if (clock && opened) return dateText(opened) + " " + clock;
    if (clock) return clock;
    if (opened) return dateText(opened);
    return "—";
  }

  function orderLeaves() {
    if (!B || !B.state || !B.state.ok || !R || !R.model.ready) return [];
    const found = R.positionRisk(C.filterGroup(B.state.positions));
    return ((found && found.rows) || []).map(function (row) {
      row.filled = fillStamp(row);
      return row;
    });
  }

  function latestFilled(rows) {
    let best = "";
    (rows || []).forEach(function (row) {
      const text = String(row.filled || "");
      if (!text || text === "—") return;
      if (!best) {
        best = text;
        return;
      }
      const nextRank = clockRank(text);
      const bestRank = clockRank(best);
      if (nextRank >= 0 || bestRank >= 0) {
        if (nextRank > bestRank) best = text;
        return;
      }
      if (text > best) best = text;
    });
    return best || "—";
  }

  function groupedOrders(leaves) {
    const groups = {};
    leaves.forEach(function (row) {
      const key = ui.orderMode === "account" ? row.account : row.product;
      const slot = groups[key] || (groups[key] = { key: key, lots: 0, share: 0, filled: "", children: [] });
      const sign = row.side === "卖" ? -1 : 1;
      slot.lots += sign * (Number(row.lots) || 0);
      slot.share += Number(row.share) || 0;
      slot.children.push(row);
    });
    const list = Object.keys(groups).map(function (key) { return groups[key]; });
    list.forEach(function (slot) {
      slot.children.sort(function (a, b) { return (Number(b.share) || 0) - (Number(a.share) || 0); });
      slot.filled = latestFilled(slot.children);
    });
    list.sort(function (a, b) { return b.share - a.share; });
    return list;
  }

  function renderOrders() {
    paintOrderMode();
    const host = C.$("radar-orders");
    if (!host) return;
    const leaves = orderLeaves();
    const groups = groupedOrders(leaves);
    const rows = [];
    groups.forEach(function (slot) {
      const openKey = ui.orderMode + "|" + slot.key;
      const opened = !!ui.orderOpen[openKey];
      const title = ui.orderMode === "account"
        ? String(slot.key || "").toUpperCase()
        : C.productLabel(slot.key);
      rows.push({
        _key: openKey,
        name: (slot.children.length ? (opened ? "▾ " : "▸ ") : "") + title,
        detail: slot.children.length + (ui.orderMode === "account" ? " 笔合约" : " 笔持仓"),
        side: "",
        lots: C.qty(slot.lots),
        filled: slot.filled || "—",
        share: { text: shareText(slot.share), tone: slot.share >= 0 ? "" : "dn" },
      });
      if (!opened) return;
      slot.children.forEach(function (row) {
        rows.push({
          name: "",
          detail: ui.orderMode === "account"
            ? (C.productLabel(row.product) + "  " + row.instrument)
            : (String(row.account || "").toUpperCase() + "  " + row.instrument),
          side: { text: row.side, tone: row.side === "买" ? "up" : "dn" },
          lots: C.qty(row.lots),
          filled: row.filled || "—",
          share: { text: shareText(row.share), tone: row.share >= 0 ? "" : "dn" },
        });
      });
    });
    const empty = !B || !B.state.ok
      ? ((B && B.state.error) || "正在读取服务器融航…")
      : (!R.model.ready ? "组合VaR模型没有取到" : "没有持仓");
    C.table(host, [
      { key: "name", title: ui.orderMode === "account" ? "账户" : "品种" },
      { key: "detail", title: ui.orderMode === "account" ? "品种 / 合约" : "账户 / 合约" },
      { key: "side", title: "买卖" },
      { key: "lots", title: "手数", align: "e" },
      { key: "filled", title: "成交时间" },
      { key: "share", title: "边际风险贡献", align: "e" },
    ], rows, {
      empty: empty,
      sortable: false,
      force: true,
      onPick: function (row) {
        if (!row._key) return;
        ui.orderOpen[row._key] = !ui.orderOpen[row._key];
        renderOrders();
      },
    });
  }

  function render() {
    const payload = ui.payload || {};
    const now = payload.now || {};
    const events = (payload.events || []).slice().reverse();
    const above = payload.above || [];
    const tape = payload.tape || { t: [], products: {}, sectors: {} };
    const summary = C.$("radar-summary");
    if (summary) {
      if (payload.model_error) summary.textContent = payload.model_error;
      else if (!payload.ok && payload.error) summary.textContent = payload.error;
      else {
        summary.textContent = groupLabel()
          + "    今日最大品种风贡 " + (now.maxProduct != null ? Number(now.maxProduct).toFixed(1) : "—") + "%"
          + "    最大板块 " + (now.maxSector != null ? Number(now.maxSector).toFixed(1) : "—") + "%"
          + "    近事 " + events.length + " 条";
      }
    }
    const dates = tape.t || [];
    if (G.bindInspect) {
      G.bindInspect(C.$("radar-prod"));
      G.bindInspect(C.$("radar-sector"));
    }
    const prodLines = watchSeries(tape, tape.products, true);
    prodLines.push(lineSeries(dates, 30, "品种软预警 30%", C.state.theme === "dark" ? "#e6b15a" : "#C9A227", [5, 3]));
    prodLines.push(lineSeries(dates, 50, "品种硬干预 50%", C.state.theme === "dark" ? "#f87171" : "#C53030", [1, 3]));
    G.lines(C.$("radar-prod"), {
      title: groupLabel() + " · 品种边际波动贡献 · 雷达采样",
      series: prodLines,
      axisLabels: dates,
      digits: 1,
      kind: "pct",
      inspect: true,
      height: 240,
      empty: "服务器开始记录后，这里画出越过预警线的品种",
    });
    const sectorLines = watchSeries(tape, tape.sectors, false);
    sectorLines.push(lineSeries(dates, 50, "板块软预警 50%", C.state.theme === "dark" ? "#e6b15a" : "#C9A227", [5, 3]));
    sectorLines.push(lineSeries(dates, 65, "板块硬干预 65%", C.state.theme === "dark" ? "#f87171" : "#C53030", [1, 3]));
    G.lines(C.$("radar-sector"), {
      title: groupLabel() + " · 板块边际波动贡献 · 雷达采样",
      series: sectorLines,
      axisLabels: dates,
      digits: 1,
      kind: "pct",
      inspect: true,
      height: 240,
      empty: "服务器开始记录后，这里画出越过预警线的板块",
    });

    renderOrders();

    C.table(C.$("radar-above"), [
      { key: "label", title: "当前在线上" },
      { key: "kind", title: "类别" },
      { key: "share", title: "风贡", align: "e" },
      { key: "line", title: "预警线", align: "e" },
    ], above.map(function (row) {
      return {
        label: row.label,
        kind: row.kind === "product" ? "品种" : "板块",
        share: { text: Number(row.share).toFixed(2) + "%", tone: row.level === "hard" ? "up" : "" },
        line: (row.level === "hard" ? "硬 " : "软 ") + Number(row.line).toFixed(0) + "%",
        _sort: { label: row.label, kind: row.kind, share: Number(row.share) || 0, line: Number(row.line) || 0 },
      };
    }), { empty: "当前没有品种或板块在预警线上", sortId: "radar-above" });

    C.table(C.$("radar-events"), [
      { key: "when", title: "时间" },
      { key: "label", title: "对象" },
      { key: "move", title: "变化" },
      { key: "action", title: "事件" },
      { key: "cause", title: "原因" },
      { key: "who", title: "账户" },
    ], events.map(function (event) {
      const lead = (event.accounts || [])[0] || {};
      return {
        when: event.when || event.clock,
        label: event.label,
        move: Number(event.before).toFixed(1) + "% → " + Number(event.after).toFixed(1) + "%",
        action: { text: actionText(event), tone: event.action === "cross_up" ? "up" : "dn" },
        cause: causeText(event),
        who: lead.account ? String(lead.account).toUpperCase() : "—",
        _pick: event.id,
        _sort: {
          when: event.t || 0,
          label: event.label,
          move: Number(event.after) || 0,
          action: event.action,
          cause: event.cause,
          who: lead.account || "",
        },
      };
    }), {
      empty: "还没有检测到越过预警线或回到线下的变动",
      sortId: "radar-events",
      onPick: function (row) {
        ui.picked = row._pick || "";
        render();
      },
    });

    const picked = pickedEvent(payload.events || []);
    const detail = C.$("radar-detail");
    if (detail) {
      detail.textContent = picked ? picked.summary : "点一条事件，看是哪个账户的持仓变动推动了这次越线。";
    }
    const accounts = picked ? (picked.accounts || []) : [];
    C.table(C.$("radar-accounts"), [
      { key: "account", title: "账户" },
      { key: "lots", title: "手数变动", align: "e" },
      { key: "mv", title: "市值变动", align: "e" },
      { key: "undo", title: "若撤回该账户", align: "e" },
      { key: "caused", title: "是否推动越线" },
    ], accounts.map(function (row) {
      return {
        account: String(row.account || "").toUpperCase(),
        lots: (Number(row.lots_delta) || 0).toFixed(0),
        mv: C.money(row.mv_delta),
        undo: row.share_if_undone == null ? "—" : Number(row.share_if_undone).toFixed(2) + "%",
        caused: row.caused ? "是" : "否",
        _sort: {
          account: row.account,
          lots: Number(row.lots_delta) || 0,
          mv: Number(row.mv_delta) || 0,
          undo: Number(row.share_if_undone) || 0,
          caused: row.caused ? 1 : 0,
        },
      };
    }), { empty: picked ? "这次变动里没有看到账户手数变化" : "还没有选中事件", sortId: "radar-accounts" });
  }

  function noteFresh(payload) {
    const fresh = (payload.fresh || []).filter(function (event) {
      return event.notify && Number(event.seq) > ui.seen;
    });
    if (!fresh.length) {
      ui.seq = Number(payload.seq) || ui.seq;
      return;
    }
    fresh.sort(function (a, b) { return Number(a.seq) - Number(b.seq); });
    const last = fresh[fresh.length - 1];
    ui.seen = Number(last.seq) || ui.seen;
    ui.seq = Number(payload.seq) || ui.seq;
    C.storeSave("radar_seq", String(ui.seen));
    C.showNotice(last.summary || "边际雷达发现越线");
    if (root.MomNative && MomNative.radarNote) {
      try { MomNative.radarNote(String(ui.seen)); } catch (exc) {}
    }
  }

  async function pull() {
    if (!C.state.token || ui.busy) return;
    ui.busy = true;
    try {
      const payload = await C.radarGet(group(), ui.seq);
      if (payload && payload.ok) {
        ui.payload = payload;
        noteFresh(payload);
        if (C.state.view === "radar") render();
      } else if (C.state.view === "radar") {
        ui.payload = payload || { ok: false, error: "边际雷达没有取到" };
        render();
      }
    } catch (exc) {
      if (C.state.view === "radar") {
        ui.payload = { ok: false, error: exc.message || "边际雷达没有取到" };
        render();
      }
    } finally {
      ui.busy = false;
    }
  }

  function bind() {
    document.querySelectorAll("#radar-order-mode button").forEach(function (button) {
      button.onclick = function () {
        ui.orderMode = button.getAttribute("data-mode") === "account" ? "account" : "product";
        renderOrders();
      };
    });
  }

  function start() {
    if (root.MomBook && root.MomBook.state && root.MomBook.state.closed) {
      stop();
      return;
    }
    if (ui.running) return;
    ui.running = true;
    ui.seen = Number(C.storeLoad("radar_seq") || 0) || 0;
    pull();
    ui.timer = setInterval(pull, 4000);
    if (root.MomNative && MomNative.startRadar) {
      try { MomNative.startRadar(); } catch (exc) {}
    }
  }

  function stop() {
    ui.running = false;
    if (ui.timer) {
      clearInterval(ui.timer);
      ui.timer = 0;
    }
  }

  function haltWatch() {
    stop();
    if (root.MomNative && MomNative.stopRadar) {
      try { MomNative.stopRadar(); } catch (exc) {}
    }
  }

  root.MomRadar = {
    start: start,
    stop: stop,
    haltWatch: haltWatch,
    bind: bind,
    render: render,
    pull: pull,
  };
})(window);
