async function fetchJson(path, fallback) {
  try {
    const resp = await fetch(`${path}?t=${Date.now()}`);
    if (!resp.ok) return fallback;
    return await resp.json();
  } catch {
    return fallback;
  }
}

function fmtNum(v, digits = 2) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "-";
  return Number(v).toLocaleString("zh-TW", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

function fmtSignedUsdt(v) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "-";
  const n = Number(v);
  const sign = n > 0 ? "+" : "";
  return `${sign}${fmtNum(n, 2)} USDT`;
}

function fmtPrice(v) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "-";
  const n = Number(v);
  if (n === 0) return "0";
  const abs = Math.abs(n);
  let decimals;
  if (abs >= 1000) decimals = 2;
  else if (abs >= 1) decimals = 4;
  else {
    const exp = Math.floor(Math.log10(abs));
    decimals = Math.min(12, Math.max(4, 4 - 1 - exp));
  }
  const fixed = n.toFixed(decimals);
  return fixed.includes(".") ? fixed.replace(/\.?0+$/, "") : fixed;
}

function pnlClass(v) {
  const n = Number(v);
  if (n > 0) return "pos";
  if (n < 0) return "neg";
  return "";
}

function dirText(side) {
  if (side === "long") return '<span class="pos">做多</span>';
  if (side === "short") return '<span class="neg">做空</span>';
  if (side === "spot") return '<span class="accent">現貨多</span>';
  if (side === "carry") return '<span class="purple">期現套利</span>';
  return side || "-";
}

function shortTimeLabel(pt) {
  if (pt.time_short_tpe) return pt.time_short_tpe;
  const full = pt.time_tpe || "";
  const m = full.match(/^\d{4}-(\d{2})-(\d{2})\s+(\d{2}:\d{2})/);
  return m ? `${m[1]}/${m[2]} ${m[3]}` : full;
}

function computeTwrValues(points) {
  if (!points || !points.length) return [];
  const base = Number(points[0].adjusted_equity ?? points[0].equity ?? 1);
  return points.map((p) => {
    if (p.twr_pct !== undefined && p.twr_pct !== null) return Number(p.twr_pct);
    const adj = Number(p.adjusted_equity ?? p.equity ?? base);
    return base > 0 ? ((adj - base) / base) * 100 : 0;
  });
}

function chooseTickIndices(count, maxTicks = 5) {
  if (count <= 1) return [0];
  if (count <= maxTicks) return Array.from({ length: count }, (_, i) => i);
  const indices = [];
  for (let i = 0; i < maxTicks; i++) {
    indices.push(Math.round((i * (count - 1)) / (maxTicks - 1)));
  }
  return Array.from(new Set(indices));
}

function attachChartInteraction(canvas, tooltipEl, coords, formatTooltipHtml, redrawFn) {
  if (!canvas || !tooltipEl) return;

  function showAt(clientX) {
    if (!coords.length) return;
    const rect = canvas.getBoundingClientRect();
    const relX = clientX - rect.left;
    let bestIdx = 0;
    let bestDist = Infinity;
    coords.forEach((c, idx) => {
      const d = Math.abs(c.x - relX);
      if (d < bestDist) {
        bestDist = d;
        bestIdx = idx;
      }
    });
    const chosen = coords[bestIdx];
    redrawFn(bestIdx);
    tooltipEl.innerHTML = formatTooltipHtml(chosen.pt, bestIdx);
    tooltipEl.style.display = "block";

    const tipW = tooltipEl.offsetWidth || 180;
    const tipH = tooltipEl.offsetHeight || 60;
    let left = chosen.x + 12;
    if (left + tipW > rect.width - 6) left = chosen.x - tipW - 12;
    if (left < 6) left = 6;
    let top = chosen.y - tipH - 10;
    if (top < 6) top = chosen.y + 12;
    tooltipEl.style.left = `${left}px`;
    tooltipEl.style.top = `${top}px`;
  }

  function hide() {
    tooltipEl.style.display = "none";
    redrawFn(null);
  }

  canvas.onmousemove = (e) => showAt(e.clientX);
  canvas.onmouseleave = hide;
  canvas.ontouchstart = (e) => {
    if (e.touches && e.touches[0]) showAt(e.touches[0].clientX);
  };
  canvas.ontouchmove = (e) => {
    if (e.touches && e.touches[0]) showAt(e.touches[0].clientX);
  };
}

function drawTwrChart(points, cutoverInfo) {
  const canvas = document.getElementById("twr-canvas");
  const tooltip = document.getElementById("twr-tooltip");
  if (!canvas) return;

  const twrVals = computeTwrValues(points);
  const dpr = window.devicePixelRatio || 1;
  const width = canvas.parentElement.clientWidth || 800;
  const height = width < 500 ? 240 : 270;
  const isMobile = width < 500;
  const padL = isMobile ? 50 : 62;
  const padR = 16;
  const padT = 22;
  const padB = 30;
  const plotW = width - padL - padR;
  const plotH = height - padT - padB;

  let minV = -2.0;
  let maxV = 2.0;
  if (twrVals.length > 0) {
    const dataMin = Math.min(...twrVals);
    const dataMax = Math.max(...twrVals);
    if (dataMin < minV) minV = Math.floor((dataMin - 0.3) * 10) / 10;
    if (dataMax > maxV) maxV = Math.ceil((dataMax + 0.3) * 10) / 10;
  }

  const coords = points.map((pt, idx) => {
    const x = points.length === 1 ? padL + plotW / 2 : padL + (plotW * idx) / (points.length - 1);
    const val = twrVals[idx];
    const y = padT + plotH * (1 - (val - minV) / (maxV - minV));
    return { x, y, val, pt };
  });

  // Locate V1 -> V2 cutover index
  let cutoverIdx = coords.findIndex((c) => c.pt.event === "v1_to_v2");
  if (cutoverIdx < 0 && cutoverInfo && cutoverInfo.ts) {
    cutoverIdx = coords.findIndex((c) => Number(c.pt.ts || 0) >= Number(cutoverInfo.ts));
  }

  function render(highlightIdx) {
    const ctx = canvas.getContext("2d");
    canvas.width = width * dpr;
    canvas.height = height * dpr;
    canvas.style.width = `${width}px`;
    canvas.style.height = `${height}px`;
    ctx.scale(dpr, dpr);
    ctx.clearRect(0, 0, width, height);

    if (!points || points.length === 0) {
      ctx.fillStyle = "#8b949e";
      ctx.font = "14px sans-serif";
      ctx.fillText("尚無策略報酬資料", 20, height / 2);
      return;
    }

    const yTicks = 4;
    ctx.font = isMobile ? "10px sans-serif" : "11px sans-serif";
    for (let i = 0; i <= yTicks; i++) {
      const y = padT + (plotH * i) / yTicks;
      const val = maxV - ((maxV - minV) * i) / yTicks;
      ctx.strokeStyle = "#2a313c";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(padL, y);
      ctx.lineTo(width - padR, y);
      ctx.stroke();

      const digits = Math.abs(maxV - minV) <= 5 ? 1 : 2;
      const sign = val > 0 ? "+" : "";
      ctx.fillStyle = "#8b949e";
      ctx.fillText(`${sign}${val.toFixed(digits)}%`, 6, y + 4);
    }

    // 0% reference line
    const zeroY = padT + plotH * (1 - (0 - minV) / (maxV - minV));
    ctx.save();
    ctx.setLineDash([5, 4]);
    ctx.strokeStyle = "#8b949e";
    ctx.lineWidth = 1.2;
    ctx.beginPath();
    ctx.moveTo(padL, zeroY);
    ctx.lineTo(width - padR, zeroY);
    ctx.stroke();
    ctx.restore();

    // V1 -> V2 vertical transition marker
    if (cutoverIdx >= 0 && coords[cutoverIdx]) {
      const cc = coords[cutoverIdx];
      ctx.save();
      ctx.setLineDash([4, 3]);
      ctx.strokeStyle = "#a371f7";
      ctx.lineWidth = 1.6;
      ctx.beginPath();
      ctx.moveTo(cc.x, padT);
      ctx.lineTo(cc.x, padT + plotH);
      ctx.stroke();
      ctx.restore();

      const lbl = "V1 → V2";
      const tw = ctx.measureText(lbl).width;
      const lx = Math.min(width - padR - tw - 4, Math.max(padL + 2, cc.x - tw / 2));
      ctx.fillStyle = "#a371f7";
      ctx.font = "bold 11px sans-serif";
      ctx.fillText(lbl, lx, padT - 6);
    }

    // Continuous TWR curve
    ctx.lineWidth = 2.2;
    for (let i = 1; i < coords.length; i++) {
      const a = coords[i - 1];
      const b = coords[i];
      if ((a.val >= 0 && b.val >= 0) || (a.val < 0 && b.val < 0)) {
        ctx.strokeStyle = (a.val + b.val) / 2 >= 0 ? "#3fb950" : "#f85149";
        ctx.beginPath();
        ctx.moveTo(a.x, a.y);
        ctx.lineTo(b.x, b.y);
        ctx.stroke();
      } else {
        const t = (0 - a.val) / (b.val - a.val);
        const crossX = a.x + (b.x - a.x) * t;
        ctx.strokeStyle = a.val >= 0 ? "#3fb950" : "#f85149";
        ctx.beginPath();
        ctx.moveTo(a.x, a.y);
        ctx.lineTo(crossX, zeroY);
        ctx.stroke();
        ctx.strokeStyle = b.val >= 0 ? "#3fb950" : "#f85149";
        ctx.beginPath();
        ctx.moveTo(crossX, zeroY);
        ctx.lineTo(b.x, b.y);
        ctx.stroke();
      }
    }

    // Cashflow & V1->V2 dots
    coords.forEach((c, idx) => {
      const cf = Number(c.pt.cash_flow || 0);
      if (cf !== 0) {
        ctx.fillStyle = cf > 0 ? "#3fb950" : "#f0883e";
        ctx.strokeStyle = "#0d1117";
        ctx.lineWidth = 1.5;
        ctx.beginPath();
        ctx.arc(c.x, c.y, 5, 0, Math.PI * 2);
        ctx.fill();
        ctx.stroke();
      }
      if (idx === cutoverIdx) {
        ctx.fillStyle = "#a371f7";
        ctx.strokeStyle = "#0d1117";
        ctx.lineWidth = 1.6;
        ctx.beginPath();
        ctx.arc(c.x, c.y, 5.5, 0, Math.PI * 2);
        ctx.fill();
        ctx.stroke();
      }
    });

    const tickIndices = chooseTickIndices(coords.length, isMobile ? 4 : 5);
    ctx.fillStyle = "#8b949e";
    ctx.font = isMobile ? "10px sans-serif" : "11px sans-serif";
    let lastRight = -Infinity;
    tickIndices.forEach((idx, posIdx) => {
      const label = shortTimeLabel(coords[idx].pt);
      const tw = ctx.measureText(label).width;
      let tx = coords[idx].x - tw / 2;
      if (posIdx === 0) tx = Math.max(padL, coords[idx].x);
      if (posIdx === tickIndices.length - 1) tx = Math.min(width - padR - tw, coords[idx].x - tw);
      if (tx >= lastRight + 8) {
        ctx.fillText(label, tx, height - 8);
        lastRight = tx + tw;
      }
    });

    if (highlightIdx !== null && coords[highlightIdx]) {
      const c = coords[highlightIdx];
      ctx.strokeStyle = "rgba(139, 148, 158, 0.45)";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(c.x, padT);
      ctx.lineTo(c.x, padT + plotH);
      ctx.stroke();

      ctx.fillStyle = c.val >= 0 ? "#3fb950" : "#f85149";
      ctx.beginPath();
      ctx.arc(c.x, c.y, 4.5, 0, Math.PI * 2);
      ctx.fill();
    }
  }

  render(null);
  attachChartInteraction(
    canvas,
    tooltip,
    coords,
    (pt, idx) => {
      const val = twrVals[idx];
      const sign = val > 0 ? "+" : "";
      const phaseTag = pt.phase === "v2" ? "V2 雙引擎" : "V1 歷史";
      const eventLine = pt.event === "v1_to_v2" ? '<div class="purple"><strong>★ V1 → V2 正式切換節點</strong></div>' : "";
      const cf = Number(pt.cash_flow || 0);
      let cfLine = "";
      if (cf !== 0) {
        const cfLabel = cf > 0 ? "入金" : "出金";
        const cfSign = cf > 0 ? "+" : "";
        const cfTime = pt.cash_flow_time_tpe || pt.time_tpe || "";
        cfLine = `<div class="${cf > 0 ? "pos" : "warn"}">${cfLabel} ${cfSign}${fmtNum(cf)} USDT，${cfTime}</div>`;
      }
      return `
        <div>時間：${pt.time_tpe || "-"} (${phaseTag})</div>
        ${eventLine}
        <div>報酬率：<strong class="${pnlClass(val)}">${sign}${val.toFixed(2)}%</strong></div>
        <div>實際權益：<strong>${fmtNum(pt.equity)} USDT</strong></div>
        ${cfLine}
      `;
    },
    render
  );
}

function drawActualEquityChart(points) {
  const canvas = document.getElementById("actual-equity-canvas");
  const tooltip = document.getElementById("actual-tooltip");
  if (!canvas || !canvas.parentElement.clientWidth) return;

  const dpr = window.devicePixelRatio || 1;
  const width = canvas.parentElement.clientWidth || 800;
  const height = width < 500 ? 160 : 180;
  const isMobile = width < 500;
  const padL = isMobile ? 54 : 66;
  const padR = 16;
  const padT = 14;
  const padB = 28;
  const plotW = width - padL - padR;
  const plotH = height - padT - padB;

  const vals = points.map((p) => Number(p.equity));
  let minV = vals.length ? Math.min(...vals) : 0;
  let maxV = vals.length ? Math.max(...vals) : 100;
  if (minV === maxV) {
    minV = Math.max(0, minV - 10);
    maxV += 10;
  } else {
    const pad = (maxV - minV) * 0.1;
    minV = Math.max(0, minV - pad);
    maxV += pad;
  }

  const coords = points.map((pt, idx) => {
    const x = points.length === 1 ? padL + plotW / 2 : padL + (plotW * idx) / (points.length - 1);
    const val = Number(pt.equity);
    const y = padT + plotH * (1 - (val - minV) / (maxV - minV));
    return { x, y, val, pt };
  });

  function render(highlightIdx) {
    const ctx = canvas.getContext("2d");
    canvas.width = width * dpr;
    canvas.height = height * dpr;
    canvas.style.width = `${width}px`;
    canvas.style.height = `${height}px`;
    ctx.scale(dpr, dpr);
    ctx.clearRect(0, 0, width, height);

    if (!points || points.length === 0) {
      ctx.fillStyle = "#8b949e";
      ctx.font = "14px sans-serif";
      ctx.fillText("尚無實際權益資料", 20, height / 2);
      return;
    }

    ctx.font = isMobile ? "10px sans-serif" : "11px sans-serif";
    for (let i = 0; i <= 3; i++) {
      const y = padT + (plotH * i) / 3;
      const val = maxV - ((maxV - minV) * i) / 3;
      ctx.strokeStyle = "#2a313c";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(padL, y);
      ctx.lineTo(width - padR, y);
      ctx.stroke();
      ctx.fillStyle = "#8b949e";
      ctx.fillText(fmtNum(val, 0), 6, y + 4);
    }

    ctx.strokeStyle = "#58a6ff";
    ctx.lineWidth = 2;
    ctx.beginPath();
    coords.forEach((c, idx) => {
      if (idx === 0) ctx.moveTo(c.x, c.y);
      else ctx.lineTo(c.x, c.y);
    });
    ctx.stroke();

    const tickIndices = chooseTickIndices(coords.length, isMobile ? 4 : 5);
    ctx.fillStyle = "#8b949e";
    let lastRight = -Infinity;
    tickIndices.forEach((idx, posIdx) => {
      const label = shortTimeLabel(coords[idx].pt);
      const tw = ctx.measureText(label).width;
      let tx = coords[idx].x - tw / 2;
      if (posIdx === 0) tx = Math.max(padL, coords[idx].x);
      if (posIdx === tickIndices.length - 1) tx = Math.min(width - padR - tw, coords[idx].x - tw);
      if (tx >= lastRight + 8) {
        ctx.fillText(label, tx, height - 6);
        lastRight = tx + tw;
      }
    });

    if (highlightIdx !== null && coords[highlightIdx]) {
      const c = coords[highlightIdx];
      ctx.strokeStyle = "rgba(139, 148, 158, 0.45)";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(c.x, padT);
      ctx.lineTo(c.x, padT + plotH);
      ctx.stroke();

      ctx.fillStyle = "#58a6ff";
      ctx.beginPath();
      ctx.arc(c.x, c.y, 4, 0, Math.PI * 2);
      ctx.fill();
    }
  }

  render(null);
  attachChartInteraction(
    canvas,
    tooltip,
    coords,
    (pt) => `
      <div>時間：${pt.time_tpe || "-"}</div>
      <div>實際權益：<strong>${fmtNum(pt.equity)} USDT</strong></div>
    `,
    render
  );
}

function updateHealthIndicator(summary) {
  const dot = document.getElementById("health-dot");
  const text = document.getElementById("health-text");
  const topUpdated = document.getElementById("last-updated-top");
  if (!summary) return;

  topUpdated.textContent = `最後更新：${summary.last_updated_tpe || "-"}`;

  let ts = Number(summary.last_updated_ts || 0);
  if (!ts && summary.last_updated_tpe) {
    const clean = summary.last_updated_tpe.replace(" (台北時間)", "").replace(" ", "T") + "+08:00";
    const parsed = Date.parse(clean);
    if (!Number.isNaN(parsed)) ts = parsed;
  }

  if (!ts) {
    dot.className = "health-dot warn";
    text.textContent = "狀態未知";
    return;
  }

  // Calibrated for 4-hour cron schedule (<= 5.5h ok, <= 10h warn, > 10h stopped)
  const ageMin = (Date.now() - ts) / 60000;
  if (ageMin <= 330) {
    dot.className = "health-dot ok";
    text.textContent = "運作中 (4H 排程)";
  } else if (ageMin <= 600) {
    dot.className = "health-dot warn";
    text.textContent = "可能延遲";
  } else {
    dot.className = "health-dot err";
    text.textContent = "已停止";
  }
}

function setupHelpPopovers() {
  const pop = document.getElementById("help-popover");
  if (!pop) return;

  function show(btn) {
    const text = btn.getAttribute("data-help");
    if (!text) return;
    pop.textContent = text;
    pop.style.display = "block";
    const rect = btn.getBoundingClientRect();
    const popW = pop.offsetWidth || 260;
    let left = rect.left;
    if (left + popW > window.innerWidth - 12) left = window.innerWidth - popW - 12;
    if (left < 12) left = 12;
    let top = rect.bottom + 8;
    if (top + (pop.offsetHeight || 60) > window.innerHeight - 12) {
      top = rect.top - (pop.offsetHeight || 60) - 8;
    }
    pop.style.left = `${left}px`;
    pop.style.top = `${top}px`;
  }

  function hide() {
    pop.style.display = "none";
  }

  document.querySelectorAll(".help-btn").forEach((btn) => {
    btn.addEventListener("mouseenter", () => show(btn));
    btn.addEventListener("mouseleave", hide);
    btn.addEventListener("click", (e) => {
      e.preventDefault();
      e.stopPropagation();
      if (pop.style.display === "block" && pop.textContent === btn.getAttribute("data-help")) {
        hide();
      } else {
        show(btn);
      }
    });
  });

  document.addEventListener("click", hide);
}

async function renderDashboard() {
  setupHelpPopovers();

  const [summary, equity, engines, positionsData, trades] = await Promise.all([
    fetchJson("data/summary.json", null),
    fetchJson("data/equity.json", []),
    fetchJson("data/engines.json", []),
    fetchJson("data/positions.json", { engine1: [], engine2_spot: [], engine2_carry: [] }),
    fetchJson("data/trades.json", []),
  ]);

  const e1Pos = Array.isArray(positionsData) ? [] : (positionsData.engine1 || []);
  const e2Spot = Array.isArray(positionsData) ? [] : (positionsData.engine2_spot || []);
  const e2Carry = Array.isArray(positionsData) ? [] : (positionsData.engine2_carry || []);

  if (summary) {
    updateHealthIndicator(summary);
    document.getElementById("mode-badge").textContent = summary.mode || "-";
    document.getElementById("total-equity").textContent = `${fmtNum(summary.total_equity_usdt)} USDT`;

    const realEl = document.getElementById("realized-pnl");
    realEl.textContent = fmtSignedUsdt(summary.realized_pnl_usdt);
    realEl.className = `card-value ${pnlClass(summary.realized_pnl_usdt)}`;

    const unrealEl = document.getElementById("unrealized-pnl");
    unrealEl.textContent = fmtSignedUsdt(summary.unrealized_pnl_usdt);
    unrealEl.className = `card-value ${pnlClass(summary.unrealized_pnl_usdt)}`;

    const totPnlEl = document.getElementById("total-pnl");
    totPnlEl.textContent = fmtSignedUsdt(summary.total_pnl_usdt);
    totPnlEl.className = `card-value ${pnlClass(summary.total_pnl_usdt)}`;

    const retEl = document.getElementById("total-return");
    retEl.textContent = `${summary.total_return_pct >= 0 ? "+" : ""}${fmtNum(summary.total_return_pct)}%`;
    retEl.className = `card-value ${pnlClass(summary.total_return_pct)}`;

    document.getElementById("initial-equity").textContent = `${fmtNum(summary.initial_equity_usdt)} USDT`;
    document.getElementById("net-deposits").textContent = `${fmtNum(summary.net_deposits_usdt ?? 0)} USDT`;
    document.getElementById("max-dd").textContent = `-${fmtNum(summary.max_drawdown_pct)}%`;

    if (summary.v2_cutover && summary.v2_cutover.time_tpe) {
      const badge = document.getElementById("cutover-badge");
      badge.style.display = "inline-flex";
      badge.textContent = `V1 → V2 切換：${summary.v2_cutover.time_tpe}`;
    }

    // Engine 1 summary strip
    const e1s = summary.engine1 || {};
    document.getElementById("e1-meta-strip").innerHTML = `
      <span>子預算權益：<strong>${fmtNum(e1s.equity_usdt)} USDT</strong></span>
      <span>目標／實際槓桿：<strong>${fmtNum(e1s.week_leverage, 2)}x / ${fmtNum(e1s.eff_leverage, 2)}x</strong></span>
      <span>多單名目：<strong class="pos">${fmtNum(e1s.long_notional_usdt)} USDT</strong></span>
      <span>空單名目：<strong class="neg">${fmtNum(e1s.short_notional_usdt)} USDT</strong></span>
      <span>空單 -35% 停損單：<strong>${e1s.sl_verified_count ?? 0} / ${e1s.short_count ?? 0} 已掛載</strong></span>
      <span>調倉模式：<strong>每日 12:00 依前 40 大強弱榜平滑調倉 1/7 (daily_smooth_1_7)</strong></span>
      <span>最近平滑調倉：<strong>${e1s.last_rebal_date || e1s.last_rebal_week || "-"} (${e1s.last_rebal_tpe || "-"})</strong></span>
    `;

    // Engine 2 summary strip + allocation bar
    const e2s = summary.engine2 || {};
    const spotPct = Number(e2s.spot_pct ?? 0);
    const carryPct = Number(e2s.carry_pct ?? 0);
    const cashPct = Number(e2s.cash_pct ?? Math.max(0, 100 - spotPct - carryPct));
    document.getElementById("e2-meta-strip").innerHTML = `
      <span>子預算權益：<strong>${fmtNum(e2s.equity_usdt)} USDT</strong></span>
      <span>現貨 VT 縮放：<strong>${fmtNum(e2s.vt_scale, 2)}x</strong></span>
      <span>保證金動用率：<strong>${fmtNum(e2s.utilization_pct, 1)}%</strong>（上限 100%）</span>
      <span>閒置現金：<strong>${fmtNum(e2s.free_cash_usdt)} USDT (${fmtNum(cashPct, 1)}%)</strong></span>
      <span>最近日線檢查：<strong>${e2s.last_spot_rebal_tpe || "-"}</strong></span>
    `;
    document.getElementById("bar-spot").style.width = `${Math.min(100, Math.max(0, spotPct))}%`;
    document.getElementById("bar-carry").style.width = `${Math.min(100, Math.max(0, carryPct))}%`;
    document.getElementById("bar-cash").style.width = `${Math.min(100, Math.max(0, cashPct))}%`;
    document.getElementById("lbl-spot-pct").textContent = `${fmtNum(spotPct, 1)}% (${fmtNum(e2s.spot_notional_usdt)} USDT)`;
    document.getElementById("lbl-carry-pct").textContent = `${fmtNum(carryPct, 1)}% (${fmtNum(e2s.carry_notional_usdt)} USDT)`;
    document.getElementById("lbl-cash-pct").textContent = `${fmtNum(cashPct, 1)}% (${fmtNum(e2s.free_cash_usdt)} USDT)`;

    // Latest run status
    const run = summary.latest_run || {};
    const errs = run.errors || [];
    document.getElementById("run-status").innerHTML = `
      <div>執行時間：${run.time_tpe || "-"} ｜ 引擎一每日 1/7 調倉：${run.engine1_rebalanced ? "是" : "否"} ｜ 引擎二日檢：${run.engine2_spot_checked ? "是" : "否"} ｜ 空單停損巡檢：${run.sl_checked || 0} 筆（補掛 ${run.sl_reattached || 0} 筆）｜ 觸發停損平倉：${run.reconciled_stopped || 0} 筆</div>
      ${errs.length ? `<ul class="error-list">${errs.map((e) => `<li>${e}</li>`).join("")}</ul>` : `<div style="margin-top:6px;color:#3fb950;">本次執行無錯誤</div>`}
    `;

    // Cash flows
    const cfs = summary.cash_flows || [];
    if (cfs.length > 0) {
      document.getElementById("cash-flow-wrap").style.display = "block";
      document.getElementById("cash-flow-body").innerHTML = cfs.map((c) => `
        <tr>
          <td>${c.time_tpe}</td>
          <td class="${c.amount_usdt >= 0 ? "pos" : "neg"}">${c.type}</td>
          <td class="${c.amount_usdt >= 0 ? "pos" : "neg"}">${c.amount_usdt >= 0 ? "+" : ""}${fmtNum(c.amount_usdt)}</td>
          <td>${c.source}</td>
          <td class="wrap">${c.note}</td>
        </tr>
      `).join("");
    }
  }

  // ② TWR Chart with V1 -> V2 marker
  drawTwrChart(equity, summary ? summary.v2_cutover : null);
  window.addEventListener("resize", () => {
    drawTwrChart(equity, summary ? summary.v2_cutover : null);
    if (document.getElementById("actual-equity-details").open) {
      drawActualEquityChart(equity);
    }
  });
  document.getElementById("actual-equity-details").addEventListener("toggle", (e) => {
    if (e.target.open) drawActualEquityChart(equity);
  });

  // ③ Engine 1 positions
  document.getElementById("e1-count-badge").textContent = `${e1Pos.length} 筆`;
  const e1Body = document.getElementById("e1-positions-body");
  const e1Foot = document.getElementById("e1-positions-foot");
  if (e1Pos.length) {
    const e1UplSum = e1Pos.reduce((acc, p) => acc + Number(p.unrealized_pnl || 0), 0);
    const e1NotlSum = e1Pos.reduce((acc, p) => acc + Number(p.notional_usdt || 0), 0);
    e1Body.innerHTML = e1Pos.map((p) => {
      const isShort = p.pos_side === "short";
      const slCell = isShort && p.stop_loss ? fmtPrice(p.stop_loss) : '<span class="muted">無硬停損</span>';
      const slStatusCls = isShort ? (p.sl_verified ? "pos" : "warn") : "muted";
      return `
        <tr>
          <td><strong>${p.coin || p.inst_id}</strong></td>
          <td>${dirText(p.pos_side)}</td>
          <td>${fmtNum(p.weight_pct, 2)}%</td>
          <td>${p.sz}</td>
          <td>${fmtNum(p.notional_usdt)}</td>
          <td>${fmtPrice(p.entry_price)}</td>
          <td>${fmtPrice(p.current_price)}</td>
          <td>${slCell}</td>
          <td class="${slStatusCls}">${p.sl_status || "-"}</td>
          <td class="${pnlClass(p.unrealized_pnl)}">${fmtSignedUsdt(p.unrealized_pnl)}</td>
          <td>${p.entry_time_tpe || "-"}</td>
        </tr>
      `;
    }).join("");
    e1Foot.innerHTML = `
      <tr>
        <td colspan="4">引擎一合計（共 ${e1Pos.length} 筆合約）</td>
        <td>${fmtNum(e1NotlSum)}</td>
        <td colspan="4"></td>
        <td class="${pnlClass(e1UplSum)}">${fmtSignedUsdt(e1UplSum)}</td>
        <td></td>
      </tr>
    `;
  } else {
    e1Body.innerHTML = '<tr><td colspan="11">目前引擎一無持倉</td></tr>';
    e1Foot.innerHTML = "";
  }

  // ④ Engine 2 Spot & Carry positions
  document.getElementById("e2-count-badge").textContent = `${e2Spot.length} 現貨 / ${e2Carry.length} 套利`;
  const e2SpotBody = document.getElementById("e2-spot-body");
  e2SpotBody.innerHTML = e2Spot.length
    ? e2Spot.map((p) => `
      <tr>
        <td><strong>${p.coin || p.inst_id}</strong></td>
        <td>${fmtNum(p.weight_pct, 2)}%</td>
        <td>${p.qty}</td>
        <td>${fmtNum(p.notional_usdt)}</td>
        <td>${fmtPrice(p.entry_price)}</td>
        <td>${fmtPrice(p.current_price)}</td>
        <td class="${pnlClass(p.unrealized_pnl)}">${fmtSignedUsdt(p.unrealized_pnl)}</td>
        <td>${p.entry_time_tpe || "-"}</td>
        <td class="wrap">${p.exit_rule_desc || "-"}</td>
      </tr>
    `).join("")
    : '<tr><td colspan="9">目前前 10 大現貨皆低於 50 日均線（空手保留現金／投入閒錢套利）</td></tr>';

  const e2CarryBody = document.getElementById("e2-carry-body");
  e2CarryBody.innerHTML = e2Carry.length
    ? e2Carry.map((p) => `
      <tr>
        <td><strong>${p.coin || p.swap_id}</strong></td>
        <td>${fmtNum(p.weight_pct, 2)}%</td>
        <td>${fmtNum(p.spot_notional_usdt)}</td>
        <td>${fmtNum(p.perp_notional_usdt)}</td>
        <td>${p.delta_drift_pct >= 0 ? "+" : ""}${fmtNum(p.delta_drift_pct, 2)}%</td>
        <td class="pos">+${fmtNum(p.entry_avg_8h_pct, 4)}%</td>
        <td class="${pnlClass(p.unrealized_pnl)}">${fmtSignedUsdt(p.unrealized_pnl)}</td>
        <td>${p.entry_time_tpe || "-"}</td>
      </tr>
    `).join("")
    : '<tr><td colspan="8">目前無符合條件（上線 ≥ 180 天且 7 日均 8h 費率 ≥ 0.015%）之期現套利部位</td></tr>';

  // ⑤ Engines overview table
  document.getElementById("engines-body").innerHTML = engines.length
    ? engines.map((e) => `
      <tr>
        <td><strong>${e.name}</strong></td>
        <td>${fmtNum(e.allocation_pct, 0)}%</td>
        <td>${fmtNum(e.equity)}</td>
        <td>${e.positions_desc}</td>
        <td class="wrap">${e.exposure_desc}</td>
        <td class="${pnlClass(e.realized_pnl)}">${fmtSignedUsdt(e.realized_pnl)}</td>
        <td class="${pnlClass(e.unrealized_pnl)}">${fmtSignedUsdt(e.unrealized_pnl)}</td>
        <td>-${fmtNum(e.max_drawdown_pct)}%</td>
        <td>${e.last_action_tpe || "-"}</td>
      </tr>
    `).join("")
    : '<tr><td colspan="9">尚無引擎績效資料</td></tr>';

  // ⑥ V2 Closed trades
  document.getElementById("trades-count-badge").textContent = `${trades.length} 筆`;
  document.getElementById("trades-body").innerHTML = trades.length
    ? trades.map((t) => `
      <tr>
        <td><strong>${t.engine}</strong></td>
        <td><strong>${t.inst_id}</strong></td>
        <td>${dirText(t.pos_side)}</td>
        <td>${t.entry_time_tpe}</td>
        <td>${t.exit_time_tpe}</td>
        <td>${fmtPrice(t.entry_price)}</td>
        <td>${fmtPrice(t.exit_price)}</td>
        <td class="${pnlClass(t.pnl_usdt)}">${fmtSignedUsdt(t.pnl_usdt)}</td>
        <td class="wrap">${t.exit_reason}</td>
      </tr>
    `).join("")
    : '<tr><td colspan="9">尚無 V2 已平倉交易</td></tr>';
}

renderDashboard();
