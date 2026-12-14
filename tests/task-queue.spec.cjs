const { test, expect } = require('@playwright/test')
const base = process.env.SSAP_UI_URL || 'http://localhost:8080'
const collection = {
  id:7, kind:'信息采集', title:'https://example.edu.cn/news/', state:'paused', started:'2026-12-15T01:58:36+08:00',
  daily:false, next_run:'2026-12-15T01:58:36+08:00', message:'', total:77, completed:6, articles:3, errors:0, phase:'读取网页',
}
const running = {
  id:8, kind:'信息采集', title:'https://example.edu.cn/notice.htm', state:'running', started:'2026-12-15T02:10:00+08:00',
  daily:false, next_run:'2026-12-15T02:10:00+08:00', message:'', total:12, completed:1, articles:0, errors:0, phase:'读取网页',
}
const wall = {
  id:'run-1', kind:'态势研判', title:'信息学院 · 校友圈今日榜', state:'done', started:'2026-12-14T12:09:25+08:00',
  total:150, completed:150, scope:'信息学院', board:'today', run_id:'run-1',
}
const empty = {items:[], pages:[], history:[], today:'2026-12-15'}

// The queue page is real; its own API is answered here so the test never touches a teacher's tasks.
async function serve(page, items) {
  const sent = []
  let current = items
  await page.route('**/api/staff/tasks**', route => {
    if (route.request().method() === 'POST') {
      sent.push(route.request().url())
      current = current.filter(row => !route.request().url().endsWith('/'+row.id+'/cancel'))
    }
    return route.fulfill({json:{...empty, items:current}})
  })
  return sent
}

test.beforeEach(async ({page}) => {
  await page.goto(base + '/login')
  await page.getByLabel('学号／工号').fill('teacher01')
  await page.getByLabel('密码', {exact:true}).fill(process.env.TEACHER_DEMO_PASSWORD)
  await page.getByRole('button',{name:'登录',exact:true}).click()
  await expect(page).toHaveURL(base + '/staff/')
})

test('采集任务可以取消：确认后才发出，任务随即离开队列，只有采集任务有这个按钮', async ({page}) => {
  const sent = await serve(page, [collection, wall])
  const dialogs = []
  page.on('dialog', async dialog => { dialogs.push(dialog.message()); await dialog.dismiss() })
  await page.goto(base + '/staff/tasks')
  await expect(page.getByRole('heading', {name:collection.title})).toBeVisible()
  await expect(page.getByRole('heading', {name:wall.title})).toBeVisible()
  await expect(page.getByRole('button', {name:'取消任务'})).toHaveCount(1)
  await page.getByRole('button', {name:'取消任务'}).click()
  expect(dialogs).toHaveLength(1)
  expect(dialogs[0]).toContain('不再采集剩余网页，执行记录一并删除')
  expect(dialogs[0]).toContain('已关联的 3 张工单保留在资料审核中')
  expect(sent).toEqual([])
  await expect(page.getByRole('heading', {name:collection.title})).toBeVisible()
  page.removeAllListeners('dialog')
  page.on('dialog', dialog => dialog.accept())
  await page.getByRole('button', {name:'取消任务'}).click()
  await expect(page.getByRole('heading', {name:collection.title})).toHaveCount(0)
  expect(sent).toEqual([base + '/api/staff/tasks/7/cancel'])
  // The other kinds of work are not touched.
  await expect(page.getByRole('heading', {name:wall.title})).toBeVisible()
})

test('执行中的任务取消时说明正在处理的一页会先完成；没有工单时不提工单', async ({page}) => {
  await serve(page, [running])
  const dialogs = []
  page.on('dialog', async dialog => { dialogs.push(dialog.message()); await dialog.dismiss() })
  await page.goto(base + '/staff/tasks')
  await page.getByRole('button', {name:'取消任务'}).click()
  expect(dialogs).toHaveLength(1)
  expect(dialogs[0]).toContain('正在处理的这一页会先完成。')
  expect(dialogs[0]).not.toContain('工单')
})
