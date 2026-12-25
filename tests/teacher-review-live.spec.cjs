const { test, expect } = require('@playwright/test')
const { execFileSync } = require('node:child_process')
const { randomUUID } = require('node:crypto')

const base = process.env.SSAP_UI_URL || 'http://localhost:8080'
const token = process.env.SSAP_TEST_INGEST_TOKEN
const password = process.env.TEACHER_DEMO_PASSWORD
const sourceUrl = 'https://github.com/1376524890/SSAP_INFO'

function operations(args, payload) {
  const python = process.env.SSAP_TEST_PYTHON
  const command = ['-m', 'campus.operations', '--operator', 'teacher-review-regression', ...args]
  return execFileSync(python || 'docker', python ? command : ['compose', 'run', '--rm', '--no-deps', '-T', '-e', 'DATABASE_URL=postgresql://demo@db/demo', 'migrate', 'python', ...command], {
    encoding: 'utf8',
    input: payload && JSON.stringify(payload),
  })
}

test('真实教师审核：退回、再提、同意；无索引时不能发布', async ({ page, request }) => {
  if (!token || !password) throw new Error('需要隔离环境的审核测试凭据和教师密码')
  const marker = randomUUID().slice(0, 8)
  const source = 'review-ci-' + marker
  const teacher = 'teacher01'
  operations(['register-source'], {
    key: source, name: '合成审核资料', kind: '人工补充', owner: '自动回归',
    homepage: sourceUrl, department: '信息学院', cadence: '测试',
  })
  operations(['grant-material-review', teacher, '--department', '信息学院'])

  const title = '合成审核资料 ' + marker
  async function submit(version, body) {
    const response = await request.post(base + '/api/dify/ingest/tickets', {
      headers: { Authorization: 'Bearer ' + token },
      data: {
        source_id: source, document: source, version, run_id: randomUUID(), source_url: sourceUrl,
        document_text: body, title, category: '办事指引', audience: 'student',
        effective_on: '2026-01-01', summary: '记录测试资料办理方法和所需材料。',
        search_summary: '记录测试资料办理方法和所需材料。', keywords: ['测试资料', '办理材料'],
        extraction_confidence: 'high', source_verification: 'verified', is_synthetic: true,
      },
    })
    expect(response.status()).toBe(200)
    return response.json()
  }

  const first = await submit('v1', '合成资料初稿，请携带申请表。')
  await page.goto(base + '/login')
  await page.getByLabel('学号／工号').fill(teacher)
  await page.getByLabel('密码', {exact: true}).fill(password)
  await page.getByRole('button', { name: '登录', exact: true }).click()
  await expect(page).toHaveURL(base + '/staff/')
  await page.goto(base + '/staff/materials?view=review')
  await page.getByRole('button', { name: new RegExp(title) }).click()
  await page.getByText('展开资料正文').click()
  await expect(page.getByText('合成资料初稿，请携带申请表。')).toBeVisible()
  await page.getByRole('radio', { name: '退回修改' }).check()
  await page.getByRole('textbox', { name: /审核意见/ }).fill('补充办理地点。')
  await page.getByRole('button', { name: '确认提交' }).click()
  await expect(page.getByText(/审核决定已登记/)).toBeVisible()
  const returned = await page.request.get(base + '/api/staff/material-reviews/' + first.ticket_id)
  expect(await returned.json()).toMatchObject({ status: 'needs_edit', revision: 2, publication_status: 'not_published' })

  const second = await submit('v2', '合成资料第二版，请到测试办公地点提交申请表。')
  expect(second.ticket_id).not.toBe(first.ticket_id)
  await page.setViewportSize({ width: 390, height: 844 })
  await page.getByRole('button', { name: '刷新', exact: true }).click()
  await page.getByRole('button', { name: new RegExp(title) }).click()
  await expect(page.getByText(/前一版本 v1，本次提交 v2.*正文/)).toBeVisible()
  await page.getByRole('radio', { name: '同意入库' }).check()
  await page.getByRole('button', { name: '确认提交' }).click()
  await expect(page.getByText(/搜索内容更新失败/)).toBeVisible()
  const accepted = await page.request.get(base + '/api/staff/material-reviews/' + second.ticket_id)
  expect(await accepted.json()).toMatchObject({ status: 'approved', revision: 2, publication_status: 'index_failed' })
})

test('教师查看地点变化并登记未来生效版本', async ({ page, request }) => {
  if (!token || !password) throw new Error('需要隔离环境的审核测试凭据和教师密码')
  const key = 'transcript-ci-' + randomUUID().slice(0, 8)
  const title = '成绩单指引 ' + key
  const today = new Date().toLocaleDateString('sv-SE', { timeZone: 'Asia/Shanghai' })
  const tomorrow = new Date(Date.now() + 86400000).toLocaleDateString('sv-SE', { timeZone: 'Asia/Shanghai' })
  const body = (day, floor) => `# ${title}\n生效日期：${day}\n办理地点：行政楼${floor}\n办理时限：三天`
  operations(['register-source'], {
    key, name: '教务处', kind: '官方数据', owner: '教务处',
    homepage: sourceUrl, department: '信息学院', cadence: '按需更新',
  })
  operations(['grant-material-review', 'teacher01', '--department', '信息学院'])
  operations(['stage'], {
    document: key, source: key, version: 'v4', title, category: '办事指引', keywords: ['成绩单'],
    publisher: '教务处', audience: '学生', audience_roles: ['student'], department: '信息学院',
    original_url: sourceUrl, effective_on: today, body: body(today, '一层'),
  })
  operations(['publish', key, 'v4'])

  async function ingest(version, day, floor) {
    return request.post(base + '/api/dify/ingest/tickets', {
      headers: { Authorization: 'Bearer ' + token },
      data: { source_id: key, document: key, version, run_id: randomUUID(), source_url: sourceUrl,
        document_text: body(day, floor), title, category: '办事指引', audience: 'student', effective_on: day,
        summary: '说明学生申请成绩单的办理时限、办理地点及生效时间。',
        search_summary: '成绩单办事指引。', keywords: ['成绩单', '办理地点'],
        extraction_confidence: 'high', source_verification: 'verified' },
    })
  }
  const duplicate = await ingest('v5', today, '一层')
  expect(duplicate.status()).toBe(409)
  expect(await duplicate.json()).toMatchObject({ detail: { code: 'duplicate_material' } })
  const submitted = await ingest('v5', tomorrow, '二层')
  expect(submitted.status()).toBe(200)
  const { ticket_id: ticketId } = await submitted.json()

  await page.goto(base + '/login')
  await page.getByLabel('学号／工号').fill('teacher01')
  await page.getByLabel('密码', {exact: true}).fill(password)
  await page.getByRole('button', { name: '登录', exact: true }).click()
  await expect(page).toHaveURL(base + '/staff/')
  await page.goto(base + '/staff/materials?view=review&ticket=' + ticketId)
  await expect(page.getByRole('heading', { name: '代码计算的版本变化' })).toBeVisible()
  await page.getByText(/办理地点.*行政楼一层 → 行政楼二层/).click()
  await expect(page.getByText('办理地点：行政楼一层', { exact: true })).toBeVisible()
  await expect(page.getByText('办理地点：行政楼二层', { exact: true })).toBeVisible()
  await page.getByRole('radio', { name: '同意入库' }).check()
  await expect(page.getByText(/版本 v4 将不再被学生检索到/)).toBeVisible()
  await page.getByLabel('生效方式').selectOption('scheduled')
  await page.getByRole('button', { name: '确认提交' }).click()
  await expect(page.getByText(/已安排定时生效/)).toBeVisible()
  const accepted = await page.request.get(base + '/api/staff/material-reviews/' + ticketId)
  expect(await accepted.json()).toMatchObject({
    status: 'approved', publication_status: 'scheduled', publication_mode: 'scheduled',
    current_version: { version: 'v4' },
  })
})

test('教师用中文来源名称登记资料来源', async ({ page }) => {
  if (!password) throw new Error('需要隔离环境的教师密码')
  operations(['grant-material-review', 'teacher01', '--department', '信息学院'])
  // A name made only of Chinese characters has no readable slug; it differs on every run.
  const chinese = prefix => prefix + [...randomUUID().slice(0, 8)]
    .map(char => '零一二三四五六七八九十甲乙丙丁戊'[parseInt(char, 16)]).join('')
  const generated = /^source-[0-9a-f]{8}$/
  await page.goto(base + '/login')
  await page.getByLabel('学号／工号').fill('teacher01')
  await page.getByLabel('密码', {exact: true}).fill(password)
  await page.getByRole('button', { name: '登录', exact: true }).click()
  await expect(page).toHaveURL(base + '/staff/')
  await page.goto(base + '/staff/materials?view=submit')
  const key = page.getByLabel(/来源标识/)
  const register = page.getByRole('button', { name: '登记并选用此来源' })
  await page.getByText('登记新的资料来源').click()
  await page.getByLabel('来源名称').fill(chinese('信息学院官网'))
  await expect(key).toHaveValue(generated)
  await page.getByLabel('发布单位').fill('信息学院')
  await page.getByLabel('来源主页').fill('https://ie.cufe.edu.cn/')
  const [registered] = await Promise.all([
    page.waitForResponse(response => response.request().method() === 'POST'
      && response.url() === base + '/api/staff/material-sources'),
    register.click(),
  ])
  expect(registered.status()).toBe(200)
  const source = await registered.json()
  expect(source.source_id).toMatch(generated)
  await expect(page.getByLabel('指定已登记的来源')).toHaveValue(source.source_id)

  // A key typed by hand must still follow the server's pattern before it is sent.
  await page.getByText('登记新的资料来源').click()
  await page.getByLabel('来源名称').fill(chinese('教务处'))
  await expect(key).toHaveValue(generated)
  await expect(key).not.toHaveValue(source.source_id)
  await page.getByLabel('发布单位').fill('教务处')
  await page.getByLabel('来源主页').fill('https://ie.cufe.edu.cn/')
  await key.fill('教务处')
  await expect(register).toBeDisabled()
  await expect(page.getByText(/来源标识需以小写字母或数字开头/)).toBeVisible()

  // A request the server refuses is reported in red under the form and in a dialog.
  await key.fill(source.source_id)
  const [duplicate] = await Promise.all([
    page.waitForResponse(response => response.request().method() === 'POST'
      && response.url() === base + '/api/staff/material-sources'),
    register.click(),
  ])
  expect(duplicate.status()).toBe(409)
  const dialog = page.getByRole('dialog', { name: '操作未成功' })
  await expect(dialog.getByText('该来源标识已登记，请直接选用')).toBeVisible()
  await dialog.getByRole('button', { name: '知道了' }).click()
  await expect(dialog).toBeHidden()
  await expect(page.getByRole('alert').filter({ hasText: '该来源标识已登记，请直接选用' })).toHaveCSS('color', 'rgb(164, 54, 38)')
})
