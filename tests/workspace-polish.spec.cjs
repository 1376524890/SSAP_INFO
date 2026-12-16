const {test, expect} = require('@playwright/test')
const base = process.env.SSAP_UI_PREVIEW_URL || 'http://localhost:8080'
const materials = Array.from({length:95}, (_, i) => ({
  document:'material-'+i, title:'测试工作资料 '+(i+1), category:'工作资料', version:'v1',
  publisher:'测试部门', source:'test', audience:'本院教师', effective_on:'2026-12-01',
  body:'测试正文\n'.repeat(150), keywords:[], original_url:'https://example.invalid'
}))
const tickets = materials.slice(0,20).map((m,i)=>({
  id:String(i+1), title:m.title, category:m.category, status:'pending', source_name:'测试部门',
  submitted_at:'2026-12-16T09:00:00+08:00', revision:1
}))
async function mock(page, role) {
  await page.route('**/api/**', async r=>{
    const target = new URL(r.request().url())
    const p = target.pathname
    const profile = {login:'preview', role, available_roles:[role], department:'信息学院', insights:true, home:role==='admin'?'/admin/':role==='student'?'/':'/staff/'}
    const t = tickets.find(x => p.endsWith('/'+x.id))
    const changes = tickets.map((x,i)=>({event_id:'audit:'+i,happened_at:x.submitted_at,
      document:'material-'+i,version:'v1',title:x.title,category:x.category,action:'publish'}))
    const payload = p === '/api/me' ? profile :
      p === '/api/staff/materials' ? materials :
      p === '/api/staff/material-reviews' ? {items:tickets,next_cursor:null} :
      p.startsWith('/api/staff/material-reviews/') && t ? {...t, audience:'教师', department:'信息学院',
        document:'material-'+t.id, version:'v1', effective_on:'2026-12-01', version_evidence:{}, index_status:'pending',
        publication_status:'not_published', summary:'资料摘要', quality_flags:[], document_text:'测试正文\n'.repeat(200), can_decide:false} :
      p === '/api/staff/material-sources' ? {items:[],departments:[],intake_configured:true,next_version:'v1'} :
      p === '/api/admin/dashboard' ? {published:45,pending:20,collected_today:2,users:40,activity:[],recalls:[]} :
      p === '/api/admin/material-changes' ? {items:changes,categories:[],has_more:false} : []
    await r.fulfill({json:payload})
  })
}

test('教师移除带入资料后清理链接，但保留本轮草稿', async ({page})=>{
  await mock(page,'teacher')
  await page.goto(base + '/staff/ask?document=material-0&q=测试草稿')
  await expect(page.getByText('已带入工作资料')).toBeVisible()
  await page.getByRole('button',{name:'移除',exact:true}).click()
  await expect(page).toHaveURL(base + '/staff/ask')
  await expect(page.getByLabel('输入问题')).toHaveValue('测试草稿')
  await page.reload()
  await expect(page.getByLabel('输入问题')).toBeVisible()
  await expect(page.getByText('已带入工作资料')).toHaveCount(0)
})

test('工作资料库分批呈现，搜索仍覆盖未渲染的资料',async ({page})=>{
  await mock(page,'teacher')
  await page.goto(base + '/staff/materials')
  const list = page.locator('.document-list li')
  await expect(list).toHaveCount(40)
  await page.getByRole('button',{name:'加载更多资料'}).click()
  await expect(list).toHaveCount(80)
  await page.getByRole('searchbox',{name:'搜索工作资料'}).fill('测试工作资料 95')
  await expect(list).toHaveCount(1)
  await expect(page.getByRole('heading',{name:'测试工作资料 95'})).toBeVisible()
})

test('审核长队列桌面独立滚动，手机点击后定位详情', async ({page})=>{
  await page.setViewportSize({width:1366,height:768})
  await mock(page,'teacher')
  await page.goto(base + '/staff/materials?view=review')
  const list = page.locator('.review-list')
  const row = list.getByRole('button',{name:/测试工作资料 20/})
  await row.click()
  await expect(page.getByRole('heading',{name:'测试工作资料 20'})).toBeVisible()
  expect(await list.evaluate(el=>el.scrollTop)).toBeGreaterThan(0)
  expect(await page.locator('.review-detail').evaluate(el=>el.getBoundingClientRect().bottom)).toBeLessThanOrEqual(768)
  expect(await page.evaluate(()=>scrollY)).toBe(0)
  await page.setViewportSize({width:390,height:844})
  await list.getByRole('button',{name:/测试工作资料 19/}).click()
  await expect(page.getByRole('heading',{name:'测试工作资料 19'})).toBeInViewport()
  await page.getByRole('button',{name:'返回工单列表'}).click()
  await expect(list.getByRole('button',{name:/测试工作资料 19/})).toBeInViewport()
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBeTruthy()
})

test('管理端浏览器返回保留上传模式，资料变动跟随工作区滚动',async ({page})=>{
  await page.setViewportSize({width:1366,height:768})
  await mock(page,'admin')
  await page.goto(base + '/admin/?view=upload')
  await page.getByRole('button',{name:'目录采集'}).click()
  await expect(page).toHaveURL(/view=upload&mode=directory/)
  await page.getByRole('link',{name:'任务管理'}).click()
  await page.goBack()
  await expect(page.getByRole('button',{name:'目录采集'})).toHaveAttribute('aria-pressed','true')
  await page.getByRole('link',{name:'数据看板'}).click()
  const changes = page.locator('.changes-viewport')
  await expect(changes.locator('li')).toHaveCount(20)
  expect(await changes.evaluate(el=>el.scrollHeight-el.clientHeight)).toBe(0)
  expect((await changes.boundingBox()).y).toBeLessThan(768)
  await page.setViewportSize({width:1920,height:1080})
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBeTruthy()
  await page.setViewportSize({width:390,height:844})
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBeTruthy()
})

test('学生端在常用短屏和手机上保留输入区与历史入口',async ({page})=>{
  await mock(page,'student')
  for (const [width,height] of [[1366,768],[1920,1080],[390,844]]) {
    await page.setViewportSize({width,height})
    await page.goto(base + '/')
    await expect(page.getByLabel('输入问题')).toBeInViewport()
    await expect(page.getByRole('button',{name:'发送',exact:true})).toBeInViewport()
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBeTruthy()
  }
})

test('管理端今日采集显示实际数值，卡片操作和表单字段对齐', async ({page})=>{
  await page.setViewportSize({width:1366,height:768})
  await mock(page,'admin')
  await page.goto(base + '/admin/')
  await expect(page.locator('.metrics .sheet').filter({hasText:'今日采集'}).locator('b')).toHaveText('2')
  const bounds = async (selector) => page.locator(selector).evaluateAll(els=>els.map(e=>{
    const r=e.getBoundingClientRect()
    return {top:r.top,bottom:r.bottom,left:r.left,height:r.height}
  }))
  const aligned = (rects,edge) => Math.max(...rects.map(r=>r[edge]))-Math.min(...rects.map(r=>r[edge]))<2
  const controls = await bounds('.changes-filter :is(button,select,input)')
  expect(controls).toHaveLength(6)
  expect(aligned(controls,'bottom')).toBeTruthy()
  expect(aligned(controls,'height')).toBeTruthy()
  expect(aligned(await bounds('.changes-heading-actions :is(button,a)'),'top')).toBeTruthy()
  await page.setViewportSize({width:390,height:844})
  expect(aligned(await bounds('.changes-filter-actions button'),'top')).toBeTruthy()
  await page.getByRole('link',{name:'资料上传'}).click()
  await page.getByRole('button',{name:'目录采集'}).click()
  const fields = '.collection-fields :is(input,select)'
  const narrow = await bounds(fields)
  expect(narrow).toHaveLength(3)
  expect(aligned(narrow,'left')).toBeTruthy()
  expect(narrow[2].top).toBeGreaterThan(narrow[1].bottom)
  await page.setViewportSize({width:1366,height:768})
  expect(aligned(await bounds(fields),'bottom')).toBeTruthy()
})
