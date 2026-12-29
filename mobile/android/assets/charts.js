/* Full desk charts. Same drawings as the desktop pages, not a top-N cut. */
(function (root) {
  const C = root.MomCore;
  const PIE = [
    "#5470c6", "#fb923c", "#fac858", "#73c0de", "#c2410c", "#fc8452",
    "#9a60b4", "#ea7ccc", "#48b0f1", "#f59e0b", "#f7a35c", "#a0d8ef",
    "#c9b4d4", "#7cb5ec", "#f4a460", "#e4d354", "#0284c7", "#b0c4de",
    "#7798bf", "#7dd3fc", "#facc15", "#ffb74d", "#67e8f9", "#ce93d8", "#80deea",
  ];
  const LONG_BAR = "#60a5fa";
  const SHORT_BAR = "#f87171";
  const LONG_COLOR = "#dc2626";
  const SHORT_COLOR = "#3b82f6";
  const CALL = "#5b8def";

  function css(name, fallback) {
    return getComputedStyle(document.body).getPropertyValue(name).trim() || fallback;
  }

  function palette() {
    return {
      panel: css("--panel", "#ffffff"),
      ink: css("--ink", "#1c2430"),
      muted: css("--muted", "#667085"),
      line: css("--line", "#e3e8ef"),
      up: css("--up", "#d92d20"),
      dn: css("--dn", "#079455"),
      gold: css("--gold", "#b54708"),
      teal: css("--teal", "#c81e1e"),
      field: css("--field", "#ffffff"),
    };
  }

  function setup(canvas, height) {
    const colors = palette();
    const width = Math.max(canvas.clientWidth || 320, 40);
    const tall = height || canvas.clientHeight || 180;
    const ratio = window.devicePixelRatio || 1;
    canvas.width = Math.floor(width * ratio);
    canvas.height = Math.floor(tall * ratio);
    canvas.style.height = tall + "px";
    const ctx = canvas.getContext("2d");
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    ctx.clearRect(0, 0, width, tall);
    ctx.fillStyle = colors.panel;
    ctx.fillRect(0, 0, width, tall);
    return { ctx: ctx, width: width, height: tall, colors: colors };
  }

  function ticks(low, high, count) {
    count = count || 4;
    if (high <= low) high = low + 1;
    const span = high - low;
    const raw = span / count;
    const mag = Math.pow(10, Math.floor(Math.log10(Math.max(raw, 1e-9))));
    let step = mag;
    [1, 2, 2.5, 5, 10].some(function (factor) {
      if (raw <= factor * mag) { step = factor * mag; return true; }
      return false;
    });
    const start = Math.floor(low / step) * step;
    const out = [];
    let value = start;
    let guard = 0;
    while (value <= high + step * 0.01 && guard < 12) {
      if (value >= low - step * 0.01) out.push(value);
      value += step;
      guard += 1;
    }
    return out.length ? out : [low, high];
  }

  function axisMoney(value) {
    if (Math.abs(value) >= 10000) {
      const scaled = value / 10000;
      const text = Math.abs(scaled) >= 10 || Math.abs(scaled - Math.round(scaled)) < 0.05
        ? scaled.toFixed(0) : scaled.toFixed(1);
      return text + "万";
    }
    return String(Math.round(value));
  }

  function empty(ctx, width, height, text, colors) {
    ctx.fillStyle = colors.muted;
    ctx.font = "12px Microsoft YaHei, sans-serif";
    ctx.textAlign = "center";
    ctx.fillText(text || "暂无", width / 2, height / 2);
    ctx.textAlign = "left";
  }

  function lineValue(point) {
    if (!point || point.y == null || !isFinite(point.y)) return null;
    return Number(point.y);
  }

  function drawLineInspect(canvas, box, spec, layout) {
    const index = canvas._inspectIndex;
    if (index == null || !layout || layout.pointsN < 1) return;
    const ctx = box.ctx;
    const colors = box.colors;
    const pad = layout.pad;
    const plotW = layout.plotW;
    const plotH = layout.plotH;
    const n = layout.pointsN;
    const at = Math.max(0, Math.min(n - 1, index));
    const x = pad.l + (n <= 1 ? 0 : at / (n - 1) * plotW);
    function yOf(value) { return pad.t + (1 - (value - layout.min) / (layout.max - layout.min)) * plotH; }
    ctx.strokeStyle = colors.muted;
    ctx.setLineDash([2, 3]);
    ctx.beginPath();
    ctx.moveTo(x, pad.t);
    ctx.lineTo(x, pad.t + plotH);
    ctx.stroke();
    ctx.setLineDash([]);
    const rows = [];
    (spec.series || []).forEach(function (item) {
      if (item.tip === false) return;
      const value = lineValue((item.points || [])[at]);
      if (value == null) return;
      if (spec.kind === "pct" && value <= 0.5) return;
      rows.push({ value: value, item: item });
    });
    rows.sort(function (a, b) { return b.value - a.value; });
    const shown = spec.kind === "pct" ? rows.slice(0, 12) : rows;
    shown.forEach(function (row) {
      ctx.fillStyle = row.item.color || colors.teal;
      ctx.beginPath();
      ctx.arc(x, yOf(row.value), 3.2, 0, Math.PI * 2);
      ctx.fill();
      ctx.strokeStyle = colors.panel;
      ctx.lineWidth = 1;
      ctx.stroke();
    });
    const axis = spec.axisLabels || [];
    const header = axis[at] != null ? String(axis[at]) : "";
    const digits = spec.kind === "pct" ? 2 : (spec.digits == null ? 1 : spec.digits);
    const lines = [header];
    shown.forEach(function (row) {
      const name = row.item.name || row.item.legendName || "";
      const text = spec.kind === "pct" ? row.value.toFixed(2) + "%" : row.value.toFixed(digits);
      lines.push(name + "  " + text);
    });
    if (lines.length === 1 && !header) return;
    ctx.font = "11px Microsoft YaHei, sans-serif";
    let textW = 0;
    lines.forEach(function (line) { textW = Math.max(textW, ctx.measureText(line).width); });
    const lineH = 15;
    const tipW = Math.min(box.width - 8, textW + 22);
    const tipH = lineH * lines.length + 8;
    let tipX = (canvas._inspectX == null ? x : canvas._inspectX) + 14;
    let tipY = (canvas._inspectY == null ? pad.t + 8 : canvas._inspectY) + 14;
    if (tipX + tipW > box.width - 4) tipX = (canvas._inspectX == null ? x : canvas._inspectX) - tipW - 14;
    if (tipY + tipH > box.height - 4) tipY = (canvas._inspectY == null ? pad.t + 8 : canvas._inspectY) - tipH - 14;
    tipX = Math.max(4, Math.min(tipX, box.width - tipW - 4));
    tipY = Math.max(4, Math.min(tipY, box.height - tipH - 4));
    ctx.fillStyle = colors.panel;
    ctx.strokeStyle = colors.line;
    ctx.globalAlpha = 0.96;
    ctx.fillRect(tipX, tipY, tipW, tipH);
    ctx.globalAlpha = 1;
    ctx.strokeRect(tipX, tipY, tipW, tipH);
    lines.forEach(function (line, row) {
      if (row === 0) {
        ctx.fillStyle = colors.muted;
        ctx.font = "11px Microsoft YaHei, sans-serif";
        ctx.fillText(line, tipX + 8, tipY + 14);
        return;
      }
      const item = shown[row - 1].item;
      ctx.fillStyle = item.color || colors.teal;
      ctx.fillRect(tipX + 8, tipY + 6 + row * lineH, 8, 3);
      ctx.fillStyle = colors.ink;
      ctx.font = "11px Microsoft YaHei, sans-serif";
      ctx.fillText(line, tipX + 20, tipY + 14 + row * lineH);
    });
  }

  function hideInspect(canvas) {
    if (!canvas || canvas._inspectIndex == null) return;
    canvas._inspectIndex = null;
    canvas._inspectX = null;
    canvas._inspectY = null;
    if (canvas._lineSpec) lines(canvas, canvas._lineSpec);
  }

  function bindInspect(canvas) {
    if (!canvas || canvas.getAttribute("data-inspect") === "1") return;
    canvas.setAttribute("data-inspect", "1");
    canvas.style.touchAction = "pan-y";
    function locate(event) {
      const layout = canvas._lineLayout;
      if (!layout || !layout.pointsN) return;
      const rect = canvas.getBoundingClientRect();
      const x = event.clientX - rect.left;
      const y = event.clientY - rect.top;
      const ratio = layout.pointsN <= 1 ? 0 : (x - layout.pad.l) / Math.max(layout.plotW, 1);
      const index = Math.max(0, Math.min(layout.pointsN - 1, Math.round(ratio * (layout.pointsN - 1))));
      canvas._inspectIndex = index;
      canvas._inspectX = x;
      canvas._inspectY = y;
      if (canvas._lineSpec) lines(canvas, canvas._lineSpec);
    }
    canvas.addEventListener("pointerdown", function (event) {
      if (event.pointerType === "mouse" && event.button !== 0) return;
      document.querySelectorAll("canvas[data-inspect='1']").forEach(function (other) {
        if (other !== canvas) hideInspect(other);
      });
      try { canvas.setPointerCapture(event.pointerId); } catch (exc) {}
      locate(event);
    });
    canvas.addEventListener("pointermove", function (event) {
      if (event.pointerType === "mouse" || canvas.hasPointerCapture(event.pointerId)) locate(event);
    });
    canvas.addEventListener("pointerup", function (event) {
      if (event.pointerType === "mouse") return;
      canvas._inspectX = null;
      canvas._inspectY = null;
      if (canvas._lineSpec) lines(canvas, canvas._lineSpec);
    });
    canvas.addEventListener("pointerleave", function (event) {
      if (event.pointerType === "mouse") hideInspect(canvas);
    });
  }

  const pieScroll = {};

  function pie(canvas, title, slices, options) {
    options = options || {};
    const rows = (slices || []).filter(function (item) { return item[1] > 0; })
      .sort(function (a, b) { return b[1] - a[1]; });
    const height = Math.max(canvas.clientHeight || 280, 280);
    const box = setup(canvas, height);
    const key = canvas.id || title;
    if (!canvas.getAttribute("data-pie-scroll")) {
      canvas.setAttribute("data-pie-scroll", "1");
      canvas.addEventListener("wheel", function (event) {
        pieScroll[key] = Math.max(0, (pieScroll[key] || 0) + event.deltaY);
        pie(canvas, canvas.getAttribute("data-pie-title") || title, JSON.parse(canvas.getAttribute("data-pie-slices") || "[]"), JSON.parse(canvas.getAttribute("data-pie-opt") || "{}"));
        event.preventDefault();
      }, { passive: false });
    }
    canvas.setAttribute("data-pie-title", title || "");
    canvas.setAttribute("data-pie-slices", JSON.stringify(slices || []));
    canvas.setAttribute("data-pie-opt", JSON.stringify(options || {}));
    const ctx = box.ctx;
    const colors = box.colors;
    ctx.fillStyle = colors.ink;
    ctx.font = "bold 12px Microsoft YaHei, sans-serif";
    ctx.fillText(title || "", 10, 18);
    if (!rows.length) {
      empty(ctx, box.width, box.height, "暂无", colors);
      return;
    }
    const total = rows.reduce(function (sum, item) { return sum + item[1]; }, 0);
    const top = 30;
    const legendX = Math.max(box.width * 0.52, 150);
    let radius = Math.min((legendX - 24) / 2, (box.height - top - 16) / 2, 120);
    radius = Math.max(radius, 36);
    const cx = 16 + radius;
    const cy = top + (box.height - top) / 2;
    let angle = -Math.PI / 2;
    rows.forEach(function (item, index) {
      const extent = Math.PI * 2 * item[1] / total;
      const color = item[0] === options.override ? (options.overrideColor || "#ef4444") : PIE[index % PIE.length];
      ctx.beginPath();
      ctx.moveTo(cx, cy);
      ctx.arc(cx, cy, radius, angle, angle + extent);
      ctx.closePath();
      ctx.fillStyle = color;
      ctx.fill();
      angle += extent;
    });
    const rowH = 18;
    const legendH = box.height - top - 8;
    const blockH = rows.length * rowH;
    let legendTop = top;
    let scroll = 0;
    if (blockH <= legendH) {
      legendTop = top + (legendH - blockH) / 2;
      pieScroll[key] = 0;
    } else {
      const maxScroll = blockH - legendH;
      pieScroll[key] = Math.min(Math.max(pieScroll[key] || 0, 0), maxScroll);
      scroll = pieScroll[key];
    }
    rows.forEach(function (item, index) {
      const y = legendTop + index * rowH - scroll;
      if (y < legendTop - rowH || y > box.height - 8) return;
      const color = item[0] === options.override ? (options.overrideColor || "#ef4444") : PIE[index % PIE.length];
      ctx.fillStyle = color;
      ctx.beginPath();
      ctx.arc(legendX + 5, y + 8, 4.5, 0, Math.PI * 2);
      ctx.fill();
      ctx.fillStyle = colors.ink;
      ctx.font = "11px Microsoft YaHei, sans-serif";
      ctx.fillText(item[0] + ", " + (item[1] / total * 100).toFixed(2) + "%", legendX + 14, y + 12);
    });
  }

  function sandboxBars(canvas, rows, options) {
    options = options || {};
    const account = options.mode === "account";
    const rowH = 32;
    const height = Math.max(48, (rows || []).length * rowH + 8);
    const box = setup(canvas, height);
    const ctx = box.ctx;
    const colors = box.colors;
    if (!rows || !rows.length) {
      empty(ctx, box.width, box.height, options.empty || "暂无期货持仓", colors);
      return;
    }
    const nameW = account ? 92 : 78;
    const numW = account ? 108 : 118;
    const barLeft = nameW;
    const barRight = Math.max(barLeft + 40, box.width - numW);
    const scale = options.scale || Math.max.apply(null, rows.map(function (row) {
      return account ? Math.abs(row.margin || 0) : Math.abs(row.mv || 0);
    }).concat([1]));
    rows.forEach(function (row, index) {
      const top = 4 + index * rowH;
      const mid = top + rowH / 2;
      ctx.fillStyle = index % 2 ? colors.field : colors.panel;
      ctx.fillRect(0, top, box.width, rowH);
      ctx.fillStyle = colors.muted;
      ctx.font = "10px Microsoft YaHei, sans-serif";
      ctx.fillText(String(index + 1).padStart(2, "0"), 4, mid + 4);
      ctx.fillStyle = colors.ink;
      ctx.font = "bold 12px Microsoft YaHei, sans-serif";
      const label = account ? row.account : (row.label || row.prod);
      ctx.fillText(label, 22, mid + 4);
      if (barRight - barLeft < 8) return;
      if (account) {
        const width = barRight - barLeft;
        const scaled = (row.margin || 0) * (row.mult || 1);
        const length = Math.min(scaled / (scale * 3), 1) * width;
        ctx.fillStyle = colors.line;
        ctx.fillRect(barLeft, mid - 4, width, 8);
        if (length > 0) {
          ctx.fillStyle = LONG_BAR;
          ctx.fillRect(barLeft, mid - 4, length, 8);
        }
        const mark = barLeft + width / 3;
        ctx.strokeStyle = colors.muted;
        ctx.beginPath();
        ctx.moveTo(mark, mid - 12);
        ctx.lineTo(mark, mid + 12);
        ctx.stroke();
        ctx.fillStyle = colors.ink;
        ctx.font = "11px Microsoft YaHei, sans-serif";
        ctx.textAlign = "right";
        ctx.fillText(C.money(row.margin), box.width - 6, mid + 4);
        ctx.textAlign = "left";
      } else {
        const half = (barRight - barLeft) * 0.47;
        const center = barLeft + (barRight - barLeft) / 2;
        const length = scale ? Math.min(Math.abs(row.mv) / scale, 1) * half : 0;
        ctx.strokeStyle = colors.muted;
        ctx.beginPath();
        ctx.moveTo(center, mid - 12);
        ctx.lineTo(center, mid + 12);
        ctx.stroke();
        if (row.mv > 0 && length > 0) {
          ctx.fillStyle = LONG_BAR;
          ctx.fillRect(center, mid - 4, length, 8);
        } else if (row.mv < 0 && length > 0) {
          ctx.fillStyle = SHORT_BAR;
          ctx.fillRect(center - length, mid - 4, length, 8);
        }
        ctx.fillStyle = row.mv > 0 ? LONG_BAR : row.mv < 0 ? SHORT_BAR : colors.muted;
        ctx.font = "11px Microsoft YaHei, sans-serif";
        ctx.textAlign = "right";
        ctx.fillText(C.money(row.mv), box.width - 6, mid + 4);
        ctx.textAlign = "left";
      }
    });
  }

  function vBars(canvas, spec) {
    spec = spec || {};
    const categories = spec.categories || [];
    const series = spec.series || [];
    const count = categories.length;
    const signed = !!spec.signed;
    const height = spec.height || Math.max(canvas.clientHeight || 220, 220);
    const box = setup(canvas, height);
    const ctx = box.ctx;
    const colors = box.colors;
    const legend = spec.legend || [];
    let legendW = 0;
    if (legend.length) {
      ctx.font = "11px Microsoft YaHei, sans-serif";
      legend.forEach(function (item) {
        legendW += 14 + ctx.measureText(item[0]).width + 12;
      });
    }
    let titleW = 0;
    if (spec.title) {
      ctx.font = "bold 12px Microsoft YaHei, sans-serif";
      titleW = ctx.measureText(spec.title).width;
    }
    const legendBesideTitle = !!(spec.title && legend.length && 8 + titleW + 24 + legendW <= box.width - 8);
    const legendBelowTitle = !!(legend.length && (!spec.title || !legendBesideTitle));
    const headerBottom = legendBelowTitle ? (spec.title ? 40 : 22) : (spec.title || legend.length ? 22 : 6);
    if (spec.title) {
      ctx.fillStyle = colors.ink;
      ctx.font = "bold 12px Microsoft YaHei, sans-serif";
      ctx.fillText(spec.title, 8, 16);
    }
    if (!count || !series.length) {
      empty(ctx, box.width, box.height, spec.empty || "暂无", colors);
      return;
    }
    const values = [];
    series.forEach(function (item) {
      (item.values || []).forEach(function (value) { values.push(Number(value) || 0); });
    });
    let low = signed ? Math.min(0, Math.min.apply(null, values)) : 0;
    let high = Math.max(0, Math.max.apply(null, values.concat([0])));
    const dataHigh = high;
    const span = high - low || 1;
    const left = 46;
    const right = 8;
    const showLabels = count <= 12;
    const labelLines = showLabels ? Math.max(series.length, 1) : 0;
    const labelNeed = labelLines * 12 + 6;
    const top = headerBottom + 8;
    const longest = categories.reduce(function (best, text) { return Math.max(best, String(text).length); }, 0);
    const bottom = longest > 4 ? 58 : 36;
    const plotW = Math.max(box.width - left - right, 1);
    const plotH = Math.max(box.height - top - bottom, 1);
    const room = Math.max(plotH - labelNeed, 1);
    high += Math.max(span * 0.16, labelNeed * Math.max(dataHigh - low, span) / room);
    if (low < 0) low -= Math.max(span * 0.16, labelNeed * Math.max(0 - low, span) / room);
    const slot = plotW / count;
    function yOf(value) { return top + (high - value) / (high - low) * plotH; }
    ticks(low, high).forEach(function (tick) {
      const y = yOf(tick);
      ctx.strokeStyle = colors.line;
      ctx.setLineDash(Math.abs(tick) < 1e-6 ? [] : [3, 3]);
      ctx.beginPath();
      ctx.moveTo(left, y);
      ctx.lineTo(box.width - right, y);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.fillStyle = colors.muted;
      ctx.font = "10px Microsoft YaHei, sans-serif";
      ctx.textAlign = "right";
      ctx.fillText(spec.axis ? spec.axis(tick) : axisMoney(tick), left - 4, y + 3);
      ctx.textAlign = "left";
    });
    const groups = series.length;
    const barW = Math.min(22, Math.max(slot * 0.7 / groups, 2));
    const zero = yOf(0);
    const labelJobs = [];
    categories.forEach(function (label, index) {
      const center = left + slot * (index + 0.5);
      series.forEach(function (item, seriesIndex) {
        const value = Number((item.values || [])[index]) || 0;
        const offset = (seriesIndex - (groups - 1) / 2) * (barW + 2);
        const x = center + offset;
        const tip = yOf(value);
        let color = item.color;
        if (Array.isArray(color)) color = color[index];
        if (!color) color = value > 0 ? colors.up : value < 0 ? colors.dn : colors.muted;
        ctx.fillStyle = color;
        ctx.fillRect(x - barW / 2, Math.min(zero, tip), barW, Math.max(Math.abs(tip - zero), 1));
        if (showLabels && value) {
          const text = item.labels ? item.labels[index] : (spec.axis ? spec.axis(value) : axisMoney(value));
          labelJobs.push({ x: x, tip: tip, value: value, text: String(text || "") });
        }
      });
      ctx.save();
      ctx.fillStyle = colors.muted;
      ctx.font = "10px Microsoft YaHei, sans-serif";
      ctx.translate(center, top + plotH + 8);
      ctx.rotate(longest > 4 ? -Math.PI / 3 : 0);
      ctx.textAlign = longest > 4 ? "right" : "center";
      ctx.fillText(String(label), 0, longest > 4 ? 0 : 10);
      ctx.restore();
    });
    if (labelJobs.length) {
      ctx.fillStyle = colors.ink;
      ctx.font = "10px Microsoft YaHei, sans-serif";
      ctx.textAlign = "center";
      const placed = [];
      labelJobs.sort(function (a, b) {
        const ay = a.value > 0 ? a.tip : -a.tip;
        const by = b.value > 0 ? b.tip : -b.tip;
        return ay - by;
      });
      labelJobs.forEach(function (job) {
        const width = ctx.measureText(job.text).width;
        let x = job.x;
        let y = job.value > 0 ? job.tip - 4 : job.tip + 12;
        const hits = function () {
          return placed.some(function (box) {
            return Math.abs(box.x - x) < (box.w + width) / 2 + 2 && Math.abs(box.y - y) < 11;
          });
        };
        let guard = 0;
        while (hits() && guard < 8) {
          y += job.value > 0 ? -12 : 12;
          guard += 1;
        }
        if (job.value > 0 && y < headerBottom + 11) y = headerBottom + 11;
        if (job.value < 0 && y > top + plotH - 2) y = top + plotH - 2;
        guard = 0;
        while (hits() && guard < 6) {
          x += job.x >= left + plotW / 2 ? -6 : 6;
          guard += 1;
        }
        ctx.fillText(job.text, x, y);
        placed.push({ x: x, y: y, w: width });
      });
      ctx.textAlign = "left";
    }
    if (legend.length) {
      let x = legendBesideTitle ? box.width - 8 - legendW : (legendBelowTitle && spec.title ? 8 : left);
      const y = legendBelowTitle && spec.title ? 26 : 8;
      legend.forEach(function (item) {
        ctx.fillStyle = item[1];
        ctx.fillRect(x, y, 10, 10);
        ctx.fillStyle = colors.ink;
        ctx.font = "11px Microsoft YaHei, sans-serif";
        ctx.fillText(item[0], x + 14, y + 9);
        x += 14 + ctx.measureText(item[0]).width + 12;
      });
    }
  }

  function lines(canvas, spec) {
    spec = spec || {};
    canvas._lineSpec = spec;
    const series = spec.series || [];
    const height = spec.height || canvas.clientHeight || 220;
    const box = setup(canvas, height);
    const ctx = box.ctx;
    const colors = box.colors;
    if (spec.title) {
      ctx.fillStyle = colors.ink;
      ctx.font = "bold 12px Microsoft YaHei, sans-serif";
      ctx.fillText(spec.title, 8, 16);
    }
    const legendRows = series.filter(function (item) { return item.legend !== false; });
    const legendH = legendRows.length ? Math.min(48, 16 + Math.ceil(legendRows.length / 4) * 14) : 0;
    let min = Infinity;
    let max = -Infinity;
    let count = 0;
    let pointsN = 0;
    series.forEach(function (item) {
      (item.points || []).forEach(function (point) {
        if (point.y == null || !isFinite(point.y)) return;
        min = Math.min(min, point.y);
        max = Math.max(max, point.y);
        count += 1;
      });
      pointsN = Math.max(pointsN, (item.points || []).length);
    });
    if (!count) {
      canvas._lineLayout = null;
      empty(ctx, box.width, box.height, spec.empty || "还没有曲线", colors);
      return;
    }
    if (min === max) { min -= 1; max += 1; }
    const span = max - min;
    min -= span * 0.08;
    max += span * 0.08;
    if (spec.includeZero) {
      min = Math.min(min, 0);
      max = Math.max(max, 0);
    }
    const pad = { l: 48, r: 10, t: (spec.title ? 24 : 10) + legendH, b: 28 };
    const plotW = box.width - pad.l - pad.r;
    const plotH = box.height - pad.t - pad.b;
    function xOf(index, n) { return pad.l + (n <= 1 ? 0 : index / (n - 1) * plotW); }
    function yOf(value) { return pad.t + (1 - (value - min) / (max - min)) * plotH; }
    ticks(min, max).forEach(function (tick) {
      const y = yOf(tick);
      ctx.strokeStyle = colors.line;
      ctx.setLineDash(Math.abs(tick) < 1e-9 ? [] : [3, 3]);
      ctx.beginPath();
      ctx.moveTo(pad.l, y);
      ctx.lineTo(pad.l + plotW, y);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.fillStyle = colors.muted;
      ctx.font = "10px Microsoft YaHei, sans-serif";
      ctx.textAlign = "right";
      const digits = spec.digits == null ? 1 : spec.digits;
      ctx.fillText(spec.axis ? spec.axis(tick) : tick.toFixed(digits), pad.l - 4, y + 3);
      ctx.textAlign = "left";
    });
    if (spec.fill && series.length) {
      const first = series[0].points || [];
      if (first.length > 1) {
        ctx.beginPath();
        first.forEach(function (point, index) {
          const x = xOf(index, first.length);
          const y = yOf(point.y || 0);
          if (index === 0) ctx.moveTo(x, y);
          else ctx.lineTo(x, y);
        });
        ctx.lineTo(xOf(first.length - 1, first.length), yOf(0));
        ctx.lineTo(xOf(0, first.length), yOf(0));
        ctx.closePath();
        ctx.fillStyle = spec.fill;
        ctx.globalAlpha = 0.16;
        ctx.fill();
        ctx.globalAlpha = 1;
      }
    }
    series.forEach(function (item) {
      const points = item.points || [];
      if (points.length < 1) return;
      ctx.strokeStyle = item.color || colors.teal;
      ctx.lineWidth = item.width || 1.6;
      ctx.setLineDash(item.dash || []);
      ctx.beginPath();
      let started = false;
      points.forEach(function (point, index) {
        if (point.y == null || !isFinite(point.y)) { started = false; return; }
        const x = xOf(index, points.length);
        const y = yOf(point.y);
        if (!started) { ctx.moveTo(x, y); started = true; }
        else ctx.lineTo(x, y);
      });
      ctx.stroke();
      ctx.setLineDash([]);
      if (item.dot !== false && points.length) {
        const last = points[points.length - 1];
        if (last && last.y != null && isFinite(last.y)) {
          ctx.fillStyle = item.color || colors.teal;
          ctx.beginPath();
          ctx.arc(xOf(points.length - 1, points.length), yOf(last.y), 2.4, 0, Math.PI * 2);
          ctx.fill();
        }
      }
    });
    const axis = spec.axisLabels || [];
    if (axis.length) {
      ctx.fillStyle = colors.muted;
      ctx.font = "10px Microsoft YaHei, sans-serif";
      const step = Math.max(1, Math.ceil(axis.length / 5));
      axis.forEach(function (label, index) {
        if (index % step && index !== axis.length - 1) return;
        const x = xOf(index, axis.length);
        ctx.textAlign = index === 0 ? "left" : index === axis.length - 1 ? "right" : "center";
        ctx.fillText(String(label).slice(-8), x, box.height - 8);
      });
      ctx.textAlign = "left";
    }
    let lx = 8;
    let ly = spec.title ? 30 : 14;
    legendRows.forEach(function (item) {
      const name = item.legendName || item.name || "";
      ctx.fillStyle = item.color || colors.teal;
      ctx.fillRect(lx, ly - 8, 10, 3);
      ctx.fillStyle = colors.ink;
      ctx.font = "10px Microsoft YaHei, sans-serif";
      ctx.fillText(name, lx + 14, ly);
      lx += 18 + ctx.measureText(name).width + 10;
      if (lx > box.width - 80) { lx = 8; ly += 14; }
    });
    canvas._lineLayout = { pad: pad, plotW: plotW, plotH: plotH, pointsN: pointsN, min: min, max: max };
    if (spec.cursor != null && pointsN > 1) {
      const ratio = spec.cursor <= 1 ? spec.cursor : spec.cursor / (pointsN - 1);
      const x = pad.l + Math.max(0, Math.min(1, ratio)) * plotW;
      ctx.strokeStyle = colors.muted;
      ctx.setLineDash([2, 3]);
      ctx.beginPath();
      ctx.moveTo(x, pad.t);
      ctx.lineTo(x, pad.t + plotH);
      ctx.stroke();
      ctx.setLineDash([]);
    }
    if (spec.inspect) drawLineInspect(canvas, box, spec, canvas._lineLayout);
  }

  function payoff(canvas, book) {
    const height = Math.max(canvas.clientHeight || 280, 280);
    const box = setup(canvas, height);
    const ctx = box.ctx;
    const colors = box.colors;
    if (!book) {
      empty(ctx, box.width, box.height, "点一行看这份合约的到期形状", colors);
      return;
    }
    ctx.fillStyle = colors.ink;
    ctx.font = "bold 12px Microsoft YaHei, sans-serif";
    ctx.textAlign = "center";
    ctx.fillText(book.title || "", box.width / 2, 16);
    ctx.fillStyle = colors.muted;
    ctx.font = "11px Microsoft YaHei, sans-serif";
    ctx.fillText(book.caption || "", box.width / 2, 32);
    ctx.textAlign = "left";
    const points = book.points || [];
    if (!points.length) {
      empty(ctx, box.width, box.height, "没有开仓价，画不出到期盈亏", colors);
      return;
    }
    const xs = points.map(function (item) { return item[0]; });
    const ys = points.map(function (item) { return item[1]; });
    let low = Math.min(0, Math.min.apply(null, ys));
    let high = Math.max(0, Math.max.apply(null, ys));
    const span = high - low || 1;
    low -= span * 0.12;
    high += span * 0.16;
    const xLo = xs[0];
    const xHi = xs[xs.length - 1];
    const left = 56;
    const right = 12;
    const top = 52;
    const bottom = 28;
    const plotW = box.width - left - right;
    const plotH = box.height - top - bottom;
    function xOf(value) { return left + (value - xLo) / (xHi - xLo || 1) * plotW; }
    function yOf(value) { return top + (high - value) / (high - low) * plotH; }
    for (let i = 0; i < points.length - 1; i++) {
      const gain = (points[i][1] + points[i + 1][1]) / 2 >= 0;
      ctx.fillStyle = gain ? "rgba(217,45,32,0.08)" : "rgba(7,148,85,0.08)";
      ctx.fillRect(xOf(points[i][0]), top, Math.max(xOf(points[i + 1][0]) - xOf(points[i][0]), 1), plotH);
    }
    const zero = yOf(0);
    ctx.strokeStyle = colors.line;
    ctx.beginPath();
    ctx.moveTo(left, zero);
    ctx.lineTo(box.width - right, zero);
    ctx.stroke();
    if (book.spot > 0 && book.spot >= xLo && book.spot <= xHi) {
      ctx.strokeStyle = colors.muted;
      ctx.setLineDash([2, 3]);
      ctx.beginPath();
      ctx.moveTo(xOf(book.spot), top);
      ctx.lineTo(xOf(book.spot), top + plotH);
      ctx.stroke();
      ctx.setLineDash([]);
    }
    (book.strikes || []).forEach(function (mark) {
      if (mark.strike < xLo || mark.strike > xHi) return;
      ctx.strokeStyle = mark.kind === "call" ? CALL : colors.gold;
      ctx.setLineDash([3, 3]);
      ctx.beginPath();
      ctx.moveTo(xOf(mark.strike), top);
      ctx.lineTo(xOf(mark.strike), top + plotH);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.fillStyle = mark.kind === "call" ? CALL : colors.gold;
      ctx.font = "10px Microsoft YaHei, sans-serif";
      ctx.textAlign = "center";
      ctx.fillText(mark.text, xOf(mark.strike), top + 10);
      ctx.textAlign = "left";
    });
    ctx.strokeStyle = colors.teal;
    ctx.lineWidth = 2;
    ctx.beginPath();
    points.forEach(function (item, index) {
      if (index === 0) ctx.moveTo(xOf(item[0]), yOf(item[1]));
      else ctx.lineTo(xOf(item[0]), yOf(item[1]));
    });
    ctx.stroke();
    ctx.lineWidth = 1;
    if (book.spot > 0 && book.spot >= xLo && book.spot <= xHi) {
      const here = book.here;
      ctx.fillStyle = colors.up;
      ctx.beginPath();
      ctx.arc(xOf(book.spot), yOf(here), 4, 0, Math.PI * 2);
      ctx.fill();
      ctx.font = "11px Microsoft YaHei, sans-serif";
      ctx.fillText("现在若到期 " + C.money(here), xOf(book.spot) + 8, yOf(here) - 8);
    }
    ticks(low, high).forEach(function (tick) {
      ctx.fillStyle = colors.muted;
      ctx.font = "10px Microsoft YaHei, sans-serif";
      ctx.textAlign = "right";
      ctx.fillText(axisMoney(tick), left - 4, yOf(tick) + 3);
      ctx.textAlign = "left";
    });
    ticks(xLo, xHi).forEach(function (tick) {
      ctx.fillStyle = colors.muted;
      ctx.font = "10px Microsoft YaHei, sans-serif";
      ctx.textAlign = "center";
      ctx.fillText(String(Math.round(tick)), xOf(tick), top + plotH + 14);
      ctx.textAlign = "left";
    });
    ctx.fillStyle = colors.muted;
    ctx.font = "11px Microsoft YaHei, sans-serif";
    ctx.textAlign = "center";
    ctx.fillText("期货价格", box.width / 2, box.height - 6);
    ctx.textAlign = "left";
  }

  function greeks(canvas, shock, scope) {
    const height = Math.max(canvas.clientHeight || 228, 228);
    const box = setup(canvas, height);
    const ctx = box.ctx;
    const colors = box.colors;
    ctx.fillStyle = colors.ink;
    ctx.font = "bold 12px Microsoft YaHei, sans-serif";
    ctx.textAlign = "center";
    ctx.fillText("期权四项，不含期货", box.width / 2, 16);
    ctx.textAlign = "left";
    if (!shock || !shock.priced) {
      empty(ctx, box.width, box.height, shock && shock.message ? shock.message : "没有期权敞口", colors);
      return;
    }
    if (scope) {
      ctx.fillStyle = colors.muted;
      ctx.font = "11px Microsoft YaHei, sans-serif";
      ctx.textAlign = "center";
      ctx.fillText(scope, box.width / 2, 32);
      ctx.textAlign = "left";
    }
    const rows = [
      ["Delta", "涨 1%", shock.delta],
      ["Theta", "过 1 日", shock.theta],
      ["Vega", "升 1 点", shock.vega],
      ["Gamma", "曲率", shock.gamma],
    ];
    const values = rows.map(function (item) { return item[2]; });
    let low = Math.min(0, Math.min.apply(null, values));
    let high = Math.max(0, Math.max.apply(null, values));
    const premium = shock.premium;
    const largest = Math.max.apply(null, values.map(Math.abs).concat([1]));
    const showPremium = premium != null && Math.abs(premium) <= largest * 2.5 && Math.abs(premium) >= 1;
    if (showPremium) {
      low = Math.min(low, premium);
      high = Math.max(high, premium);
    }
    if (high - low < 1e-6) { low = -1; high = 1; }
    const span = high - low;
    low -= span * 0.08;
    high += span * 0.08;
    const labelW = 88;
    const left = labelW + 8;
    const right = box.width - 72;
    const top = 48;
    const bottom = box.height - 36;
    const plotW = Math.max(right - left, 1);
    const plotH = Math.max(bottom - top, 1);
    function xOf(value) { return left + (value - low) / (high - low) * plotW; }
    const zero = xOf(0);
    ticks(low, high).forEach(function (tick) {
      if (Math.abs(tick) < 1e-6) return;
      ctx.strokeStyle = colors.line;
      ctx.setLineDash([2, 4]);
      ctx.beginPath();
      ctx.moveTo(xOf(tick), top);
      ctx.lineTo(xOf(tick), bottom);
      ctx.stroke();
      ctx.setLineDash([]);
    });
    if (showPremium) {
      ctx.strokeStyle = colors.gold;
      ctx.setLineDash([4, 3]);
      ctx.beginPath();
      ctx.moveTo(xOf(premium), top);
      ctx.lineTo(xOf(premium), bottom);
      ctx.stroke();
      ctx.setLineDash([]);
    }
    ctx.strokeStyle = colors.ink;
    ctx.beginPath();
    ctx.moveTo(zero, top);
    ctx.lineTo(zero, bottom);
    ctx.stroke();
    const rowH = plotH / 4;
    rows.forEach(function (item, index) {
      const value = item[2];
      const mid = top + rowH * (index + 0.5);
      ctx.fillStyle = colors.ink;
      ctx.font = "bold 12px Microsoft YaHei, sans-serif";
      ctx.fillText(item[0], 8, mid - 4);
      ctx.fillStyle = colors.muted;
      ctx.font = "10px Microsoft YaHei, sans-serif";
      ctx.fillText(item[1], 8, mid + 12);
      if (Math.abs(value) >= 0.5) {
        const color = value > 0 ? colors.up : colors.dn;
        const tip = xOf(value);
        ctx.fillStyle = color;
        ctx.fillRect(Math.min(zero, tip), mid - 7, Math.abs(tip - zero), 14);
        ctx.font = "11px Microsoft YaHei, sans-serif";
        ctx.fillText(C.money(value), value >= 0 ? tip + 4 : Math.max(tip - 64, left), mid + 4);
      }
    });
    ticks(low, high).forEach(function (tick) {
      ctx.fillStyle = colors.muted;
      ctx.font = "10px Microsoft YaHei, sans-serif";
      ctx.textAlign = "center";
      ctx.fillText(axisMoney(tick), xOf(tick), bottom + 14);
      ctx.textAlign = "left";
    });
    if (showPremium) {
      ctx.fillStyle = colors.gold;
      ctx.font = "10px Microsoft YaHei, sans-serif";
      ctx.textAlign = "center";
      ctx.fillText("权利金", xOf(premium), bottom + 14);
      ctx.textAlign = "left";
    }
    ctx.fillStyle = colors.muted;
    ctx.font = "11px Microsoft YaHei, sans-serif";
    ctx.textAlign = "center";
    ctx.fillText("元     左是亏，右是赚", box.width / 2, box.height - 8);
    ctx.textAlign = "left";
  }

  root.MomCharts = {
    pie: pie,
    sandboxBars: sandboxBars,
    vBars: vBars,
    lines: lines,
    bindInspect: bindInspect,
    hideInspect: hideInspect,
    payoff: payoff,
    greeks: greeks,
    LONG_COLOR: LONG_COLOR,
    SHORT_COLOR: SHORT_COLOR,
    LONG_BAR: LONG_BAR,
    SHORT_BAR: SHORT_BAR,
  };
})(window);
