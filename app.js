"use strict";

/* ==================== 小白名詞白話小抄 ==================== */
const GLOSSARY_ENTRIES = [
  {
    key: "hedge_ls",
    tag: "策略核心",
    tagCls: "gtag-cyan",
    term: "對沖／買強空弱",
    desc: "同時買最強的幣、放空最弱的幣；大盤一起跌時，空單賺的錢能幫多單擋子彈，賺的是「強弱差距」而不是猜大盤漲跌。",
  },
  {
    key: "carry",
    tag: "穩健收息",
    tagCls: "gtag-violet",
    term: "套利領息（收息）",
    desc: "同時買進現貨＋放空等值合約，幣價漲跌互相抵銷，專門穩穩領交易所每 8 小時發的利息。",
  },
  {
    key: "short",
    tag: "下跌獲利",
    tagCls: "gtag-red",
    term: "看跌放空",
    desc: "覺得會跌就先借來賣、等跌低再買回，跌越多賺越多；系統全部自動掛停損保護，不會無限硬扛。",
  },
  {
    key: "max_dd",
    tag: "風險指標",
    tagCls: "gtag-amber",
    term: "最大回撤（最慘曾回吐）",
    desc: "從帳戶賺最多的高點往下，最痛曾跌過幾 %；數字越小代表越抗跌、越睡得著。",
  },
  {
    key: "realized_vs_unrealized",
    tag: "損益分辨",
    tagCls: "gtag-green",
    term: "已落袋 vs 持倉浮動",
    desc: "已落袋是「賣掉真正進口袋的錢」；持倉浮動是「手上還沒賣、隨市價跳動的帳面賺賠」。",
  },
];

const GLOSSARY_MAP = Object.fromEntries(GLOSSARY_ENTRIES.map((g) => [g.key, g]));

/* ==================== 全域狀態 ==================== */
const STATE = {
  summary: null,
  equity: [],
  engines: [],
  positions: { engine1: [], engine2_spot: [], engine2_carry: [] },
  trades: [],
  unifiedHoldings: [],
  btcCandles: null, // [{ ts, open, close, confirm }] ascending
  chartRange: "all", // "7d" | "30d" | "all"
  showBtcOverlay: true,
  holdingsFilter: "all", // "all" | "long" | "short" | "carry"
  holdingsSort: "pnl", // "pnl" | "pct" | "notional"
  activeTab: "holdings", // "holdings" | "history" | "advanced"
  expandedKeys: new Set(),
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
  if (!isFiniteNum(v)) return "--";
  return Number(v).toLocaleString("zh-TW", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

function fmtSignedUsdt(v, digits = 2) {
  if (!isFiniteNum(v)) return "--";
  const n = Number(v);
  const sign = n > 0 ? "+" : "";
  return `${sign}${fmtNum(n, digits)} USDT`;
}

function fmtSignedDollar(v, digits = 0) {
  if (!isFiniteNum(v)) return "--";
  const n = Number(v);
  const sign = n > 0 ? "+" : n < 0 ? "-" : "";
  return `${sign}$${fmtNum(Math.abs(n), digits)}`;
}

function fmtSignedPct(v, digits = 2) {
  if (!isFiniteNum(v)) return "--";
  const n = Number(v);
  const sign = n > 0 ? "+" : "";
  return `${sign}${n.toFixed(digits)}%`;
}

function fmtPrice(v) {
  if (!isFiniteNum(v)) return "--";
  const n = Number(v);
  if (n === 0) return "0";
  const abs = Math.abs(n);
  let decimals;
  if (abs >= 1000) decimals = 2;
  else if (abs >= 1) decimals = 4;
  else {
    const exp = Math.floor(Math.log10(abs));
    decimals = Math.min(10, Math.max(4, 4 - 1 - exp));
  }
  const fixed = n.toFixed(decimals);
  return fixed.includes(".") ? fixed.replace(/\.?0+$/, "") : fixed;
}

function pnlClass(v) {
  if (!isFiniteNum(v)) return "";
  const n = Number(v);
  if (n > 0) return "pos";
  if (n < 0) return "neg";
  return "";
}

function shortDateFromTpe(tpeStr) {
  if (!tpeStr) return "--";
  const m = String(tpeStr).match(/^\d{4}-(\d{2})-(\d{2})\s+(\d{2}:\d{2})/);
  return m ? `${m[1]}/${m[2]} ${m[3]}` : String(tpeStr).replace(/\s*\(台北時間\)/, "");
}

function shortDateOnlyFromPt(pt) {
  if (!pt) return "";
  const full = pt.time_tpe || "";
  const m = full.match(/^\d{4}-(\d{2})-(\d{2})/);
  if (m) return `${m[1]}/${m[2]}`;
  return pt.time_short_tpe || full;
}

function shortTimeLabel(pt, includeHour) {
  if (!pt) return "";
  if (includeHour) {
    if (pt.time_short_tpe) return pt.time_short_tpe;
    return shortDateFromTpe(pt.time_tpe);
  }
  return shortDateOnlyFromPt(pt);
}

function extractCoin(instId) {
  if (!instId) return "--";
  const raw = String(instId).split("/")[0].trim();
  return raw.replace(/-USDT-SWAP$/i, "").replace(/-USDT$/i, "") || raw;
}

function plainSideInfo(side) {
  if (side === "long" || side === "spot") {
    return { label: "看漲買進", cls: "dir-long", filterKey: "long" };
  }
  if (side === "short") {
    return { label: "看跌放空", cls: "dir-short", filterKey: "short" };
  }
  if (side === "carry") {
    return { label: "收息套利", cls: "dir-carry", filterKey: "carry" };
  }
  return { label: side || "持倉", cls: "dir-long", filterKey: "long" };
}

function advDirHtml(side) {
  if (side === "long") return '<span class="pos">做多</span>';
  if (side === "short") return '<span class="neg">做空</span>';
  if (side === "spot") return '<span class="accent">現貨多</span>';
  if (side === "carry") return '<span class="purple">期現套利</span>';
  return escapeHtml(side || "-");
}

/* ==================== OKX 公開比特幣日線擷取 ==================== */
async function fetchOkxWithTimeout(url, timeoutMs = 6000) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const resp = await fetch(url, { signal: controller.signal });
    if (!resp.ok) return null;
    const json = await resp.json();
    if (!json || json.code !== "0" || !Array.isArray(json.data)) return null;
    return json.data;
  } catch {
    return null;
  } finally {
    clearTimeout(timer);
  }
}

async function fetchBtcDailyCandles(startTs) {
  if (!startTs) return null;
  try {
    const primary = await fetchOkxWithTimeout(
      "https://www.okx.com/api/v5/market/candles?instId=BTC-USDT&bar=1D&limit=300",
      6000
    );
    let rawRows = primary;
    if (!rawRows || !rawRows.length) {
      rawRows = await fetchOkxWithTimeout(
        "https://www.okx.com/api/v5/market/history-candles?instId=BTC-USDT&bar=1D&limit=100",
        6000
      );
    }
    if (!rawRows || !rawRows.length) return null;

    const byTs = new Map();
    const ingest = (rows) => {
      rows.forEach((r) => {
        const ts = Number(r[0]);
        const open = Number(r[1]);
        const close = Number(r[4]);
        const confirm = String(r[8] ?? "1");
        if (Number.isFinite(ts) && Number.isFinite(open) && Number.isFinite(close) && open > 0 && close > 0) {
          if (!byTs.has(ts)) byTs.set(ts, { ts, open, close, confirm });
        }
      });
    };
    ingest(rawRows);

    // 若策略運行天數超過 300 天，往回補抓 history-candles（最多 4 頁）
    for (let page = 0; page < 4; page++) {
      const oldest = Math.min(...byTs.keys());
      if (oldest <= startTs - 86400000) break;
      const older = await fetchOkxWithTimeout(
        `https://www.okx.com/api/v5/market/history-candles?instId=BTC-USDT&bar=1D&after=${oldest}&limit=100`,
        5000
      );
      if (!older || !older.length) break;
      const prevSize = byTs.size;
      ingest(older);
      if (byTs.size === prevSize) break;
    }

    const sorted = Array.from(byTs.values()).sort((a, b) => a.ts - b.ts);
    return sorted.length >= 2 ? sorted : null;
  } catch {
    return null;
  }
}

function getBtcPriceAt(candles, ts) {
  if (!candles || !candles.length || !Number.isFinite(ts)) return null;
  const DAY = 86400000;
  const first = candles[0];
  const last = candles[candles.length - 1];

  if (ts < first.ts - DAY) return null;
  if (ts < first.ts) return first.open;
  if (ts >= last.ts) return last.close;

  // 二分搜尋對應的日線（OKX 1D 為 UTC+8 00:00 切日）
  let lo = 0;
  let hi = candles.length - 1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    const c = candles[mid];
    if (ts >= c.ts && ts < c.ts + DAY) {
      if (mid === candles.length - 1) return c.close;
      const frac = Math.max(0, Math.min(1, (ts - c.ts) / DAY));
      return c.open + (c.close - c.open) * frac;
    }
    if (ts < c.ts) hi = mid - 1;
    else lo = mid + 1;
  }

  const idx = Math.max(0, Math.min(candles.length - 1, hi));
  return candles[idx].close;
}

/* ==================== ① 頂部狀態列 ==================== */
function renderTopbar(summary) {
  const dot = document.getElementById("live-dot");
  const statusEl = document.getElementById("live-status");
  const updatedEl = document.getElementById("live-updated");
  const simTag = document.getElementById("sim-tag");

  if (!summary) {
    dot.className = "live-dot warn";
    statusEl.textContent = "等待資料";
    updatedEl.textContent = "--";
    return;
  }

  updatedEl.textContent = `更新 ${shortDateFromTpe(summary.last_updated_tpe)}`;

  if (summary.close_all) {
    dot.className = "live-dot err";
    statusEl.textContent = "緊急全平中";
    simTag.textContent = "風控保護啟動";
    return;
  }
  if (summary.paused) {
    dot.className = "live-dot warn";
    statusEl.textContent = "已暫停新進場";
    simTag.textContent = "模擬資金即時驗證";
    return;
  }

  let ts = Number(summary.last_updated_ts || 0);
  if (!ts && summary.last_updated_tpe) {
    const clean = summary.last_updated_tpe.replace(" (台北時間)", "").replace(" ", "T") + "+08:00";
    const parsed = Date.parse(clean);
    if (!Number.isNaN(parsed)) ts = parsed;
  }

  if (!ts) {
    dot.className = "live-dot warn";
    statusEl.textContent = "狀態檢查中";
  } else {
    const ageMin = (Date.now() - ts) / 60000;
    if (ageMin <= 330) {
      dot.className = "live-dot ok";
      statusEl.textContent = "全自動運行中";
    } else if (ageMin <= 600) {
      dot.className = "live-dot warn";
      statusEl.textContent = "更新稍有延遲";
    } else {
      dot.className = "live-dot err";
      statusEl.textContent = "排程暫時停止";
    }
  }

  simTag.textContent = summary.dry_run ? "模擬試跑驗證" : "模擬資金即時驗證";
}

/* ==================== ② 首屏 Hero 績效總覽區 ==================== */
function renderHero(summary, equity) {
  if (!summary) return;

  const retPct = Number(summary.total_return_pct ?? 0);
  const totalPnl = Number(summary.total_pnl_usdt ?? 0);

  // 主數字維持累計總賺賠；報酬率改列更正後數字
  const pnlEl = document.getElementById("hero-total-pnl");
  pnlEl.textContent = fmtSignedUsdt(totalPnl, 2);
  pnlEl.className = `hero-return-value tabular ${pnlClass(totalPnl)}`;

  const retEl = document.getElementById("hero-return");
  retEl.textContent = fmtSignedPct(retPct, 2);
  retEl.className = `hero-pnl-value tabular ${pnlClass(retPct)}`;

  // 已運行天數
  const daysPill = document.getElementById("running-days-pill");
  if (equity && equity.length >= 2) {
    const startTs = Number(equity[0].ts || 0);
    const endTs = Number(equity[equity.length - 1].ts || 0);
    if (startTs > 0 && endTs >= startTs) {
      const days = Math.max(1, Math.round((endTs - startTs) / 86400000));
      daysPill.textContent = `已連續運行 ${days} 天`;
      daysPill.style.display = "inline-flex";
    }
  }

  // 「如果一開始放 $10,000」白話換算卡
  const end10k = 10000 * (1 + retPct / 100);
  const diff10k = end10k - 10000;
  const val10kEl = document.getElementById("sim-10k-value");
  const diff10kEl = document.getElementById("sim-10k-diff");
  const desc10kEl = document.getElementById("sim-10k-desc");

  val10kEl.textContent = `$${fmtNum(end10k, 0)}`;
  diff10kEl.textContent = fmtSignedDollar(diff10k, 0);
  diff10kEl.className = `sim-10k-chip tabular ${pnlClass(diff10k)}`;
  desc10kEl.textContent = `當初投入 $10,000，現在變成 $${fmtNum(end10k, 0)}（${fmtSignedDollar(diff10k, 0)}）`;

  // 4 個白話體檢卡
  const maxDd = Math.abs(Number(summary.max_drawdown_pct ?? 0));
  const ddEl = document.getElementById("metric-max-dd");
  ddEl.textContent = maxDd > 0 ? `-${fmtNum(maxDd, 2)}%` : "0.00%";
  document.getElementById("metric-max-dd-sub").textContent = `從高點往下最多只跌過 ${fmtNum(maxDd, 2)}%`;

  document.getElementById("metric-equity").textContent = `${fmtNum(summary.total_equity_usdt, 2)} USDT`;

  const realEl = document.getElementById("metric-realized");
  realEl.textContent = fmtSignedUsdt(summary.realized_pnl_usdt, 2);
  realEl.className = `metric-value tabular ${pnlClass(summary.realized_pnl_usdt)}`;

  const unrealEl = document.getElementById("metric-unrealized");
  unrealEl.textContent = fmtSignedUsdt(summary.unrealized_pnl_usdt, 2);
  unrealEl.className = `metric-value tabular ${pnlClass(summary.unrealized_pnl_usdt)}`;
}

function renderBtcComparisonBadge() {
  const badge = document.getElementById("btc-compare-badge");
  const toggleBtn = document.getElementById("btc-toggle-btn");
  const candles = STATE.btcCandles;
  const equity = STATE.equity;
  const summary = STATE.summary;

  if (!candles || !equity || equity.length < 2 || !summary) {
    badge.style.display = "none";
    toggleBtn.style.display = "none";
    return;
  }

  const startTs = Number(equity[0].ts || 0);
  const endTs = Number(equity[equity.length - 1].ts || 0);
  const btcStart = getBtcPriceAt(candles, startTs);
  const btcEnd = getBtcPriceAt(candles, endTs);

  if (!btcStart || !btcEnd || btcStart <= 0) {
    badge.style.display = "none";
    toggleBtn.style.display = "none";
    return;
  }

  const btcRet = ((btcEnd - btcStart) / btcStart) * 100;
  const stratRet = Number(summary.total_return_pct ?? 0);
  const diff = stratRet - btcRet;

  const btcRetEl = document.getElementById("btc-period-ret");
  btcRetEl.textContent = fmtSignedPct(btcRet, 1);
  btcRetEl.className = `tabular ${pnlClass(btcRet)}`;

  const diffLabelEl = document.getElementById("btc-diff-label");
  const diffValEl = document.getElementById("btc-diff-val");
  diffLabelEl.textContent = diff >= 0 ? "本策略領先" : "本策略落後";
  diffValEl.textContent = fmtSignedPct(diff, 1);
  diffValEl.className = `tabular ${diff >= 0 ? "pos" : "neg"}`;

  badge.style.display = "inline-flex";
  toggleBtn.style.display = "inline-flex";
}

/* ==================== ③ 乾淨高顏值績效走勢圖 ==================== */
function getTwrPctFromPoint(pt, firstBase) {
  if (isFiniteNum(pt.twr_pct)) return Number(pt.twr_pct);
  const adj = Number(pt.adjusted_equity ?? pt.equity ?? firstBase);
  return firstBase > 0 ? ((adj - firstBase) / firstBase) * 100 : 0;
}

function sliceEquityByRange(points, range) {
  if (!points || !points.length) return [];
  if (range === "all") return points;
  const lastTs = Number(points[points.length - 1].ts || 0);
  const days = range === "7d" ? 7 : 30;
  const cutoff = lastTs - days * 86400000;
  let startIdx = points.findIndex((p) => Number(p.ts || 0) >= cutoff);
  if (startIdx < 0) startIdx = 0;
  if (startIdx > 0) startIdx -= 1; // 包含區間起點前一筆，讓曲線從左邊緣順接
  const sliced = points.slice(startIdx);
  return sliced.length >= 2 ? sliced : points;
}

function downsampleSeries(arr, maxPoints = 260) {
  if (arr.length <= maxPoints) return arr;
  const result = [arr[0]];
  const step = (arr.length - 2) / (maxPoints - 2);
  for (let i = 1; i < maxPoints - 1; i++) {
    const idx = Math.round(i * step);
    result.push(arr[idx]);
  }
  result.push(arr[arr.length - 1]);
  return result;
}

function chooseTickIndices(count, maxTicks = 5) {
  if (count <= 1) return [0];
  if (count <= maxTicks) return Array.from({ length: count }, (_, i) => i);
  const out = [];
  for (let i = 0; i < maxTicks; i++) {
    out.push(Math.round((i * (count - 1)) / (maxTicks - 1)));
  }
  return Array.from(new Set(out));
}

function attachChartInteraction(canvas, tooltipEl, coords, formatTooltipHtml, redrawFn) {
  if (!canvas || !tooltipEl) return;

  function showAt(clientX) {
    if (!coords.length) return;
    const rect = canvas.getBoundingClientRect();
    const relX = clientX - rect.left;
    let bestIdx = 0;
    let bestDist = Infinity;
    for (let i = 0; i < coords.length; i++) {
      const d = Math.abs(coords[i].x - relX);
      if (d < bestDist) {
        bestDist = d;
        bestIdx = i;
      }
    }
    const chosen = coords[bestIdx];
    redrawFn(bestIdx);
    tooltipEl.innerHTML = formatTooltipHtml(chosen, bestIdx);
    tooltipEl.style.display = "block";

    const tipW = tooltipEl.offsetWidth || 190;
    const tipH = tooltipEl.offsetHeight || 72;
    let left = chosen.x + 14;
    if (left + tipW > rect.width - 8) left = chosen.x - tipW - 14;
    if (left < 8) left = 8;
    let top = chosen.y - tipH - 12;
    if (top < 8) top = chosen.y + 14;
    if (top + tipH > rect.height - 8) top = Math.max(8, rect.height - tipH - 8);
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
  canvas.ontouchend = hide;
}

function drawMainPerformanceChart() {
  const canvas = document.getElementById("perf-canvas");
  const tooltip = document.getElementById("perf-tooltip");
  const statEl = document.getElementById("chart-period-stat");
  const keyWrap = document.getElementById("chart-minimal-key");
  const keyMain = document.getElementById("key-line-main");
  if (!canvas || !canvas.parentElement) return;

  const fullPoints = STATE.equity || [];
  const slicedRaw = sliceEquityByRange(fullPoints, STATE.chartRange);
  const sampled = downsampleSeries(slicedRaw, 260);

  const dpr = window.devicePixelRatio || 1;
  const width = canvas.parentElement.clientWidth || 800;
  const isMobile = width < 520;
  const height = isMobile ? 245 : 295;
  const padL = isMobile ? 48 : 58;
  const padR = 16;
  const padT = 18;
  const padB = 30;
  const plotW = width - padL - padR;
  const plotH = height - padT - padB;

  if (!sampled.length) {
    const ctx = canvas.getContext("2d");
    canvas.width = width * dpr;
    canvas.height = height * dpr;
    canvas.style.width = `${width}px`;
    canvas.style.height = `${height}px`;
    ctx.scale(dpr, dpr);
    ctx.clearRect(0, 0, width, height);
    ctx.fillStyle = "#64748b";
    ctx.font = "14px sans-serif";
    ctx.fillText("尚無走勢資料", 20, height / 2);
    statEl.textContent = "尚無資料";
    return;
  }

  const firstBase = Number(fullPoints[0].adjusted_equity ?? fullPoints[0].equity ?? 1);
  const startTwr = getTwrPctFromPoint(sampled[0], firstBase);
  const isRebased = STATE.chartRange !== "all";

  // 策略數值：全部看真實累計報酬，7天／30天以視窗起點為 0% 重設，方便與同期比特幣公平對比
  const stratVals = sampled.map((pt) => {
    const cumTwr = getTwrPctFromPoint(pt, firstBase);
    if (!isRebased) return cumTwr;
    const baseFactor = 1 + startTwr / 100;
    const currFactor = 1 + cumTwr / 100;
    return baseFactor > 0 ? ((currFactor / baseFactor) - 1) * 100 : cumTwr - startTwr;
  });

  // 同期比特幣疊加序列
  let btcVals = null;
  if (STATE.showBtcOverlay && STATE.btcCandles) {
    const btcBase = getBtcPriceAt(STATE.btcCandles, Number(sampled[0].ts || 0));
    if (btcBase && btcBase > 0) {
      const candidate = sampled.map((pt) => {
        const px = getBtcPriceAt(STATE.btcCandles, Number(pt.ts || 0));
        return px && px > 0 ? ((px - btcBase) / btcBase) * 100 : null;
      });
      if (candidate.every((v) => v !== null)) {
        btcVals = candidate;
      }
    }
  }

  const endVal = stratVals[stratVals.length - 1];
  const isPositive = endVal >= 0;
  const lineColor = isPositive ? "#00c896" : "#ff5263";

  const rangeLabel = STATE.chartRange === "7d" ? "近 7 天" : STATE.chartRange === "30d" ? "近 30 天" : "全部累計";
  statEl.innerHTML = `${rangeLabel} <strong class="${pnlClass(endVal)}">${fmtSignedPct(endVal, 2)}</strong>`;

  if (btcVals) {
    keyWrap.style.display = "flex";
    keyMain.className = `key-line-main ${isPositive ? "" : "neg"}`;
  } else {
    keyWrap.style.display = "none";
  }

  const allVals = btcVals ? stratVals.concat(btcVals, [0]) : stratVals.concat([0]);
  let minV = Math.min(...allVals);
  let maxV = Math.max(...allVals);
  const span = maxV - minV;
  if (span < 1) {
    minV -= 1;
    maxV += 1;
  } else {
    const pad = span * 0.14;
    minV -= pad;
    maxV += pad;
  }

  const coords = sampled.map((pt, idx) => {
    const x = sampled.length === 1 ? padL + plotW / 2 : padL + (plotW * idx) / (sampled.length - 1);
    const val = stratVals[idx];
    const y = padT + plotH * (1 - (val - minV) / (maxV - minV));
    const btcVal = btcVals ? btcVals[idx] : null;
    const btcY = btcVal !== null ? padT + plotH * (1 - (btcVal - minV) / (maxV - minV)) : null;
    const cumTwr = getTwrPctFromPoint(pt, firstBase);
    return { x, y, val, btcVal, btcY, cumTwr, pt };
  });

  const zeroY = padT + plotH * (1 - (0 - minV) / (maxV - minV));

  function render(highlightIdx) {
    const ctx = canvas.getContext("2d");
    canvas.width = width * dpr;
    canvas.height = height * dpr;
    canvas.style.width = `${width}px`;
    canvas.style.height = `${height}px`;
    ctx.scale(dpr, dpr);
    ctx.clearRect(0, 0, width, height);

    // 柔和水平格線與 Y 軸刻度
    const yTicks = 4;
    ctx.font = isMobile ? "10px Inter, sans-serif" : "11px Inter, sans-serif";
    for (let i = 0; i <= yTicks; i++) {
      const y = padT + (plotH * i) / yTicks;
      const val = maxV - ((maxV - minV) * i) / yTicks;
      ctx.strokeStyle = "rgba(255, 255, 255, 0.05)";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(padL, y);
      ctx.lineTo(width - padR, y);
      ctx.stroke();

      const digits = Math.abs(maxV - minV) <= 6 ? 1 : 0;
      const sign = val > 0 ? "+" : "";
      ctx.fillStyle = "#64748b";
      ctx.textAlign = "right";
      ctx.fillText(`${sign}${val.toFixed(digits)}%`, padL - 8, y + 3.5);
    }
    ctx.textAlign = "left";

    // 0% 基準線
    if (zeroY >= padT && zeroY <= padT + plotH) {
      ctx.save();
      ctx.setLineDash([4, 4]);
      ctx.strokeStyle = "rgba(148, 163, 184, 0.28)";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(padL, zeroY);
      ctx.lineTo(width - padR, zeroY);
      ctx.stroke();
      ctx.restore();
    }

    // 同期比特幣細灰虛線
    if (btcVals && coords.length > 1) {
      ctx.save();
      ctx.setLineDash([5, 4]);
      ctx.strokeStyle = "rgba(148, 163, 184, 0.65)";
      ctx.lineWidth = 1.6;
      ctx.lineJoin = "round";
      ctx.beginPath();
      coords.forEach((c, i) => {
        if (i === 0) ctx.moveTo(c.x, c.btcY);
        else ctx.lineTo(c.x, c.btcY);
      });
      ctx.stroke();
      ctx.restore();
    }

    // 策略平滑漸層面積填充
    if (coords.length > 1) {
      const grad = ctx.createLinearGradient(0, padT, 0, padT + plotH);
      if (isPositive) {
        grad.addColorStop(0, "rgba(0, 200, 150, 0.24)");
        grad.addColorStop(1, "rgba(0, 200, 150, 0.0)");
      } else {
        grad.addColorStop(0, "rgba(255, 82, 99, 0.22)");
        grad.addColorStop(1, "rgba(255, 82, 99, 0.0)");
      }

      ctx.beginPath();
      ctx.moveTo(coords[0].x, padT + plotH);
      coords.forEach((c) => ctx.lineTo(c.x, c.y));
      ctx.lineTo(coords[coords.length - 1].x, padT + plotH);
      ctx.closePath();
      ctx.fillStyle = grad;
      ctx.fill();

      // 策略主線
      ctx.strokeStyle = lineColor;
      ctx.lineWidth = 2.4;
      ctx.lineJoin = "round";
      ctx.lineCap = "round";
      ctx.beginPath();
      coords.forEach((c, i) => {
        if (i === 0) ctx.moveTo(c.x, c.y);
        else ctx.lineTo(c.x, c.y);
      });
      ctx.stroke();

      // 最新末端發光點
      const last = coords[coords.length - 1];
      ctx.fillStyle = isPositive ? "rgba(0, 200, 150, 0.25)" : "rgba(255, 82, 99, 0.25)";
      ctx.beginPath();
      ctx.arc(last.x, last.y, 7, 0, Math.PI * 2);
      ctx.fill();
      ctx.fillStyle = lineColor;
      ctx.beginPath();
      ctx.arc(last.x, last.y, 3.5, 0, Math.PI * 2);
      ctx.fill();
    }

    // X 軸時間刻度
    const includeHour = STATE.chartRange === "7d";
    const tickIndices = chooseTickIndices(coords.length, isMobile ? 4 : 6);
    ctx.fillStyle = "#64748b";
    ctx.font = isMobile ? "10px Inter, sans-serif" : "11px Inter, sans-serif";
    let lastRight = -Infinity;
    tickIndices.forEach((idx, posIdx) => {
      const label = shortTimeLabel(coords[idx].pt, includeHour);
      const tw = ctx.measureText(label).width;
      let tx = coords[idx].x - tw / 2;
      if (posIdx === 0) tx = Math.max(padL, coords[idx].x);
      if (posIdx === tickIndices.length - 1) tx = Math.min(width - padR - tw, coords[idx].x - tw);
      if (tx >= lastRight + 10) {
        ctx.fillText(label, tx, height - 8);
        lastRight = tx + tw;
      }
    });

    // 懸停十字準線
    if (highlightIdx !== null && coords[highlightIdx]) {
      const c = coords[highlightIdx];
      ctx.save();
      ctx.setLineDash([3, 3]);
      ctx.strokeStyle = "rgba(243, 246, 250, 0.28)";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(c.x, padT);
      ctx.lineTo(c.x, padT + plotH);
      ctx.stroke();
      ctx.restore();

      if (c.btcY !== null) {
        ctx.fillStyle = "#94a3b8";
        ctx.strokeStyle = "#080b10";
        ctx.lineWidth = 1.5;
        ctx.beginPath();
        ctx.arc(c.x, c.btcY, 4, 0, Math.PI * 2);
        ctx.fill();
        ctx.stroke();
      }

      ctx.fillStyle = lineColor;
      ctx.strokeStyle = "#080b10";
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.arc(c.x, c.y, 5, 0, Math.PI * 2);
      ctx.fill();
      ctx.stroke();
    }
  }

  render(null);
  attachChartInteraction(
    canvas,
    tooltip,
    coords,
    (c) => {
      const periodRow = isRebased
        ? `<div class="tt-row"><span class="tt-label">${rangeLabel}報酬</span><strong class="tabular ${pnlClass(c.val)}">${fmtSignedPct(c.val, 2)}</strong></div>`
        : "";
      const btcRow = c.btcVal !== null
        ? `<div class="tt-row"><span class="tt-label">同期比特幣</span><strong class="tabular ${pnlClass(c.btcVal)}">${fmtSignedPct(c.btcVal, 2)}</strong></div>`
        : "";
      return `
        <div class="tt-date tabular">${escapeHtml(c.pt.time_tpe || "--")}（台北）</div>
        ${periodRow}
        <div class="tt-row"><span class="tt-label">累計報酬率</span><strong class="tabular ${pnlClass(c.cumTwr)}">${fmtSignedPct(c.cumTwr, 2)}</strong></div>
        <div class="tt-row"><span class="tt-label">帳戶總值</span><strong class="tabular">${fmtNum(c.pt.equity, 2)} USDT</strong></div>
        ${btcRow}
      `;
    },
    render
  );
}

/* ==================== ④ 兩張白話策略概念卡 ==================== */
function renderConceptCards(summary) {
  if (!summary) return;

  const e1 = summary.engine1 || {};
  const longCnt = Number(e1.long_count ?? 0);
  const shortCnt = Number(e1.short_count ?? 0);
  const e1TotalPnl = Number(e1.realized_pnl_usdt ?? 0) + Number(e1.unrealized_pnl_usdt ?? 0);

  document.getElementById("c1-counts").innerHTML =
    `<span class="pos">${longCnt} 筆看漲</span> ／ <span class="neg">${shortCnt} 筆看跌</span>`;
  const c1PnlEl = document.getElementById("c1-pnl");
  c1PnlEl.textContent = fmtSignedUsdt(e1TotalPnl, 2);
  c1PnlEl.className = `concept-live-val tabular ${pnlClass(e1TotalPnl)}`;

  const e2 = summary.engine2 || {};
  const spotPct = Math.max(0, Math.min(100, Number(e2.spot_pct ?? 0)));
  const carryPct = Math.max(0, Math.min(100, Number(e2.carry_pct ?? 0)));
  const cashPct = Math.max(0, Math.min(100, Number(e2.cash_pct ?? Math.max(0, 100 - spotPct - carryPct))));

  document.getElementById("c2-bar-spot").style.width = `${spotPct}%`;
  document.getElementById("c2-bar-carry").style.width = `${carryPct}%`;
  document.getElementById("c2-bar-cash").style.width = `${cashPct}%`;
  document.getElementById("c2-pct-spot").textContent = `${fmtNum(spotPct, 1)}%`;
  document.getElementById("c2-pct-carry").textContent = `${fmtNum(carryPct, 1)}%`;
  document.getElementById("c2-pct-cash").textContent = `${fmtNum(cashPct, 1)}%`;
}

/* ==================== ⑤ 頁籤 1：整合持倉（目前買了什麼） ==================== */
function buildUnifiedHoldings(positionsData, summary) {
  const totalEquity = Number(summary?.total_equity_usdt || 0);
  const e1Pos = Array.isArray(positionsData) ? [] : (positionsData?.engine1 || []);
  const e2Spot = Array.isArray(positionsData) ? [] : (positionsData?.engine2_spot || []);
  const e2Carry = Array.isArray(positionsData) ? [] : (positionsData?.engine2_carry || []);

  const list = [];

  // 引擎一（強弱配對合約）
  e1Pos.forEach((p, idx) => {
    const isShort = p.pos_side === "short";
    const coin = p.coin || extractCoin(p.inst_id);
    const notional = Number(p.notional_usdt || 0);
    const entryPx = Number(p.entry_price || 0);
    const curPx = Number(p.current_price || 0);
    const pnl = Number(p.unrealized_pnl || 0);
    const sz = Number(p.sz || 0);
    const ctVal = Number(p.ct_val || 1);
    const costBasis = entryPx > 0 && sz > 0 ? entryPx * sz * ctVal : Math.max(0, notional - pnl);
    const retPct = costBasis > 0 ? (pnl / costBasis) * 100 : (entryPx > 0 ? ((isShort ? (entryPx - curPx) : (curPx - entryPx)) / entryPx) * 100 : 0);
    const sharePct = totalEquity > 0 ? (notional / totalEquity) * 100 : 0;

    let protectLabel = "每日強弱輪動";
    let protectCls = "protect-rotate";
    if (isShort) {
      if (p.sl_verified) {
        protectLabel = "已設停損保護";
        protectCls = "protect-sl";
      } else {
        protectLabel = "停損同步中";
        protectCls = "protect-warn";
      }
    }

    const slDistPct = isShort && isFiniteNum(p.stop_loss) && curPx > 0
      ? ((Number(p.stop_loss) - curPx) / curPx) * 100
      : null;

    list.push({
      key: `e1-${p.inst_id || coin}-${idx}`,
      coin,
      filterKey: isShort ? "short" : "long",
      dirLabel: isShort ? "看跌放空" : "看漲買進",
      dirCls: isShort ? "dir-short" : "dir-long",
      enginePlain: "買強空弱引擎",
      invested: notional,
      sharePct,
      entryPrice: entryPx,
      currentPrice: curPx,
      pnl,
      retPct,
      protectLabel,
      protectCls,
      details: [
        { k: "所屬引擎", v: "買強空弱引擎" },
        { k: "持有張數", v: `${fmtNum(sz, 2)} 張` },
        {
          k: "停損保護價位",
          v: isShort && isFiniteNum(p.stop_loss)
            ? `${fmtPrice(p.stop_loss)}${slDistPct !== null ? `（距現價 +${fmtNum(slDistPct, 1)}%）` : ""}`
            : "依每日強弱榜自動調倉",
        },
        { k: "進場時間（台北）", v: p.entry_time_tpe || "--" },
      ],
      note: isShort
        ? "當空單虧損觸及保護價位時，交易所會自動平倉止損，防止極端軋空風險。"
        : "系統每天中午 12:00 依市場強弱排行自動微調部位，強勢留倉、轉弱分批減碼。",
    });
  });

  // 引擎二（趨勢現貨）
  e2Spot.forEach((p, idx) => {
    const coin = p.coin || extractCoin(p.inst_id);
    const notional = Number(p.notional_usdt || 0);
    const entryPx = Number(p.entry_price || 0);
    const curPx = Number(p.current_price || 0);
    const pnl = Number(p.unrealized_pnl || 0);
    const qty = Number(p.qty || 0);
    const costBasis = entryPx > 0 && qty > 0 ? entryPx * qty : Math.max(0, notional - pnl);
    const retPct = costBasis > 0 ? (pnl / costBasis) * 100 : 0;
    const sharePct = totalEquity > 0 ? (notional / totalEquity) * 100 : 0;

    list.push({
      key: `e2s-${p.inst_id || coin}-${idx}`,
      coin,
      filterKey: "long",
      dirLabel: "看漲買進",
      dirCls: "dir-long",
      enginePlain: "趨勢＋收息 · 現貨",
      invested: notional,
      sharePct,
      entryPrice: entryPx,
      currentPrice: curPx,
      pnl,
      retPct,
      protectLabel: "均線守護",
      protectCls: "protect-ma",
      details: [
        { k: "所屬引擎", v: "趨勢＋收息引擎（現貨）" },
        { k: "持有數量", v: `${fmtNum(qty, qty >= 1000 ? 0 : 4)} ${coin}` },
        { k: "防守條件", v: "收盤跌破 50 日均線自動賣出轉現金" },
        { k: "進場時間（台北）", v: p.entry_time_tpe || "--" },
      ],
      note: "每天中午 12:00 檢查趨勢：站穩 50 日均線才持有現貨，轉弱就收回現金保護本金。",
    });
  });

  // 引擎二（收息套利）
  e2Carry.forEach((p, idx) => {
    const coin = p.coin || extractCoin(p.spot_id || p.swap_id);
    const spotNotl = Number(p.spot_notional_usdt || 0);
    const entryPx = Number(p.entry_spot_px || 0);
    const curPx = Number(p.current_spot_px || 0);
    const pnl = Number(p.unrealized_pnl || 0);
    const spotQty = Number(p.spot_qty || 0);
    const costBasis = entryPx > 0 && spotQty > 0 ? entryPx * spotQty : spotNotl;
    const retPct = costBasis > 0 ? (pnl / costBasis) * 100 : 0;
    const sharePct = totalEquity > 0 ? (spotNotl / totalEquity) * 100 : 0;

    list.push({
      key: `e2c-${p.swap_id || coin}-${idx}`,
      coin,
      filterKey: "carry",
      dirLabel: "收息套利",
      dirCls: "dir-carry",
      enginePlain: "趨勢＋收息 · 套利",
      invested: spotNotl,
      sharePct,
      entryPrice: entryPx,
      currentPrice: curPx,
      pnl,
      retPct,
      protectLabel: "對沖領息保護",
      protectCls: "protect-carry",
      details: [
        { k: "所屬引擎", v: "趨勢＋收息引擎（套利領息）" },
        { k: "買進現貨數量", v: `${fmtNum(spotQty, spotQty >= 1000 ? 0 : 4)} ${coin}` },
        { k: "對沖放空張數", v: `${fmtNum(p.swap_sz, 2)} 張` },
        { k: "進場時間（台北）", v: p.entry_time_tpe || "--" },
      ],
      note: "同時買進現貨並放空等值部位，抵銷幣價漲跌波動，專心賺取市場定時發放的利息收益。",
    });
  });

  return list;
}

function renderHoldingsTab() {
  const all = STATE.unifiedHoldings;
  const countLong = all.filter((x) => x.filterKey === "long").length;
  const countShort = all.filter((x) => x.filterKey === "short").length;
  const countCarry = all.filter((x) => x.filterKey === "carry").length;

  document.getElementById("tab-count-holdings").textContent = String(all.length);
  document.getElementById("fc-all").textContent = String(all.length);
  document.getElementById("fc-long").textContent = String(countLong);
  document.getElementById("fc-short").textContent = String(countShort);
  document.getElementById("fc-carry").textContent = String(countCarry);

  let items = STATE.holdingsFilter === "all"
    ? [...all]
    : all.filter((x) => x.filterKey === STATE.holdingsFilter);

  if (STATE.holdingsSort === "pnl") {
    items.sort((a, b) => b.pnl - a.pnl);
  } else if (STATE.holdingsSort === "pct") {
    items.sort((a, b) => b.retPct - a.retPct);
  } else if (STATE.holdingsSort === "notional") {
    items.sort((a, b) => b.invested - a.invested);
  }

  const listEl = document.getElementById("holdings-list");
  if (!items.length) {
    listEl.innerHTML = `
      <div class="empty-state">
        <div class="empty-state-title">此分類目前沒有持倉</div>
        <div>策略會依市場行情自動配置部位，沒有好機會時保留現金。</div>
      </div>
    `;
    return;
  }

  listEl.innerHTML = items.map((item) => {
    const isOpen = STATE.expandedKeys.has(item.key);
    const avatarText = item.coin.slice(0, 4);
    const pCls = pnlClass(item.pnl);
    const rCls = pnlClass(item.retPct);
    const detailsHtml = item.details.map((d) => `
      <div class="detail-kv">
        <span class="detail-k">${escapeHtml(d.k)}</span>
        <span class="detail-v tabular">${escapeHtml(d.v)}</span>
      </div>
    `).join("");

    return `
      <div class="holding-item ${isOpen ? "is-open" : ""}" data-key="${escapeHtml(item.key)}">
        <button type="button" class="holding-row" aria-expanded="${isOpen ? "true" : "false"}">
          <div class="holding-coin-col">
            <span class="coin-avatar" aria-hidden="true">${escapeHtml(avatarText)}</span>
            <div class="coin-title-stack">
              <span class="coin-symbol">${escapeHtml(item.coin)}</span>
              <span class="dir-badge ${item.dirCls}${item.filterKey === "short" || item.filterKey === "carry" ? " term-tip-badge" : ""}"${item.filterKey === "short" ? ' data-glossary="short"' : item.filterKey === "carry" ? ' data-glossary="carry"' : ""}>${item.dirLabel}</span>
            </div>
          </div>

          <div class="cell-stack holding-invest-col tabular">
            <span class="cell-primary">$${fmtNum(item.invested, 0)}</span>
            <span class="cell-secondary">佔總資產 ${fmtNum(item.sharePct, 1)}%</span>
          </div>

          <div class="cell-stack holding-price-col tabular">
            <span class="price-flow">${fmtPrice(item.entryPrice)}<span class="price-arrow">→</span><strong>${fmtPrice(item.currentPrice)}</strong></span>
            <span class="cell-secondary">${escapeHtml(item.enginePlain)}</span>
          </div>

          <div class="cell-stack holding-pnl-col tabular">
            <span class="pnl-primary ${pCls}">${fmtSignedUsdt(item.pnl, 2)}</span>
            <span class="pnl-pct ${rCls}">${fmtSignedPct(item.retPct, 2)}</span>
          </div>

          <div class="protect-col">
            <span class="protect-pill ${item.protectCls}${item.filterKey === "carry" ? " term-tip-badge" : ""}"${item.filterKey === "carry" ? ' data-glossary="carry"' : ""}>${escapeHtml(item.protectLabel)}</span>
            <span class="expand-chevron" aria-hidden="true">▾</span>
          </div>
        </button>

        <div class="holding-detail">
          <div class="detail-grid">
            ${detailsHtml}
            <div class="detail-note">${escapeHtml(item.note)}</div>
          </div>
        </div>
      </div>
    `;
  }).join("");

  listEl.querySelectorAll(".holding-row").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      if (e.target.closest("[data-glossary]")) return;
      const parent = btn.closest(".holding-item");
      const key = parent.getAttribute("data-key");
      const opening = !parent.classList.contains("is-open");
      parent.classList.toggle("is-open", opening);
      btn.setAttribute("aria-expanded", opening ? "true" : "false");
      if (opening) STATE.expandedKeys.add(key);
      else STATE.expandedKeys.delete(key);
    });
  });
}


function taipeiFromMs(ts) {
  const n = Number(ts);
  if (!Number.isFinite(n) || n <= 0) return "";
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Taipei",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).formatToParts(new Date(n));
  const get = (type) => (parts.find((p) => p.type === type) || {}).value || "";
  return `${get("year")}-${get("month")}-${get("day")} ${get("hour")}:${get("minute")}`;
}

function mergeEarlierClosedTrades(current, ledger) {
  const rows = Array.isArray(current) ? current.slice() : [];
  const earlier = ledger && Array.isArray(ledger.closed_trades) ? ledger.closed_trades : [];
  earlier.forEach((t) => {
    if (String(t.phase || "") !== "v1") return;
    rows.push({
      engine: "11/16 起",
      inst_id: t.inst_id,
      pos_side: t.pos_side,
      entry_time_tpe: taipeiFromMs(t.entry_ts),
      exit_time_tpe: taipeiFromMs(t.exit_ts),
      entry_price: t.entry_price,
      exit_price: t.exit_price,
      pnl_usdt: t.pnl_usdt,
      exit_reason: t.exit_reason,
      record_note: "",
    });
  });
  rows.sort((a, b) => String(b.exit_time_tpe || "").localeCompare(String(a.exit_time_tpe || "")));
  return rows;
}

/* ==================== ⑤ 頁籤 2：歷史平倉戰績 ==================== */
function renderHistoryTab(trades, summary) {
  const safeTrades = Array.isArray(trades) ? trades : [];
  document.getElementById("tab-count-history").textContent = String(safeTrades.length);
  document.getElementById("hist-count").textContent = `${safeTrades.length} 筆`;

  const winrateEl = document.getElementById("hist-winrate");
  if (safeTrades.length > 0) {
    const wins = safeTrades.filter((t) => Number(t.pnl_usdt || 0) > 0).length;
    const wr = (wins / safeTrades.length) * 100;
    winrateEl.textContent = `${fmtNum(wr, 1)}%`;
    winrateEl.className = `hstat-val tabular ${wr >= 50 ? "pos" : ""}`;
  } else {
    winrateEl.textContent = "—";
    winrateEl.className = "hstat-val tabular muted";
  }

  const listSum = safeTrades.reduce((sum, t) => sum + Number(t.pnl_usdt || 0), 0);
  const ledgerRealized = summary && summary.realized_pnl_usdt != null ? Number(summary.realized_pnl_usdt) : listSum;
  const realizedEl = document.getElementById("hist-realized");
  realizedEl.textContent = fmtSignedUsdt(ledgerRealized, 2);
  realizedEl.className = `hstat-val tabular ${pnlClass(ledgerRealized)}`;

  const listEl = document.getElementById("history-list");
  if (!safeTrades.length) {
    listEl.innerHTML = `
      <div class="empty-state">
        <div class="empty-state-title">目前尚無已結算平倉紀錄</div>
        <div>當手上持倉賣出平倉後，每一筆真實成交價與賺賠戰績都會自動記錄在這裡。</div>
      </div>
    `;
    return;
  }

  const scope = document.getElementById("hist-scope-note");
  if (scope && summary) {
    const ledgerRealized = Number(summary.realized_pnl_usdt || 0);
    const v1 = Number(summary.v1_archived_realized_pnl_usdt || 0);
    const unlisted = Number(summary.unlisted_v2_realized_pnl_usdt || 0);
    scope.hidden = true;
    scope.textContent = "";
  }

  listEl.innerHTML = safeTrades.map((t) => {
    const coin = extractCoin(t.inst_id);
    const sideInfo = plainSideInfo(t.pos_side);
    const entryPx = Number(t.entry_price || 0);
    const exitPx = Number(t.exit_price || 0);
    const pnl = Number(t.pnl_usdt || 0);
    const isCarry = t.pos_side === "carry";
    const isShort = t.pos_side === "short";
    let pct = null;
    if (!isCarry && entryPx > 0 && exitPx > 0) {
      pct = isShort
        ? ((entryPx - exitPx) / entryPx) * 100
        : ((exitPx - entryPx) / entryPx) * 100;
    }
    const priceLabel = isCarry
      ? "現貨買進價 → 現貨賣出價"
      : isShort
        ? "開空價 → 平空價"
        : "買進價 → 賣出價";
    const perpEntry = Number(t.perp_entry_price || 0);
    const perpExit = Number(t.perp_exit_price || 0);
    const perpLine = isCarry && perpEntry > 0 && perpExit > 0
      ? `<span class="cell-secondary">永續開空價 ${fmtPrice(perpEntry)} → 永續平空價 ${fmtPrice(perpExit)}</span>`
      : "";
    const note = t.record_note
      ? `<span class="cell-secondary">${escapeHtml(t.record_note)}</span>`
      : "";

    return `
      <div class="history-row">
        <div class="holding-coin-col history-coin">
          <span class="coin-avatar" aria-hidden="true">${escapeHtml(coin.slice(0, 4))}</span>
          <div class="coin-title-stack">
            <span class="coin-symbol">${escapeHtml(coin)}</span>
            <span class="dir-badge ${sideInfo.cls}">${sideInfo.label}</span>
          </div>
        </div>

        <div class="cell-stack history-prices tabular">
          <span class="price-flow">${fmtPrice(entryPx)}<span class="price-arrow">→</span><strong>${fmtPrice(exitPx)}</strong></span>
          <span class="cell-secondary">${priceLabel}</span>
          ${perpLine}
          ${note}
        </div>

        <div class="cell-stack history-pnl tabular">
          <span class="pnl-primary ${pnlClass(pnl)}">${fmtSignedUsdt(pnl, 2)}</span>
          <span class="pnl-pct ${pct !== null ? pnlClass(pct) : "muted"}">${pct !== null ? fmtSignedPct(pct, 2) : (isCarry ? "含兩腿" : "--")}</span>
        </div>

        <div class="cell-stack history-time tabular">
          <span class="cell-primary">${escapeHtml(t.exit_time_tpe || "--")}</span>
          <span class="cell-secondary">結算時間（台北）</span>
        </div>
      </div>
    `;
  }).join("");
}

/* ==================== ⑤ 頁籤 3：進階系統資料（完整保留既有功能） ==================== */
function renderAdvancedTab(summary, engines, positionsData, equity) {
  const e1Pos = Array.isArray(positionsData) ? [] : (positionsData?.engine1 || []);
  const e2Spot = Array.isArray(positionsData) ? [] : (positionsData?.engine2_spot || []);
  const e2Carry = Array.isArray(positionsData) ? [] : (positionsData?.engine2_carry || []);

  if (summary) {
    document.getElementById("adv-mode-badge").textContent = plainModeLabel(summary.mode);

    // 引擎一工程摘要條
    const e1s = summary.engine1 || {};
    document.getElementById("adv-e1-strip").innerHTML = `
      <span><strong>引擎一</strong></span>
      <span>起始資金：<strong>${fmtNum(e1s.initial_equity_usdt)} USDT</strong></span>
      <span>目前資金：<strong>${fmtNum(e1s.equity_usdt)} USDT</strong></span>
      <span>目標／實際槓桿：<strong>${fmtNum(e1s.week_leverage, 2)} 倍 / ${fmtNum(e1s.eff_leverage, 2)} 倍</strong></span>
      <span>看漲部位金額：<strong class="pos">${fmtNum(e1s.long_notional_usdt)} USDT</strong></span>
      <span>看跌部位金額：<strong class="neg">${fmtNum(e1s.short_notional_usdt)} USDT</strong></span>
      <span>空單 -35% 停損單：<strong>${e1s.sl_verified_count ?? 0} / ${e1s.short_count ?? 0} 已掛上</strong></span>
      <span>調倉方式：<strong>${escapeHtml(plainRebalanceMode(e1s.rebalance_mode))}</strong></span>
      <span>最近調倉：<strong>${escapeHtml(e1s.last_rebal_date || e1s.last_rebal_week || "-")} (${escapeHtml(e1s.last_rebal_tpe || "-")})</strong></span>
    `;

    // 引擎二工程摘要條
    const e2s = summary.engine2 || {};
    const cashPct = Number(e2s.cash_pct ?? Math.max(0, 100 - Number(e2s.spot_pct ?? 0) - Number(e2s.carry_pct ?? 0)));
    document.getElementById("adv-e2-strip").innerHTML = `
      <span><strong>引擎二</strong></span>
      <span>起始資金：<strong>${fmtNum(e2s.initial_equity_usdt)} USDT</strong></span>
      <span>目前資金：<strong>${fmtNum(e2s.equity_usdt)} USDT</strong></span>
      <span>波動調整倍數：<strong>${fmtNum(e2s.vt_scale, 2)} 倍</strong></span>
      <span>保證金動用率：<strong>${fmtNum(e2s.utilization_pct, 1)}%</strong></span>
      <span>閒置現金：<strong>${fmtNum(e2s.free_cash_usdt)} USDT (${fmtNum(cashPct, 1)}%)</strong></span>
      <span>最近日線檢查：<strong>${escapeHtml(e2s.last_spot_rebal_tpe || "-")}</strong></span>
    `;

    // 實際權益摘要指標 + V1 → V2 切換節點
    document.getElementById("adv-initial-eq").textContent = `${fmtNum(summary.initial_equity_usdt)} USDT`;
    document.getElementById("adv-net-deposits").textContent = `${fmtNum(summary.net_deposits_usdt ?? 0)} USDT`;
    const twrEl = document.getElementById("adv-twr-pct");
    twrEl.textContent = fmtSignedPct(summary.total_return_pct, 2);
    twrEl.className = pnlClass(summary.total_return_pct);
    document.getElementById("adv-max-dd").textContent = `-${fmtNum(summary.max_drawdown_pct)}%`;

    if (summary.v2_cutover && summary.v2_cutover.time_tpe) {
      const cutBadge = document.getElementById("adv-cutover-badge");
      cutBadge.textContent = `舊策略切換到新策略：${summary.v2_cutover.time_tpe}`;
      cutBadge.style.display = "inline-flex";
    }

    // 資金異動紀錄
    const cfs = summary.cash_flows || [];
    if (cfs.length > 0) {
      document.getElementById("adv-cashflow-block").style.display = "block";
      document.getElementById("adv-cashflow-body").innerHTML = cfs.map((c) => {
        const amount = Number(c.amount_usdt) || 0;
        const cls = amount >= 0 ? "pos" : "neg";
        return `
        <article class="cashflow-item">
          <div class="cashflow-top">
            <span class="cashflow-time tabular">${escapeHtml(c.time_tpe)}</span>
            <span class="${cls}">${escapeHtml(c.type)}</span>
            <strong class="tabular ${cls}">${amount >= 0 ? "+" : ""}${fmtNum(amount)} USDT</strong>
          </div>
          <div class="cashflow-meta">${escapeHtml(c.source || "")}${c.note ? ` · ${escapeHtml(c.note)}` : ""}</div>
        </article>
      `;
      }).join("");
    }

    // 排程巡檢狀態與錯誤摘要
    const run = summary.latest_run || {};
    const errs = run.errors || [];
    document.getElementById("adv-run-status").innerHTML = `
      <div>執行時間：<strong>${escapeHtml(run.time_tpe || "-")}</strong> ｜ 引擎一每日 1/7 調倉：<strong>${run.engine1_rebalanced ? "是" : "否"}</strong> ｜ 引擎二日檢：<strong>${run.engine2_spot_checked ? "是" : "否"}</strong> ｜ 空單停損巡檢：<strong>${run.sl_checked || 0} 筆</strong>（補掛 ${run.sl_reattached || 0} 筆）｜ 觸發停損平倉：<strong>${run.reconciled_stopped || 0} 筆</strong></div>
      ${errs.length
        ? `<ul class="adv-error-list">${errs.map((e) => `<li>${escapeHtml(e)}</li>`).join("")}</ul>`
        : `<div class="pos" style="margin-top:8px;">本次排程巡檢無錯誤</div>`
      }
    `;
  }

  // 雙引擎總表
  document.getElementById("adv-engines-body").innerHTML = (engines && engines.length)
    ? engines.map((e) => `
      <tr>
        <td><strong>${escapeHtml(e.name)}</strong></td>
        <td>${fmtNum(e.allocation_pct, 0)}%</td>
        <td>${fmtNum(e.equity)}</td>
        <td>${escapeHtml(e.positions_desc)}</td>
        <td class="wrap">${escapeHtml(plainExposure(e.exposure_desc))}</td>
        <td class="${pnlClass(e.realized_pnl)}">${fmtSignedUsdt(e.realized_pnl)}</td>
        <td class="${pnlClass(e.unrealized_pnl)}">${fmtSignedUsdt(e.unrealized_pnl)}</td>
        <td>-${fmtNum(e.max_drawdown_pct)}%</td>
        <td>${escapeHtml(e.last_action_tpe || "-")}</td>
      </tr>
    `).join("")
    : '<tr><td colspan="9">尚無引擎績效資料</td></tr>';

  // 工程持倉明細：引擎一
  const e1Body = document.getElementById("adv-e1-body");
  const e1Foot = document.getElementById("adv-e1-foot");
  if (e1Pos.length) {
    const uplSum = e1Pos.reduce((acc, p) => acc + Number(p.unrealized_pnl || 0), 0);
    const notlSum = e1Pos.reduce((acc, p) => acc + Number(p.notional_usdt || 0), 0);
    e1Body.innerHTML = e1Pos.map((p) => {
      const isShort = p.pos_side === "short";
      const slCell = isShort && isFiniteNum(p.stop_loss) ? fmtPrice(p.stop_loss) : '<span class="muted">無硬停損</span>';
      const slStatusCls = isShort ? (p.sl_verified ? "pos" : "warn") : "muted";
      return `
        <tr>
          <td><strong>${escapeHtml(p.coin || p.inst_id)}</strong></td>
          <td>${advDirHtml(p.pos_side)}</td>
          <td>${fmtNum(p.weight_pct, 2)}%</td>
          <td>${fmtNum(p.sz, 2)}</td>
          <td>${fmtNum(p.notional_usdt)}</td>
          <td>${fmtPrice(p.entry_price)}</td>
          <td>${fmtPrice(p.current_price)}</td>
          <td>${slCell}</td>
          <td class="${slStatusCls}">${escapeHtml(p.sl_status || "-")}</td>
          <td class="${pnlClass(p.unrealized_pnl)}">${fmtSignedUsdt(p.unrealized_pnl)}</td>
          <td>${escapeHtml(p.entry_time_tpe || "-")}</td>
        </tr>
      `;
    }).join("");
    e1Foot.innerHTML = `
      <tr>
        <td colspan="4">引擎一合計（共 ${e1Pos.length} 筆合約）</td>
        <td>${fmtNum(notlSum)}</td>
        <td colspan="4"></td>
        <td class="${pnlClass(uplSum)}">${fmtSignedUsdt(uplSum)}</td>
        <td></td>
      </tr>
    `;
  } else {
    e1Body.innerHTML = '<tr><td colspan="11">目前引擎一無持倉</td></tr>';
    e1Foot.innerHTML = "";
  }

  // 工程持倉明細：引擎二現貨
  document.getElementById("adv-e2-spot-body").innerHTML = e2Spot.length
    ? e2Spot.map((p) => `
      <tr>
        <td><strong>${escapeHtml(p.coin || p.inst_id)}</strong></td>
        <td>${fmtNum(p.weight_pct, 2)}%</td>
        <td>${fmtNum(p.qty, Number(p.qty) >= 1000 ? 0 : 6)}</td>
        <td>${fmtNum(p.notional_usdt)}</td>
        <td>${fmtPrice(p.entry_price)}</td>
        <td>${fmtPrice(p.current_price)}</td>
        <td class="${pnlClass(p.unrealized_pnl)}">${fmtSignedUsdt(p.unrealized_pnl)}</td>
        <td>${escapeHtml(p.entry_time_tpe || "-")}</td>
        <td class="wrap">${escapeHtml(plainRuleText(p.exit_rule_desc || "-"))}</td>
      </tr>
    `).join("")
    : '<tr><td colspan="9">目前前 10 大現貨皆低於 50 日均線</td></tr>';

  // 工程持倉明細：引擎二套利
  document.getElementById("adv-e2-carry-body").innerHTML = e2Carry.length
    ? e2Carry.map((p) => `
      <tr>
        <td><strong>${escapeHtml(p.coin || p.swap_id)}</strong></td>
        <td>${fmtNum(p.weight_pct, 2)}%</td>
        <td>${fmtNum(p.spot_notional_usdt)}</td>
        <td>${fmtNum(p.perp_notional_usdt)}</td>
        <td>${Number(p.delta_drift_pct) >= 0 ? "+" : ""}${fmtNum(p.delta_drift_pct, 2)}%</td>
        <td class="pos">+${fmtNum(p.entry_avg_8h_pct, 4)}%</td>
        <td class="${pnlClass(p.unrealized_pnl)}">${fmtSignedUsdt(p.unrealized_pnl)}</td>
        <td>${escapeHtml(p.entry_time_tpe || "-")}</td>
      </tr>
    `).join("")
    : '<tr><td colspan="8">目前無符合條件之期現套利部位</td></tr>';

  if (STATE.activeTab === "advanced") {
    drawActualEquityChart(equity, summary ? summary.v2_cutover : null);
  }
}

function plainModeLabel(mode) {
  const text = String(mode || "").trim();
  if (!text) return "-";
  if (text.includes("close_all") || text.includes("緊急全平")) return "緊急全部平倉";
  if (text.includes("paused") || text.includes("已暫停")) return "已暫停新進場";
  if (text.includes("DRY_RUN") || text.includes("試跑")) return "試跑模式";
  if (text.includes("模擬盤")) return "模擬盤實單";
  return text.replace(/\bV2\b/g, "").replace(/\s+/g, " ").trim() || "模擬盤實單";
}

function plainRebalanceMode(mode) {
  const text = String(mode || "");
  if (!text || text.includes("daily_smooth_1_7") || text.includes("1/7")) return "每天調整七分之一";
  return text;
}

function plainExposure(text) {
  return String(text || "").replace(/(\d+(?:\.\d+)?)x\b/g, "$1 倍");
}

function plainRuleText(text) {
  return String(text || "")
    .replace(/（daily_smooth_1_7）/g, "")
    .replace(/daily_smooth_1_7/g, "每天調整七分之一")
    .replace(/delta/gi, "兩邊部位差距")
    .replace(/VT/g, "波動調整");
}

function alignEquityCurveForDisplay(points, confirmedFlows) {
  const series = Array.isArray(points) ? points : [];
  if (!series.length) return [];
  if (series.every((pt) => isFiniteNum(pt.display_equity))) {
    return series.map((pt) => ({ ...pt, chart_equity: Number(pt.display_equity) }));
  }

  const confirmedAmounts = (confirmedFlows || []).map((cf) => Number(cf.amount_usdt) || 0);
  const rebaseAt = [];
  series.forEach((pt, idx) => {
    const cashFlow = Number(pt.cash_flow || 0);
    if (!cashFlow) return;
    const matched = confirmedAmounts.some((amount) => Math.abs(amount - cashFlow) < 0.05);
    if (!matched) rebaseAt.push({ idx, cashFlow });
  });

  return series.map((pt, idx) => {
    const shift = rebaseAt.reduce((sum, item) => (idx < item.idx ? sum + item.cashFlow : sum), 0);
    return { ...pt, chart_equity: Number(pt.equity || 0) + shift };
  });
}

function drawActualEquityChart(points, cutoverInfo) {
  const canvas = document.getElementById("actual-equity-canvas");
  const tooltip = document.getElementById("actual-tooltip");
  if (!canvas || !canvas.parentElement || !canvas.parentElement.clientWidth) return;

  const aligned = alignEquityCurveForDisplay(points || [], STATE.summary ? STATE.summary.cash_flows : []);
  const sampled = downsampleSeries(aligned, 240);
  const dpr = window.devicePixelRatio || 1;
  const width = canvas.parentElement.clientWidth || 760;
  const isMobile = width < 520;
  const height = isMobile ? 175 : 205;
  const padL = isMobile ? 54 : 66;
  const padR = 16;
  const padT = 18;
  const padB = 28;
  const plotW = width - padL - padR;
  const plotH = height - padT - padB;

  if (!sampled.length) {
    const ctx = canvas.getContext("2d");
    canvas.width = width * dpr;
    canvas.height = height * dpr;
    canvas.style.width = `${width}px`;
    canvas.style.height = `${height}px`;
    ctx.scale(dpr, dpr);
    ctx.clearRect(0, 0, width, height);
    ctx.fillStyle = "#64748b";
    ctx.font = "13px sans-serif";
    ctx.fillText("尚無實際權益資料", 20, height / 2);
    return;
  }

  const vals = sampled.map((p) => Number(p.chart_equity ?? p.equity ?? 0));
  let minV = Math.min(...vals);
  let maxV = Math.max(...vals);
  if (minV === maxV) {
    minV = Math.max(0, minV - 10);
    maxV += 10;
  } else {
    const pad = (maxV - minV) * 0.1;
    minV = Math.max(0, minV - pad);
    maxV += pad;
  }

  const coords = sampled.map((pt, idx) => {
    const x = sampled.length === 1 ? padL + plotW / 2 : padL + (plotW * idx) / (sampled.length - 1);
    const val = Number(pt.chart_equity ?? pt.equity ?? 0);
    const y = padT + plotH * (1 - (val - minV) / (maxV - minV));
    return { x, y, val, pt };
  });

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

    ctx.font = isMobile ? "10px Inter, sans-serif" : "11px Inter, sans-serif";
    for (let i = 0; i <= 3; i++) {
      const y = padT + (plotH * i) / 3;
      const val = maxV - ((maxV - minV) * i) / 3;
      ctx.strokeStyle = "rgba(255, 255, 255, 0.05)";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(padL, y);
      ctx.lineTo(width - padR, y);
      ctx.stroke();

      ctx.fillStyle = "#64748b";
      ctx.textAlign = "right";
      ctx.fillText(fmtNum(val, 0), padL - 8, y + 3.5);
    }
    ctx.textAlign = "left";

    if (cutoverIdx >= 0 && coords[cutoverIdx]) {
      const cc = coords[cutoverIdx];
      ctx.save();
      ctx.setLineDash([4, 3]);
      ctx.strokeStyle = "#a78bfa";
      ctx.lineWidth = 1.4;
      ctx.beginPath();
      ctx.moveTo(cc.x, padT);
      ctx.lineTo(cc.x, padT + plotH);
      ctx.stroke();
      ctx.restore();

      ctx.fillStyle = "#a78bfa";
      ctx.font = "bold 10px Inter, sans-serif";
      const lbl = "策略切換";
      const tw = ctx.measureText(lbl).width;
      const lx = Math.min(width - padR - tw - 2, Math.max(padL + 2, cc.x - tw / 2));
      ctx.fillText(lbl, lx, padT - 5);
    }

    const grad = ctx.createLinearGradient(0, padT, 0, padT + plotH);
    grad.addColorStop(0, "rgba(56, 189, 248, 0.2)");
    grad.addColorStop(1, "rgba(56, 189, 248, 0.0)");

    ctx.beginPath();
    ctx.moveTo(coords[0].x, padT + plotH);
    coords.forEach((c) => ctx.lineTo(c.x, c.y));
    ctx.lineTo(coords[coords.length - 1].x, padT + plotH);
    ctx.closePath();
    ctx.fillStyle = grad;
    ctx.fill();

    ctx.strokeStyle = "#38bdf8";
    ctx.lineWidth = 2;
    ctx.beginPath();
    coords.forEach((c, idx) => {
      if (idx === 0) ctx.moveTo(c.x, c.y);
      else ctx.lineTo(c.x, c.y);
    });
    ctx.stroke();

    const tickIndices = chooseTickIndices(coords.length, isMobile ? 4 : 5);
    ctx.fillStyle = "#64748b";
    ctx.font = isMobile ? "10px Inter, sans-serif" : "11px Inter, sans-serif";
    let lastRight = -Infinity;
    tickIndices.forEach((idx, posIdx) => {
      const label = shortDateOnlyFromPt(coords[idx].pt);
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
      ctx.strokeStyle = "rgba(243, 246, 250, 0.28)";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(c.x, padT);
      ctx.lineTo(c.x, padT + plotH);
      ctx.stroke();

      ctx.fillStyle = "#38bdf8";
      ctx.strokeStyle = "#080b10";
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.arc(c.x, c.y, 4.5, 0, Math.PI * 2);
      ctx.fill();
      ctx.stroke();
    }
  }

  render(null);
  attachChartInteraction(
    canvas,
    tooltip,
    coords,
    (c) => `
      <div class="tt-date tabular">${escapeHtml(c.pt.time_tpe || "-")}（台北）</div>
      <div class="tt-row"><span class="tt-label">帳戶總值</span><strong class="tabular">${fmtNum(c.val, 2)} USDT</strong></div>
      <div class="tt-row"><span class="tt-label">累計報酬率</span><strong class="tabular ${pnlClass(c.pt.twr_pct)}">${fmtSignedPct(c.pt.twr_pct, 2)}</strong></div>
    `,
    render
  );
}

/* ==================== 小白名詞小抄彈窗與懸停提示 ==================== */
function setupGlossary() {
  const modal = document.getElementById("glossary-modal");
  const openBtn = document.getElementById("open-glossary-btn");
  const closeBtn = document.getElementById("close-glossary-btn");
  const itemsEl = document.getElementById("glossary-items");
  const popover = document.getElementById("term-popover");

  if (itemsEl) {
    itemsEl.innerHTML = GLOSSARY_ENTRIES.map((g) => `
      <article class="glossary-item">
        <div class="glossary-item-head">
          <span class="glossary-item-tag ${g.tagCls}">${escapeHtml(g.tag)}</span>
          <span class="glossary-item-term">${escapeHtml(g.term)}</span>
        </div>
        <p class="glossary-item-desc">${escapeHtml(g.desc)}</p>
      </article>
    `).join("");
  }

  let activeTipTrigger = null;
  let pinnedByClick = false;
  const canHover = window.matchMedia && window.matchMedia("(hover: hover) and (pointer: fine)").matches;

  function hidePopover() {
    if (!popover) return;
    popover.hidden = true;
    activeTipTrigger = null;
    pinnedByClick = false;
  }

  function showPopover(el) {
    if (!popover || !el) return;
    const key = el.getAttribute("data-glossary");
    const entry = GLOSSARY_MAP[key];
    if (!entry) return;

    popover.innerHTML = `
      <div class="term-pop-title">💡 ${escapeHtml(entry.term)}</div>
      <div class="term-pop-body">${escapeHtml(entry.desc)}</div>
    `;
    popover.hidden = false;
    activeTipTrigger = el;

    const rect = el.getBoundingClientRect();
    const popW = popover.offsetWidth || 300;
    const popH = popover.offsetHeight || 88;

    let left = rect.left + rect.width / 2 - popW / 2;
    if (left + popW > window.innerWidth - 12) left = window.innerWidth - popW - 12;
    if (left < 12) left = 12;

    let top = rect.bottom + 8;
    if (top + popH > window.innerHeight - 12) {
      top = Math.max(12, rect.top - popH - 8);
    }

    popover.style.left = `${left}px`;
    popover.style.top = `${top}px`;
  }

  // 事件代理：支援靜態與動態產生的關鍵詞標籤（桌面懸停＋點擊釘選、手機輕點開關）
  if (canHover) {
    document.addEventListener("mouseover", (e) => {
      if (pinnedByClick) return;
      const target = e.target.closest("[data-glossary]");
      if (target) showPopover(target);
    });

    document.addEventListener("mouseout", (e) => {
      if (pinnedByClick) return;
      const target = e.target.closest("[data-glossary]");
      if (!target) return;
      const next = e.relatedTarget;
      if (next && (target.contains(next) || (popover && popover.contains(next)))) return;
      hidePopover();
    });

    if (popover) {
      popover.addEventListener("mouseleave", () => {
        if (!pinnedByClick) hidePopover();
      });
    }
  }

  document.addEventListener("click", (e) => {
    const target = e.target.closest("[data-glossary]");
    if (target) {
      e.preventDefault();
      e.stopPropagation();
      if (pinnedByClick && activeTipTrigger === target && popover && !popover.hidden) {
        hidePopover();
      } else {
        pinnedByClick = true;
        showPopover(target);
      }
      return;
    }
    if (popover && !popover.hidden && !popover.contains(e.target)) {
      hidePopover();
    }
  });

  window.addEventListener("scroll", hidePopover, { passive: true });

  // 彈窗開關
  function openModal() {
    if (!modal) return;
    hidePopover();
    modal.hidden = false;
    document.body.style.overflow = "hidden";
    if (closeBtn) closeBtn.focus();
  }

  function closeModal() {
    if (!modal || modal.hidden) return;
    modal.hidden = true;
    document.body.style.overflow = "";
    if (openBtn) openBtn.focus();
  }

  if (openBtn) openBtn.addEventListener("click", openModal);
  if (closeBtn) closeBtn.addEventListener("click", closeModal);
  if (modal) {
    modal.addEventListener("click", (e) => {
      if (e.target === modal) closeModal();
    });
  }
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      closeModal();
      hidePopover();
    }
  });
}

/* ==================== 互動事件綁定 ==================== */
function bindControls() {
  setupGlossary();
  // 走勢圖區間切換
  document.querySelectorAll(".range-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const next = btn.getAttribute("data-range");
      if (!next || next === STATE.chartRange) return;
      STATE.chartRange = next;
      document.querySelectorAll(".range-btn").forEach((b) => {
        const active = b === btn;
        b.classList.toggle("is-active", active);
        b.setAttribute("aria-selected", active ? "true" : "false");
      });
      drawMainPerformanceChart();
    });
  });

  // 同期比特幣線開關
  const btcBtn = document.getElementById("btc-toggle-btn");
  btcBtn.addEventListener("click", () => {
    STATE.showBtcOverlay = !STATE.showBtcOverlay;
    btcBtn.setAttribute("aria-pressed", STATE.showBtcOverlay ? "true" : "false");
    drawMainPerformanceChart();
  });

  // 下半部 3 頁籤切換
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const tab = btn.getAttribute("data-tab");
      if (!tab || tab === STATE.activeTab) return;
      STATE.activeTab = tab;
      document.querySelectorAll(".tab-btn").forEach((b) => {
        const active = b === btn;
        b.classList.toggle("is-active", active);
        b.setAttribute("aria-selected", active ? "true" : "false");
      });
      document.querySelectorAll(".tab-panel").forEach((p) => {
        p.classList.toggle("is-active", p.id === `panel-${tab}`);
      });
      if (tab === "advanced") {
        requestAnimationFrame(() => {
          drawActualEquityChart(STATE.equity, STATE.summary ? STATE.summary.v2_cutover : null);
        });
      }
    });
  });

  // 持倉篩選
  document.querySelectorAll("#holdings-filters .filter-pill").forEach((btn) => {
    btn.addEventListener("click", () => {
      STATE.holdingsFilter = btn.getAttribute("data-filter") || "all";
      document.querySelectorAll("#holdings-filters .filter-pill").forEach((b) => {
        b.classList.toggle("is-active", b === btn);
      });
      renderHoldingsTab();
    });
  });

  // 持倉排序
  document.getElementById("holdings-sort").addEventListener("change", (e) => {
    STATE.holdingsSort = e.target.value || "pnl";
    renderHoldingsTab();
  });

  // 視窗縮放重繪圖表
  let resizeTimer = null;
  window.addEventListener("resize", () => {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => {
      drawMainPerformanceChart();
      if (STATE.activeTab === "advanced") {
        drawActualEquityChart(STATE.equity, STATE.summary ? STATE.summary.v2_cutover : null);
      }
    }, 80);
  });
}

/* ==================== 啟動主流程 ==================== */
async function initDashboard() {
  bindControls();

  const [summary, equity, engines, positionsData, trades, ledger] = await Promise.all([
    fetchJson("data/summary.json", null),
    fetchJson("data/equity.json", []),
    fetchJson("data/engines.json", []),
    fetchJson("data/positions.json", { engine1: [], engine2_spot: [], engine2_carry: [] }),
    fetchJson("data/trades.json", []),
    fetchJson("state/ledger.json", null),
  ]);

  STATE.summary = summary;
  STATE.equity = Array.isArray(equity) ? equity : [];
  STATE.engines = Array.isArray(engines) ? engines : [];
  STATE.positions = positionsData || { engine1: [], engine2_spot: [], engine2_carry: [] };
  STATE.trades = mergeEarlierClosedTrades(Array.isArray(trades) ? trades : [], ledger);
  STATE.unifiedHoldings = buildUnifiedHoldings(STATE.positions, STATE.summary);

  renderTopbar(STATE.summary);
  renderHero(STATE.summary, STATE.equity);
  drawMainPerformanceChart();
  renderConceptCards(STATE.summary);
  renderHoldingsTab();
  renderHistoryTab(STATE.trades, STATE.summary);
  renderAdvancedTab(STATE.summary, STATE.engines, STATE.positions, STATE.equity);

  // 非同步抓取 OKX 公開 BTC-USDT 日線，不阻塞首屏，失敗則優雅隱藏對比徽章
  if (STATE.equity.length >= 2) {
    const startTs = Number(STATE.equity[0].ts || 0);
    const candles = await fetchBtcDailyCandles(startTs);
    if (candles) {
      STATE.btcCandles = candles;
      renderBtcComparisonBadge();
      drawMainPerformanceChart();
    }
  }
}

initDashboard();
