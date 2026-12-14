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

export type LiveResult = WallResult & {observations: {id:number;at:string;comparable:boolean;ranks:Record<string,number|null>;counts:Record<string,number|null>}[]; resultId: number; updatedAt: string; observedAt: string; threshold: number; previousAt: string | null; previousCounts: Record<string, number | null>; analysisByTopic: Record<string, string>; sourceRunId: string; catalogId: number | null; method?: 'semantic' | 'legacy'}
export type PeriodEntry = {start:string; reason:string; data:LiveResult|null}
export type LiveResponse = {
  periods?: PeriodEntry[]
  status: string
  latestObservation: {observed_at: string; status: string; run_id: string} | null
  analysisRetry?: {runId: string; phase: string; reason: string; attempts: number; nextAttempt: string | null}
  indexWait: {runId: string; deadline: string | null} | null
  data: LiveResult | null
}
export const statuses: Record<string, string> = {
  missing: '尚未收到榜单数据', partial: '本次采集不完整', failed: '本次采集失败',
  empty: '本次榜单为空', needs_collection: '等待采集包含正文的榜单', unconfigured: '分析服务尚未配置', analyzing: '正在整理或研判',
  indexing: '等待知识库索引', index_timeout: '知识库索引超时', analysis_failed: '研判失败', published: '已发布',
}
