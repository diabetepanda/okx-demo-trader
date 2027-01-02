"use strict";

/* ==================== 全域狀態 ==================== */
const STATE = {
  summary: null,
  equity: [],
  reconciliation: null,
  positionsView: null,
  rawFills: [],
  parsedFills: [],
  meta: null,
  chartRange: "all",
  activeTab: "positions",
  posFilter: "all",
  posSort: "notional",
  posSearch: "",
  fillsType: "all",
  fillsSearch: "",
  fillsPage: 1,
  fillsPageSize: 50,
  discCat: "all",
  discSearch: "",
  klineTarget: null,
  klineBar: "4H",
  klineCandles: [],
};

/* ==================== 工具函式 ==================== */
async function fetchJson(path, fallback) {
  try {
    const resp = await fetch(`${path}?t=${Date.now()}`);
    if (!resp.ok) return fallback;
    return await resp.json();
  } catch {
    return fallback;
  }
}

function escapeHtml(raw) {
  return String(raw ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function isFiniteNum(v) {
  return v !== null && v !== undefined && v !== "" && Number.isFinite(Number(v));
}

function fmtNum(v, digits = 2) {
  if (!isFiniteNum(v)) return "無資料";
  return Number(v).toLocaleString("zh-TW", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

function fmtSignedUsdt(v, digits = 2) {
  if (!isFiniteNum(v)) return "無資料";
  const n = Number(v);
  const sign = n > 0 ? "+" : "";
  return `${sign}${fmtNum(n, digits)} USDT`;
}

function fmtPrice(v) {
  if (!isFiniteNum(v)) return "無資料";
  const n = Number(v);
  if (n === 0) return "0";
  const abs = Math.abs(n);
  let d;
  if (abs >= 1000) d = 2;
  else if (abs >= 1) d = 4;
  else {
    const exp = Math.floor(Math.log10(abs));
    d = Math.min(10, Math.max(4, 5 - exp));
  }
  const fixed = n.toFixed(d);
  return fixed.includes(".") ? fixed.replace(/\.?0+$/, "") : fixed;
}

function fmtQty(v) {
  if (!isFiniteNum(v)) return "無資料";
  const n = Number(v);
  if (Math.abs(n) >= 1000) {
    return n.toLocaleString("zh-TW", { maximumFractionDigits: 4 });
  }
  return n.toLocaleString("zh-TW", { maximumFractionDigits: 8 });
}

function fmtTaipeiMs(tsMs) {
  if (!isFiniteNum(tsMs) || Number(tsMs) <= 0) return "無資料";
  const d = new Date(Number(tsMs) + 8 * 3600 * 1000);
  const pad = (x) => String(x).padStart(2, "0");
  return `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())} ${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}:${pad(d.getUTCSeconds())}`;
}

function fmtShortTaipeiMs(tsMs) {
  if (!isFiniteNum(tsMs) || Number(tsMs) <= 0) return "-";
  const d = new Date(Number(tsMs) + 8 * 3600 * 1000);
  const pad = (x) => String(x).padStart(2, "0");
  return `${pad(d.getUTCMonth() + 1)}/${pad(d.getUTCDate())} ${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}`;
}

function pnlCls(v) {
  if (!isFiniteNum(v)) return "";
  const n = Number(v);
  if (n > 0) return "pos";
  if (n < 0) return "neg";
  return "";
}

function classifyClOrdId(clOrdId) {
  const cid = String(clOrdId || "").trim();
  if (!cid) return "系統／手動單";
  if (cid.startsWith("E1")) return "引擎一（買強空弱）";
  if (cid.startsWith("E2S")) return "引擎二（現貨 50 日均線）";
  if (cid.startsWith("E2")) return "引擎二（期現套利）";
  if (cid.startsWith("SL") || cid.startsWith("O")) return "條件停損單";
  if (/^(S1|S2|L1|L2)/.test(cid)) return `V1 策略 (${cid.slice(0, 2)})`;
  return cid;
}

function showToast(msg) {
  const el = document.getElementById("copy-toast");
  if (!el) return;
  el.textContent = msg;
  el.hidden = false;
  clearTimeout(showToast._t);
  showToast._t = setTimeout(() => {
    el.hidden = true;
  }, 1800);
}

async function copyText(text, label) {
  try {
    await navigator.clipboard.writeText(text);
    showToast(`已複製 ${label}：${text}`);
  } catch {
    showToast(`${label}：${text}`);
  }
}

/* ==================== 轉換原始 OKX Fills ==================== */
function parseRawFills(rawFills) {
  if (!Array.isArray(rawFills)) return [];
  const rows = rawFills.map((f) => {
    const instType = String(f.instType || "");
    const side = String(f.side || "");
    const posSide = String(f.posSide || "");
    const ts = Number(f.fillTime || f.ts || 0);
    let action = "";
    let isClose = false;
    let fillPnl = null;
    if (instType === "SWAP") {
      if (posSide === "long" && side === "buy") {
        action = "開多";
      } else if (posSide === "long" && side === "sell") {
        action = "平多";
        isClose = true;
      } else if (posSide === "short" && side === "sell") {
        action = "開空";
      } else if (posSide === "short" && side === "buy") {
        action = "平空";
        isClose = true;
      } else {
        action = `${side}/${posSide}`;
        isClose = Number(f.fillPnl || 0) !== 0;
      }
      fillPnl = isFiniteNum(f.fillPnl) ? Number(f.fillPnl) : 0;
    } else {
      action = side === "buy" ? "現貨買進" : "現貨賣出";
      isClose = side === "sell";
      fillPnl = null; // OKX 現貨 fills 不提供已實現損益（一律 0）
    }
    return {
      ordId: String(f.ordId || ""),
      tradeId: String(f.tradeId || ""),
      billId: String(f.billId || ""),
      clOrdId: String(f.clOrdId || ""),
      instId: String(f.instId || ""),
      instType,
      side,
      posSide,
      action,
      isClose,
      fillPx: String(f.fillPx || ""),
      fillSz: String(f.fillSz || ""),
      fee: String(f.fee || ""),
      feeCcy: String(f.feeCcy || ""),
      fillPnl,
      ts,
      timeTpe: fmtTaipeiMs(ts),
      strategy: classifyClOrdId(f.clOrdId),
    };
  });
  rows.sort((a, b) => b.ts - a.ts || b.billId.localeCompare(a.billId));
  return rows;
}

/* ==================== 渲染頂部狀態與 4 大核心原值 ==================== */
function renderHeaderAndKpis() {
  const rec = STATE.reconciliation;
  const sum = STATE.summary;
  const okx = rec?.okx_summary || sum?.okx_account || null;
  const led = rec?.ledger_reference || sum?.ledger_reference || null;

  const modeBadge = document.getElementById("mode-badge");
  if (modeBadge && sum?.mode) {
    modeBadge.textContent = `OKX ${sum.mode}`;
  }

  // 對帳狀態按鈕
  const btn = document.getElementById("recon-banner-btn");
  const timeEl = document.getElementById("recon-time-label");
  const statusEl = document.getElementById("recon-status-label");
  const tabBadge = document.getElementById("tab-cnt-reconcile");

  if (rec) {
    const cnt = Number(rec.inconsistency_count || 0);
    timeEl.textContent = `最後對帳：${rec.checked_at_tpe || "無資料"}`;
    statusEl.textContent = cnt === 0 ? "已與 OKX 對帳一致" : `有 ${cnt} 筆不一致`;
    btn.classList.remove("is-ok", "is-error");
    btn.classList.add(cnt === 0 ? "is-ok" : "is-error");
    tabBadge.textContent = String(cnt);
    tabBadge.classList.remove("is-ok", "has-issues");
    tabBadge.classList.add(cnt === 0 ? "is-ok" : "has-issues");
  } else {
    timeEl.textContent = "最後對帳：無資料";
    statusEl.textContent = "尚未載入對帳快照";
  }

  if (!okx) {
    ["kpi-equity", "kpi-avail", "kpi-realized", "kpi-unrealized"].forEach((id) => {
      const el = document.getElementById(id);
      if (el) el.textContent = "無資料";
    });
    return;
  }

  // 1. 帳戶權益
  const totalEq = Number(okx.total_eq_usd);
  const usdtEq = Number(okx.usdt_eq);
  const otherEqUsd = (okx.currencies || [])
    .filter((c) => c.ccy !== "USDT")
    .reduce((acc, c) => acc + Number(c.eq_usd || 0), 0);

  document.getElementById("kpi-equity").textContent = `${fmtNum(totalEq, 2)} USD`;
  document.getElementById("kpi-equity-sub").textContent =
    `USDT 權益 ${fmtNum(usdtEq, 2)} · 其他幣現貨估值 ${fmtNum(otherEqUsd, 2)} USD`;

  const eqRefEl = document.getElementById("kpi-equity-ref");
  const ledEq = led?.last_equity_usdt ?? led?.total_equity_usdt;
  if (isFiniteNum(ledEq)) {
    const diff = Number(ledEq) - totalEq;
    const isDiff = Math.abs(diff) > 5.0;
    eqRefEl.className = `kpi-ref-box ${isDiff ? "is-mismatch" : "is-match"}`;
    eqRefEl.textContent = `帳本參考：${fmtNum(ledEq, 2)} USDT（差 ${diff >= 0 ? "+" : ""}${fmtNum(diff, 2)}${isDiff ? "，有時間差／波動" : "，一致"}）`;
  } else {
    eqRefEl.className = "kpi-ref-box";
    eqRefEl.textContent = "帳本參考：無資料";
  }

  // 2. 可用餘額
  document.getElementById("kpi-avail").textContent = `${fmtNum(okx.usdt_avail_bal, 2)} USDT`;
  document.getElementById("kpi-avail-sub").textContent =
    `現金餘額 ${fmtNum(okx.usdt_cash_bal, 2)} · 凍結保證金 ${fmtNum(okx.usdt_frozen_bal, 2)} USDT`;
  const availRefEl = document.getElementById("kpi-avail-ref");
  const ledAvail = led?.avail_bal_usdt;
  if (isFiniteNum(ledAvail)) {
    const adiff = Number(ledAvail) - Number(okx.usdt_avail_bal);
    const isDiff = Math.abs(adiff) > 5.0;
    availRefEl.className = `kpi-ref-box ${isDiff ? "is-mismatch" : "is-match"}`;
    availRefEl.textContent = `帳本參考：${fmtNum(ledAvail, 2)} USDT（差 ${adiff >= 0 ? "+" : ""}${fmtNum(adiff, 2)}${isDiff ? "，對不上" : "，一致"}）`;
  } else {
    availRefEl.className = "kpi-ref-box";
    availRefEl.textContent = "帳本參考：無資料（帳本未獨立記錄可用餘額）";
  }

  // 3. 累計已實現
  const okxRealized = Number(okx.swap_net_realized_pnl_usdt);
  const kpiRealEl = document.getElementById("kpi-realized");
  kpiRealEl.textContent = fmtSignedUsdt(okxRealized, 2);
  kpiRealEl.className = `kpi-main tabular ${pnlCls(okxRealized)}`;
  document.getElementById("kpi-realized-sub").textContent =
    `合約平倉 ${fmtSignedUsdt(okx.swap_trade_pnl_usdt)} · 手續費 ${fmtSignedUsdt(okx.swap_fees_usdt)} · 資金費 ${fmtSignedUsdt(okx.swap_funding_net_usdt)}`;
  document.getElementById("kpi-realized-spot-ref").textContent =
    `含現貨成交推算（非 OKX 原生）：${fmtSignedUsdt(okx.combined_realized_swap_plus_spot_fills_usdt)}（現貨 ${fmtSignedUsdt(okx.spot_realized_pnl_from_fills_usdt)}）`;

  const realRefEl = document.getElementById("kpi-realized-ref");
  const ledSwapNet = led?.swap_net_realized_pnl_usdt;
  const ledReal = led?.summary_realized_pnl_usdt ?? led?.realized_pnl_usdt;
  const ledCtSum = led?.closed_trades_pnl_sum_usdt ?? led?.closed_trades_all_sum_usdt;
  if (isFiniteNum(ledSwapNet)) {
    const diff = Number(ledSwapNet) - okxRealized;
    const isDiff = Math.abs(diff) > 0.05;
    realRefEl.className = `kpi-ref-box ${isDiff ? "is-mismatch" : "is-match"}`;
    realRefEl.textContent =
      `帳本參考：合約淨 ${fmtSignedUsdt(ledSwapNet)}（明細加總 ${fmtSignedUsdt(ledCtSum)}＝總計 ${fmtSignedUsdt(ledReal)}，差 ${fmtSignedUsdt(diff)}${isDiff ? "，對不上" : "，一致"}）`;
  } else if (isFiniteNum(ledReal)) {
    const diff = Number(ledReal) - okxRealized;
    const isDiff = Math.abs(diff) > 0.05;
    realRefEl.className = `kpi-ref-box ${isDiff ? "is-mismatch" : "is-match"}`;
    realRefEl.textContent =
      `帳本參考：總計 ${fmtSignedUsdt(ledReal)} / 明細加總 ${fmtSignedUsdt(ledCtSum)}（與 OKX 差 ${fmtSignedUsdt(diff)}${isDiff ? "，對不上" : "，一致"}）`;
  } else {
    realRefEl.className = "kpi-ref-box";
    realRefEl.textContent = "帳本參考：無資料";
  }

  // 4. 未實現損益
  const okxUpl = Number(okx.usdt_upl);
  const kpiUplEl = document.getElementById("kpi-unrealized");
  kpiUplEl.textContent = fmtSignedUsdt(okxUpl, 2);
  kpiUplEl.className = `kpi-main tabular ${pnlCls(okxUpl)}`;
  document.getElementById("kpi-unrealized-sub").textContent =
    `OKX 開倉合約 ${okx.open_positions_count} 檔 · 持倉列表加總 ${fmtSignedUsdt(okx.open_positions_upl_sum)}`;
  document.getElementById("kpi-unrealized-spot-ref").textContent =
    `現貨浮動另列（非 OKX 原生，不含無成本 100 OKB）：${fmtSignedUsdt(okx.spot_unrealized_pnl_from_fills_usdt)}`;

  const uplRefEl = document.getElementById("kpi-unrealized-ref");
  const ledUpl = led?.last_unrealized_pnl_usdt ?? led?.unrealized_pnl_usdt;
  if (isFiniteNum(ledUpl)) {
    const diff = Number(ledUpl) - okxUpl;
    const isDiff = Math.abs(diff) > 2.0;
    uplRefEl.className = `kpi-ref-box ${isDiff ? "is-mismatch" : "is-match"}`;
    uplRefEl.textContent = `帳本參考（合約）：${fmtSignedUsdt(ledUpl)}（與 OKX 差 ${fmtSignedUsdt(diff)}${isDiff ? "，對不上" : "，一致"}）`;
  } else {
    uplRefEl.className = "kpi-ref-box";
    uplRefEl.textContent = "帳本參考：無資料";
  }

  // 快覽條
  document.getElementById("as-swap-fee").textContent = fmtSignedUsdt(okx.swap_fees_usdt, 2);
  document.getElementById("as-spot-fee").textContent = fmtSignedUsdt(okx.spot_usdt_fees, 2);
  const fundEl = document.getElementById("as-funding");
  fundEl.textContent = `${fmtSignedUsdt(okx.swap_funding_net_usdt, 2)} (收${fmtNum(okx.swap_funding_received_usdt, 0)}/付${fmtNum(Math.abs(okx.swap_funding_paid_usdt), 0)})`;
  fundEl.className = `as-val tabular ${pnlCls(okx.swap_funding_net_usdt)}`;

  const sysEl = document.getElementById("as-sys-settle");
  sysEl.textContent = fmtSignedUsdt(okx.swap_system_settlement_pnl_usdt, 2);
  sysEl.className = `as-val tabular ${pnlCls(okx.swap_system_settlement_pnl_usdt)}`;

  const checkDiff = Number(okx.usdt_bills_identity_diff || 0);
  const checkEl = document.getElementById("as-bill-check");
  checkEl.textContent = Math.abs(checkDiff) < 0.001 ? "完全吻合 (誤差 0.00)" : `誤差 ${fmtSignedUsdt(checkDiff, 6)}`;
  checkEl.className = `as-val tabular ${Math.abs(checkDiff) < 0.001 ? "pos" : "neg"}`;

  document.getElementById("as-snap-time").textContent =
    (STATE.meta?.fetched_at_tpe || rec?.snapshot_fetched_at_tpe || "無資料").replace(" (台北時間)", "");

  // 引擎摘要小卡
  if (sum?.engine1) {
    const e1 = sum.engine1;
    document.getElementById("em-e1-meta").innerHTML =
      `<span>帳本估資金 ${fmtNum(e1.equity_usdt)} USDT</span>` +
      `<span>多 ${e1.long_count} / 空 ${e1.short_count}</span>` +
      `<span>帳本已實現 <strong class="${pnlCls(e1.realized_pnl_usdt)}">${fmtSignedUsdt(e1.realized_pnl_usdt)}</strong></span>`;
  }
  if (sum?.engine2) {
    const e2 = sum.engine2;
    document.getElementById("em-e2-meta").innerHTML =
      `<span>帳本估資金 ${fmtNum(e2.equity_usdt)} USDT</span>` +
      `<span>現貨 ${e2.spot_pct}%</span>` +
      `<span>套利 ${e2.carry_pct}%</span>` +
      `<span>現金 ${e2.cash_pct}%</span>` +
      `<span>帳本已實現 <strong class="${pnlCls(e2.realized_pnl_usdt)}">${fmtSignedUsdt(e2.realized_pnl_usdt)}</strong></span>`;
  }
}

/* ==================== 權益走勢圖 ==================== */
function getFilteredEquity() {
  const pts = STATE.equity || [];
  if (!pts.length) return [];
  if (STATE.chartRange === "all") return pts;
  const latestTs = Number(pts[pts.length - 1].ts || 0);
  const days = STATE.chartRange === "7d" ? 7 : 30;
  const cutoff = latestTs - days * 86400 * 1000;
  const sliced = pts.filter((p) => Number(p.ts || 0) >= cutoff);
  return sliced.length >= 2 ? sliced : pts;
}

function renderEquityChart() {
  const canvas = document.getElementById("equity-canvas");
  if (!canvas) return;
  const pts = getFilteredEquity();
  const statEl = document.getElementById("chart-stat-badge");
  if (pts.length < 2) {
    statEl.textContent = "走勢資料不足";
    return;
  }

  const values = pts.map((p) => Number(p.display_equity ?? p.equity ?? 0));
  const firstVal = values[0];
  const lastVal = values[values.length - 1];
  const diff = lastVal - firstVal;
  statEl.textContent = `區間起點 ${fmtNum(firstVal, 2)} → 最新 ${fmtNum(lastVal, 2)} USD（${diff >= 0 ? "+" : ""}${fmtNum(diff, 2)}）`;

  const dpr = window.devicePixelRatio || 1;
  const rect = canvas.parentElement.getBoundingClientRect();
  const width = Math.max(260, rect.width - 20);
  const height = 210;
  canvas.width = Math.floor(width * dpr);
  canvas.height = Math.floor(height * dpr);
  canvas.style.width = `${width}px`;
  canvas.style.height = `${height}px`;

  const ctx = canvas.getContext("2d");
  ctx.scale(dpr, dpr);
  ctx.clearRect(0, 0, width, height);

  const pad = { top: 14, right: 14, bottom: 26, left: 60 };
  const plotW = width - pad.left - pad.right;
  const plotH = height - pad.top - pad.bottom;

  let minV = Math.min(...values);
  let maxV = Math.max(...values);
  if (minV === maxV) {
    minV -= 100;
    maxV += 100;
  } else {
    const m = (maxV - minV) * 0.08;
    minV -= m;
    maxV += m;
  }

  const xOf = (i) => pad.left + (i / (pts.length - 1)) * plotW;
  const yOf = (v) => pad.top + ((maxV - v) / (maxV - minV)) * plotH;

  // Grid & Y labels
  ctx.strokeStyle = "rgba(255,255,255,0.06)";
  ctx.lineWidth = 1;
  ctx.fillStyle = "#6c7a90";
  ctx.font = "11px Inter, sans-serif";
  ctx.textAlign = "right";
  ctx.textBaseline = "middle";
  for (let g = 0; g <= 3; g++) {
    const val = minV + ((maxV - minV) * (3 - g)) / 3;
    const y = pad.top + (plotH * g) / 3;
    ctx.beginPath();
    ctx.moveTo(pad.left, y);
    ctx.lineTo(width - pad.right, y);
    ctx.stroke();
    ctx.fillText(fmtNum(val, 0), pad.left - 8, y);
  }

  // Area & Line
  const lineColor = diff >= 0 ? "#00c896" : "#f2495e";
  const grad = ctx.createLinearGradient(0, pad.top, 0, pad.top + plotH);
  grad.addColorStop(0, diff >= 0 ? "rgba(0,200,150,0.22)" : "rgba(242,73,94,0.22)");
  grad.addColorStop(1, "rgba(0,0,0,0)");

  ctx.beginPath();
  values.forEach((v, i) => {
    const x = xOf(i);
    const y = yOf(v);
    if (i === 0) ctx.moveTo(x, y);
    else ctx.lineTo(x, y);
  });
  ctx.strokeStyle = lineColor;
  ctx.lineWidth = 2;
  ctx.stroke();

  ctx.lineTo(xOf(values.length - 1), pad.top + plotH);
  ctx.lineTo(xOf(0), pad.top + plotH);
  ctx.closePath();
  ctx.fillStyle = grad;
  ctx.fill();

  // X labels
  ctx.fillStyle = "#6c7a90";
  ctx.textAlign = "center";
  ctx.textBaseline = "top";
  const tickCount = Math.min(4, pts.length);
  for (let t = 0; t < tickCount; t++) {
    const idx = Math.round((t * (pts.length - 1)) / Math.max(1, tickCount - 1));
    const lbl = fmtShortTaipeiMs(pts[idx].ts).split(" ")[0];
    ctx.fillText(lbl, xOf(idx), pad.top + plotH + 7);
  }

  // Hover tooltip
  const tooltip = document.getElementById("equity-tooltip");
  canvas.onmousemove = (ev) => {
    const r = canvas.getBoundingClientRect();
    const mx = ev.clientX - r.left;
    const ratio = Math.max(0, Math.min(1, (mx - pad.left) / Math.max(1, plotW)));
    const idx = Math.round(ratio * (pts.length - 1));
    const pt = pts[idx];
    const v = values[idx];
    tooltip.innerHTML =
      `<div style="color:#9aa7bc">${escapeHtml(pt.time_tpe || fmtTaipeiMs(pt.ts))}</div>` +
      `<div><strong>${fmtNum(v, 2)} USD</strong></div>` +
      (pt.cash_flow ? `<div style="color:#f5a524">出入金：${fmtSignedUsdt(pt.cash_flow)}</div>` : "");
    tooltip.style.display = "block";
    const tx = Math.min(width - 170, Math.max(10, xOf(idx) + 12));
    tooltip.style.left = `${tx}px`;
    tooltip.style.top = "12px";
  };
  canvas.onmouseleave = () => {
    tooltip.style.display = "none";
  };
}

/* ==================== 頁籤 1：目前持倉（合約＋現貨） ==================== */
function renderPositions() {
  const pv = STATE.positionsView;
  const swapListEl = document.getElementById("swap-positions-list");
  const spotListEl = document.getElementById("spot-holdings-list");
  const dustEl = document.getElementById("spot-dust-note");

  if (!pv) {
    swapListEl.innerHTML = '<div class="empty-state">尚未載入 OKX 持倉快照（無資料）</div>';
    spotListEl.innerHTML = '<div class="empty-state">無資料</div>';
    return;
  }

  const allSwaps = pv.swap_positions || [];
  const allSpots = pv.spot_holdings || [];
  document.getElementById("tab-cnt-positions").textContent = String(allSwaps.length + allSpots.length);
  document.getElementById("pf-all").textContent = String(allSwaps.length);
  document.getElementById("pf-long").textContent = String(allSwaps.filter((p) => p.pos_side === "long").length);
  document.getElementById("pf-short").textContent = String(allSwaps.filter((p) => p.pos_side === "short").length);
  document.getElementById("pf-disc").textContent = String(allSwaps.filter((p) => p.has_discrepancy).length);

  const q = STATE.posSearch.trim().toLowerCase();
  let rows = allSwaps.filter((p) => {
    if (STATE.posFilter === "long" && p.pos_side !== "long") return false;
    if (STATE.posFilter === "short" && p.pos_side !== "short") return false;
    if (STATE.posFilter === "disc" && !p.has_discrepancy) return false;
    if (q && !p.inst_id.toLowerCase().includes(q) && !p.strategy.toLowerCase().includes(q)) return false;
    return true;
  });

  rows.sort((a, b) => {
    if (STATE.posSort === "upl") return b.upl - a.upl;
    if (STATE.posSort === "upl_pct") return b.upl_ratio_pct - a.upl_ratio_pct;
    if (STATE.posSort === "ctime") return b.c_time - a.c_time;
    return b.notional_usd - a.notional_usd;
  });

  if (!rows.length) {
    swapListEl.innerHTML = '<div class="empty-state">沒有符合篩選條件的合約持倉</div>';
  } else {
    swapListEl.innerHTML = rows.map((p) => {
      const sideLabel = p.pos_side === "long" ? "做多" : "做空";
      const sideCls = p.pos_side === "long" ? "side-long" : "side-short";
      const slText = isFiniteNum(p.okx_sl_px) ? `停損 ${fmtPrice(p.okx_sl_px)}` : "停損 無掛單";
      const tpText = isFiniteNum(p.okx_tp_px) ? `止盈 ${fmtPrice(p.okx_tp_px)}` : "止盈 無掛單";
      const isOrphan = p.strategy.includes("未追蹤");

      const discLine = p.has_discrepancy
        ? `<div class="pos-disc-alert">⚠ 對帳不一致：OKX 持倉 ${escapeHtml(p.pos_raw)} 張 vs 帳本 ${fmtQty(p.ledger_sz)} 張（差 ${p.sz_diff >= 0 ? "+" : ""}${fmtQty(p.sz_diff)}）</div>`
        : "";

      return `
        <article class="pos-card ${p.has_discrepancy ? "has-disc" : ""}">
          <div class="pos-top">
            <div class="pos-title-left">
              <button type="button" class="coin-btn" data-kline-inst="${escapeHtml(p.inst_id)}" data-kline-side="${escapeHtml(p.pos_side)}">
                <span>${escapeHtml(p.coin)}</span>
                <span class="coin-inst-sub">${escapeHtml(p.inst_id)}</span>
              </button>
              <span class="side-tag ${sideCls}">${sideLabel}</span>
              <span class="lev-tag">${escapeHtml(p.lever || "-")}x ${escapeHtml(p.mgn_mode || "")}</span>
              <span class="strat-tag ${isOrphan ? "is-orphan" : ""}">${escapeHtml(p.strategy)}</span>
            </div>
            <div class="pos-top-right">
              <div class="upl-block tabular">
                <span class="upl-amt ${pnlCls(p.upl)}">${fmtSignedUsdt(p.upl, 2)}</span>
                <span class="upl-pct ${pnlCls(p.upl_ratio_pct)}">${p.upl_ratio_pct >= 0 ? "+" : ""}${p.upl_ratio_pct.toFixed(2)}%</span>
              </div>
              <button type="button" class="kline-open-btn" data-kline-inst="${escapeHtml(p.inst_id)}" data-kline-side="${escapeHtml(p.pos_side)}">📈 K線</button>
            </div>
          </div>

          <div class="pos-metrics-grid tabular">
            <div class="pm-cell">
              <span class="pm-label">數量 (OKX 張 / 幣數)</span>
              <span class="pm-val">${escapeHtml(p.pos_raw)} 張 <span class="dim">(${fmtQty(p.base_qty)} ${escapeHtml(p.coin)})</span></span>
            </div>
            <div class="pm-cell">
              <span class="pm-label">開倉均價 (OKX)</span>
              <span class="pm-val">${fmtPrice(p.avg_px)}</span>
            </div>
            <div class="pm-cell">
              <span class="pm-label">標記價 (OKX)</span>
              <span class="pm-val">${fmtPrice(p.mark_px)}</span>
            </div>
            <div class="pm-cell">
              <span class="pm-label">開倉時間 (台北)</span>
              <span class="pm-val">${escapeHtml(p.c_time_tpe || "無資料")}</span>
            </div>
            <div class="pm-cell">
              <span class="pm-label">停損 ／ 停利 (OKX 掛單)</span>
              <span class="pm-val">${escapeHtml(slText)} ／ ${escapeHtml(tpText)}</span>
            </div>
          </div>

          <div class="pos-footer">
            <div><strong>開倉原因：</strong>${escapeHtml(p.entry_reason)} <span class="dim">· 倉位價值 ${fmtNum(p.notional_usd, 2)} USD · 持倉已實現 ${fmtSignedUsdt(p.realized_pnl, 2)}（含費/資金費）</span></div>
            ${discLine}
          </div>
        </article>`;
    }).join("");
  }

  // 現貨持幣
  if (!allSpots.length) {
    spotListEl.innerHTML = '<div class="empty-state">目前無非 USDT 現貨持幣</div>';
  } else {
    spotListEl.innerHTML = allSpots.map((s) => {
      const hasCost = isFiniteNum(s.avg_cost_usdt);
      const hasUpl = isFiniteNum(s.ref_unrealized_pnl_usdt);
      const isAlert = s.has_discrepancy;
      return `
        <article class="pos-card ${isAlert ? "has-disc" : ""}">
          <div class="pos-top">
            <div class="pos-title-left">
              <button type="button" class="coin-btn" data-kline-spot="${escapeHtml(s.inst_id)}">
                <span>${escapeHtml(s.ccy)}</span>
                <span class="coin-inst-sub">${escapeHtml(s.inst_id)}</span>
              </button>
              <span class="side-tag side-spot">現貨持幣</span>
              <span class="strat-tag ${isAlert ? "is-orphan" : ""}">${escapeHtml(s.strategy)}</span>
            </div>
            <div class="pos-top-right">
              <div class="upl-block tabular">
                <span class="upl-amt">${fmtNum(s.eq_usd, 2)} USD</span>
                <span class="upl-pct ${hasUpl ? pnlCls(s.ref_unrealized_pnl_usdt) : "dim"}">${hasUpl ? `推算浮動 ${fmtSignedUsdt(s.ref_unrealized_pnl_usdt, 2)}` : "無成本資料"}</span>
              </div>
              <button type="button" class="kline-open-btn" data-kline-spot="${escapeHtml(s.inst_id)}">📈 K線</button>
            </div>
          </div>

          <div class="pos-metrics-grid tabular">
            <div class="pm-cell">
              <span class="pm-label">OKX 實際數量 (eq)</span>
              <span class="pm-val">${fmtQty(s.eq)} ${escapeHtml(s.ccy)}</span>
            </div>
            <div class="pm-cell">
              <span class="pm-label">買入均價 (成交推算)</span>
              <span class="pm-val">${hasCost ? fmtPrice(s.avg_cost_usdt) : "無成本資料"}</span>
            </div>
            <div class="pm-cell">
              <span class="pm-label">最新市價 (OKX)</span>
              <span class="pm-val">${fmtPrice(s.last_px)}</span>
            </div>
            <div class="pm-cell">
              <span class="pm-label">帳本紀錄數量</span>
              <span class="pm-val ${isAlert ? "neg" : ""}">${fmtQty(s.ledger_qty)} ${escapeHtml(s.ccy)}</span>
            </div>
            <div class="pm-cell">
              <span class="pm-label">開倉時間 ／ 停損停利</span>
              <span class="pm-val">${escapeHtml(s.entry_time_tpe)} ／ 無掛單</span>
            </div>
          </div>

          <div class="pos-footer">
            <div><strong>開倉原因：</strong>${escapeHtml(s.entry_reason)}</div>
            ${isAlert ? `<div class="pos-disc-alert">⚠ 對帳不一致：OKX 現貨 ${fmtQty(s.eq)} vs 帳本 ${fmtQty(s.ledger_qty)}（差 ${s.qty_diff >= 0 ? "+" : ""}${fmtQty(s.qty_diff)} ${escapeHtml(s.ccy)}）</div>` : ""}
          </div>
        </article>`;
    }).join("");
  }

  const dust = pv.spot_dust || [];
  if (dust.length) {
    dustEl.hidden = false;
    dustEl.textContent = `另有極小額零頭餘額（估值 < 0.01 USD）：${dust.map((d) => `${d.ccy} ${d.eq}`).join("、")}`;
  } else {
    dustEl.hidden = true;
  }

  const nonBotSpotEl = document.getElementById("non-bot-spot-note");
  const nonBotOps = pv.non_bot_operations || STATE.reconciliation?.non_bot_operations || [];
  if (nonBotSpotEl) {
    if (nonBotOps.length) {
      nonBotSpotEl.hidden = false;
      nonBotSpotEl.textContent = `非機器人操作註記：${nonBotOps.map((op) => op.note || `${op.time_tpe} ${op.inst_id} (${op.label})`).join("；")}`;
    } else {
      nonBotSpotEl.hidden = true;
    }
  }
}

/* ==================== 頁籤 2：成交紀錄（OKX 原始明細） ==================== */
function renderFills() {
  const all = STATE.parsedFills || [];
  document.getElementById("tab-cnt-fills").textContent = String(all.length);
  document.getElementById("ff-all").textContent = String(all.length);
  document.getElementById("ff-swap").textContent = String(all.filter((f) => f.instType === "SWAP").length);
  document.getElementById("ff-spot").textContent = String(all.filter((f) => f.instType === "SPOT").length);

  const q = STATE.fillsSearch.trim().toLowerCase();
  const filtered = all.filter((f) => {
    if (STATE.fillsType === "SWAP" && f.instType !== "SWAP") return false;
    if (STATE.fillsType === "SPOT" && f.instType !== "SPOT") return false;
    if (STATE.fillsType === "close" && !f.isClose) return false;
    if (q) {
      const hay = `${f.instId} ${f.ordId} ${f.tradeId} ${f.clOrdId} ${f.action} ${f.strategy}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  const totalPages = Math.max(1, Math.ceil(filtered.length / STATE.fillsPageSize));
  if (STATE.fillsPage > totalPages) STATE.fillsPage = totalPages;
  const start = (STATE.fillsPage - 1) * STATE.fillsPageSize;
  const slice = filtered.slice(start, start + STATE.fillsPageSize);

  const listEl = document.getElementById("fills-list");
  if (!slice.length) {
    listEl.innerHTML = '<div class="empty-state">查無符合條件的 OKX 成交明細</div>';
  } else {
    listEl.innerHTML = slice.map((f) => {
      const actCls =
        f.action === "開多" || f.action === "現貨買進"
          ? "side-long"
          : f.action === "開空" || f.action === "現貨賣出"
          ? "side-short"
          : "side-spot";
      const pnlHtml =
        f.instType === "SPOT"
          ? '<span class="dim">無資料（OKX 現貨無此欄位）</span>'
          : `<span class="${pnlCls(f.fillPnl)}">${fmtSignedUsdt(f.fillPnl, 4)}</span>`;

      return `
        <article class="fill-card">
          <div class="fill-head">
            <div class="fill-head-left">
              <span class="fill-inst">${escapeHtml(f.instId)}</span>
              <span class="side-tag ${actCls}">${escapeHtml(f.action)}</span>
              <span class="lev-tag">${escapeHtml(f.instType)}</span>
              <span class="strat-tag">${escapeHtml(f.strategy)}</span>
            </div>
            <span class="fill-time tabular">${escapeHtml(f.timeTpe)} (台北)</span>
          </div>

          <div class="fill-grid tabular">
            <div class="pm-cell">
              <span class="pm-label">成交價格</span>
              <span class="pm-val">${fmtPrice(f.fillPx)}</span>
            </div>
            <div class="pm-cell">
              <span class="pm-label">成交數量</span>
              <span class="pm-val">${escapeHtml(f.fillSz)}</span>
            </div>
            <div class="pm-cell">
              <span class="pm-label">手續費與幣別</span>
              <span class="pm-val neg">${escapeHtml(f.fee)} ${escapeHtml(f.feeCcy)}</span>
            </div>
            <div class="pm-cell">
              <span class="pm-label">已實現損益 (OKX)</span>
              <span class="pm-val">${pnlHtml}</span>
            </div>
          </div>

          <div class="fill-ids-row mono">
            <span class="id-chip">
              <span>ordId: ${escapeHtml(f.ordId || "無資料")}</span>
              ${f.ordId ? `<button type="button" class="copy-btn" data-copy="${escapeHtml(f.ordId)}" data-copy-lbl="ordId">複製</button>` : ""}
            </span>
            <span class="id-chip">
              <span>tradeId: ${escapeHtml(f.tradeId || "無資料")}</span>
              ${f.tradeId ? `<button type="button" class="copy-btn" data-copy="${escapeHtml(f.tradeId)}" data-copy-lbl="tradeId">複製</button>` : ""}
            </span>
            ${f.clOrdId ? `<span class="id-chip">clOrdId: ${escapeHtml(f.clOrdId)}</span>` : ""}
          </div>
        </article>`;
    }).join("");
  }

  document.getElementById("fills-page-info").textContent =
    `第 ${STATE.fillsPage} / ${totalPages} 頁（共 ${filtered.length.toLocaleString("zh-TW")} 筆）`;
  document.getElementById("fills-prev-btn").disabled = STATE.fillsPage <= 1;
  document.getElementById("fills-next-btn").disabled = STATE.fillsPage >= totalPages;
}

/* ==================== 頁籤 3：對帳差異清單 ==================== */
function renderReconcileTab() {
  const rec = STATE.reconciliation;
  const box = document.getElementById("recon-summary-box");
  const cmpEl = document.getElementById("recon-compare-list");
  const listEl = document.getElementById("disc-list");
  const limEl = document.getElementById("okx-limitations-list");

  if (!rec) {
    box.textContent = "尚未載入對帳報告（無資料）";
    cmpEl.innerHTML = "";
    listEl.innerHTML = '<div class="empty-state">無資料</div>';
    return;
  }

  const cnt = Number(rec.inconsistency_count || 0);
  const okx = rec.okx_summary || {};
  const led = rec.ledger_reference || {};
  const ps = rec.trade_pairings_summary || {};

  box.className = `recon-summary-box ${cnt === 0 ? "is-ok" : "is-error"}`;
  box.innerHTML =
    `<div><strong>最後對帳時間：</strong>${escapeHtml(rec.checked_at_tpe)} · <strong>結果：</strong>` +
    `<span class="${cnt === 0 ? "pos" : "neg"}">${cnt === 0 ? "已與 OKX 對帳一致" : escapeHtml(rec.status_label)}</span></div>` +
    `<div style="margin-top:4px;color:#9aa7bc;font-size:12px;">` +
    `帳本歷史平倉配對：共 ${ps.total_ledger_closed_trades || 0} 筆，成功配對 OKX 訂單 ${ps.matched_count || 0} 筆，未配對 ${ps.unmatched_count || 0} 筆（帳本自帶 ordId 筆數：${ps.had_ord_id_in_ledger || 0} 筆）· ` +
    `OKX USDT 帳單流水校驗誤差：${fmtNum(okx.usdt_bills_identity_diff, 6)} USDT</div>`;

  // 並排對照表
  const ledSwapNet = isFiniteNum(led.swap_net_realized_pnl_usdt) ? Number(led.swap_net_realized_pnl_usdt) : Number(led.summary_realized_pnl_usdt || 0);
  const ledFund = isFiniteNum(led.swap_funding_net_usdt) ? Number(led.swap_funding_net_usdt) : null;
  const compareRows = [
    {
      name: "帳戶總權益 (totalEq)",
      sub: "OKX 全幣種合計 USD",
      okxVal: `${fmtNum(okx.total_eq_usd, 4)} USD`,
      ledVal: isFiniteNum(led.last_equity_usdt) ? `${fmtNum(led.last_equity_usdt, 4)} USDT` : "無資料",
      diff: isFiniteNum(led.last_equity_usdt) ? `${(led.last_equity_usdt - okx.total_eq_usd >= 0 ? "+" : "")}${fmtNum(led.last_equity_usdt - okx.total_eq_usd, 4)}` : "—",
      mismatch: isFiniteNum(led.last_equity_usdt) && Math.abs(led.last_equity_usdt - okx.total_eq_usd) > 5.0,
    },
    {
      name: "USDT 可用餘額 (availBal)",
      sub: "OKX details[USDT].availBal",
      okxVal: `${fmtNum(okx.usdt_avail_bal, 4)} USDT`,
      ledVal: isFiniteNum(led.avail_bal_usdt) ? `${fmtNum(led.avail_bal_usdt, 4)} USDT` : "無資料（帳本未記錄）",
      diff: isFiniteNum(led.avail_bal_usdt) ? fmtSignedUsdt(Number(led.avail_bal_usdt) - Number(okx.usdt_avail_bal), 4) : "帳本缺欄位",
      mismatch: isFiniteNum(led.avail_bal_usdt) && Math.abs(Number(led.avail_bal_usdt) - Number(okx.usdt_avail_bal)) > 5.0,
    },
    {
      name: "合約累計已實現（含費與資金費）",
      sub: "OKX bills type=2,8,9 淨額 vs 帳本合約平倉＋開倉費＋資金費",
      okxVal: fmtSignedUsdt(okx.swap_net_realized_pnl_usdt, 4),
      ledVal: `${fmtSignedUsdt(ledSwapNet, 4)}（明細 ${fmtSignedUsdt(led.closed_trades_pnl_sum_usdt, 2)}）`,
      diff: fmtSignedUsdt(ledSwapNet - okx.swap_net_realized_pnl_usdt, 4),
      mismatch: Math.abs(ledSwapNet - okx.swap_net_realized_pnl_usdt) > 0.05,
    },
    {
      name: "現貨推算已實現（不含初始贈送資產）",
      sub: "OKX 現貨成交加權平均法推算",
      okxVal: fmtSignedUsdt(okx.spot_realized_pnl_from_fills_usdt, 4),
      ledVal: isFiniteNum(led.closed_trades_spot_pnl_sum_usdt) ? fmtSignedUsdt(led.closed_trades_spot_pnl_sum_usdt, 4) : "無資料",
      diff: isFiniteNum(led.closed_trades_spot_pnl_sum_usdt) ? fmtSignedUsdt(Number(led.closed_trades_spot_pnl_sum_usdt) - Number(okx.spot_realized_pnl_from_fills_usdt), 4) : "—",
      mismatch: isFiniteNum(led.closed_trades_spot_pnl_sum_usdt) && Math.abs(Number(led.closed_trades_spot_pnl_sum_usdt) - Number(okx.spot_realized_pnl_from_fills_usdt)) > 0.05,
    },
    {
      name: "未實現損益 (UPL)",
      sub: "OKX details[USDT].upl（僅合約；現貨另列）",
      okxVal: fmtSignedUsdt(okx.usdt_upl, 4),
      ledVal: fmtSignedUsdt(led.last_unrealized_pnl_usdt, 4),
      diff: fmtSignedUsdt((led.last_unrealized_pnl_usdt || 0) - okx.usdt_upl, 4),
      mismatch: Math.abs((led.last_unrealized_pnl_usdt || 0) - okx.usdt_upl) > 2.0,
    },
    {
      name: "USDT 手續費（合約＋現貨賣單）",
      sub: "OKX bills 實扣 USDT 手續費",
      okxVal: fmtSignedUsdt((okx.swap_fees_usdt || 0) + (okx.spot_usdt_fees || 0), 4),
      ledVal: fmtSignedUsdt(led.closed_trades_fee_sum_usdt, 4),
      diff: fmtSignedUsdt((led.closed_trades_fee_sum_usdt || 0) - ((okx.swap_fees_usdt || 0) + (okx.spot_usdt_fees || 0)), 4),
      mismatch: Math.abs((led.closed_trades_fee_sum_usdt || 0) - ((okx.swap_fees_usdt || 0) + (okx.spot_usdt_fees || 0))) > 0.05,
    },
    {
      name: "資金費淨額 (bills type=8)",
      sub: `收入 ${fmtSignedUsdt(okx.swap_funding_received_usdt)} / 支出 ${fmtSignedUsdt(okx.swap_funding_paid_usdt)}`,
      okxVal: fmtSignedUsdt(okx.swap_funding_net_usdt, 4),
      ledVal: ledFund !== null ? fmtSignedUsdt(ledFund, 4) : "無資料（帳本未獨立記帳）",
      diff: fmtSignedUsdt((ledFund || 0) - (okx.swap_funding_net_usdt || 0), 4),
      mismatch: Math.abs((ledFund || 0) - (okx.swap_funding_net_usdt || 0)) > 0.05,
    },
    {
      name: "開倉合約檔數",
      sub: "OKX positions vs 帳本獨立合約鍵",
      okxVal: `${okx.open_positions_count} 檔`,
      ledVal: `${led.ledger_swap_positions_count} 檔`,
      diff: `${(led.ledger_swap_positions_count || 0) - (okx.open_positions_count || 0)} 檔`,
      mismatch: (led.ledger_swap_positions_count || 0) !== (okx.open_positions_count || 0),
    },
  ];

  cmpEl.innerHTML = compareRows.map((r) => `
    <div class="cmp-row tabular ${r.mismatch ? "is-mismatch" : ""}">
      <div><span class="cmp-label">${escapeHtml(r.name)}</span><span class="cmp-sub">${escapeHtml(r.sub)}</span></div>
      <div class="pm-cell"><span class="pm-label">OKX 原值</span><strong>${escapeHtml(r.okxVal)}</strong></div>
      <div class="pm-cell"><span class="pm-label">帳本參考</span><span class="${r.mismatch ? "neg" : "dim"}">${escapeHtml(r.ledVal)}</span></div>
      <div class="pm-cell"><span class="pm-label">差額</span><strong class="${r.mismatch ? "neg" : "pos"}">${escapeHtml(r.diff)}</strong></div>
      <div><span class="side-tag ${r.mismatch ? "side-short" : "side-long"}">${r.mismatch ? "對不上" : "一致"}</span></div>
    </div>`).join("");

  // 差異清單篩選
  const q = STATE.discSearch.trim().toLowerCase();
  const discs = (rec.discrepancies || []).filter((d) => {
    if (STATE.discCat !== "all" && d.category !== STATE.discCat) return false;
    if (q) {
      const hay = `${d.category} ${d.item} ${d.field} ${d.ledger_value} ${d.okx_value} ${d.reason}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  if (!discs.length) {
    listEl.innerHTML = '<div class="empty-state">已與 OKX 對帳一致，目前無任何不一致項目</div>';
  } else {
    listEl.innerHTML = discs.map((d, idx) => {
      const sev = d.severity || "warning";
      const sevTxt = sev === "error" ? "不一致" : sev === "warning" ? "偏差警示" : "缺欄位補充";
      return `
        <article class="disc-card sev-${escapeHtml(sev)}">
          <div class="disc-head">
            <div>
              <span class="disc-cat">${escapeHtml(d.category)}</span>
              <span class="disc-item-title">#${idx + 1} ${escapeHtml(d.item)}</span>
            </div>
            <span class="disc-sev sev-${escapeHtml(sev)}">${sevTxt}</span>
          </div>
          <div class="disc-values tabular">
            <div class="pm-cell"><span class="pm-label">欄位</span><span class="pm-val">${escapeHtml(d.field)}</span></div>
            <div class="pm-cell"><span class="pm-label">帳本值</span><span class="pm-val neg">${escapeHtml(String(d.ledger_value))}</span></div>
            <div class="pm-cell"><span class="pm-label">OKX 原值</span><span class="pm-val pos">${escapeHtml(String(d.okx_value))}</span></div>
            <div class="pm-cell"><span class="pm-label">差多少</span><span class="pm-val ${sev === "error" ? "neg" : "warn"}">${escapeHtml(String(d.diff))}</span></div>
          </div>
          <div class="disc-reason"><strong>原因：</strong>${escapeHtml(d.reason)}</div>
        </article>`;
    }).join("");
  }

  // 非機器人操作紀錄
  const nonBotEl = document.getElementById("non-bot-ops-list");
  const nonBotOps = rec.non_bot_operations || [];
  if (nonBotEl) {
    if (!nonBotOps.length) {
      nonBotEl.innerHTML = '<div class="empty-state">目前無非機器人操作紀錄</div>';
    } else {
      nonBotEl.innerHTML = nonBotOps.map((op) => `
        <article class="disc-card sev-info">
          <div class="disc-head">
            <div>
              <span class="disc-cat">${escapeHtml(op.label || "非機器人操作")}</span>
              <span class="disc-item-title">${escapeHtml(op.inst_id || op.ccy || "")} 賣出 ${fmtQty(op.qty)} ${escapeHtml(op.ccy || "")}</span>
            </div>
            <span class="disc-sev sev-info">${escapeHtml(op.time_tpe || "")}</span>
          </div>
          <div class="disc-values tabular">
            <div class="pm-cell"><span class="pm-label">ordId</span><span class="pm-val mono">${escapeHtml(op.ord_id || "無資料")}</span></div>
            <div class="pm-cell"><span class="pm-label">clOrdId</span><span class="pm-val mono">${escapeHtml(op.cl_ord_id || "(空，手動操作)")}</span></div>
            <div class="pm-cell"><span class="pm-label">成交淨價款</span><span class="pm-val">${isFiniteNum(op.proceeds_usdt) ? `${fmtNum(op.proceeds_usdt, 2)} USDT` : "無資料"}</span></div>
            <div class="pm-cell"><span class="pm-label">手續費</span><span class="pm-val neg">${isFiniteNum(op.fee_usdt) ? `${fmtNum(op.fee_usdt, 4)} USDT` : "無資料"}</span></div>
          </div>
          <div class="disc-reason"><strong>說明：</strong>${escapeHtml(op.note || "")}</div>
        </article>`).join("");
    }
  }

  const unrec = rec.unreconcilable_items || [];
  if (unrec.length) {
    limEl.innerHTML = unrec
      .map((u) => `<li><strong>【${escapeHtml(u.status || "無法對帳")}】${escapeHtml(u.item)}：</strong>${escapeHtml(u.reason)}</li>`)
      .join("");
  } else {
    limEl.innerHTML = (rec.okx_limitations || [])
      .map((line) => `<li>${escapeHtml(line)}</li>`)
      .join("");
  }
}

/* ==================== K 線圖彈窗（標出進場點） ==================== */
async function fetchOkxCandles(instId, bar, entryTs) {
  const fetchPage = async (url) => {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 8000);
    try {
      const r = await fetch(url, { signal: controller.signal });
      if (!r.ok) return [];
      const j = await r.json();
      return j && j.code === "0" && Array.isArray(j.data) ? j.data : [];
    } catch {
      return [];
    } finally {
      clearTimeout(timer);
    }
  };

  const map = new Map();
  const ingest = (rows) => {
    for (const r of rows) {
      const ts = Number(r[0]);
      const o = Number(r[1]);
      const h = Number(r[2]);
      const l = Number(r[3]);
      const c = Number(r[4]);
      const v = Number(r[5] || 0);
      if (Number.isFinite(ts) && o > 0 && h > 0 && l > 0 && c > 0) {
        map.set(ts, { ts, o, h, l, c, v });
      }
    }
  };

  const primary = await fetchPage(
    `https://www.okx.com/api/v5/market/candles?instId=${encodeURIComponent(instId)}&bar=${encodeURIComponent(bar)}&limit=120`
  );
  ingest(primary);

  // 若開倉時間早於目前抓到的最舊 K 棒，往回補抓最多 2 頁 history-candles 讓進場點出現在圖上
  if (entryTs > 0 && map.size > 0) {
    for (let p = 0; p < 2; p++) {
      const oldest = Math.min(...map.keys());
      if (oldest <= entryTs) break;
      const older = await fetchPage(
        `https://www.okx.com/api/v5/market/history-candles?instId=${encodeURIComponent(instId)}&bar=${encodeURIComponent(bar)}&after=${oldest}&limit=100`
      );
      if (!older.length) break;
      const before = map.size;
      ingest(older);
      if (map.size === before) break;
    }
  }

  let sorted = Array.from(map.values()).sort((a, b) => a.ts - b.ts);
  if (sorted.length > 160) {
    sorted = sorted.slice(-160);
  }
  return sorted;
}

function drawKlineCanvas() {
  const canvas = document.getElementById("kline-canvas");
  const target = STATE.klineTarget;
  const candles = STATE.klineCandles || [];
  if (!canvas || !target || candles.length < 2) return;

  const dpr = window.devicePixelRatio || 1;
  const rect = canvas.parentElement.getBoundingClientRect();
  const width = Math.max(280, rect.width - 16);
  const height = 340;
  canvas.width = Math.floor(width * dpr);
  canvas.height = Math.floor(height * dpr);
  canvas.style.width = `${width}px`;
  canvas.style.height = `${height}px`;

  const ctx = canvas.getContext("2d");
  ctx.scale(dpr, dpr);
  ctx.clearRect(0, 0, width, height);

  const pad = { top: 20, right: 78, bottom: 28, left: 12 };
  const plotW = width - pad.left - pad.right;
  const plotH = height - pad.top - pad.bottom;

  let minP = Math.min(...candles.map((c) => c.l));
  let maxP = Math.max(...candles.map((c) => c.h));
  if (isFiniteNum(target.entryPx) && target.entryPx > 0) {
    minP = Math.min(minP, target.entryPx);
    maxP = Math.max(maxP, target.entryPx);
  }
  if (isFiniteNum(target.markPx) && target.markPx > 0) {
    minP = Math.min(minP, target.markPx);
    maxP = Math.max(maxP, target.markPx);
  }
  if (isFiniteNum(target.slPx) && target.slPx > 0) {
    // 若停損價在合理範圍內也納入 Y 軸
    if (target.slPx <= maxP * 1.45 && target.slPx >= minP * 0.55) {
      minP = Math.min(minP, target.slPx);
      maxP = Math.max(maxP, target.slPx);
    }
  }
  const margin = (maxP - minP) * 0.08 || maxP * 0.02;
  minP -= margin;
  maxP += margin;

  const stepX = plotW / candles.length;
  const bodyW = Math.max(2, Math.min(10, stepX * 0.62));
  const xOf = (i) => pad.left + stepX * i + stepX * 0.5;
  const yOf = (p) => pad.top + ((maxP - p) / Math.max(1e-12, maxP - minP)) * plotH;

  // 水平格線與右側價位刻度
  ctx.strokeStyle = "rgba(255,255,255,0.06)";
  ctx.lineWidth = 1;
  ctx.fillStyle = "#8a99b0";
  ctx.font = "11px JetBrains Mono, monospace";
  ctx.textAlign = "left";
  ctx.textBaseline = "middle";
  for (let g = 0; g <= 4; g++) {
    const p = minP + ((maxP - minP) * (4 - g)) / 4;
    const y = pad.top + (plotH * g) / 4;
    ctx.beginPath();
    ctx.moveTo(pad.left, y);
    ctx.lineTo(width - pad.right, y);
    ctx.stroke();
    ctx.fillText(fmtPrice(p), width - pad.right + 6, y);
  }

  // 畫蠟燭
  candles.forEach((c, i) => {
    const x = xOf(i);
    const up = c.c >= c.o;
    const col = up ? "#00c896" : "#f2495e";
    ctx.strokeStyle = col;
    ctx.fillStyle = col;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(x, yOf(c.h));
    ctx.lineTo(x, yOf(c.l));
    ctx.stroke();

    const yO = yOf(c.o);
    const yC = yOf(c.c);
    const top = Math.min(yO, yC);
    const h = Math.max(1.5, Math.abs(yC - yO));
    ctx.fillRect(x - bodyW / 2, top, bodyW, h);
  });

  // 畫價格參考線（進場價、標記價、停損價），自動錯開相近價格的左側文字避免重疊
  const usedLeftLabelYs = [];
  const drawHLine = (price, color, label, dashed = true) => {
    if (!isFiniteNum(price) || price <= 0) return;
    const y = yOf(price);
    if (y < pad.top - 4 || y > pad.top + plotH + 4) return;
    ctx.save();
    ctx.strokeStyle = color;
    ctx.lineWidth = 1.4;
    if (dashed) ctx.setLineDash([5, 4]);
    ctx.beginPath();
    ctx.moveTo(pad.left, y);
    ctx.lineTo(width - pad.right, y);
    ctx.stroke();
    ctx.setLineDash([]);

    // 右側標籤膠囊
    ctx.fillStyle = color;
    ctx.fillRect(width - pad.right + 2, y - 9, pad.right - 4, 18);
    ctx.fillStyle = "#080b10";
    ctx.font = "bold 10px Inter, sans-serif";
    ctx.textAlign = "left";
    ctx.textBaseline = "middle";
    ctx.fillText(fmtPrice(price), width - pad.right + 5, y);

    // 左側小字（避免相近價位重疊）
    let ly = Math.max(pad.top + 10, y - 10);
    for (let guard = 0; guard < 4; guard++) {
      if (usedLeftLabelYs.every((prev) => Math.abs(prev - ly) >= 15)) break;
      ly += 16;
      if (ly > pad.top + plotH - 8) ly = Math.max(pad.top + 10, y - 26);
    }
    usedLeftLabelYs.push(ly);
    ctx.fillStyle = "rgba(11, 15, 22, 0.82)";
    ctx.font = "bold 11px Noto Sans TC, sans-serif";
    const text = `${label} ${fmtPrice(price)}`;
    const tw = ctx.measureText(text).width + 8;
    ctx.fillRect(pad.left + 4, ly - 8, tw, 15);
    ctx.fillStyle = color;
    ctx.fillText(text, pad.left + 8, ly);
    ctx.restore();
  };

  drawHLine(target.markPx, "#38bdf8", "標記價", true);
  drawHLine(target.slPx, "#f2495e", "OKX 停損", true);
  drawHLine(target.entryPx, "#f5a524", "進場均價", true);

  // 標出進場點箭頭（找最接近 entryTs 的 K 棒）
  if (isFiniteNum(target.entryTs) && target.entryTs > 0 && isFiniteNum(target.entryPx) && target.entryPx > 0) {
    let bestIdx = -1;
    let bestDiff = Infinity;
    candles.forEach((c, i) => {
      const diff = Math.abs(c.ts - target.entryTs);
      if (diff < bestDiff) {
        bestDiff = diff;
        bestIdx = i;
      }
    });
    if (bestIdx >= 0) {
      const ex = xOf(bestIdx);
      const ey = yOf(target.entryPx);
      const isShort = target.posSide === "short";
      ctx.save();
      // 垂直淡虛線
      ctx.strokeStyle = "rgba(245, 165, 36, 0.45)";
      ctx.setLineDash([3, 3]);
      ctx.beginPath();
      ctx.moveTo(ex, pad.top);
      ctx.lineTo(ex, pad.top + plotH);
      ctx.stroke();
      ctx.setLineDash([]);

      // 進場圓點與三角形
      ctx.fillStyle = "#f5a524";
      ctx.beginPath();
      ctx.arc(ex, ey, 5.5, 0, Math.PI * 2);
      ctx.fill();
      ctx.strokeStyle = "#080b10";
      ctx.lineWidth = 1.8;
      ctx.stroke();

      const tag = isShort ? "▼ 進場(空)" : "▲ 進場(多)";
      ctx.font = "bold 11px Noto Sans TC, sans-serif";
      const tw = ctx.measureText(tag).width + 12;
      const bx = Math.min(width - pad.right - tw - 4, Math.max(pad.left + 4, ex - tw / 2));
      const by = isShort ? Math.max(pad.top + 4, ey - 28) : Math.min(pad.top + plotH - 22, ey + 11);
      ctx.fillStyle = "#f5a524";
      ctx.fillRect(bx, by, tw, 19);
      ctx.fillStyle = "#080b10";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(tag, bx + tw / 2, by + 9.5);
      ctx.restore();
    }
  }

  // X 軸時間刻度
  ctx.fillStyle = "#6c7a90";
  ctx.font = "11px Inter, sans-serif";
  ctx.textAlign = "center";
  ctx.textBaseline = "top";
  const xTicks = Math.min(5, candles.length);
  for (let t = 0; t < xTicks; t++) {
    const idx = Math.round((t * (candles.length - 1)) / Math.max(1, xTicks - 1));
    ctx.fillText(fmtShortTaipeiMs(candles[idx].ts), xOf(idx), pad.top + plotH + 7);
  }

  // Tooltip
  const tooltip = document.getElementById("kline-tooltip");
  canvas.onmousemove = (ev) => {
    const r = canvas.getBoundingClientRect();
    const mx = ev.clientX - r.left;
    const idx = Math.max(0, Math.min(candles.length - 1, Math.floor((mx - pad.left) / Math.max(1, stepX))));
    const c = candles[idx];
    const chg = ((c.c - c.o) / c.o) * 100;
    tooltip.innerHTML =
      `<div style="color:#9aa7bc">${escapeHtml(fmtTaipeiMs(c.ts))} (台北)</div>` +
      `<div>開 ${fmtPrice(c.o)} · 高 ${fmtPrice(c.h)}</div>` +
      `<div>低 ${fmtPrice(c.l)} · 收 <strong class="${chg >= 0 ? "pos" : "neg"}">${fmtPrice(c.c)} (${chg >= 0 ? "+" : ""}${chg.toFixed(2)}%)</strong></div>`;
    tooltip.style.display = "block";
    const tx = Math.min(width - 210, Math.max(10, xOf(idx) + 12));
    tooltip.style.left = `${tx}px`;
    tooltip.style.top = "12px";
  };
  canvas.onmouseleave = () => {
    tooltip.style.display = "none";
  };
}

async function openKlineModal(target) {
  STATE.klineTarget = target;
  const modal = document.getElementById("kline-modal");
  const statusEl = document.getElementById("kline-status");
  document.getElementById("kline-modal-title").textContent =
    `${target.instId}（${target.sideLabel}）· ${target.strategy}`;
  document.getElementById("kline-modal-sub").textContent =
    `開倉時間：${target.entryTimeTpe} · 開倉均價：${isFiniteNum(target.entryPx) ? fmtPrice(target.entryPx) : "無成本資料"} · 標記/最新價：${fmtPrice(target.markPx)}`;

  document.getElementById("kline-legend").innerHTML =
    `<span><i class="kl-dot" style="background:#f5a524"></i>進場點 ${isFiniteNum(target.entryPx) ? fmtPrice(target.entryPx) : "無資料"}</span>` +
    `<span><i class="kl-dot" style="background:#38bdf8"></i>標記/市價 ${fmtPrice(target.markPx)}</span>` +
    (isFiniteNum(target.slPx) ? `<span><i class="kl-dot" style="background:#f2495e"></i>停損 ${fmtPrice(target.slPx)}</span>` : "");

  document.getElementById("kline-meta-grid").innerHTML = `
    <div class="pm-cell"><span class="pm-label">持倉數量 (OKX)</span><span class="pm-val">${escapeHtml(target.qtyLabel)}</span></div>
    <div class="pm-cell"><span class="pm-label">未實現損益</span><span class="pm-val ${isFiniteNum(target.upl) ? pnlCls(target.upl) : "dim"}">${isFiniteNum(target.upl) ? fmtSignedUsdt(target.upl, 2) : "無資料"}</span></div>
    <div class="pm-cell"><span class="pm-label">停損 ／ 停利</span><span class="pm-val">${escapeHtml(target.slTpLabel)}</span></div>
    <div class="pm-cell"><span class="pm-label">開倉原因</span><span class="pm-val">${escapeHtml(target.entryReason)}</span></div>
  `;

  modal.hidden = false;
  await loadKlineForCurrentBar();
}

async function loadKlineForCurrentBar() {
  const target = STATE.klineTarget;
  if (!target) return;
  const statusEl = document.getElementById("kline-status");
  statusEl.textContent = `正在從 OKX 公開行情載入 ${target.instId} (${STATE.klineBar}) K 線...`;
  statusEl.hidden = false;

  const candles = await fetchOkxCandles(target.instId, STATE.klineBar, target.entryTs || 0);
  STATE.klineCandles = candles;
  if (candles.length < 2) {
    statusEl.textContent = `目前無法取得 ${target.instId} 的 OKX 公開 K 線資料，請稍後重試。`;
    statusEl.hidden = false;
    return;
  }
  statusEl.hidden = true;
  drawKlineCanvas();
}

/* ==================== 頁籤切換與互動事件 ==================== */
function switchTab(tabName) {
  STATE.activeTab = tabName;
  document.querySelectorAll(".tab-btn").forEach((b) => {
    const active = b.dataset.tab === tabName;
    b.classList.toggle("is-active", active);
    b.setAttribute("aria-selected", active ? "true" : "false");
  });
  document.querySelectorAll(".tab-panel").forEach((p) => {
    p.classList.toggle("is-active", p.id === `panel-${tabName}`);
  });
}

function bindEvents() {
  document.querySelectorAll(".tab-btn").forEach((b) => {
    b.addEventListener("click", () => switchTab(b.dataset.tab));
  });

  document.getElementById("recon-banner-btn").addEventListener("click", () => {
    switchTab("reconcile");
    document.querySelector(".main-tabs-card").scrollIntoView({ behavior: "smooth", block: "start" });
  });

  // 走勢圖區間
  document.querySelectorAll(".compact-head .range-btn").forEach((b) => {
    b.addEventListener("click", () => {
      STATE.chartRange = b.dataset.range;
      document.querySelectorAll(".compact-head .range-btn").forEach((x) => {
        x.classList.toggle("is-active", x === b);
        x.setAttribute("aria-selected", x === b ? "true" : "false");
      });
      renderEquityChart();
    });
  });

  // 持倉篩選／排序／搜尋
  document.getElementById("pos-filter-group").addEventListener("click", (ev) => {
    const btn = ev.target.closest(".pill-btn");
    if (!btn) return;
    STATE.posFilter = btn.dataset.filter;
    document.querySelectorAll("#pos-filter-group .pill-btn").forEach((x) => x.classList.toggle("is-active", x === btn));
    renderPositions();
  });
  document.getElementById("pos-sort").addEventListener("change", (ev) => {
    STATE.posSort = ev.target.value;
    renderPositions();
  });
  document.getElementById("pos-search").addEventListener("input", (ev) => {
    STATE.posSearch = ev.target.value;
    renderPositions();
  });

  // 點擊商品打開 K 線
  document.getElementById("panel-positions").addEventListener("click", (ev) => {
    const swapBtn = ev.target.closest("[data-kline-inst]");
    if (swapBtn) {
      const iid = swapBtn.dataset.klineInst;
      const side = swapBtn.dataset.klineSide;
      const pos = (STATE.positionsView?.swap_positions || []).find((p) => p.inst_id === iid && p.pos_side === side);
      if (pos) {
        openKlineModal({
          instId: pos.inst_id,
          posSide: pos.pos_side,
          sideLabel: pos.pos_side === "long" ? "永續做多" : "永續做空",
          strategy: pos.strategy,
          entryPx: pos.avg_px,
          markPx: pos.mark_px,
          slPx: pos.okx_sl_px,
          entryTs: pos.c_time,
          entryTimeTpe: pos.c_time_tpe,
          qtyLabel: `${pos.pos_raw} 張 (${fmtQty(pos.base_qty)} ${pos.coin})`,
          upl: pos.upl,
          slTpLabel: `${isFiniteNum(pos.okx_sl_px) ? fmtPrice(pos.okx_sl_px) : "無停損"} ／ ${isFiniteNum(pos.okx_tp_px) ? fmtPrice(pos.okx_tp_px) : "無止盈"}`,
          entryReason: pos.entry_reason,
        });
      }
      return;
    }
    const spotBtn = ev.target.closest("[data-kline-spot]");
    if (spotBtn) {
      const iid = spotBtn.dataset.klineSpot;
      const sp = (STATE.positionsView?.spot_holdings || []).find((s) => s.inst_id === iid);
      if (sp) {
        openKlineModal({
          instId: sp.inst_id,
          posSide: "long",
          sideLabel: "現貨持幣",
          strategy: sp.strategy,
          entryPx: sp.avg_cost_usdt,
          markPx: sp.last_px,
          slPx: null,
          entryTs: sp.entry_ts,
          entryTimeTpe: sp.entry_time_tpe,
          qtyLabel: `${fmtQty(sp.eq)} ${sp.ccy} (${fmtNum(sp.eq_usd, 2)} USD)`,
          upl: sp.ref_unrealized_pnl_usdt,
          slTpLabel: "現貨無掛單",
          entryReason: sp.entry_reason,
        });
      }
    }
  });

  // 成交篩選／搜尋／分頁／複製編號
  document.getElementById("fills-type-group").addEventListener("click", (ev) => {
    const btn = ev.target.closest(".pill-btn");
    if (!btn) return;
    STATE.fillsType = btn.dataset.ftype;
    STATE.fillsPage = 1;
    document.querySelectorAll("#fills-type-group .pill-btn").forEach((x) => x.classList.toggle("is-active", x === btn));
    renderFills();
  });
  document.getElementById("fills-search").addEventListener("input", (ev) => {
    STATE.fillsSearch = ev.target.value;
    STATE.fillsPage = 1;
    renderFills();
  });
  document.getElementById("fills-prev-btn").addEventListener("click", () => {
    if (STATE.fillsPage > 1) {
      STATE.fillsPage -= 1;
      renderFills();
    }
  });
  document.getElementById("fills-next-btn").addEventListener("click", () => {
    STATE.fillsPage += 1;
    renderFills();
  });
  document.getElementById("fills-list").addEventListener("click", (ev) => {
    const btn = ev.target.closest("[data-copy]");
    if (!btn) return;
    copyText(btn.dataset.copy, btn.dataset.copyLbl || "編號");
  });

  // 差異清單篩選
  document.getElementById("disc-cat-group").addEventListener("click", (ev) => {
    const btn = ev.target.closest(".pill-btn");
    if (!btn) return;
    STATE.discCat = btn.dataset.cat;
    document.querySelectorAll("#disc-cat-group .pill-btn").forEach((x) => x.classList.toggle("is-active", x === btn));
    renderReconcileTab();
  });
  document.getElementById("disc-search").addEventListener("input", (ev) => {
    STATE.discSearch = ev.target.value;
    renderReconcileTab();
  });

  // K 線彈窗控制
  const modal = document.getElementById("kline-modal");
  document.getElementById("kline-close-btn").addEventListener("click", () => {
    modal.hidden = true;
  });
  modal.addEventListener("click", (ev) => {
    if (ev.target === modal) modal.hidden = true;
  });
  document.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape" && !modal.hidden) modal.hidden = true;
  });
  document.getElementById("kline-bar-group").addEventListener("click", (ev) => {
    const btn = ev.target.closest(".range-btn");
    if (!btn) return;
    STATE.klineBar = btn.dataset.bar;
    document.querySelectorAll("#kline-bar-group .range-btn").forEach((x) => x.classList.toggle("is-active", x === btn));
    loadKlineForCurrentBar();
  });

  window.addEventListener("resize", () => {
    renderEquityChart();
    if (!modal.hidden) drawKlineCanvas();
  });
}

/* ==================== 初始化載入 ==================== */
async function init() {
  bindEvents();
  const [summary, equity, reconciliation, positionsView, rawFills, meta] = await Promise.all([
    fetchJson("data/summary.json", null),
    fetchJson("data/equity.json", []),
    fetchJson("data/okx_snapshot/reconciliation.json", null),
    fetchJson("data/okx_snapshot/positions_view.json", null),
    fetchJson("data/okx_snapshot/fills.json", []),
    fetchJson("data/okx_snapshot/meta.json", null),
  ]);

  STATE.summary = summary;
  STATE.equity = Array.isArray(equity) ? equity : [];
  STATE.reconciliation = reconciliation;
  STATE.positionsView = positionsView;
  STATE.rawFills = Array.isArray(rawFills) ? rawFills : [];
  STATE.parsedFills = parseRawFills(STATE.rawFills);
  STATE.meta = meta;

  renderHeaderAndKpis();
  renderEquityChart();
  renderPositions();
  renderFills();
  renderReconcileTab();
  if (window.AskQA && typeof window.AskQA.mount === "function") {
    window.AskQA.mount();
  }
}

document.addEventListener("DOMContentLoaded", init);
