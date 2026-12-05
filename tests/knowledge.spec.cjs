const { test, expect } = require('@playwright/test')
const { execFileSync } = require('node:child_process')
const { randomUUID } = require('node:crypto')
const { join } = require('node:path')
const base = 'http://localhost:8080'
const liveDify = process.env.SSAP_TEST_DIFY === '1'
test.describe.configure({mode: 'serial'})

function python(args, body) {
  const executable = process.env.SSAP_TEST_PYTHON || 'docker'
  const command = process.env.SSAP_TEST_PYTHON ? args : ['compose', 'exec', '-T', 'app', 'python', ...args]
  return execFileSync(executable, command, {encoding: 'utf8', input: body && JSON.stringify(body)})
}

test.beforeAll(() => {
  const output = join(process.env.SSAP_TEST_WORKDIR || '/app/test-results', 'ssap-fixtures-' + randomUUID())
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

function indexStatus() {
  return JSON.parse(python(['campus_operations.py', '--operator', 'browser-fixtures', 'dify-status']))
}

test('八种文件可检索；学生页面从问答结果下载授权 DOCX 原件', async ({page, request}) => {
  if (liveDify) test.setTimeout(300000)
  await page.setViewportSize({width: 390, height: 844})
  await login(page, 'student')
  await page.getByRole('link', {name: '政策问答'}).click()
  await ask(page, '实习证明在哪里办')
  await expect(page.getByText('暂未找到适用的已审核依据', {exact:false})).toBeVisible()
  for (const name of ['internship', 'calendar', 'orientation', 'exchange', 'training', 'library', 'campus', 'teacher'])
    python(['campus_operations.py', '--operator', 'browser-fixtures', 'publish', 'sample-' + name, 'v1'])
  if (liveDify) {
    await expect.poll(() => indexStatus().filter(row => row.document.startsWith('sample-')
      && row.ready && row.state === 'published').length, {timeout: 240000, intervals: [2000, 5000]}).toBe(8)
  }
  await ask(page, '实习证明怎么申请')
  await expect(page.getByText('演示申请表 A', {exact:false})).toBeVisible()
  const link = page.getByRole('link', {name: '查看原文'}).first()
  const url = base + await link.getAttribute('href')
  expect((await request.get(url)).status()).toBe(401)
  const downloadReady = page.waitForEvent('download')
  await link.click()
  const download = await downloadReady
  expect(download.suggestedFilename()).toBe('internship.docx')
  for (const term of ['盖章预约', '迎新说明', 'exchange', '实验培训', '展柜预约', '园区导览']) {
    const response = await page.request.post(base + '/api/questions', {data: {text: term}})
    const result = await response.json()
    expect(result.mode, term).toBe('evidence')
    expect(result.sources[0].title).toContain(term === 'exchange' ? 'Exchange' : term)
  }
})

test('教师岗位资料隔离，撤回后停止查询和下载', async ({page, browser}) => {
  if (liveDify) test.setTimeout(120000)
  await login(page, 'teacher')
  await page.getByRole('link', {name: '教师 Agent 问答'}).click()
  await ask(page, '岗位督导查什么')
  await expect(page.getByText('STAFF-QA-735', {exact:false})).toBeVisible()
  const url = base + await page.getByRole('link', {name: '查看原文'}).first().getAttribute('href')
  const student = await browser.newPage()
  await login(student, 'student')
  expect((await student.request.get(url)).status()).toBe(404)
  const answer = async (p, text) => (await p.request.post(base + '/api/questions', {data: {text}})).json()
  expect((await answer(student, '岗位督导查什么')).mode).toBe('unanswered')
  python(['campus_operations.py', '--operator', 'browser-fixtures', 'withdraw', 'sample-teacher'])
  expect((await page.request.get(url)).status()).toBe(404)
  expect((await answer(page, '岗位督导查什么')).mode).toBe('unanswered')
  if (liveDify) {
    await expect.poll(() => indexStatus().some(row => row.document === 'sample-teacher'),
      {timeout: 60000, intervals: [2000]}).toBe(false)
  }
  await student.close()
})


test('真实 Dify 索引就绪后切换版本，旧引用失效', async ({page}) => {
  test.skip(!liveDify, '需要配置真实 Dify 知识库')
  test.setTimeout(180000)
  await login(page, 'student')
  const query = async () => (await page.request.post(base + '/api/questions', {
    data: {text: '实习证明办理需要哪些材料', document: 'sample-internship'},
  })).json()
  const first = await query()
  expect(first.sources[0].version).toBe('v1')
  const oldLink = base + first.sources[0].citation_url
  const operation = ['campus_operations.py', '--operator', 'browser-fixtures']
  python([...operation, 'stage'], {
    source: 'fictional-kb-fixtures', document: 'sample-internship', version: 'v2',
    title: '演示｜实习证明办理更新', category: '政策', keywords: ['实习证明'],
    publisher: '虚构信息学院（测试）', audience: '仅测试环境', department: '信息学院',
    audience_roles: ['student'], original_url: 'https://example.invalid/internship',
    body: '虚构验收资料。实习证明办理现需提交演示登记表 C。',
    effective_on: python(['-c', 'from campus_store import today; print(today())']).trim(),
  })
  expect((await query()).sources[0].version).toBe('v1')
  expect(python([...operation, 'publish', 'sample-internship', 'v2'])).toContain('等待 Dify 索引')
  await expect.poll(() => indexStatus().some(row =>
    row.document === 'sample-internship' && row.version === 'v2' && row.ready && row.state === 'published'),
  {timeout: 120000, intervals: [2000]}).toBe(true)
  const second = await query()
  expect(second.sources[0]).toMatchObject({version: 'v2', excerpt: expect.stringContaining('演示登记表 C')})
  expect((await page.request.get(oldLink)).status()).toBe(404)
})
