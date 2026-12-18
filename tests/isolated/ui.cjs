// A browser check of the account and record pages against a running isolated instance (keep.sh, then
// uvicorn inside the container, reachable from the host by its bridge address):
//
//   python tests/isolated/samples.py                       inside the container → samples/*.xlsx
//   SSAP_UI_URL=http://<container>:8080 TEST_ENV=/tmp/test.env SSAP_SAMPLES=tests/isolated/samples \
//   SSAP_TEST_CHROMIUM=~/.cache/ms-playwright/chromium-*/chrome-linux64/chrome node tests/isolated/ui.cjs
//
// Needs `npm i --no-save @playwright/test` in the directory it is run from. Every check prints one line.
const { chromium, request } = require('@playwright/test')
const fs = require('fs')
const path = require('path')

const base = process.env.SSAP_UI_URL
const env = Object.fromEntries(fs.readFileSync(process.env.TEST_ENV, 'utf8').split('\n')
  .filter(line => /^[A-Z_]+=/.test(line)).map(line => [line.slice(0, line.indexOf('=')), line.slice(line.indexOf('=') + 1)]))
const samples = process.env.SSAP_SAMPLES
const XLSX = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
const results = []
function check(name, ok, detail) {
  results.push([ok ? 'ok  ' : 'FAIL', name, detail ? '— ' + detail : ''].join('  '))
  if (!ok) process.exitCode = 1
}

;(async () => {
  // Write endpoints compare the Origin with the page's address; a browser sends it by itself.
  const api = await request.newContext({ baseURL: base, extraHTTPHeaders: { Origin: base } })
  const password = env.SSAP_ADMIN_PASSWORD + '-changed-1'
  let response = await api.post('/api/login', { data: { login: 'admin', password: env.SSAP_ADMIN_PASSWORD } })
  if ((await response.json()).home === '/password') {
    // The first start makes the administrator change the password before anything else.
    response = await api.post('/api/password', { data: { current: env.SSAP_ADMIN_PASSWORD, password } })
    if (response.status() !== 200) throw new Error('password change ' + response.status() + ' ' + await response.text())
    response = await api.post('/api/login', { data: { login: 'admin', password } })
  } else if (response.status() === 401) {
    response = await api.post('/api/login', { data: { login: 'admin', password } })   // a later run
  }
  const session = await response.json()
  if (response.status() !== 200 || session.home === '/password') throw new Error('login ' + response.status() + ' ' + JSON.stringify(session))
  // A student who already has an account, made by the roster.
  const roster = fs.readFileSync(path.join(samples, 'roster.xlsx'))
  const query = 'default_department=' + encodeURIComponent('信息学院')
  const preview = await (await api.post('/api/admin/import?preview=true&' + query, {
    multipart: { file: { name: 'roster.xlsx', mimeType: XLSX, buffer: roster } } })).json()
  const imported = await (await api.post('/api/admin/import?preview=false&' + query + '&confirmation=' + preview.confirmation, {
    multipart: { file: { name: 'roster.xlsx', mimeType: XLSX, buffer: roster } } })).json()
  check('名册导入先建立一个学生账号', imported.count === 1, JSON.stringify(imported))
  const accountsAfterRoster = await (await api.get('/api/admin/accounts?q=2025000001')).json()
  // A later run starts from the same state: the student has a class, and no grade or major.
  const [student] = accountsAfterRoster
  await api.put('/api/admin/accounts/' + student.id, { data: { role: 'student', login: student.login, name: student.name,
    department: student.department, class_name: '测试2401' } })
  const before = accountsAfterRoster.length

  const browser = await chromium.launch(process.env.SSAP_TEST_CHROMIUM ? { executablePath: process.env.SSAP_TEST_CHROMIUM } : {})
  const context = await browser.newContext({ baseURL: base, viewport: { width: 1366, height: 900 } })
  await context.addCookies((await api.storageState()).cookies)
  const page = await context.newPage()
  const feedback = page.locator('p.feedback[role="status"]').first()

  // 1. The single form meets the 学号 that exists.
  await page.goto(base + '/admin/?view=accounts')
  await page.locator('summary', { hasText: '添加账号' }).click()
  await page.getByRole('button', { name: '单个添加' }).click()
  const form = page.locator('form.sheet').filter({ hasText: '新增账号' })
  await form.getByLabel('学号', { exact: true }).fill('2025000001')
  await form.getByLabel('姓名', { exact: true }).fill('测试甲')
  await form.getByLabel('学院', { exact: true }).fill('信息学院')
  await form.getByLabel('年级', { exact: true }).fill('2025')
  await form.getByLabel('专业', { exact: true }).fill('信息安全')
  await form.getByRole('button', { name: '保存账号' }).click()
  await feedback.filter({ hasText: '未重复建立' }).waitFor({ timeout: 15000 })
  const saved = await feedback.innerText()
  check('单个添加：已有学号不重复建立，补充缺少的字段', /已补充：年级、专业/.test(saved), saved)
  if (process.env.SSAP_SCREENSHOTS) await page.screenshot({ path: path.join(process.env.SSAP_SCREENSHOTS, 'account-appended.png'), fullPage: true })
  await page.waitForFunction(() => [...document.querySelectorAll('tbody tr')].filter(row => row.textContent.includes('2025000001')).length === 1)
  check('账号列表里这个学号只有一个账号', (await page.locator('tbody tr', { hasText: '2025000001' }).count()) === 1)

  // 2. The roster with two lines of one student and a sheet of records behind it.
  await page.locator('summary', { hasText: '添加账号' }).click()
  await page.getByRole('button', { name: 'Excel 批量导入' }).click()
  const dialog = page.locator('dialog.account-import')
  await dialog.locator('input[type=file]').setInputFiles(path.join(samples, 'personal.xlsx'))
  await dialog.getByText(/读取的是工作表「个人信息」/).waitFor({ timeout: 15000 })
  const text = await dialog.innerText()
  check('Excel 导入预览：同一学号的两行合成一条，写明读取和未读取的工作表',
        /识别到 1 条记录/.test(text) && /未读取：获奖记录/.test(text) && /更新/.test(text), text.replace(/\s+/g, ' ').slice(0, 300))
  if (process.env.SSAP_SCREENSHOTS) await page.screenshot({ path: path.join(process.env.SSAP_SCREENSHOTS, 'import-preview.png'), fullPage: true })
  await dialog.getByRole('button', { name: '确认导入' }).click()
  await feedback.filter({ hasText: '已导入 1 个账号' }).waitFor({ timeout: 15000 })
  const accounts = await (await api.get('/api/admin/accounts?q=2025000001')).json()
  check('Excel 导入：已有账号被更新而不是再建一个', accounts.length === before && before === 1
        && accounts[0].info.grade === '2026' && accounts[0].info.phone === '13800000001', JSON.stringify(accounts.map(row => row.info)))

  // 3. One workbook, two record sheets behind a cover sheet.
  await page.goto(base + '/admin/?view=records')
  await page.locator('input[type=file]').setInputFiles(path.join(samples, 'records.xlsx'))
  await page.getByRole('button', { name: '生成变更清单' }).click()
  const note = page.locator('p.intake-note')
  await note.filter({ hasText: '已生成 2 份变更清单' }).waitFor({ timeout: 20000 })
  const staged = await note.innerText()
  check('档案入库：两张记录表各成一份清单，说明页列为未读取',
        /「获奖」/.test(staged) && /「成绩」/.test(staged) && /未读取：「说明」/.test(staged), staged)
  // The list of the second sheet is the one not yet written on every run; open it and write it.
  await page.locator('tbody tr', { hasText: '「成绩」' }).first().click()
  await page.getByRole('button', { name: '写入档案' }).click()
  await page.locator('p.intake-outcome').filter({ hasText: '已写入 1 行' }).waitFor({ timeout: 15000 })
  check('写入档案：成绩清单 1 行', true, await page.locator('p.intake-outcome').innerText())
  if (process.env.SSAP_SCREENSHOTS) {
    fs.mkdirSync(process.env.SSAP_SCREENSHOTS, { recursive: true })
    await page.screenshot({ path: path.join(process.env.SSAP_SCREENSHOTS, 'record-intake.png'), fullPage: true })
    await page.goto(base + '/admin/?view=accounts')
    await page.locator('tbody tr', { hasText: '2025000001' }).first().waitFor({ timeout: 15000 })
    await page.screenshot({ path: path.join(process.env.SSAP_SCREENSHOTS, 'admin-accounts.png'), fullPage: true })
  }
  await browser.close()
  console.log(results.join('\n'))
})().catch(error => {
  console.log(results.join('\n'))
  console.error(error)
  process.exit(1)
})
