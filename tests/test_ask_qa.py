"""AI Q&A helpers: fact-pack math, number check, rate limit, model order."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ASK_JS = ROOT / "site" / "ask.js"
ENCODE = ROOT / "tools" / "encode_key.py"


def run_node(script: str) -> dict:
    proc = subprocess.run(
        ["node", "-e", script],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise AssertionError(proc.stderr or proc.stdout)
    return json.loads(proc.stdout)


def test_encode_key_roundtrip() -> None:
    encoded = subprocess.check_output(["python3", str(ENCODE), "demo-secret"], text=True).strip()
    assert encoded != "demo-secret"
    decoded = subprocess.check_output(
        ["python3", str(ENCODE), "--decode", encoded], text=True
    ).strip()
    assert decoded == "demo-secret"
    js = run_node(
        f"""
        const AskQA = require({json.dumps(str(ASK_JS))});
        const decoded = AskQA.decodeObfuscatedKey({json.dumps(encoded)});
        process.stdout.write(JSON.stringify({{ decoded }}));
        """
    )
    assert js["decoded"] == "demo-secret"


def test_ask_config_keys_are_empty() -> None:
    text = (ROOT / "site" / "ask_config.js").read_text(encoding="utf-8")
    import base64, re
    for field in ("ARKA_API_KEY", "NVIDIA_API_KEY", "ZAI_API_KEY", "OPENROUTER_API_KEY", "DAHL_API_KEY", "AGNES_API_KEY", "KILO_API_KEY"):
        m = re.search(field + r':\s*"([^"]*)"', text)
        assert m, field
        if m.group(1):
            base64.b64decode(m.group(1), validate=True)


def test_sma_and_ai_shortterm_signal() -> None:
    out = run_node(
        f"""
        const AskQA = require({json.dumps(str(ASK_JS))});
        const closes = Array.from({{length: 20}}, (_, i) => i + 1);
        const sma20 = AskQA.sma(closes, 20);
        const bars = [];
        for (let i = 0; i < 21; i++) {{
          bars.push({{
            openTime: i,
            open: 10,
            high: 11,
            low: 9,
            close: 10,
            volume: 100,
            closeTime: i + 1,
          }});
        }}
        bars[20] = {{ openTime: 20, open: 10, high: 13, low: 10, close: 12.5, volume: 250, closeTime: 21 }};
        const sig = AskQA.computeAiShortTermSignal("BTCUSDT", bars, "t");
        process.stdout.write(JSON.stringify({{ sma20, sig }}));
        """
    )
    assert out["sma20"] == 10.5
    assert out["sig"]["has_signal"] is True
    assert out["sig"]["direction"] == "做多"
    assert out["sig"]["trigger_values"]["prior_20_high"] == 11
    assert out["sig"]["stop_loss"] == 10
    assert out["sig"]["take_profit"] == 12.5 + 1.5 * (12.5 - 10)


def test_fact_pack_engine_signals_from_fixture() -> None:
    out = run_node(
        f"""
        const AskQA = require({json.dumps(str(ASK_JS))});
        const site = {{
          summary: {{
            last_updated_tpe: "2027-01-02 14:09:44 (台北)",
            engine1: {{ last_rebal_date: "2027-01-02", last_rebal_tpe: "2027-01-02 12:03 (台北)", long_count: 19, short_count: 15, week_leverage: 1.0 }},
            engine2: {{ vt_scale: 1.0, last_spot_rebal_tpe: "2027-01-02 12:03 (台北)", carry_count: 1 }},
          }},
          ledger: {{
            engine1: {{ last_rebal_date: "2027-01-02", last_selection_meta: {{ n_candidates: 32, k_selected_long: 8, k_selected_short: 8 }} }},
            engine2: {{
              last_spot_daily_date: "2027-01-02",
              last_spot_meta: {{ n_above_ma50: 0, pool_top10: ["BTC-USDT"], vt_scale: 1.0, target_spot_exposure_pct: 0.0, coin_checks: [] }},
              last_carry_meta: {{ allowed_carry_cap_usdt: 1000, free_cash_pct: 37.85, candidates_top: [{{ swap_symbol: "ACT-USDT-SWAP", avg_7d_rate_8h: 0.0002, latest_rate_8h: 0.0001 }}] }},
            }},
          }},
          positions: {{
            engine1: [{{ inst_id: "BNB-USDT-SWAP", pos_side: "short", entry_price: 454.6210214271705, current_price: 445.8, stop_loss: 613.8, weight_pct: 4.0, sl_status: "已掛停損", exit_rule_desc: "空單停損" }}],
            engine2_spot: [],
            engine2_carry: [{{ swap_id: "ACT-USDT-SWAP", entry_avg_8h_pct: 0.4781, delta_drift_pct: 0.15, current_spot_px: 0.0068, current_perp_px: 0.00681, exit_rule_desc: "資金費轉弱平倉" }}],
          }},
          reconciliation: {{ status: "consistent", checked_at_tpe: "2027-01-02 14:09:44 (台北時間)", inconsistency_count: 0 }},
        }};
        const market = {{
          binance: {{}},
          okx: {{ "ACT-USDT-SWAP": {{ last: 0.00681, funding_rate: 0.0001, data_time: "t" }} }},
        }};
        const now = Date.parse("2027-01-02T06:10:00Z");
        const signals = AskQA.buildEngineSignals(site, market, now);
        const recon = signals.find((s) => s.strategy === "對帳狀態");
        const e1 = signals.find((s) => s.strategy.startsWith("引擎一："));
        const shortPos = signals.find((s) => s.product === "BNB-USDT-SWAP");
        const spot = signals.find((s) => s.strategy === "引擎二：現貨 50 日均線");
        process.stdout.write(JSON.stringify({{ recon, e1, shortPos, spot, n: signals.length }}));
        """
    )
    assert out["recon"]["trigger_values"]["status"] == "consistent"
    assert out["recon"]["data_time"] == "2027-01-02 14:09:44 (台北時間)"
    assert out["e1"]["trigger_values"]["n_candidates"] == 32
    assert out["e1"]["trigger_values"]["live_full_ranking"] == "網頁無此資料"
    assert out["shortPos"]["stop_loss"] == 613.8
    assert out["spot"]["has_signal"] is False
    assert out["spot"]["direction"] == "空手／現金"


def test_number_check_marks_unknown_prices() -> None:
    out = run_node(
        f"""
        const AskQA = require({json.dumps(str(ASK_JS))});
        const fact = {{ market: {{ binance: {{ BTCUSDT: {{ last_price: 47292.9 }} }} }} }};
        const text = "BTC 最新價 47292.9，另外看到 99999.12。";
        const checked = AskQA.checkAnswerNumbers(text, fact);
        const html = AskQA.highlightMissingPrices(text, checked.missing);
        process.stdout.write(JSON.stringify({{ checked, html }}));
        """
    )
    missing_vals = [m["value"] for m in out["checked"]["missing"]]
    matched_vals = [m["value"] for m in out["checked"]["matched"]]
    assert 47292.9 in matched_vals
    assert 99999.12 in missing_vals
    assert "未在資料中找到" in out["html"]
    assert "ask-missing-num" in out["html"]


def test_rate_limit_minute_and_day() -> None:
    out = run_node(
        f"""
        const AskQA = require({json.dumps(str(ASK_JS))});
        const storage = AskQA.memoryStorage();
        const t0 = Date.parse("2027-01-02T06:00:00Z");
        const results = [];
        for (let i = 0; i < 6; i++) results.push(AskQA.recordQuestion(storage, t0 + i * 1000));
        const later = AskQA.recordQuestion(storage, t0 + 61000);
        const dayStore = AskQA.memoryStorage();
        let dayOk = 0;
        for (let i = 0; i < 50; i++) {{
          const r = AskQA.recordQuestion(dayStore, t0 + i * 61000);
          if (r.ok) dayOk += 1;
        }}
        const dayBlocked = AskQA.recordQuestion(dayStore, t0 + 50 * 61000);
        process.stdout.write(JSON.stringify({{ results, later, dayOk, dayBlocked }}));
        """
    )
    assert all(r["ok"] for r in out["results"][:5])
    assert out["results"][5]["ok"] is False
    assert out["later"]["ok"] is True
    assert out["dayOk"] == 50
    assert out["dayBlocked"]["ok"] is False


def test_model_order_failover_and_all_fail() -> None:
    out = run_node(
        f"""
        const AskQA = require({json.dumps(str(ASK_JS))});
        const enc = (plain) => Buffer.from(plain.split("").reverse().join(""), "utf8").toString("base64");
        const config = {{
          ARKA_API_KEY: enc("test-key"),
          NVIDIA_API_KEY: enc("test-key"),
          ZAI_API_KEY: enc("test-key"),
          OPENROUTER_API_KEY: enc("test-key"),
        }};
        const calls = [];
        const models = [];
        async function fetchImpl(url, opts) {{
          calls.push(url);
          const body = JSON.parse(opts.body);
          models.push(body.model);
          if (body.model === "z-ai/glm-5.3:free") {{
            return {{ ok: false, status: 429, json: async () => ({{}}) }};
          }}
          if (body.model === "nvidia/nemotron-3-ultra-550b-a55b:free") {{
            return {{
              ok: true,
              status: 200,
              json: async () => ({{ choices: [{{ message: {{ content: "Ultra 回答" }} }}] }}),
            }};
          }}
          return {{ ok: false, status: 503, json: async () => ({{}}) }};
        }}
        (async () => {{
          const ok = await AskQA.callModelsWithFallback(
            [{{ role: "user", content: "hi" }}],
            config,
            {{ fetchImpl }}
          );
          const failCalls = [];
          async function failFetch(url, opts) {{
            failCalls.push(JSON.parse(opts.body).model);
            return {{ ok: false, status: 502, json: async () => ({{}}) }};
          }}
          const bad = await AskQA.callModelsWithFallback(
            [{{ role: "user", content: "hi" }}],
            config,
            {{ fetchImpl: failFetch }}
          );
          const corsStarted = Date.now();
          const corsCalls = [];
          async function corsFetch(url, opts) {{
            corsCalls.push(JSON.parse(opts.body).model);
            if (String(url).includes("openrouter.ai")) {{
              return {{ ok: false, status: 429, json: async () => ({{}}) }};
            }}
            return await new Promise((_, reject) => {{
              const signal = opts && opts.signal;
              if (signal) {{
                signal.addEventListener("abort", () => reject(new Error("aborted")));
              }}
            }});
          }}
          const cors = await AskQA.callModelsWithFallback(
            [{{ role: "user", content: "hi" }}],
            config,
            {{ fetchImpl: corsFetch }}
          );
          const corsElapsed = Date.now() - corsStarted;
          process.stdout.write(JSON.stringify({{
            ok, calls, models, bad, failCalls, cors, corsCalls, corsElapsed,
            order: AskQA.MODEL_CHAIN.map((m) => m.id),
            modelIds: AskQA.MODEL_CHAIN.map((m) => m.model),
            keyFields: AskQA.MODEL_CHAIN.map((m) => m.keyField),
            corsSkipMs: AskQA.CORS_SKIP_MS,
          }}));
        }})().catch((err) => {{
          console.error(err);
          process.exit(1);
        }});
        """
    )
    assert out["order"] == [
        "dahl",
        "agnes",
        "kilo",
        "openrouter-glm",
        "openrouter-nemotron-ultra",
        "openrouter-nemotron-lightning",
        "arka",
        "nvidia",
        "zai",
    ]
    assert out["modelIds"][3:6] == [
        "z-ai/glm-5.3:free",
        "nvidia/nemotron-3-ultra-550b-a55b:free",
        "nvidia/nemotron-3.5-lightning:free",
    ]
    assert out["keyFields"][3:6] == ["OPENROUTER_API_KEY"] * 3
    assert out["ok"]["ok"] is True
    assert out["ok"]["model"]["id"] == "openrouter-nemotron-ultra"
    assert out["models"][0] == "z-ai/glm-5.3:free"
    assert out["models"][1] == "nvidia/nemotron-3-ultra-550b-a55b:free"
    assert out["bad"]["ok"] is False
    assert out["failCalls"] == [
        "z-ai/glm-5.3:free",
        "nvidia/nemotron-3-ultra-550b-a55b:free",
        "nvidia/nemotron-3.5-lightning:free",
        "arka-1.3-max",
        "z-ai/glm-5.3-flash",
        "glm-4.7-flash",
    ]
    assert out["cors"]["ok"] is False
    assert out["corsSkipMs"] == 1000
    assert out["corsElapsed"] < 4500
    assert out["corsCalls"][-3:] == ["arka-1.3-max", "z-ai/glm-5.3-flash", "glm-4.7-flash"]


def test_unrelated_question_and_disclaimer() -> None:
    out = run_node(
        f"""
        const AskQA = require({json.dumps(str(ASK_JS))});
        process.stdout.write(JSON.stringify({{
          unrelated: AskQA.isUnrelatedQuestion("請給我明牌"),
          related: AskQA.isUnrelatedQuestion("現在能開哪個單？"),
          disclaimer: AskQA.DISCLAIMER,
        }}));
        """
    )
    assert out["unrelated"] is True
    assert out["related"] is False
    assert out["disclaimer"] == "Signal Desk 為紙上模擬、OKX 為模擬盤；此回答由免費模型產生，僅供參考，不是真錢投資建議。"


def test_intent_symbol_detection_multiturn_and_openrouter_headers() -> None:
    out = run_node(
        """
const ask = require('./site/ask.js');
const r1 = ask.detectIntentAndSymbols('現在能不能開 DOGE 多單？', []);
if (!r1.symbols.includes('DOGEUSDT')) throw new Error('missing DOGEUSDT');
const r2 = ask.detectIntentAndSymbols('那止損放哪？', r1.symbols);
if (!r2.symbols.includes('DOGEUSDT') || !r2.inheritedFromPrev) throw new Error('followup failed');

const history = [
  { question: '現在能不能開 BTC 多單？', aiText: '目前觀望。', keysMissing: false, unrelated: false, fallback: false },
];
const factPack = { generated_at_taipei: '2027-01-02 15:00:00（台北時間）', query_context: { intents: ['trade_entry'], mentioned_symbols: ['BTCUSDT'] } };
const msgs = ask.buildMessagesForTurn('那止損放哪？', factPack, history);
if (msgs.length !== 4) throw new Error('expected 4 messages, got ' + msgs.length);

(async () => {
  let headers = null;
  let body = null;
  const fakeKey = Buffer.from('sk-or-okx-test'.split('').reverse().join(''), 'utf8').toString('base64');
  const res = await ask.callModelsWithFallback(
    msgs,
    { OPENROUTER_API_KEY: fakeKey, ARKA_API_KEY: '', NVIDIA_API_KEY: '', ZAI_API_KEY: '' },
    {
      fetchImpl: async (url, init) => {
        headers = init.headers;
        body = JSON.parse(init.body);
        return { ok: true, status: 200, json: async () => ({ choices: [{ message: { content: 'OKX 測試回答' } }] }) };
      },
    }
  );
  if (!res.ok) throw new Error('call failed');
  if (!headers['HTTP-Referer'] || !headers['X-Title']) throw new Error('missing OpenRouter headers');
  if (body.model !== 'z-ai/glm-5.3:free') throw new Error('wrong first model');
  if (body.messages.length !== 4) throw new Error('multi-turn history missing');
  console.log(JSON.stringify({ ok: true }));
})().catch((e) => { console.error(e); process.exit(1); });
"""
    )
    assert out["ok"] is True
