const { test, expect } = require('@playwright/test')
const { execFileSync, execSync } = require('node:child_process')
const { randomUUID } = require('node:crypto')
const { join } = require('node:path')
const base = 'http://localhost:8080'
const liveDify = process.env.SSAP_TEST_DIFY === '1'
const liveGeneration = process.env.SSAP_TEST_GENERATION === '1'
// Commands that stop and restore the embedding service, used by the outage test.
const outageCommand = process.env.SSAP_TEST_DIFY_OUTAGE
const restoreCommand = process.env.SSAP_TEST_DIFY_RESTORE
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

// Ask through the page and return the /api/questions response.
async function answered(page, text) {
  const pending = page.waitForResponse(response =>
    response.url().includes('/api/questions') && response.request().method() === 'POST')
  await page.getByLabel('输入问题').fill(text)
  await page.getByRole('button', {name: '发送', exact: true}).click()
  const response = await pending
  await expect(page.getByText(text, {exact: true}).last()).toBeVisible()
  return response.json()
}

const operation = ['campus_operations.py', '--operator', 'browser-fixtures']
const indexed = (document, version) => indexStatus().some(row =>
  row.document === document && row.version === version && row.ready && row.state === 'published')

function publishFixture(payload) {
  python([...operation, 'stage'], payload)
  expect(python([...operation, 'publish', payload.document, payload.version])).toContain('等待 Dify 索引')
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

test('索引失败期间旧版继续服务，恢复后继续处理', async ({page}) => {
  test.skip(!liveDify, '需要配置真实 Dify 知识库')
  test.skip(!outageCommand || !restoreCommand,
    '需要用 SSAP_TEST_DIFY_OUTAGE 和 SSAP_TEST_DIFY_RESTORE 指定中断和恢复嵌入服务的命令')
  test.setTimeout(420000)
  await login(page, 'student')
  const document = 'outage-drill'
  const day = python(['-c', 'from campus_store import today; print(today())']).trim()
  // Dify caches embeddings by text. A text that an earlier run already indexed would not need the embedding
  // service, and the outage would be a no-op; every run uses a keyword of its own.
  const keyword = '故障演练' + randomUUID().slice(0, 8)
  const fixture = {source: 'fictional-kb-fixtures', document, category: '政策', keywords: [keyword],
    publisher: '虚构信息学院（测试）', audience: '仅测试环境', department: '信息学院',
    audience_roles: ['student'], original_url: 'https://example.invalid/outage-drill', effective_on: day}
  publishFixture({...fixture, version: 'v1', title: `演示｜${keyword}预约`,
    body: `虚构验收资料。${keyword}预约在演示服务台办理。`})
  await expect.poll(() => indexed(document, 'v1'), {timeout: 120000, intervals: [2000, 5000]}).toBe(true)
  const query = async () => (await page.request.post(base + '/api/questions',
    {data: {text: `${keyword}预约`, document}})).json()
  const first = await query()
  expect(first.mode).toBe('evidence')
  expect(first.sources[0].version).toBe('v1')
  // 文本登记的资料没有本地原件：引用地址在资料有效时跳转到登记的原文链接，失效后返回 404。
  const original = first.sources[0].citation_url
  const citationStatus = async () => (await page.request.get(base + original, {maxRedirects: 0})).status()
  expect(await citationStatus()).toBe(303)

  execSync(outageCommand, {encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe']})
  try {
    publishFixture({...fixture, version: 'v2', title: `演示｜${keyword}预约更新`,
      body: `虚构验收资料。${keyword}预约改为线上登记。`})
    // 失败可查：发布请求保留，新版没有生效。
    await expect.poll(() => {
      const row = indexStatus().find(item => item.document === document && item.version === 'v2')
      return Boolean(row && !row.ready && row.state === 'pending' && row.last_error)
    }, {timeout: 90000, intervals: [2000, 5000]}).toBe(true)
    // 旧链接仍可用。这一条单独检查，不用它代替「新问题能否检索」。
    expect(await citationStatus()).toBe(303)
    // 故障期间提问：要么明确返回暂不可用，要么仍引用旧版。空来源不算查到旧版，新版内容不得出现。
    // 第二个问题此前没有问过，Dify 没有缓存它的问题向量。
    for (const text of [`${keyword}预约`, `${keyword}预约现在还能线下登记吗`]) {
      const result = await (await page.request.post(base + '/api/questions', {data: {text, document}})).json()
      if (result.mode !== 'unavailable') {
        expect(result.mode, text).toBe('evidence')
        expect(result.sources.length, text).toBeGreaterThan(0)
        expect(result.sources.every(source => source.version === 'v1'), text).toBe(true)
      }
      expect(JSON.stringify(result), text).not.toContain('线上登记')
    }
  } finally {
    execSync(restoreCommand, {encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe']})
  }
  await expect.poll(() => indexed(document, 'v2'), {timeout: 180000, intervals: [2000, 5000]}).toBe(true)
  const second = await query()
  expect(second.mode).toBe('evidence')
  expect(second.sources[0]).toMatchObject({version: 'v2', excerpt: expect.stringContaining('线上登记')})
  expect(await citationStatus()).toBe(404)
})

// 合成政策：学校名称、文号和条款均为虚构，不对应任何真实学校。
const syntheticPolicy = {source: 'fictional-kb-fixtures', document: 'synthetic-internship-policy',
  category: '政策', keywords: ['实习证明', '申请材料'], publisher: '青禾大学教务处',
  audience: '青禾大学全体在校学生', department: '', audience_roles: ['student'],
  original_url: 'https://example.invalid/synthetic-internship-policy'}
const cites = (result, document, version) => result.sources.some(source =>
  source.document === document && source.version === version)
// 合成岗位资料：内容同样为虚构，仅辅导员可见。
const syntheticStaffNote = {source: 'fictional-kb-fixtures', document: 'synthetic-counselor-note',
  category: '工作资料', keywords: ['谈心谈话', '工作记录'], publisher: '青禾大学学生工作部',
  audience: '青禾大学辅导员', department: '信息学院', audience_roles: ['teacher'], position: '辅导员',
  original_url: 'https://example.invalid/synthetic-counselor-note'}

test('真实模型依据合成资料回答，并引用已生效版本', async ({page, browser, request}) => {
  test.skip(!liveDify, '需要配置真实 Dify 知识库')
  test.skip(!liveGeneration, '需要配置生成模型，并设置 SSAP_TEST_GENERATION=1')
  test.setTimeout(300000)
  await login(page, 'student')
  await page.getByRole('link', {name: '政策问答'}).click()
  publishFixture({...syntheticPolicy, version: 'v1', title: '青禾大学学生实习证明办理规定',
    effective_on: '2026-03-01', body: [
      '第一条 为规范学生实习证明办理，依据学校有关规定制定本规定。',
      '第二条 在读本科生、研究生申请实习证明，须填写《青禾大学实习证明申请表》，并附实习单位出具、加盖公章的《实习单位确认单》，纸质材料交至所在学院教学办公室。',
      '第三条 学院教学办公室收到材料后 2 个工作日内完成审核，审核通过后开具实习证明。',
      '第四条 本规定自 2026 年 3 月 1 日起施行，由青禾大学教务处负责解释。'].join('\n')})
  await expect.poll(() => indexed(syntheticPolicy.document, 'v1'),
    {timeout: 120000, intervals: [2000, 5000]}).toBe(true)
  const first = await answered(page, '实习证明需要提交哪些材料')
  expect(first.mode).toBe('generated')
  expect(cites(first, syntheticPolicy.document, 'v1')).toBe(true)
  expect(first.answer).toContain('实习证明申请表')
  expect(first.answer).toContain('实习单位确认单')
  await expect(page.getByRole('heading', {name: '问答结果'})).toBeVisible()
  // 原件链接指向被引用版本的引用地址，未登录时不可访问。
  const original = await page.getByRole('link', {name: '查看原文'}).first().getAttribute('href')
  expect(original).toBe(first.sources.find(source => source.document === syntheticPolicy.document).citation_url)
  expect((await request.get(base + original)).status()).toBe(401)

  publishFixture({...syntheticPolicy, version: 'v2', title: '青禾大学学生实习证明办理规定（2026 年修订）',
    effective_on: '2026-12-01', body: [
      '第一条 为规范学生实习证明办理，依据学校有关规定制定本规定。',
      '第二条 自 2026 年 12 月 1 日起，申请实习证明一律通过青禾大学实习管理系统在线提交《实习证明线上申请单》，并在系统中登记实习单位联系人。不再收取纸质申请表，也不再要求实习单位出具确认单。',
      '第三条 学院教学办公室在系统中收到申请后 3 个工作日内完成审核，审核通过后可在系统下载实习证明电子版。',
      '第四条 本规定自 2026 年 12 月 1 日起施行，原《青禾大学学生实习证明办理规定》同时废止。'].join('\n')})
  await expect.poll(() => indexed(syntheticPolicy.document, 'v2'),
    {timeout: 120000, intervals: [2000, 5000]}).toBe(true)
  const second = await answered(page, '实习证明怎么办')
  expect(second.mode).toBe('generated')
  expect(cites(second, syntheticPolicy.document, 'v2')).toBe(true)
  expect(second.answer).toContain('实习管理系统')
  expect(second.answer).not.toContain('加盖公章')
  const unrelated = await answered(page, '学校体育馆周末几点开门')
  expect(unrelated.mode).toBe('unanswered')
  expect(unrelated.sources).toEqual([])

  publishFixture({...syntheticStaffNote, version: 'v1', title: '青禾大学辅导员谈心谈话记录工作提示',
    effective_on: '2026-03-01', body: '辅导员每学期与所带学生开展谈心谈话。谈话记录须在谈话结束后 3 个工作日内录入青禾大学学生工作系统，纸质记录由学院辅导员工作室留存备查。'})
  await expect.poll(() => indexed(syntheticStaffNote.document, 'v1'),
    {timeout: 120000, intervals: [2000, 5000]}).toBe(true)
  // 岗位资料只对教师开放：学生提问得不到回答，辅导员能得到带引用的回答。
  // 学生拿不到岗位资料：不看 401／404，直接检查回答和引用，回答里也不能出现岗位资料的内容。
  const denied = await answered(page, '谈心谈话记录多久内录入')
  expect(denied.mode).toBe('unanswered')
  expect(denied.sources).toEqual([])
  expect(denied.answer).not.toContain('3 个工作日')
  const colleague = await browser.newPage()
  await login(colleague, 'teacher')
  await colleague.getByRole('link', {name: '教师 Agent 问答'}).click()
  const staff = await answered(colleague, '谈心谈话记录多久内录入')
  expect(staff.mode).toBe('generated')
  expect(cites(staff, syntheticStaffNote.document, 'v1')).toBe(true)
  expect(staff.answer.replace(/\s+/g, '')).toContain('3个工作日')
  // 其他院系、其他岗位无权：改动同一账号的院系或岗位后再问，不得引用岗位资料。授权变更后需要重新登录。
  for (const grant of [['其他学院', '--position', '辅导员', '--insights'], ['信息学院', '--position', '教务员', '--insights']]) {
    python([...operation, 'grant', 'teacher01', ...grant])
    await login(colleague, 'teacher')
    await colleague.getByRole('link', {name: '教师 Agent 问答'}).click()
    const notAllowed = await answered(colleague, '谈心谈话记录多久内录入')
    expect(notAllowed.mode, grant.join(' ')).toBe('unanswered')
    expect(notAllowed.sources, grant.join(' ')).toEqual([])
    expect(notAllowed.answer, grant.join(' ')).not.toContain('3 个工作日')
  }
  python([...operation, 'grant', 'teacher01', '信息学院', '--position', '辅导员', '--insights'])
  await colleague.close()
})
