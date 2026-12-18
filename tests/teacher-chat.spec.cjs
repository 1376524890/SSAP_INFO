const {test, expect} = require('@playwright/test')
const base = 'http://localhost:8080'
const endpoint = base + '/api/staff/attachments/read'
const attachment = (name, data) => ({headers: {'Content-Type': 'application/octet-stream', 'X-Attachment-Name': encodeURIComponent(name)}, data})
async function login(page, name){
  await page.goto(base + '/login')
  await page.getByLabel('学号／工号').fill(name)
  await page.getByLabel('密码', {exact: true}).fill(name === 'teacher01' ? process.env.TEACHER_DEMO_PASSWORD : process.env.STUDENT_DEMO_PASSWORD)
  await page.getByRole('button', {name: '登录', exact: true}).click()
  await expect(page).toHaveURL(base + (name === 'teacher01' ? '/staff/' : '/'))
}
test('教师附件上传鉴权、校验、续聊和移除', async ({page, request, browser}) => {
  const file = attachment('工作记录.txt', Buffer.from('春季实习证明：学院办公室受理。'))
  expect((await request.post(endpoint, file)).status()).toBe(401)
  const student = await browser.newPage()
  await login(student, 'student01')
  expect((await student.request.post(endpoint, file)).status()).toBe(403)
  await student.close()
  await login(page, 'teacher01')
  expect((await page.request.post(endpoint, attachment('a.jpg', Buffer.from('img')))).status()).toBe(415)
  // The byte limit (100 MiB since 2026-12-17) answers 413; inside it, the text limit answers 422.
  expect((await page.request.post(endpoint, attachment('a.txt', Buffer.alloc(100*1024*1024+1)))).status()).toBe(413)
  const insideByteLimit = await page.request.post(endpoint, attachment('a.txt', Buffer.alloc(400_000, 'a')))
  expect(insideByteLimit.status()).toBe(422)
  expect((await insideByteLimit.json()).detail).toContain('300,000')
  expect((await page.request.post(endpoint, attachment('a.docx', Buffer.from('not docx')))).status()).toBe(422)
  const read = await page.request.post(endpoint, file)
  expect(read.ok()).toBeTruthy()
  expect((await read.json()).text).toContain('学院办公室受理')
  await page.goto(base + '/staff/ask')
  const [picker] = await Promise.all([page.waitForEvent('filechooser'),page.getByRole('button',{name:'添加附件'}).click()])
  await picker.setFiles([{name:'错误.docx',mimeType:'application/octet-stream',buffer:Buffer.from('not docx')}, {name:'工作记录.txt',mimeType:'text/plain',buffer:file.data}])
  const invalid = page.getByRole('listitem').filter({hasText:'错误.docx'})
  await invalid.getByRole('button',{name:'上传并提取'}).click()
  await expect(page.getByRole('alert')).toBeVisible()
  await expect(page.getByRole('button',{name:'发送',exact:true})).toBeDisabled()
  await invalid.getByRole('button',{name:'移除',exact:true}).click()
  await page.getByRole('button',{name:'上传并提取'}).click()
  await expect(page.getByRole('list',{name:'对话附件'})).toContainText('工作记录.txt')
  await page.getByLabel('输入问题').fill('实习证明需要去哪里办？')
  const response = page.waitForResponse(res => res.url().endsWith('/api/questions') && res.request().method() === 'POST')
  await page.getByRole('button',{name:'发送',exact:true}).click()
  const stream = await response
  expect(stream.headers()['content-type']).toContain('application/x-ndjson')
  const packets = (await stream.text()).trim().split('\n').map(line => JSON.parse(line))
  expect(packets[0]).toEqual({stage:'正在检查提问与访问权限'})
  expect(packets).toContainEqual({stage:'正在读取本轮附件'})
  for (const packet of packets.slice(0,-1)) expect(Object.keys(packet)).toEqual(['stage'])
  const answer = packets.at(-1).answer
  expect(answer.attachment_names).toEqual(['工作记录.txt'])
  const saved = base + '/api/conversations/' + answer.conversation_id
  const attachmentList = await (await page.request.get(saved + '/attachments')).json()
  expect(attachmentList).toHaveLength(1)
  await page.reload()
  await page.locator('[data-conversation-id="' + answer.conversation_id + '"]').click()
  const files = page.getByRole('list',{name:'对话附件'})
  await expect(files).toContainText('工作记录.txt')
  await files.getByRole('button',{name:'移除',exact:true}).click()
  await expect(files).toHaveCount(0)
  expect((await (await page.request.get(saved)).json()).turns[0].answer.attachment_names).toBeUndefined()
})
test('富文本渲染、提交状态及重试，并且 HTML 仅作为文本', async ({page}) => {
  await page.setViewportSize({width: 1440,height: 900})
  await login(page,'teacher01')
  await page.goto(base+'/staff/ask')
  const scope = page.locator('.chat-scope summary')
  await scope.click()
  await expect(page.locator('#teacher-chat-scope')).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(page.locator('#teacher-chat-scope')).toBeHidden()
  await expect(scope).toBeFocused()
  await scope.click()
  await page.getByLabel('输入问题').click()
  await expect(page.locator('#teacher-chat-scope')).toBeHidden()
  let attempt=0
  await page.route('**/api/questions',async route=>{
    attempt++
    if(attempt===1) return route.fulfill({status:503,json:{detail:'暂时连接失败'}})
    await new Promise(resolve=>setTimeout(resolve,250))
    await route.fulfill({json:{mode:'generated',status:'partial',pending_fields:['适用年级'],answer:'## 办理要点\n1. 提交**申请表**\n2. 核对有效期\n\n> 具体时间以通知为准。\n\n<img src=x onerror=alert(1)>',sources:[]}})
  })
  await page.getByLabel('输入问题').fill('如何开具实习证明？')
  await page.getByRole('button',{name:'发送',exact:true}).click()
  await expect(page.getByRole('alert')).toContainText('暂时连接失败')
  await expect(page.getByLabel('输入问题')).toHaveValue('如何开具实习证明？')
  await page.getByRole('button',{name:'发送',exact:true}).click()
  await expect(page.getByRole('status')).toHaveText('正在提交问题')
  await expect(page.getByRole('heading',{name:'办理要点'})).toBeVisible()
  await expect(page.getByRole('heading',{name:'部分已确认'})).toBeVisible()
  await expect(page.getByText('待核：适用年级')).toBeVisible()
  await expect(page.locator('.rich-answer ol li')).toHaveCount(2)
  await expect(page.locator('.rich-answer strong')).toHaveText('申请表')
  await expect(page.locator('.rich-answer blockquote')).toContainText('以通知为准')
  await expect(page.locator('.rich-answer img')).toHaveCount(0)
})

test('页面北京时间按分钟更新，移动端不占空间', async ({page}) => {
  await page.setViewportSize({width:1440, height:900})
  await page.clock.install({time: new Date('2026-12-08T15:59:58Z')})
  await page.clock.pauseAt(new Date('2026-12-08T15:59:59Z'))
  await login(page, 'teacher01')
  await page.goto(base + '/staff/')
  const clock = page.locator('.workspace-clock')
  await expect(clock).toContainText('北京时间')
  await expect(clock.locator('time')).toHaveText('23:59')
  await page.clock.runFor(1000)
  await expect(clock.locator('time')).toHaveText('00:00')
  await expect(page.getByRole('navigation', {name:'教师工作台导航'})).not.toContainText('辅导员')
  await page.getByLabel('账号设置').click()
  await expect(page.getByRole('region', {name:'教师账号信息'})).toContainText('辅导员')
  await page.setViewportSize({width:390, height:844})
  await expect(clock).toBeHidden()
})

const libraryUrl = (process.env.SSAP_UI_PREVIEW_URL || base) + '/staff/materials'
const workMaterials = [
  {document:'internship', title:'实习证明办理指引', publisher:'实践教学办公室', category:'办事指引',
    version:'v2', audience:'信息学院辅导员', source:'学院工作资料', effective_on:'2026-12-01',
    expires_on:'2027-06-30', keywords:['实习'], original_url:'https://example.org/internship',
    citation_url:'/api/citations/12', body:'提交实习申请表后，由学院实践教学办公室核对材料。\n\n在工作日到学院办公室领取证明。'},
  {document:'exchange', title:'交换生申请说明', publisher:'国际合作办公室', category:'政策',
    version:'v3', audience:'信息学院教师', source:'部门通知', effective_on:'2026-11-18',
    keywords:['国际交流'], original_url:'https://example.org/exchange', body:'先完成学院初审，再提交申请材料。'},
  {document:'registration', title:'新生报到工作手册', publisher:'学生工作办公室', category:'工作资料',
    version:'v1', audience:'信息学院辅导员', source:'学院工作资料', effective_on:'2026-09-01',
    keywords:['报到'], original_url:'https://example.org/registration', body:'按工作指引核对报到事项。'},
  {document:'portal', title:'学院办事服务入口', publisher:'信息学院', category:'官方入口',
    version:'v1', audience:'信息学院教师', source:'学院网站', effective_on:'2026-09-01',
    keywords:['咨询'], original_url:'https://example.org/portal', body:'从学院办事服务页查看负责部门。'},
]
async function mockLibrary(page, fulfill) {
  if (!process.env.SSAP_UI_PREVIEW_URL) await login(page, 'teacher01')
  else await mockTeacherProfile(page, true)
  await page.route('**/api/staff/materials', fulfill)
}

test('工作资料库：加载失败可就地重试，筛选和正文同步', async ({page}) => {
  await page.setViewportSize({width:1440,height:900})
  let count = 0
  let finishFirst
  const first = new Promise(resolve => { finishFirst = resolve })
  await mockLibrary(page, async route => {
    if (++count === 1) {
      await first
      return route.fulfill({status:503,json:{detail:'暂时连接失败'}})
    }
    return route.fulfill({json:workMaterials})
  })
  await page.goto(libraryUrl)
  await expect(page.getByText('正在加载工作资料…')).toBeVisible()
  await expect(page.getByRole('region',{name:'资料检索结果'})).toHaveAttribute('aria-busy','true')
  finishFirst()
  await expect(page.getByRole('alert')).toContainText('暂时连接失败')
  await page.getByRole('button',{name:'重新加载'}).click()
  await expect(page.getByRole('heading',{name:'实习证明办理指引'})).toBeVisible()
  await expect(page.getByRole('link',{name:/打开原文/})).toHaveAttribute('href','/api/citations/12')
  await expect(page.getByRole('link',{name:'带入教师问答'})).toHaveAttribute('href',/document=internship/)
  if (process.env.SSAP_UI_PREVIEW_URL) await page.screenshot({path:'/tmp/ssap-library-desktop.png'})
  await page.getByLabel('搜索工作资料').fill('国际合作')
  await expect(page.getByRole('heading',{name:'交换生申请说明'})).toBeVisible()
  await page.getByLabel('资料类型').selectOption('官方入口')
  await expect(page.getByText('没有匹配的资料')).toBeVisible()
  await page.getByRole('button',{name:'清除筛选'}).click()
  await expect(page.getByLabel('搜索工作资料')).toBeFocused()
  await page.getByRole('button',{name:/学院办事服务入口/}).click()
  await expect(page.getByRole('heading',{name:'学院办事服务入口'})).toBeVisible()
  await expect(page.getByRole('link',{name:'带入教师问答'})).toHaveCount(0)
  expect(count).toEqual(2)
})

test('工作资料库：手机选中即到正文、可回列表，子页状态唯一', async ({page}) => {
  await mockLibrary(page, route => route.fulfill({json:workMaterials}))
  for (const width of [320,390,768,1440]) {
    await page.setViewportSize({width,height:844})
    await page.goto(libraryUrl)
    const row = page.getByRole('button',{name:/交换生申请说明/})
    await row.click()
    await expect(row).toHaveAttribute('aria-pressed','true')
    const title = page.getByRole('heading',{name:'交换生申请说明'})
    await expect(title).toBeVisible()
    const textSize = async locator => locator.evaluate(el => parseFloat(getComputedStyle(el).fontSize))
    const body = page.getByRole('region',{name:'资料正文'}).locator('p')
    expect(await textSize(body)).toBeGreaterThanOrEqual(17)
    expect(await textSize(title)).toBeLessThanOrEqual((await textSize(body)) + 1)
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width)
    if(width <= 850) {
      await expect(title).toBeFocused()
      if (width === 390 && process.env.SSAP_UI_PREVIEW_URL) await page.screenshot({path:'/tmp/ssap-library-mobile.png'})
      await page.getByRole('button',{name:/返回资料列表/}).click()
      await expect(row).toBeFocused()
    }
  }
  await page.goto(libraryUrl + '?view=submit')
  const tabs = page.getByRole('navigation',{name:'工作资料库视图'})
  await expect(tabs.locator('[aria-current="page"]')).toHaveText('提交资料')
  await page.goto(libraryUrl + '?view=review')
  await expect(tabs.locator('[aria-current="page"]')).toHaveText('待审核')
})

test('工作资料库：桌面端列表与正文各自滚动，切换资料后正文从顶部开始', async ({page}) => {
  const paragraphs = Array.from({length: 60}, (_, i) => `第 ${i + 1} 段。用于验证滚动的占位正文。`).join('\n\n')
  const rows = [
    ...['甲', '乙'].map((name, i) => ({document: 'long-' + i, title: '长文' + name, publisher: '教务处', category: '政策',
      version: 'v1', audience: '全体教师', source: '部门通知', effective_on: '2026-12-01', keywords: [],
      original_url: 'https://example.org/long-' + i, body: paragraphs})),
    ...Array.from({length: 40}, (_, i) => ({document: 'row-' + i, title: '资料 ' + i, publisher: '部门 ' + i, category: '工作资料',
      version: 'v1', audience: '全体教师', source: '部门通知', effective_on: '2026-12-01', keywords: [],
      original_url: 'https://example.org/row-' + i, body: '短正文 ' + i})),
  ]
  await mockLibrary(page, route => route.fulfill({json: rows}))
  await page.setViewportSize({width: 1440, height: 900})
  await page.goto(libraryUrl)
  await expect(page.getByRole('heading', {name: '长文甲'})).toBeVisible()
  const scroll = () => page.evaluate(() => {
    const read = selector => {const el = document.querySelector(selector); return el ? el.scrollTop : null}
    return {page: document.documentElement.scrollHeight, inner: window.innerHeight,
      list: read('.document-index'), reader: read('.document-reader')}
  })
  const start = await scroll()
  expect(start.page).toBeLessThanOrEqual(start.inner + 1)
  // Wheel over the reader: only the reader moves.
  await page.mouse.move(900, 450)
  await page.mouse.wheel(0, 600)
  await expect.poll(async () => (await scroll()).reader).toBeGreaterThan(0)
  expect((await scroll()).list).toBe(0)
  // Wheel over the list: only the list moves, the reader keeps where it was.
  const readerBefore = (await scroll()).reader
  await page.mouse.move(200, 450)
  await page.mouse.wheel(0, 400)
  await expect.poll(async () => (await scroll()).list).toBeGreaterThan(0)
  expect((await scroll()).reader).toBe(readerBefore)
  // Pick a row that is visible where the list was left (locator.click() would scroll it into view first).
  const row = await page.evaluate(() => {
    const pane = document.querySelector('.document-index').getBoundingClientRect()
    for (const button of document.querySelectorAll('.document-list button')) {
      const box = button.getBoundingClientRect()
      if (box.top >= pane.top && box.bottom <= pane.bottom - 4 && button.contains(document.elementFromPoint(box.left + 30, box.top + 6)))
        return {x: box.left + 30, y: box.top + 6}
    }
    return null
  })
  expect(row).not.toBeNull()
  const listBefore = (await scroll()).list
  await page.mouse.click(row.x, row.y)
  await expect.poll(async () => (await scroll()).reader).toBe(0)
  expect((await scroll()).list).toBe(listBefore)
})

const reportsUrl = (process.env.SSAP_UI_PREVIEW_URL || base) + '/staff/reports'
const reportTopic = (topic, count, work) => ({topic,count,work,change:null,unanswered:null,sources:[]})
const reportGrid = {threshold:5, definitions:[['学生问答','共性议题','按来源去重']], reports:[
  {start:'2026-12-07',end:'2026-12-09',total:29,topics:[reportTopic('实习就业',16,'核对实习证明的适用范围与办理入口。'),reportTopic('学生服务',8,'梳理预约办理的常见问题。'),reportTopic('校园活动',5,'核对活动报名入口。')]},
  {start:'2026-11-30',end:'2026-12-06',total:28,topics:[reportTopic('学生服务',18,'复查上周业务处理指引。'),reportTopic('实习就业',10,'梳理往期办理材料。')]},
  {start:'2026-11-23',end:'2026-11-29',total:0,topics:[]},
  {start:'2026-11-16',end:'2026-11-22',total:11,topics:[reportTopic('学生服务',11,'整理常见咨询主题。')]},
]}
async function mockTeacherProfile(page, insights) {
  await page.route('**/api/me', route => route.fulfill({json:{
    login:'teacher01', role:'teacher', available_roles:['teacher'], home:'/staff/',
    department:'信息学院', position:'辅导员', insights,
  }}))
}
async function mockReports(page, fulfill, insights=true) {
  if (!process.env.SSAP_UI_PREVIEW_URL && insights) {
    await login(page, 'teacher01')
    // Finish the landing page request before intercepting the first report request.
    await page.waitForURL('**/staff/')
    await page.goto('about:blank')
  }
  if (process.env.SSAP_UI_PREVIEW_URL || !insights) await mockTeacherProfile(page, insights)
  await page.route('**/api/staff/insights', fulfill)
}
test('周报与趋势：跨周图为首屏、过滤与简报切换相互独立', async ({page}) => {
  await mockReports(page, route=>route.fulfill({json:reportGrid}))
  for (const width of [320,390,768,1440]) {
    await page.setViewportSize({width,height:900})
    await page.goto(reportsUrl)
    const plot = page.getByRole('img', {name:/按周统计/})
    const brief = page.getByRole('heading',{name:'本周工作参考'})
    await expect(plot.locator('canvas').first()).toBeVisible()
    await expect(brief).toBeVisible()
    expect((await plot.boundingBox()).y).toBeLessThan((await brief.boundingBox()).y)
    expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(width)
    const legend = page.getByRole('group',{name:'显示或隐藏议题'})
    await expect(legend.getByRole('button')).toHaveCount(3)
    const marks = await legend.locator('.legend-mark').evaluateAll(elements=>
      elements.map(element=>[getComputedStyle(element).borderTopColor,element.dataset.point].join(':')))
    expect(new Set(marks).size).toBe(3)
    if(process.env.SSAP_UI_PREVIEW_URL && [390,1440].includes(width)){
      await page.screenshot({path:'/tmp/ssap-multi-'+width+'.png'})
    }
    await page.getByText('查看各周数值',{exact:true}).click()
    const table = page.getByRole('region',{name:'各议题每周事件数'})
    await expect(table.getByRole('row').filter({hasText:'实习就业'}).getByRole('cell')).toHaveText(['暂无可展示','暂无可展示','10 个事件','16 个事件'])
    const toggle = legend.getByRole('button',{name:'学生服务'})
    await toggle.click()
    await expect(toggle).toHaveAttribute('aria-pressed','false')
    await expect(table.getByRole('rowheader',{name:'学生服务'})).toHaveCount(0)
    await toggle.press('Space')
    await expect(table.getByRole('rowheader',{name:'学生服务'})).toBeVisible()
    for (const item of ['学生服务','实习就业','校园活动']) await legend.getByRole('button',{name:item}).click()
    await expect(page.getByText('已隐藏所有议题，请点击上方图例重新显示。')).toBeVisible()
    await legend.getByRole('button',{name:'校园活动'}).click()
    await expect(plot).toBeVisible()
    await expect(page.getByText('当前仅一期有可展示数据，暂不比较趋势。')).toBeVisible()
    const values = page.locator('.trend-periods dd')
    await page.getByLabel('趋势议题').selectOption('total')
    await expect(values).toHaveText(['11 个事件','暂无可展示','28 个事件','29 个事件'])
    await page.getByLabel('趋势议题').selectOption({label:'实习就业'})
    await expect(values).toHaveText(['暂无可展示','暂无可展示','10 个事件','16 个事件'])
    await expect(brief).toBeVisible()
    await page.getByRole('button',{name:/2026-11-30/}).click()
    const historical = page.getByRole('heading',{name:'历史工作参考'})
    await expect(historical).toBeVisible()
    if(width<=850) await expect(historical).toBeFocused()
    await expect(page.getByText('复查上周业务处理指引。')).toBeVisible()
    await expect(page.getByLabel('趋势议题')).toHaveValue('topic:实习就业')
  }
  await page.goto(reportsUrl+'?view=method#statistical-method')
  await expect(page.getByRole('columnheader',{name:'来源类型'})).toBeVisible()
})

test('周报与趋势：加载失败可重试，空周与未授权有独立状态', async ({page}) => {
  let count=0
  let finishFirst
  const first=new Promise(resolve=>{finishFirst=resolve})
  await mockReports(page, async route=>{
    if(++count===1){
      await first
      return route.fulfill({status:503,json:{detail:'未连接到研判服务'}})
    }
    return route.fulfill({json:{...reportGrid,reports:[]}})
  })
  await page.goto(reportsUrl)
  await expect(page.getByText('正在加载周报与趋势…')).toBeVisible()
  finishFirst()
  await expect(page.getByRole('alert')).toContainText('未连接到研判服务')
  await page.getByRole('button',{name:'重新加载'}).click()
  await expect(page.getByText('当前没有可显示的统计周期。')).toBeVisible()
  await expect(page.getByRole('img',{name:/按周统计/})).toHaveCount(0)
  await page.unroute('**/api/me')
  await mockReports(page, route=>{count++;return route.abort()},false)
  await page.reload()
  await expect(page.getByText('当前账号未获本院研判数据授权。')).toBeVisible()
  expect(count).toBe(2)
})
