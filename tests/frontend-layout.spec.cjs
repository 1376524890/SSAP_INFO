const {expect, test} = require('@playwright/test')
const base = process.env.SSAP_UI_PREVIEW_URL || 'http://127.0.0.1:8080'
const size = {width:1363,height:936}
const history = Array.from({length:45}, (_,i) => ({id:'layout-'+i, updated_at:'2026-12-10T12:00:00+08:00'}))
const answer = {mode:'generated', answer:Array.from({length:22},(_,i)=>'第 '+(i+1)+' 段。这里是布局测试使用的合成长回答，用于验证阅读长回答时输入栏仍可使用。').join('\n\n'), sources:[]}
const turns = Array.from({length:4},(_,i)=>({question:'布局测试问题 '+(i+1),answer}))
const report = {start:'2026-12-07', end:'2026-12-11', total:40, topics:[
  {topic:'实习证明', count:21, change:-11, unanswered:null, work:'结合有效办事指引。', sources:[]},
  {topic:'其他议题', count:19, change:null, unanswered:null, work:'', sources:[]}
]}
async function mock(page,role) {
  await page.route('**/api/**', route => {
    const path = new URL(route.request().url()).pathname
    const json = path === '/api/me' ? {login:'preview', role, available_roles:[role], department:'信息学院', position:'', insights:role==='teacher'} :
      path === '/api/conversations' ? history :
      path.endsWith('/attachments') ? [] :
      path.startsWith('/api/conversations/') ? {id:path.split('/').pop(),turns} :
      path === '/api/staff/insights' ? {reports:[report], threshold:5, definitions:[]} :
      path === '/api/staff/campus-wall' ? {source:'合成测试样本',threshold:5,periods:[{start:report.start,end:report.end,status:'missing',received_at:null,displayed_count:null,topics:[]}]} :
      path.endsWith('/dashboard') ? {status:'empty', observation:null, data:null} : []
    return route.fulfill({json})
  })
}
async function screenshot(page,name) {
  if(process.env.SSAP_LAYOUT_SCREENSHOTS) await page.screenshot({path:process.env.SSAP_LAYOUT_SCREENSHOTS+'/'+name+'.png'})
}

for(const role of ['student','teacher']) {
  test(role + ': 历史和消息独立滚动，打开长消息定位其开头', async ({page}) => {
    await page.setViewportSize(size); await mock(page,role)
    await page.goto(base+(role==='teacher'?'/staff/ask':'/'))
    await expect(page.getByRole('button',{name:/^对话 1 /})).toBeVisible()
    await screenshot(page,role+'-empty')
    await page.getByRole('button',{name:/^对话 1 /}).click()
    const messages = page.getByRole('region',{name:'对话消息'})
    const last = messages.locator('article').last()
    await expect(last).toContainText('布局测试问题 4')
    await expect.poll(async () => Math.abs((await last.boundingBox()).y - (await messages.boundingBox()).y)).toBeLessThan(45)
    const composer = page.getByLabel('输入问题')
    const inputTop = (await composer.boundingBox()).y
    await messages.focus()
    await page.keyboard.press('End')
    await expect.poll(() => messages.evaluate(e=>e.scrollHeight-e.clientHeight-e.scrollTop)).toBeLessThan(4)
    expect(Math.abs((await composer.boundingBox()).y-inputTop)).toBeLessThan(3)
    expect(await page.evaluate(()=>scrollY)).toBe(0)
    const historyList = page.getByRole('list',{name:'最近对话'})
    await historyList.hover(); await page.mouse.wheel(0,660)
    await expect.poll(()=>historyList.evaluate(e=>e.scrollTop)).toBeGreaterThan(100)
    expect(await messages.evaluate(e=>e.scrollHeight-e.clientHeight-e.scrollTop)).toBeLessThan(4)
  })
}

test('教师展开分析和字段映射时，输入栏仍在视口内', async ({page})=>{
  await page.setViewportSize({width:1280,height:720}); await mock(page,'teacher')
  await page.goto(base+'/staff/ask')
  await page.locator('.analysis-options > summary').click()
  const inner = page.locator('.analysis-options details summary').last()
  await inner.click()
  const input = page.getByLabel('输入问题')
  expect((await input.boundingBox()).y + (await input.boundingBox()).height).toBeLessThan(720)
  const panel = page.locator('.composer-tools')
  await expect.poll(()=>panel.evaluate(e=>e.scrollHeight-e.clientHeight)).toBeGreaterThan(15)
  await panel.hover(); await page.mouse.wheel(0,500)
  await expect.poll(()=>panel.evaluate(e=>e.scrollTop)).toBeGreaterThan(0)
  expect(await page.evaluate(()=>scrollY)).toBe(0)
})

test('校园观察让趋势和研判优先，页面滚动保留导航',async ({page})=>{
  await page.setViewportSize(size); await mock(page,'teacher')
  await page.goto(base+'/staff/?view=campus-wall')
  await page.getByRole('button',{name:'查看模拟数据'}).click()
  const trend = page.getByRole('heading',{name:'议题上榜趋势'})
  const analysis = page.getByRole('heading',{name:'态势研判'})
  const cloud = page.getByRole('heading',{name:'关键词'})
  await screenshot(page,'wall-desktop')
  expect(Math.abs((await analysis.boundingBox()).y-(await trend.boundingBox()).y)).toBeLessThan(10)
  expect((await cloud.boundingBox()).y).toBeGreaterThan((await analysis.boundingBox()).y+100)
  const nav = page.getByRole('navigation',{name:'教师工作台导航'})
  await cloud.hover(); await page.mouse.wheel(0,650)
  await expect.poll(()=>page.evaluate(()=>scrollY)).toBeGreaterThan(25)
  expect((await nav.boundingBox()).y).toBeGreaterThan(0)
  for (const width of [320,390,768]) {
    await page.setViewportSize({width,height:844})
    await expect.poll(()=>page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(width)
    expect((await trend.boundingBox()).y).toBeLessThan((await analysis.boundingBox()).y)
    expect((await analysis.boundingBox()).y).toBeLessThan((await cloud.boundingBox()).y)
  }
})

test('手机学生端保留历史抽屉和输入，不产生横向滚动',async({page})=>{
  await page.setViewportSize({width:390,height:844}); await mock(page,'student')
  await page.goto(base+'/')
  const control=page.getByRole('button',{name:'历史对话',exact:true})
  await control.click(); await expect(page.getByRole('complementary',{name:'历史对话'})).toBeVisible()
  await page.getByRole('button',{name:/^对话 1 /}).click()
  await expect(page.getByRole('region',{name:'对话消息'})).toContainText('布局测试问题 4')
  await expect(control).toHaveAttribute('aria-expanded','false')
  expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
  expect((await page.getByLabel('输入问题').boundingBox()).y).toBeLessThan(800)
  await screenshot(page,'student-mobile')
})

test('议题看板小表随内容定高，主图和明细首屏可见',async({page})=>{
  await page.setViewportSize(size); await mock(page,'teacher')
  await page.goto(base+'/staff/')
  const card = page.locator('.trend-panel').filter({has:page.getByRole('heading',{name:'本周议题分布'})})
  await expect(card).toBeVisible()
  await expect(page.getByRole('link',{name:'查看今日与本周榜单'})).toBeVisible()
  await screenshot(page,'staff-board')
  expect((await card.boundingBox()).height).toBeLessThan(470)
  const table = page.getByRole('table', {name:'本周议题明细'})
  expect((await table.boundingBox()).y + (await table.boundingBox()).height).toBeLessThan(810)
})

test('读旧消息时，新回复不会把阅读位置拉走',async({page})=>{
  await page.setViewportSize(size); await mock(page,'teacher')
  let finish
  const gate = new Promise(resolve=>{ finish=resolve })
  await page.route('**/api/questions',async route=>{ await gate; await route.fulfill({json:{...answer,answer:'新的测试回复'}}) })
  await page.goto(base+'/staff/ask')
  await page.getByRole('button',{name:/^对话 1 /}).click()
  const timeline=page.getByRole('region',{name:'对话消息'})
  await expect(timeline.locator('article')).toHaveCount(4)
  await page.getByLabel('输入问题').fill('等待时阅读旧消息')
  await page.getByRole('button',{name:'发送',exact:true}).click()
  await expect(timeline.getByRole('status')).toContainText('正在查找')
  await timeline.focus()
  await page.keyboard.press('Home')
  await expect.poll(()=>timeline.evaluate(e=>e.scrollTop)).toBeLessThan(5)
  finish()
  await expect(timeline.getByText('新的测试回复')).toBeAttached()
  expect(await timeline.evaluate(e=>e.scrollTop)).toBeLessThan(5)
})


test('Apple Design 字体比例、200%文字放大和触摸区域符合规范', async ({page}) => {
  for (const role of ['student', 'teacher']) {
    await page.setViewportSize({width:390,height:844})
    await mock(page, role)
    await page.goto(base + (role === 'teacher' ? '/staff/' : '/'))
    const result = await page.evaluate(() => {
      document.documentElement.style.fontSize = '200%'
      const visible = element => {
        const rect = element.getBoundingClientRect()
        const style = getComputedStyle(element)
        return rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden'
      }
      const hiddenText = element => element.closest('.sr-only, .visually-hidden, [aria-hidden="true"]')
      const textElements = [...document.querySelectorAll('body *')].filter(element =>
        element.textContent.trim() && !hiddenText(element) && visible(element)
      )
      const smallText = textElements
        .filter(element => parseFloat(getComputedStyle(element).fontSize) < 12)
        .map(element => ({tag:element.tagName, className:element.className, size:getComputedStyle(element).fontSize}))
      const controls = [...document.querySelectorAll(
        '.staff-shell button, .staff-shell summary, .staff-shell select, .staff-shell input:not([type="checkbox"]), ' +
        '.student-shell button, .student-shell summary, .student-shell select, .student-shell input:not([type="checkbox"])'
      )].filter(visible)
      const shortControls = controls
        .filter(element => element.getBoundingClientRect().height < 44)
        .map(element => ({tag:element.tagName, className:element.className, height:element.getBoundingClientRect().height}))
      return {
        bodyFont: parseFloat(getComputedStyle(document.body).fontSize),
        smallText,
        shortControls,
        horizontalOverflow: document.documentElement.scrollWidth - window.innerWidth
      }
    })
    expect(result.bodyFont).toBeGreaterThanOrEqual(34)
    expect(result.smallText).toEqual([])
    expect(result.shortControls).toEqual([])
    expect(result.horizontalOverflow).toBeLessThanOrEqual(0)
  }
})

test('高对比度偏好提升次要文字对比，减少动态效果', async ({page}) => {
  await page.setViewportSize({width:1280,height:900})
  await mock(page, 'teacher')
  await page.goto(base + '/staff/')
  await page.emulateMedia({contrast:'more', reducedMotion:'reduce'})
  const values = await page.evaluate(() => ({
    muted: getComputedStyle(document.documentElement).getPropertyValue('--muted').trim(),
    transition: parseFloat(getComputedStyle(document.querySelector('.staff-navigation a')).transitionDuration)
  }))
  expect(values.muted).toBe('#454a41')
  expect(values.transition).toBeLessThanOrEqual(.0001)
})
