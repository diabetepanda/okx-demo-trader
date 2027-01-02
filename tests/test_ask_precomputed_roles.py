"""Mocked unit tests for precomputed facts and role-based number checks."""
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

def test_precomputed_roles_and_taiwan_text():
    script = r"""const fs = require('fs');
const vm = require('vm');
const ctx = { console, Date, Intl, setTimeout, clearTimeout, AbortController, TextDecoder, TextEncoder };
ctx.window = ctx; ctx.global = ctx; ctx.globalThis = ctx;
vm.createContext(ctx);
vm.runInContext(fs.readFileSync('site/ask_s2t.js','utf8'), ctx);
vm.runInContext(fs.readFileSync('site/ask.js','utf8'), ctx);
const A = ctx.AskQA || ctx.OKXAsk || Object.values(ctx).find(v => v && v.MODEL_CHAIN);
process.argv[2] = 'okx';
(async () => {
  const assert = require('assert');
  const isSD = process.argv[2] === 'sd';
  const pack = {
    accounts: [
      { account_id: 'us-a', name_zh: '帳戶甲', initial_capital_usd: 50000, equity_usd: 49620.32, pnl_usd: -379.68,
        positions: Array.from({length: 38}, (_, i) => ({symbol: i === 0 ? 'BIL' : 'A' + i})) },
      { account_id: 'us-b', name_zh: '帳戶乙', initial_capital_usd: 50000, equity_usd: 49932.17, pnl_usd: -67.83,
        positions: Array.from({length: 17}, (_, i) => ({symbol: i === 0 ? 'BIL' : 'B' + i})) }
    ],
    positions: { account_summary: { total_equity_usdt: 49620.32, open_positions_count: 55, realized_pnl_usdt: -379.68 } },
    market: isSD
      ? { BTCUSDT: { frames: {
          '15m': { trend: { last_close: 47000, sma20: 47100, sma50: 46000, close_vs_sma20: '收盤低於 SMA20' } },
          '1d': { trend: { last_close: 47000, sma20: 45000, sma50: 44000 } } } } }
      : { binance: { BTCUSDT: { intervals: {
          '15m': { last_close: 47000, sma20: 47100, sma50: 46000, close_vs_sma20: '收盤低於 SMA20' },
          '1d': { last_close: 47000, sma20: 45000, sma50: 44000 } } } } },
    strategy_signals: [{ strategy_id: 'other', trigger_values: {
      engine2_spot_checks: [{ symbol: 'ETH', ma50: 1600, above_ma50: false }],
      coin_checks: [{ symbol: 'ETH', ma50: 1600, above_ma50: false }],
      candidates: [{ symbol: 'SPY', ma5: 500, ma60: 490, ma200: 480 }]
    }, interpretation: '站上 50 日均線；SPOT_MA50_ENTRY' }],
    research: { items: [{ excerpt: '無關研究數字 65；交易筆數 65。', volume: 65 }] },
    unrelated: { volume: 65, score: 65, cash_note: '資料時間 2027-01-02 17:30' },
    data_time: '17:30'
  };
  function getPack() {
    const msgs = A.buildMessagesForTurn('總共幾筆持倉？', pack, []);
    const sent = msgs[msgs.length - 1].content;
    return JSON.parse(sent.slice(sent.indexOf('{')));
  }
  function checks(text, p) {
    const c = A.checkAnswerNumbers(text, p || pack);
    return Array.from(Array.isArray(c) ? c : c.extracted);
  }

  const wrong = checks('總共 65 筆持倉。');
  assert.strictEqual(wrong.length, 1, JSON.stringify(wrong));
  assert.strictEqual(wrong[0].role, 'count');
  assert.strictEqual(wrong[0].found, false, JSON.stringify(wrong));
  const right = checks('總共 55 筆持倉。');
  assert.strictEqual(right.length, 1);
  assert.strictEqual(right[0].found, true, JSON.stringify(right));

  assert.deepStrictEqual(checks('資料時間 2027-01-02 17:30，台北 17:30:05；1 月 2 日，2027/01/03。'), []);
  const timed = checks('截至 2027-01-02 17:30，帳戶淨值 49620.32。');
  assert.deepStrictEqual(timed.map(x => [x.raw, x.role, x.found]), [['49620.32','account',true]]);

  const onlyTime = { note: '17:30', data_time: '2027-01-02', price: 47000, n_positions: 55, research: { items: [{ excerpt: '成交量 12345' }] } };
  assert.strictEqual(checks('成交量 1730，另有 2027 筆交易', onlyTime).filter(x => x.found).length, 0);

  assert.strictEqual(checks('帳戶淨值 47000')[0].found, false);
  assert.strictEqual(checks('帳戶淨值 49620.32')[0].found, true);
  assert.strictEqual(checks('損益 -379.68')[0].found, true);
  assert.strictEqual(checks('收盤價 49620.32')[0].found, false);
  assert.strictEqual(checks('收盤價 47000')[0].found, true);
  assert.strictEqual(checks('總共 38 筆持倉')[0].found, true);
  assert.strictEqual(checks('總共 1600 筆持倉')[0].found, false);

  const slim = getPack();
  const f = slim['回答用資料'];
  if (isSD) {
    const c = f['持倉筆數（已算好，不要自行相加）'];
    assert.strictEqual(c['全部帳戶持倉總筆數'], 55);
    assert.deepStrictEqual(Object.assign({}, c['各帳戶持倉筆數']), { '帳戶甲': 38, '帳戶乙': 17 });
    assert.strictEqual(c['美股及跨市場帳戶持倉小計'], 55);
    assert.strictEqual(c['跨帳戶重疊的商品'][0]['商品'], 'BIL');
    const a = f['各帳戶相對初始資金的賺賠（已判斷，直接引用）'];
    assert.strictEqual(a['整體結論'], '2 個帳戶中 0 個高於初始資金、2 個低於初始資金');
    assert.strictEqual(a['各帳戶'][0]['初始資金'], 50000);
    assert.strictEqual(a['各帳戶'][0]['目前淨值'], 49620.32);
    assert.ok(a['各帳戶'][0]['淨值定義'].includes('帳面淨值'));
    assert.ok(a['各帳戶'][0]['相對初始資金'].startsWith('賠'));

    pack.accounts[1].equity_usd = 51000;
    pack.accounts[1].pnl_usd = 1000;
    const a2 = getPack()['回答用資料']['各帳戶相對初始資金的賺賠（已判斷，直接引用）'];
    assert.strictEqual(a2['整體結論'], '2 個帳戶中 1 個高於初始資金、1 個低於初始資金');
    assert.ok(a2['各帳戶'][1]['相對初始資金'].startsWith('賺'));
  } else {
    pack.research = JSON.parse(fs.readFileSync(require('path').join(process.cwd(), 'site/ask_research_summary.json'), 'utf8'));
    const ranking = getPack()['回答用資料']['回測排名（直接引用第一名）'];
    assert.ok(ranking && ranking['開頭句'].startsWith('第一名是'), JSON.stringify(ranking));
    for (const n of ['35.36%', '34.51%', '1.861', '2.834', '1,107']) assert.ok(ranking['開頭句'].includes(n), n);
    assert.ok(ranking['限制：OKX 換幣驗證'].includes('未通過'));
    assert.ok(!/(?<![A-Za-z0-9])(?:ex5|IS|OOS|PF)(?![A-Za-z0-9])/.test(JSON.stringify(ranking)));
    const research = JSON.stringify(getPack().research);
    assert.ok(!/(?<![A-Za-z0-9])(?:ex5|IS|OOS|PF)(?![A-Za-z0-9])/.test(research), research);
  }

  const converted = A.askTranslateFields('才會出現，裏面还有账户参数，為了眾人群體。', null);
  assert.ok(converted.includes('才會出現'), converted);
  assert.ok(converted.includes('參數'), converted);
  assert.ok(converted.includes('帳戶'), converted);
  const converted2 = ctx.AskS2T.convert('才 里边 为 群体 吃 着 裏 爲 賬戶');
  assert.ok(!/[纔着裏爲賬喫羣衆]/.test(converted2), converted2);
  assert.ok(converted2.includes('才'), converted2);

  const translated = A.askTranslateFields('IS / OOS，PF 1.861，ex5 0.861。', null);
  for (const word of ['樣本內','樣本外','獲利因子','拿掉最賺 5 筆後']) assert.ok(translated.includes(word), translated);
  assert.ok(!/(?<![A-Za-z0-9])(?:ex5|IS|OOS|PF)(?![A-Za-z0-9])/.test(translated), translated);

  const text = JSON.stringify(slim);
  for (const word of ['15 分鐘線 20 根均線','日線 50 根均線','日線 5 根均線','日線 60 根均線','日線 200 根均線']) {
    assert.ok(text.includes(word), word + ' missing');
  }
  assert.ok(!/"(?:sma20|sma50|ma5|ma50|ma60|ma200|above_ma50|close_vs_sma20)"/.test(text));
  assert.ok(!text.includes('undefined'), 'undefined in facts');
  const again = JSON.stringify(A.slimFactPackForModel ? A.slimFactPackForModel(slim) : slim);
  assert.ok(!again.includes('undefined'));
  assert.ok(!/日線 日線|分鐘線 15 分鐘線 15/.test(again));
  console.log('ok');
})().catch(e => { console.error(e && e.stack || e); process.exit(1); });
"""
    proc = subprocess.run(["node", "-e", script], cwd=ROOT, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr or proc.stdout
    assert proc.stdout.strip() == "ok"
