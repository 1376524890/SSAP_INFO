export interface Profile {
  login: string
  must_change?: boolean
  role: 'student' | 'teacher' | 'admin'
  available_roles: Array<'student' | 'teacher'>
  home: string
  department: string
  position: string
  insights: boolean
}

export interface Citation {
  document?: string
  title: string
  publisher: string
  audience: string
  version: string
  effective_on?: string
  citation_url?: string
  original_url: string
  official_url?: string | null
  official_entry_url?: string | null
  source?: string
  excerpt?: string
  service_guide?: boolean
  service_fields?: {label: string; items: string[]}[]
  activity?: {activity_at: string | null; activity_end_at: string | null; location: string | null}
}

export interface Material extends Citation {
  wall_observation_id?: number | null
  document: string
  body: string
  category: string
  keywords: string[]
  activity_at: string | null
  activity_end_at: string | null
  location: string | null
  expires_on: string | null
}

export interface Topic {
  topic: string
  count: number
  unanswered: number | null
  change: number | null
  work: string
  sources: {name: string; count: number}[]
}

export interface Report {
  start: string
  end: string
  total: number
  topics: Topic[]
}

export interface Insights {
  reports: Report[]
  threshold: number
  definitions: string[][]
}

export interface Analysis {
  id: string
  metric: string
  label: string
  definition: string
  department: string
  category: string
  major?: string
  coverage: number
  comparison: number | null
  periods: {month: string; value: number | null; numerator: number | null; denominator: number | null; missing: string[]; reason?: string; groups?: {label:string; value:number|null; reason:string}[]}[]
  sources: {file: string; sheet: string; version: number; month: string; kind: string; catalog_id?: number; indexed?: boolean; reference_url?: string}[]
}

export interface AnalysisQuery {metric: string; months: string[]; category: string; review_status?: string; major?: string}

export interface Answer {
  analysis?: Analysis
  attachment_names?: string[]
  conversation_id?: string
  status?: 'answered' | 'clarify' | 'partial' | 'conflict' | 'no_evidence' | 'unavailable'
  clarification?: string
  pending_fields?: string[]
  conflicts?: {field: string; options: {title: string; publisher: string; items: string[]}[]}[]
  mode: 'generated' | 'evidence' | 'unanswered' | 'unavailable' | 'statistics'
  answer: string
  sources: Citation[]
  official_entry_url?: string | null
}

export class ApiError extends Error {
  constructor(message: string, readonly code?: string, readonly ticketId?: string) { super(message) }
}

export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, init)
  if (response.status === 401) {
    window.location.replace('/login')
    throw new Error('登录已过期')
  }
  if (!response.ok) {
    const payload = await response.json()
    const detail = payload.detail
    if (detail && typeof detail.message === 'string') {
      throw new ApiError([detail.message, detail.suggestion].filter(Boolean).join('。'), detail.code, detail.ticket_id)
    }
    throw new ApiError(typeof detail === 'string' ? detail : '请求失败，请核对输入后重试。')
  }
  return response.json()
}

export function route(path: string, parameters: Record<string, string>) {
  return path + '?' + new URLSearchParams(parameters).toString()
}

export const params = new URLSearchParams(location.search)

const activityDate = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', dateStyle: 'medium', timeStyle: 'short',
})
export function dateTime(iso: string) {
  return activityDate.format(new Date(iso))
}
