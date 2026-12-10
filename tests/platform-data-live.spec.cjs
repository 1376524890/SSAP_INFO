const {test, expect} = require('@playwright/test')
const {randomUUID} = require('node:crypto')

const base = 'http://localhost:8080'
const origin = {Origin: base}
const password = {student01: process.env.STUDENT_DEMO_PASSWORD, teacher01: process.env.TEACHER_DEMO_PASSWORD}
async function signIn(page, login) {
  await page.goto(base + '/login')
  await page.getByLabel('学号／工号').fill(login)
  await page.getByLabel('密码', {exact:true}).fill(password[login])
  await page.getByRole('button', {name:'登录', exact:true}).click()
  await page.waitForURL(base + (login === 'teacher01' ? '/staff/' : '/'))
}

test('校园墙真实批次在教师看板区分未到数、成功空批次和热点', async ({page, request}) => {
  await signIn(page, 'teacher01')
  const card = page.getByRole('region', {name:'校园墙热点'})
  await expect(card.getByText(/本期没收到数据/).first()).toBeVisible()
  const today = new Intl.DateTimeFormat('en-CA', {timeZone:'Asia/Shanghai', year:'numeric', month:'2-digit', day:'2-digit'})
    .format(new Date())
  const monday = new Date(today + 'T00:00:00Z')
  monday.setUTCDate(monday.getUTCDate() - (monday.getUTCDay() + 6) % 7)
  const batch = {schema_version:1, batch_id:randomUUID(), department:'信息学院',
    start:monday.toISOString().slice(0,10), end:today, status:'complete', revision:1, posts:[]}
  const url = base + '/api/intake/campus-wall/batches'
  const headers = {Authorization:'Bearer ' + process.env.SSAP_TEST_WALL_TOKEN}
  expect((await request.post(url, {data:batch})).status()).toBe(401)
  expect((await request.post(url, {headers, data:{...batch, department:'另一个学院'}})).status()).toBe(403)
  expect((await request.post(url, {headers, data:batch})).ok()).toBeTruthy()
  expect(await (await request.post(url, {headers, data:batch})).json()).toMatchObject({duplicate:true})
  await page.reload()
  await expect(card.getByText(/本期无热点/).first()).toBeVisible()
  const posts = Array.from({length:12}, (_,i) => ({external_id:String(i), event_day:today, text:'活动报名事项' + i}))
  expect((await request.post(url, {headers, data:{...batch, batch_id:randomUUID(), revision:2, posts}})).ok()).toBeTruthy()
  await page.reload()
  await expect(card.getByText('学院活动 · 12 个事件')).toBeVisible()
  await expect(card.getByText(/活动报名事项/)).toHaveCount(0)
})

test('教师跨期对话保留同一个计算快照，撤回后历史和导出不可读', async ({page,browser}) => {
  await signIn(page, 'teacher01')
  const csv = Buffer.from('学号\n01\n02\n02\n')
  const upload = await page.request.post(base + '/api/staff/data/versions', {headers:origin, multipart:{
    kind:'roster', month:'2026-10', mapping:JSON.stringify({student_id:'学号'}),
    file:{name:'名册.csv', mimeType:'text/csv', buffer:csv},
  }})
  expect(upload.ok()).toBeTruthy()
  const {version} = await upload.json()
  const answer = await page.request.post(base + '/api/questions', {headers:origin, data:{text:'分析十月和十一月人数',
    save_history:true, analysis:{metric:'students', months:['2026-10','2026-11']}}})
  expect(answer.ok()).toBeTruthy()
  const {analysis, conversation_id: conversationId} = await answer.json()
  expect(analysis.periods.map(row => row.value)).toEqual([2,null])
  const result = base + '/api/staff/data/results/' + analysis.id
  expect((await page.request.get(result + '/excel')).headers()['content-type']).toContain('spreadsheetml')
  const report = await page.request.put(result + '/report', {headers:origin, data:{text:'## 每月登记人数', revision:0}})
  expect(await report.json()).toMatchObject({revision:1})
  await page.goto(base + '/staff/ask')
  await page.locator('[data-conversation-id="' + conversationId + '"]').click()
  await expect(page.getByRole('region', {name:'表格分析结果'})).toBeVisible()
  const student = await browser.newPage()
  try {
    await signIn(student, 'student01')
    expect((await student.request.get(result + '/excel')).status()).toBe(403)
    expect((await student.request.get(base + '/api/conversations/' + conversationId)).status()).toBe(404)
  } finally { await student.close() }
  expect((await page.request.delete(base + '/api/staff/data/versions/' + version, {headers:origin})).ok()).toBeTruthy()
  expect((await page.request.get(result + '/excel')).status()).toBe(404)
  const history = await page.request.get(base + '/api/conversations/' + conversationId)
  expect((await history.json()).turns[0].answer.analysis).toBeUndefined()
})

test('学生加号实际上传 TXT 并显示处理状态', async ({page}) => {
  await signIn(page, 'student01')
  const [picker] = await Promise.all([
    page.waitForEvent('filechooser'), page.getByRole('button',{name:'添加附件'}).click(),
  ])
  await picker.setFiles({name:'办事通知.txt', mimeType:'text/plain', buffer:Buffer.from('领取证明请携带学生证。')})
  await expect(page.getByText('已读取文件', {exact:true})).toBeVisible()
  await expect(page.getByText('办事通知.txt', {exact:true})).toBeVisible()
})
