const { test, expect } = require('@playwright/test')
const { execFileSync } = require('node:child_process')
const { readFileSync } = require('node:fs')
const { randomUUID } = require('node:crypto')
const { resolve } = require('node:path')

test.describe.configure({mode: 'serial'})

const base = 'http://localhost:8080'
const repo = 'https://github.com/1376524890/SSAP_INFO'
const passwords = {
  student01: process.env.STUDENT_DEMO_PASSWORD,
  teacher01: process.env.TEACHER_DEMO_PASSWORD,
}
// Answer-content assertions need a Dify Chatflow; the local AI path was removed.
// CI has no DIFY_CHAT_* so these tests skip; set SSAP_TEST_DIFY=1 with a live instance to run them.
const liveDify = process.env.SSAP_TEST_DIFY === '1'
const readme = readFileSync('README.md', 'utf8').split('\n## ')[1].trim()
const development = readFileSync('docs/development.md', 'utf8').split('\n## ')[1].trim()
const visibleTitle = '智汇学工项目启动说明'
const projectTitle = '智汇学工项目开发说明'

function command(module, argumentsList, json) {
  const python = process.env.SSAP_TEST_PYTHON
  const executable = python || 'docker'
  const args = python ? [module, ...argumentsList] : ['compose', 'exec', '-T', 'app', 'python', module, ...argumentsList]
  return execFileSync(executable, args, {
    encoding: 'utf8', input: json === undefined ? undefined : JSON.stringify(json),
  })
}

function operations(action, args = [], payload) {
  return command('campus_operations.py', ['--operator', 'github-ci', action, ...args], payload)
}

async function login(page, name) {
  await page.goto(base + '/login')
  await page.getByLabel('学号／工号').fill(name)
  await page.getByLabel('密码', {exact: true}).fill(passwords[name])
  await page.getByRole('button', {name: '登录', exact: true}).click()
  await expect(page).toHaveURL(base + (name === 'teacher01' ? '/staff/' : '/'))
}

async function ask(page, text) {
  await page.getByLabel('输入问题').fill(text)
  await page.getByRole('button', {name: '发送', exact: true}).click()
  await expect(page.getByText(text, {exact: true}).last()).toBeVisible()
}

test.beforeAll(() => {
  operations('register-source', [], {
    key: 'project-ci', name: '智汇学工公开项目仓库', kind: '人工补充',
    owner: '项目开发', homepage: repo, department: '信息学院', cadence: '随代码版本更新',
  })
  const document = {
    source: 'project-ci', version: 'main', publisher: '智汇学工项目',
    audience: '项目启动和开发人员', department: '信息学院', effective_on: '2026-01-01',
  }
  operations('stage', [], {
    ...document, document: 'project-start', title: visibleTitle, category: '办事指引',
    keywords: ['启动说明', '一键启动'], audience_roles: ['student', 'teacher'],
    original_url: repo + '#智汇学工', official_url: repo, body: readme,
  })
  operations('publish', ['project-start', 'main'])
  operations('stage', [], {
    ...document, document: 'project-development', title: projectTitle, category: '工作资料',
    keywords: ['开发说明', '试点范围'], audience_roles: ['teacher'], position: '辅导员',
    original_url: repo + '/blob/main/docs/development.md', body: development,
  })
  operations('publish', ['project-development', 'main'])
  operations('stage', [], {
    ...document, document: 'project-workshop', title: '演示学院活动：实习经验分享会', category: '活动',
    keywords: ['实习经验分享会', '学院活动'], audience_roles: ['student'],
    original_url: repo, official_url: 'https://example.invalid/activity/workshop',
    body: '实习经验分享会的报名方式以演示活动入口为准。', audience: '演示信息学院学生',
    activity_at: '2026-12-18T14:00:00+08:00', location: '演示教学楼 101',
  })
  operations('publish', ['project-workshop', 'main'])
  operations('stage', [], {
    ...document, document: 'workshop-historical-guide', title: '实习经验分享会在哪里举行？', category: '办事指引',
    keywords: ['实习经验分享会在哪里举行'], audience_roles: ['student'],
    original_url: repo, body: '演示历史场务手册。旧活动安排不用于本次活动。', audience: '演示信息学院学生',
  })
  operations('publish', ['workshop-historical-guide', 'main'])
  operations('stage', [], {
    ...document, document: 'internship-policy', title: '演示校外实习管理规定', category: '政策',
    keywords: ['校外实习管理规定'], audience_roles: ['student'], original_url: repo,
    body: '此文件是演示校外实习管理规定，不是学校现行政策。', audience: '演示信息学院学生',
  })
  operations('publish', ['internship-policy', 'main'])
})

test('未登录跳转，业务接口拒绝匿名请求，错误密码给出提示', async ({page, request}) => {
  for (const path of ['/', '/ask', '/activities', '/services', '/staff/', '/staff/topic', '/staff/ask', '/staff/materials']) {
    await page.goto(base + path)
    await expect(page).toHaveURL(base + '/login')
  }
  for (const path of ['/api/student/services', '/api/staff/materials', '/api/staff/insights', '/api/me'])
    expect((await request.get(base + path)).status()).toBe(401)
  await page.getByLabel('学号／工号').fill('student01')
  await page.getByLabel('密码', {exact: true}).fill('incorrect')
  await page.getByRole('button', {name: '登录', exact: true}).click()
  await expect(page.getByRole('alert')).toContainText('账号或密码错误')
})

test('学生手机登录直达问答，查看引用与官方入口，旧入口回到同一页面', async ({page}) => {
  test.skip(!liveDify, '需要真实 Dify 问答服务')
  await page.setViewportSize({width: 390, height: 844})
  await login(page, 'student01')
  await expect(page.getByRole('heading', {name: '今天想办什么？'})).toBeVisible()
  expect((await page.request.get(base + '/api/staff/materials')).status()).toBe(403)
  await page.goto(base + '/staff/definitions')
  await expect(page).toHaveURL(base + '/')
  await ask(page, '在哪里查看一键启动说明？')
  const link = page.getByRole('link', {name: '查看原文'})
  await expect(link).toBeVisible()
  const href = await link.getAttribute('href')
  const original = await page.request.get(base + href, {maxRedirects: 0})
  expect(original.status()).toBe(303)
  expect(original.headers().location).toBe(new URL(repo + '#智汇学工').href)
  const firstEntry = await page.getByRole('link', {name: '官方办理入口'}).getAttribute('href')
  const officialRedirect = await page.request.get(base + firstEntry, {maxRedirects: 0})
  expect(officialRedirect.status()).toBe(303)
  expect(officialRedirect.headers().location).toBe(repo)
  // The reply history may scroll, but the mobile composer stays in the viewport.
  await page.setViewportSize({width: 360, height: 760})
  const composer = page.getByLabel('输入问题')
  await expect(composer).toBeInViewport({ratio: 1})
  await expect(page.getByRole('navigation')).toHaveCount(0)
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(360)
  await ask(page, '查看智汇学工项目开发说明')
  await expect(page.getByText('暂未找到适用的已审核依据', {exact: false})).toBeVisible()
  await ask(page, '实习经验分享会在哪里举行？')
  const activity = page.locator('.answer-card').last()
  await expect(activity.getByText('地点：演示教学楼 101')).toBeVisible()
  await expect(activity.getByText(/演示历史场务手册/)).toHaveCount(0)
  await expect(activity.getByText(/时间：.*14:00/)).toBeVisible()
  const activityEntry = await activity.getByRole('link', {name: '官方活动入口'}).getAttribute('href')
  expect((await page.request.get(base + activityEntry, {maxRedirects: 0})).headers().location)
    .toBe('https://example.invalid/activity/workshop')
  await ask(page, '校外实习管理规定的政策原文是什么？')
  await expect(page.locator('.answer-card').last().getByText('演示校外实习管理规定', {exact: true})).toBeVisible()
  await expect(page.locator('.answer-card').last().getByRole('link', {name: '查看原文'})).toHaveCount(1)
  await ask(page, '怎么办？')
  await expect(page.locator('.answer-card').last()).toContainText('你想问哪件事？')
  await expect(page.locator('.answer-card').last().getByRole('link')).toHaveCount(0)
  for (const old of ['/services?id=project-start', '/activities', '/activities?id=demo']) {
    await page.goto(base + old)
    await expect(page).toHaveURL(base + '/')
    await expect(composer).toBeVisible()
  }
  await page.goto(base + '/ask?q=' + encodeURIComponent('如何办理实习证明？'))
  await expect(composer).toHaveValue('如何办理实习证明？')
})

test('桌面双端占满窗口，学生手机直接打开输入框', async ({page}) => {
  const viewport = {width: 1920, height: 1080}
  const fullFrame = async (frame, width, height) => {
    const box = await page.locator(frame).boundingBox()
    expect(box.x).toBe(0)
    expect(box.width).toBe(width)
    expect(box.y + box.height).toBeGreaterThanOrEqual(height)
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(width)
  }

  await page.setViewportSize(viewport)
  await login(page, 'student01')
  await fullFrame('.student-shell', viewport.width, viewport.height)
  await expect(page.getByRole('navigation')).toHaveCount(0)
  const composer = page.getByLabel('输入问题')
  await expect(composer).toBeInViewport({ratio: 1})
  await page.setViewportSize({width: 360, height: 760})
  await expect(composer).toBeInViewport({ratio: 1})
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(360)

  await page.context().clearCookies()
  await page.setViewportSize(viewport)
  await login(page, 'teacher01')
  await fullFrame('.staff-shell', viewport.width, viewport.height)
  for (const width of [1440, 1024, 851]) {
    await page.setViewportSize({width, height: 800})
    await fullFrame('.staff-shell', width, 800)
  }
  await page.setViewportSize({width: 768, height: 800})
  await expect(page.getByRole('navigation', {name: '教师工作台导航'})).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(768)
})

test('学生历史可展开、滚动、键盘关闭并加载指定对话', async ({page}) => {
  const time = '2026-12-09T11:00:00Z'
  await page.route('**/api/conversations', route => route.fulfill({json:
    Array.from({length: 50}, (_, i) => ({id: 'history-' + i, updated_at: time}))}))
  await page.route('**/api/conversations/history-0', route => route.fulfill({json: {
    id: 'history-0',
    turns: [{question: '之前的办理问题', answer: {
      mode: 'generated', status: 'answered', answer: '### 办理说明\n1. 提交**申请表**。', sources: [],
    }}],
  }}))
  await page.setViewportSize({width: 390, height: 844})
  await login(page, 'student01')
  const summary = page.getByRole('button', {name:'历史对话', exact:true})
  const list = page.getByRole('list', {name:'最近对话'})
  const privacy = page.getByRole('checkbox', {name:'自愿纳入匿名主题统计'})
  await expect(page.locator('.ask-form').getByRole('checkbox')).toHaveCount(0)
  await page.locator('summary[aria-label="账号设置"]').click()
  await expect(privacy).toBeVisible()
  await expect(privacy).not.toBeChecked()
  await page.keyboard.press('Escape')
  await summary.click()
  await expect(list.getByRole('button')).toHaveCount(50)
  expect(await list.evaluate(el => el.scrollHeight > el.clientHeight)).toBe(true)
  await page.keyboard.press('Escape')
  await expect(list).toBeHidden()
  await expect(summary).toBeFocused()
  await summary.click()
  await list.locator('[data-conversation-id="history-0"]').click()
  await expect(list).toBeHidden()
  await expect(page.getByText('之前的办理问题', {exact:true})).toBeVisible()
  await expect(page.getByRole('heading', {name:'办理说明'})).toBeVisible()
  await expect(page.getByLabel('输入问题')).toBeInViewport()
})

test('学生问答等待回复时保留下一问草稿，失败时可重试', async ({page}) => {
  test.skip(!liveDify, '需要真实 Dify 问答服务')
  await page.setViewportSize({width: 360, height: 760})
  await login(page, 'student01')
  await page.goto(base + '/ask')
  const composer = page.getByLabel('输入问题')
  const send = page.getByRole('button', {name: '发送', exact: true})
  const first = '在哪里查看一键启动说明？'
  const followUp = '部署之前需要检查什么？'
  let release
  const delayed = new Promise(resolve => { release = resolve })
  await page.route(base + '/api/questions', async route => {
    await delayed
    await route.continue()
  }, {times: 1})
  await composer.fill(first)
  await send.click()
  try {
    await expect(page.getByRole('button', {name: '查询中'})).toBeDisabled()
    await composer.fill(followUp)
  } finally {
    release()
  }
  await expect(page.getByText(first, {exact: true})).toBeVisible()
  await expect(composer).toHaveValue(followUp)
  // Exercise a shorter layout separately from actual device keyboard behavior.
  await page.setViewportSize({width: 360, height: 500})
  await composer.focus()
  await expect(send).toBeInViewport({ratio: 1})
  await composer.blur()
  await page.setViewportSize({width: 360, height: 760})
  const citation = page.getByRole('link', {name: '查看原文'})
  await citation.scrollIntoViewIfNeeded()
  await expect(citation).toBeInViewport()
  await expect(send).toBeInViewport({ratio: 1})

  await page.route(base + '/api/questions', route => route.abort(), {times: 1})
  await send.click()
  await expect(page.getByRole('alert')).toBeVisible()
  await expect(composer).toHaveValue(followUp)
  await send.click()
  await expect(page.getByText(followUp, {exact: true})).toBeVisible()
  await expect(composer).toHaveValue('')
})

test('真实问答事件按同意入库、去重，教师在看板和 Agent 查看同一统计', async ({page, browser}) => {
  test.skip(!liveDify, '需要真实 Dify 问答服务')
  await login(page, 'student01')
  const request = page.request
  const submit = event_id => request.post(base + '/api/questions', {data: {text: '校外实习证明在哪里办？', event_id}})
  expect((await submit()).ok()).toBeTruthy()
  for (let n = 0; n < 9; n++) expect((await submit(randomUUID())).ok()).toBeTruthy()
  const last = randomUUID()
  const teacher = await browser.newPage({viewport: {width: 1280, height: 800}})
  await login(teacher, 'teacher01')
  await expect(teacher.getByText('本周暂无达到展示门槛的议题。')).toBeVisible()
  expect((await submit(last)).ok()).toBeTruthy()
  expect((await submit(last)).ok()).toBeTruthy()
  await teacher.reload()
  await expect(teacher.getByRole('heading', {name: '本周议题分布'})).toBeVisible()
  await expect(teacher.locator('.topic-rank tbody')).toContainText('10')
  await expect(teacher.locator('.trend-periods')).toHaveCount(0)
  await teacher.getByRole('combobox', {name: '选择观察议题'}).selectOption('实习证明')
  const askTopic = teacher.getByRole('link', {name: '向教师助手提问', exact: true})
  const askPath = await askTopic.getAttribute('href')
  expect(new URL(askPath, base).searchParams.get('q')).toContain('实习证明')
  await teacher.getByRole('link', {name: '查看议题简报', exact: true}).click()
  await expect(teacher.getByRole('heading', {name: '专题研判详情'})).toBeVisible()
  await expect(teacher.getByText('共 10 个事件。', {exact: false})).toBeVisible()
  await expect(teacher.getByRole('cell', {name: '自愿纳入的问答'})).toBeVisible()
  await teacher.getByRole('navigation').getByRole('link', {name: '教师问答'}).click()
  await ask(teacher, '本院实习证明议题有多少事件？')
  await expect(teacher.getByText('实习证明：10 个事件。', {exact: false})).toBeVisible()
  await ask(teacher, '这个数是怎么算出来的？')
  await expect(teacher.getByText('按事件计数，按来源分别去重。', {exact: false})).toBeVisible()
  await teacher.getByRole('navigation').getByRole('link', {name: '周报与趋势'}).click()
  await expect(teacher.getByRole('heading', {name: '最近四个统计周'})).toBeVisible()
  await teacher.getByLabel('趋势议题').selectOption('total')
  const periods = teacher.getByRole('term').filter({hasText: /\d\d-\d\d/})
  await expect(periods).toHaveCount(4)
  await expect(teacher.locator('.trend-periods')).toContainText('10 个事件')
  await expect(teacher.getByText('当前仅一期有可展示数据，暂不比较趋势。')).toBeVisible()
  await expect(teacher.locator('.trend-periods')).toContainText('暂无可展示')
  await expect(teacher.getByRole('navigation').getByRole('link')).toHaveCount(4)
  await teacher.getByText('统计口径与来源', {exact: true}).click()
  await expect(teacher.getByRole('columnheader', {name: '来源类型'})).toBeVisible()
  await teacher.goto(base + '/staff/definitions')
  await expect(teacher).toHaveURL(base + '/staff/reports?view=method#statistical-method')
  await expect(teacher.getByRole('columnheader', {name: '来源类型'})).toBeVisible()
  await teacher.close()
})

test('教师岗位资料能带入问答，资料撤回后旧引用失效', async ({page, request}) => {
  test.skip(!liveDify, '需要真实 Dify 问答服务')
  await login(page, 'teacher01')
  expect((await page.request.get(base + '/api/student/services')).status()).toBe(403)
  await page.getByRole('link', {name: '工作资料库', exact: true}).click()
  await page.getByLabel('搜索工作资料').fill('开发说明')
  await expect(page.getByRole('heading', {name: projectTitle})).toBeVisible()
  await page.getByRole('link', {name: '带入教师问答'}).click()
  await page.getByRole('button', {name: '发送', exact: true}).click()
  const citation = page.getByRole('link', {name: '查看原文'})
  await expect(citation).toBeVisible()
  const url = base + await citation.getAttribute('href')
  expect((await request.get(url, {maxRedirects: 0})).status()).toBe(401)
  operations('withdraw', ['project-development'])
  expect((await page.request.get(url, {maxRedirects: 0})).status()).toBe(404)
  await page.getByLabel('账号设置').click()
  await page.getByRole('button', {name: '退出登录'}).click()
  await expect(page).toHaveURL(base + '/login')
})

test('调到其他学院后，旧会话失效，资料和统计按新范围返回', async ({page}) => {
  await login(page, 'teacher01')
  operations('grant', ['teacher01', '其他学院', '--position', '辅导员', '--insights'])
  try {
    expect((await page.request.get(base + '/api/me')).status()).toBe(401)
    await login(page, 'teacher01')
    const data = await (await page.request.get(base + '/api/staff/insights')).json()
    expect(data.reports[0].topics).toEqual([])
    const sources = await (await page.request.get(base + '/api/staff/materials')).json()
    expect(sources).toEqual([])
  } finally {
    operations('grant', ['teacher01', '信息学院', '--position', '辅导员', '--insights'])
  }
})

test('实习证明：查流程、按事项追问、官方兜底与换版撤回', async ({page}) => {
  test.skip(!liveDify, '需要真实 Dify 问答服务')
  const title = '演示｜实习证明办理指引'
  const document = 'internship-service-pilot'
  const official = 'https://example.invalid/pilot/internship'
  const body = readFileSync('tests/fixtures/internship-guide.md', 'utf8')
  const addGuide = (version, text, officialUrl = official) => {
    operations('stage', [], {
      source: 'project-ci', document, title, version, body: text, category: '办事指引',
      keywords: ['实习证明', '盖章'], publisher: '演示信息学院', audience: '仅测试',
      audience_roles: ['student'], department: '信息学院', effective_on: '2026-01-01',
      original_url: repo, official_url: officialUrl,
    })
    operations('publish', [document, version])
  }
  addGuide('v1', body)
  await page.setViewportSize({width: 390, height: 844})
  await login(page, 'student01')
  const currentChat = page.url()
  const composer = page.getByLabel('输入问题')
  const suggestion = '实习证明需要准备哪些材料？'
  await page.getByRole('button', {name: suggestion, exact: true}).click()
  await expect(composer).toHaveValue(suggestion)
  await expect(composer).toBeFocused()
  await ask(page, suggestion)
  const card = page.locator('.answer-card').last()
  await expect(card.getByText(title)).toBeVisible()
  await card.getByText('办理要点', {exact: true}).click()
  await expect(card.getByText('演示申请表 A', {exact: true})).toBeVisible()
  await expect(card.getByRole('heading', {name: '办理时限'})).toBeVisible()
  await expect(card.getByText('现行指引未说明，请向负责部门核实。')).toBeVisible()
  const oldEntry = await card.getByRole('link', {name: '官方办理入口'}).getAttribute('href')
  expect(oldEntry).toMatch(/^\/api\/citations\/\d+\/official$/)
  const activate = await page.request.get(base + oldEntry, {maxRedirects: 0})
  expect(activate.status()).toBe(303)
  expect(activate.headers().location).toBe(official)
  expect(activate.headers()['cache-control']).toBe('no-store')
  const evidence = card.getByRole('link', {name: '查看原文'})
  await expect(evidence).toBeVisible()
  const old = await evidence.getAttribute('href')
  expect((await page.request.get(base + old, {maxRedirects: 0})).status()).toBe(303)
  await card.getByRole('button', {name: '继续问这件事'}).click()
  await expect(page.getByText('正在追问：' + title)).toBeVisible()
  await expect(page).toHaveURL(currentChat)
  await ask(page, '还要盖章吗？')
  await card.getByText('办理要点', {exact: true}).click()
  await expect(card.getByText(/按演示要求盖章/)).toBeVisible()
  await ask(page, '奖学金评定标准是什么？')
  await expect(page.locator('.answer-card').last()).toContainText('暂未找到适用的已审核依据')
  await expect(page.getByRole('link', {name: /前往官方渠道核实/}).last()).toHaveAttribute('href', oldEntry)
  await page.route(base + '/api/questions', route => route.fulfill({json: {
    mode: 'unavailable', answer: '问答服务暂不可用，请使用官方办事入口。', sources: [], official_entry_url: oldEntry,
  }}), {times: 1})
  await ask(page, '再次查询实习证明')
  await expect(page.locator('.answer-card').last()).toContainText('问答服务暂不可用')
  await expect(page.getByRole('link', {name: /前往官方渠道核实/}).last()).toHaveAttribute('href', oldEntry)

  const oldSourceAction = await page.getByRole('link', {name: '官方办理入口'}).first().getAttribute('href')
  const oldFallback = await page.getByRole('link', {name: /前往官方渠道核实/}).first().getAttribute('href')
  expect(oldSourceAction).toBe(oldEntry)
  expect(oldFallback).toBe(oldEntry)

  addGuide('v2', body.replace('演示申请表 A', '演示新版申请表 C'), null)
  // Keep the original chat tab open through the change; neither old action can redirect.
  expect((await page.request.get(base + oldSourceAction, {maxRedirects: 0})).status()).toBe(404)
  expect((await page.request.get(base + oldFallback, {maxRedirects: 0})).status()).toBe(404)
  await ask(page, '奖学金评定标准是什么？')
  await expect(page.locator('.answer-card').last()).toContainText('暂无已核实的办理链接')
  await expect(page.locator('.answer-card').last().getByRole('link', {name: /前往官方渠道核实/})).toHaveCount(0)
  await ask(page, '实习证明新版需要准备哪些材料？')
  await card.getByText('办理要点', {exact: true}).click()
  await expect(card.getByText('演示新版申请表 C', {exact: true})).toBeVisible()
  await expect(card.getByText('演示申请表 A', {exact: true})).toHaveCount(0)
  await expect(card.getByRole('link', {name: '官方办理入口'})).toHaveCount(0)
  expect((await page.request.get(base + old, {maxRedirects: 0})).status()).toBe(404)
  operations('withdraw', [document])
  expect(page.url()).toBe(currentChat)
  expect((await page.request.get(base + oldEntry, {maxRedirects: 0})).status()).toBe(404)
  await page.getByLabel('输入问题').fill('再次核实实习证明')
  await page.getByRole('button', {name: '发送', exact: true}).click()
  await expect(page.getByRole('alert')).toContainText('当前账号无法查看该资料')
  await page.getByRole('button', {name: '换个问题'}).click()
  await expect(page.getByText('正在追问：' + title)).toHaveCount(0)
  await ask(page, '在哪里查看一键启动说明？')
  await expect(card.getByText(visibleTitle)).toBeVisible()
  await expect(page).toHaveURL(currentChat)
  const denied = await page.request.post(base + '/api/questions', {data: {text: '实习证明', document}})
  expect(denied.status()).toBe(404)
})

test('本人跨设备看历史，其他账号的读写删除被拒，撤回的旧答复隐藏', async ({page, browser}) => {
  test.skip(!liveDify, '需要真实 Dify 问答服务')
  const document = 'private-history-fixture'
  operations('stage', [], {
    source: 'project-ci', document, version: 'v1', title: '演示历史权限验证',
    category: '办事指引', keywords: ['历史权限验证'], publisher: '演示信息学院',
    audience: '仅测试', audience_roles: ['student'], department: '信息学院',
    effective_on: '2026-01-01', original_url: repo, body: '历史权限验证：只用于演示的记录 PIN-DEMO-499。',
  })
  operations('publish', [document, 'v1'])
  await login(page, 'student01')
  await ask(page, '历史权限验证怎么办')
  await expect(page.getByText(/PIN-DEMO-499/)).toBeVisible()
  const same = await browser.newPage()
  await login(same, 'student01')
  const mine = await (await same.request.get(base + '/api/conversations')).json()
  const id = mine[0].id
  const path = base + '/api/conversations/' + id
  const openHistory = async () => {
    const mobileToggle = same.getByRole('button', {name: '历史对话', exact: true})
    if (await mobileToggle.isVisible()) await mobileToggle.click()
    await same.locator('[data-conversation-id="' + id + '"]').click()
  }
  await openHistory()
  await expect(same.getByText(/PIN-DEMO-499/)).toBeVisible()
  await same.reload()
  await openHistory()
  await expect(same.getByText('历史权限验证怎么办', {exact:true})).toBeVisible()

  const other = await browser.newPage()
  const otherSecret = randomUUID()
  command('-c', [
    'import json,sys,identity; login,password=json.load(sys.stdin); salt,digest=identity.credential(password); ' +
    'db=identity.connect(); db.execute("INSERT INTO accounts(login,role,salt,digest) VALUES(%s,\'student\',%s,%s)", (login,salt,digest)); db.commit()',
  ], ['history-other-student', otherSecret])
  await other.goto(base + '/login')
  await other.getByLabel('学号／工号').fill('history-other-student')
  await other.getByLabel('密码', {exact: true}).fill(otherSecret)
  await other.getByRole('button', {name:'登录',exact:true}).click()
  await expect(other).toHaveURL(base + '/')
  expect(await (await other.request.get(base + '/api/conversations')).json()).toEqual([])
  expect((await other.request.get(path)).status()).toBe(404)
  expect((await other.request.delete(path)).status()).toBe(404)
  expect((await other.request.post(base + '/api/questions', {data:{text:'历史权限验证怎么办',conversation_id:id}})).status()).toBe(404)
  operations('withdraw', [document])
  const after = await (await same.request.get(path)).json()
  expect(after.turns[0].answer.sources).toEqual([])
  expect(after.turns[0].answer.answer).toContain('资料或权限已变化')
  expect(JSON.stringify(after)).not.toContain('PIN-DEMO-499')
  expect((await same.request.delete(path)).ok()).toBeTruthy()
  expect((await same.request.get(path)).status()).toBe(404)
  await same.close()
  await other.close()
})

test('同一账号切换身份不串历史、旧会话撤销、Dify 匿名标识按应用分隔', async ({page, browser}) => {
  const apiPost = (ctx, path, data) => ctx.request.post(base + path, {data})
  await login(page, 'student01')
  expect((await apiPost(page, '/api/session/space', {role:'teacher'})).status()).toBe(403)
  const studentResult = await (await apiPost(page, '/api/questions', {text:'一键启动说明',save_history:true})).json()
  const studentPath = '/api/conversations/' + studentResult.conversation_id
  command('identity.py', ['grant-space', 'student01', 'teacher', '信息学院'])
  try {
    expect((await page.request.get(base + '/api/me')).status()).toBe(401)
    await login(page, 'student01')
    const beforeSwitch = await page.context().cookies()
    await page.locator('summary[aria-label="账号设置"]').click()
    await page.getByRole('button', {name:'切换为教师'}).click()
    await expect(page).toHaveURL(base + '/staff/')
    const former = await browser.newContext()
    await former.addCookies(beforeSwitch)
    expect((await former.request.get(base + studentPath)).status()).toBe(401)
    await former.close()
    expect((await page.request.get(base + studentPath)).status()).toBe(404)
    expect((await page.request.get(base + '/api/staff/insights')).status()).toBe(403)
    const teacher = await (await apiPost(page, '/api/questions', {text:'一键启动说明',save_history:true})).json()
    expect(teacher.conversation_id).not.toBe(studentResult.conversation_id)
    expect((await page.request.get(base + '/api/conversations/' + teacher.conversation_id)).ok()).toBeTruthy()
    await page.getByLabel('账号设置').click()
    await page.getByRole('button', {name:'切换为学生'}).click()
    await expect(page).toHaveURL(base + '/')
    expect((await page.request.get(base + studentPath)).ok()).toBeTruthy()
    expect((await page.request.get(base + '/api/conversations/' + teacher.conversation_id)).status()).toBe(404)

    const values = JSON.parse(command('-c', [
      'import json,os,identity,campus_history; db=identity.connect(); ' +
      'a,b=[{"account_id":r[0]} for r in db.execute("SELECT id FROM accounts WHERE login IN (\'student01\',\'teacher01\') ORDER BY login")]; ' +
      'f=campus_history.provider_user; first=f(db,a,"student_chat"); os.environ["DIFY_STUDENT_CHAT_KEY"]="rotated-test-key"; ' +
      'again=f(db,a,"student_chat"); answer=f(db,a,"teacher_chat"); other=f(db,b,"student_chat"); ' +
      'os.environ["DIFY_STUDENT_CHAT_APP_ID"]="second-test-app"; print(json.dumps([first,again,answer,other,f(db,a,"student_chat")])); db.commit()',
    ]))
    expect(values[0]).toBe(values[1])
    expect(new Set(values).size).toBe(4)
    expect(values[0]).toMatch(/^[0-9a-f-]{36}$/)
    expect(JSON.stringify(values)).not.toContain('student01')
  } finally {
    command('identity.py', ['revoke-space', 'student01', 'teacher'])
  }
})

test('暂停账号撤销已有会话', async ({page}) => {
  await login(page, 'student01')
  const manage = action => command('identity.py', [action, 'student01'])
  manage('disable')
  try {
    expect((await page.request.get(base + '/api/me')).status()).toBe(401)
    expect((await page.request.post(base + '/api/login', {data: {login: 'student01', password: passwords.student01}})).status()).toBe(401)
  } finally {
    manage('enable')
  }
})


test('Apple Design 字体规范使用统一比例和清晰层级', () => {
  const root = resolve(__dirname, '..')
  const design = readFileSync(resolve(root, 'web/apple-design.css'), 'utf8')
  expect(design).toContain('--type-large-title: 2.125rem')
  expect(design).toContain('--type-title-2: 1.375rem')
  expect(design).toContain('--type-body: 1.0625rem')
  expect(design).toContain('--type-footnote: .8125rem')
  expect(design).toContain('--type-caption: .75rem')
  expect(design).toContain('font-weight: 600')
  expect(design).toContain('font-variant-numeric: tabular-nums')
  expect(design).toContain('text-wrap: balance')
  expect(design).toContain('line-height: var(--line-body)')
})

test('Apple Design 无障碍偏好均有对应样式', () => {
  const root = resolve(__dirname, '..')
  const design = readFileSync(resolve(root, 'web/apple-design.css'), 'utf8')
  expect(design).toContain('prefers-contrast: more')
  expect(design).toContain('prefers-reduced-motion: reduce')
  expect(design).toContain('prefers-reduced-transparency: reduce')
  expect(design).toContain('forced-colors: active')
  expect(design).toContain(':focus-visible')
})

test('触摸控件具有至少 44px 的目标区域', () => {
  const root = resolve(__dirname, '..')
  const design = readFileSync(resolve(root, 'web/apple-design.css'), 'utf8')
  expect(design).toContain('min-height: 44px')
  expect(design).toContain('min-width: 44px')
  expect(design).toContain('.wall-tabs button')
  expect(design).toContain('.review-decisions label')
  expect(design).toContain('.submit-form :is(input, select, textarea)')
})

test('普通用户界面不暴露内部智能体和编排实现名称', () => {
  const root = resolve(__dirname, '..')
  const files = [
    'web/Staff.vue',
    'web/TeacherAsk.vue',
    'web/MaterialSubmit.vue',
    'web/MaterialReview.vue',
    'web/CampusWallDashboard.vue'
  ]
  const internalTerms = [
    /\bDify\b/,
    /教师 Agent/,
    /信息 Agent/,
    /Agent 判定/,
    /智能体已提单/,
    /未答量/,
    /去重上榜条目/
  ]
  for (const file of files) {
    const source = readFileSync(resolve(root, file), 'utf8')
    for (const term of internalTerms) expect(source, file + ': ' + term).not.toMatch(term)
  }
})

test('应用入口加载统一设计规范', () => {
  const root = resolve(__dirname, '..')
  const entry = readFileSync(resolve(root, 'web/main.ts'), 'utf8')
  expect(entry).toContain("import './apple-design.css'")
})
