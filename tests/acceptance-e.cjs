// Acceptance E: the 议题看板 with real statistics, on desktop and on a phone viewport.
const {chromium} = require('playwright');
const BASE = process.env.SSAP_UI_URL || 'http://127.0.0.1:8080';
const LOGIN = process.env.QA_TEACHER || 't-insights-only';
const PASSWORD = process.env.QA_TEACHER_PW;

(async () => {
  const browser = await chromium.launch(process.env.SSAP_TEST_CHROMIUM
    ? {executablePath: process.env.SSAP_TEST_CHROMIUM} : {});
  const failures = [];
  const check = (name, ok, detail) => {
    console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${detail ? '  -> ' + detail : ''}`);
    if (!ok) failures.push(name);
  };

  async function run(label, viewport, shot) {
    console.log(`\n===== ${label} (${viewport.width}x${viewport.height}) =====`);
    const context = await browser.newContext({viewport});
    const page = await context.newPage();
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    page.on('console', m => { if (m.type() === 'error') errors.push(m.text()); });
    await page.goto(BASE + '/login');
    await page.fill('#login-account', LOGIN);
    await page.fill('#login-password', PASSWORD);
    await page.click('.access-button');
    await page.waitForURL(url => !String(url).endsWith('/login'), {timeout: 20000});
    await page.goto(BASE + '/staff/insights');
    await page.waitForTimeout(2500);
    const body = await page.textContent('body');
    check(`${label}: page renders`, body.length > 400, `${body.length} chars`);
    check(`${label}: 议题看板 present`, /议题看板/.test(body));
    check(`${label}: 周报与趋势 present`, /周报与趋势/.test(body));
    // A real topic from the platform's own statistics.
    check(`${label}: real topic shown`, /实习证明/.test(body));
    // Change is shown only where a comparable period exists.
    check(`${label}: 同期对比 chart present`, /本周观察 · 同期对比/.test(body));
    check(`${label}: comparison table columns`, /事件数/.test(body) && /展示占比/.test(body)
          && /较上周同期/.test(body));
    // A comparable period shows the prior value; a missing one is marked, never zero-filled.
    const hasComparable = /上周同期/.test(body);
    const hasIncomparable = /暂无可比|不可比/.test(body);
    check(`${label}: comparison values rendered`, hasComparable || hasIncomparable,
          `comparable=${hasComparable} incomparable=${hasIncomparable}`);
    // The period comparison is a CSS bar chart; the cross-week trend is ECharts (canvas).
    const bars = await page.locator('.board-bar').count();
    check(`${label}: 同期对比 bars drawn`, bars > 0, `${bars} bars`);
    const tracks = await page.locator('.board-track i').count();
    check(`${label}: comparable bar has a value`, tracks > 0, `${tracks} filled tracks`);
    // 展示占比 comes from the platform's own share of displayed events.
    const shares = await page.locator('.rank-bar').count();
    check(`${label}: 展示占比 bars drawn`, shares > 0, `${shares} share bars`);
    // 周报与趋势 keeps the cross-week line chart (ECharts canvas) on its own page.
    await page.goto(BASE + '/staff/reports');
    await page.waitForSelector('#report-chart-title', {timeout: 30000});
    await page.waitForTimeout(1500);
    const canvases = await page.locator('canvas').count();
    check(`${label}: cross-week trend chart drawn`, canvases > 0, `${canvases} canvas`);
    const trendText = await page.textContent('.report-chart');
    check(`${label}: missing periods are not zero-filled`, /留空|不当作零/.test(trendText),
          (trendText.match(/留空[^。]*|不当作零/) || ['missing'])[0]);
    check(`${label}: 本周研判简报 listed`, /本周研判简报/.test(await page.textContent('body')));
    await page.screenshot({path: shot.replace('.png', '-reports.png'), fullPage: true});
    check(`${label}: no page errors`, errors.length === 0, errors.slice(0, 2).join(' | '));
    await page.screenshot({path: shot, fullPage: true});
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 2);
    check(`${label}: no horizontal overflow`, !overflow);
    await context.close();
  }

  await run('desktop', {width: 1440, height: 900}, process.env.QA_SHOT_DESKTOP || '/tmp/e-desktop.png');
  await run('phone', {width: 390, height: 844}, process.env.QA_SHOT_PHONE || '/tmp/e-phone.png');
  await browser.close();
  console.log(failures.length ? `\n${failures.length} FAILED` : '\nALL PASS');
  process.exit(failures.length ? 1 : 0);
})().catch(error => { console.error('ERROR', error.message); process.exit(2); });
