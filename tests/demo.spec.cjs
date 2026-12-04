const { test, expect } = require('@playwright/test')
const { execFileSync } = require('node:child_process')
const base = 'http://localhost:8080'
const passwords = {student01:process.env.STUDENT_DEMO_PASSWORD, teacher01:process.env.TEACHER_DEMO_PASSWORD}
async function login(page, name) {
  await page.goto(base+'/login')
  await page.getByLabel('学号／工号').fill(name)
  await page.getByLabel('密码').fill(passwords[name])
  await page.getByRole('button',{name:'登录',exact:true}).click()
  await expect(page).toHaveURL(base+(name==='teacher01'?'/staff/':'/'))
}
async function logout(page) {
  await page.getByRole('button',{name:'退出登录'}).click()
  await expect(page).toHaveURL(base+'/login')
}
test('匿名跳转与错误密码', async ({page,request}) => {
  for(const path of ['/', '/staff/', '/staff/index.html']) {
    await page.goto(base+path)
    await expect(page).toHaveURL(base+'/login')
  }
  for(const path of ['/api/material','/api/summary','/api/me'])
    expect((await request.get(base+path)).status()).toBe(401)
  await page.getByLabel('学号／工号').fill('student01')
  await page.getByLabel('密码').fill('incorrect')
  await page.getByRole('button',{name:'登录',exact:true}).click()
  await expect(page.getByRole('alert')).toContainText('账号或密码错误')
})
test('角色分流、业务权限与退出', async ({page,request}) => {
  await login(page,'student01')
  expect((await page.request.get(base+'/api/summary')).status()).toBe(403)
  await page.goto(base+'/staff/')
  await expect(page).toHaveURL(base+'/')
  const cookie = (await page.context().cookies()).find(c=>c.name==='ssap_session')
  expect(cookie.httpOnly).toBe(true)
  await logout(page)
  expect((await request.get(base+'/api/me',{headers:{Cookie:cookie.name+'='+cookie.value}})).status()).toBe(401)
  await login(page,'teacher01')
  expect((await page.request.post(base+'/api/feedback',{data:{category:'其他',note:'权限测试'}})).status()).toBe(403)
  await page.goto(base+'/')
  await expect(page).toHaveURL(base+'/staff/')
})
test('停用账号撤销已有会话', async ({page}) => {
  await login(page,'student01')
  const manage = action => execFileSync('docker',['compose','exec','-T','app','python','identity.py',action,'student01'])
  manage('disable')
  try {
    expect((await page.request.get(base+'/api/me')).status()).toBe(401)
    expect((await page.request.post(base+'/api/login',{data:{login:'student01',password:passwords.student01}})).status()).toBe(401)
  } finally { manage('enable') }
})
test('学生实际提交反馈后教师能看到分类计数和总数增加', async ({page,request}) => {
  const base = 'http://localhost:8080'
  await login(page,'teacher01')
  const before = await (await page.request.get(base+'/api/summary')).json()
  await logout(page)
  await login(page,'student01')
  await page.setViewportSize({width:390,height:844})
  await page.goto(base)
  await page.getByText('学院活动',{exact:true}).click()
  await expect(page.getByText(/支持分类筛选/)).toBeVisible()
  await page.getByLabel('反馈类别').selectOption('内容')
  await page.getByLabel('遇到的问题').fill('自动化验收：验证学生反馈提交后教师页面的实际计数。')
  await page.getByRole('button',{name:'提交反馈'}).click()
  await expect(page.getByRole('status')).toHaveText('反馈已保存')
  await logout(page)
  await login(page,'teacher01')
  await page.setViewportSize({width:1280,height:800})
  await page.goto(base+'/staff/')
  await expect(page.locator('output')).toHaveText(String(before.total+1))
  await expect(page.getByText('内容 · '+((before.categories['内容'] || 0)+1),{exact:true})).toBeVisible()
})
