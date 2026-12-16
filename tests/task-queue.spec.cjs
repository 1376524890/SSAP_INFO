const { test, expect } = require('@playwright/test')
const { randomUUID } = require('node:crypto')
const base = process.env.SSAP_UI_URL || 'http://localhost:8080'
async function login(page, login, password) {
  await page.goto(base + '/login')
  await page.getByLabel('学号／工号').fill(login)
  await page.getByLabel('密码', { exact: true }).fill(password)
  await page.getByRole('button', { name: '登录', exact: true }).click()
}
test('教师工作区移除任务和常驻表格工具，服务端限制访问', async ({ page }) => {
  await login(page, 'teacher01', process.env.TEACHER_DEMO_PASSWORD)
  await expect(page).toHaveURL(base + '/staff/')
  await page.goto(base + '/staff/ask')
  await expect(page.locator('#teacher-question')).toBeVisible()
  await expect(page.getByText('任务队列')).toHaveCount(0)
  await expect(page.getByText('业务表格')).toBeHidden()
  await expect(page.getByText('表格分析与导入')).toHaveCount(0)
  expect((await page.request.get(base + '/api/admin/tasks')).status()).toBe(403)
  expect((await page.request.get(base + '/api/admin/maintenance')).status()).toBe(403)
  await page.goto(base + '/profile')
  await expect(page.getByLabel('联系电话')).toBeVisible()
})

test('独立测试环境的管理员首次登录、任务调度和取消', async ({ page }) => {
  test.skip(process.env.SSAP_ADMIN_TEST !== 'isolated', '仅可在新建的独立数据库执行')
  const password = randomUUID()
  await login(page, 'admin', process.env.SSAP_ADMIN_PASSWORD)
  await expect(page).toHaveURL(base + '/password')
  expect((await page.request.get(base + '/api/admin/tasks')).status()).toBe(401)
  await page.getByLabel('当前密码').fill(process.env.SSAP_ADMIN_PASSWORD)
  await page.getByLabel('新密码', { exact: true }).fill(password)
  await page.getByLabel('确认新密码').fill(password)
  await page.getByRole('button', { name: '修改并重新登录' }).click()
  await expect(page).toHaveURL(base + '/login')
  await login(page, 'admin', password)
  await expect(page).toHaveURL(base + '/admin/')
  await expect(page.getByRole('heading', { name: '问答活跃度' })).toBeVisible()
  const originalViewport = page.viewportSize()
  await page.setViewportSize({ width: 1920, height: 958 })
  const layout = await page.evaluate(() => ({
    left: document.querySelector('.console .layout > nav').getBoundingClientRect().left,
    right: document.querySelector('.console .layout > main').getBoundingClientRect().right,
    viewport: window.innerWidth,
  }))
  expect(layout.left).toBe(0)
  expect(layout.right).toBe(layout.viewport)
  if (originalViewport) await page.setViewportSize(originalViewport)
  for (const [view, title] of Object.entries({
    ai: '保存配置',
    materials: '搜索',
  })) {
    await page.goto(base + '/admin/?view=' + view)
    await expect(page.getByRole('button', { name: title, exact: true })).toBeVisible()
  }
  const plan = page.getByRole('dialog', {name:'定时任务配置'})
  await expect(plan).toBeHidden()
  await page.getByRole('button',{name:'定时任务配置'}).click()
  await plan.getByLabel('执行频率').selectOption('weekly')
  await plan.getByLabel('执行日期').selectOption('5')
  await plan.locator('input[type=time]').fill('04:35')
  await plan.getByText('保存设置').click()
  await expect(plan).toBeHidden()
  const saved = await (await page.request.get(base+'/api/admin/maintenance')).json()
  expect(saved).toMatchObject({frequency:'weekly',weekday:5,clock:'04:35'})
  await page.reload()
  await page.getByRole('button',{name:'定时任务配置'}).click()
  await expect(plan.locator('input[type=time]')).toHaveValue('04:35')
  await plan.getByLabel('执行频率').selectOption('off')
  await plan.getByText('取消').click()
  expect((await (await page.request.get(base+'/api/admin/maintenance')).json()).frequency).toBe('weekly')
  await page.goto(base + '/admin/?view=accounts')
  await expect(page.locator('summary').filter({ hasText: '添加账号' })).toBeVisible()
  const root = 'https://ie.cufe.edu.cn/'
  const headers = { Origin: base }
  const response = await page.request.post(base + '/api/admin/tasks', {
    headers,
    data: { root, depth: 1, page_limit: 1 },
  })
  expect(response.ok(), await response.text()).toBeTruthy()
  const { id } = await response.json()
  await page.goto(base + '/admin/?view=tasks')
  const article = page.locator('article').filter({ hasText: root })
  await expect(article).toBeVisible()
  for (const name of ['数据分析','态势研判','知识归档','过期清理','维护记录']) {
    await expect(page.getByRole('button',{name,exact:true})).toBeVisible()
  }
  await expect(article.locator('input[type=time]')).toHaveCount(0)
  await article.getByText('定时任务配置').click()
  await plan.getByLabel('执行频率').selectOption('daily')
  await plan.locator('input[type=time]').fill('16:45')
  await plan.getByText('保存设置').click()
  await expect(plan).toBeHidden()
  await expect(article.getByText(/每日 16:45/)).toBeVisible()
  page.once('dialog', (d) => d.dismiss())
  await article.getByText('取消任务').click()
  await expect(article).toBeVisible()
  page.once('dialog', (d) => d.accept())
  await article.getByText('取消任务').click()
  await expect(article).toHaveCount(0)
  const queue = await (await page.request.get(base + '/api/admin/tasks')).json()
  expect(queue.items.some((i) => i.kind === '信息采集' && i.id === id)).toBeFalsy()
})
