"use strict";

(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  root.AskQA = api;
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  const DISCLAIMER =
    "Signal Desk 為紙上模擬、OKX 為模擬盤；此回答由免費模型產生，僅供參考，不是真錢投資建議。";
  const MAX_QUESTION_CHARS = 500;
  const RATE_PER_MIN = 5;
  const RATE_PER_DAY = 50;
  const MODEL_TIMEOUT_MS = 20000;
  const CORS_SKIP_MS = 1000;
  const RATE_KEY = "okx_ask_rate_v1";
  const BINANCE_SYMBOLS = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT"];
  const MODEL_CHAIN = [
    {
      id: "openrouter-glm",
      name: "OpenRouter",
      url: "https://openrouter.ai/api/v1/chat/completions",
      model: "z-ai/glm-5.3:free",
      keyField: "OPENROUTER_API_KEY",
      timeoutMs: MODEL_TIMEOUT_MS,
    },
    {
      id: "openrouter-nemotron-ultra",
      name: "OpenRouter",
      url: "https://openrouter.ai/api/v1/chat/completions",
      model: "nvidia/nemotron-3-ultra-550b-a55b:free",
      keyField: "OPENROUTER_API_KEY",
      timeoutMs: MODEL_TIMEOUT_MS,
    },
    {
      id: "openrouter-nemotron-lightning",
      name: "OpenRouter",
      url: "https://openrouter.ai/api/v1/chat/completions",
      model: "nvidia/nemotron-3.5-lightning:free",
      keyField: "OPENROUTER_API_KEY",
      timeoutMs: MODEL_TIMEOUT_MS,
    },
    {
      id: "arka",
      name: "Arka",
      url: "https://api.builditomi.com/v1/chat/completions",
      model: "arka-1.3-max",
      keyField: "ARKA_API_KEY",
      timeoutMs: CORS_SKIP_MS,
      corsSkip: true,
    },
    {
      id: "nvidia",
      name: "NVIDIA",
      url: "https://integrate.api.nvidia.com/v1/chat/completions",
      model: "z-ai/glm-5.3-flash",
      keyField: "NVIDIA_API_KEY",
      timeoutMs: CORS_SKIP_MS,
      corsSkip: true,
    },
    {
      id: "zai",
      name: "Z.ai",
      url: "https://api.z.ai/api/paas/v4/chat/completions",
      model: "glm-4.7-flash",
      keyField: "ZAI_API_KEY",
      timeoutMs: CORS_SKIP_MS,
      corsSkip: true,
    },
  ];

  const SYSTEM_PROMPT = [
    "你是 OKX 模擬盤雙引擎網站的問答助手。全程使用繁體中文（台灣用語），時間一律以台北時間（Asia/Taipei）表述。",
    "你只能根據使用者訊息裡的「事實包」JSON 回答，不得使用事實包以外的新聞、價格、持倉或研究結論。",
    "事實包沒有的東西不准說，也不准編；沒有就明確寫「沒有」或「網頁無此資料」。",
    "回答必須包含：偏多、偏空或觀望；建議的商品和方向（也可以建議不開）；理由；主要風險；看法在什麼情況下失效。",
    "每一個數字和理由都要標出處：事實包裡的哪個欄位、來自哪個檔案或 API、資料時間。",
    "策略訊號段由程式計算，你不得改寫那些數字。",
    "若問題與交易無關，例如問明牌、問要不要梭哈、閒聊，請禮貌拒答，並只根據事實包列出目前策略訊號狀態。",
    "不要下單，不要要求使用者提供金鑰。",
  ].join("\n");

  function nowMs(hooks) {
    if (hooks && typeof hooks.now === "function") return hooks.now();
    return Date.now();
  }

  function taipeiStamp(ms) {
    const d = new Date(ms);
    const fmt = new Intl.DateTimeFormat("en-CA", {
      timeZone: "Asia/Taipei",
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
      hourCycle: "h23",
    });
    const parts = Object.fromEntries(fmt.formatToParts(d).map((p) => [p.type, p.value]));
    return `${parts.year}-${parts.month}-${parts.day} ${parts.hour}:${parts.minute}:${parts.second}（台北時間）`;
  }

  function utcDateStr(ms) {
    return new Date(ms).toISOString().slice(0, 10);
  }

  function taipeiDateStr(ms) {
    return taipeiStamp(ms).slice(0, 10);
  }

  function decodeObfuscatedKey(value) {
    const raw = String(value || "").trim();
    if (!raw) return "";
    try {
      if (typeof Buffer !== "undefined") {
        return Buffer.from(raw, "base64").toString("utf8").split("").reverse().join("");
      }
      const bin = atob(raw);
      const bytes = Uint8Array.from(bin, (c) => c.charCodeAt(0));
      const text = new TextDecoder().decode(bytes);
      return text.split("").reverse().join("");
    } catch {
      return "";
    }
  }

  function readConfig(config) {
    const src = config || (typeof window !== "undefined" ? window.OKX_ASK_CONFIG : null) || {};
    return {
      ARKA_API_KEY: decodeObfuscatedKey(src.ARKA_API_KEY),
      NVIDIA_API_KEY: decodeObfuscatedKey(src.NVIDIA_API_KEY),
      ZAI_API_KEY: decodeObfuscatedKey(src.ZAI_API_KEY),
      OPENROUTER_API_KEY: decodeObfuscatedKey(src.OPENROUTER_API_KEY),
    };
  }

  function keysConfigured(config) {
    const c = readConfig(config);
    return MODEL_CHAIN.some((m) => Boolean(c[m.keyField]));
  }

  function memoryStorage(seed) {
    const map = new Map(Object.entries(seed || {}));
    return {
      getItem(k) {
        return map.has(k) ? map.get(k) : null;
      },
      setItem(k, v) {
        map.set(k, String(v));
      },
    };
  }

  function loadRateState(storage) {
    try {
      const raw = storage.getItem(RATE_KEY);
      const parsed = raw ? JSON.parse(raw) : {};
      return {
        minute: Array.isArray(parsed.minute) ? parsed.minute : [],
        day: parsed.day && typeof parsed.day === "object" ? parsed.day : {},
      };
    } catch {
      return { minute: [], day: {} };
    }
  }

  function checkRateLimit(storage, now) {
    const state = loadRateState(storage);
    const minuteHits = state.minute.filter((t) => now - t < 60000);
    const dayKey = taipeiDateStr(now);
    const dayCount = Number(state.day[dayKey] || 0);
    if (minuteHits.length >= RATE_PER_MIN) {
      return { ok: false, reason: "每個瀏覽器每分鐘最多 5 問，請稍後再試。" };
    }
    if (dayCount >= RATE_PER_DAY) {
      return { ok: false, reason: "每個瀏覽器每天最多 50 問，請明天再試。" };
    }
    return { ok: true, minuteHits, dayKey, dayCount };
  }

  function recordQuestion(storage, now) {
    const checked = checkRateLimit(storage, now);
    if (!checked.ok) return checked;
    const next = {
      minute: checked.minuteHits.concat([now]),
      day: { [checked.dayKey]: checked.dayCount + 1 },
    };
    storage.setItem(RATE_KEY, JSON.stringify(next));
    return { ok: true };
  }

  function isFiniteNum(v) {
    return v !== null && v !== undefined && v !== "" && Number.isFinite(Number(v));
  }

  function num(v) {
    return isFiniteNum(v) ? Number(v) : null;
  }

  function sma(values, n) {
    if (!Array.isArray(values) || values.length < n) return null;
    const slice = values.slice(values.length - n);
    const sum = slice.reduce((a, b) => a + b, 0);
    return sum / n;
  }

  function closedKlines(raw, now) {
    if (!Array.isArray(raw)) return [];
    return raw
      .map((row) => ({
        openTime: Number(row[0]),
        open: Number(row[1]),
        high: Number(row[2]),
        low: Number(row[3]),
        close: Number(row[4]),
        volume: Number(row[5]),
        closeTime: Number(row[6]),
      }))
      .filter((k) => Number.isFinite(k.close) && k.closeTime <= now);
  }

  function computeIndicators(klines) {
    const closes = klines.map((k) => k.close);
    const last = klines[klines.length - 1] || null;
    const sma20 = sma(closes, 20);
    const sma50 = sma(closes, 50);
    const last14 = klines.slice(-14);
    let range14 = null;
    let rangeHigh = null;
    let rangeLow = null;
    if (last14.length === 14) {
      rangeHigh = Math.max(...last14.map((k) => k.high));
      rangeLow = Math.min(...last14.map((k) => k.low));
      range14 = rangeHigh - rangeLow;
    }
    return {
      last_close: last ? last.close : null,
      last_close_time_utc: last ? new Date(last.closeTime).toISOString() : null,
      sma20,
      sma50,
      close_vs_sma20: last && sma20 != null ? (last.close > sma20 ? "收盤在 SMA20 之上" : last.close < sma20 ? "收盤在 SMA20 之下" : "收盤等於 SMA20") : "資料不足",
      close_vs_sma50: last && sma50 != null ? (last.close > sma50 ? "收盤在 SMA50 之上" : last.close < sma50 ? "收盤在 SMA50 之下" : "收盤等於 SMA50") : "資料不足",
      range14,
      range14_high: rangeHigh,
      range14_low: rangeLow,
      formulas: {
        sma20: "SMA20 = 最近 20 根已收盤收盤價的算術平均",
        sma50: "SMA50 = 最近 50 根已收盤收盤價的算術平均",
        range14: "近 14 期波動範圍 = 最近 14 根已收盤 K 線最高價最大值 − 最低價最小值",
      },
      raw: {
        closes_tail: closes.slice(-5),
        sma20_inputs: closes.slice(-20),
        sma50_inputs: closes.slice(-50),
        range14_highs: last14.map((k) => k.high),
        range14_lows: last14.map((k) => k.low),
      },
    };
  }

  function computeAiShortTermSignal(symbol, klines15m, sourceTime) {
    const name = "AI 短線策略（15 分鐘放量突破）";
    if (!Array.isArray(klines15m) || klines15m.length < 21) {
      return {
        strategy: name,
        has_signal: false,
        direction: "無",
        product: symbol,
        trigger: "15 分鐘已收盤 K 線不足 21 根，無法計算",
        trigger_values: {},
        stop_loss: "無",
        take_profit: "無",
        source: "https://data-api.binance.vision/api/v3/klines",
        data_time: sourceTime || "無",
        note: "此策略在開始模擬前沒有經過嚴格回測。",
      };
    }
    const last = klines15m[klines15m.length - 1];
    const prior = klines15m.slice(-21, -1);
    const priorHigh = Math.max(...prior.map((k) => k.high));
    const priorLow = Math.min(...prior.map((k) => k.low));
    const priorVolAvg = prior.reduce((a, k) => a + k.volume, 0) / prior.length;
    const volOk = last.volume > priorVolAvg;
    const longHit = last.close > priorHigh && volOk;
    const shortHit = last.close < priorLow && volOk;
    let direction = "無";
    let stop = "無";
    let take = "無";
    if (longHit) {
      direction = "做多";
      stop = last.low;
      take = last.close + 1.5 * (last.close - last.low);
    } else if (shortHit) {
      direction = "做空";
      stop = last.high;
      take = last.close - 1.5 * (last.high - last.close);
    }
    return {
      strategy: name,
      has_signal: longHit || shortHit,
      direction,
      product: symbol,
      trigger: longHit
        ? "收盤突破前 20 根最高價，且成交量高於前 20 根均量"
        : shortHit
          ? "收盤跌破前 20 根最低價，且成交量高於前 20 根均量"
          : "未同時滿足突破與放量",
      trigger_values: {
        close: last.close,
        prior_20_high: priorHigh,
        prior_20_low: priorLow,
        volume: last.volume,
        prior_20_avg_volume: priorVolAvg,
        bar_high: last.high,
        bar_low: last.low,
        formula_long: "做多：close > 前 20 根最高價 且 volume > 前 20 根均量；停損 = 該根最低價；停利 = close + 1.5 × (close − 停損)",
        formula_short: "做空：close < 前 20 根最低價 且 volume > 前 20 根均量；停損 = 該根最高價；停利 = close − 1.5 × (停損 − close)",
      },
      stop_loss: stop,
      take_profit: take,
      source: "https://data-api.binance.vision/api/v3/klines?symbol=" + symbol + "&interval=15m",
      data_time: sourceTime || new Date(last.closeTime).toISOString(),
      note: "此策略在開始模擬前沒有經過嚴格回測。最長持有 4 小時。",
    };
  }

  function nextDailyRebalanceTaipei(lastDate, now) {
    const todayUtc = utcDateStr(now);
    const hourUtc = new Date(now).getUTCHours();
    if (lastDate === todayUtc) {
      const next = new Date(Date.UTC(
        Number(todayUtc.slice(0, 4)),
        Number(todayUtc.slice(5, 7)) - 1,
        Number(todayUtc.slice(8, 10)) + 1,
        4, 0, 0
      ));
      return taipeiStamp(next.getTime());
    }
    if (hourUtc >= 4) {
      return "已過今日台北 12:00，且今日尚未記錄完成調倉；下一次排程仍以每日台北 12:00 為準";
    }
    const todayNoon = new Date(Date.UTC(
      Number(todayUtc.slice(0, 4)),
      Number(todayUtc.slice(5, 7)) - 1,
      Number(todayUtc.slice(8, 10)),
      4, 0, 0
    ));
    return taipeiStamp(todayNoon.getTime());
  }

  function buildEngineSignals(site, market, now) {
    const signals = [];
    const summary = site.summary || {};
    const ledger = site.ledger || {};
    const positions = site.positions || {};
    const recon = site.reconciliation || {};
    const e1 = summary.engine1 || {};
    const e2 = summary.engine2 || {};
    const e1Ledger = ledger.engine1 || {};
    const e2Ledger = ledger.engine2 || {};
    const sel = e1Ledger.last_selection_meta || null;
    const spotMeta = e2Ledger.last_spot_meta || null;
    const carryMeta = e2Ledger.last_carry_meta || null;
    const dataTime = summary.last_updated_tpe || recon.checked_at_tpe || taipeiStamp(now);

    signals.push({
      strategy: "對帳狀態",
      has_signal: recon.status === "consistent",
      direction: recon.status || "網頁無此資料",
      product: "OKX 模擬盤帳戶",
      trigger: "reconciliation.json 的 status 與最後對帳時間",
      trigger_values: {
        status: recon.status || "網頁無此資料",
        checked_at_tpe: recon.checked_at_tpe || "網頁無此資料",
        inconsistency_count: recon.inconsistency_count ?? "網頁無此資料",
      },
      stop_loss: "不適用",
      take_profit: "不適用",
      source: "data/okx_snapshot/reconciliation.json",
      data_time: recon.checked_at_tpe || "網頁無此資料",
    });

    const e1Next = nextDailyRebalanceTaipei(e1.last_rebal_date || e1Ledger.last_rebal_date, now);
    signals.push({
      strategy: "引擎一：每日 1/7 平滑強弱配對合約",
      has_signal: Boolean((positions.engine1 || []).length),
      direction: "多空配對持有",
      product: "OKX USDT 永續（成交額前 40）",
      trigger: "每日台北 12:00 做 1/7 平滑調倉；完整即時重算 40 幣 14/28/60 日動能排名所需的全部候選資料，若網頁未提供則不重算",
      trigger_values: {
        last_rebal_date: e1.last_rebal_date || e1Ledger.last_rebal_date || "網頁無此資料",
        last_rebal_tpe: e1.last_rebal_tpe || "網頁無此資料",
        next_rebalance_tpe: e1Next,
        long_count: e1.long_count ?? "網頁無此資料",
        short_count: e1.short_count ?? "網頁無此資料",
        week_leverage: e1.week_leverage ?? "網頁無此資料",
        n_candidates: sel ? sel.n_candidates : "網頁無此資料",
        k_selected_long: sel ? sel.k_selected_long : "網頁無此資料",
        k_selected_short: sel ? sel.k_selected_short : "網頁無此資料",
        live_full_ranking: "網頁無此資料",
        rule: "做多分數最高 8 檔、做空分數最低 8 檔；過去 24 小時 8 小時等價資金費 < -0.03% 的幣不做空；空單硬停損 = 進場價 × 1.35；多單無硬停損、無停利；當日已停損空單不補開",
      },
      stop_loss: "空單：進場價 × 1.35；多單：無硬停損",
      take_profit: "無停利",
      source: "data/summary.json + data/positions.json + state/ledger.json",
      data_time: dataTime,
      next_action: "下一次每日調倉前，既有持倉續抱；空單若觸及 -35% 停損則平倉且當日不補開。完整新排名：" + (sel ? "以帳本 last_selection_meta 為最近一次結果" : "網頁無此資料"),
    });

    (positions.engine1 || []).forEach((p) => {
      const isShort = p.pos_side === "short";
      const sl = isShort
        ? (p.stop_loss != null ? p.stop_loss : (isFiniteNum(p.entry_price) ? Number(p.entry_price) * 1.35 : "網頁無此資料"))
        : "無硬停損";
      signals.push({
        strategy: "引擎一持倉",
        has_signal: true,
        direction: isShort ? "做空" : "做多",
        product: p.inst_id,
        trigger: p.exit_rule_desc || "每天中午依強弱榜調整七分之一部位",
        trigger_values: {
          entry_price: p.entry_price,
          current_price: p.current_price,
          weight_pct: p.weight_pct,
          sl_status: p.sl_status || (isShort ? "空單停損" : "無硬停損（多單）"),
        },
        stop_loss: sl,
        take_profit: "無停利",
        source: "data/positions.json",
        data_time: dataTime,
      });
    });

    const e2Next = nextDailyRebalanceTaipei(e2Ledger.last_spot_daily_date, now);
    const nAbove = spotMeta ? spotMeta.n_above_ma50 : "網頁無此資料";
    signals.push({
      strategy: "引擎二：現貨 50 日均線",
      has_signal: Number(nAbove) > 0,
      direction: Number(nAbove) > 0 ? "做多現貨" : "空手／現金",
      product: (spotMeta && spotMeta.pool_top10) ? spotMeta.pool_top10.join("、") : "主流現貨前 10",
      trigger: "最近已收盤日線收盤價 > 50 日均線才持有；否則空手",
      trigger_values: {
        n_above_ma50: nAbove,
        vt_scale: e2.vt_scale ?? (spotMeta ? spotMeta.vt_scale : "網頁無此資料"),
        target_spot_exposure_pct: spotMeta ? spotMeta.target_spot_exposure_pct : "網頁無此資料",
        last_spot_rebal_tpe: e2.last_spot_rebal_tpe || "網頁無此資料",
        next_spot_check_tpe: e2Next,
        coin_checks: spotMeta ? spotMeta.coin_checks : "網頁無此資料",
        live_ma50_recompute: "若需重算而未抓到足夠日線，標示網頁無此資料；此處優先使用帳本 last_spot_meta",
      },
      stop_loss: "跌破 50 日均線則於下次日檢出場（規則出場，非固定價停損）",
      take_profit: "無固定停利",
      source: "state/ledger.json last_spot_meta + data/summary.json",
      data_time: dataTime,
      next_action: Number(nAbove) === 0
        ? "最近一次日檢沒有幣站上 50 日均線，現貨維持空手，直到下一次台北 12:00 日檢"
        : "下一次台北 12:00 再檢查 50 日均線",
    });

    const carryHeld = positions.engine2_carry || [];
    const carryCandidates = (carryMeta && carryMeta.candidates_top) || [];
    signals.push({
      strategy: "引擎二：閒錢期現套利",
      has_signal: carryHeld.length > 0,
      direction: carryHeld.length ? "買現貨＋空永續" : "無套利倉",
      product: carryHeld.map((c) => c.swap_id).join("、") || "無",
      trigger: "上市滿 180 天、近 7 日平均 8 小時資金費 >= 0.015% 才進場；近 7 日平均 < 0.005% 或出現負費率／極端費率／1 小時結算則出場；最多 5 槽、每槽 16%、合計上限 80%、保留 10% 現金；兩邊差距超過 20% 再平衡",
      trigger_values: {
        carry_count: e2.carry_count ?? carryHeld.length,
        carry_slots_max: 5,
        allowed_carry_cap_usdt: carryMeta ? carryMeta.allowed_carry_cap_usdt : "網頁無此資料",
        free_cash_pct: carryMeta ? carryMeta.free_cash_pct : "網頁無此資料",
        candidates_top: carryCandidates.length ? carryCandidates : "網頁無此資料",
        next_carry_patrol: "4 小時巡檢（停損／套利熔斷）",
      },
      stop_loss: "資金費轉弱、負費率、極端費率或 1 小時結算時平倉",
      take_profit: "無固定停利，以資金費條件出場",
      source: "data/positions.json + state/ledger.json last_carry_meta",
      data_time: dataTime,
    });

    carryHeld.forEach((c) => {
      const live = (market.okx || {})[c.swap_id] || {};
      const avg7 = carryCandidates.find((x) => x.swap_symbol === c.swap_id);
      signals.push({
        strategy: "引擎二套利持倉",
        has_signal: true,
        direction: "買現貨＋空永續",
        product: c.swap_id,
        trigger: c.exit_rule_desc,
        trigger_values: {
          entry_avg_8h_pct: c.entry_avg_8h_pct,
          delta_drift_pct: c.delta_drift_pct,
          current_spot_px: c.current_spot_px,
          current_perp_px: c.current_perp_px,
          okx_last: live.last ?? "網頁無此資料",
          okx_funding_rate: live.funding_rate ?? "網頁無此資料",
          ledger_avg_7d_rate_8h: avg7 ? avg7.avg_7d_rate_8h : "網頁無此資料",
          ledger_latest_rate_8h: avg7 ? avg7.latest_rate_8h : "網頁無此資料",
        },
        stop_loss: "資金費條件出場，無固定價格停損",
        take_profit: "無固定停利",
        source: "data/positions.json + OKX 公開 funding-rate / ticker",
        data_time: live.data_time || dataTime,
      });
    });

    BINANCE_SYMBOLS.forEach((sym) => {
      const pack = (market.binance || {})[sym];
      if (!pack) return;
      signals.push(computeAiShortTermSignal(sym, pack.klines_15m || [], pack.data_time));
    });

    return signals;
  }

  function collectNumbers(value, out, path) {
    if (value == null) return;
    if (typeof value === "number" && Number.isFinite(value)) {
      out.push({ path, value });
      return;
    }
    if (typeof value === "string") {
      const n = Number(value);
      if (value.trim() !== "" && Number.isFinite(n) && /^-?\d+(\.\d+)?$/.test(value.trim())) {
        out.push({ path, value: n });
      }
      return;
    }
    if (Array.isArray(value)) {
      value.forEach((v, i) => collectNumbers(v, out, path + "[" + i + "]"));
      return;
    }
    if (typeof value === "object") {
      Object.keys(value).forEach((k) => collectNumbers(value[k], out, path ? path + "." + k : k));
    }
  }

  function numbersClose(a, b) {
    if (!Number.isFinite(a) || !Number.isFinite(b)) return false;
    if (a === b) return true;
    const scale = Math.max(1, Math.abs(a), Math.abs(b));
    return Math.abs(a - b) <= 1e-8 * scale || Math.abs(a - b) <= 1e-6;
  }

  function extractPriceNumbers(text) {
    const found = [];
    const re = /(?<![A-Za-z0-9_])(-?\d+\.\d+|-?\d{2,})(?![A-Za-z0-9_])/g;
    let m;
    while ((m = re.exec(String(text || "")))) {
      const raw = m[1];
      const n = Number(raw);
      if (!Number.isFinite(n)) continue;
      if (/^(19|20)\d{2}$/.test(raw)) continue;
      if (!raw.includes(".") && Math.abs(n) < 20) continue;
      found.push({ raw, value: n, index: m.index });
    }
    return found;
  }

  function checkAnswerNumbers(text, factPack) {
    const catalog = [];
    collectNumbers(factPack, catalog, "");
    const extracted = extractPriceNumbers(text);
    const missing = [];
    const matched = [];
    extracted.forEach((item) => {
      const hit = catalog.find((c) => numbersClose(c.value, item.value));
      if (hit) matched.push({ ...item, fact_path: hit.path, fact_value: hit.value });
      else missing.push(item);
    });
    return { extracted, matched, missing };
  }

  function highlightMissingPrices(text, missing) {
    let html = escapeHtml(text);
    const uniq = [];
    missing.forEach((m) => {
      if (!uniq.includes(m.raw)) uniq.push(m.raw);
    });
    uniq.sort((a, b) => b.length - a.length);
    uniq.forEach((raw) => {
      const safe = escapeHtml(raw);
      html = html.split(safe).join('<span class="ask-missing-num">' + safe + "（未在資料中找到）</span>");
    });
    return html.replace(/\n/g, "<br>");
  }

  function escapeHtml(raw) {
    return String(raw ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function isUnrelatedQuestion(q) {
    const text = String(q || "");
    const tradeHints = /策略|訊號|持倉|開單|進場|引擎|資金費|停損|停利|BTC|ETH|SOL|BNB|XRP|合約|現貨|對帳|套利|均線|放量|突破|調倉|再平衡/i;
    const unrelated = /明牌|梭哈|樂透|運勢|天氣|你好嗎|講個笑話|吃什麼|股票明牌/;
    if (unrelated.test(text) && !tradeHints.test(text)) return true;
    if (unrelated.test(text) && /梭哈|明牌/.test(text)) return true;
    return false;
  }

  function buildFactPack(payload) {
    return {
      generated_at_taipei: payload.generated_at_taipei,
      question: payload.question,
      reconciliation: payload.reconciliation,
      strategy_signals: payload.strategy_signals,
      market: payload.market,
      positions: payload.positions,
      research: payload.research,
      sources: payload.sources,
    };
  }

  function fallbackListing(factPack) {
    const lines = ["四條模型都無法使用，改為直接列出策略訊號與行情數據。", ""];
    (factPack.strategy_signals || []).forEach((s, i) => {
      lines.push(
        `${i + 1}. ${s.strategy}｜訊號：${s.has_signal ? "有" : "無"}｜方向：${s.direction}｜商品：${s.product}`
      );
      lines.push(`   觸發：${s.trigger}`);
      lines.push(`   數值：${JSON.stringify(s.trigger_values)}`);
      lines.push(`   停損：${s.stop_loss}｜停利：${s.take_profit}`);
      lines.push(`   來源：${s.source}｜時間：${s.data_time}`);
    });
    lines.push("");
    lines.push("行情數據：");
    const binance = (factPack.market && factPack.market.binance) || {};
    Object.keys(binance).forEach((sym) => {
      const m = binance[sym];
      lines.push(
        `${sym} 最新價 ${m.last_price}，24h 漲跌 ${m.change_pct_24h}% ，資料時間 ${m.data_time}`
      );
    });
    const okx = (factPack.market && factPack.market.okx) || {};
    Object.keys(okx).forEach((inst) => {
      const m = okx[inst];
      lines.push(`${inst} OKX 最新價 ${m.last}，資金費率 ${m.funding_rate}，資料時間 ${m.data_time}`);
    });
    lines.push("");
    lines.push(DISCLAIMER);
    return lines.join("\n");
  }

  async function fetchJson(url, hooks) {
    const fetchImpl = (hooks && hooks.fetchImpl) || fetch;
    const resp = await fetchImpl(url);
    if (!resp.ok) throw new Error("HTTP " + resp.status + " " + url);
    return resp.json();
  }

  async function loadSiteData(hooks) {
    const base = (hooks && hooks.siteBase) || "";
    const get = async (path, fallback) => {
      try {
        return await fetchJson(base + path + (path.includes("?") ? "&" : "?") + "t=" + nowMs(hooks), hooks);
      } catch {
        return fallback;
      }
    };
    const [summary, positions, strategies, ledger, reconciliation, positionsView, meta, research] = await Promise.all([
      get("data/summary.json", null),
      get("data/positions.json", null),
      get("data/strategies.json", null),
      get("state/ledger.json", null),
      get("data/okx_snapshot/reconciliation.json", null),
      get("data/okx_snapshot/positions_view.json", null),
      get("data/okx_snapshot/meta.json", null),
      get("ask_research_summary.json", { items: [] }),
    ]);
    return { summary, positions, strategies, ledger, reconciliation, positionsView, meta, research };
  }

  async function loadMarketData(site, hooks) {
    const now = nowMs(hooks);
    const binance = {};
    await Promise.all(
      BINANCE_SYMBOLS.map(async (sym) => {
        try {
          const [ticker, k15, k1h, k4h, k1d] = await Promise.all([
            fetchJson(`https://data-api.binance.vision/api/v3/ticker/24hr?symbol=${sym}`, hooks),
            fetchJson(`https://data-api.binance.vision/api/v3/klines?symbol=${sym}&interval=15m&limit=60`, hooks),
            fetchJson(`https://data-api.binance.vision/api/v3/klines?symbol=${sym}&interval=1h&limit=60`, hooks),
            fetchJson(`https://data-api.binance.vision/api/v3/klines?symbol=${sym}&interval=4h&limit=60`, hooks),
            fetchJson(`https://data-api.binance.vision/api/v3/klines?symbol=${sym}&interval=1d&limit=60`, hooks),
          ]);
          const c15 = closedKlines(k15, now);
          const c1h = closedKlines(k1h, now);
          const c4h = closedKlines(k4h, now);
          const c1d = closedKlines(k1d, now);
          binance[sym] = {
            last_price: num(ticker.lastPrice),
            change_pct_24h: num(ticker.priceChangePercent),
            data_time: taipeiStamp(now),
            source_ticker: `https://data-api.binance.vision/api/v3/ticker/24hr?symbol=${sym}`,
            source_klines: "https://data-api.binance.vision/api/v3/klines",
            klines_15m: c15,
            intervals: {
              "15m": computeIndicators(c15),
              "1h": computeIndicators(c1h),
              "4h": computeIndicators(c4h),
              "1d": computeIndicators(c1d),
            },
          };
        } catch (err) {
          binance[sym] = { error: String(err && err.message ? err.message : err), data_time: taipeiStamp(now) };
        }
      })
    );

    const held = [];
    ((site.positions && site.positions.engine1) || []).forEach((p) => held.push(p.inst_id));
    ((site.positions && site.positions.engine2_carry) || []).forEach((p) => held.push(p.swap_id));
    const uniq = Array.from(new Set(held.filter(Boolean)));
    const okx = {};
    await Promise.all(
      uniq.map(async (inst) => {
        try {
          const [ticker, funding] = await Promise.all([
            fetchJson(`https://www.okx.com/api/v5/market/ticker?instId=${encodeURIComponent(inst)}`, hooks),
            fetchJson(`https://www.okx.com/api/v5/public/funding-rate?instId=${encodeURIComponent(inst)}`, hooks),
          ]);
          const t0 = ticker && ticker.data && ticker.data[0] ? ticker.data[0] : {};
          const f0 = funding && funding.data && funding.data[0] ? funding.data[0] : {};
          okx[inst] = {
            last: num(t0.last),
            funding_rate: num(f0.fundingRate),
            next_funding_time: f0.nextFundingTime || null,
            data_time: taipeiStamp(now),
            source_ticker: `https://www.okx.com/api/v5/market/ticker?instId=${inst}`,
            source_funding: `https://www.okx.com/api/v5/public/funding-rate?instId=${inst}`,
          };
        } catch (err) {
          okx[inst] = { error: String(err && err.message ? err.message : err), data_time: taipeiStamp(now) };
        }
      })
    );
    return { binance, okx, fetched_at_taipei: taipeiStamp(now) };
  }

  function slimMarket(market) {
    const binance = {};
    Object.keys(market.binance || {}).forEach((sym) => {
      const m = market.binance[sym];
      binance[sym] = {
        last_price: m.last_price,
        change_pct_24h: m.change_pct_24h,
        data_time: m.data_time,
        source_ticker: m.source_ticker,
        source_klines: m.source_klines,
        error: m.error,
        intervals: m.intervals,
      };
    });
    return { binance, okx: market.okx, fetched_at_taipei: market.fetched_at_taipei };
  }

  async function buildLiveFactPack(question, hooks) {
    const now = nowMs(hooks);
    const site = (hooks && hooks.siteData) || (await loadSiteData(hooks));
    const market = (hooks && hooks.marketData) || (await loadMarketData(site, hooks));
    const signals = buildEngineSignals(site, market, now);
    const recon = site.reconciliation || {};
    return buildFactPack({
      generated_at_taipei: taipeiStamp(now),
      question,
      reconciliation: {
        status: recon.status || "網頁無此資料",
        checked_at_tpe: recon.checked_at_tpe || "網頁無此資料",
        inconsistency_count: recon.inconsistency_count ?? "網頁無此資料",
        source: "data/okx_snapshot/reconciliation.json",
      },
      strategy_signals: signals,
      market: slimMarket(market),
      positions: {
        engine1: (site.positions && site.positions.engine1) || [],
        engine2_spot: (site.positions && site.positions.engine2_spot) || [],
        engine2_carry: (site.positions && site.positions.engine2_carry) || [],
        source: "data/positions.json",
      },
      research: site.research || { items: [] },
      sources: [
        "data/summary.json",
        "data/positions.json",
        "data/strategies.json",
        "state/ledger.json",
        "data/okx_snapshot/reconciliation.json",
        "data/okx_snapshot/positions_view.json",
        "ask_research_summary.json",
        "https://data-api.binance.vision/api/v3/ticker/24hr",
        "https://data-api.binance.vision/api/v3/klines",
        "https://www.okx.com/api/v5/market/ticker",
        "https://www.okx.com/api/v5/public/funding-rate",
      ],
    });
  }

  async function callOneModel(entry, apiKey, messages, hooks) {
    const fetchImpl = (hooks && hooks.fetchImpl) || fetch;
    const timeoutMs = (hooks && hooks.timeoutMs) || entry.timeoutMs || MODEL_TIMEOUT_MS;
    const ctrl = typeof AbortController !== "undefined" ? new AbortController() : null;
    const timer = setTimeout(() => ctrl && ctrl.abort(), timeoutMs);
    try {
      const resp = await fetchImpl(entry.url, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: "Bearer " + apiKey,
        },
        body: JSON.stringify({
          model: entry.model,
          messages,
          temperature: 0.2,
        }),
        signal: ctrl ? ctrl.signal : undefined,
      });
      if (!resp.ok) {
        const reason = resp.status === 429 ? "HTTP 429 限流" : "HTTP " + resp.status;
        return { ok: false, reason, status: resp.status };
      }
      const data = await resp.json();
      const text =
        data &&
        data.choices &&
        data.choices[0] &&
        data.choices[0].message &&
        data.choices[0].message.content;
      if (!text) return { ok: false, reason: "空白回應" };
      return { ok: true, text: String(text), model: entry };
    } catch (err) {
      const msg = String(err && err.message ? err.message : err);
      const cors = /Failed to fetch|NetworkError|CORS|abort/i.test(msg);
      if (entry.corsSkip && cors) {
        return { ok: false, reason: "CORS 失敗，1 秒內跳過：" + msg, cors: true };
      }
      return { ok: false, reason: cors ? "CORS 或逾時或網路失敗：" + msg : msg };
    } finally {
      clearTimeout(timer);
    }
  }

  async function callModelsWithFallback(messages, config, hooks) {
    const keys = readConfig(config);
    const attempts = [];
    for (const entry of MODEL_CHAIN) {
      const apiKey = keys[entry.keyField];
      if (!apiKey) {
        attempts.push({ id: entry.id, skipped: true, reason: "金鑰未設定" });
        continue;
      }
      const result = await callOneModel(entry, apiKey, messages, hooks);
      attempts.push({ id: entry.id, skipped: false, ok: result.ok, reason: result.reason || null });
      if (result.ok) return { ok: true, text: result.text, model: entry, attempts };
    }
    return { ok: false, attempts };
  }

  function renderSignalsHtml(signals) {
    return (signals || [])
      .map((s) => {
        return (
          '<article class="ask-signal-card">' +
          "<h4>" + escapeHtml(s.strategy) + "</h4>" +
          '<div class="ask-signal-grid">' +
          "<div><span>有沒有訊號</span><strong>" + (s.has_signal ? "有" : "無") + "</strong></div>" +
          "<div><span>方向</span><strong>" + escapeHtml(s.direction) + "</strong></div>" +
          "<div><span>商品</span><strong>" + escapeHtml(s.product) + "</strong></div>" +
          "<div><span>停損</span><strong>" + escapeHtml(s.stop_loss) + "</strong></div>" +
          "<div><span>停利</span><strong>" + escapeHtml(s.take_profit) + "</strong></div>" +
          "<div><span>資料時間</span><strong>" + escapeHtml(s.data_time) + "</strong></div>" +
          "</div>" +
          "<p>觸發條件：" + escapeHtml(s.trigger) + "</p>" +
          "<pre class=\"ask-pre\">" + escapeHtml(JSON.stringify(s.trigger_values, null, 2)) + "</pre>" +
          "<p class=\"ask-src\">資料來源：" + escapeHtml(s.source) + "</p>" +
          (s.next_action ? "<p>" + escapeHtml(s.next_action) + "</p>" : "") +
          (s.note ? "<p class=\"ask-note\">" + escapeHtml(s.note) + "</p>" : "") +
          "</article>"
        );
      })
      .join("");
  }

  function renderMarketHtml(market) {
    const rows = [];
    const binance = (market && market.binance) || {};
    Object.keys(binance).forEach((sym) => {
      const m = binance[sym];
      if (m.error) {
        rows.push("<p>" + escapeHtml(sym) + "：行情取得失敗（" + escapeHtml(m.error) + "）</p>");
        return;
      }
      const d1 = (m.intervals && m.intervals["1d"]) || {};
      rows.push(
        '<article class="ask-signal-card">' +
          "<h4>" + escapeHtml(sym) + "</h4>" +
          "<p>最新價 " + escapeHtml(m.last_price) + "｜24 小時漲跌幅 " + escapeHtml(m.change_pct_24h) + "%</p>" +
          "<p>日線最近收盤 " + escapeHtml(d1.last_close) + "｜SMA20 " + escapeHtml(d1.sma20) + "｜SMA50 " + escapeHtml(d1.sma50) + "</p>" +
          "<p>" + escapeHtml(d1.close_vs_sma20) + "｜" + escapeHtml(d1.close_vs_sma50) + "</p>" +
          "<p>近 14 期波動範圍 " + escapeHtml(d1.range14) + "（公式：最高價最大值 − 最低價最小值）</p>" +
          "<p class=\"ask-src\">來源：" + escapeHtml(m.source_ticker) + " 與 " + escapeHtml(m.source_klines) + "｜" + escapeHtml(m.data_time) + "</p>" +
          "</article>"
      );
    });
    return rows.join("");
  }

  async function handleAsk(question, hooks) {
    const q = String(question || "").trim();
    if (!q) return { ok: false, error: "請先輸入問題。" };
    if (q.length > MAX_QUESTION_CHARS) return { ok: false, error: "每題最多 500 字。" };
    const storage = (hooks && hooks.storage) || (typeof localStorage !== "undefined" ? localStorage : memoryStorage());
    const now = nowMs(hooks);
    const limited = recordQuestion(storage, now);
    if (!limited.ok) return { ok: false, error: limited.reason };

    const factPack = (hooks && hooks.factPack) || (await buildLiveFactPack(q, hooks));
    const unrelated = isUnrelatedQuestion(q);
    const config = (hooks && hooks.config) || (typeof window !== "undefined" ? window.OKX_ASK_CONFIG : {});
    const configured = keysConfigured(config);

    const result = {
      ok: true,
      question: q,
      factPack,
      signalsHtml: renderSignalsHtml(factPack.strategy_signals),
      marketHtml: renderMarketHtml(factPack.market),
      disclaimer: DISCLAIMER,
      modelName: null,
      aiText: "",
      aiHtml: "",
      fallback: false,
      keysMissing: !configured,
      unrelated,
      attempts: [],
    };

    if (unrelated) {
      result.aiText = "這個問題與交易無關，因此不提供明牌、梭哈或閒聊回答。以下只列出目前策略訊號狀態。";
      result.aiHtml = escapeHtml(result.aiText);
      result.modelName = "未呼叫模型";
      return result;
    }

    if (!configured) {
      result.aiText = "金鑰未設定，AI 判斷尚未啟用。策略訊號與行情仍依公開資料顯示。";
      result.aiHtml = escapeHtml(result.aiText);
      result.modelName = "金鑰未設定";
      return result;
    }

    const messages = [
      { role: "system", content: SYSTEM_PROMPT },
      {
        role: "user",
        content: "問題：\n" + q + "\n\n事實包：\n" + JSON.stringify(factPack),
      },
    ];
    const llm = await callModelsWithFallback(messages, config, hooks);
    result.attempts = llm.attempts;
    if (!llm.ok) {
      result.fallback = true;
      result.modelName = "四條模型皆失敗";
      result.aiText = fallbackListing(factPack);
      result.aiHtml = escapeHtml(result.aiText).replace(/\n/g, "<br>");
      return result;
    }
    result.modelName = llm.model.name + " / " + llm.model.model;
    result.aiText = llm.text;
    const checked = checkAnswerNumbers(llm.text, factPack);
    result.numberCheck = checked;
    result.aiHtml = highlightMissingPrices(llm.text, checked.missing);
    return result;
  }

  function setStatus(text) {
    const el = document.getElementById("ask-status");
    if (el) el.textContent = text;
  }

  function renderAnswer(result) {
    const box = document.getElementById("ask-answer");
    if (!box) return;
    if (!result.ok) {
      box.innerHTML = '<div class="ask-error">' + escapeHtml(result.error) + "</div>";
      return;
    }
    const recon = result.factPack.reconciliation || {};
    box.innerHTML =
      '<section class="ask-block" id="ask-signals-block">' +
      "<h3>策略訊號（程式計算，不經過 LLM）</h3>" +
      "<p>對帳狀態：<strong>" + escapeHtml(recon.status) + "</strong>｜最後對帳時間：<strong>" +
      escapeHtml(recon.checked_at_tpe) + "</strong></p>" +
      result.signalsHtml +
      "<h3>行情數據</h3>" +
      result.marketHtml +
      "</section>" +
      '<section class="ask-block" id="ask-ai-block">' +
      "<h3>AI 綜合判斷（LLM）</h3>" +
      '<p class="ask-model">回答模型：' + escapeHtml(result.modelName || "無") + "</p>" +
      '<div class="ask-ai-text">' + (result.aiHtml || "") + "</div>" +
      "</section>" +
      '<p class="ask-disclaimer">' + escapeHtml(DISCLAIMER) + "</p>" +
      '<details class="ask-details"><summary>事實包原文</summary><pre class="ask-pre">' +
      escapeHtml(JSON.stringify(result.factPack, null, 2)) +
      "</pre></details>" +
      '<details class="ask-details"><summary>依據清單</summary><ul>' +
      (result.factPack.sources || []).map((s) => "<li>" + escapeHtml(s) + "</li>").join("") +
      "</ul></details>";
  }

  async function previewSignals() {
    setStatus("正在載入策略訊號與行情...");
    try {
      const factPack = await buildLiveFactPack("（預覽）", window.OKX_ASK_TEST || {});
      renderAnswer({
        ok: true,
        factPack,
        signalsHtml: renderSignalsHtml(factPack.strategy_signals),
        marketHtml: renderMarketHtml(factPack.market),
        modelName: keysConfigured() ? "尚未提問" : "金鑰未設定",
        aiHtml: keysConfigured()
          ? "送出問題後才會產生 AI 綜合判斷。"
          : "金鑰未設定，AI 判斷尚未啟用。策略訊號與行情仍依公開資料顯示。",
      });
      setStatus(keysConfigured() ? "策略訊號已更新" : "金鑰未設定，AI 判斷尚未啟用");
    } catch (err) {
      setStatus("載入失敗：" + (err && err.message ? err.message : err));
    }
  }

  function bindAskUi() {
    const form = document.getElementById("ask-form");
    if (!form || form.dataset.bound === "1") return;
    form.dataset.bound = "1";
    form.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const input = document.getElementById("ask-input");
      const q = input ? input.value : "";
      setStatus("正在計算策略訊號並準備回答...");
      const result = await handleAsk(q, window.OKX_ASK_TEST || {});
      renderAnswer(result);
      setStatus(result.ok ? "回答完成" : result.error);
    });
    document.querySelectorAll("[data-ask-example]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const input = document.getElementById("ask-input");
        if (input) input.value = btn.getAttribute("data-ask-example") || "";
      });
    });
  }

  function mount() {
    if (typeof document === "undefined") return;
    bindAskUi();
    const keyBanner = document.getElementById("ask-key-banner");
    if (keyBanner) {
      keyBanner.hidden = keysConfigured();
    }
    const tabBtn = document.querySelector('.tab-btn[data-tab="ask"]');
    if (tabBtn) {
      tabBtn.addEventListener("click", () => {
        previewSignals();
      });
    }
  }

  return {
    DISCLAIMER,
    MODEL_CHAIN,
    CORS_SKIP_MS,
    SYSTEM_PROMPT,
    MAX_QUESTION_CHARS,
    decodeObfuscatedKey,
    readConfig,
    keysConfigured,
    memoryStorage,
    checkRateLimit,
    recordQuestion,
    sma,
    closedKlines,
    computeIndicators,
    computeAiShortTermSignal,
    nextDailyRebalanceTaipei,
    buildEngineSignals,
    collectNumbers,
    extractPriceNumbers,
    checkAnswerNumbers,
    highlightMissingPrices,
    isUnrelatedQuestion,
    buildFactPack,
    fallbackListing,
    loadSiteData,
    loadMarketData,
    buildLiveFactPack,
    callOneModel,
    callModelsWithFallback,
    handleAsk,
    renderSignalsHtml,
    mount,
    previewSignals,
  };
});
