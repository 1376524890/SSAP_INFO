const {test, expect} = require('@playwright/test')
const base = process.env.SSAP_UI_PREVIEW_URL || 'http://localhost:8080'
const wall = '/staff/?view=campus-wall'

async function signIn(page, role = 'teacher') {
  await page.goto(base + '/login')
  await page.getByLabel('学号／工号').fill(role + '01')
  await page.getByLabel('密码', {exact:true}).fill(process.env[role.toUpperCase() + '_DEMO_PASSWORD'])
  await page.getByRole('button', {name:'登录', exact:true}).click()
  await page.waitForURL(base + (role === 'teacher' ? '/staff/' : '/'))
}

test('校园议题未采集时显示空状态，只提供真实数据刷新', async ({page}) => {
  await signIn(page)
  const calls = []
  page.on('request', r => { if (new URL(r.url()).pathname.startsWith('/api/')) calls.push(new URL(r.url()).pathname) })
  await page.goto(base + wall)
  await expect(page.getByRole('heading',{name:'尚未收到榜单数据'})).toBeVisible()
  await expect(page.getByText('模拟数据',{exact:true})).toHaveCount(0)
  await page.getByRole('button',{name:'本周',exact:true}).click()
  await page.getByRole('button',{name:'议题深挖'}).click()
  await expect(page.getByRole('button',{name:/模拟数据|退出预览/})).toHaveCount(0)
  await page.getByRole('button',{name:'刷新',exact:true}).click()
  await expect(page.getByRole('button',{name:'本周',exact:true})).toHaveAttribute('aria-pressed','true')
  await expect(page.getByRole('button',{name:'议题深挖'})).toHaveAttribute('aria-current','page')
  await expect(page.getByRole('heading',{name:'尚未收到榜单数据'})).toBeVisible()
  expect(calls).toContain('/api/staff/campus-wall/dashboard')
  expect(calls.every(path => ['/api/me', '/api/staff/campus-wall/dashboard'].includes(path))).toBeTruthy()
})

test('视图、时间与关键词联动，缺测断开且依据与段落一致', async ({page}) => {
  await signIn(page)
  await page.route('**/api/staff/campus-wall/dashboard*', route =>
    route.fulfill({json:require('./wall-response.cjs')(new URL(route.request().url()))}))
  await page.goto(base + wall)
  await page.getByRole('button',{name:'自习室',exact:true}).click()
  await expect(page.getByLabel('议题筛选')).toHaveValue('study')
  await page.getByRole('button',{name:'本周',exact:true}).click()
  await expect(page.getByRole('img',{name:'议题上榜趋势'})).toContainText('周一')
  await page.getByRole('button',{name:'今日',exact:true}).click()
  await page.getByRole('button',{name:'讲座',exact:true}).click()
  await page.getByRole('button',{name:'查看议题'}).click()
  await expect(page.getByRole('button',{name:'议题深挖'})).toHaveAttribute('aria-current','page')
  await expect(page.getByLabel('议题筛选')).toHaveValue('event')
  const graphic = page.getByRole('img',{name:'排名轨迹'})
  await expect(graphic).toBeVisible()
  // The test response deliberately omits the second observation and the final one for this series.
  const path = await graphic.locator('path').getAttribute('d')
  expect((path.match(/M/g) || []).length).toBe(2)
  await expect(page.locator('.wall-analysis')).toContainText('最后一个时点未上报')
  await expect(page.locator('.wall-analysis')).toContainText('第 10 名')
  await page.getByRole('button',{name:'查看依据'}).click()
  await expect(page.locator('.wall-evidence-details')).toContainText('14:30')
  await expect(page.getByRole('region', {name:'榜单证据',exact:true})).toBeFocused()
  if (process.env.SSAP_WALL_SCREENSHOTS) await page.screenshot({path:process.env.SSAP_WALL_SCREENSHOTS + '/detail.png',fullPage:true})
  for (const width of [320, 390, 768]) {
    await page.setViewportSize({width,height:844})
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width)
  }
})

test('教师顶栏在页面滚动后仍固定于视口顶部', async ({page}) => {
  await page.setViewportSize({width: 1100, height: 440})
  await signIn(page)
  const banner = page.getByRole('banner')
  await expect(banner).toBeVisible()
  await expect(page.getByRole('link', {name:'今日榜', exact:true})).toHaveAttribute('aria-current', 'true')
  await page.getByRole('link', {name:'本周榜', exact:true}).click()
  await expect(banner.getByRole('link', {name:'校园议题观察'})).toHaveAttribute('href', /board=week/)
  await page.setViewportSize({width:1100, height:240})
  await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight))
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBeGreaterThan(0)
  expect((await banner.boundingBox()).y).toBe(0)
  const navigation = banner.getByRole('navigation', {name:'教师工作台导航'})
  await expect(navigation.getByRole('link', {name:'议题看板'})).toHaveAttribute('aria-current', 'page')
  await expect(navigation.getByRole('link', {name:'校园议题观察'})).toBeVisible()
  await page.setViewportSize({width:390, height:844})
  const account = page.getByLabel('账号设置')
  const login = account.getByText('teacher01', {exact:true})
  await expect(login).toBeVisible()
  expect(await login.evaluate(element => element.scrollWidth)).toBeLessThanOrEqual(
    await login.evaluate(element => element.clientWidth))
  await account.click()
  await expect(page.getByRole('button', {name:'退出登录'})).toBeVisible()
  await account.press('Escape')
  await expect(account).toBeFocused()
})

test('学生账号不能读取校园议题数据', async ({page}) => {
  await signIn(page, 'student')
  expect((await page.request.get(base + '/api/staff/campus-wall/dashboard')).status()).toBe(403)
})

test('新版采集上报进入教师看板，重复提交保持幂等', async ({page, request}) => {
  test.setTimeout(260000)
  await signIn(page)
  const {randomUUID} = require('node:crypto')
  const observed = new Date()
  const collectedAt = observed.toISOString()
  const entries = Array.from({length:12}, (_, index) => ({
    external_id: String(index).padStart(64, '0'), content_hash: String(index).padStart(64, '0'),
    source: 'campus-wall-alumni-circle', rank: index + 1, content: '实习证明办理 ' + index,
    published_at: collectedAt, published_precision: 'minute', collected_at: collectedAt, view_count: null,
    like_count: null, comment_count: null, interaction_count: null, extraction_method: 'page_text',
    confidence: 1, needs_review: false, flags: [], page_text: {}, verified_by: '',
  }))
  entries.push({...entries[0], external_id: 'f'.repeat(64), rank: 13, content: '待复核的帖子',
    published_at: null, published_precision: null, confidence: 0.8, needs_review: true, flags: ['unreadable_time']})
  const headers = {Authorization:'Bearer ' + process.env.SSAP_TEST_WALL_SCHOOL_TOKEN}
  const data = {schema_version:3, run_id:randomUUID(), scope:'全校', board:'today',
    observed_at:observed.toISOString(), limit:150, status:'complete', entries}
  const intake = base + '/api/intake/campus-wall/observations'
  expect((await request.post(intake, {data})).status()).toBe(401)
  expect((await request.post(intake, {data:{...data, scope:'信息学院'},headers})).status()).toBe(403)
  expect(await (await request.post(intake, {data,headers})).json()).toMatchObject({duplicate:false})
  expect(await (await request.post(intake, {data,headers})).json()).toMatchObject({duplicate:true})
  expect((await request.post(intake, {data:{...data,limit:160},headers})).status()).toBe(409)
  await page.goto(base + wall)
  if (process.env.SSAP_TEST_DIFY_WALL === '1') {
    await expect(page.getByRole('heading', {name:/议题上榜趋势|本次榜单议题/})).toBeVisible({timeout:240000})
    const payload = await (await page.request.get(base + '/api/staff/campus-wall/dashboard')).json()
    expect(payload.data).toMatchObject({scope:'全校',catalogId:expect.any(Number),sourceRunId:data.run_id})
    expect(payload.data.summary.length).toBeGreaterThan(3)
    expect(payload.data.notice).toContain('采集 13 条')
    expect(payload.data.notice).toContain('其中 12 条可用于议题识别')
    await page.getByRole('link', {name:'议题看板', exact:true}).click()
    await expect(page.locator('.staff-dashboard')).toContainText('快照 ' + payload.data.resultId)
    for (const topic of payload.data.composition) {
      const row = page.locator('.topic-rank tbody tr').filter({hasText:topic.label})
      await expect(row.locator('td').first()).toHaveText(String(topic.count))
      await row.getByRole('button').click()
      await expect(page.locator('.focus-work')).toContainText(payload.data.analysisByTopic[topic.label])
    }
  } else {
    await expect(page.getByRole('heading', {name:'分析服务尚未配置'})).toBeVisible()
    const payload = await (await page.request.get(base + '/api/staff/campus-wall/dashboard')).json()
    expect(payload.latestObservation.sample_count).toBe(13)
  }
})
