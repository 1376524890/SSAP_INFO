const { test, expect } = require('@playwright/test')
const base = process.env.SSAP_UI_PREVIEW_URL || 'http://127.0.0.1:8080'
const profile = role => ({login:'preview', role, available_roles:['student','teacher'], department:'信息学院', position:'', insights:role==='teacher'})
function gate() {
  let release
  const signal = new Promise(resolve => { release = resolve })
  return {signal, release}
}

test('身份请求和教师模块都就绪之前，同一个品牌加载页持续显示', async ({page}) => {
  const who = gate()
  const bundle = gate()
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname
    if (path === '/api/me') {
      await who.signal
      return route.fulfill({json:profile('teacher')})
    }
    return route.fulfill({json:[]})
  })
  await page.route(/\/assets\/Staff-[^/]+\.js$/, async route => {
    await bundle.signal
    await route.continue()
  })
  try {
    await page.goto(base+'/staff/ask')
    const status = page.getByRole('status').filter({hasText:'正在连接学工平台'})
    await expect(status).toBeVisible()
    await expect(page.locator('.portal-track > span')).toHaveCSS('animation-duration','1.25s')
    who.release()
    await expect(page.getByRole('status').filter({hasText:'正在打开教师工作台'})).toBeVisible()
    await expect(page.getByLabel('输入问题')).toHaveCount(0)
    if (process.env.SSAP_TRANSITION_SCREENSHOT) {
      await page.locator('.portal-track > span').evaluate(el => {
        for (const animation of el.getAnimations()) { animation.pause(); animation.currentTime = 410 }
      })
      await page.screenshot({path:process.env.SSAP_TRANSITION_SCREENSHOT})
    }
    bundle.release()
    await expect(page.getByLabel('输入问题')).toBeVisible()
    await expect(page.locator('.portal-boot')).toHaveCount(0)
  } finally {
    who.release()
    bundle.release()
  }
})

test('系统减少动态效果时进度条静止，加载失败后可以重试', async ({page}) => {
  await page.emulateMedia({reducedMotion:'reduce'})
  const request = gate()
  let calls = 0
  await page.route('**/api/**', async route => {
    if (new URL(route.request().url()).pathname !== '/api/me') return route.fulfill({json:[]})
    if (calls++ === 0) {
      await request.signal
      return route.fulfill({status:503,json:{detail:'演示离线'}})
    }
    return route.fulfill({json:profile('student')})
  })
  try {
    await page.goto(base+'/')
    await expect(page.locator('.portal-track > span')).toHaveCSS('animation-name','none')
    request.release()
    await expect(page.getByRole('alert')).toHaveText('暂时无法打开工作区')
    await page.getByRole('button',{name:'重新加载'}).click()
    await expect(page.getByLabel('输入问题')).toBeVisible()
  } finally {
    request.release()
  }
})

test('身份切换请求等待时保留当前工作区，失败时清掉进度条且可继续操作', async ({page}) => {
  const swap = gate()
  let calls = 0
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname
    if (path === '/api/me') return route.fulfill({json:profile('student')})
    if (path === '/api/session/space') {
      calls++
      await swap.signal
      return route.fulfill({status:503,json:{detail:'演示切换失败'}})
    }
    return route.fulfill({json:[]})
  })
  try {
    await page.goto(base+'/')
    await page.locator('summary[aria-label="账号设置"]').click()
    const switchButton = page.getByRole('button',{name:'切换为教师'})
    await switchButton.click()
    await expect(page.getByRole('status').filter({hasText:'正在切换工作区'})).toHaveCount(1)
    await expect(page.getByLabel('输入问题')).toBeVisible()
    await switchButton.click()
    swap.release()
    await expect(page.getByRole('alert')).toHaveText('演示切换失败')
    await expect(page.locator('.portal-route-progress')).toHaveCount(0)
    expect(calls).toBe(1)
  } finally {
    swap.release()
  }
})
