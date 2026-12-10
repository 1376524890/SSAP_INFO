const {test, expect} = require('@playwright/test')
const base = process.env.SSAP_UI_PREVIEW_URL || 'http://localhost:8080'
const wall = '/staff/?view=campus-wall'

async function teacher(page, insights = true) {
  await page.route('**/api/me', route => route.fulfill({json:{
    role:'teacher', login:'teacher-preview', department:'信息学院', position:'辅导员',
    insights, review:false, spaces:[],
  }}))
}

test('校园议题默认待接入，模拟预览显式开启并可退出', async ({page}) => {
  await teacher(page)
  const calls = []
  page.on('request', r => { if (new URL(r.url()).pathname.startsWith('/api/')) calls.push(new URL(r.url()).pathname) })
  await page.goto(base + wall)
  await expect(page.getByRole('heading',{name:'暂无已发布的校园议题研判'})).toBeVisible()
  await expect(page.getByText('模拟数据',{exact:true})).toHaveCount(0)
  await page.getByRole('button',{name:'查看模拟数据'}).click()
  await expect(page.getByText('模拟数据',{exact:true})).toBeVisible()
  await expect(page.getByRole('img',{name:'议题上榜趋势'})).toBeVisible()
  await expect(page.getByRole('heading',{name:'关键词'})).toBeVisible()
  await expect(page.getByRole('heading',{name:'主题构成'})).toBeVisible()
  await expect(page.getByRole('button',{name:'数据覆盖',exact:true})).toHaveCount(0)
  if (process.env.SSAP_WALL_SCREENSHOTS) await page.screenshot({path:process.env.SSAP_WALL_SCREENSHOTS + '/overview.png',fullPage:true})
  await page.getByRole('button',{name:'退出预览'}).click()
  await expect(page.getByRole('heading',{name:'暂无已发布的校园议题研判'})).toBeVisible()
  expect(calls).toEqual(['/api/me'])
})

test('视图、时间、榜单与关键词联动，缺测断开且依据与段落一致', async ({page}) => {
  await teacher(page)
  await page.goto(base + wall)
  await page.getByRole('button',{name:'查看模拟数据'}).click()
  await page.getByRole('button',{name:'自习室',exact:true}).click()
  await expect(page.getByLabel('议题筛选')).toHaveValue('study')
  await page.getByRole('button',{name:'本周',exact:true}).click()
  await expect(page.getByRole('img',{name:'议题上榜趋势'})).toContainText('周一')
  await page.getByLabel('来源榜单').selectOption('b')
  await page.getByRole('button',{name:'今日',exact:true}).click()
  await page.getByRole('button',{name:'讲座',exact:true}).click()
  await page.getByRole('button',{name:'查看议题'}).click()
  await expect(page.getByRole('button',{name:'议题深挖'})).toHaveAttribute('aria-current','page')
  await expect(page.getByLabel('议题筛选')).toHaveValue('event')
  const graphic = page.getByRole('img',{name:'排名轨迹'})
  await expect(graphic).toBeVisible()
  // The demo deliberately omits the second observation and the final one for this series.
  const path = await graphic.locator('path').getAttribute('d')
  expect((path.match(/M/g) || []).length).toBe(2)
  await expect(page.locator('.wall-analysis')).toContainText('最后一个时点未上报')
  await expect(page.locator('.wall-analysis')).toContainText('第 10 名')
  await page.getByRole('button',{name:'查看依据'}).click()
  await expect(page.locator('.wall-evidence-details')).toContainText('14:30 · 未上报')
  await page.getByLabel('来源榜单').selectOption('a')
  await expect(page.locator('.wall-analysis')).toContainText('从09:00的第 7 名变化到14:30的第 2 名')
  if (process.env.SSAP_WALL_SCREENSHOTS) await page.screenshot({path:process.env.SSAP_WALL_SCREENSHOTS + '/detail.png',fullPage:true})
  for (const width of [320, 390, 768]) {
    await page.setViewportSize({width,height:844})
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width)
  }
})

test('无研判权限时不显示入口或模拟数据', async ({page}) => {
  await teacher(page,false)
  await page.goto(base + wall)
  await expect(page.getByText('当前账号没有研判数据权限。')).toBeVisible()
  await expect(page.getByRole('link',{name:'校园议题观察'})).toHaveCount(0)
  await expect(page.getByRole('button',{name:'查看模拟数据'})).toHaveCount(0)
})
