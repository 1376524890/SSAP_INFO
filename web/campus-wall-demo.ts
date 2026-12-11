/** Explicit opt-in presentation fixtures. Never used as fallback for a live response. */
export type WallPeriod = 'today' | 'week'
type Board = {id: string; label: string}
type Topic = {id: string; label: string}
type Series = {label: string; color: string; values: (number | null)[]}
type Evidence = {id: string; time: string; board: string; display: string}
export type WallResult = {
  scope: string
  notice: string
  boards: Board[]
  topics: Topic[]
  labels: string[]
  trend: Series[]
  keywords: {label: string; topicId: string; weight: number; tone: number}[]
  composition: {id: string; label: string; count: number; color: string}[]
  summary: string
  detail: {topicId: string; title: string; boardLabel: string; ranks: Series[]; evidence: Evidence[]; analysis: string}
}

const boards = [{id: 'a', label: '示例榜单一'}, {id: 'b', label: '示例榜单二'}]
const topics = [
  {id: 'study', label: '自习室开放时间', group: '学习空间', color: '#235ec7', terms: ['自习室', '图书馆预约', '开放时间']},
  {id: 'service', label: '校园服务安排', group: '校园服务', color: '#087d75', terms: ['校园网', '宿舍报修', '校车']},
  {id: 'internship', label: '实习证明办理', group: '就业实习', color: '#7049aa', terms: ['实习证明', '盖章', '办理时段']},
  {id: 'event', label: '讲座活动报名', group: '活动报名', color: '#a85d1b', terms: ['讲座', '报名截止', '活动通知']},
]
const sample = {
  today: {
    labels: ['09:00', '11:00', '13:00', '14:30'],
    counts: [[7, 8, 9, 12], [4, 5, 6, 8], [3, 3, 5, 6], [2, 3, 3, 4]],
    ranks: [[7, 5, 3, 2], [8, 6, 6, 5], [9, 8, 7, 6], [10, 9, 9, 8]],
  },
  week: {
    labels: ['周一', '周二', '周三', '周四'],
    counts: [[5, 8, 9, 11], [3, 5, 7, 7], [2, 4, 4, 6], [1, 2, 3, 4]],
    ranks: [[8, 6, 4, 3], [9, 7, 6, 5], [10, 9, 8, 6], [10, 10, 9, 7]],
  },
}

export function campusWallDemo(period: WallPeriod, boardId: string, topicId: string): WallResult {
  const samplePeriod = sample[period]
  const picked = topics.find(row => row.id === topicId) ?? topics[0]
  const valuesFor = (idx: number) => boardId === 'b'
    ? samplePeriod.counts[idx].map((v, i) => i === 3 ? null : Math.floor(v / 2))
    : boardId === 'a' ? samplePeriod.counts[idx].map(v => Math.ceil(v / 2))
      : samplePeriod.counts[idx].map((v, i) => i === 3 ? null : v)
  const boardLabel = boards.find(row => row.id === (boardId || 'a'))?.label ?? boards[0].label
  const ranks = samplePeriod.ranks[topics.indexOf(picked)].map((v, i) =>
    boardId === 'b' ? (i === 3 || (i === 1 && picked.id === 'event') ? null : Math.min(v + 1, 10)) : v)
  const evidence = ranks.flatMap((value, i) => value === null && i !== ranks.length - 1 ? []
    : [{id: `${period}-${boardId || 'a'}-${picked.id}-${i}`, time: samplePeriod.labels[i], board: boardLabel,
        display: value === null ? '未上报' : `第 ${value} 名`}])
  const scopeCoverage = !boardId || boardId === 'b'
  const trend = topics.filter(row => !topicId || row.id === topicId)
    .map(row => ({label: row.group, color: row.color, values: valuesFor(topics.indexOf(row))}))
  const latestComparable = scopeCoverage ? 2 : 3
  const verification = picked.id === 'study' ? '可核对图书馆和教学楼公告中的开放时段。' : '可对照学校官方公告核实最新安排。'
  return {
    scope: '全校榜单样本',
    notice: scopeCoverage ? '示例榜单二最后一个时点未上报。趋势保留缺口，构成沿用最近可比时点。' : '',
    boards, topics, labels: [...samplePeriod.labels], trend,
    keywords: topics.flatMap((row, i) => row.terms.map((label, j) =>
      ({label, topicId: row.id, weight: Math.max(1, 4 - i - j), tone: i % 3}))),
    composition: topics.filter(row => !topicId || row.id === topicId).map(row =>
      ({id: row.id, label: row.group, count: valuesFor(topics.indexOf(row))[latestComparable] ?? 0, color: row.color})),
    summary: topicId ? picked.label + '已在示例榜单出现，可打开议题查看名次和证据。'
      : '已有快照中，学习空间是条目数最多的主题。自习室开放时间反复上榜，可先核对各楼宇公告。上榜记录只反映榜单样本。',
    detail: {
      topicId: picked.id, title: picked.label, boardLabel,
      ranks: [{label: picked.label, color: picked.color, values: ranks}], evidence,
      analysis: `${boardLabel}的快照显示，「${picked.label}」从${samplePeriod.labels[0]}的第 ${ranks[0]} 名变化到${samplePeriod.labels[boardId === 'b' ? 2 : 3]}的第 ${ranks[boardId === 'b' ? 2 : 3]} 名。${boardId === 'b' ? '最后一个时点未上报，暂不判断最新变化。' : '名次变化只反映该榜单的相对位置，不能据此判断讨论量增减。'}${verification}`,
    },
  }
}
