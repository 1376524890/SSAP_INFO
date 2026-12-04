const { test, expect } = require('@playwright/test')
const { execFileSync } = require('node:child_process')
const { randomUUID } = require('node:crypto')
const { tmpdir } = require('node:os')
const { join } = require('node:path')
const base = 'http://localhost:8080'
test.describe.configure({mode: 'serial'})

function python(args) {
  const executable = process.env.SSAP_TEST_PYTHON || 'docker'
  const command = process.env.SSAP_TEST_PYTHON ? args : ['compose', 'exec', '-T', 'app', 'python', ...args]
  return execFileSync(executable, command, {encoding: 'utf8'})
}

test.beforeAll(() => {
  const output = join(process.env.SSAP_TEST_PYTHON ? tmpdir() : '/tmp', 'ssap-fixtures-' + randomUUID())
  expect(python(['-m', 'scripts.knowledge_seed', output, '--stage-demo'])).toContain('8 份')
})

async function login(page, role) {
  await page.goto(base + '/login')
  await page.getByLabel('学号／工号').fill(role + '01')
  await page.getByLabel('密码').fill(process.env[role.toUpperCase() + '_DEMO_PASSWORD'])
  await page.getByRole('button', {name: '登录', exact: true}).click()
  await expect(page).toHaveURL(base + (role === 'teacher' ? '/staff/' : '/'))
}
async function ask(page, text) {
  await page.getByLabel('输入问题').fill(text)
  await page.getByRole('button', {name: '发送', exact: true}).click()
  await expect(page.getByText(text, {exact: true}).last()).toBeVisible()
}

test('八种文件可检索；学生页面从模型回答下载授权 DOCX 原件', async ({page, request}) => {
  await page.setViewportSize({width: 390, height: 844})
  await login(page, 'student')
  await page.getByRole('link', {name: '政策问答'}).click()
  await ask(page, '实习证明在哪里办')
  await expect(page.getByText('暂未找到适用的已审核依据', {exact:false})).toBeVisible()
  for (const name of ['internship', 'calendar', 'orientation', 'exchange', 'training', 'library', 'campus', 'teacher'])
    python(['campus_operations.py', '--operator', 'browser-fixtures', 'publish', 'sample-' + name, 'v1'])
  await ask(page, '实习证明怎么申请')
  await expect(page.getByText('模拟模型已读资料：', {exact:false})).toContainText('演示申请表 A')
  const link = page.getByRole('link', {name: '查看原文'})
  const url = base + await link.getAttribute('href')
  expect((await request.get(url)).status()).toBe(401)
  const downloadReady = page.waitForEvent('download')
  await link.click()
  const download = await downloadReady
  expect(download.suggestedFilename()).toBe('internship.docx')
  for (const term of ['盖章预约', '迎新说明', 'exchange', '实验培训', '展柜预约', '园区导览']) {
    const response = await page.request.post(base + '/api/questions', {data: {text: term}})
    const result = await response.json()
    expect(result.mode, term).toBe('generated')
    expect(result.sources[0].title).toContain(term === 'exchange' ? 'Exchange' : term)
  }
})

test('教师岗位隔离、原件撤回、模型异常及错误引用不冒充有效回答', async ({page, browser}) => {
  await login(page, 'teacher')
  await page.getByRole('link', {name: '教师 Agent 问答'}).click()
  await ask(page, '岗位督导查什么')
  await expect(page.getByText('STAFF-QA-735', {exact:false})).toBeVisible()
  const url = base + await page.getByRole('link', {name: '查看原文'}).getAttribute('href')
  const student = await browser.newPage()
  await login(student, 'student')
  expect((await student.request.get(url)).status()).toBe(404)
  const answer = async (p, text) => (await p.request.post(base + '/api/questions', {data: {text}})).json()
  expect((await answer(student, '岗位督导查什么')).mode).toBe('unanswered')
  for (const text of ['实习证明 模拟不可用', '实习证明 模拟越界引用']) {
    expect(await answer(student, text)).toMatchObject({mode:'unavailable', sources:[]})
  }
  expect(await answer(student, '实习证明 模拟依据不足')).toMatchObject({mode:'unanswered', sources:[]})
  python(['campus_operations.py', '--operator', 'browser-fixtures', 'withdraw', 'sample-teacher'])
  expect((await page.request.get(url)).status()).toBe(404)
  await student.close()
})
