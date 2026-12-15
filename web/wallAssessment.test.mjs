import { test } from 'node:test'
import assert from 'node:assert/strict'
import { assessmentSections } from './wallAssessment.ts'

test('总览首句突出，各个焦点分别展示', () => {
  const parts = assessmentSections('主要判断：讨论集中在学业与升学。讨论焦点：考试范围尚未明确。实习渠道受到关注。工作建议：核对通知发布时间。')
  assert.equal(parts[0].lead, '讨论集中在学业与升学。')
  assert.deepEqual(parts[1].lines, ['考试范围尚未明确。', '实习渠道受到关注。'])
  assert.equal(parts[2].title, '工作建议：')
})

test('单个议题保留待核实事项，不补写缺少的建议', () => {
  const parts = assessmentSections('讨论焦点：有学生询问考试范围。待核实事项：课程组是否已经发布通知？')
  assert.deepEqual(parts.map(part => part.title), ['讨论焦点：', '待核实事项：'])
  assert.equal(parts[1].lines[0], '课程组是否已经发布通知？')
})

test('旧研判保留原文、顺序和引号内的文字，不推测标题', () => {
  const text = '本期校园墙讨论整体呈分散化特征，学业与升学相关话题构成主要关注方向。实习求职与规划方面，实习信息获取与联系渠道存在现实困难。其余讨论高度零散，缺少共同议题。'
  const [archive] = assessmentSections(text)
  assert.equal(archive.title, '')
  assert.equal(archive.lines.length, 2)
  assert.equal(archive.lead + archive.lines.join(''), text)
  assert.equal(assessmentSections('学生询问“工作建议：如何准备面试？”')[0].title, '')
  assert.deepEqual(assessmentSections(''), [])
})
