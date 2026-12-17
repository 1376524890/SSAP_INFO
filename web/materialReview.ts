export type ReviewStatus = 'pending' | 'approved' | 'needs_edit' | 'rejected'
export type ReviewDecision = Exclude<ReviewStatus, 'pending'>
// The information Agent's judgement of the page's place in the source: core is what the source
// publishes for its readers, related describes the source itself, off_topic does not belong.
export type Relevance = 'core' | 'related' | 'off_topic' | ''

export interface ReviewRow {
  id: string
  title: string
  category: string
  source_name: string
  submitted_at: string
  status: ReviewStatus
  relevance: Relevance
  // The platform approved it on the Agent's judgement; nobody reviewed it.
  auto_approved?: boolean
  // What the platform suggests for a pending ticket and why. The automatic decision follows it,
  // so the queue never shows a suggestion the platform will not act on.
  suggestion?: {action: 'approve' | 'reject' | 'review'; reason: string | null}
}

export type MaterialRelation = 'new_material' | 'new_version' | 'duplicate' | 'supersede_pending'
export interface VersionEvidence {
  suggested_scope?: 'school' | 'college'
  scope_locked?: boolean
  review_department?: string
  relation: MaterialRelation
  relation_confidence: 'high' | 'medium' | 'low'
  relation_reason?: string
  relation_origin?: 'agent' | 'code'
  compared_with: string | null
  compared_version: string | null
  changes: {field: string; before: string; after: string; impact: string; old_evidence: string; new_evidence: string}[]
  paragraphs: {kind: 'unchanged' | 'added' | 'removed' | 'modified'; old: string[]; new: string[]}[]
  effective_conflict: {present: boolean; reasons: string[]}
  scores: {version_id: string; version: string; document: string; body: number; title: number;
           number: number | null; hash_equal: boolean; matched_fields: string[]; changed_fields: string[]}[]
}
export interface ReviewUpdate {
  publication_scope?: 'school' | 'college'
  publication_mode: 'immediate' | 'scheduled'
  expected_current_version: string
  relation?: Exclude<MaterialRelation, 'duplicate'>
  corrected_document?: string
  confirm_incomplete?: boolean
  effective_on?: string
  category?: string
  audience?: 'student' | 'teacher' | 'all'
  activity_at?: string
  location?: string
  title?: string
  search_summary?: string
  keywords?: string[]
}

export interface ReviewTicket extends ReviewRow {
  workbook?: {
    filename: string
    skipped: string[]
    sheets: Array<{name:string; header:number; headers:string[]; count:number; purpose:string;
      month:string; statistics:boolean; warning:string; note:string; fields:Record<string,string>;
      links:Array<{field:string; target:string}>}>
  }
  revision: number
  document: string
  version: string
  version_evidence?: Partial<VersionEvidence>
  current_version?: {id: string; version: string; effective_on: string} | null
  reviewer_relation?: {relation: MaterialRelation; original_relation: MaterialRelation | null; reason: string; document: string; compared_version?: string}
  extraction_ok?: boolean
  search_summary?: string
  keywords?: string[]
  runtime_metrics?: {rounds?: number; llm_calls?: number; limit_reached?: boolean; timed_out?: boolean; elapsed_seconds?: number}
  activity_at?: string | null
  location?: string | null
  department: string
  audience: string
  effective_on: string | null
  expires_on: string | null
  source_url: string | null
  summary: string
  document_text: string
  version_note: string
  quality_flags: string[]
  reviewer_note: string | null
  can_decide: boolean
  publication_status: 'archived' | 'not_published' | 'indexing' | 'published' | 'index_failed' | 'scheduled'
}

interface ReviewPage { items: ReviewRow[]; next_cursor: string | null }
const root = '/api/staff/material-reviews'

export class ReviewError extends Error {
  constructor(readonly status: number, message: string) { super(message) }
}

async function request<T>(path: string, signal: AbortSignal, init?: RequestInit): Promise<T> {
  let response: Response
  try {
    response = await fetch(path, {...init, signal, credentials: 'same-origin', cache: 'no-store'})
  } catch (error) {
    if (signal.aborted) throw error
    throw new ReviewError(0, '连接失败，请重试。')
  }
  const contentType = response.headers.get('content-type') ?? ''
  if (response.status === 401) {
    location.replace('/login')
    throw new ReviewError(401, '登录已过期。')
  }
  if (response.status === 403) throw new ReviewError(403, '当前账号没有此范围的资料审核权限。')
  if (response.status === 409 || response.status === 422) {
    const {detail} = await response.json()
    throw new ReviewError(response.status, typeof detail === 'string' ? detail : '请检查审核字段并重新提交。')
  }
  if (response.status === 404 || response.status === 405 || response.status === 501 || (response.ok && !contentType.includes('json'))) {
    throw new ReviewError(404, path === root || path.startsWith(root + '?')
      ? '审核工单服务尚未接入。已发布资料仍可正常查看。' : '此工单已不可用，或详情/提交接口尚未接入。')
  }
  if (!response.ok) throw new ReviewError(response.status, '工单服务暂不可用，请稍后重试。')
  try {
    return await response.json() as T
  } catch {
    throw new ReviewError(response.status, '工单服务返回的数据格式不正确。')
  }
}

export function listReviews(status: ReviewStatus | 'all', signal: AbortSignal, cursor?: string) {
  const query = new URLSearchParams({status, limit: '30'})
  if (cursor) query.set('cursor', cursor)
  return request<ReviewPage>(root + '?' + query, signal)
}
export function getReview(id: string, signal: AbortSignal) {
  return request<ReviewTicket>(root + '/' + encodeURIComponent(id), signal)
}
export function decideReview(ticket: ReviewTicket, decision: ReviewDecision, note: string, signal: AbortSignal, update?: ReviewUpdate) {
  return request<ReviewTicket>(root + '/' + encodeURIComponent(ticket.id) + '/decision', signal, {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({expected_revision: ticket.revision, decision, reviewer_note: note, ...update}),
  })
}
