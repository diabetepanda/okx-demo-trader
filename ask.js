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
  const MODEL_TIMEOUT_MS = 90000;
  const CORS_SKIP_MS = 1000;
  const RATE_KEY = "okx_ask_rate_v1";
  const BINANCE_SYMBOLS = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT"];
  const MODEL_CHAIN = [
    {
      id: "agnes",
      name: "Agnes",
      url: "https://apihub.agnes-ai.com/v1/chat/completions",
      model: "agnes-3.0-flash",
      keyField: "AGNES_API_KEY",
      timeoutMs: MODEL_TIMEOUT_MS,
      stream: true,
    },
    {
      id: "kilo",
      name: "Kilo",
      url: "https://api.kilo.ai/api/gateway/chat/completions",
      model: "kilo-auto/free",
      keyField: "KILO_API_KEY",
      timeoutMs: MODEL_TIMEOUT_MS,
      stream: true,
    },
    {
      id: "dahl",
      name: "Dahl",
      url: "https://inference.dahl.global/v1/chat/completions",
      model: "deepseek-ai/DeepSeek-V4-Flash-0731",
      keyField: "DAHL_API_KEY",
      timeoutMs: 30000,
      firstResponseMs: 15000,
      stream: true,
    },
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
    "你是 OKX 模擬盤雙引擎網站的專屬交易問答助手。全程使用繁體中文（台灣用語），時間一律以台北時間（Asia/Taipei）表述。",
    "先講結論、用大白話，禁用內部代號當策略主名，要直接講清楚做法、商品與週期。",
    "回答的第一句必須是一句明確結論。若問能不能開單，第一句只能是「結論：可以開…」、「結論：不建議開…」或「結論：觀望…」其中一種，並接一句最主要的原因；其他問題第一句也要直接回答問題本身。",
    "只能使用繁體中文（台灣用語），不可出現簡體字。回答送出前程式會再把簡體轉成繁體，但你仍必須直接寫繁體。",
    "禁止自己做加減乘除、加總、相減、平均或換算百分比。需要的合計、各引擎損益、持倉筆數與重疊商品，一律直接引用「回答用資料」裡已經算好的數字與說明。",
    "「回答用資料」是本輪已經整理好的中文結論。帳戶損益、持倉筆數、停損方向、均線週期，優先逐字引用「回答用資料」，不要改寫其中的週期名稱或停損方向。",
    "每次提到均線，都要在該均線前標明週期，例如「1 小時線 20 根均線」「日線 50 根均線」。非日線不可寫成日線。",
    "研究用詞一律寫成中文：樣本內、樣本外、獲利因子、最大回撤、拿掉最賺 5 筆後；不要使用 ex5、IS、OOS、PF 等縮寫。",
    "使用者問哪個策略回測最好、回測排名或最強策略時，回答第一句必須逐字引用「回答用資料」中「回測排名（直接引用第一名）」的「開頭句」，再補充限制。",
    "停損方向必須沿用「回答用資料」的句子：空單停損價在進場價上方，價格漲到該價位才停損；多單停損價在進場價下方，價格跌到該價位才停損。",
    "策略名稱只用中文描述做法、商品與週期。不可輸出內部代號，包括 V2X、S2、S3、bt66、bt67、BT0xx、Phase 編號。也不要說「事實包」，改說「目前資料」。",
    "用一般人看得懂的說法，不要輸出 JSON、程式碼區塊或欄位名稱原文；數字照事實包原值引用，不要自己四捨五入或換算。",
    "回答精簡：通常 3 到 8 行，先結論，再列理由、風險與失效條件。\n引用數字時必須逐字照抄事實包裡的原始數字，不可四捨五入、不可刪減小數位；例如事實包是 86.09466000 就寫 86.09466000，不要寫成 86.09。\n不要在回答裡標註資料路徑或欄位名稱，例如不要寫【strategy_signals[0]】、has_signal、trigger_values 這類英文欄位。",
    "你支援多輪連續對話：若使用者追問（例如「那止損放哪？」「換 ETH 呢？」），請結合前幾輪對話脈絡，但所有價格、OKX 模擬盤持倉、損益與指標數字一律以本輪最新「事實包」JSON 為準。",
    "你只能根據使用者訊息裡的「事實包」JSON 回答，不得使用事實包以外的新聞、價格、持倉或研究結論。事實包沒有的東西不准說也不准編，沒有就明確寫「沒有」或「網頁無此資料」。",
    "依問題意圖作答：若問能不能開單或某幣種走勢，必須包含：偏多/偏空/觀望、建議的商品與方向（也可建議不開）、理由、主要風險、失效條件；若問目前持倉賺多少或帳戶狀態，直接報出 OKX 模擬盤總淨值、可用餘額、已實現/未實現損益、持倉檔數與主要部位；若問哪個策略回測最好，直接依事實包的 research 結論回答。",
    "需要說明出處時，只用中文描述來源與資料時間，例如「幣安一小時 K 線」「OKX 模擬盤帳戶」「AI 短線帳戶帳本」，不要寫英文欄位名或檔案路徑。",
    "禁止在回答中使用任何英文欄位名稱或英文狀態值，例如 close、high、low、side、volume、has_signal、stop_px、tp_px、true、false、cash；一律改用中文說法，例如收盤價、最高價、最低價、方向、成交量、停損價、停利價、是、否、現金。",
    "策略訊號段由程式計算，你不得改寫那些數字。",
    "若問題與交易無關，例如問明牌、問要不要梭哈、閒聊，請禮貌拒答，並只根據事實包列出目前策略訊號狀態。",
    "整個回答都不要列出內部策略代號（例如 S2、S3、bt66、V2X），改用中文描述做法、商品與週期；不要使用「事實包」這個詞，改說「目前資料」。",
    "描述停損方向時注意：空單的硬停損在進場價上方，是價格上漲造成虧損的停損；多單停損在進場價下方。資料中的 -35% 若代表虧損幅度，應稱為「虧損 35% 的停損」，不要說空單停損價比進場價低。百分比單位必須保留，例如跌幅要寫成帶有 % 的原始數字。",
    "回答持倉數量時，先看 positions 的「持倉統計說明」。禁止自行合計、加總或推算損益；合計損益只能引用資料中已有的合計值。",
    "不要下單，不要要求使用者提供金鑰。",
  ].join("\n");

  const SYMBOL_ALIASES = {
    "比特幣": "BTCUSDT", "比特": "BTCUSDT", "大餅": "BTCUSDT",
    "以太幣": "ETHUSDT", "以太坊": "ETHUSDT", "以太": "ETHUSDT", "二餅": "ETHUSDT",
    "索拉納": "SOLUSDT", "狗狗幣": "DOGEUSDT", "狗狗": "DOGEUSDT",
    "瑞波幣": "XRPUSDT", "瑞波": "XRPUSDT", "幣安幣": "BNBUSDT",
    "萊特幣": "LTCUSDT", "艾達幣": "ADAUSDT", "雪崩": "AVAXUSDT",
    "波卡": "DOTUSDT", "連結幣": "LINKUSDT",
  };
  const KNOWN_BASE_TICKERS = new Set([
    "BTC", "ETH", "SOL", "BNB", "XRP", "DOGE", "ADA", "AVAX", "LINK", "SUI",
    "PEPE", "ARB", "OP", "TON", "LTC", "ATOM", "UNI", "AAVE", "NEAR", "APT",
    "WIF", "TRUMP", "HYPE", "DOT", "TRX", "XLM", "BCH", "ETC", "FIL", "INJ",
    "SEI", "TIA", "JUP", "ENA", "ONDO", "TAO", "RENDER", "FET", "PENGU", "SHIB",
    "MU", "HOME", "LINEA", "LQTY", "GRASS", "GRAM", "OKB",
  ]);
  const MAX_HISTORY_TURNS = 6;
  let conversationTurns = [];
  let askConversationEpoch = 0;
  let lastMentionedSymbols = [];

  function detectIntentAndSymbols(question, prevSymbols) {
    const q = String(question || "").trim();
    const intents = [];
    if (/持倉|賺多少|虧多少|損益|淨值|帳戶|帳本|對帳|部位|餘額|賺了|賠了/.test(q)) intents.push("positions");
    if (/能不能開|能開|開單|開多|開空|做多|做空|進場|買進|賣出|止損|停損|停利|訊號|下單|多單|空單/.test(q)) intents.push("trade_entry");
    if (/回測|策略|哪個最好|勝率|夏普|報酬|績效|結論|研究|淘汰|過關/.test(q)) intents.push("backtest");
    if (/行情|價格|趨勢|K線|k線|資金費率|費率|怎麼看|走勢|現價/.test(q)) intents.push("market");
    if (!intents.length) intents.push("general");

    const found = new Set();
    Object.keys(SYMBOL_ALIASES).forEach((alias) => {
      if (q.includes(alias)) found.add(SYMBOL_ALIASES[alias]);
    });
    const pairMatches = q.toUpperCase().match(/\b([A-Z]{2,10})(?:[-/]?USDT)(?:-SWAP)?\b/g) || [];
    pairMatches.forEach((raw) => {
      const base = raw.replace(/-SWAP$/, "").replace(/[-/]?USDT$/, "");
      if (base.length >= 2) found.add(base + "USDT");
    });
    const wordMatches = q.toUpperCase().match(/\b([A-Z]{2,8})\b/g) || [];
    wordMatches.forEach((w) => {
      if (KNOWN_BASE_TICKERS.has(w)) found.add(w + "USDT");
    });

    const isFollowUp =
      (found.size === 0 &&
        Array.isArray(prevSymbols) &&
        prevSymbols.length > 0 &&
        /^(那|它|這|如果|換|止損|停損|停利|目標|理由|風險|失效|進場|多單|空單|還會|可以|呢)/.test(q)) ||
      (found.size === 0 && Array.isArray(prevSymbols) && prevSymbols.length > 0 && /止損|停損|停利|失效|目標價|這檔|這張/.test(q));

    if (isFollowUp) {
      prevSymbols.forEach((s) => found.add(s));
    }

    return {
      intents,
      symbols: Array.from(found),
      inheritedFromPrev: Boolean(isFollowUp),
    };
  }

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
      DAHL_API_KEY: decodeObfuscatedKey(src.DAHL_API_KEY),
      AGNES_API_KEY: decodeObfuscatedKey(src.AGNES_API_KEY),
      KILO_API_KEY: decodeObfuscatedKey(src.KILO_API_KEY),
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


  // ===== 共用：數字核對、欄位翻譯、串流回答 =====
  const ASK_FIRST_RESPONSE_MS = 25000;

  function askRoundedMatch(candidate, displayed, decimals) {
    if (!Number.isFinite(candidate) || !Number.isFinite(displayed)) return false;
    if (candidate === displayed) return true;
    const diff = Math.abs(candidate - displayed);
    const fp = Math.max(Math.abs(candidate), Math.abs(displayed), 1) * 1e-12;
    if (diff <= fp) return true;
    const half = 0.5 * Math.pow(10, -decimals);
    return diff <= half + fp;
  }

  function askDateTimeRanges(text) {
    const s = String(text || "");
    const re = /\d{4}[-/.年]\d{1,2}[-/.月]\d{1,2}日?(?:[T\s]+\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?|\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?|\d{1,2}月\d{1,2}日|\d{4}年(?:\d{1,2}月)?|\d{1,2}月(?!線)|\d{1,2}\s*[時點](?=鐘|$|[，。；\s])/g;
    const out = [];
    let m;
    while ((m = re.exec(s)) !== null) out.push([m.index, m.index + m[0].length]);
    return out;
  }

  function askInRanges(ranges, index) {
    return ranges.some((r) => index >= r[0] && index < r[1]);
  }

  function askStripDateTime(text) {
    const s = String(text == null ? "" : text);
    const ranges = askDateTimeRanges(s);
    let out = "", last = 0;
    ranges.forEach((r) => {
      if (r[0] < last) return;
      out += s.slice(last, r[0]) + " ";
      last = r[1];
    });
    return out + s.slice(last);
  }

  function askAnswerRole(src, start, end, h) {
    src = String(src || "");
    if (h && h.percent) return "";
    const lineStart = src.lastIndexOf("\n", Math.max(0, start - 1)) + 1;
    let lineEnd = src.indexOf("\n", end);
    if (lineEnd < 0) lineEnd = src.length;
    const line = src.slice(lineStart, lineEnd);
    let a = start;
    while (a > lineStart && !/[，。；;！？!?\n]/.test(src[a - 1])) {
      if (src[a - 1] === "," && !(/\d/.test(src[a - 2] || "") && /\d/.test(src[a] || ""))) break;
      a--;
    }
    let b = end;
    while (b < lineEnd && !/[，。；;！？!?\n]/.test(src[b])) {
      if (src[b] === "," && !(/\d/.test(src[b - 1] || "") && /\d/.test(src[b] || ""))) break;
      b++;
    }
    const before = src.slice(a, start).replace(/[*_]/g, "");
    const after = src.slice(end, b).replace(/[*_]/g, "");
    const clause = before + " " + after;

    // 只看緊接在這個數字前、上一個數值之後的標籤
    let local = before;
    const prevNums = [...before.matchAll(/\d+(?:,\d{3})*(?:\.\d+)?/g)];
    // 保留指標週期，例如「20 根均線」「50 日均線」
    for (let i = prevNums.length - 1; i >= 0; i--) {
      const p = prevNums[i];
      const rest = before.slice(p.index + p[0].length);
      if (/^\s*(?:根|日|期|天|週|周)?\s*(?:均線|平均線|SMA|EMA|MA)/i.test(rest)) continue;
      if (/^\s*(?:分鐘|小時|日線|天|根|期)/.test(rest)) continue;
      local = rest;
      break;
    }

    const suffix = after.match(/^\s*(?:美元|USDC|USDT|USD|元|[幣美]元)?/i)[0] || "";
    const tail = after.slice(suffix.length);

    const researchTrade = /交易筆數|交易數|成交筆數|回測.*筆|全期|樣本內|樣本外|通過數/.test(clause) ||
      /(?:交易|成交).*筆數/.test(line);
    const priceMA = /均線|平均線|移動平均|SMA|EMA/i;

    if (/^\s*(?:筆|檔)/.test(after) || /^\s*(?:個|處)\s*(?:持倉|部位|合約持倉)/.test(after)) {
      if (/^\s*檔/.test(after)) {
        // 策略名稱，例如「5 檔全天候雙引擎」「8 檔全天候 V2」
        if (/^\s*檔(?:全天候|美股|跨|ETF|指數|加密|資產)/.test(after)) return "name";
        if (!/持倉|部位|合約|重疊|多單|空單|幣池[^。]*持/.test(line + before) ) {
          if (/幣池|檔幣池/.test(clause)) return "";
          return "";
        }
      }
      if (researchTrade && !/持倉|未平倉/.test(clause)) return "research_count";
      if (/新增|新開|今日新開/.test(local)) return "";
      // 若前文段落在談回測，且這一行沒有持倉語意
      if (!/持倉|未平倉|多單|空單|現貨|套利/.test(line)) {
        const preceding = src.slice(Math.max(0, lineStart - 500), lineStart);
        const prevLines = preceding.trim().split("\n");
        let heading = "";
        for (let i = prevLines.length - 1; i >= 0; i--) {
          if (/持倉|回測|交易筆數/.test(prevLines[i])) { heading = prevLines[i]; break; }
        }
        if (/回測|交易筆數/.test(heading) && !/持倉/.test(heading)) return "research_count";
      }
      if (/交易\s*$|成交\s*$|平倉交易\s*$/.test(local) || /已平倉/.test(clause) && !/目前|現有/.test(clause)) {
        if (!/持倉/.test(clause)) return "research_count";
      }
      return "count";
    }
    if (/^\s*(?:多|空)(?=\s*(?:\d|[，。；、,）)\n]|$))/.test(after) && /引擎|持倉|多|空/.test(line)) return "count";

    const labels = [
      ["research", /獲利因子|最大回撤|年化(?:報酬)?|報酬率|成交量|平均量|平均成交量|權重|槓桿|資金費率|波動率/g],
      ["price", /收盤價|收盤價格|收盤|開盤價|開盤|現價|目前價|當前價|最新價|進場均價|進場價|進場均價|入場價|出場價|平倉價|標記價|停損價|止損價|停利價|止盈價|目標價|價格|均線|平均線|最高價|最低價|高點|低點|支撐|壓力|強平價|进场价|价格|收盘|(?:SMA|EMA|MA)\s*\d*/gi],
      ["account", /淨值|净值|損益|损益|盈虧|已實現|未實現|已实现|未实现|淨賺|淨虧|虧損|虧|賠錢|賺錢|獲利|賺|賠|初始資金|初始本金|可用餘額|現金餘額|餘額|股利|股息|現金|手續費|资金/g],
      ["count", /持倉筆數|持倉總筆數|持倉總數|持倉數|合約持倉|持倉小計|持倉筆數小計|持倉共|持倉為/g],
      ["price2", /進場|出場|停損|止損|停利|止盈|高於|低於|站上|跌破/g],
    ];
    const pick = (text) => {
      let best = null;
      labels.forEach((pair) => {
        const re = new RegExp(pair[1].source, pair[1].flags.indexOf("g") >= 0 ? pair[1].flags : pair[1].flags + "g");
        let m;
        while ((m = re.exec(text)) !== null) {
          const pos = m.index + m[0].length;
          if (!best || pos > best.pos || (pos === best.pos && m[0].length > best.len)) {
            best = { role: pair[0], pos: pos, len: m[0].length, text: m[0] };
          }
          if (m[0].length === 0) re.lastIndex++;
        }
      });
      return best;
    };

    const subBefore = before.split(/[、（(]/).pop();
    if (/^\s*(?:多單|空單|現貨|套利)\s*(?:共|為|[:：])?\s*$/.test(subBefore) &&
        /^\s*(?:$|[、）)，,；;。])/.test(after) && /持倉/.test(line)) return "count";
    let chosen = pick(local);
    if (!chosen && prevNums.length) {
      const p = prevNums[prevNums.length - 1];
      const between = before.slice(p.index + p[0].length);
      // 「低於 20 根、50 根均線」或「均線 100（...」沿用前一標籤
      if (/^\s*(?:美元|USDC|USDT|USD|元)?\s*[／/、與和及~～—-]\s*[\s+-]*$/i.test(between) || /^\s*$/.test(between)) {
        chosen = pick(before.slice(0, p.index));
      }
    }
    if (!chosen) {
      const following = after.match(/^\s*(?:美元|USDT|USD|元)?\s*(?:的)?\s*(淨值|淨損益|未實現損益|已實現損益|損益|停損價|進場價)/);
      if (following) chosen = { role: /停損|進場/.test(following[1]) ? "price" : "account", text: following[1] };
    }
    if (!chosen) {
      const prefix = src.slice(lineStart, start);
      const intro = prefix.match(/(淨值|損益|收盤價)(?:如下|分別為|分別是)\s*[:：]/);
      if (intro && !/^\s*(?:個|種|次|年|月|天|倍|根|期|分鐘|小時)/.test(tail)) {
        return /收盤價/.test(intro[1]) ? "price" : "account";
      }
      if (priceMA.test(local)) return "price";
      return "";
    }
    if (chosen.role === "research") return "";
    if (chosen.role === "price2") {
      if (/進場|出場|停損|止損|停利|止盈/.test(chosen.text)) return "price";
      return priceMA.test(clause) || /收盤|價格/.test(clause) ? "price" : "";
    }
    if (chosen.role === "count") {
      if (suffix || /^\s*(?:美元|USDT|USD)/i.test(after)) return "account";
      return "count";
    }
    // 回測中的已實現等比率以外，研究段落的金額仍可能是帳戶；保留角色
    if ((chosen.role === "account" || chosen.role === "price") && /^\s*(?:個|種|次|年|月|天|倍)/.test(tail)) return "";
    return chosen.role;
  }


  function askFactRole(path) {
    const keys = path.map(String);
    if (keys.indexOf("query_context") >= 0) return "ignore";
    const research = keys.some((k) => /^(?:strategy_)?research$/.test(k));
    for (let i = keys.length - 1; i >= 0; i--) {
      const k = keys[i];
      if (/^\d+$/.test(k)) continue;
      let role = "";
      if (/(?:^|_)(?:time|ts|date|timestamp|updated_at|created_at|opened_at|closed_at)(?:_|$)|(?:^|_)(?:tpe|taipei|utc)$|時間|時刻|日期/i.test(k)) return "ignore";
      if (/持有帳戶數|^帳戶數$|跨帳戶重疊的商品|兩個引擎重疊的商品/.test(k)) role = "other";
      else if (/pct|percent|比率|報酬率|收益率|勝率|權重|槓桿|leverage|funding_rate|年化|回撤|獲利因子|profit_factor|(?:^|_)ret(?:_|$)|return/i.test(k)) role = "other";
      else if (/volume|notional|open_interest|qty|quantity/i.test(k)) role = "other";
      else if (/^(?:n_positions|positions?_count|open_positions_count|engine\d(?:_spot|_carry)?_count|carry_long_count|carry_count|spot_count|long_count|short_count|n_long|n_short|n_spot|n_carry)$/.test(k) ||
               /(?:持倉筆數|持倉總筆數|持倉總數|持倉小計|持倉數|多單筆數|空單筆數|現貨筆數|套利筆數|紀錄筆數)$/.test(k)) role = "count";
      else if (/entry_cost/i.test(k)) role = "other";
      else if (/initial_capital|initial_equity|equity|pnl|upl|cash|balance|avail_bal|realized|unrealized|dividend|market_value_usd|淨值|損益|盈虧|已實現|未實現|初始資金|餘額|現金|股利/i.test(k)) role = "account";
      else if (/^n_above_|^above_|^range\d+$/.test(k)) role = "other";
      else if (/(?:^|_)(?:px|price|close|open|high|low)(?:_|$)|^(?:okx_)?last$|^(?:sma|ema|ma)_?\d+$|^(?:entry|exit|stop|stop_loss|take_profit|planned_stop_loss|planned_take_profit)$|收盤|價格|進場價|出場價|停損|止損|停利|止盈|均線|現價|開盤|最高價|最低價/i.test(k)) role = "price";
      if (role) return research ? "research" : role;
    }
    return research ? "research" : "other";
  }

  function askCollectRoleCatalog(pack) {
    const out = { count: [], account: [], price: [], research_count: [] };
    const push = (role, value) => {
      if (!out[role]) return;
      if (typeof value !== "number" || !Number.isFinite(value)) return;
      out[role].push(value);
    };
    const walk = (node, path) => {
      if (node == null) return;
      if (Array.isArray(node)) {
        const key = String(path[path.length - 1] || "");
        const joined = path.join(".");
        if (!/research|query_context|recent|closed|trades/.test(joined) &&
            /^(?:positions|open_positions|position_view)$/.test(key)) {
          push("count", node.length);
        }
        if (key === "跨帳戶重疊的商品" || key === "兩個引擎重疊的商品") push("count", node.length);
          node.forEach((n, i) => walk(n, path.concat([String(i)])));
        return;
      }
      if (typeof node === "object") {
        Object.keys(node).forEach((k) => {
          if (k === "query_context") return;
          walk(node[k], path.concat([k]));
        });
        return;
      }
      const role = askFactRole(path);
      if (typeof node === "number") {
        push(role, node);
        return;
      }
      if (typeof node !== "string") return;
      const joined = path.map(String).join(".");
      if (/^query_context/.test(joined)) return;
      const numeric = /^-?\d+(?:\.\d+)?$/.test(node.trim());
      if (numeric) {
        push(role, Number(node));
        return;
      }
      if (role === "ignore") return;
      const isResearch = /research/.test(joined);
      if (!isResearch && /交易筆數|交易共|已平倉/.test(node)) {
        const tr = /(?:交易筆數|交易共|已平倉)\s*[:：]?\s*(\d{1,3}(?:,\d{3})+|\d+)\s*筆/g;
        let m;
        while ((m = tr.exec(askStripDateTime(node))) !== null) {
          push("research_count", Number(m[1].replace(/,/g, "")));
        }
      }
      if (isResearch) {
        const clean = askStripDateTime(node);
        const tr = /(\d{1,3}(?:,\d{3})+|\d+)\s*筆/g;
        let m;
        while ((m = tr.exec(clean)) !== null) {
          push("research_count", Number(m[1].replace(/,/g, "")));
        }
        const pairs = /筆數\s*([\d,]+)\s*[／/]\s*([\d,]+)/g;
        while ((m = pairs.exec(clean)) !== null) {
          push("research_count", Number(m[1].replace(/,/g, "")));
          push("research_count", Number(m[2].replace(/,/g, "")));
        }
        return;
      }
      if (!/筆|檔|淨值|損益|盈虧|虧|賺|賠|獲利|初始資金|餘額|現金|股利|已實現|未實現|收盤|價|均線|平均線|停損|止損|停利|進場|出場|多|空/.test(node)) return;
      const nums = askExtractNumbers(node, true);
      nums.forEach((x) => {
        let r = x.role;
        if (isResearch) return;
        // MA-period values and parameters are labels, not prices.
        if (r === "count" || r === "account" || r === "price" || r === "research_count") push(r, x.value * (x.multiplier || 1));
      });
    };
    walk(pack, []);
    return out;
  }

  function askRoleNumberMatches(h, catalog) {
    const list = catalog[h.role] || [];
    if (h.role === "count" || h.role === "research_count") return list.some((c) => c === h.value);
    return list.some((c) => askNumberMatches(c, h));
  }

  function askCollectNumericCatalog(factPack) {
    const out = [];
    const add = (v) => { if (Number.isFinite(v)) out.push(v); };
    const seen = new Set();
    const walk = (v) => {
      if (v == null) return;
      if (typeof v === "number") { add(v); return; }
      if (typeof v === "string") {
        v = askStripDateTime(v);
        const re = /(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)([ \t]*(?:萬|万|億|亿))?/g;
        let m;
        while ((m = re.exec(v)) !== null) {
          let n = Number(m[1].replace(/,/g, ""));
          const before = m.index > 0 ? v[m.index - 1] : "";
          const prev = m.index > 1 ? v[m.index - 2] : "";
          if ((before === "-" || before === "−") && !/[0-9A-Za-z]/.test(prev)) n = -n;
          else if (m[1].indexOf(",") >= 0) {
            m[1].split(",").forEach((part) => add(Number(part)));
          }
          if (m[2]) n *= /億|亿/.test(m[2]) ? 1e8 : 1e4;
          add(n);
        }
        return;
      }
      if (typeof v === "object") {
        if (seen.has(v)) return;
        seen.add(v);
        if (Array.isArray(v)) v.forEach(walk);
        else Object.keys(v).forEach((k) => {
          if (k === "query_context" || /(?:^|_)(?:time|ts|date|timestamp|updated_at)(?:_|$)|時間|日期/.test(k)) return;
          walk(v[k]);
        });
      }
    };
    walk(factPack);
    return Array.from(new Set(out));
  }

  function askExtractNumbers(text, includeAll) {
    const dateRanges = askDateTimeRanges(text);
    const src = String(text || "");
    const re = /\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?|\.\d+/g;
    const found = [];
    let m;
    while ((m = re.exec(src)) !== null) {
      let start = m.index;
      let end = m.index + m[0].length;
      const before = start > 0 ? src[start - 1] : "";
      const prev = start > 1 ? src[start - 2] : "";
      const negative = (before === "-" || before === "−" || before === "－") && !/[0-9A-Za-z_]/.test(prev);
      if (negative) start -= 1;
      const after = src[end] || "";
      const beforeStart = start > 0 ? src[start - 1] : "";
      if (/[A-Za-z_]/.test(beforeStart)) continue;
      if (/[A-Za-z_]/.test(after)) {
        // 15m、4h、3x 等週期與槓桿用語；價格後直接接 USDT/USD 仍要核對
        if (!/^(?:USDT|USD|usdt|usd)(?![A-Za-z])/.test(src.slice(end))) continue;
      }

      const tail = src.slice(end);
      const unitMatch = tail.match(/^[ \t]*(萬|万|億|亿|%|％|个百分点|百分點)/);
      let unit = "";
      if (unitMatch) {
        unit = unitMatch[1];
        end += unitMatch[0].length;
      }
      const percent = unit === "%" || unit === "％" || unit === "百分點" || unit === "个百分点";
      const multiplier = /萬|万/.test(unit) ? 1e4 : /億|亿/.test(unit) ? 1e8 : 1;
      const numeric = m[0].replace(/,/g, "");
      const dot = numeric.indexOf(".");
      const decimals = dot >= 0 ? numeric.length - dot - 1 : 0;

      // 日期與時間
      const contextBefore = src.slice(Math.max(0, m.index - 11), m.index);
      const isDate =
        /^\d{4}[-/]\d{1,2}[-/]\d{1,2}/.test(src.slice(m.index)) ||
        (/\d{4}[-/]$/.test(contextBefore) && /^[-/]\d{1,2}/.test(tail)) ||
        /\d{4}[-/]\d{1,2}[-/]$/.test(contextBefore) ||
        (/^(?:年|月|日)(?!\s*均)/.test(tail) && !percent && /^\d+$/.test(numeric) && !/日均線/.test(tail));
      const isTime =
        /^\d+$/.test(numeric) &&
        ((/^:\d{2}/.test(tail)) || /\d{1,2}:$/.test(contextBefore));
      if (isDate || isTime) continue;

      if (askInRanges(dateRanges, m.index)) continue;
      const n = Number(numeric) * (negative ? -1 : 1);
      if (!Number.isFinite(n)) continue;
      if (askInRanges(dateRanges, m.index)) continue;
      // 週期與均線參數不是價格或持倉筆數
      if (!unit && dot < 0 && /^[ \t]*(?:根|期|分鐘|日均線|天|小時|日線|週線)/.test(tail)) continue;
      const role = askAnswerRole(src, start, end, { percent: percent });
      if (role === "name") continue;
      const typed = role === "count" || role === "account" || role === "price" || role === "research_count";
      if (!unit && dot < 0 && !typed && !includeAll) {
        if (Math.abs(n) < 100) continue;
        if (n >= 1990 && n <= 2035 && !m[0].includes(",")) continue;
      }
      if (includeAll && !typed) continue;

      found.push({
        raw: src.slice(start, m.index + m[0].length),
        display: src.slice(start, end),
        value: n,
        decimals: decimals,
        multiplier: multiplier,
        percent: percent,
        negative: negative,
        index: start,
        end: end,
        role: role,
      });
    }
    return found;
  }

  function askNumberMatches(fact, h) {
    const cands = [fact];
    if (!h.negative && fact < 0) cands.push(-fact);
    for (let i = 0; i < cands.length; i++) {
      const f = cands[i];
      if (h.percent) {
        if (askRoundedMatch(f, h.value, h.decimals)) return true;
        if (askRoundedMatch(f * 100, h.value, h.decimals)) return true;
      } else if (askRoundedMatch(f / h.multiplier, h.value, h.decimals)) {
        return true;
      }
    }
    return false;
  }

  const askFactCache = typeof WeakMap === "function" ? new WeakMap() : null;
  function askPackWithAnswerFacts(pack) {
    if (!pack || typeof pack !== "object" || Array.isArray(pack)) return pack;
    if (!Array.isArray(pack.accounts) && !pack.positions) return pack;
    const cached = askFactCache && askFactCache.get(pack);
    let serialized;
    try { serialized = JSON.stringify(pack); } catch (_) { return pack; }
    if (cached && cached.serialized === serialized) return cached.value;
    try {
      const value = slimFactPackForModel(pack);
      if (askFactCache) askFactCache.set(pack, { serialized: serialized, value: value });
      return value;
    } catch (_) {
      return pack;
    }
  }

  function askAnalyzeNumbers(text, factPack) {
    const extracted = askExtractNumbers(text);
    if (!extracted.length) return [];
    factPack = askPackWithAnswerFacts(factPack);
    const catalog = askCollectNumericCatalog(factPack);
    const roles = extracted.some((h) => h.role) ? askCollectRoleCatalog(factPack) : null;
    return extracted.map((h) => ({
      ...h,
      found: (() => {
        if (!(h.role && roles && roles[h.role])) return catalog.some((f) => askNumberMatches(f, h));
        if (askRoleNumberMatches(h, roles)) return true;
        // 未明說是持倉的「N 筆」，可對應資料中明確記載的交易筆數
        if (h.role === "count") {
          const s = String(text || "");
          const ls = h.index > 0 ? s.lastIndexOf("\n", h.index - 1) + 1 : 0;
          let le = s.indexOf("\n", h.end);
          if (le < 0) le = s.length;
          let left = h.index, right = h.end;
          while (left > ls && !/[，。；;]/.test(s[left - 1])) left--;
          while (right < le && !/[，。；;]/.test(s[right])) right++;
          const line = s.slice(left, right);
          const before = s.slice(0, ls).trim().split("\n");
          let context = "";
          for (let i = before.length - 1; i >= 0; i--) {
            if (/持倉|回測|交易筆數|歷史交易/.test(before[i])) { context = before[i]; break; }
          }
          if (!/持倉|未平倉|多單|空單|部位/.test(line) && !/持倉|未平倉|多單|空單|部位/.test(context)) {
            return roles.research_count.indexOf(h.value) >= 0;
          }
        }
        return false;
      })(),
    }));
  }

  function askHighlightNumbers(text, checks, escapeFn) {
    const src = String(text || "");
    let out = "";
    let last = 0;
    (checks || []).forEach((c) => {
      if (c.found || typeof c.index !== "number" || typeof c.end !== "number" || c.index < last) return;
      out += escapeFn(src.slice(last, c.index));
      out += '<span class="ask-missing-num" title="這個數字不在資料中">' + escapeFn(src.slice(c.index, c.end)) + "（未在資料中找到）</span>";
      last = c.end;
    });
    return out + escapeFn(src.slice(last));
  }

  const ASK_FIELD_LABELS = {
    has_signal: "是否有進場訊號", stop_px: "停損價", stop_loss: "停損", tp_px: "停利價",
    take_profit: "停利", sl_px: "停損價", side: "方向", pos_side: "持倉方向", direction: "方向",
    close: "收盤價", open: "開盤價", high: "最高價", low: "最低價", volume: "成交量",
    last_close: "最新收盤價", last_price: "最新價", last_px: "最新價", current_price: "現價",
    entry_px: "進場價", entry_price: "進場價", exit_px: "出場價", exit_price: "出場價",
    mark_px: "標記價", avg_px: "平均價", qty: "數量", size_qty: "數量",
    prev20_high: "前 20 根最高價", prev20_low: "前 20 根最低價", prev20_avg_volume: "前 20 根平均成交量",
    sma20: "20 期均線", sma50: "50 期均線", ma5: "5 期均線", ma20: "20 期均線",
    ma50: "50 期均線", ma60: "60 期均線", ma200: "200 期均線", rsi2: "2 期相對強弱指標",
    close_vs_sma20: "收盤價相對 20 期均線", close_vs_sma50: "收盤價相對 50 期均線",
    range14: "14 根 K 線波幅", range14_high: "14 根 K 線最高價", range14_low: "14 根 K 線最低價",
    funding_rate: "資金費率", next_funding_time: "下次資金費時間",
    funding_time_taipei: "資金費時間", next_funding_time_taipei: "下次資金費時間",
    open_interest_usd: "未平倉金額", open_interest_ccy: "未平倉數量", open_interest_contracts: "未平倉合約數",
    open_interest: "未平倉量", momentum_score: "動能分數", eligible: "是否符合條件",
    vol_28d: "28 日波動率", above_ma50: "是否站上 50 期均線", status: "狀態",
    equity_usd: "淨值", total_equity_usd: "總淨值", total_equity_usdt: "總淨值",
    cash_usd: "現金", cash_bal_usdt: "現金餘額", avail_bal_usdt: "可用餘額",
    net_pnl_usd: "淨損益", realized_pnl_usd: "已實現損益", unrealized_pnl_usd: "未實現損益",
    realized_pnl_usdt: "已實現損益", unrealized_pnl_usdt: "未實現損益", total_pnl_usdt: "總損益",
    unrealized_pnl: "未實現損益", upl: "未實現損益", return_pct: "報酬率",
    price_change_percent_24h: "24 小時漲跌幅", change_pct_24h: "24 小時漲跌幅",
    open_positions_count: "持倉筆數", open_positions: "目前持倉", positions: "持倉",
    strategy_signals: "策略訊號", ai_shortterm_signals: "AI 短線訊號", trigger_values: "觸發條件數值",
    candidates: "候選標的", target_weights: "目標權重", current_weights: "目前權重",
    weight_pct: "權重", weights: "權重", engine2_spot_checks: "引擎二現貨檢查",
    coin_checks: "幣種檢查", candidates_top: "主要候選標的", new_opens: "新開倉",
    symbol: "商品", data_time: "資料時間", generated_at_taipei: "資料產生時間",
    factPack: "資料", fact_pack: "資料", conclusion: "結論",
    price: "價格", pnl: "損益", equity: "淨值", leverage: "槓桿",
    liquidation_px: "強平價", liq_px: "強平價", liqPx: "強平價",
    n_long: "多單數量", n_short: "空單數量", long_count: "多單數量", short_count: "空單數量",
    last_rebal_tpe: "上次調倉時間", next_rebalance_tpe: "下次調倉時間",
    okx_derivatives: "OKX 合約數據", account_summary: "帳戶摘要", positions_overview: "持倉總覽",
    ai_shortterm_account: "AI 短線帳戶", research: "研究結論",
    entry: "進場價", exit: "出場價", stop: "停損價",
  };

  const ASK_TOKEN_LABELS = {
    has: "是否有", is: "是否", signal: "訊號", signals: "訊號", stop: "停損", loss: "停損",
    take: "停利", profit: "停利", px: "價", price: "價格", close: "收盤價", open: "開盤",
    high: "最高價", low: "最低價", entry: "進場", exit: "出場", volume: "成交量", vol: "波動率",
    avg: "平均", average: "平均", prev: "前", last: "最新", current: "目前",
    equity: "淨值", cash: "現金", pnl: "損益", realized: "已實現", unrealized: "未實現",
    total: "總", net: "淨", usd: "", usdt: "", pct: "百分比", percent: "百分比",
    funding: "資金費", rate: "費率", time: "時間", taipei: "（台北時間）", tpe: "（台北時間）",
    date: "日期", count: "數量", positions: "持倉", position: "持倉", strategy: "策略",
    strategies: "策略", long: "多單", short: "空單", side: "方向", weight: "權重",
    trade: "交易", trades: "交易", data: "資料", source: "來源", updated: "更新",
    at: "", zh: "", name: "名稱", id: "編號", market: "市場", mark: "標記價",
    return: "報酬", ret: "報酬", interest: "部位", engine1: "引擎一", engine2: "引擎二",
    next: "下次", max: "最大", min: "最小", hold: "持有", rule: "規則",
    spot: "現貨", swap: "永續", notional: "名目金額", fee: "手續費",
    ai: "AI", shortterm: "短線", account: "帳戶", trigger: "觸發條件", values: "數值",
    bal: "餘額", balance: "餘額", avail: "可用", available: "可用", initial: "初始",
    capital: "資金", distance: "距離", planned: "預計", actual: "實際",
  };

  const ASK_VALUE_LABELS = {
    true: "是", false: "否", null: "無資料", undefined: "無資料",
    cash: "現金", long: "做多", short: "做空", LONG: "做多", SHORT: "做空",
    buy: "買進", sell: "賣出", BUY: "買進", SELL: "賣出", consistent: "一致",
  };

  function askLabelForField(field) {
    if (Object.prototype.hasOwnProperty.call(ASK_FIELD_LABELS, field)) return ASK_FIELD_LABELS[field];
    const lower = field.toLowerCase();
    if (field.indexOf("_") >= 0 && Object.prototype.hasOwnProperty.call(ASK_FIELD_LABELS, lower)) return ASK_FIELD_LABELS[lower];
    const parts = field.split("_").filter(Boolean);
    if (field.indexOf("_") < 0) return "相關資料";
    const translated = [];
    for (const p of parts) {
      const k = p.toLowerCase();
      if (Object.prototype.hasOwnProperty.call(ASK_TOKEN_LABELS, k)) translated.push(ASK_TOKEN_LABELS[k]);
      else if (/^\d+$/.test(k)) translated.push(k);
      else return "相關資料";
    }
    return translated.join("") || "相關資料";
  }

  function askToTraditional(text) {
    const src = String(text == null ? "" : text);
    try {
      if (global.AskS2T && typeof global.AskS2T.convert === "function") return global.AskS2T.convert(src);
    } catch (_) {}
    return src;
  }
  const ASK_CODENAME_MAP = [
    [/ag_bt81/gi, "獨立重現驗證"],
    [/ag_bt82/gi, "OKX 換幣池驗證"],
    [/ag_bt83/gi, "Binance 換幣池驗證"],
    [/ag_bt71/gi, "美股 ETF 跌深反彈策略"],
    [/ag_bt74/gi, "短線實測格測試"],
    [/(?<![A-Za-z0-9])bt59(?![A-Za-z0-9])/gi, "定期定額對照測試"],
    [/(?<![A-Za-z0-9])bt66(?![A-Za-z0-9])/gi, "短線參數組合測試"],
    [/(?<![A-Za-z0-9])bt67(?![A-Za-z0-9])/gi, "日線短線測試"],
    [/(?<![A-Za-z0-9])bt74(?![A-Za-z0-9])/gi, "短線實測格測試"],
    [/(?<![A-Za-z0-9])bt81(?![A-Za-z0-9])/gi, "獨立重現驗證"],
    [/(?<![A-Za-z0-9])bt82(?![A-Za-z0-9])/gi, "OKX 換幣池驗證"],
    [/(?<![A-Za-z0-9])bt83(?![A-Za-z0-9])/gi, "Binance 換幣池驗證"],
    [/(?<![A-Za-z0-9])BT0\d{2}(?![A-Za-z0-9])/gi, "內部回測編號"],
    [/(?<![A-Za-z0-9])V2X(?![A-Za-z0-9])/gi, "加密貨幣 12 小時只做多的趨勢突破策略"],
    [/(?<![A-Za-z0-9])S2(?![A-Za-z0-9])/g, "舊版短線策略（四小時突破）"],
    [/(?<![A-Za-z0-9])S3(?![A-Za-z0-9])/g, "舊版短線策略（加密版）"],
    [/(?<![A-Za-z0-9])L1(?![A-Za-z0-9])/g, "組合研究的原版配置"],
    [/(?<![A-Za-z0-9])L2(?![A-Za-z0-9])/g, "精簡趨勢跟隨策略"],
    [/(?<![A-Za-z0-9])L4(?![A-Za-z0-9])/g, "主流週線趨勢策略"],
    [/(?<![A-Za-z0-9_])merge68(?![A-Za-z0-9])/gi, "跨批次合併篩選"],
    [/~?\/?bt_work\/[^\s，。）)」"]*/g, "研究紀錄"],
    [/teammate_bt59/gi, "定期定額對照測試"],
    [/(?<![A-Za-z0-9])Phase\s*\d+/gi, "研究階段"],
    [/(?<![A-Za-z0-9])R([1-5])(?![A-Za-z0-9])/g, "穩健性結論$1"],
  ];

  function askReplaceCodenames(text) {
    let src = String(text == null ? "" : text);
    ASK_CODENAME_MAP.forEach((pair) => {
      src = src.replace(pair[0], pair[1]);
    });
    return src;
  }

  function askResearchAbbreviations(text) {
    let s = String(text == null ? "" : text);
    const B = "(?<![A-Za-z0-9])";
    const E = "(?![A-Za-z0-9])";
    // 先移除中文後重複附註的英文縮寫
    s = s.replace(/(拿掉最賺\s*5\s*筆|去除最賺\s*5\s*筆)[（(]\s*ex5\s*[）)]/gi, "$1");
    s = s.replace(/(樣本內)\s*[（(]\s*IS\s*[）)]|(樣本外)\s*[（(]\s*OOS\s*[）)]|(獲利因子)\s*[（(]\s*PF\s*[）)]|(最大回撤)\s*[（(]\s*MDD\s*[）)]/g,
      (all, a, b, c, d) => a || b || c || d);
    s = s.replace(/(樣本內|樣本外)\s+(?=IS|OOS)(?:IS|OOS)(?![A-Za-z0-9])/g, "$1");
    s = s.replace(/(獲利因子)\s+PF(?![A-Za-z0-9])/g, "$1");
    s = s.replace(/(拿掉最賺\s*5\s*筆(?:後)?)\s+ex5(?![A-Za-z0-9])/gi, "$1");
    s = s.replace(/年化報酬\s*[（(]\s*CAGR\s*[）)]/g, "年化報酬");
    const pairs = [
      ["ex5", "拿掉最賺 5 筆後", "i"],
      ["OOS", "樣本外", ""],
      ["IS", "樣本內", ""],
      ["PF", "獲利因子", ""],
      ["MDD", "最大回撤", ""],
      ["CAGR", "年化報酬率", ""],
      ["GC/SI", "黃金白銀", ""],
    ];
    pairs.forEach((p) => {
      s = s.replace(new RegExp(B + p[0].replace("/", "\\/") + E, "g" + p[2]), p[1]);
    });
    s = s.replace(/(獲利因子)\s*(?:獲利因子)+/g, "$1");
    s = s.replace(/(樣本內)\s*樣本內/g, "$1").replace(/(樣本外)\s*樣本外/g, "$1");
    return s;
  }

  function askResearchKey(k) {
    const names = { is: "樣本內", oos: "樣本外", pf: "獲利因子", ex5: "拿掉最賺 5 筆後", mdd: "最大回撤", cagr: "年化報酬率" };
    if (/_/.test(k) && /(^|_)(is|oos|pf|ex5|mdd|cagr)(_|$)/i.test(k)) {
      return k.split("_").map((part) => names[part.toLowerCase()] || askLabelForField(part)).filter((x) => x && x !== "相關資料").join("") || askLabelForField(k);
    }
    return askResearchAbbreviations(k);
  }

  function askMapProtected(text, fn) {
    const s = String(text == null ? "" : text);
    const re = /(https?:\/\/[^\s，。；、）)\]<>]+|\uE000\d+\uE001|(?<![A-Za-z0-9_])(?:[A-Za-z0-9_.-]+\/)*[A-Za-z0-9_-]+\.(?:jsonl|json|md|csv|py|js|html)\b)/g;
    return s.split(re).map((part, i) => i % 2 === 1 ? part : fn(part)).join("");
  }

  function askTimeframeName(value) {
    const v = String(value || "").trim();
    const known = {
      "1m": "1 分鐘線", "3m": "3 分鐘線", "5m": "5 分鐘線", "15m": "15 分鐘線", "30m": "30 分鐘線",
      "1h": "1 小時線", "2h": "2 小時線", "4h": "4 小時線", "6h": "6 小時線", "8h": "8 小時線", "12h": "12 小時線",
      "1d": "日線", "1w": "週線", "1mo": "月線", daily: "日線", weekly: "週線",
    };
    const low = v.toLowerCase();
    if (known[low]) return known[low];
    if (/^(?:日線|週線|周線|月線)$/.test(v)) return v.replace("周", "週");
    const m = v.match(/^(\d+)\s*(分鐘|小時|日|週)(?:線|\s*K\s*線)?$/);
    if (m) return m[1] + " " + m[2] + "線";
    return "";
  }

  function askEnsureBacktestOpening(question, text, pack) {
    const q = String(question || "");
    const s = String(text || "");
    if (!s || !/回測|回测|策略/.test(q)) return s;
    if (!/(?:哪個|哪个|哪一個|哪一種|哪一個|誰|谁).{0,12}(?:最好|最佳|最強|最强|第一|最賺)|回測排名|最佳策略|最好的策略/.test(q)) return s;
    if (/短線|短线|雙引擎|双引擎|持倉|模擬盤|目前帳戶/.test(q)) return s;
    const ranking = askBacktestRanking(pack && pack.research);
    if (!ranking) return s;
    const opening = ranking["開頭句"];
    if (s.trim().indexOf(opening) === 0) return s;
    // 若模型第一段只說無法判定最佳策略，移除該段並換成已算好的排名
    const parts = s.trim().split(/\n\s*\n/);
    if (/^(?:結論[:：]\s*)?(?:目前)?(?:無法|不能|沒有辦法|沒辦法).{0,30}(?:最佳|最好|第一|唯一|單一)/.test(parts[0]) ||
        /^(?:結論[:：]\s*)?(?:無法直接|不能直接)/.test(parts[0])) {
      return opening + (parts.length > 1 ? "\n\n" + parts.slice(1).join("\n\n") : "");
    }
    return opening + "\n\n" + s;
  }

  function askLabelMovingAverages(pack) {
    const tf = "(?:\\d+\\s*(?:分鐘線|小時線|日線)|日線|週線|周線|月線)";
    const phrase = (time, n, exponential) => (time || "未註明週期") + " " + n + " 根" + (exponential ? "指數均線" : "均線");
    const text = (value, time) => {
      const s = String(value);
      if (!/(?:均線|均线|平均線|移動平均|移动平均|(?:sma|ema|ma)[_ ]?\d|\d+d\s*MA)/i.test(s)) return s;
      const re = new RegExp(
        "(?:(?:" + tf + ")\\s*(?:的)?\\s*)?" +
        "(SPOT_MA(\\d+)_ENTRY|(\\d+)\\s*d\\s+MA(?![A-Za-z])|(?<![A-Za-z0-9])(SMA|EMA|MA)[_ ]?(\\d+)(?![A-Za-z0-9])|" +
        "(\\d+)\\s*(根|日|期|天|週|周)?\\s*(?:指數|简单|簡單|指数)?\\s*(?:移動平均線|移動平均|移动平均|均線|均线|平均線)|均線|均线|移動平均|移动平均)",
        "gi");
      return s.replace(re, (all, spot, nSpot, nDay, kind, nKind, nZh, unit) => {
        if (!time && /^(?:均線|均线|移動平均|移动平均)$/.test(all)) return "均線（原文未註明週期）";
        let prefix = "";
        const pm = all.match(new RegExp("^(" + tf + ")\\s*(?:的)?\\s*", "i"));
        if (pm) prefix = pm[1];
        let own = "";
        if (nDay) own = "日線";
        if (unit === "日" || unit === "天") own = "日線";
        if (unit === "週" || unit === "周") own = "週線";
        const chosen = prefix || own || time;
        if (nSpot) return phrase(chosen || "日線", nSpot, false) + "現貨進場訊號";
        if (nDay) return phrase(chosen, nDay, false);
        if (nKind) return phrase(chosen, nKind, String(kind).toUpperCase() === "EMA");
        if (nZh) {
          const exp = /指數|指数/.test(all);
          return phrase(chosen, nZh, exp);
        }
        return chosen ? chosen + "均線" : "均線（原文未註明週期）";
      });
    };

    const walk = (v, time, parent, path) => {
      if (Array.isArray(v)) return v.map((x) => walk(x, time, parent, path));
      if (v && typeof v === "object") {
        let here = time;
        {
          const explicit = askTimeframeName(v.interval_zh) || askTimeframeName(v.interval) || askTimeframeName(v.timeframe);
          if (explicit) here = explicit;
        }
        if (parent === "research" || path === "research.items") {
          const all = [v.topic, v.title, v.excerpt].concat(Array.isArray(v.quotes) ? v.quotes : []).filter(Boolean).join(" ");
          if (/EMA\s*15/i.test(all) && /12\s*(?:小時|H)/i.test(all)) here = "12 小時線";
        }
        const out = {};
        Object.keys(v).forEach((k) => {
          let child = here;
          if (parent === "frames" || parent === "intervals") {
            // parent 是此物件所在的欄位；下面另外處理
          }
          if (k === "engine2_spot_checks" || k === "spot_checks" || k === "coin_checks" || k === "candidates" || k === "candidates_top") {
            if (!child) child = "日線";
          }
          if ((k === "daily" || k === "1d") && !child) child = "日線";
          if ((parent === "" && k === "strategy_signals") || k === "strategy_signals") {
            if (!child) child = "日線";
          }
          let val = v[k];
          if ((k === "frames" || k === "intervals") && val && typeof val === "object" && !Array.isArray(val)) {
            const frames = {};
            Object.keys(val).forEach((f) => {
              frames[f] = walk(val[f], askTimeframeName(f) || here, f, path ? path + "." + k + "." + f : k + "." + f);
            });
            out[k] = frames;
            return;
          }
          let nk = k;
          const m = k.match(/^(?:(close_vs|above|below|n_above|n_below|live)_)?(sma|ema|ma)_?(\d+)(?:_(recompute))?$/i);
          if (m) {
            const label = phrase(child, m[3], m[2].toLowerCase() === "ema");
            const prefixes = {
              close_vs: "收盤價相對 ", above: "是否站上", below: "是否低於",
              n_above: "站上", n_below: "低於", live: "",
            };
            nk = (prefixes[(m[1] || "").toLowerCase()] || "") + label;
            if (/^n_/i.test(m[1] || "")) nk += "的商品數";
            if (m[4]) nk += "重算說明";
          } else if (/均線|均线|移動平均|移动平均|平均線/.test(k) && !/均線位置（已標明週期/.test(k)) {
            nk = text(k, child);
          }
          if (k === "query_context") out[nk] = val;
          else out[nk] = walk(val, child, k, path ? path + "." + k : k);
        });
        return out;
      }
      if (typeof v === "string") return askMapProtected(v, (part) => text(part, time));
      return v;
    };
    return walk(pack, "", "", "");
  }

  function askBacktestRanking(research) {
    const items = research && Array.isArray(research.items) ? research.items : [];
    const find = (id, test) => items.find((x) => x && (x.id === id || test(x))) || null;
    const rank = find("merge68-pass-count", (x) => x.topic === "2026-12-01 新標準過關名單");
    const metrics = find("v2x-gcsi-metrics", (x) => /過關數字/.test(x.topic || "") && /35\.36%/.test(x.excerpt || "") || (x.topic || "").indexOf("GC/SI 過關數字") >= 0 || (x.topic || "").indexOf("黃金白銀 過關數字") >= 0);
    const windowItem = find("v2x-official-window", (x) => /官方窗驗證數字/.test(x.topic || ""));
    const fail = find("v2x-okx-swap-fail", (x) => /換幣驗證未通過/.test(x.topic || ""));
    if (!rank) return null;
    const r = String(rank.excerpt || "");
    const first = r.match(/第一名是\s*([^。；]+)/);
    if (!first) return null;
    const firstName = askResearchAbbreviations(askReplaceCodenames(first[1].trim()));
    const out = {};
    let sentence = "第一名是" + firstName;
    const m = metrics ? String(metrics.excerpt || "") : "";
    const isSame = /V2X|12\s*小時只做多/.test(first[1]) && /黃金白銀|GC\/SI/.test(first[1]);
    if (m && isSame) {
      const get = (pattern) => {
        const x = m.match(pattern);
        return x ? x : null;
      };
      const ann = get(/年化報酬\s*([-+\d.]+%)(?:[（(]1x:\s*([-+\d.]+%)[）)])?/);
      const dd = get(/最大回撤\s*([-+\d.]+%)(?:[（(]1x:\s*([-+\d.]+%)[）)])?/);
      const pf = get(/(?:PF|獲利因子)\s*([\d.]+)\s*\/\s*([\d.]+)/);
      const lev = get(/槓桿\s*([\d.]+)x/);
      const trades = get(/交易筆數\s*([\d,]+)\s*筆(?:[（(]([\d,]+)\s*\/\s*([\d,]+)；全期\s*([\d,]+)\s*筆[）)])?/);
      const bits = [];
      if (lev) bits.push("使用 " + lev[1] + " 倍槓桿");
      if (ann) bits.push("年化報酬 " + ann[1] + (ann[2] ? "（不使用槓桿 " + ann[2] + "）" : ""));
      if (dd) bits.push("最大回撤 " + dd[1] + (dd[2] ? "（不使用槓桿 " + dd[2] + "）" : ""));
      if (pf) bits.push("樣本內獲利因子 " + pf[1] + "、樣本外獲利因子 " + pf[2]);
      if (trades) {
        bits.push("交易 " + trades[1] + " 筆" + (trades[2] ? "（樣本內 " + trades[2] + " 筆、樣本外 " + trades[3] + " 筆；全期 " + trades[4] + " 筆）" : ""));
      }
      if (bits.length) sentence += "：" + bits.join("，");
    }
    out["開頭句"] = askResearchAbbreviations(sentence) + "。";
    out["排名依據"] = askResearchAbbreviations(askReplaceCodenames(r)) ;
    if (windowItem) out["驗證期間與更多數字"] = askResearchAbbreviations(askReplaceCodenames(windowItem.excerpt));
    if (fail) out["限制：OKX 換幣驗證"] = askResearchAbbreviations(askReplaceCodenames(fail.excerpt));
    out["其他說明"] = "其他資料所載的短線策略多數未通過檢驗；短線回測總結是「我們沒找到穩定賺錢的短線策略」。研究資料沒有列出第二名以後的名次。這是研究組合，不是本站現行的加密雙引擎。";
    return out;
  }

  function askCleanResearch(value) {
    if (Array.isArray(value)) return value.map(askCleanResearch);
    if (value && typeof value === "object") {
      const out = {};
      Object.keys(value).forEach((k) => {
        if (k === "source_files" || k === "source_path" || k === "source_url" || k === "id") return;
        out[askResearchKey(askReplaceCodenames(k))] = askCleanResearch(value[k]);
      });
      return out;
    }
    if (typeof value === "string") return askMapProtected(askReplaceCodenames(value), askResearchAbbreviations);
    return value;
  }

  function askTimeKey(s) {
    const m = String(s || "").match(/(\d{4})\D(\d{1,2})\D(\d{1,2})(?:\D+(\d{1,2})\D(\d{2}))?/);
    if (!m) return null;
    return Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3]), Number(m[4] || 0), Number(m[5] || 0));
  }

  function askTfLabel(key, zh) {
    const z = String(zh || "");
    if (z.indexOf("日線") >= 0 || key === "1d") return "日線";
    if (z) return z.indexOf("線") >= 0 ? z : z + "線";
    const map = { "15m": "15 分鐘線", "1h": "1 小時線", "4h": "4 小時線", "1d": "日線" };
    return map[key] || (String(key || "") + "線");
  }

  function askMaPhrase(tf, n, relation, close, ma) {
    const label = tf + " " + n + " 根均線";
    const rel = String(relation || "")
      .replace(/SMA\s*20/gi, tf + " 20 根均線")
      .replace(/SMA\s*50/gi, tf + " 50 根均線");
    const bits = [tf + "：收盤 vs " + label + (rel ? "：" + rel : "")];
    if (close != null && close !== "") bits.push("收盤價 " + close);
    if (ma != null && ma !== "") bits.push(label + " " + ma);
    return bits.join("；");
  }

  function askStopSentence(symbol, side, entry, stop, status) {
    const raw = String(side || "");
    const dir = raw.toLowerCase();
    const isShort = dir === "short" || raw.indexOf("空") >= 0;
    const isLong = dir === "long" || raw.indexOf("多") >= 0;
    const name = symbol || "該商品";
    if (stop == null || stop === "") {
      if (isLong) return name + " 多單：沒有硬停損價";
      if (isShort) return name + " 空單：資料未提供停損價";
      return name + "：資料未提供停損價";
    }
    const e = Number(entry);
    const s = Number(stop);
    let where = "";
    if (Number.isFinite(e) && Number.isFinite(s)) {
      if (s > e) where = "高於進場價";
      else if (s < e) where = "低於進場價";
      else where = "等於進場價";
    }
    const loss35 = /35\s*%/.test(String(status || ""));
    if (isShort) {
      return name + " 空單停損價 " + stop + "（" + (where ? where + "，" : "") + (loss35 ? "虧損 35%，" : "") + "價格漲到此價位停損），進場價 " + entry;
    }
    if (isLong) {
      return name + " 多單停損價 " + stop + "（" + (where ? where + "，" : "") + "價格跌到此價位停損），進場價 " + entry;
    }
    return name + " 停損價 " + stop + (where ? "（" + where + "）" : "");
  }

  function askBuildAnswerFacts(pack) {
    const facts = {};
    const pos = pack.positions || {};
    const acct = pos.account_summary || {};
    facts["OKX 模擬盤帳戶"] = {
      "資料時間（台北）": acct.balance_u_time_tpe,
      "總淨值": acct.total_equity_usdt,
      "已實現損益": acct.realized_pnl_usdt,
      "未實現損益": acct.unrealized_pnl_usdt,
      "整體損益": acct.total_pnl_usdt,
      "合約持倉總數": acct.open_positions_count,
      "可用餘額": acct.avail_bal_usdt,
      "現金餘額": acct.cash_bal_usdt,
    };
    if (pos.engine_summary) facts["各引擎損益（原始檔數字，不要自行加總）"] = pos.engine_summary;

    const e1 = Array.isArray(pos.engine1) ? pos.engine1 : [];
    const carry = Array.isArray(pos.engine2_carry) ? pos.engine2_carry : [];
    const e1ids = new Set(e1.map((x) => x && x.inst_id).filter(Boolean));
    const overlap = [...new Set(carry.map((x) => x && x.swap_id).filter((x) => x && e1ids.has(x)))];
    facts["持倉筆數（已處理重疊，不要自行相加）"] = {
      "帳戶合約持倉總數": acct.open_positions_count,
      "引擎一紀錄筆數": pos.engine1_count != null ? pos.engine1_count : e1.length,
      "引擎二現貨紀錄筆數": pos.engine2_spot_count,
      "引擎二套利紀錄筆數": pos.engine2_carry_count != null ? pos.engine2_carry_count : carry.length,
      "兩個引擎重疊的商品": overlap,
      "說明": "引擎一與引擎二套利的紀錄可能包含同一商品，筆數不可相加當成帳戶總數。帳戶總數以「帳戶合約持倉總數」為準。",
    };

    const stops = [];
    e1.forEach((p) => {
      if (!p) return;
      stops.push(askStopSentence(p.inst_id || p.coin, p.pos_side, p.entry_price, p.stop_loss, p.sl_status));
    });
    if (stops.length) facts["停損（方向已寫明，直接引用）"] = stops;

    const indicators = [];
    const binance = pack.market && pack.market.binance;
    Object.keys(binance || {}).forEach((sym) => {
      const iv = binance[sym] && binance[sym].intervals;
      if (!iv) return;
      Object.keys(iv).forEach((k) => {
        const f = iv[k] || {};
        const tf = askTfLabel(k, f.interval_zh);
        indicators.push(sym + "｜" + askMaPhrase(tf, 20, f.close_vs_sma20, f.last_close, f.sma20));
        indicators.push(sym + "｜" + askMaPhrase(tf, 50, f.close_vs_sma50, f.last_close, f.sma50));
      });
    });
    if (indicators.length) facts["均線位置（已標明週期，不可改寫成別的週期）"] = indicators;
    return facts;
  }

  function askTranslateFields(text, factPack) {
    let src = askReplaceCodenames(String(text || ""));
    const protectedParts = [];
    const protect = (s) => {
      protectedParts.push(s);
      return "\uE000" + (protectedParts.length - 1) + "\uE001";
    };
    src = src.replace(/[\uE000\uE001]/g, "");
    src = src.replace(/https?:\/\/[^\s，。；、）)\]<>]+/g, protect);
    src = src.replace(/(?<![A-Za-z0-9_])(?:[A-Za-z0-9_.-]+\/)*[A-Za-z0-9_-]+\.(?:jsonl|json|md|csv|py|js|html)\b/g, protect);

    const dynamic = new Set();
    const seen = new Set();
    const walk = (v, depth) => {
      if (!v || typeof v !== "object" || seen.has(v) || depth > 8) return;
      seen.add(v);
      if (Array.isArray(v)) {
        for (let i = 0; i < Math.min(v.length, 30); i++) walk(v[i], depth + 1);
        return;
      }
      Object.keys(v).forEach((k) => {
        if (/^[a-z][A-Za-z0-9]*_[A-Za-z0-9_]+$/.test(k)) dynamic.add(k);
        walk(v[k], depth + 1);
      });
    };
    walk(factPack, 0);

    // 整段的資料路徑引用直接移除
    src = src.replace(/【[^】\n]*(?:_|\[)[^】\n]*】/g, "");

    const known = (k) => Object.prototype.hasOwnProperty.call(ASK_FIELD_LABELS, k) || dynamic.has(k);
    const rootKnown = (k) => known(k) || /^(?:market|binance|okx|accounts|frames|intervals|trend|reconciliation)$/.test(k);

    // 移除包住欄位的反引號
    src = src.replace(/`([A-Za-z_][A-Za-z0-9_]*(?:\[\d+\]|\.[A-Za-z_][A-Za-z0-9_]*|\.[A-Z0-9-]+)*(?:[ \t]*[:=][ \t]*[A-Za-z0-9_.+-]+)?)`/g,
      (all, inner) => {
        const root = inner.split(/[\[.\s:=]/)[0];
        return (rootKnown(root) || root.includes("_")) ? inner : all;
      });

    src = src.replace(/(?<![A-Za-z0-9_])([A-Za-z_][A-Za-z0-9_]*)((?:\[\d+\]|\.[A-Za-z0-9_]+(?:-[A-Za-z0-9]+)*)*)(?![A-Za-z0-9_])/g,
      (all, root, suffix) => {
        if (suffix) {
          // 點號路徑：僅在根節點是欄位時處理
          const dotIndex = all.indexOf(".");
          const bracketIndex = all.indexOf("[");
          const isPath = bracketIndex >= 0 || dotIndex >= 0;
          if (!isPath) {
            // 後接大寫字母不會出現於此，保留
            return all;
          }
        }
        const isSnake = /^[A-Za-z][A-Za-z0-9]*_[A-Za-z0-9_]+$/.test(root) && /[a-z]/.test(root);
        const pathRoot = Boolean(suffix) && rootKnown(root);
        if (!pathRoot && !known(root) && !(isSnake && (rootKnown(root) || /^[a-z0-9_]+$/.test(root)))) return all;

        if (suffix) {
          const parts = all.split(/\.|\[\d+\]/).filter(Boolean);
          let chosen = root;
          for (let i = 1; i < parts.length; i++) {
            if (known(parts[i]) || parts[i].includes("_")) chosen = parts[i];
          }
          const tickers = parts.slice(1).filter((p) => /^[A-Z0-9]+(?:-[A-Z0-9]+)*$/.test(p) && !known(p));
          const frames = parts.slice(1).filter((p) => /^\d+[mhd]$/.test(p));
      return (tickers.concat(frames).length ? tickers.concat(frames).join(" ") + " " : "") + askLabelForField(chosen);
        }
        return askLabelForField(root);
      });

    src = src.replace(/(?<![A-Za-z0-9_])(true|false|null|undefined|cash|long|short|LONG|SHORT|buy|sell|BUY|SELL)(?![A-Za-z0-9_./-])/g,
      (all) => ASK_VALUE_LABELS[all]);

    // 移除欄位翻譯後重複的「資料欄位」說法
    src = src.replace(/資料欄位[：:]?[ \t]*(?=[\u4e00-\u9fff])/g, "");
    src = src.replace(/\uE000(\d+)\uE001/g, (_, i) => protectedParts[Number(i)]);
    src = askToTraditional(src);
    src = askReplaceCodenames(src);
    src = src.replace(/事實包/g, "目前資料");
    src = askMapProtected(src, askResearchAbbreviations);
    return src;
  }

  function askContentText(v) {
    if (typeof v === "string") return v;
    if (Array.isArray(v)) return v.map((x) => typeof x === "string" ? x : (x && typeof x.text === "string" ? x.text : "")).join("");
    return "";
  }

  function askError(message, status, detail) {
    const err = new Error(message);
    if (status) err.status = status;
    const d = typeof detail === "string" ? detail : (detail ? JSON.stringify(detail) : "");
    err.dailyLimit = /free-models-per-day|per[- ]day|daily.*(?:limit|quota)|quota.*daily/i.test(d || "");
    return err;
  }

  function askDecodeStream(bytes, decoder) {
    return decoder.decode(bytes, { stream: true });
  }

  async function askReadModelResponse(res, opts, fetchFn, url, init) {
    const ctrl = new AbortController();
    const corsSkip = Boolean(opts.corsSkip);
    const totalMs = Number(opts.timeoutMs) > 0 ? Number(opts.timeoutMs) : 90000;
    const firstMs = corsSkip ? totalMs : Number(opts.firstResponseMs) > 0 ? Number(opts.firstResponseMs) : ASK_FIRST_RESPONSE_MS;
    let started = false;
    let finished = false;
    let timer = null;
    let overall = null;
    let reader = null;
    let rejectStop = null;

    const stopPromise = new Promise((_, reject) => { rejectStop = reject; });
    stopPromise.catch(() => {});
    const stop = (message) => {
      if (finished) return;
      rejectStop(askError(message));
      try { ctrl.abort(); } catch (_) {}
      try { if (reader && reader.cancel) { const p = reader.cancel(); if (p && p.catch) p.catch(() => {}); } } catch (_) {}
    };
    const armIdle = () => {
      clearTimeout(timer);
      if (!finished) timer = setTimeout(() => stop(corsSkip ? "備援模型逾時" : "模型中途停止回應"), corsSkip ? totalMs : ASK_FIRST_RESPONSE_MS);
    };
    const markStarted = () => {
      if (!started) started = true;
      if (!corsSkip) armIdle();
    };

    timer = setTimeout(() => stop(corsSkip ? "備援模型逾時" : "模型未在時限內開始回答"), Math.min(firstMs, totalMs));
    overall = setTimeout(() => stop("模型回答逾時"), totalMs);

    let content = "";
    const emit = (piece) => {
      if (!piece || finished) return;
      markStarted();
      content += piece;
      if (typeof opts.onDelta === "function") {
        try { opts.onDelta(content); } catch (_) {}
      }
    };

    const parseData = (payload) => {
      const s = payload.trim();
      if (!s) return false;
      if (s === "[DONE]") return true;
      let obj;
      try { obj = JSON.parse(s); } catch (_) { return false; }
      if (obj && obj.error) {
        const code = Number(obj.error.code) || 0;
        throw askError(code === 429 ? "HTTP 429 限流" : "模型回傳錯誤", code || undefined, obj.error);
      }
      const choice = obj && obj.choices && obj.choices[0];
      if (!choice) return false;
      if (choice.finish_reason === "error") throw askError("模型產生回答時發生錯誤");
      const delta = choice.delta || choice.message || {};
      const piece = askContentText(delta.content);
      if (piece) emit(piece);
      else if (!finished && (delta.reasoning || delta.reasoning_content || (Array.isArray(delta.reasoning_details) && delta.reasoning_details.length))) {
        // 模型已開始思考；仍要求在時限內出現可讀內容，避免使用者長時間只看到等待畫面
        if (typeof opts.onActivity === "function") {
          try { opts.onActivity("reasoning"); } catch (_) {}
        }
        if (started) markStarted();
      }
      return false;
    };

    const run = async () => {
      let response = await fetchFn(url, Object.assign({}, init, { signal: ctrl.signal }));
      let retriedNonStream = false;
      const retryNonStream = async () => {
        retriedNonStream = true;
        const plainBody = JSON.parse(init.body);
        plainBody.stream = false;
        return fetchFn(url, Object.assign({}, init, { body: JSON.stringify(plainBody), signal: ctrl.signal }));
      };
      const unsupportedStream = (response) => {
        if (!opts.fallbackNonStream || retriedNonStream || finished) return false;
        return [400, 406, 415, 422, 501].includes(Number(response.status));
      };
      const checkResponse = async (current) => {
        let detail = null;
        try {
          if (typeof current.json === "function") detail = await current.json();
        } catch (_) {}
        return detail;
      };
      if (!response.ok) {
        let detail = await checkResponse(response);
        const detailText = typeof detail === "string" ? detail : JSON.stringify(detail || "");
        if (unsupportedStream(response) && /stream|sse|event.stream/i.test(detailText)) {
          response = await retryNonStream();
          if (!response.ok) detail = await checkResponse(response);
        }
        if (!response.ok) {
          throw askError(response.status === 429 ? "HTTP 429 限流" : "HTTP " + response.status, response.status, detail);
        }
      }
      const ct = response.headers && typeof response.headers.get === "function"
        ? String(response.headers.get("content-type") || "")
        : "";
      const canRead = response.body && typeof response.body.getReader === "function";

      if (canRead && /text\/event-stream/i.test(ct)) {
        reader = response.body.getReader();
        const decoder = typeof TextDecoder !== "undefined" ? new TextDecoder("utf-8") : null;
        let buffer = "";
        let doneEvent = false;
        let pendingBytes = [];

        const decode = (chunk) => {
          if (decoder) return askDecodeStream(chunk, decoder);
          const arr = pendingBytes.concat(Array.from(chunk || []));
          pendingBytes = [];
          let end = arr.length;
          // 保留被切開的 UTF-8 字元
          if (chunk && arr.length) {
            let i = arr.length - 1;
            while (i >= 0 && (arr[i] & 0xc0) === 0x80) i--;
            if (i >= 0) {
              const b = arr[i];
              const need = b >= 0xf0 ? 4 : b >= 0xe0 ? 3 : b >= 0xc0 ? 2 : 1;
              if (arr.length - i < need) end = i;
            }
          }
          pendingBytes = arr.slice(end);
          let bin = "";
          for (let i = 0; i < end; i++) bin += String.fromCharCode(arr[i]);
          try { return decodeURIComponent(escape(bin)); } catch (_) { return bin; }
        };

        const consumeLine = (line) => {
          const l = line.replace(/\r$/, "");
          if (!l || l.charAt(0) === ":") return;
          if (l.indexOf("data:") === 0) {
            if (parseData(l.slice(5))) doneEvent = true;
          }
        };

        while (!doneEvent) {
          const part = await reader.read();
          if (finished) break;
          if (part.done) {
            buffer += decode(null && undefined || []);
            break;
          }
          buffer += decode(part.value);
          let idx;
          while ((idx = buffer.indexOf("\n")) >= 0) {
            consumeLine(buffer.slice(0, idx));
            buffer = buffer.slice(idx + 1);
            if (doneEvent) break;
          }
        }
        if (!doneEvent && buffer.trim()) consumeLine(buffer);
        if (doneEvent) {
          try { const p = reader.cancel(); if (p && p.catch) p.catch(() => {}); } catch (_) {}
        }
      } else if (typeof response.text === "function" && canRead) {
        const bodyText = await response.text();
        const trimmed = String(bodyText || "").trim();
        if (/^(?:data:|:)/.test(trimmed)) {
          trimmed.split(/\r?\n/).forEach((l) => { if (l.indexOf("data:") === 0) parseData(l.slice(5)); });
        } else {
          const data = JSON.parse(trimmed);
          if (data && data.error) {
            const code = Number(data.error.code) || 0;
            throw askError(code === 429 ? "HTTP 429 限流" : "模型回傳錯誤", code || undefined, data.error);
          }
          const msg = data && data.choices && data.choices[0] && data.choices[0].message;
          emit(askContentText(msg && msg.content));
        }
      } else {
        const data = await response.json();
        if (data && data.error) {
          const code = Number(data.error.code) || 0;
          throw askError(code === 429 ? "HTTP 429 限流" : "模型回傳錯誤", code || undefined, data.error);
        }
        const msg = data && data.choices && data.choices[0] && data.choices[0].message;
        emit(askContentText(msg && msg.content));
      }
      if (!content.trim() && opts.fallbackNonStream && !retriedNonStream && !finished) {
        const fallback = await retryNonStream();
        if (!fallback.ok) {
          const detail = await checkResponse(fallback);
          throw askError(fallback.status === 429 ? "HTTP 429 限流" : "HTTP " + fallback.status, fallback.status, detail);
        }
        const data = await fallback.json();
        if (data && data.error) {
          const code = Number(data.error.code) || 0;
          throw askError(code === 429 ? "HTTP 429 限流" : "模型回傳錯誤", code || undefined, data.error);
        }
        const msg = data && data.choices && data.choices[0] && data.choices[0].message;
        emit(askContentText(msg && msg.content));
      }
      if (!content.trim()) throw askError("空白回應");
      return content;
    };

    try {
      return await Promise.race([run(), stopPromise]);
    } finally {
      finished = true;
      clearTimeout(timer);
      clearTimeout(overall);
    }
  }

  function askTaipeiReset(now) {
    const d = new Date(now == null ? Date.now() : now);
    const reset = new Date(Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate() + 1, 0, 0, 0));
    const t = new Date(reset.getTime() + 8 * 3600 * 1000);
    const p = (n) => String(n).padStart(2, "0");
    return t.getUTCFullYear() + "/" + p(t.getUTCMonth() + 1) + "/" + p(t.getUTCDate()) + " 08:00";
  }

  function askRateLimitMessage(attempts, now) {
    const tried = (attempts || []).filter((a) => a && !a.skipped);
    if (!tried.length) return "";
    const primary = tried.filter((a) => String(a.id || "").indexOf("openrouter") === 0);
    const target = primary.length ? primary : tried;
    if (!target.every((a) => Number(a.status) === 429)) return "";
    const daily = target.some((a) => a.dailyLimit);
    const reset = askTaipeiReset(now);
    if (daily) {
      return "今天的免費 AI 問答額度已用完，將於台北時間 " + reset + " 重置。重置前，你可以先參考下方由程式計算的即時行情與策略訊號。";
    }
    return "AI 問答目前受到服務限流，暫時無法回答，請稍等幾分鐘再試。若是今日免費額度用完，將於台北時間 " + reset + " 重置（每天早上 08:00）。現在可以先參考下方由程式計算的即時行情與策略訊號。";
  }

  function askPendingActivity() {
    if (typeof document === "undefined") return;
    const wrap = document.getElementById("ask-pending-turn");
    const typing = wrap && wrap.querySelector(".ask-typing");
    if (!typing || typing.hidden) return;
    const last = typing.lastChild;
    if (last && last.nodeType === 3) last.nodeValue = " AI 正在思考，開始回答後會立即顯示…";
  }

  function askUpdatePending(content) {
    if (typeof document === "undefined") return;
    const wrap = document.getElementById("ask-pending-turn");
    if (!wrap) return;
    const ai = wrap.querySelector(".ask-msg-ai");
    if (!ai) return;
    let box = ai.querySelector(".ask-stream-text");
    if (!content) {
      if (box) {
        box.textContent = "";
        box.hidden = true;
      }
      const typing = ai.querySelector(".ask-typing");
      if (typing) typing.hidden = false;
      return;
    }
    if (!box) {
      box = document.createElement("div");
      box.className = "ask-stream-text ask-ai-body ask-ai-text";
      ai.appendChild(box);
    }
    box.hidden = false;
    const typing = ai.querySelector(".ask-typing");
    if (typing) typing.hidden = true;
    // 串流中的半截 Markdown 先去掉，完成後再正式排版
    box.textContent = String(askTranslateFields(content, null))
      .replace(/\*\*/g, "")
      .replace(/^#{1,6}[ \t]+/gm, "");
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
      const matches = value.match(/-?\d{1,3}(?:,\d{3})+(?:\.\d+)?|-?\d+(?:\.\d+)?/g) || [];
      matches.forEach((m) => {
        const v = Number(m.replace(/,/g, ""));
        if (Number.isFinite(v)) out.push({ path, value: v });
      });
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
    return askExtractNumbers(text);
  }

  function checkAnswerNumbers(text, factPack) {
    const extracted = askAnalyzeNumbers(text, factPack);
    const matched = extracted.filter((c) => c.found);
    const missing = extracted.filter((c) => !c.found);
    return { extracted, matched, missing };
  }

  function highlightMissingPrices(text, missing) {
    const src = String(text || "");
    const list = (missing || []).map((m) => {
      if (typeof m.index === "number" && typeof m.end === "number") return Object.assign({}, m, { found: false });
      const i = src.indexOf(m.raw);
      return Object.assign({}, m, { found: i < 0, index: i, end: i + String(m.raw).length });
    });
    return askHighlightNumbers(src, list, escapeHtml).replace(/\n/g, "<br>");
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
    const lines = ["這次 AI 沒有成功回答（模型忙碌、限流或逾時）。下面是程式依即時資料算出的策略訊號與行情，可先參考；稍後再問一次通常就能得到 AI 回答。", ""];
    const acct = (factPack.positions && factPack.positions.account_summary) || {};
    const recon = factPack.reconciliation || {};
    if (acct.total_equity_usdt != null) {
      lines.push("OKX 模擬盤帳戶：淨值 " + acct.total_equity_usdt + " USDT，總損益 " + acct.total_pnl_usdt + "（已實現 " + acct.realized_pnl_usdt + " / 未實現 " + acct.unrealized_pnl_usdt + "），持倉 " + acct.open_positions_count + " 筆，對帳 " + (recon.status || "") + "。");
      lines.push("");
    }
    (factPack.strategy_signals || []).forEach((s) => {
      if (s.strategy === "對帳狀態" || String(s.strategy || "").indexOf("持倉") >= 0) return;
      const bits = [s.strategy, s.has_signal ? "有訊號" : "無訊號"];
      if (s.direction && s.direction !== "無") bits.push(s.direction);
      if (s.product && s.product !== "無") bits.push(s.product);
      if (okxKnownLevel(s.stop_loss)) bits.push("停損 " + s.stop_loss);
      if (okxKnownLevel(s.take_profit)) bits.push("停利 " + s.take_profit);
      lines.push(bits.join("｜"));
    });
    lines.push("");
    const binance = (factPack.market && factPack.market.binance) || {};
    Object.keys(binance).forEach((sym) => {
      const m = binance[sym];
      lines.push(sym + " 最新價 " + m.last_price + "，24h 漲跌 " + m.change_pct_24h + "%");
    });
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
    const extraSymbols = (hooks && Array.isArray(hooks.extraSymbols)) ? hooks.extraSymbols : [];
    const targetBinance = Array.from(new Set(BINANCE_SYMBOLS.concat(extraSymbols))).slice(0, 8);
    const binance = {};
    await Promise.all(
      targetBinance.map(async (sym) => {
        try {
          const [ticker, k15, k1h, k4h, k1d] = await Promise.all([
            fetchJson(`https://data-api.binance.vision/api/v3/ticker/24hr?symbol=${encodeURIComponent(sym)}`, hooks),
            fetchJson(`https://data-api.binance.vision/api/v3/klines?symbol=${encodeURIComponent(sym)}&interval=15m&limit=60`, hooks),
            fetchJson(`https://data-api.binance.vision/api/v3/klines?symbol=${encodeURIComponent(sym)}&interval=1h&limit=60`, hooks),
            fetchJson(`https://data-api.binance.vision/api/v3/klines?symbol=${encodeURIComponent(sym)}&interval=4h&limit=60`, hooks),
            fetchJson(`https://data-api.binance.vision/api/v3/klines?symbol=${encodeURIComponent(sym)}&interval=1d&limit=60`, hooks),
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

    // Use ONE batch request for all OKX SWAP tickers to avoid 429 rate limits!
    const held = [];
    ((site.positions && site.positions.engine1) || []).forEach((p) => held.push(p.inst_id));
    ((site.positions && site.positions.engine2_carry) || []).forEach((p) => held.push(p.swap_id));
    const askedInsts = extraSymbols.map((s) => s.replace(/USDT$/, "") + "-USDT-SWAP");
    const coreInsts = ["BTC-USDT-SWAP", "ETH-USDT-SWAP", "SOL-USDT-SWAP"];
    const uniq = Array.from(new Set(held.concat(askedInsts, coreInsts).filter(Boolean)));
    const okx = {};

    let batchTickerMap = {};
    try {
      const batchResp = await fetchJson("https://www.okx.com/api/v5/market/tickers?instType=SWAP", hooks);
      ((batchResp && batchResp.data) || []).forEach((row) => {
        if (row && row.instId) batchTickerMap[row.instId] = row;
      });
    } catch (_) {
      batchTickerMap = {};
    }

    // Fetch funding rate + open interest ONLY for core + asked symbols (max 6) to avoid OKX 429 rate limit
    const derivTargets = Array.from(new Set(askedInsts.concat(coreInsts))).slice(0, 6);
    const fundingMap = {};
    const oiMap = {};
    await Promise.all(
      derivTargets.map(async (inst) => {
        const [fResp, oResp] = await Promise.all([
          fetchJson(`https://www.okx.com/api/v5/public/funding-rate?instId=${encodeURIComponent(inst)}`, hooks).catch(() => null),
          fetchJson(`https://www.okx.com/api/v5/public/open-interest?instType=SWAP&instId=${encodeURIComponent(inst)}`, hooks).catch(() => null),
        ]);
        if (fResp && fResp.data && fResp.data[0]) fundingMap[inst] = fResp.data[0];
        if (oResp && oResp.data && oResp.data[0]) oiMap[inst] = oResp.data[0];
      })
    );

    uniq.forEach((inst) => {
      const t0 = batchTickerMap[inst];
      const f0 = fundingMap[inst] || {};
      const o0 = oiMap[inst] || {};
      if (!t0 && !f0.fundingRate && !o0.oi) return;
      okx[inst] = {
        last: t0 ? num(t0.last) : null,
        funding_rate: f0.fundingRate != null ? f0.fundingRate : null,
        funding_time_taipei: f0.fundingTime ? taipeiStamp(Number(f0.fundingTime)) : null,
        next_funding_time: f0.nextFundingTime || null,
        next_funding_time_taipei: f0.nextFundingTime ? taipeiStamp(Number(f0.nextFundingTime)) : null,
        funding_ts_taipei: f0.ts ? taipeiStamp(Number(f0.ts)) : null,
        open_interest_contracts: o0.oi != null ? o0.oi : null,
        open_interest_ccy: o0.oiCcy != null ? o0.oiCcy : null,
        open_interest_usd: o0.oiUsd != null ? o0.oiUsd : null,
        open_interest_ts_taipei: o0.ts ? taipeiStamp(Number(o0.ts)) : null,
        data_time: taipeiStamp(now),
        source_ticker: "https://www.okx.com/api/v5/market/tickers?instType=SWAP",
        source_funding: f0.fundingRate != null ? `https://www.okx.com/api/v5/public/funding-rate?instId=${inst}` : null,
        source_open_interest: o0.oi != null ? `https://www.okx.com/api/v5/public/open-interest?instType=SWAP&instId=${inst}` : null,
      };
    });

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
    const detected = (hooks && hooks.detected) || detectIntentAndSymbols(question, (hooks && hooks.prevSymbols) || []);
    const mergedHooks = Object.assign({}, hooks, {
      extraSymbols: Array.from(new Set(((hooks && hooks.extraSymbols) || []).concat(detected.symbols || []))),
    });
    const site = (hooks && hooks.siteData) || (await loadSiteData(mergedHooks));
    const market = (hooks && hooks.marketData) || (await loadMarketData(site, mergedHooks));
    const signals = buildEngineSignals(site, market, now);

    // Also compute 15m breakout signal for any extra asked symbols beyond BTC/ETH/SOL
    Object.keys((market && market.binance) || {}).forEach((sym) => {
      if (BINANCE_SYMBOLS.includes(sym)) return;
      const m = market.binance[sym];
      if (!m || m.error || !m.klines_15m) return;
      signals.push(computeAiShortTermSignal(sym, m.klines_15m, m.data_time));
    });

    const recon = site.reconciliation || {};
    const sum = site.summary || {};
    const okxAcct = sum.okx_account || {};
    const pv = site.positionsView || {};
    const swapPos = Array.isArray(pv.swap_positions) ? pv.swap_positions : [];
    const accountSummary = {
      total_equity_usdt: sum.total_equity_usdt ?? okxAcct.total_eq_usd ?? null,
      avail_bal_usdt: sum.avail_bal_usdt ?? okxAcct.usdt_avail_bal ?? null,
      cash_bal_usdt: sum.cash_bal_usdt ?? okxAcct.usdt_cash_bal ?? null,
      realized_pnl_usdt: sum.realized_pnl_usdt ?? null,
      unrealized_pnl_usdt: sum.unrealized_pnl_usdt ?? okxAcct.usdt_upl ?? null,
      total_pnl_usdt: sum.total_pnl_usdt ?? null,
      open_positions_count: okxAcct.open_positions_count ?? swapPos.length,
      open_positions_upl_sum: okxAcct.open_positions_upl_sum ?? null,
      open_positions_notional_usd: okxAcct.open_positions_notional_usd ?? null,
      balance_u_time_tpe: okxAcct.balance_u_time_tpe || recon.checked_at_tpe || "網頁無此資料",
      source: "data/summary.json + data/okx_snapshot/positions_view.json",
    };

    const pack = buildFactPack({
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
        account_summary: accountSummary,
        engine1_count: ((site.positions && site.positions.engine1) || []).length,
        engine2_spot_count: ((site.positions && site.positions.engine2_spot) || []).length,
        engine2_carry_count: ((site.positions && site.positions.engine2_carry) || []).length,
        engine1: ((site.positions && site.positions.engine1) || []).map((p) => ({
          inst_id: p.inst_id,
          coin: p.coin,
          pos_side: p.pos_side,
          notional_usdt: p.notional_usdt,
          entry_price: p.entry_price,
          current_price: p.current_price,
          unrealized_pnl: p.unrealized_pnl,
          stop_loss: p.stop_loss,
          sl_status: p.sl_status,
        })),
        engine_summary: {
          "引擎一未實現損益": sum.engine1 ? sum.engine1.unrealized_pnl_usdt : null,
          "引擎一已實現損益": sum.engine1 ? sum.engine1.realized_pnl_usdt : null,
          "引擎一淨值": sum.engine1 ? sum.engine1.equity_usdt : null,
          "引擎一多單筆數": sum.engine1 ? sum.engine1.long_count : null,
          "引擎一空單筆數": sum.engine1 ? sum.engine1.short_count : null,
          "引擎二未實現損益": sum.engine2 ? sum.engine2.unrealized_pnl_usdt : null,
          "引擎二已實現損益": sum.engine2 ? sum.engine2.realized_pnl_usdt : null,
          "引擎二淨值": sum.engine2 ? sum.engine2.equity_usdt : null,
          "引擎二現貨筆數": sum.engine2 ? sum.engine2.spot_count : null,
          "引擎二套利筆數": sum.engine2 ? sum.engine2.carry_count : null,
        },
        engine2_carry: (site.positions && site.positions.engine2_carry) || [],
        okx_swap_positions: swapPos.map((p) => ({
          inst_id: p.inst_id,
          coin: p.coin,
          pos_side: p.pos_side,
          avg_px: p.avg_px,
          mark_px: p.mark_px,
          last_px: p.last_px,
          upl: p.upl,
        })),
        source: "data/positions.json + data/okx_snapshot/positions_view.json",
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
        "https://www.okx.com/api/v5/market/tickers?instType=SWAP",
        "https://www.okx.com/api/v5/public/funding-rate",
        "https://www.okx.com/api/v5/public/open-interest",
      ],
    });
    pack.query_context = {
      question: question || "",
      intents: detected.intents,
      mentioned_symbols: detected.symbols,
      inherited_from_prev_turn: detected.inheritedFromPrev,
    };
    return pack;
  }

  async function callOneModel(entry, apiKey, messages, hooks) {
    const fetchImpl = (hooks && hooks.fetchImpl) || fetch;
    const timeoutMs = Number(entry.firstResponseMs) > 0
      ? Math.min(Number(entry.timeoutMs) || 30000, Number(hooks && hooks.timeoutMs) > 0 ? Number(hooks.timeoutMs) : 30000)
      : ((hooks && hooks.timeoutMs) || entry.timeoutMs || MODEL_TIMEOUT_MS);
    try {
      const headers = {
        "Content-Type": "application/json",
        Authorization: "Bearer " + apiKey,
      };
      const isOpenRouter = String(entry.url || "").includes("openrouter.ai");
      if (isOpenRouter) {
        headers["HTTP-Referer"] =
          typeof window !== "undefined" && window.location && window.location.origin && window.location.origin.startsWith("http")
            ? window.location.origin + (window.location.pathname || "/")
            : "https://diabetepanda.github.io/okx-demo-trader/";
        headers["X-Title"] = "OKX Demo Trader AI Q&A";
      }
      const body = { model: entry.model, messages: messages, temperature: 0.2 };
      if (isOpenRouter || entry.stream) body.stream = true;
      const text = await askReadModelResponse(null, {
        corsSkip: Boolean(entry.corsSkip),
      fallbackNonStream: Boolean(entry.stream),
        timeoutMs: timeoutMs,
        firstResponseMs: Number(entry.firstResponseMs) > 0 ? Number(entry.firstResponseMs) : (hooks && hooks.firstResponseMs),
        onDelta: hooks && hooks.onDelta,
        onActivity: hooks && hooks.onActivity,
      }, fetchImpl, entry.url, {
        method: "POST",
        headers: headers,
        body: JSON.stringify(body),
      });
      return { ok: true, text: String(text), model: entry };
    } catch (err) {
      const msg = String(err && err.message ? err.message : err);
      const cors = /Failed to fetch|NetworkError|CORS|abort|備援模型逾時/i.test(msg);
      const base = { ok: false, status: err && err.status ? err.status : null, dailyLimit: Boolean(err && err.dailyLimit) };
      if (entry.corsSkip && cors) {
        return Object.assign(base, { reason: "CORS 失敗，1 秒內跳過：" + msg, cors: true });
      }
      return Object.assign(base, { reason: cors ? "CORS 或逾時或網路失敗：" + msg : msg });
    }
  }

  async function callModelsWithFallback(messages, config, hooks) {
    const keys = readConfig(config);
    const attempts = [];
    let dailyExhausted = false;
    for (const entry of MODEL_CHAIN) {
      const apiKey = keys[entry.keyField];
      if (!apiKey) {
        attempts.push({ id: entry.id, skipped: true, reason: "金鑰未設定" });
        continue;
      }
      if (dailyExhausted && entry.keyField === "OPENROUTER_API_KEY") continue;
      const result = await callOneModel(entry, apiKey, messages, hooks);
      attempts.push({
        id: entry.id, skipped: false, ok: result.ok, reason: result.reason || null,
        status: result.status || null, dailyLimit: Boolean(result.dailyLimit),
      });
      if (result.ok) return { ok: true, text: result.text, model: entry, attempts };
      if (entry.keyField === "OPENROUTER_API_KEY" && Number(result.status) === 429 && result.dailyLimit) dailyExhausted = true;
      if (hooks && typeof hooks.onDelta === "function") {
        try { hooks.onDelta(""); } catch (_) {}
      }
    }
    return { ok: false, attempts };
  }

  function formatInlineMarkdown(escapedHtml) {
    return escapedHtml
      .replace(/\*\*([^\n*]+?)\*\*/g, "<strong>$1</strong>")
      .replace(/(^|[^*])\*([^*\n]+)\*(?!\*)/g, "$1<em>$2</em>")
      .replace(/`([^`\n]+)`/g, "<code>$1</code>");
  }

  function formatAiHtmlWithChecks(text, missing, factPack) {
    text = String(text || "");
    if (factPack !== undefined) {
      text = askTranslateFields(text, factPack);
      missing = checkAnswerNumbers(text, factPack).missing;
    } else {
      const translated = askTranslateFields(text, null);
      if (translated !== text) {
        text = translated;
      }
    }
    const highlighted = highlightMissingPrices(text, missing);
    const lines = highlighted.split(/<br>|\r?\n/);
    const blocks = [];
    let listItems = [];
    let listTag = "ul";
    let tableRows = [];
    const flushList = () => {
      if (listItems.length) {
        blocks.push("<" + listTag + ">" + listItems.join("") + "</" + listTag + ">");
        listItems = [];
      }
    };
    const flushTable = () => {
      if (!tableRows.length) return;
      const rows = tableRows.filter((r) => !/^[\s|:-]+$/.test(r));
      const html = rows.map((r, i) => {
        const cells = r.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());
        const tag = i === 0 ? "th" : "td";
        return "<tr>" + cells.map((c) => "<" + tag + ">" + formatInlineMarkdown(c) + "</" + tag + ">").join("") + "</tr>";
      }).join("");
      blocks.push('<div class="ask-table-wrap"><table class="ask-md-table">' + html + "</table></div>");
      tableRows = [];
    };
    for (const line of lines) {
      const trimmed = line.trim();
      if (!trimmed) { flushList(); flushTable(); continue; }
      if (/^\|.*\|$/.test(trimmed)) { flushList(); tableRows.push(trimmed); continue; }
      flushTable();
      if (/^```/.test(trimmed)) continue;
      const heading = trimmed.match(/^#{1,6}\s+(.*)$/);
      if (heading) { flushList(); blocks.push('<p class="ask-md-h">' + formatInlineMarkdown(heading[1]) + "</p>"); continue; }
      const bullet = trimmed.match(/^[-*•]\s+(.*)$/);
      const numbered = trimmed.match(/^\d+[.)]\s+(.*)$/);
      if (bullet || numbered) {
        const tag = bullet ? "ul" : "ol";
        if (listItems.length && listTag !== tag) flushList();
        listTag = tag;
        listItems.push("<li>" + formatInlineMarkdown((bullet || numbered)[1]) + "</li>");
      } else {
        flushList();
        blocks.push("<p>" + formatInlineMarkdown(trimmed) + "</p>");
      }
    }
    flushList();
    flushTable();
    return blocks.join("") || highlighted;
  }

  function formatTriggerValuesReadable(tv) {
    if (!tv || typeof tv !== "object") return "<p>" + escapeHtml(String(tv ?? "無")) + "</p>";
    const labels = {
      last_rebal_date: "上次調倉日",
      last_rebal_tpe: "上次調倉時間",
      next_rebalance_tpe: "下次調倉時間",
      long_count: "多單檔數",
      short_count: "空單檔數",
      week_leverage: "槓桿倍數",
      n_candidates: "候選幣數",
      k_selected_long: "做多選幣數",
      k_selected_short: "做空選幣數",
      rule: "規則",
      close: "收盤價",
      prev20_high: "前 20 根最高",
      prev20_low: "前 20 根最低",
      volume: "成交量",
      prev20_avg_volume: "前 20 根均量",
      kline_close_time_taipei: "K 線收盤時間",
    };
    const rows = Object.keys(tv)
      .filter((k) => tv[k] != null && tv[k] !== "")
      .map((k) => {
        const val = typeof tv[k] === "object" ? JSON.stringify(tv[k]) : String(tv[k]);
        return "<dt>" + escapeHtml(labels[k] || k) + "</dt><dd>" + escapeHtml(val) + "</dd>";
      });
    return rows.length ? '<dl class="ask-kv-list">' + rows.join("") + "</dl>" : "";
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
          (okxKnownLevel(s.stop_loss) ? "<div><span>停損</span><strong>" + escapeHtml(s.stop_loss) + "</strong></div>" : "") +
          (okxKnownLevel(s.take_profit) ? "<div><span>停利</span><strong>" + escapeHtml(s.take_profit) + "</strong></div>" : "") +
          "<div><span>資料時間</span><strong>" + escapeHtml(s.data_time) + "</strong></div>" +
          "</div>" +
          "<p>觸發條件：" + escapeHtml(s.trigger) + "</p>" +
          formatTriggerValuesReadable(s.trigger_values) +
          '<p class="ask-src">資料來源：' + escapeHtml(s.source) + "</p>" +
          (s.next_action ? "<p>" + escapeHtml(s.next_action) + "</p>" : "") +
          (s.note ? '<p class="ask-note">' + escapeHtml(s.note) + "</p>" : "") +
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
      const h4 = (m.intervals && m.intervals["4h"]) || {};
      rows.push(
        '<article class="ask-signal-card">' +
          "<h4>" + escapeHtml(sym) + "</h4>" +
          "<p>最新價 <strong>" + escapeHtml(m.last_price) + "</strong>｜24 小時漲跌幅 <strong>" + escapeHtml(m.change_pct_24h) + "%</strong></p>" +
          "<p>4 小時趨勢：" + escapeHtml(h4.close_vs_sma20 || "--") + "｜日線最近收盤 " + escapeHtml(d1.last_close) + "（SMA20 " + escapeHtml(d1.sma20) + "｜SMA50 " + escapeHtml(d1.sma50) + "）</p>" +
          '<p class="ask-src">來源：' + escapeHtml(m.source_ticker) + "｜" + escapeHtml(m.data_time) + "</p>" +
          "</article>"
      );
    });
    return rows.join("");
  }

  function renderFocusedSignalsHtml(factPack, detected) {
    const cards = [];
    const syms = (detected && detected.symbols && detected.symbols.length) ? detected.symbols : [];
    const intents = (detected && detected.intents) || ["general"];

    if (syms.length) {
      syms.forEach((sym) => {
        const m = ((factPack.market && factPack.market.binance) || {})[sym];
        const okxInst = sym.replace(/USDT$/, "") + "-USDT-SWAP";
        const okxM = ((factPack.market && factPack.market.okx) || {})[okxInst];
        const sig = (factPack.strategy_signals || []).find((s) => s.product === sym);
        if (!m || m.error) {
          cards.push('<div class="ask-focus-card"><strong>' + escapeHtml(sym) + "</strong><br>行情讀取失敗：" + escapeHtml((m && m.error) || "查無此交易對") + "</div>");
          return;
        }
        const i15 = (m.intervals && m.intervals["15m"]) || {};
        const i1h = (m.intervals && m.intervals["1h"]) || {};
        const i4h = (m.intervals && m.intervals["4h"]) || {};
        const i1d = (m.intervals && m.intervals["1d"]) || {};
        const derivStr = okxM
          ? "<br>OKX 資金費率 <strong>" + escapeHtml(okxM.funding_rate ?? "無") + "</strong>（下次結算 " + escapeHtml(okxM.funding_time_taipei || okxM.next_funding_time_taipei || "--") + "）" +
            "<br>OKX 未平倉量（OI）：<strong>" + escapeHtml(okxM.open_interest_ccy ?? "無") + "</strong>（約 <strong>$" + escapeHtml(okxM.open_interest_usd ?? "無") + "</strong>）" +
            '<br><span class="ask-src">來源：OKX public/funding-rate &amp; open-interest（' + escapeHtml(okxM.open_interest_ts_taipei || okxM.funding_ts_taipei || okxM.data_time || "--") + "）</span>"
          : "";
        const sigStr = sig ? "15m 突破訊號：" + (sig.has_signal ? "有（" + sig.direction + "）" : "無") : "";
        cards.push(
          '<div class="ask-focus-card"><strong>' + escapeHtml(sym) + " 即時行情</strong>（" + escapeHtml(m.data_time) + "）<br>" +
          "最新價 <strong>" + escapeHtml(m.last_price) + "</strong>｜24h 漲跌 <strong>" + escapeHtml(m.change_pct_24h) + "%</strong><br>" +
          "趨勢：15m " + escapeHtml(i15.close_vs_sma20 || "--") + " · 1h " + escapeHtml(i1h.close_vs_sma20 || "--") + " · 4h " + escapeHtml(i4h.close_vs_sma20 || "--") + " · 日線 " + escapeHtml(i1d.close_vs_sma20 || "--") +
          (sigStr ? "<br>" + escapeHtml(sigStr) : "") +
          derivStr +
          "</div>"
        );
      });
    }

    if (intents.includes("positions") || !syms.length) {
      const acct = (factPack.positions && factPack.positions.account_summary) || {};
      const recon = factPack.reconciliation || {};
      cards.push(
        '<div class="ask-focus-card"><strong>OKX 模擬盤帳戶快照</strong>（' + escapeHtml(acct.balance_u_time_tpe || recon.checked_at_tpe || "--") + "）<br>" +
        "總淨值 <strong>$" + escapeHtml(acct.total_equity_usdt) + "</strong>｜可用餘額 $" + escapeHtml(acct.avail_bal_usdt) + "<br>" +
        "總損益 <strong>" + escapeHtml(acct.total_pnl_usdt) + "</strong>（已實現 " + escapeHtml(acct.realized_pnl_usdt) + " / 未實現 " + escapeHtml(acct.unrealized_pnl_usdt) + "）<br>" +
        "持倉數：" + escapeHtml(acct.open_positions_count) + " 筆｜對帳：" + escapeHtml(recon.status) + "（差異 " + escapeHtml(recon.inconsistency_count) + "）" +
        "</div>"
      );
    }

    if (intents.includes("backtest")) {
      const items = (factPack.research && (factPack.research.items || factPack.research.strategies)) || [];
      cards.push(
        '<div class="ask-focus-card"><strong>已載入回測研究結論</strong><br>' +
        "共 " + items.length + " 筆已核對策略結論（來源：ask_research_summary.json），AI 將直接依原檔數字回答。</div>"
      );
    }

    return '<div class="ask-focus-grid">' + cards.join("") + "</div>";
  }


  function slimFactPackForModel(factPack) {
    const copy = JSON.parse(JSON.stringify(factPack || {}));
    const binance = copy.market && copy.market.binance;
    if (binance) {
      Object.keys(binance).forEach((sym) => {
        const iv = binance[sym] && binance[sym].intervals;
        if (!iv) return;
        Object.keys(iv).forEach((k) => {
          if (iv[k] && typeof iv[k] === 'object') delete iv[k].raw;
        });
      });
    }

    if (copy.positions && typeof copy.positions === "object") {
      const pos = copy.positions;
      pos["持倉統計說明"] = "整個帳戶的合約持倉總數以 account_summary.open_positions_count 與 okx_swap_positions 為準。engine1 與 engine2_carry 是兩個引擎各自的紀錄，同一商品可能同時出現在兩個引擎，不可相加當成總數，也不要把兩者拆成互不重複的明細。不要自行加總損益；資料沒有合計數字就不要列合計。";
      if (Array.isArray(pos.engine1) && Array.isArray(pos.engine2_carry)) {
        const e1 = new Set(pos.engine1.map((x) => x && x.inst_id).filter(Boolean));
        pos["兩個引擎重疊的商品"] = [...new Set(pos.engine2_carry.map((x) => x && x.swap_id).filter((x) => x && e1.has(x)))];
      }
    }
    const compact = (v) => {
      if (Array.isArray(v)) return v.map(compact);
      if (!v || typeof v !== "object") return v;
      const out = {};
      Object.keys(v).forEach((k) => {
        if (k === "source" || k === "sources" || k === "source_files" || /^source_/.test(k) || /_source$/.test(k) ||
            k === "formulas" || /^formula_/.test(k) || /_formula$/.test(k) ||
            k === "openTime" || k === "closeTime") return;
        out[k] = compact(v[k]);
      });
      return out;
    };
    const ranking = askBacktestRanking(copy.research);
    if (copy.research) copy.research = askCleanResearch(copy.research);
    copy["回答用資料"] = askBuildAnswerFacts(copy);
    if (ranking) copy["回答用資料"] = Object.assign({ "回測排名（直接引用第一名）": ranking }, copy["回答用資料"]);
    return askLabelMovingAverages(compact(copy));
  }

  function buildMessagesForTurn(question, factPack, historyTurns) {
    const msgs = [{ role: "system", content: SYSTEM_PROMPT }];
    const recent = (Array.isArray(historyTurns) ? historyTurns : [])
      .filter((t) => t && t.question && t.aiText && !t.keysMissing && !t.unrelated && !t.fallback)
      .slice(-MAX_HISTORY_TURNS);
    recent.forEach((t) => {
      msgs.push({ role: "user", content: t.question });
      msgs.push({ role: "assistant", content: t.aiText });
    });
    const qc = (factPack && factPack.query_context) || {};
    msgs.push({
      role: "user",
      content: [
        "問題：" + question,
        "偵測意圖：" + ((qc.intents || []).join("、") || "general"),
        "相關幣種：" + ((qc.mentioned_symbols || []).join("、") || "未指定（預設核心幣種）"),
        "",
        "最新事實包（所有數字請以此為準）：",
        JSON.stringify(slimFactPackForModel(factPack)),
      ].join("\n"),
    });
    return msgs;
  }

  async function handleAsk(question, hooks) {
    const q = String(question || "").trim();
    if (!q) return { ok: false, error: "請先輸入問題。" };
    if (q.length > MAX_QUESTION_CHARS) return { ok: false, error: "每題最多 500 字。" };
    const storage = (hooks && hooks.storage) || (typeof localStorage !== "undefined" ? localStorage : memoryStorage());
    const now = nowMs(hooks);
    const limited = recordQuestion(storage, now);
    if (!limited.ok) return { ok: false, error: limited.reason };

    const prevSymbols = (hooks && hooks.prevSymbols) || lastMentionedSymbols;
    const detected = detectIntentAndSymbols(q, prevSymbols);
    const factPack = (hooks && hooks.factPack) || (await buildLiveFactPack(q, Object.assign({}, hooks, { detected, prevSymbols })));
    const unrelated = isUnrelatedQuestion(q);
    const config = (hooks && hooks.config) || (typeof window !== "undefined" ? window.OKX_ASK_CONFIG : {});
    const configured = keysConfigured(config);

    const result = {
      ok: true,
      id: "turn-" + now + "-" + (conversationTurns.length + 1),
      question: q,
      detected,
      timestampTaipei: factPack.generated_at_taipei || taipeiStamp(now),
      factPack,
      focusedHtml: renderFocusedSignalsHtml(factPack, detected),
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
      result.aiHtml = "<p>" + escapeHtml(result.aiText) + "</p>";
      result.modelName = "未呼叫模型";
      return result;
    }

    if (!configured) {
      result.aiText = "金鑰未設定，AI 判斷尚未啟用。下方可展開查看即時抓取的最新 OKX 模擬盤持倉、行情與程式計算訊號；待金鑰填入後即可啟用 AI 綜合判斷。";
      result.aiHtml = "<p>" + escapeHtml(result.aiText) + "</p>";
      result.modelName = "金鑰未設定";
      return result;
    }

    const history = (hooks && Array.isArray(hooks.history)) ? hooks.history : conversationTurns;
    const messages = buildMessagesForTurn(q, factPack, history);
    const llm = await callModelsWithFallback(messages, config, hooks);
    result.attempts = llm.attempts;
    if (!llm.ok) {
      result.fallback = true;
      result.modelName = "全部模型皆失敗（已降級條列）";
      const limitMessage = askRateLimitMessage(llm.attempts);
      result.aiText = fallbackListing(factPack);
      if (limitMessage) {
        result.aiText = limitMessage + result.aiText.slice(result.aiText.indexOf("\n"));
        result.modelName = "AI 暫時受限流（已改列程式資料）";
      }
      result.aiHtml = "<p>" + escapeHtml(result.aiText).replace(/\n/g, "<br>") + "</p>";
      return result;
    }
    result.modelName = llm.model.name + " / " + llm.model.model;
    result.aiText = askTranslateFields(llm.text, factPack);
    result.aiText = askEnsureBacktestOpening(q, result.aiText, factPack);
    const checked = checkAnswerNumbers(result.aiText, factPack);
    result.numberCheck = checked;
    result.aiHtml = formatAiHtmlWithChecks(result.aiText, checked.missing, factPack);
    return result;
  }

  function setStatus(text) {
    const el = document.getElementById("ask-status");
    if (el) el.textContent = text;
  }

  function renderConversationThread() {
    const box = document.getElementById("ask-answer");
    if (!box) return;
    if (!conversationTurns.length) {
      box.innerHTML =
        '<div class="ask-empty-state"><strong>開始提問，像一般聊天一樣</strong>' +
        "<p>可以直接問「現在能不能開 BTC 多單？」「DOGE 怎麼看？」「我目前持倉賺多少？」「哪個策略回測最好？」，接著還可以直接追問「那止損放哪？」。</p></div>";
      return;
    }

    box.innerHTML = conversationTurns
      .map((turn, idx) => {
        const isLatest = idx === conversationTurns.length - 1;
        const recon = (turn.factPack && turn.factPack.reconciliation) || {};
        const badgeCls = turn.keysMissing || turn.fallback || turn.unrelated ? "ask-ai-badge ask-ai-badge-muted" : "ask-ai-badge";
        return (
          '<div class="ask-turn" data-turn-id="' + escapeHtml(turn.id) + '">' +
            '<div class="ask-msg-user">' +
              "<div>" + escapeHtml(turn.question) + "</div>" +
              '<div class="ask-msg-meta">' + escapeHtml(turn.timestampTaipei) + "</div>" +
            "</div>" +
            '<div class="ask-msg-ai">' +
              '<div class="ask-ai-head"><strong>OKX 模擬盤助手</strong><span class="' + badgeCls + '">' + escapeHtml(turn.modelName || "無") + "</span></div>" +
              '<section class="ask-block" id="' + (isLatest ? "ask-ai-block" : "ask-ai-block-" + idx) + '">' +
                '<div class="ask-ai-text">' + (turn.aiHtml || "") + "</div>" +
              "</section>" +
              '<details class="ask-details" id="' + (isLatest ? "ask-signals-block" : "ask-signals-block-" + idx) + '">' +
                "<summary>本輪程式計算的策略訊號與即時數據（不經 AI，對帳：" + escapeHtml(recon.status) + "）</summary>" +
                turn.focusedHtml +
                '<details class="ask-details"><summary>展開完整策略訊號與行情明細</summary>' +
                  turn.signalsHtml +
                  "<h4>行情數據</h4>" +
                  turn.marketHtml +
                "</details>" +
              "</details>" +
              '<details class="ask-details"><summary>事實包原文與依據清單（' + ((turn.factPack && turn.factPack.sources) || []).length + ' 項）</summary><pre class="ask-pre">' +
                escapeHtml(JSON.stringify(turn.factPack, null, 2)) +
              "</pre></details>" +
              '<p class="ask-disclaimer">' + escapeHtml(DISCLAIMER) + "</p>" +
            "</div>" +
          "</div>"
        );
      })
      .join("");
  }

  function showPendingTurn(question) {
    var box = document.getElementById("ask-answer");
    if (!box) return;
    removePendingTurn();
    if (!conversationTurns.length) box.innerHTML = "";
    var wrap = document.createElement("div");
    wrap.className = "ask-turn ask-turn-pending";
    wrap.id = "ask-pending-turn";
    wrap.innerHTML = '<div class="ask-msg-user"><div>' + escapeHtml(question) + '</div></div>' +
      '<div class="ask-msg-ai"><div class="ask-ai-head"><strong>OKX 模擬盤助手</strong></div>' +
      '<p class="ask-typing"><span></span><span></span><span></span> 正在抓取即時數據並整理回答…</p></div>';
    box.appendChild(wrap);
    if (typeof wrap.scrollIntoView === "function") wrap.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  function removePendingTurn() {
    var el = document.getElementById("ask-pending-turn");
    if (el && el.parentNode) el.parentNode.removeChild(el);
  }

  function clearConversation() {
    askConversationEpoch += 1;
    conversationTurns = [];
    lastMentionedSymbols = [];
    renderConversationThread();
    setStatus("已開始新對話。");
    const fold = document.getElementById("ask-overview-fold");
    if (fold) fold.open = false;
  }

  function getConversationHistory() {
    return conversationTurns.slice();
  }

  function renderAnswer(result) {
    if (!result.ok) {
      setStatus(result.error);
      return;
    }
    if (result.detected && result.detected.symbols && result.detected.symbols.length) {
      lastMentionedSymbols = result.detected.symbols.slice();
    }
    conversationTurns.push(result);
    const fold = document.getElementById("ask-overview-fold");
    if (fold) fold.open = false;
    renderConversationThread();
    const el = document.querySelector('[data-turn-id="' + result.id + '"]');
    if (el && typeof el.scrollIntoView === "function") {
      el.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  }

  function okxKnownLevel(v) {
    if (v == null || v === "") return false;
    var s = String(v).trim();
    return !!s && !/資料未提供|無訊號故無|缺值|網頁無此資料|^無$|^--$|^null$/.test(s);
  }

  function renderCompactOverviewHtml(factPack) {
    var acct = (factPack.positions && factPack.positions.account_summary) || {};
    var recon = factPack.reconciliation || {};
    var html = '<div class="ask-ov-list">';
    html += '<div class="ask-ov-row"><div class="ask-ov-main"><strong>OKX 模擬盤帳戶</strong><span>淨值 $' + escapeHtml(acct.total_equity_usdt) + '</span></div>' +
      '<div class="ask-ov-sub">總損益 ' + escapeHtml(acct.total_pnl_usdt) + '（已實現 ' + escapeHtml(acct.realized_pnl_usdt) + ' / 未實現 ' + escapeHtml(acct.unrealized_pnl_usdt) + '）｜可用 $' + escapeHtml(acct.avail_bal_usdt) + '</div>' +
      '<div class="ask-ov-sub">持倉 ' + escapeHtml(acct.open_positions_count) + ' 筆｜對帳 ' + escapeHtml(recon.status) + '（差異 ' + escapeHtml(recon.inconsistency_count) + '）｜' + escapeHtml(acct.balance_u_time_tpe || recon.checked_at_tpe || '') + '</div></div>';
    (factPack.strategy_signals || []).forEach(function (s) {
      if (s.strategy === '對帳狀態' || String(s.strategy || '').indexOf('持倉') >= 0) return;
      var bits = [];
      if (s.direction && s.direction !== '無') bits.push(escapeHtml(s.direction));
      if (s.product && s.product !== '無') bits.push(escapeHtml(s.product));
      if (okxKnownLevel(s.stop_loss) && s.stop_loss !== '不適用') bits.push('停損 ' + escapeHtml(s.stop_loss));
      if (okxKnownLevel(s.take_profit) && s.take_profit !== '不適用') bits.push('停利 ' + escapeHtml(s.take_profit));
      html += '<div class="ask-ov-row ask-ov-row-sm"><div class="ask-ov-main"><strong>' + escapeHtml(s.strategy) + '</strong>' +
        '<span class="ask-pill ' + (s.has_signal ? 'ask-pill-yes' : 'ask-pill-no') + '">' + (s.has_signal ? '有訊號' : '無訊號') + '</span></div>' +
        (bits.length ? '<div class="ask-ov-sub">' + bits.join('｜') + '</div>' : '') + '</div>';
    });
    html += '</div>';
    var binance = (factPack.market && factPack.market.binance) || {};
    var chips = Object.keys(binance).map(function (sym) {
      var m = binance[sym];
      if (m.error) return '<div class="ask-ov-chip"><strong>' + escapeHtml(sym) + '</strong><span>行情讀取失敗</span></div>';
      var okxM = ((factPack.market && factPack.market.okx) || {})[sym.replace(/USDT$/, '') + '-USDT-SWAP'] || {};
      var cls = Number(m.change_pct_24h) > 0 ? 'ask-up' : Number(m.change_pct_24h) < 0 ? 'ask-down' : '';
      return '<div class="ask-ov-chip"><strong>' + escapeHtml(sym.replace(/USDT$/, '')) + '</strong><span>' + escapeHtml(m.last_price) + '</span><span class="' + cls + '">' + escapeHtml(m.change_pct_24h) + '%</span>' +
        (okxM.funding_rate != null ? '<span class="ask-ov-fund">資金費率 ' + escapeHtml(okxM.funding_rate) + '</span>' : '') + '</div>';
    }).join('');
    if (chips) html += '<h3 class="ask-ov-h">當下行情（最新價｜24h 漲跌）</h3><div class="ask-ov-chips">' + chips + '</div>';
    html += '<details class="ask-details ask-ov-detail"><summary>展開完整明細（觸發條件、核心行情）</summary>' +
      renderSignalsHtml(factPack.strategy_signals) + '<h4>核心行情</h4>' + renderMarketHtml(factPack.market) + '</details>';
    return html;
  }

  async function previewSignals() {
    setStatus("正在載入 OKX 模擬盤持倉、策略訊號與行情...");
    const liveBox = document.getElementById("ask-live-signals");
    try {
      const factPack = await buildLiveFactPack("（預覽）", window.OKX_ASK_TEST || {});
      const recon = factPack.reconciliation || {};
      if (liveBox) {
        liveBox.innerHTML = renderCompactOverviewHtml(factPack);
      }
      const pending = document.getElementById("ask-pending-turn");
      renderConversationThread();
      if (pending) {
        const answer = document.getElementById("ask-answer");
        if (answer) {
          if (!conversationTurns.length) answer.innerHTML = "";
          answer.appendChild(pending);
        }
      }
      setStatus(keysConfigured() ? "即時數據已更新（" + factPack.generated_at_taipei + "）" : "金鑰未設定，AI 判斷尚未啟用（即時數據已更新）");
    } catch (err) {
      if (liveBox) liveBox.innerHTML = '<p class="ask-error">載入失敗：' + escapeHtml(err && err.message ? err.message : err) + "</p>";
      setStatus("載入失敗：" + (err && err.message ? err.message : err));
    }
  }

  function bindAskUi() {
    const form = document.getElementById("ask-form");
    const input = document.getElementById("ask-input");
    const submitBtn = document.getElementById("ask-submit");
    if (!form || !input || form.dataset.bound === "1") return;
    form.dataset.bound = "1";

    let submitting = false;
    const doSubmit = async () => {
      if (submitting) return;
      const q = input.value;
      if (!String(q || "").trim()) {
        setStatus("請先輸入問題。");
        return;
      }
      submitting = true;
      const epoch = askConversationEpoch;
      if (submitBtn) submitBtn.disabled = true;
      setStatus("正在即時抓取 OKX 模擬盤數據與行情並計算訊號...");
      showPendingTurn(q);
      try {
        const result = await handleAsk(q, Object.assign({}, window.OKX_ASK_TEST || {}, { onDelta: askUpdatePending, onActivity: askPendingActivity }));
        if (epoch !== askConversationEpoch) {
          return;
        } else if (result.ok) {
          renderAnswer(result);
          input.value = "";
          setStatus("回答完成（" + result.timestampTaipei + "）");
        } else {
          setStatus(result.error);
        }
      } catch (err) {
        if (epoch !== askConversationEpoch) return;
        removePendingTurn();
        if (!conversationTurns.length) renderConversationThread();
        setStatus("提問失敗：" + (err && err.message ? err.message : err));
      } finally {
        submitting = false;
        if (submitBtn) submitBtn.disabled = false;
      }
    };

    form.addEventListener("submit", (ev) => {
      ev.preventDefault();
      doSubmit();
    });

    input.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter" && !ev.shiftKey && !ev.isComposing) {
        ev.preventDefault();
        doSubmit();
      }
    });

    document.querySelectorAll("[data-ask-example]").forEach((btn) => {
      btn.addEventListener("click", () => {
        input.value = btn.getAttribute("data-ask-example") || "";
        doSubmit();
      });
    });

    const newChatBtn = document.getElementById("ask-new-chat");
    if (newChatBtn) newChatBtn.addEventListener("click", clearConversation);

    const refreshBtn = document.getElementById("ask-refresh-btn");
    if (refreshBtn) refreshBtn.addEventListener("click", previewSignals);

    renderConversationThread();
  }

  function mount() {
    if (typeof document === "undefined") return;
    bindAskUi();
    const keyBanner = document.getElementById("ask-key-banner");
    if (keyBanner) {
      keyBanner.hidden = keysConfigured();
    }
    const tabBtn = document.querySelector('.tab-btn[data-tab="ask"]');
    if (location.hash === "#ask" || location.hash === "#/ask") {
      if (tabBtn) tabBtn.click();
      const panel = document.getElementById("panel-ask");
      if (panel && panel.scrollIntoView) setTimeout(() => panel.scrollIntoView({ behavior: "smooth", block: "start" }), 300);
    }
    if (tabBtn) {
      tabBtn.addEventListener("click", () => {
        const panel = document.getElementById("panel-ask") || tabBtn;
        if (panel && panel.scrollIntoView) panel.scrollIntoView({ behavior: "smooth", block: "start" });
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
    detectIntentAndSymbols,
    buildMessagesForTurn,
    clearConversation,
    getConversationHistory,
    buildFactPack,
    fallbackListing,
    loadSiteData,
    loadMarketData,
    buildLiveFactPack,
    callOneModel,
    askTranslateFields,
    askRateLimitMessage,
    formatAiHtmlWithChecks,
    callModelsWithFallback,
    handleAsk,
    renderSignalsHtml,
    mount,
    previewSignals,
  };
});
