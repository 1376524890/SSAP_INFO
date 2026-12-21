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

test('学院批次继续独立存档，不混入榜单统计', async ({page, request}) => {
  await signIn(page, 'teacher01')
  const archive = async () => (await (await page.request.get(base + '/api/staff/campus-wall')).json()).periods.at(-1)
  const dashboard = async () => (await (await page.request.get(base + '/api/staff/campus-wall/dashboard')).json()).data
  const original = await dashboard()
  expect((await archive()).status).toBe('missing')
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
  expect((await archive()).status).toBe('empty')
  const posts = Array.from({length:12}, (_,i) => ({external_id:String(i), event_day:today, text:'活动报名事项' + i}))
  expect((await request.post(url, {headers, data:{...batch, batch_id:randomUUID(), revision:2, posts}})).ok()).toBeTruthy()
  const period = await archive()
  expect(period.topics).toContainEqual({name:'学院活动', count:12})
  expect(JSON.stringify(period)).not.toContain('活动报名事项')
  expect(await dashboard()).toEqual(original)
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
  await page.getByRole('button',{name:'上传并提取'}).click()
  await expect(page.getByText('可用于问答', {exact:true})).toBeVisible()
  await expect(page.getByText('办事通知.txt', {exact:true})).toBeVisible()
})

test('教师导入脱敏奖学金，按审核状态核验金额与知识库目录', async ({page, browser}) => {
  await signIn(page, 'teacher01')
  async function upload(name, text, kind, month, mapping) {
    return page.request.post(base + '/api/staff/data/versions', {headers:origin, multipart:{
      kind, month, mapping:JSON.stringify(mapping), file:{name,mimeType:'text/csv',buffer:Buffer.from(text)},
    }})
  }
  const empty = await upload('脱敏名册.csv', '学号,姓名\n,\n', 'roster', '2026-05', {student_id:'学号'})
  expect(empty.status()).toBe(422)
  expect((await empty.json()).detail).toContain('缺少业务记录')
  const mapping = {award_name:'奖学金名称', award_level:'评定等级', amount:'金额', review_status:'审核状态', student_id:'学号'}
  const csv = [
    '学号,学院,审核状态,奖学金名称,评定等级,金额',
    ',信息学院,已通过,学业奖学金,一等奖,123.45',
    ',信息学院,待辅导员审核,学业奖学金,一等奖,200.00',
  ].join('\n')
  const receipt = await upload('奖学金.csv', csv, 'scholarships', '', mapping)
  expect(receipt.ok()).toBeTruthy()
  const {version, catalog_id:catalogId} = await receipt.json()
  const response = await page.request.post(base + '/api/questions', {headers:origin,
    data:{analysis:{metric:'scholarship_amount',months:[],review_status:'已通过'},text:'已通过的奖学金金额有多少？', save_history:true}})
  expect(response.ok()).toBeTruthy()
  const answer = await response.json()
  expect(answer.analysis.periods[0]).toMatchObject({month:'',value:123.45})
  expect(answer.analysis.sources[0]).toMatchObject({version,catalog_id:catalogId})
  expect(answer.sources[0].original_url).toBe('/api/staff/data/versions/' + version + '/reference')
  const read = await page.request.get(base + answer.sources[0].citation_url)
  expect((await read.json()).catalog_id).toBe(catalogId)
  const people = await page.request.post(base + '/api/questions', {headers:origin, data:{analysis:{metric:'scholarship_students',months:[]},text:'获奖奖学金人数有多少？'}})
  expect((await people.json()).analysis.periods[0].value).toBeNull()
  const periods = await page.request.post(base + '/api/questions', {headers:origin,
    data:{analysis:{metric:'scholarship_amount',months:['2026-05','2026-06']},text:'对比 2026-05 和 2026-06 的奖学金金额'}})
  expect((await periods.json()).analysis.comparison).toBeNull()
  const student = await browser.newPage()
  try {
    await signIn(student, 'student01')
    expect((await student.request.get(base + answer.sources[0].citation_url)).status()).toBe(404)
  } finally { await student.close() }
  expect((await page.request.delete(base + '/api/staff/data/versions/' + version, {headers:origin})).ok()).toBeTruthy()
  expect((await page.request.get(base + answer.analysis.sources[0].reference_url)).status()).toBe(404)
})

test('Dify 信息 Agent 提议映射后，实际导入并关联目录', async ({page}) => {
  test.skip(process.env.SSAP_TEST_DIFY_TABLE_SCHEMA !== '1', '需要已部署的 Dify 表格识别工作流')
  test.setTimeout(150000)
  await signIn(page, 'teacher01')
  const csv = Buffer.from('学号,专业名称\n' + Array.from({length:6}, (_, index) => 'DEMO-' + index + ',软件工程').join('\n'))
  const file = {name:'合成名册.csv',mimeType:'text/csv',buffer:csv}
  const recognized = await page.request.post(base + '/api/staff/data/recognize', {headers:origin,multipart:{file}})
  expect(recognized.ok()).toBeTruthy()
  const plan = await recognized.json()
  expect(plan).toMatchObject({kind:'roster',mapping:{student_id:'学号'},proposal_id:expect.any(String)})
  const imported = await page.request.post(base + '/api/staff/data/versions', {headers:origin,multipart:{
    file, kind:plan.kind, mapping:JSON.stringify(plan.mapping), month:'2026-05', proposal_id:plan.proposal_id,
  }})
  expect(imported.ok()).toBeTruthy()
  const receipt = await imported.json()
  expect(receipt.rows).toBe(6)
  const referenceUrl = base + '/api/staff/data/versions/' + receipt.version + '/reference'
  const read = async () => (await page.request.get(referenceUrl)).json()
  expect(await read()).toMatchObject({agent_run:expect.any(String),mapping_changed:false,catalog_id:receipt.catalog_id})
  await expect.poll(async () => (await read()).indexed, {timeout:90000}).toBe(true)
  const question = await page.request.post(base + '/api/questions', {headers:origin, data:{analysis:{metric:'students',months:['2026-05']},text:'2026-05 的名册学生人数'}})
  expect((await question.json()).analysis).toMatchObject({
    periods:[{month:'2026-05',value:6}], sources:[{version:receipt.version,catalog_id:receipt.catalog_id,indexed:true}],
  })
})


test('对话表格使用原附件入库并展示版本，学生不能提交归档', async ({page, browser}) => {
  const student = await browser.newPage()
  const file = {name:'合成专业名册.csv',mimeType:'text/csv',
    buffer:Buffer.from('学号,专业\nDEMO-101,软件工程\nDEMO-102,计算机科学\n')}
  const uploadURL = base + '/api/conversations/attachments'
  try {
    await signIn(student, 'student01')
    expect((await student.request.post(uploadURL, {headers:origin, multipart:{purpose:'archive',file}})).status()).toBe(403)
  } finally { await student.close() }
  await signIn(page, 'teacher01')
  const original = await page.request.post(uploadURL, {headers:origin, multipart:{purpose:'archive',file}})
  expect(original.ok()).toBeTruthy()
  const attachment = await original.json()
  const fields = {attachment_id:attachment.id, kind:'roster', month:'2026-08',
    mapping:JSON.stringify({student_id:'学号',major:'专业'})}
  const importURL = base + '/api/staff/data/versions'
  const first = await page.request.post(importURL, {headers:origin, multipart:fields})
  expect(first.ok()).toBeTruthy()
  const imported = await first.json()
  const second = await page.request.post(importURL, {headers:origin,multipart:fields})
  expect(await second.json()).toMatchObject({version:imported.version,duplicate:true})
  const shelf = await page.request.get(base + '/api/conversations/' + attachment.conversation_id + '/attachments')
  expect(await shelf.json()).toMatchObject([{data_version:imported.version,archive_status:'data_imported'}])
  const catalog = await page.request.get(base + '/api/staff/material-catalog')
  expect(await catalog.json()).toEqual(expect.arrayContaining([expect.objectContaining({data_version:imported.version})]))
})
