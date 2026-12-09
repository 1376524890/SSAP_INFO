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
test('教师附件上传鉴权、校验、移除和真实摘录', async ({page, request, browser}) => {
  const file = attachment('工作记录.txt', Buffer.from('春季实习证明：学院办公室受理。'))
  expect((await request.post(endpoint, file)).status()).toBe(401)
  const student = await browser.newPage()
  await login(student, 'student01')
  expect((await student.request.post(endpoint, file)).status()).toBe(403)
  await student.close()
  await login(page, 'teacher01')
  expect((await page.request.post(endpoint, attachment('a.jpg', Buffer.from('img')))).status()).toBe(415)
  expect((await page.request.post(endpoint, attachment('a.txt', Buffer.alloc(2*1024*1024+1)))).status()).toBe(413)
  expect((await page.request.post(endpoint, attachment('a.docx', Buffer.from('not docx')))).status()).toBe(422)
  const read = await page.request.post(endpoint, file)
  expect(read.ok()).toBeTruthy()
  expect((await read.json()).text).toContain('学院办公室受理')
  await page.goto(base + '/staff/ask')
  const [picker] = await Promise.all([page.waitForEvent('filechooser'),page.getByRole('button',{name:'添加附件'}).click()])
  await picker.setFiles([{name:'错误.docx',mimeType:'application/octet-stream',buffer:Buffer.from('not docx')}, {name:'工作记录.txt',mimeType:'text/plain',buffer:file.data}])
  await expect(page.getByText('已读取', {exact:true})).toBeVisible()
  await expect(page.getByText(/无法提取附件正文/)).toBeVisible()
  await expect(page.getByRole('button',{name:'发送',exact:true})).toBeDisabled()
  await page.getByRole('button',{name:'移除附件 错误.docx'}).click()
  await page.getByLabel('输入问题').fill('实习证明需要去哪里办？')
  await page.getByRole('button',{name:'发送',exact:true}).click()
  await expect(page.getByRole('heading',{name:'附件摘录'})).toBeVisible()
  await expect(page.getByText('春季实习证明：学院办公室受理。')).toBeVisible()
  await expect(page.getByRole('list',{name:'对话附件'})).toHaveCount(0)
  await page.reload()
  await expect(page.getByRole('heading',{name:'附件摘录'})).toHaveCount(0)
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
  await expect(page.getByRole('status')).toContainText('正在查找')
  await expect(page.getByRole('heading',{name:'办理要点'})).toBeVisible()
  await expect(page.getByRole('heading',{name:'部分已确认'})).toBeVisible()
  await expect(page.getByText('待核：适用年级')).toBeVisible()
  await expect(page.locator('.rich-answer ol li')).toHaveCount(2)
  await expect(page.locator('.rich-answer strong')).toHaveText('申请表')
  await expect(page.locator('.rich-answer blockquote')).toContainText('以通知为准')
  await expect(page.locator('.rich-answer img')).toHaveCount(0)
  await page.screenshot({path:'/tmp/ssap-teacher-v4-chat-answer.png'})
})

test('侧栏北京时间按分钟更新，移动端不占空间', async ({page}) => {
  await page.setViewportSize({width:1440, height:900})
  await page.clock.install({time: new Date('2026-12-08T15:59:58Z')})
  await page.clock.pauseAt(new Date('2026-12-08T15:59:59Z'))
  await login(page, 'teacher01')
  await page.goto(base + '/staff/reports')
  const clock = page.locator('.workspace-clock')
  await expect(clock).toContainText('北京时间')
  await expect(clock.locator('time strong')).toHaveText('23:59')
  await expect(clock.locator('time span')).toContainText('12月8日')
  await page.clock.runFor(1000)
  await expect(clock.locator('time strong')).toHaveText('00:00')
  await expect(clock.locator('time span')).toContainText('12月9日')
  await expect(page.locator('.staff-sidebar')).not.toContainText('辅导员')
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
  await page.route('**/api/me', route => route.fulfill({json:{
    login:'teacher01', role:'teacher', available_roles:['teacher'], home:'/staff/',
    department:'信息学院', position:'辅导员', insights:true,
  }}))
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
  await expect(page.getByRole('link',{name:'带入教师 Agent'})).toHaveAttribute('href',/document=internship/)
  if (process.env.SSAP_UI_PREVIEW_URL) await page.screenshot({path:'/tmp/ssap-library-desktop.png'})
  await page.getByLabel('搜索工作资料').fill('国际合作')
  await expect(page.getByRole('heading',{name:'交换生申请说明'})).toBeVisible()
  await page.getByLabel('资料类型').selectOption('官方入口')
  await expect(page.getByText('没有匹配的资料')).toBeVisible()
  await page.getByRole('button',{name:'清除筛选'}).click()
  await expect(page.getByLabel('搜索工作资料')).toBeFocused()
  await page.getByRole('button',{name:/学院办事服务入口/}).click()
  await expect(page.getByRole('heading',{name:'学院办事服务入口'})).toBeVisible()
  await expect(page.getByRole('link',{name:'带入教师 Agent'})).toHaveCount(0)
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
