const {expect, test} = require('@playwright/test')
const fs = require('node:fs')
const path = require('node:path')

const root = path.resolve(__dirname, '..')
const read = file => fs.readFileSync(path.join(root, file), 'utf8')
const design = read('web/apple-design.css')

test('Apple Design 字体规范使用统一比例和清晰层级', () => {
  expect(design).toContain('--type-large-title: 2.125rem')
  expect(design).toContain('--type-title-2: 1.375rem')
  expect(design).toContain('--type-body: 1.0625rem')
  expect(design).toContain('--type-footnote: .8125rem')
  expect(design).toContain('--type-caption: .75rem')
  expect(design).toContain('font-weight: 600')
  expect(design).toContain('font-variant-numeric: tabular-nums')
  expect(design).toContain('text-wrap: balance')
  expect(design).toContain('line-height: var(--line-body)')
})

test('Apple Design 无障碍偏好均有对应样式', () => {
  expect(design).toContain('prefers-contrast: more')
  expect(design).toContain('prefers-reduced-motion: reduce')
  expect(design).toContain('prefers-reduced-transparency: reduce')
  expect(design).toContain('forced-colors: active')
  expect(design).toContain(':focus-visible')
})

test('触摸控件具有至少 44px 的目标区域', () => {
  expect(design).toContain('min-height: 44px')
  expect(design).toContain('min-width: 44px')
  expect(design).toContain('.wall-tabs button')
  expect(design).toContain('.review-decisions label')
  expect(design).toContain('.submit-form :is(input, select, textarea)')
})

test('普通用户界面不暴露内部智能体和编排实现名称', () => {
  const files = [
    'web/Staff.vue',
    'web/TeacherAsk.vue',
    'web/MaterialSubmit.vue',
    'web/MaterialReview.vue',
    'web/CampusWallDashboard.vue'
  ]
  const internalTerms = [
    /\bDify\b/,
    /教师 Agent/,
    /信息 Agent/,
    /Agent 判定/,
    /智能体已提单/,
    /未答量/,
    /去重上榜条目/
  ]
  for (const file of files) {
    const source = read(file)
    for (const term of internalTerms) expect(source, file + ': ' + term).not.toMatch(term)
  }
})

test('应用入口加载统一设计规范', () => {
  expect(read('web/main.ts')).toContain("import './apple-design.css'")
})
