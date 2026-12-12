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
