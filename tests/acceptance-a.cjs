// Acceptance A, in a real browser against the real platform: the teacher returns ticket 1 in the WebUI.
const {chromium} = require('playwright');

const BASE = process.env.SSAP_UI_URL || 'http://127.0.0.1:8080';
const LOGIN = process.env.QA_TEACHER || 't-review-a';
const PASSWORD = process.env.QA_TEACHER_PW;
const TICKET = process.env.QA_TICKET || '1';
const TITLE = process.env.QA_TITLE || '在校生成绩单办理指引';
const DECISION = process.env.QA_DECISION || 'needs_edit';
const BADGE = process.env.QA_BADGE || '已退回';
const SERVER_STATUS = process.env.QA_SERVER_STATUS || 'needs_edit';
const NOTE = process.env.QA_NOTE || '请核对生效日期与线上缴费入口，并在正文补充办理步骤后再提交。';

(async () => {
  const executablePath = process.env.SSAP_TEST_CHROMIUM;
  const browser = await chromium.launch(executablePath ? {executablePath} : {});
  const page = await browser.newPage();
  const failures = [];
  const check = (name, ok, detail) => {
    console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${detail ? '  -> ' + detail : ''}`);
    if (!ok) failures.push(name);
  };

  // Sign in through the real login page, so the session is the one the WebUI itself issues.
  await page.goto(BASE + '/login');
  await page.fill('#login-account', LOGIN);
  await page.fill('#login-password', PASSWORD);
  await page.click('.access-button');
  await page.waitForURL(url => !String(url).endsWith('/login'), {timeout: 20000});

  // The review workspace: 教师工作台 → 工作资料库 → 待审核.
  await page.goto(BASE + '/staff/materials?view=review');
  await page.waitForSelector('.review-list button', {timeout: 30000});

  const row = page.locator('.review-list button', {hasText: TITLE}).first();
  check('pending queue lists the ticket', await row.count() > 0);
  await row.click();
  await page.waitForSelector('.ticket-meta', {timeout: 20000});

  check('source name shown', (await page.textContent('.ticket-meta')).includes('信息学院教务办公室'));
  const meta = await page.locator('.ticket-meta dd').allTextContents();
  check('version note shown', meta.some(text => /首次提交 v1|前一版本 v1/.test(text)), meta.join(' | '));
  const evidence = await page.textContent('.review-evidence');
  check('information Agent summary shown', evidence.includes('信息学院教务办公室'));
  check('quality flags shown', evidence.includes('uncertain') || evidence.includes('来源'));

  await page.check(`input[name="decision"][value="${DECISION}"]`);
  if (DECISION !== 'approved') {
    // Returning or rejecting without a reason must not submit.
    await page.fill('.review-note textarea', '');
    await page.click('.review-form button[type="submit"]');
    await page.waitForTimeout(1200);
    const emptyError = await page.textContent('.review-message[role="alert"]').catch(() => '');
    check('empty reason is refused in the WebUI', /原因/.test(emptyError || ''), (emptyError || '').trim());
    check('ticket is still pending after the empty attempt',
          (await page.textContent('.review-badge')).trim() === '待审核');
  }

  // Now the real decision, with an actual reason.
  await page.fill('.review-note textarea', NOTE);
  await page.click('.review-form button[type="submit"]');
  await page.waitForSelector('.review-success', {timeout: 30000});
  console.log('       result: ' + (await page.textContent('.review-success')).trim());

  // A returned ticket leaves the pending queue, so read it from the server and reopen it from
  // the 已退回 view: the state must survive a full round trip, not just the in-page update.
  const detail = await page.evaluate(async id => {
    const response = await fetch('/api/staff/material-reviews/' + id, {credentials: 'same-origin'});
    return {status: response.status, body: await response.json()};
  }, TICKET);
  check('server reports ' + SERVER_STATUS, detail.body.status === SERVER_STATUS, detail.body.status);
  check('revision advanced once', detail.body.revision === 2, String(detail.body.revision));
  check('reviewer note stored', !NOTE || (detail.body.reviewer_note || '') === NOTE,
        (detail.body.reviewer_note || '').slice(0, 30));
  check('no publication for a returned ticket', detail.body.publication_status === 'not_published',
        detail.body.publication_status);

  await page.goto(BASE + '/staff/materials?view=review');
  await page.waitForSelector('.review-filter select', {timeout: 30000});
  // The queue is switched with the page's own status select, which is what a teacher does.
  await page.selectOption('.review-filter select', SERVER_STATUS);
  await page.waitForSelector('.review-list button', {timeout: 30000});
  const returned = page.locator('.review-list button', {hasText: TITLE}).first();
  check('decided ticket is listed under ' + BADGE, await returned.count() > 0);
  await returned.click();
  await page.waitForSelector('.review-header', {timeout: 30000});
  const badge = (await page.textContent('.review-badge')).trim();
  check('WebUI shows ' + BADGE + ' after reload', badge === BADGE, badge);
  // Two .review-evidence blocks exist once decided: the Agent summary and 处理结果.
  const outcome = await page.locator('.review-evidence', {hasText: '处理结果'}).textContent();
  check('reviewer note survives reload in the WebUI', !NOTE || outcome.includes(NOTE.slice(0, 12)));
  check('WebUI reports no publication', !outcome.includes('已发布'),
        outcome.replace(/\s+/g, ' ').slice(0, 80));

  await page.screenshot({path: process.env.QA_SHOT || '/tmp/acceptance-a.png', fullPage: true});
  await browser.close();
  console.log(failures.length ? `\n${failures.length} FAILED` : '\nALL PASS');
  process.exit(failures.length ? 1 : 0);
})().catch(error => {
  console.error('ERROR', error.message);
  process.exit(2);
});
