// 工作资料库 submit: attach a file, paste text or name a URL; the information Agent judges the source.
const {chromium} = require('playwright');
const BASE = process.env.SSAP_UI_URL || 'http://127.0.0.1:8080';
const LOGIN = process.env.QA_TEACHER || 't-review-a';
const PASSWORD = process.env.QA_TEACHER_PW;
const MODE = process.env.QA_MODE || 'file';
const FILE = process.env.QA_FILE;
const URL = process.env.QA_URL || 'http://127.0.0.1:18080/upload-scholarship-v7.md';
const VERSION = process.env.QA_VERSION || '';

(async () => {
  const browser = await chromium.launch(process.env.SSAP_TEST_CHROMIUM
    ? {executablePath: process.env.SSAP_TEST_CHROMIUM} : {});
  const page = await browser.newPage();
  const failures = [];
  const check = (name, ok, detail) => {
    console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${detail ? '  -> ' + detail : ''}`);
    if (!ok) failures.push(name);
  };

  await page.goto(BASE + '/login');
  await page.fill('#login-account', LOGIN);
  await page.fill('#login-password', PASSWORD);
  await page.click('.access-button');
  await page.waitForURL(url => !String(url).endsWith('/login'), {timeout: 20000});
  await page.goto(BASE + '/staff/materials?view=submit');
  await page.waitForSelector('#submit-title', {timeout: 30000});
  check('提交资料 tab is reachable', true);
  const lede = await page.textContent('.submit-lede');
  check('the form explains the Agent does the judging', /信息 Agent/.test(lede) && /指正/.test(lede));

  const tabs = await page.locator('.submit-mode-tabs button').allTextContents();
  check('three submission modes are offered', tabs.length === 3 && tabs.join().includes('上传附件')
        && tabs.join().includes('粘贴正文') && tabs.join().includes('指定网址'), tabs.join(' | '));

  const versionValue = await page.inputValue('.submit-form input[maxlength="60"]');
  const expected = new Date().toLocaleDateString('sv-SE', {timeZone: 'Asia/Shanghai'});
  check('版本 defaults to the submission date', versionValue.startsWith(expected), versionValue);
  if (VERSION) await page.fill('.submit-form input[maxlength="60"]', VERSION);

  await page.click(`.submit-mode-tabs button:has-text("${MODE === 'file' ? '上传附件' : MODE === 'text' ? '粘贴正文' : '指定网址'}")`);
  if (MODE === 'file') {
    await page.setInputFiles('.submit-form input[type="file"]', FILE);
  } else if (MODE === 'text') {
    await page.fill('.submit-form textarea', require('fs').readFileSync(FILE, 'utf8'));
  } else {
    await page.fill('.submit-form input[type="url"]', URL);
  }

  // The source is left to the Agent.
  const sourceSelect = await page.locator('.submit-source select').first().inputValue();
  check('the source is left to the Agent by default', sourceSelect === '', sourceSelect || '(empty)');

  await page.waitForFunction(() => {
    const button = document.querySelector('.submit-form button[type="submit"]');
    return button && !button.disabled;
  }, null, {timeout: 20000});
  const label = await page.textContent('.submit-form button[type="submit"]');
  check('the button names the real action', /提交给智能体录入知识库/.test(label), label.trim());
  await page.click('.submit-form button[type="submit"]');
  await page.waitForSelector('.submit-receipt, .review-message[role="alert"]', {timeout: 300000});
  const error = await page.textContent('.review-message[role="alert"]').catch(() => '');
  check(`the Agent filed a ticket (${MODE})`, !error, error.trim().slice(0, 160));
  const receipt = await page.textContent('.submit-receipt').catch(() => '');
  check('a ticket number is returned', /编号 \d+/.test(receipt),
        (receipt.match(/编号 \d+/) || ['missing'])[0]);
  check('the receipt shows the Dify run', /Dify 运行 [0-9a-f-]{8,}/.test(receipt));
  await page.screenshot({path: (process.env.QA_SHOT || '/tmp/submit.png').replace('.png', `-${MODE}.png`), fullPage: true});
  await browser.close();
  console.log(failures.length ? `\n${failures.length} FAILED` : '\nALL PASS');
  process.exit(failures.length ? 1 : 0);
})().catch(error => { console.error('ERROR', error.message); process.exit(2); });
