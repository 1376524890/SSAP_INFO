export type ReviewStatus = 'pending' | 'approved' | 'needs_edit' | 'rejected'
export type ReviewDecision = Exclude<ReviewStatus, 'pending'>

export interface ReviewRow {
  id: string
  title: string
  category: string
  source_name: string
  submitted_at: string
  status: ReviewStatus
}

export interface ReviewTicket extends ReviewRow {
  revision: number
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
  publication_status: 'not_published' | 'indexing' | 'published' | 'index_failed'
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
  if (response.status === 409) throw new ReviewError(409, '工单已由其他人更新，请刷新后重新核对。')
  if (response.status === 422) throw new ReviewError(422, '提交未通过校验，请检查审核意见或重新加载工单。')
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
export function decideReview(ticket: ReviewTicket, decision: ReviewDecision, note: string, signal: AbortSignal) {
  return request<ReviewTicket>(root + '/' + encodeURIComponent(ticket.id) + '/decision', signal, {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({expected_revision: ticket.revision, decision, reviewer_note: note}),
  })
}
