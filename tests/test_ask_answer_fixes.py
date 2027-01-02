"""Mocked checks for OKX Q&A answer fixes. No real model calls."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_answer_fixes_mocked() -> None:
    import subprocess
    script = r"""
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const root = process.argv[1];
const ctx = { console, Date, Intl, setTimeout, clearTimeout, AbortController, TextDecoder, TextEncoder, ReadableStream, Response, Headers };
ctx.window = ctx;
ctx.global = ctx;
ctx.globalThis = ctx;
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(path.join(root, 'site/ask_s2t.js'), 'utf8'), ctx);
vm.runInContext(fs.readFileSync(path.join(root, 'site/ask.js'), 'utf8'), ctx);
const A = ctx.AskQA || ctx.OKXAsk || Object.values(ctx).find(v => v && v.MODEL_CHAIN);
(async () => {
  const assert = require('assert');
  assert.ok(A && A.MODEL_CHAIN, 'api missing ' + Object.keys(ctx).filter(k => ctx[k] && ctx[k].MODEL_CHAIN));
  assert.deepStrictEqual(Array.from(A.MODEL_CHAIN, p => p.id), ['agnes','kilo','dahl','openrouter-glm','openrouter-nemotron-ultra','openrouter-nemotron-lightning','arka','nvidia','zai']);
  const dahl = A.MODEL_CHAIN.find(p => p.id === 'dahl');
  assert.strictEqual(dahl.firstResponseMs, 15000);
  assert.strictEqual(dahl.timeoutMs, 30000);

  const converted = A.askTranslateFields('这个数据对冲，台北時間平台。事实包提到 V2X 和 ag_bt82。', null);
  for (const bad of ['这个','对冲','臺','V2X','ag_bt82','事實包','事实包']) assert.ok(!converted.includes(bad), bad + ' in ' + converted);
  for (const good of ['這個資料','對沖','台北時間','平台','目前資料']) assert.ok(converted.includes(good), good + ' missing in ' + converted);

  const pack = {
    query_context: { intents: ['positions'], mentioned_symbols: ['BTCUSDT'] },
    positions: {
      account_summary: { total_equity_usdt: 68187.89, realized_pnl_usdt: -3690.44, unrealized_pnl_usdt: 1740.63, total_pnl_usdt: -1949.81, open_positions_count: 36, avail_bal_usdt: 1, cash_bal_usdt: 2, balance_u_time_tpe: '2027-01-02 20:48:22' },
      engine_summary: { '引擎一未實現損益': 224.93, '引擎二未實現損益': -362.88 },
      engine1_count: 34,
      engine2_spot_count: 0,
      engine2_carry_count: 5,
      engine1: [
        { inst_id: 'BTC-USDT-SWAP', coin: 'BTC', pos_side: 'short', entry_price: 47047.79902, stop_loss: 63514.53, sl_status: '已掛條件停損 (-35%)' },
        { inst_id: 'ACT-USDT-SWAP', pos_side: 'long', entry_price: 1, stop_loss: null, sl_status: '無硬停損（多單）' },
        { inst_id: 'GRAM-USDT-SWAP', pos_side: 'long', entry_price: 1, stop_loss: null },
        { inst_id: 'HBAR-USDT-SWAP', pos_side: 'long', entry_price: 1, stop_loss: null },
        { inst_id: 'XLM-USDT-SWAP', pos_side: 'long', entry_price: 1, stop_loss: null },
      ],
      engine2_carry: [{ swap_id: 'ACT-USDT-SWAP' }, { swap_id: 'GRAM-USDT-SWAP' }, { swap_id: 'HBAR-USDT-SWAP' }, { swap_id: 'XLM-USDT-SWAP' }, { swap_id: 'OTHER-USDT-SWAP' }],
    },
    market: { binance: { BTCUSDT: { intervals: {
      '1h': { close_vs_sma20: '收盤在 SMA20 之下', close_vs_sma50: '收盤在 SMA50 之上', last_close: 47000, sma20: 47100, sma50: 46000 },
      '4h': { close_vs_sma20: '收盤在 SMA20 之上', close_vs_sma50: '收盤在 SMA50 之上', last_close: 47000, sma20: 46000, sma50: 45000 },
    }}}},
    research: JSON.parse(fs.readFileSync(path.join(root, 'site/ask_research_summary.json'), 'utf8')),
  };
  const msgs = A.buildMessagesForTurn('我的損益？', pack, []);
  const sent = msgs[msgs.length - 1].content;
  const slim = JSON.parse(sent.slice(sent.indexOf('{')));
  const facts = slim['回答用資料'];
  assert.strictEqual(facts['OKX 模擬盤帳戶']['總淨值'], 68187.89);
  assert.strictEqual(facts['OKX 模擬盤帳戶']['整體損益'], -1949.81);
  assert.strictEqual(facts['OKX 模擬盤帳戶']['合約持倉總數'], 36);
  assert.strictEqual(facts['各引擎損益（原始檔數字，不要自行加總）']['引擎一未實現損益'], 224.93);
  assert.strictEqual(facts['各引擎損益（原始檔數字，不要自行加總）']['引擎二未實現損益'], -362.88);
  const counts = facts['持倉筆數（已處理重疊，不要自行相加）'];
  assert.strictEqual(counts['帳戶合約持倉總數'], 36);
  assert.strictEqual(counts['引擎一紀錄筆數'], 34);
  assert.strictEqual(counts['引擎二套利紀錄筆數'], 5);
  assert.deepStrictEqual(Array.from(counts['兩個引擎重疊的商品']).sort(), ['ACT-USDT-SWAP','GRAM-USDT-SWAP','HBAR-USDT-SWAP','XLM-USDT-SWAP']);
  const stops = facts['停損（方向已寫明，直接引用）'].join('\n');
  assert.ok(stops.includes('BTC-USDT-SWAP 空單停損價 63514.53'), stops);
  assert.ok(stops.includes('高於進場價'), stops);
  assert.ok(stops.includes('虧損 35%'), stops);
  assert.ok(stops.includes('價格漲到此價位停損'), stops);
  assert.ok(!stops.includes('低於進場價'), stops);
  const inds = facts['均線位置（已標明週期，不可改寫成別的週期）'].join('\n');
  assert.ok(inds.includes('1 小時線：收盤 vs 1 小時線 20 根均線'), inds);
  assert.ok(inds.includes('4 小時線：收盤 vs 4 小時線 20 根均線'), inds);
  const researchText = JSON.stringify(slim.research);
  for (const bad of ['V2X','v2x','ag_bt81','ag_bt82']) {
    assert.ok(!new RegExp('(^|[^A-Za-z0-9])' + bad + '([^A-Za-z0-9]|$)').test(researchText), bad + ' still in research');
  }
  assert.ok(A.SYSTEM_PROMPT.includes('禁止自己做加減乘除'));
  console.log('ok');
})().catch(e => { console.error(e && e.stack || e); process.exit(1); });
"""
    proc = subprocess.run(["node", "-e", script, str(ROOT)], cwd=ROOT, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr or proc.stdout
    assert proc.stdout.strip() == "ok"
