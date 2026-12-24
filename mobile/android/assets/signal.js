/* Same metal-pair rules as the desktop quant page. */
(function (root) {
  const PRODUCTS = ["CU", "AL", "ZN", "PB", "NI", "SN"];
  const NAMES = { CU: "铜", AL: "铝", ZN: "锌", PB: "铅", NI: "镍", SN: "锡" };
  const TICKS = { CU: 10, AL: 5, ZN: 5, PB: 5, NI: 10, SN: 10 };
  const MAX_LOTS = 100;
  const WEEK = "一二三四五六日";
  const CALENDAR_FROM = "2026-01-01";
  const CALENDAR_TO = "2027-12-31";
  const CLOSED_RANGES = [
    ["2026-01-01", "2026-01-03"],
    ["2026-02-14", "2026-02-23"],
    ["2026-02-28", "2026-02-28"],
    ["2026-04-04", "2026-04-06"],
    ["2026-05-01", "2026-05-05"],
    ["2026-05-09", "2026-05-09"],
    ["2026-06-19", "2026-06-21"],
    ["2026-09-25", "2026-09-27"],
    ["2026-10-01", "2026-10-07"],
    ["2026-10-10", "2026-10-10"],
    ["2027-01-01", "2027-01-02"],
    ["2027-02-05", "2027-02-13"],
    ["2027-04-03", "2027-04-05"],
    ["2027-05-01", "2027-05-05"],
    ["2027-06-09", "2027-06-09"],
    ["2027-09-15", "2027-09-15"],
    ["2027-10-01", "2027-10-07"],
  ];
  const ORDER_AS_DATE = /下单信号(\s*[:：]\s*)(?=\d{4}-\d{2}-\d{2})/g;
  const SIGNAL = /(?:交易日期|下单信号)\s*[:：]\s*(\d{4}-\d{2}-\d{2})\s*多头\s*[:：]\s*(\d+(?:\.\d+)?)\s*手\s*([A-Za-z]+\d+)\s*空头\s*[:：]\s*(\d+(?:\.\d+)?)\s*手\s*([A-Za-z]+\d+)/g;

  function pad(n) {
    return (n < 10 ? "0" : "") + n;
  }

  function isoDate(d) {
    return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate());
  }

  function parseIsoDate(text) {
    const parts = String(text).split("-").map(Number);
    return new Date(parts[0], parts[1] - 1, parts[2]);
  }

  function addDays(d, n) {
    return new Date(d.getFullYear(), d.getMonth(), d.getDate() + n);
  }

  function weekday(d) {
    return (d.getDay() + 6) % 7;
  }

  const CLOSED = new Set();
  CLOSED_RANGES.forEach(function (pair) {
    let day = parseIsoDate(pair[0]);
    const last = parseIsoDate(pair[1]);
    while (day <= last) {
      CLOSED.add(isoDate(day));
      day = addDays(day, 1);
    }
  });

  function stamp(d) {
    return isoDate(d) + " " + pad(d.getHours()) + ":" + pad(d.getMinutes()) + ":" + pad(d.getSeconds());
  }

  function parseWhen(text) {
    const m = String(text || "").match(/^(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2}):(\d{2})$/);
    if (!m) return null;
    return new Date(+m[1], +m[2] - 1, +m[3], +m[4], +m[5], +m[6]);
  }

  function weekdayName(d) {
    return "周" + WEEK[weekday(d)];
  }

  function lotsOf(text) {
    const value = Number(text);
    if (Math.abs(value - Math.round(value)) > 1e-6) {
      throw new Error("手数要是整数");
    }
    const lots = Math.round(value);
    if (lots < 1 || lots > MAX_LOTS) {
      throw new Error("手数要在 1 到 " + MAX_LOTS + " 之间");
    }
    return lots;
  }

  function contract(token) {
    const match = String(token || "").trim().match(/^([A-Za-z]+)(\d{3,4})$/);
    if (!match) throw new Error("合约看不懂：" + token);
    const product = match[1].toUpperCase();
    if (PRODUCTS.indexOf(product) < 0) throw new Error(product + " 不是上期所有色");
    return {
      product: product,
      name: NAMES[product],
      instrument: (product + match[2]).toLowerCase(),
      display: product + match[2],
      tick: TICKS[product],
    };
  }

  function daySession(day) {
    return weekday(day) < 5 && !CLOSED.has(isoDate(day));
  }

  function nightOf(tradeDate) {
    if (!daySession(tradeDate)) return null;
    let evening = addDays(tradeDate, -1);
    while (true) {
      if (weekday(evening) < 5) {
        if (CLOSED.has(isoDate(evening))) return null;
        return evening;
      }
      evening = addDays(evening, -1);
      if ((tradeDate - evening) / 86400000 > 14) return null;
    }
  }

  function scheduleFor(tradeDate) {
    const evening = nightOf(tradeDate);
    if (!evening) throw new Error(isoDate(tradeDate) + " 没有可下单的夜盘");
    const openAt = new Date(evening.getFullYear(), evening.getMonth(), evening.getDate(), 21, 0, 0);
    const closeAt = new Date(tradeDate.getFullYear(), tradeDate.getMonth(), tradeDate.getDate(), 14, 55, 0);
    return [openAt, closeAt];
  }

  function modeFor(now, openAt, closeAt) {
    if (now.getTime() > closeAt.getTime() + 2000) return "expired";
    if (now.getTime() <= openAt.getTime() + 60000) return "full";
    return "close-only";
  }

  function normalize(text) {
    return String(text || "").replace(ORDER_AS_DATE, "交易日期$1");
  }

  function parseSignals(text) {
    const found = [];
    const errors = [];
    const source = String(text || "");
    SIGNAL.lastIndex = 0;
    let match;
    while ((match = SIGNAL.exec(source))) {
      const dateText = match[1];
      const tradeDate = parseIsoDate(dateText);
      if (isoDate(tradeDate) !== dateText) {
        errors.push("日期无效");
        continue;
      }
      if (weekday(tradeDate) >= 5) {
        errors.push(dateText + " 不是交易日，周六周日没有日盘");
        continue;
      }
      const iso = isoDate(tradeDate);
      if (iso < CALENDAR_FROM || iso > CALENDAR_TO) {
        errors.push(dateText + " 不在已录入的休市安排里，不会猜交易日");
        continue;
      }
      if (!daySession(tradeDate)) {
        errors.push(dateText + " 休市，没有这一日盘");
        continue;
      }
      if (!nightOf(tradeDate)) {
        errors.push(dateText + " 的夜盘不开，节后第一个交易日晚上才恢复，不会下单");
        continue;
      }
      try {
        const longLeg = contract(match[3]);
        const shortLeg = contract(match[5]);
        longLeg.lots = lotsOf(match[2]);
        shortLeg.lots = lotsOf(match[4]);
        if (longLeg.product === shortLeg.product) {
          errors.push(dateText + " 两腿是同一品种");
          continue;
        }
        const times = scheduleFor(tradeDate);
        found.push({
          trade_date: iso,
          open_at: stamp(times[0]),
          close_at: stamp(times[1]),
          long: longLeg,
          short: shortLeg,
        });
      } catch (exc) {
        errors.push(exc.message || String(exc));
      }
    }
    if (!found.length && errors.length) throw new Error(errors[0]);
    return found;
  }

  function interpret(text, now) {
    now = now || new Date();
    let found;
    try {
      found = parseSignals(text);
    } catch (exc) {
      return { ok: false, error: exc.message || String(exc), chosen: null, others: [] };
    }
    if (!found.length) {
      if (String(text || "").trim()) {
        return { ok: false, error: "没有识别到信号。需要交易日期、多头、空头。", chosen: null, others: [] };
      }
      return { ok: false, error: "先贴入下单信号。", chosen: null, others: [] };
    }
    const stamped = found.map(function (item) {
      const row = Object.assign({}, item);
      row.mode = modeFor(now, parseWhen(item.open_at), parseWhen(item.close_at));
      return row;
    });
    const waiting = stamped.filter(function (row) { return row.mode === "full"; })
      .sort(function (a, b) { return a.trade_date < b.trade_date ? -1 : 1; });
    const holding = stamped.filter(function (row) { return row.mode === "close-only"; })
      .sort(function (a, b) { return a.close_at < b.close_at ? -1 : 1; });
    const chosen = waiting[0] || holding[0] || null;
    const others = [];
    stamped.forEach(function (row) {
      if (chosen && row === chosen) return;
      let reason = "本次不提交";
      if (row.mode === "expired") reason = "已过期，不追单";
      else if (row.mode === "full") reason = "本次只提交最先到期的一组";
      others.push({ trade_date: row.trade_date, reason: reason, mode: row.mode });
    });
    if (!chosen) {
      return { ok: false, error: "这些信号的开仓和平仓时间都过了，不会补单。", chosen: null, others: others };
    }
    return { ok: true, error: "", chosen: chosen, others: others };
  }

  root.SignalRules = {
    MAX_LOTS: MAX_LOTS,
    normalize: normalize,
    interpret: interpret,
    parseWhen: parseWhen,
    weekdayName: weekdayName,
  };
})(window);
