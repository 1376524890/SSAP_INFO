const { test, expect } = require('@playwright/test')
const { execFileSync } = require('node:child_process')
const { randomUUID } = require('node:crypto')

const base = process.env.SSAP_UI_URL || 'http://localhost:8080'
const token = process.env.SSAP_TEST_INGEST_TOKEN
const password = process.env.TEACHER_DEMO_PASSWORD
const sourceUrl = 'https://github.com/1376524890/SSAP_INFO'

function operations(args, payload) {
  const python = process.env.SSAP_TEST_PYTHON
  const command = ['campus_operations.py', '--operator', 'teacher-review-regression', ...args]
  return execFileSync(python || 'docker', python ? command : ['compose', 'exec', '-T', 'app', 'python', ...command], {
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
  await expect(page.getByText(/索引同步失败/)).toBeVisible()
  const accepted = await page.request.get(base + '/api/staff/material-reviews/' + second.ticket_id)
  expect(await accepted.json()).toMatchObject({ status: 'approved', revision: 2, publication_status: 'index_failed' })
})
