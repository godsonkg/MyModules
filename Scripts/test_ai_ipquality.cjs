const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const ai = fs.readFileSync(path.join(__dirname, '..', 'AI-Check.js'), 'utf8');
const quality = fs.readFileSync(path.join(__dirname, 'ipquality_surge.js'), 'utf8');

async function run(script, {
  gemini = '', ip = '192.0.2.1', info = {}, argument = '', openai = '{}',
  chat = 'ip=192.0.2.2\r\nloc=US\r\ncolo=SJC\r\nwarp=off',
  claude = 'ip=192.0.2.3\nloc=JP\ncolo=NRT\nwarp=on',
} = {}) {
  const bodies = {
    'www.cloudflare.com': 'ip=' + ip + '\nloc=US',
    'chatgpt.com': chat,
    'claude.ai': claude,
    'api.openai.com': openai,
    'gemini.google.com': gemini,
    'ip-api.com': JSON.stringify({ status: 'success', ...info }),
    'www.netflix.com': '', 'www.youtube.com': '', 'www.disneyplus.com': '',
  };
  const panel = await new Promise(resolve => {
    vm.runInNewContext(script, {
      $argument: argument,
      $done: resolve,
      setTimeout() {}, // 所有请求同步回调，无需启动兜底计时器
      $httpClient: {
        get({ url }, callback) {
          const body = bodies[new URL(url).hostname];
          callback(body === undefined ? 'offline' : null, { status: 200 }, body);
        },
      },
    }, { timeout: 1000 });
  });
  assert.doesNotMatch(panel.content, /脚本出错/);
  return panel.content;
}

for (const [name, script] of [['AI-Check', ai], ['IPQuality', quality]]) {
  for (const marker of ['\\"45631641\\":true', '"45631641": true', '{"45631641" : true}', '45631641,null,true']) {
    test(name + ' Gemini ' + marker, async () => {
      const content = await run(script, { gemini: ',' + marker + ',2,1,200,"USA"' });
      assert.match(content, script === ai ? /Gemini +✅ 可用\n地区 +: USA/ : /Gemini +: USA ✅/);
    });
  }

  test(name + ' Gemini false, partial, or neutral text stays unconfirmed', async () => {
    for (const body of [
      '\\"45631641\\":false',
      '"45631641":false',
      '45631641,null,false',
      '{"45631641":false,"x":[-45631641,null,true]}',
      '{"45631641":false,"note":"\\"45631641\\":true-ish"}',
      '{"45631641":false,"note":"\\"45631641\\":true"}',
      '{"45631641":false,"note":"示例 \\"45631641\\":true 仅供参考"}',
      '{"45631641":false,"note":"示例 {\\"45631641\\":true} 仅供参考"}',
      '您所在的地区支持 Gemini',
      '根据您所在的国家或地区，服务可能有所不同',
      '您所在的地区支持 Gemini!当前浏览器不支持此功能',
      '您所在的地区支持 Gemini<br>浏览器不支持此功能',
      'no marker',
    ]) {
      const content = await run(script, { gemini: body + ',2,1,200,"JPN"' });
      assert.match(content, /Gemini +(: )?⚠️ 未确认/);
    }
  });

  test(name + ' Gemini unsupported region in English and Chinese', async () => {
    for (const gemini of [
      'not currently available in your country',
      'not supported in your region',
      '您所在的地区暂不支持 Gemini',
      '您所在国家暂不可用',
      '目前不支持您所在的国家/地区',
      'Gemini 在您所在的国家或地区无法使用',
      '在您所在的国家或地区，Gemini 暂不可用',
    ]) {
      assert.match(await run(script, { gemini }), /Gemini +(: )?❌ 地区不支持/);
    }
  });

  test(name + ' ip-api classification and score', async () => {
    for (const [info, type, score] of [
      [{ mobile: true }, '移动网络', 85], [{ proxy: true }, '代理/VPN', 30],
      [{ hosting: true }, '数据中心', 45], [{ isp: 'Google' }, '数据中心', 45],
      [{}, '住宅宽带', 95],
    ]) {
      const content = await run(script, { info });
      assert.ok(content.includes(type));
      assert.ok(content.includes('纯净度: ' + score + '/100'));
    }
  });
}

test('AI-Check keeps ChatGPT and Claude traces separate and warns on restricted locations', async () => {
  const content = await run(ai);
  assert.match(content, /ChatGPT +✅ 可访问\nIP +: 192\.0\.2\.2\n[^─]+机房 +: SJC\nWARP +: off/);
  assert.match(content, /Claude +✅ 可访问\nIP +: 192\.0\.2\.3\n[^─]+机房 +: NRT\nWARP +: on/);
  const blocked = await run(ai, { chat: 'ip=192.0.2.2\nloc=HK', claude: 'ip=192.0.2.3\nloc=CN' });
  assert.match(blocked, /ChatGPT +⚠️ 地区受限（HK）/);
  assert.match(blocked, /Claude +⚠️ 地区受限（CN）/);
});

test('IPQuality checks OpenAI response and Claude trace location', async () => {
  const content = await run(quality);
  assert.match(content, /ChatGPT +: ✅ 支持/);
  assert.match(content, /Claude +: .*JP ✅/);
  const blocked = await run(quality, { openai: '{"code":"unsupported_country"}', claude: 'loc=hk' });
  assert.match(blocked, /ChatGPT +: ❌ 地区不支持/);
  assert.match(blocked, /Claude +: .*HK ❌ 地区不支持/);
});

test('IPQuality mask=true hides IPv4 and IPv6 addresses on the panel', async () => {
  for (const [ip, masked] of [['192.0.2.1', '192.0.*.*'], ['2001:db8::1', '2001:db8:****']]) {
    const content = await run(quality, { ip, argument: 'mask=true' });
    assert.ok(content.includes(masked));
    assert.ok(!content.includes(ip));
    assert.ok((await run(quality, { ip })).includes(ip));
  }
});
