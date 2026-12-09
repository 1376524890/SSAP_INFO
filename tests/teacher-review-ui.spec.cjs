const { test, expect } = require('@playwright/test')
const base = process.env.SSAP_UI_URL || 'http://localhost:8080'
const root = '/api/staff/material-reviews'
const profile = {login:'teacher01', role:'teacher', available_roles:['teacher'], home:'/staff/', department:'信息学院', position:'辅导员', insights:true}
const initial = {
  id:'one', title:'实习证明办理说明（样例）', category:'办事指引', source_name:'教务处（测试）',
  submitted_at:'2026-12-08T09:00:00+08:00', status:'pending', revision:3, department:'信息学院',
  audience:'本科生', effective_on:'2026-12-01', expires_on:null, source_url:'https://example.invalid/sample',
  summary:'实习证明由学院办公室受理。', document_text:'请提交实习协议与申请表。', version_note:'新增办理材料。', quality_flags:['核对生效日期。'],
  reviewer_note:null, can_decide:true, publication_status:'not_published',
}

test.beforeEach(async ({page}) => {
  if (!process.env.SSAP_UI_PREVIEW_URL) {
    await page.goto(base + '/login')
    await page.getByLabel('学号／工号').fill('teacher01')
    await page.getByLabel('密码', {exact:true}).fill(process.env.TEACHER_DEMO_PASSWORD)
    await page.getByRole('button',{name:'登录',exact:true}).click()
    await expect(page).toHaveURL(base + '/staff/')
  }
  await page.route('**/api/me', route => route.fulfill({json:profile}))
})

async function openReview(page) {
  await page.goto(base + '/staff/materials?view=review')
  await expect(page.getByRole('heading', {name:'审核工单'})).toBeVisible()
}

test('看板以同期图和明细为中心；少样本不补零，桌面和手机无横向溢出', async ({page}) => {
  const topics = [
    {topic:'实习证明',count:21,unanswered:null,change:1,work:'核对适用条件。',sources:[]},
    {topic:'其他议题',count:19,unanswered:null,change:null,work:'仅作合计观察。',sources:[]},
  ]
  let empty = false
  await page.route('**/api/staff/insights', route => route.fulfill({json:{threshold:5,definitions:[],reports:[
    {start:'2026-12-07',end:'2026-12-09',total:empty?0:40,topics:empty?[]:topics},
    {start:'2026-11-30',end:'2026-12-06',total:51,topics:[{...topics[0],count:32}]},
    {start:'2026-11-23',end:'2026-11-29',total:0,topics:[]},
  ]}}))
  await page.setViewportSize({width:1366,height:900})
  await page.goto(base + '/staff/')
  const chart = page.getByRole('figure')
  await expect(chart).toContainText('上周同期20')
  await expect(chart).not.toContainText('32')
  const table = page.getByRole('table',{name:'本周议题明细'})
  await expect(table).toContainText('52.5%')
  const [main,aside] = await Promise.all([page.locator('.trend-panel').boundingBox(),page.locator('.topic-focus').boundingBox()])
  expect(main.height).toBeGreaterThan(aside.height)
  if (process.env.SSAP_SCREENSHOTS) await page.screenshot({path:process.env.SSAP_SCREENSHOTS+'/teacher-dashboard.png', fullPage:true})
  await page.getByLabel('选择观察议题').selectOption('其他议题')
  await expect(chart).toContainText('上周同期不可比')
  const path = page.url()
  const internship = table.getByRole('button', {name:'观察实习证明'})
  await internship.focus()
  await internship.press('Enter')
  await expect(chart).toContainText('上周同期20')
  await expect(internship).toHaveAttribute('aria-pressed', 'true')
  const rest = table.getByRole('row', {name:/其他议题/})
  await rest.getByRole('cell', {name:'19',exact:true}).click()
  await expect(chart).toContainText('上周同期不可比')
  await expect(page.getByLabel('选择观察议题')).toHaveValue('其他议题')
  expect(page.url()).toBe(path)
  for (const width of [390,320]) {
    await page.setViewportSize({width,height:820})
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  }
  await page.setViewportSize({width:1366,height:900})
  await page.getByRole('link',{name:'查看跨周趋势'}).click()
  await expect(page.getByRole('heading',{name:'最近四个统计周'})).toBeVisible()
  await expect(page.getByRole('img',{name:'按周统计的事件数，具体数值见下方'})).toBeVisible()
  await page.getByLabel('趋势议题').selectOption('total')
  await expect(page.getByLabel('各周期数据')).toContainText('暂无可展示')
  empty = true
  await page.goto(base + '/staff/')
  await expect(table).toContainText('暂无可展示数据')
  await expect(page.getByText('本周暂无达到展示门槛的议题。')).toBeVisible()
})

test('看板加载保留主区，失败可就地重试', async ({page}) => {
  let attempt = 0
  let release
  await page.route('**/api/staff/insights', async route => {
    attempt++
    if (attempt === 1) {
      await new Promise(resolve => { release = resolve })
      return route.fulfill({status:503, json:{detail:'测试：研判数据不可用'}})
    }
    return route.fulfill({json:{threshold:10, definitions:[], reports:[
      {start:'2026-12-07',end:'2026-12-09',total:0,topics:[]},
    ]}})
  })
  await page.goto(base + '/staff/')
  const placeholder = page.locator('.dashboard-placeholder')
  await expect(placeholder.getByRole('status')).toContainText('正在加载研判数据')
  await expect.poll(() => Boolean(release)).toBe(true)
  release()
  await expect(placeholder.getByRole('alert')).toContainText('研判数据暂未加载')
  await page.getByRole('button', {name:'重新加载'}).click()
  await expect(page.getByRole('table', {name:'本周议题明细'})).toContainText('暂无可展示数据')
  expect(attempt).toBe(2)
})

for (const expected of ['approved','needs_edit','rejected']) {
  test('模拟接口：教师可提交 ' + expected + '，审核与发布状态分开', async ({page}) => {
    let ticket = {...initial}
    let count = 0
    await page.route('**'+root+'?*', route => route.fulfill({json:{items:ticket.status==='pending'?[ticket]:[],next_cursor:null}}))
    await page.route('**'+root+'/one', route => route.fulfill({json:ticket}))
    await page.route('**'+root+'/one/decision', route => {
      count++
      expect(route.request().method()).toBe('POST')
      expect(route.request().postDataJSON()).toEqual({decision:expected,expected_revision:3,reviewer_note:expected==='approved'?'':'说明理由'})
      ticket = {...ticket,status:expected,revision:4,can_decide:false,publication_status:expected==='approved'?'indexing':'not_published'}
      return route.fulfill({json:ticket})
    })
    await page.setViewportSize({width:1366,height:1050})
    await openReview(page)
    await page.getByRole('button',{name:/实习证明办理说明/}).click()
    await page.getByText('展开资料正文').click()
    await expect(page.getByText('请提交实习协议与申请表。')).toBeVisible()
    if (process.env.SSAP_SCREENSHOTS && expected==='approved') await page.screenshot({path:process.env.SSAP_SCREENSHOTS+'/teacher-review.png',fullPage:true})
    await page.setViewportSize({width:390,height:850})
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    await page.getByRole('radio',{name:{approved:'同意入库',needs_edit:'退回修改',rejected:'拒绝入库'}[expected]}).check()
    if (expected !== 'approved') {
      await page.getByRole('button',{name:'确认提交'}).click()
      await expect(page.getByText('退回或拒绝时，请填写具体原因。')).toBeVisible()
      expect(count).toBe(0)
      await page.getByRole('textbox',{name:/审核意见/}).fill('说明理由')
    }
    await page.getByRole('button',{name:'确认提交'}).click()
    await expect(page.getByText(/审核决定已登记/)).toBeVisible()
    await expect(page.getByText(expected==='approved'?/正在同步索引/:/未发布/)).toBeVisible()
    await expect(page.getByRole('button',{name:'确认提交'})).toHaveCount(0)
    expect(count).toBe(1)
    await expect(page.getByText('当前筛选下没有工单。')).toBeVisible()
  })
}

test('未接入和未授权不会被当作没有工单', async ({page}) => {
  let status = 404
  await page.route('**'+root+'?*', route => route.fulfill({status,json:{detail:'not available'}}))
  await openReview(page)
  await expect(page.getByText(/服务尚未接入/)).toBeVisible()
  await expect(page.getByRole('button',{name:'确认提交'})).toHaveCount(0)
  status = 403
  await page.getByRole('button',{name:'刷新',exact:true}).click()
  await expect(page.getByText(/没有此范围的资料审核权限/)).toBeVisible()
})

test('并发冲突要重新加载，不能二次直接提交', async ({page}) => {
  await page.route('**'+root+'?*', route => route.fulfill({json:{items:[initial],next_cursor:null}}))
  await page.route('**'+root+'/one', route => route.fulfill({json:initial}))
  await page.route('**'+root+'/one/decision', route => route.fulfill({status:409,json:{}}))
  await openReview(page)
  await page.getByRole('button',{name:/实习证明办理说明/}).click()
  await page.getByRole('radio',{name:'同意入库'}).check()
  await page.getByRole('button',{name:'确认提交'}).click()
  await expect(page.getByText(/工单已由其他人更新/)).toBeVisible()
  await expect(page.getByRole('button',{name:'确认提交'})).toBeDisabled()
  await page.getByRole('button',{name:'刷新工单状态'}).click()
  await expect(page.getByRole('radio',{name:'同意入库'})).not.toBeChecked()
})
