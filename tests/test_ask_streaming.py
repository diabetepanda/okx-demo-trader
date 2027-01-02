"""Mocked tests for formatted numbers, field translation, streaming and rate limits."""
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_formatted_answers_streaming_and_quota():
    prefix = (
        "const A = require(" + json.dumps(str(ROOT / "site" / "ask.js")) + ");\n"
        "function call(messages, options) {\n"
        "  const c = {OPENROUTER_API_KEY: Buffer.from('dummy-openrouter'.split('').reverse().join(''), 'utf8').toString('base64')};\n"
        "  return A.callModelsWithFallback(messages, c, options);\n"
        "}\n"
    )
    script = r"""
(async () => {
  const assert = require('assert');
  function enc(plain) {
    return Buffer.from(plain.split('').reverse().join(''), 'utf8').toString('base64');
  }
  const cfg = {
    ARKA_API_KEY: '', NVIDIA_API_KEY: '', ZAI_API_KEY: '',
    OPENROUTER_API_KEY: enc('dummy-openrouter')
  };
  const pack = {
    equity: 102551.871706,
    pnl: -2551.871706,
    weight: 0.1668,
    oi: 2407812345,
    combined: 401234,
    text: '交易筆數 1,107 筆；年化 35.36%'
  };
  const answer = '淨值 102,551.87；虧損 2,551.87；合計約 40.1 萬；未平倉 24.08 億；權重 16.68%；年化 35.36%；1,107 筆。';
  const missing = (text) => {
    const c = A.checkAnswerNumbers(text, pack);
    return (Array.isArray(c) ? c.filter(x => !x.found) : c.missing).map(x => x.display || x.raw);
  };
  assert.deepStrictEqual(Array.from(missing(answer)), []);
  const fake = answer + ' 另外 88888.88、99.9 萬、77.77%。';
  assert.deepStrictEqual(Array.from(missing(fake)), ['88888.88','99.9 萬','77.77%']);
  const translated = A.askTranslateFields('close 100、high 110、low 90，side: LONG，has_signal: false，stop_px 95，tp_px 120。來源 ai_shortterm/ledger.json', pack);
  assert.ok(!/\b(close|high|low|side|has_signal|stop_px|tp_px|false)\b/.test(translated), translated);
  for (const word of ['收盤價','最高價','最低價','停損價','停利價']) assert.ok(translated.includes(word), translated);
  assert.ok(translated.includes('ai_shortterm/ledger.json'));
  assert.ok(A.SYSTEM_PROMPT.includes('禁止在回答中使用任何英文欄位名稱'));
  assert.ok(A.SYSTEM_PROMPT.includes('引用數字時必須逐字照抄事實包裡的原始數字'));

  const encoder = new TextEncoder();
  function sse(parts, opts) {
    const o = opts || {};
    let index = 0;
    return new Response(new ReadableStream({
      pull(controller) {
        if (index < parts.length) {
          controller.enqueue(typeof parts[index] === 'string' ? encoder.encode(parts[index]) : parts[index]);
          index++;
          return;
        }
        if (!o.hang) controller.close();
        else return new Promise(() => {});
      }
    }, { highWaterMark: 0 }), { status: 200, headers: { 'content-type': 'text/event-stream' } });
  }
  const ev = (delta) => 'data: ' + JSON.stringify({choices:[{delta}]}) + '\n\n';

  let calls = [];
  const updates = [];
  const bytes = encoder.encode(ev({content:'結論：觀望。'}));
  // 將中文字的 UTF-8 位元組拆開，確認串流解碼正確
  const parts = [': OPENROUTER PROCESSING\n\n', ...Array.from(bytes, (_, i) => bytes.slice(i, i+1)), ev({content:'收盤價 102,551.87。'}), 'data: [DONE]\n\n'];
  const ok = await call([{role:'user',content:'hi'}], {
    fetchImpl: async (url, init) => {
      calls.push(JSON.parse(init.body));
      return sse(parts);
    },
    onDelta: (s) => updates.push(s)
  });
  assert.ok(ok.ok, JSON.stringify(ok.attempts));
  assert.strictEqual(ok.text, '結論：觀望。收盤價 102,551.87。');
  assert.strictEqual(calls.length, 1);
  assert.strictEqual(calls[0].stream, true);
  assert.ok(updates.length > 1);
  assert.strictEqual(updates[updates.length-1], ok.text);

  // 第一個模型只有 keepalive，超過首回應時限就換下一個
  calls = [];
  let aborted = false;
  const fallback = await call([{role:'user',content:'hi'}], {
    firstResponseMs: 40,
    fetchImpl: async (url, init) => {
      const b = JSON.parse(init.body);
      calls.push(b.model);
      if (calls.length === 1) {
        init.signal.addEventListener('abort', () => { aborted = true; });
        return sse([': OPENROUTER PROCESSING\n\n'], {hang:true});
      }
      return sse([ev({content:'備援回答'}), 'data: [DONE]\n\n']);
    }
  });
  assert.ok(fallback.ok, JSON.stringify(fallback.attempts));
  assert.strictEqual(fallback.text, '備援回答');
  assert.strictEqual(calls.length, 2);
  assert.ok(aborted);

  calls = [];
  const limited = await call([{role:'user',content:'hi'}], {
    fetchImpl: async (url, init) => {
      calls.push(JSON.parse(init.body).model);
      return new Response(JSON.stringify({error:{code:429,message:'Rate limit exceeded: free-models-per-day.'}}), {
        status:429, headers:{'content-type':'application/json'}
      });
    }
  });
  assert.strictEqual(limited.ok, false);
  assert.strictEqual(calls.length, 1);
  const msg = A.askRateLimitMessage(limited.attempts, Date.parse('2027-01-02T10:26:00Z'));
  assert.ok(msg.includes('2027/01/03 08:00'), msg);
  assert.ok(msg.includes('額度已用完'), msg);

  calls = [];
  const temp = await call([{role:'user',content:'hi'}], {
    fetchImpl: async () => {
      calls.push(1);
      return new Response('{"error":{"message":"temporarily rate-limited"}}', {status:429});
    }
  });
  assert.strictEqual(calls.length, 3);
  const tempMsg = A.askRateLimitMessage(temp.attempts, Date.parse('2027-01-02T10:26:00Z'));
  assert.ok(tempMsg.includes('08:00'), tempMsg);
  assert.strictEqual(A.askRateLimitMessage([{id:'openrouter-glm',status:500}]), '');
  console.log('ok');
})().catch(e => { console.error(e); process.exit(1); });
"""
    proc = subprocess.run(["node", "-"], input=prefix + script, text=True, capture_output=True, cwd=ROOT)
    assert proc.returncode == 0, proc.stderr or proc.stdout
    assert proc.stdout.strip() == "ok"
