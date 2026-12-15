import { test } from 'node:test'
import assert from 'node:assert/strict'
import { renderAnswer } from './answerMarkdown.ts'

test('历史回答保留中文序号、字段、网址及邮箱', () => {
  const html = renderAnswer('1、报名资格：本科生、研究生\n2、**报名方式：**访问 http://dasai.lanqiao.cn 在线报名\n3、咨询邮箱：fandan@cufe.edu.cn（注明院系）')
  assert.equal(html.match(/<li>/g).length, 3)
  assert.match(html, /<strong>报名资格：<\/strong>本科生/)
  assert.match(html, /<strong>报名方式：<\/strong>访问/)
  assert.match(html, /href="http:\/\/dasai.lanqiao.cn"/)
  assert.match(html, /href="mailto:fandan@cufe.edu.cn"/)
})

test('保留标题层级、嵌套步骤、强调与提醒', () => {
  const html = renderAnswer('## 办理步骤\n1. 提交**申请表**\n   - 学生证\n2. 核对有效期\n\n### 截止时间\n> 以通知为准。')
  assert.match(html, /<h3>办理步骤<\/h3>/)
  assert.match(html, /<ol>.*<strong>申请表<\/strong>.*<ul>.*学生证.*<\/ul>.*<\/ol>/s)
  assert.match(html, /<h4>截止时间<\/h4><blockquote>/)
})

test('比较表支持键盘滚动，链接与表格内容保留', () => {
  const html = renderAnswer('|赛事|报名方式|\n|---|---|\n|蓝桥杯|[官网](http://dasai.lanqiao.cn)|')
  assert.match(html, /tabindex="0"><table>/)
  assert.match(html, /<th>赛事<\/th>/)
  assert.match(html, /<td>蓝桥杯<\/td>/)
  assert.match(html, /rel="noopener noreferrer">官网<\/a>/)
})

test('长段按句号增加间距，保留原文及代码格式', () => {
  const text = '学校报名及缴费截止后，由学校统一审核资格和代缴费。'.repeat(10)
  const html = renderAnswer(text)
  assert.match(html, /answer-break/)
  assert.equal(html.replace(/<[^>]+>/g, '').trim(), text)
  const code = renderAnswer('~~~\n1、截止时间：\n' + text + '\n~~~')
  assert.doesNotMatch(code, /answer-break|<strong>|<li>/)
  assert.match(code, /<pre><code>1、截止时间：/)
})

test('外部图片、HTML 和非授权协议不会生成可执行内容', () => {
  const html = renderAnswer('<img src=x onerror=alert(1)> ![图片](https://example.org/pixel)\n\n<script>alert(1)</script>\n\n[链接](javascript:alert(1)) [文件](file:///etc/hosts) [路径](//example.org) [数据](data:text/html,x)')
  assert.doesNotMatch(html, /<(img|script|a)\b/i)
  assert.match(html, /&lt;script&gt;/)
})
