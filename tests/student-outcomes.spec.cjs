const { test, expect } = require('@playwright/test')
// Structured local outcomes (clarify/partial/conflict) now come from the Dify student Chatflow.
// Requires SSAP_TEST_DIFY=1 with DIFY_CHAT_* configured; skipped otherwise.
test.skip(process.env.SSAP_TEST_DIFY !== '1', 'needs live Dify Chatflow')
const { execFileSync } = require('node:child_process')

const base = process.env.SSAP_TEST_BASE_URL || 'http://localhost:8080'
function operation(action, args = [], input) {
  const python = process.env.SSAP_TEST_PYTHON
  const prefix = python ? [] : ['compose', 'exec', '-T', 'app', 'python']
  return execFileSync(python || 'docker', [...prefix, '-m', 'campus.operations', '--operator', 'student-outcome-test',
    action, ...args], {encoding: 'utf8', input: input === undefined ? undefined : JSON.stringify(input)})
}

const source = 'outcome-static-fixtures'
const keyword = '联合指导实习证明'
function stage(document, {condition = 'domestic', audience = '境内实习学生',
  material = '演示表甲', time = '', effective = '2026-01-01'} = {}) {
  operation('stage', [], {
    source, document, title: '演示｜' + document, version: 'v1', category: '办事指引', department: '信息学院',
    position: '', audience_roles: ['student'], audience, effective_on: effective, keywords: [keyword],
    publisher: '演示归口部门', original_url: 'https://example.invalid/policy',
    official_url: 'https://example.invalid/service',
    body: [
      '# 合成资料，不是校方办事规定', '## 事项标识', 'joint-internship',
      '## 适用条件键', condition, '## 材料清单性质', '完整', '## 所需材料', material,
      ...(time ? ['## 办理时限', time] : []),
    ].join('\n'),
  })
  operation('publish', [document, 'v1'])
}

test('学生单对话：澄清接续、缺项、同范围冲突、撤回旧依据', async ({page}) => {
  test.setTimeout(600_000)
  operation('register-source', [], {
    key: source, name: '合成需求验收', kind: '人工补充', owner: '测试',
    homepage: 'https://example.invalid', department: '信息学院', cadence: '仅测试',
  })
  await page.goto(base + '/login')
  await page.getByLabel('学号／工号').fill('student01')
  await page.getByLabel('密码', {exact: true}).fill(process.env.STUDENT_DEMO_PASSWORD)
  await page.getByRole('button', {name:'登录',exact:true}).click()
  await expect(page.getByLabel('输入问题')).toBeVisible()

  const ask = async text => {
    await page.getByLabel('输入问题').fill(text)
    const response = page.waitForResponse(r => r.url().endsWith('/api/questions') && r.request().method() === 'POST')
    await page.getByRole('button', {name:'发送',exact:true}).click()
    const value = await response
    expect(value.ok()).toBeTruthy()
    await expect(page.getByRole('button', {name:'发送',exact:true})).toBeEnabled()
    return value.json()
  }
  const ready = async doc => {
    if (process.env.SSAP_TEST_DIFY !== '1') return
    await expect.poll(() => JSON.parse(operation('dify-status')).some(x => x.document === doc &&
      x.ready && x.state === 'published'), {timeout:180_000, intervals:[3000]}).toBe(true)
  }

  stage('demo-answer-alpha')
  await ready('demo-answer-alpha')
  const unclear = await ask('要交什么？')
  expect(unclear.status).toBe('clarify')
  const clarified = await ask(keyword)
  expect(clarified.status).toBe('answered')
  expect(clarified.answer).toContain('演示表甲')
  expect(clarified.conversation_id).toBe(unclear.conversation_id)
  const partial = await ask(keyword + '要交什么材料，多久办完？')
  expect(partial.status).toBe('partial')
  expect(partial.pending_fields).toContain('办理时限')
  await expect(page.getByText('待核：办理时限')).toBeVisible()

  stage('demo-answer-other', {condition:'overseas', audience:'境外实习学生', material:'演示表乙', time:'7 个工作日'})
  await ready('demo-answer-other')
  const different = await ask(keyword + '要交什么材料？')
  expect(different.status).toBe('answered')
  expect(different.answer).toContain('境外实习学生')

  stage('demo-answer-conflict', {material:'演示表丙', time:'4 个工作日'})
  await ready('demo-answer-conflict')
  const conflict = await ask(keyword + '要交什么材料？')
  expect(conflict.status).toBe('conflict')
  expect(conflict.conflicts[0].options).toHaveLength(2)
  await expect(page.getByRole('heading', {name:'口径待核'})).toBeVisible()
  expect(conflict.sources.every(item => !item.official_entry_url)).toBe(true)
  const old = conflict.sources.find(s => s.document === 'demo-answer-conflict').citation_url
  operation('withdraw', ['demo-answer-conflict'])
  expect((await page.request.get(base + old, {maxRedirects:0})).status()).toBe(404)
  const history = await (await page.request.get(base + '/api/conversations/' + conflict.conversation_id)).json()
  expect(history.turns.at(-1).answer.status).toBe('unavailable')
  expect(history.turns.at(-1).answer.sources).toEqual([])
})
