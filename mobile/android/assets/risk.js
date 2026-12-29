/* VaR, sector, MCR, option rows, and Black-76 greeks. Same cuts as the desktop pages. */
(function (root) {
  const C = root.MomCore;
  const DROP_ACCOUNT = "665300200077";
  const YEAR = Math.sqrt(252);
  const DUST = 1000;
  const SECTOR_ORDER = ["农产", "生鲜", "贵金属", "有色", "新能源", "黑色", "能源化工", "航运", "股指", "国债", "其他"];
  const INDEX = { IO: "IF", HO: "IH", MO: "IM" };

  const model = {
    ready: false,
    asOf: "",
    z: 1.6449,
    sigma: {},
    pairs: {},
    netCapital: 0,
  };

  function corr(left, right) {
    if (left === right) return 1;
    if (left > right) { const swap = left; left = right; right = swap; }
    return model.pairs[left + "|" + right] || 0;
  }

  function loadModel(sandbox, nav) {
    model.sigma = {};
    model.pairs = {};
    model.asOf = String((sandbox && sandbox.date) || "");
    model.z = Number((sandbox && sandbox.zScore) || 1.6449);
    const products = (sandbox && sandbox.products) || [];
    const matrix = (sandbox && sandbox.corrMatrix) || [];
    const codes = [];
    products.forEach(function (product) {
      const code = String(product.prod || "");
      if (!code) return;
      model.sigma[code] = Number(product.sigma) || 0;
      codes.push(code);
    });
    codes.forEach(function (left, i) {
      const row = matrix[i] || [];
      for (let j = i + 1; j < codes.length; j++) {
        const value = Number(row[j] || 0);
        if (!value) continue;
        const right = codes[j];
        const key = left < right ? left + "|" + right : right + "|" + left;
        model.pairs[key] = value;
      }
    });
    const rows = (nav && nav.data) || [];
    if (rows.length) model.netCapital = Number(rows[rows.length - 1].cumCapital) || 0;
    model.ready = Object.keys(model.sigma).length > 0;
    return model;
  }

  async function fetchModel() {
    const sandbox = await C.siteGet("/ma/api/mom-analysis/var-sandbox?nocache=1");
    if (!sandbox || sandbox.ok === false) throw new Error((sandbox && sandbox.error) || "组合VaR模型没有取到");
    let nav = null;
    try { nav = await C.siteGet("/ma/api/mom-analysis/product-nav"); } catch (exc) { nav = null; }
    return loadModel(sandbox, nav);
  }

  function signedPosition(row) {
    const instrument = row.instrument || "";
    if (!instrument || C.isOption(instrument)) return null;
    const product = C.productOf(instrument);
    if (!product) return null;
    const side = row.side;
    const sign = side === "买" ? 1 : side === "卖" ? -1 : 0;
    if (!sign) return null;
    const volume = Number(row.volume) || 0;
    let value = Number(row.market_value) || 0;
    if (value <= 0) {
      const last = Number(row.last_price) || 0;
      const mult = Number(row.mult) || 0;
      if (last > 0 && mult > 0 && volume) value = last * mult * volume;
    }
    return { product: product, mv: sign * value, lots: sign * volume };
  }

  function liveBook(positions) {
    const totals = {};
    (positions || []).forEach(function (row) {
      const signed = signedPosition(row);
      if (!signed) return;
      const slot = totals[signed.product] || (totals[signed.product] = { mv: 0, lots: 0 });
      slot.mv += signed.mv;
      slot.lots += signed.lots;
    });
    const book = [];
    Object.keys(totals).forEach(function (product) {
      const mv = C.jsRound(totals[product].mv);
      if (Math.abs(mv) <= DUST) return;
      const lots = C.jsRound(totals[product].lots);
      const lotMv = lots ? Math.abs(mv) / Math.abs(lots) : Math.abs(mv);
      book.push({ prod: product, mv: mv, lots: lots, lot_mv: lotMv });
    });
    book.sort(function (a, b) { return Math.abs(b.mv) - Math.abs(a.mv); });
    return book;
  }

  function liveAccounts(positions) {
    const margins = {};
    const contribs = {};
    (positions || []).forEach(function (row) {
      const signed = signedPosition(row);
      if (!signed) return;
      const account = String(row.account || "").trim();
      if (!account) return;
      const bucket = contribs[account] || (contribs[account] = {});
      bucket[signed.product] = (bucket[signed.product] || 0) + signed.mv;
      margins[account] = (margins[account] || 0) + (Number(row.margin) || 0);
    });
    const accounts = [];
    Object.keys(margins).forEach(function (account) {
      if (margins[account] <= 1000) return;
      const parts = [];
      Object.keys(contribs[account] || {}).forEach(function (product) {
        const rounded = C.jsRound(contribs[account][product]);
        if (rounded) parts.push({ prod: product, mv: rounded });
      });
      parts.sort(function (a, b) { return Math.abs(b.mv) - Math.abs(a.mv); });
      accounts.push({ account: account, margin: C.jsRound(margins[account]), contribs: parts });
    });
    accounts.sort(function (a, b) { return b.margin - a.margin; });
    return accounts;
  }

  function marginalAbs(rows) {
    const codes = rows.map(function (row) { return row.prod; });
    const dv = rows.map(function (row) { return (model.sigma[row.prod] || 0) * row.mv; });
    return codes.map(function (code, i) {
      if (!dv[i]) return 0;
      let cov = 0;
      codes.forEach(function (other, j) { cov += dv[j] * corr(code, other); });
      return Math.abs(dv[i] * cov);
    });
  }

  function portfolioVar(rows) {
    const codes = rows.map(function (row) { return row.prod; });
    const dv = rows.map(function (row) { return (model.sigma[row.prod] || 0) * row.mv; });
    let variance = 0;
    codes.forEach(function (code, i) {
      if (!dv[i]) return;
      codes.forEach(function (other, j) {
        if (!dv[j]) return;
        variance += dv[i] * dv[j] * corr(code, other);
      });
    });
    if (variance <= 0) return 0;
    return C.jsRound(model.z * Math.sqrt(variance));
  }

  function componentVars(positions) {
    if (!model.ready) return null;
    const byAcct = {};
    const byPos = [];
    const net = {};
    (positions || []).forEach(function (row, index) {
      const signed = signedPosition(row);
      if (!signed) return;
      const account = String(row.account || "").trim();
      if (!account) return;
      const bucket = byAcct[account] || (byAcct[account] = {});
      bucket[signed.product] = (bucket[signed.product] || 0) + signed.mv;
      byPos.push({ index: index, account: account, product: signed.product, mv: signed.mv });
      net[signed.product] = (net[signed.product] || 0) + signed.mv;
    });
    const products = [];
    Object.keys(net).forEach(function (product) {
      const rounded = C.jsRound(net[product]);
      if (Math.abs(rounded) > DUST) products.push({ prod: product, mv: rounded });
    });
    const accounts = {};
    Object.keys(byAcct).forEach(function (account) { accounts[account] = 0; });
    const rows = {};
    byPos.forEach(function (item) { rows[item.index] = 0; });
    if (!products.length) return { accounts: accounts, rows: rows, var: 0 };
    const codes = products.map(function (row) { return row.prod; });
    const netMv = {};
    products.forEach(function (row) { netMv[row.prod] = row.mv; });
    const dv = codes.map(function (code) { return (model.sigma[code] || 0) * netMv[code]; });
    const cov = codes.map(function () { return 0; });
    let variance = 0;
    codes.forEach(function (code, i) {
      if (!dv[i]) return;
      codes.forEach(function (other, j) {
        if (!dv[j]) return;
        const term = dv[j] * corr(code, other);
        cov[i] += term;
        variance += dv[i] * term;
      });
    });
    if (variance <= 0) return { accounts: accounts, rows: rows, var: 0 };
    const sigma = Math.sqrt(variance);
    function splitRows(account, code, accountPiece) {
      const parts = [];
      byPos.forEach(function (item) {
        if (item.account !== account || item.product !== code) return;
        const rounded = C.jsRound(item.mv);
        if (rounded) parts.push(item);
      });
      const partSum = parts.reduce(function (sum, item) { return sum + C.jsRound(item.mv); }, 0);
      if (!partSum) {
        const owned = byPos.filter(function (item) {
          return item.account === account && item.product === code && item.mv;
        });
        if (owned.length) {
          owned.sort(function (a, b) { return Math.abs(b.mv) - Math.abs(a.mv); });
          rows[owned[0].index] += accountPiece;
        }
        return;
      }
      parts.forEach(function (item) {
        rows[item.index] += accountPiece * (C.jsRound(item.mv) / partSum);
      });
    }
    codes.forEach(function (code, i) {
      if (!dv[i]) return;
      const piece = model.z * dv[i] * cov[i] / sigma;
      const parts = [];
      Object.keys(byAcct).forEach(function (account) {
        const rounded = C.jsRound(byAcct[account][code] || 0);
        if (rounded) parts.push({ account: account, mv: rounded });
      });
      const partSum = parts.reduce(function (sum, item) { return sum + item.mv; }, 0);
      if (!partSum) {
        let winner = "";
        let best = -1;
        Object.keys(byAcct).forEach(function (account) {
          const value = Math.abs(byAcct[account][code] || 0);
          if (value > best) { best = value; winner = account; }
        });
        if (winner && byAcct[winner][code]) {
          accounts[winner] += piece;
          splitRows(winner, code, piece);
        }
        return;
      }
      parts.forEach(function (item) {
        const accountPiece = piece * (item.mv / partSum);
        accounts[item.account] += accountPiece;
        splitRows(item.account, code, accountPiece);
      });
    });
    return { accounts: accounts, rows: rows, var: C.jsRound(model.z * sigma) };
  }

  function positionRisk(positions) {
    const kept = reportPositions(positions);
    const found = componentVars(kept);
    const total = found ? Number(found.var) || 0 : 0;
    const rows = [];
    kept.forEach(function (row, index) {
      const signed = signedPosition(row);
      if (!signed) return;
      const piece = found ? Number(found.rows[index] || 0) : 0;
      rows.push({
        account: String(row.account || "").trim(),
        instrument: String(row.instrument || ""),
        product: signed.product,
        side: row.side || "",
        lots: Number(row.volume) || 0,
        risk: piece,
        share: total ? piece / total * 100 : 0,
      });
    });
    return { rows: rows, var: total };
  }

  function ownComponentVars(positions) {
    const grouped = {};
    (positions || []).forEach(function (row) {
      const account = String(row.account || "").trim();
      if (!account) return;
      (grouped[account] || (grouped[account] = [])).push(row);
    });
    const accounts = {};
    Object.keys(grouped).forEach(function (account) {
      const found = componentVars(grouped[account]);
      accounts[account] = found ? Number(found.accounts[account] || found.var || 0) : 0;
    });
    return accounts;
  }

  function shares(values, names) {
    const picked = names.map(function (name) { return Number(values[name] || 0); });
    const total = picked.reduce(function (sum, value) { return sum + value; }, 0);
    const out = {};
    names.forEach(function (name, index) {
      out[name] = total ? picked[index] / total : 0;
    });
    return out;
  }

  function reportPositions(positions) {
    return (positions || []).filter(function (row) {
      const account = String(row.account || "");
      const broker = String(row.broker || "");
      const text = account + broker;
      const upper = text.toUpperCase();
      if (upper.indexOf("GUOXIN") >= 0 || upper.indexOf("GUOSEN") >= 0 || text.indexOf("国信") >= 0) return false;
      if (account.trim() === DROP_ACCOUNT) return false;
      const instrument = String(row.instrument || "");
      if (instrument.indexOf("&") >= 0 || (instrument.split("-").length - 1) >= 2) return false;
      return true;
    });
  }

  function sectorOf(product) {
    return C.PROD_SECTOR[product] || "其他";
  }

  function collectSectors(positions) {
    const found = {};
    reportPositions(positions).forEach(function (row) {
      const signed = signedPosition(row);
      if (!signed) return;
      const pnl = Number(row.day_pnl) || 0;
      if (!signed.mv && !pnl) return;
      const sector = sectorOf(signed.product);
      const line = found[sector] || (found[sector] = {
        sector: sector, code: "", long_mv: 0, short_mv: 0, long_pnl: 0, short_pnl: 0,
        products: {}, accounts: {}, direct: 0, corr: null, market: null, hold: null, risk: null,
      });
      const isLong = row.side === "买" || (row.side !== "卖" && signed.mv > 0);
      if (isLong) {
        line.long_mv += Math.max(signed.mv, 0);
        line.long_pnl += pnl;
      } else {
        line.short_mv += Math.abs(signed.mv);
        line.short_pnl += pnl;
      }
      line.products[signed.product] = (line.products[signed.product] || 0) + signed.mv;
      const account = String(row.account || "").trim();
      if (account) {
        const slot = line.accounts[account] || (line.accounts[account] = {
          account: account, pnl: 0, long_mv: 0, short_mv: 0, holdings: [],
        });
        slot.pnl += pnl;
        if (isLong) slot.long_mv += Math.max(signed.mv, 0);
        else slot.short_mv += Math.abs(signed.mv);
        slot.holdings.push({
          instrument: row.instrument, product: signed.product, side: row.side,
          lots: Number(row.volume) || 0, mv: signed.mv, pnl: pnl,
        });
      }
    });
    const lines = Object.keys(found).map(function (key) { return found[key]; });
    lines.forEach(function (line) { line.direct = line.long_mv - line.short_mv; });
    lines.sort(function (a, b) {
      const ia = SECTOR_ORDER.indexOf(a.sector);
      const ib = SECTOR_ORDER.indexOf(b.sector);
      return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib);
    });
    return lines;
  }

  function keptProducts(line) {
    return Object.keys(line.products).map(function (product) {
      return [product, C.jsRound(line.products[product])];
    }).filter(function (item) { return Math.abs(item[1]) > DUST; });
  }

  function quadratic(products) {
    let total = 0;
    products.forEach(function (left) {
      products.forEach(function (right) {
        total += left[1] * right[1] * corr(left[0], right[0]);
      });
    });
    return total;
  }

  function correlationNet(products, weights) {
    if (!products.length || !model.ready) return null;
    const magnitude = Math.sqrt(Math.max(quadratic(products), 0));
    let longRisk = 0;
    let shortRisk = 0;
    let net = 0;
    products.forEach(function (item) {
      const weight = Math.abs(weights[item[0]] || 0);
      net += item[1];
      if (item[1] > 0) longRisk += weight;
      else if (item[1] < 0) shortRisk += weight;
    });
    const gap = longRisk - shortRisk;
    let sign = 1;
    if (Math.abs(gap) > 1e-9) sign = gap > 0 ? 1 : -1;
    else if (net !== 0) sign = net > 0 ? 1 : -1;
    return sign * magnitude;
  }

  function holdingVol(products) {
    if (!model.ready) return null;
    const weights = [];
    products.forEach(function (item) {
      const sigma = model.sigma[item[0]] || 0;
      if (sigma > 0 && item[1]) weights.push([item[0], Math.abs(item[1]), sigma]);
    });
    const gross = weights.reduce(function (sum, item) { return sum + item[1]; }, 0);
    if (gross <= 0) return null;
    let variance = 0;
    weights.forEach(function (left) {
      weights.forEach(function (right) {
        variance += (left[1] / gross) * (right[1] / gross) * left[2] * right[2] * corr(left[0], right[0]);
      });
    });
    if (variance < 0) variance = 0;
    return Math.sqrt(variance) * YEAR * 100;
  }

  function buildSectorView(positions, market) {
    const lines = collectSectors(positions);
    const rows = [];
    if (model.ready) {
      lines.forEach(function (line) {
        keptProducts(line).forEach(function (item) {
          rows.push({ prod: item[0], mv: item[1], sector: line.sector });
        });
      });
    }
    const weights = {};
    if (rows.length) {
      const raw = marginalAbs(rows);
      const total = raw.reduce(function (sum, value) { return sum + value; }, 0);
      if (total > 0) rows.forEach(function (row, index) { weights[row.prod] = raw[index] / total * 100; });
    }
    const bySector = {};
    const risk = {};
    rows.forEach(function (row) {
      (bySector[row.sector] || (bySector[row.sector] = [])).push([row.prod, row.mv]);
      if (row.prod in weights) risk[row.sector] = (risk[row.sector] || 0) + weights[row.prod];
    });
    return lines.filter(function (line) {
      const products = bySector[line.sector] || [];
      line.market = market ? market[line.sector] : null;
      if (model.ready) {
        line.corr = correlationNet(products, weights);
        line.hold = holdingVol(products);
        line.risk = Object.keys(weights).length ? (risk[line.sector] || 0) : null;
      }
      return !(Math.abs(line.long_mv) < 0.5 && Math.abs(line.short_mv) < 0.5 && Math.abs(line.long_pnl + line.short_pnl) < 0.5 && !line.risk);
    });
  }

  function collectProducts(positions) {
    const found = {};
    reportPositions(positions).forEach(function (row) {
      const signed = signedPosition(row);
      if (!signed) return;
      const pnl = Number(row.day_pnl) || 0;
      if (!signed.mv && !pnl) return;
      const line = found[signed.product] || (found[signed.product] = {
        sector: C.productLabel(signed.product), code: signed.product,
        long_mv: 0, short_mv: 0, long_pnl: 0, short_pnl: 0, products: {}, accounts: {},
        direct: 0, corr: null, market: null, hold: null, risk: null,
      });
      const isLong = row.side === "买" || (row.side !== "卖" && signed.mv > 0);
      if (isLong) {
        line.long_mv += Math.max(signed.mv, 0);
        line.long_pnl += pnl;
      } else {
        line.short_mv += Math.abs(signed.mv);
        line.short_pnl += pnl;
      }
      line.products[signed.product] = (line.products[signed.product] || 0) + signed.mv;
      const account = String(row.account || "").trim();
      if (account) {
        const slot = line.accounts[account] || (line.accounts[account] = {
          account: account, pnl: 0, long_mv: 0, short_mv: 0, holdings: [],
        });
        slot.pnl += pnl;
        if (isLong) slot.long_mv += Math.max(signed.mv, 0);
        else slot.short_mv += Math.abs(signed.mv);
        slot.holdings.push({
          instrument: row.instrument, product: signed.product, side: row.side,
          lots: Number(row.volume) || 0, mv: signed.mv, pnl: pnl,
        });
      }
    });
    return Object.keys(found).map(function (key) {
      const line = found[key];
      line.direct = line.long_mv - line.short_mv;
      return line;
    });
  }

  function buildProductView(positions, limit) {
    const lines = collectProducts(positions);
    const rows = [];
    lines.forEach(function (line) {
      keptProducts(line).forEach(function (item) {
        rows.push({ prod: item[0], mv: item[1] });
      });
    });
    const weights = {};
    if (rows.length && model.ready) {
      const raw = marginalAbs(rows);
      const total = raw.reduce(function (sum, value) { return sum + value; }, 0);
      if (total > 0) rows.forEach(function (row, index) { weights[row.prod] = raw[index] / total * 100; });
    }
    const kept = lines.filter(function (line) {
      const products = keptProducts(line);
      if (model.ready) {
        line.corr = correlationNet(products, weights);
        line.hold = holdingVol(products);
        const sigma = model.sigma[line.code] || 0;
        line.market = sigma > 0 ? sigma * YEAR * 100 : null;
        line.risk = Object.keys(weights).length ? (weights[line.code] || 0) : null;
      }
      return !(Math.abs(line.long_mv) < 0.5 && Math.abs(line.short_mv) < 0.5 && Math.abs(line.long_pnl + line.short_pnl) < 0.5 && !line.risk);
    });
    kept.sort(function (a, b) {
      const ga = Math.abs(a.long_mv) + Math.abs(a.short_mv);
      const gb = Math.abs(b.long_mv) + Math.abs(b.short_mv);
      if (a.risk || b.risk) return (b.risk || 0) - (a.risk || 0) || gb - ga;
      return gb - ga;
    });
    if (limit) return kept.slice(0, limit);
    return kept;
  }

  function varPies(book) {
    const products = [];
    const sectors = {};
    if (!model.ready || !book || !book.length) return { products: products, sectors: [] };
    const weights = marginalAbs(book);
    const total = weights.reduce(function (sum, value) { return sum + value; }, 0);
    if (total <= 0) return { products: products, sectors: [] };
    book.forEach(function (row, index) {
      const weight = weights[index] / total * 100;
      if (weight <= 0) return;
      products.push([C.productLabel(row.prod), weight, row.prod]);
      const sector = sectorOf(row.prod);
      sectors[sector] = (sectors[sector] || 0) + weight;
    });
    return {
      products: products,
      sectors: Object.keys(sectors).map(function (name) { return [name, sectors[name]]; }),
    };
  }

  function mcrSnapshot(positions) {
    const book = liveBook(reportPositions(positions));
    if (!book.length || !model.ready) return null;
    const weights = marginalAbs(book);
    const product = {};
    const sector = {};
    let total = 0;
    book.forEach(function (row, index) {
      if (weights[index] < 1) return;
      product[row.prod] = (product[row.prod] || 0) + weights[index];
      const name = sectorOf(row.prod);
      sector[name] = (sector[name] || 0) + weights[index];
      total += weights[index];
    });
    if (total <= 0) return { product: {}, sector: {}, maxProduct: 0, maxSector: 0 };
    const sharesP = {};
    const sharesS = {};
    Object.keys(product).forEach(function (code) { sharesP[code] = Math.round(product[code] / total * 10000) / 100; });
    Object.keys(sector).forEach(function (name) { sharesS[name] = Math.round(sector[name] / total * 10000) / 100; });
    return {
      product: sharesP,
      sector: sharesS,
      maxProduct: Math.max.apply(null, Object.keys(sharesP).map(function (key) { return sharesP[key]; }).concat([0])),
      maxSector: Math.max.apply(null, Object.keys(sharesS).map(function (key) { return sharesS[key]; }).concat([0])),
    };
  }

  function usablePrice(value) {
    const number = Number(value);
    if (isFinite(number) && number >= 0.01 && number < 1e7) return number;
    return 0;
  }

  function optionKind(contract) {
    const text = String(contract || "").toUpperCase();
    if (/-P-|\dP\d/.test(text)) return "P";
    if (/-C-|\dC\d/.test(text)) return "C";
    return "?";
  }

  function optionMoney(side, lots, openPrice, last, mult) {
    const longLots = side === "买" ? lots : 0;
    const shortLots = side === "卖" ? lots : 0;
    const buy = longLots ? openPrice : 0;
    const sell = shortLots ? openPrice : 0;
    const cost = C.jsRound(buy * longLots * mult) + C.jsRound(-sell * shortLots * mult);
    if ((side !== "买" && side !== "卖") || !(last && mult && lots)) return { cost: cost, market: null, pnl: null };
    const signed = C.jsRound(last * lots * mult);
    const market = side === "买" ? signed : -signed;
    return { cost: cost, market: market, pnl: market - cost };
  }

  function packOpens(payload) {
    const grouped = {};
    const statement = String((payload && payload.date) || "").slice(0, 10);
    ((payload && payload.rows) || []).forEach(function (row) {
      const account = String(row.account || "").trim();
      const instrument = String(row.contract || "").trim();
      const hedge = String(row.hedgeType || "").trim();
      const longLots = Number(row.longLots) || 0;
      const shortLots = Number(row.shortLots) || 0;
      if ((longLots && shortLots) || (!longLots && !shortLots)) return;
      const side = longLots ? "买" : "卖";
      const lots = longLots || shortLots;
      const day = String(row.tradeDate || "").slice(0, 10);
      if (!day || !account || !instrument) return;
      const key = account + "|" + instrument + "|" + side + "|" + hedge;
      (grouped[key] || (grouped[key] = [])).push([day, lots]);
    });
    const book = {};
    Object.keys(grouped).forEach(function (key) {
      const parts = grouped[key];
      const dates = {};
      let volume = 0;
      parts.forEach(function (part) { dates[part[0]] = true; volume += part[1]; });
      const keys = Object.keys(dates);
      book[key] = { volume: volume, date: keys.length === 1 ? keys[0] : "", parts: parts };
    });
    return { book: book, asOf: statement };
  }

  function buildOptionRows(positions, fills, opens, tradingDay) {
    const grouped = {};
    (fills || []).forEach(function (fill) {
      if (!C.isOption(fill.instrument)) return;
      const key = [fill.account, fill.instrument, fill.side, fill.hedge || ""].join("|");
      (grouped[key] || (grouped[key] = [])).push(fill);
    });
    const rows = [];
    (positions || []).forEach(function (pos) {
      if (!C.isOption(pos.instrument)) return;
      const hedge = pos.hedge || "";
      const key = [pos.account, pos.instrument, pos.side, hedge].join("|");
      let matched = grouped[key] ? grouped[key].slice() : [];
      if (!matched.length && !hedge) {
        Object.keys(grouped).forEach(function (item) {
          const parts = item.split("|");
          if (parts[0] === pos.account && parts[1] === pos.instrument && parts[2] === pos.side) {
            matched = matched.concat(grouped[item]);
          }
        });
      }
      const volume = Number(pos.volume) || 0;
      let sources = [];
      let fallback = "";
      if (matched.length && matched.reduce(function (sum, item) { return sum + (Number(item.volume) || 0); }, 0) === volume) {
        sources = matched.slice().sort(function (a, b) {
          return String(a.open_date || "").localeCompare(String(b.open_date || "")) || String(a.trade_id || "").localeCompare(String(b.trade_id || ""));
        });
      } else {
        const hit = opens && opens[key];
        fallback = (hit && hit.date) || tradingDay || "";
        sources = [null];
      }
      const mult = Number(pos.mult) || 0;
      let last = usablePrice(pos.last_price);
      if (!last && mult && volume && pos.market_value) last = usablePrice(pos.market_value / volume / mult);
      sources.forEach(function (fill) {
        const openPrice = fill
          ? usablePrice(fill.open_price)
          : (usablePrice(pos.trade_avg) || usablePrice(pos.avg_price) || usablePrice(pos.day_avg));
        const lots = fill ? Number(fill.volume) || 0 : volume;
        const side = fill ? (fill.side || "") : (pos.side || "");
        const money = optionMoney(side, lots, openPrice, last, mult);
        const code = C.productOf(pos.instrument);
        rows.push({
          account: pos.account || "",
          contract: pos.instrument,
          product: code,
          product_name: C.PROD_NAMES[code] || "",
          long_lots: side === "买" ? lots : 0,
          buy_price: side === "买" ? openPrice : 0,
          short_lots: side === "卖" ? lots : 0,
          sell_price: side === "卖" ? openPrice : 0,
          last: last,
          prev_settle: fill ? Number(fill.pre_settle) || 0 : usablePrice(pos.pre_settle),
          hedge: fill ? (fill.hedge || hedge) : hedge,
          trade_date: fill ? String(fill.open_date || "").replace(/^(\d{4})(\d{2})(\d{2})$/, "$1-$2-$3") : fallback,
          margin: C.jsRound(fill ? Number(fill.margin) || 0 : Number(pos.margin) || 0),
          exchange: (fill && fill.exchange) || pos.exchange || "",
          multiplier: mult,
          cost: money.cost,
          market_value: money.market,
          floating_pnl: money.pnl,
          option_type: optionKind(pos.instrument),
        });
      });
    });
    return rows;
  }

  function ncdf(x) {
    return 0.5 * (1 + erf(x / Math.SQRT2));
  }

  function erf(x) {
    const sign = x < 0 ? -1 : 1;
    const ax = Math.abs(x);
    const t = 1 / (1 + 0.3275911 * ax);
    const y = 1 - (((((1.061405429 * t - 1.453152027) * t) + 1.421413741) * t - 0.284496736) * t + 0.254829592) * t * Math.exp(-ax * ax);
    return sign * y;
  }

  function npdf(x) {
    return Math.exp(-0.5 * x * x) / Math.sqrt(2 * Math.PI);
  }

  function parseOption(instrument) {
    const text = String(instrument || "").trim();
    let i = 0;
    while (i < text.length && /[A-Za-z]/.test(text[i])) i += 1;
    if (i < 1 || i > 3) return null;
    const product = text.slice(0, i);
    let month = "";
    while (i < text.length && /\d/.test(text[i])) { month += text[i]; i += 1; }
    if (month.length !== 3 && month.length !== 4) return null;
    const rest = text.slice(i);
    let cp = "";
    let strike = "";
    if (rest.length >= 2 && /[CPcp]/.test(rest[0]) && /^\d+$/.test(rest.slice(1))) {
      cp = rest[0]; strike = rest.slice(1);
    } else if (rest.length >= 4 && rest[0] === "-" && /[CPcp]/.test(rest[1]) && rest[2] === "-" && /^\d+$/.test(rest.slice(3))) {
      cp = rest[1]; strike = rest.slice(3);
    } else return null;
    const mapped = INDEX[product.toUpperCase()];
    return {
      product: mapped || product.toUpperCase(),
      underlying: (mapped || product) + month,
      cp: cp.toUpperCase(),
      strike: Number(strike),
    };
  }

  function yearFrac(expiry) {
    const text = String(expiry || "");
    if (text.length < 8) return 40 / 365;
    const year = Number(text.slice(0, 4));
    const month = Number(text.slice(4, 6));
    const day = Number(text.slice(6, 8));
    const exp = new Date(year, month - 1, day);
    const today = new Date();
    const days = Math.round((exp - new Date(today.getFullYear(), today.getMonth(), today.getDate())) / 86400000);
    if (days < 0) return 0;
    return Math.max(days, 0.5) / 365;
  }

  function blackPrice(future, strike, sigma, year, call) {
    if (future <= 0 || strike <= 0) return 0;
    if (year <= 0 || sigma <= 0) return call ? Math.max(future - strike, 0) : Math.max(strike - future, 0);
    const vol = sigma * Math.sqrt(year);
    if (vol < 1e-8) return call ? Math.max(future - strike, 0) : Math.max(strike - future, 0);
    const d1 = (Math.log(future / strike) + 0.5 * sigma * sigma * year) / vol;
    const d2 = d1 - vol;
    return call ? future * ncdf(d1) - strike * ncdf(d2) : strike * ncdf(-d2) - future * ncdf(-d1);
  }

  function impliedVol(future, strike, year, price, call) {
    if (future <= 0 || strike <= 0 || year <= 0 || price <= 0) return null;
    const intrinsic = call ? Math.max(future - strike, 0) : Math.max(strike - future, 0);
    const slack = Math.max(0.5, future * 1e-4);
    if (price < intrinsic - slack) return null;
    if (price <= intrinsic + slack) return 0;
    let lo = 1e-4;
    let hi = 3;
    if (blackPrice(future, strike, hi, year, call) < price) return null;
    for (let step = 0; step < 60; step++) {
      const mid = 0.5 * (lo + hi);
      if (blackPrice(future, strike, mid, year, call) > price) hi = mid;
      else lo = mid;
    }
    return 0.5 * (lo + hi);
  }

  function greeks(future, strike, sigma, year, call) {
    if (future <= 0 || strike <= 0 || year <= 0 || sigma <= 0) {
      const delta = call ? (future > strike ? 1 : future === strike ? 0.5 : 0) : (future < strike ? -1 : future === strike ? -0.5 : 0);
      return { delta: delta, gamma: 0, vega: 0, theta: 0 };
    }
    const vol = sigma * Math.sqrt(year);
    const d1 = (Math.log(future / strike) + 0.5 * sigma * sigma * year) / vol;
    const pdf = npdf(d1);
    return {
      delta: call ? ncdf(d1) : ncdf(d1) - 1,
      gamma: pdf / (future * sigma * Math.sqrt(year)),
      vega: future * pdf * Math.sqrt(year),
      theta: -future * pdf * sigma / (2 * Math.sqrt(year)),
    };
  }

  function futurePrice(positions, underlying) {
    const quotes = [];
    (positions || []).forEach(function (row) {
      if (String(row.instrument || "").toUpperCase() === String(underlying || "").toUpperCase() && Number(row.last_price) > 0) {
        quotes.push(Number(row.last_price));
      }
    });
    if (!quotes.length) return 0;
    quotes.sort(function (a, b) { return a - b; });
    return quotes[Math.floor(quotes.length / 2)];
  }

  function exposureBook(positions, account) {
    const rows = [];
    const totals = { delta: 0, gamma: 0, vega: 0, theta: 0 };
    (positions || []).forEach(function (pos) {
      if (account && pos.account !== account) return;
      const parsed = parseOption(pos.instrument);
      if (!parsed) return;
      const future = futurePrice(positions, parsed.underlying) || Number(pos.last_price) || 0;
      const year = yearFrac(pos.expiry);
      const last = usablePrice(pos.last_price);
      const call = parsed.cp === "C";
      const iv = impliedVol(future, parsed.strike, year, last, call) || 0.2;
      const greek = greeks(future, parsed.strike, iv, year, call);
      const sign = pos.side === "买" ? 1 : -1;
      const lots = Number(pos.volume) || 0;
      const mult = Number(pos.mult) || 0;
      const deltaYuan = sign * lots * mult * greek.delta * future * 0.01;
      const gammaYuan = sign * lots * mult * greek.gamma * future * future * 0.0001 / 2;
      const vegaYuan = sign * lots * mult * greek.vega * 0.01;
      const thetaYuan = sign * lots * mult * greek.theta / 365;
      totals.delta += deltaYuan;
      totals.gamma += gammaYuan;
      totals.vega += vegaYuan;
      totals.theta += thetaYuan;
      rows.push({
        account: pos.account,
        contract: pos.instrument,
        underlying: parsed.underlying,
        side: pos.side,
        lots: lots,
        strike: parsed.strike,
        last: last,
        iv: iv,
        delta: greek.delta * sign * lots,
        vega: vegaYuan,
        theta: thetaYuan,
        pnl: pos.trade_pnl,
        delta_yuan: deltaYuan,
        future: future,
        mult: mult,
      });
    });
    let premium = 0;
    let priced = 0;
    rows.forEach(function (row) {
      if (row.last) {
        priced += 1;
        const sign = row.side === "买" ? 1 : -1;
        premium += sign * row.lots * (Number(row.mult) || 0) * row.last;
      }
    });
    return {
      rows: rows,
      totals: totals,
      shock: {
        delta: totals.delta, gamma: totals.gamma, vega: totals.vega, theta: totals.theta,
        premium: premium, priced: priced, message: priced ? "" : "没有期权敞口",
      },
    };
  }

  function optionExpiry(book, future) {
    let pnl = 0;
    (book.options || []).forEach(function (leg) {
      if (!(leg.entry > 0) || !(leg.mult > 0) || !(leg.lots > 0) || !(leg.strike > 0)) return;
      const intrinsic = leg.cp === "C" ? Math.max(future - leg.strike, 0) : Math.max(leg.strike - future, 0);
      pnl += (intrinsic - leg.entry) * leg.sign * leg.lots * leg.mult;
    });
    return pnl;
  }

  function payoffPoints(book) {
    const strikes = (book.options || []).filter(function (leg) {
      return leg.strike > 0 && leg.entry > 0;
    }).map(function (leg) { return leg.strike; });
    if (!strikes.length) return [];
    let lo = Math.min.apply(null, strikes);
    let hi = Math.max.apply(null, strikes);
    const anchor = book.spot > 0 ? book.spot : 0.5 * (lo + hi);
    const body = optionExpiry(book, anchor);
    const step = Math.max((hi - lo) * 0.08, anchor * 0.012, 1);
    const limit = Math.max(anchor * 0.2, (hi - lo) * 1.4, step * 4);
    for (let n = 0; n < 28; n++) {
      const leftPnl = optionExpiry(book, lo);
      const rightPnl = optionExpiry(book, hi);
      const leftDone = body === 0 || leftPnl * body < 0 || lo < anchor - limit;
      const rightDone = body === 0 || rightPnl * body < 0 || hi > anchor + limit;
      if (leftDone && rightDone) break;
      if (!leftDone) lo -= step;
      if (!rightDone) hi += step;
    }
    const pad = Math.max((hi - lo) * 0.06, step);
    lo -= pad;
    hi += pad;
    const points = [];
    for (let i = 0; i <= 100; i++) {
      const price = lo + (hi - lo) * i / 100;
      points.push([price, optionExpiry(book, price)]);
    }
    strikes.forEach(function (strike) {
      if (strike > lo && strike < hi) points.push([strike, optionExpiry(book, strike)]);
    });
    if (book.spot > lo && book.spot < hi) points.push([book.spot, optionExpiry(book, book.spot)]);
    points.sort(function (a, b) { return a[0] - b[0]; });
    return points;
  }

  function exposureBooks(positions, account) {
    const piles = {};
    (positions || []).forEach(function (pos) {
      if (account && pos.account !== account) return;
      const parsed = parseOption(pos.instrument);
      const key = parsed ? parsed.underlying.toUpperCase() : String(pos.instrument || "").toUpperCase();
      if (!key) return;
      const slot = piles[key] || (piles[key] = { options: [], futures: [], product: parsed ? parsed.product : C.productOf(pos.instrument) });
      const lots = Number(pos.volume) || 0;
      const sign = pos.side === "买" ? 1 : -1;
      const entry = usablePrice(pos.trade_avg) || usablePrice(pos.avg_price) || usablePrice(pos.day_avg);
      const last = usablePrice(pos.last_price);
      const mult = Number(pos.mult) || 0;
      if (parsed) {
        slot.options.push({
          cp: parsed.cp, strike: parsed.strike, lots: lots, sign: sign,
          entry: entry, last: last, mult: mult, contract: pos.instrument,
        });
      } else if (!C.isOption(pos.instrument)) {
        slot.futures.push({
          lots: lots, sign: sign, entry: entry, last: last, mult: mult, contract: pos.instrument,
        });
      }
    });
    const books = [];
    Object.keys(piles).forEach(function (key) {
      const slot = piles[key];
      if (!slot.options.length) return;
      const own = slot.futures.filter(function (leg) { return leg.last > 0; });
      let spot = 0;
      if (own.length) {
        const lots = own.reduce(function (sum, leg) { return sum + leg.lots; }, 0);
        spot = lots ? own.reduce(function (sum, leg) { return sum + leg.last * leg.lots; }, 0) / lots : own[0].last;
      } else {
        spot = futurePrice(positions, key) || 0;
      }
      const name = C.PROD_NAMES[slot.product] || "";
      const book = {
        key: key,
        product: slot.product,
        underlying: key,
        spot: spot,
        options: slot.options,
        futures: slot.futures,
        title: (slot.product + " " + name).trim() + "  " + key,
        caption: spot > 0 ? ("标的 " + C.money2(spot)) : "标的价缺失",
      };
      book.points = payoffPoints(book);
      book.here = spot > 0 ? optionExpiry(book, spot) : 0;
      book.strikes = slot.options.map(function (leg) {
        return { strike: leg.strike, kind: leg.cp === "C" ? "call" : "put", text: (leg.cp === "C" ? "C" : "P") + " " + leg.strike };
      });
      books.push(book);
    });
    books.sort(function (a, b) { return a.underlying.localeCompare(b.underlying); });
    return books;
  }

  root.MomRisk = {
    model: model,
    fetchModel: fetchModel,
    loadModel: loadModel,
    liveBook: liveBook,
    liveAccounts: liveAccounts,
    portfolioVar: portfolioVar,
    componentVars: componentVars,
    positionRisk: positionRisk,
    ownComponentVars: ownComponentVars,
    shares: shares,
    reportPositions: reportPositions,
    buildSectorView: buildSectorView,
    buildProductView: buildProductView,
    mcrSnapshot: mcrSnapshot,
    varPies: varPies,
    packOpens: packOpens,
    buildOptionRows: buildOptionRows,
    parseOption: parseOption,
    exposureBook: exposureBook,
    exposureBooks: exposureBooks,
    optionExpiry: optionExpiry,
    SECTOR_ORDER: SECTOR_ORDER,
  };
})(window);
