<script setup lang="ts">
import { nextTick, onMounted, ref } from 'vue'
import Icon from './Icon.vue'
import AnswerText from './TeacherAnswerText.vue'
import { api, dateTime, params, type Answer, type Citation } from './api'

const outcomeLabel = (answer: Answer) => {
  const labels = {clarify: '需要补充', partial: '部分已确认', conflict: '口径待核',
    no_evidence: '暂无适用依据', unavailable: '服务暂不可用'}
  if (answer.status && answer.status !== 'answered') return labels[answer.status]
  return answer.mode === 'evidence' ? '已审核依据' : '问答结果'
}

const props = defineProps<{ student: boolean; collectStatistics?: boolean }>()
const draft = ref((params.get('q') ?? '').slice(0, 600))
const context = ref<{document: string; title: string}>()
const composer = ref<HTMLInputElement>()

function suggest(text: string) {
  draft.value = text
  composer.value?.focus()
}

function follow(source: Citation) {
  if (!source.document) return
  context.value = {document: source.document, title: source.title}
  composer.value?.focus()
}

function clearContext() {
  context.value = undefined
  error.value = ''
  composer.value?.focus()
}
const busy = ref(false)
const error = ref('')
const history = ref<HTMLElement>()
type Turn = {question: string; answer: Answer}
const turns = ref<Turn[]>([])
const conversations = ref<{id: string; updated_at: string}[]>([])
const conversation = ref('')
const historyBusy = ref(false)
const listBusy = ref(false)
const listError = ref('')
const historyOpen = ref(false)
const historyToggle = ref<HTMLButtonElement>()
const historySidebar = ref<HTMLElement>()
const pendingQuestion = ref('')

async function openHistory() {
  historyOpen.value = true
  await nextTick()
  historySidebar.value?.querySelector<HTMLElement>('.close-history')?.focus()
}
function closeHistory(restore = false) {
  if (!historyOpen.value) return
  historyOpen.value = false
  if (restore) historyToggle.value?.focus()
}
function historyKeys(event: KeyboardEvent) {
  if (!historyOpen.value) return
  if (event.key === 'Escape') { event.stopPropagation(); closeHistory(true); return }
  if (event.key !== 'Tab') return
  const items = [...(historySidebar.value?.querySelectorAll<HTMLElement>('button:not(:disabled)') ?? [])]
    .filter(item => item.getClientRects().length)
  if (!items.length) return
  if (event.shiftKey && document.activeElement === items[0]) {
    event.preventDefault(); items.at(-1)?.focus()
  } else if (!event.shiftKey && document.activeElement === items.at(-1)) {
    event.preventDefault(); items[0]?.focus()
  }
}

async function refreshHistory() {
  if (listBusy.value) return
  listBusy.value = true
  listError.value = ''
  try { conversations.value = await api<typeof conversations.value>('/api/conversations') }
  catch (failure) { listError.value = (failure as Error).message }
  finally { listBusy.value = false }
}
onMounted(() => {
  if (!props.student) return
  void refreshHistory()
})

function resetConversation() {
  closeHistory()
  conversation.value = ''
  turns.value = []
  draft.value = ''
  clearContext()
}

async function openConversation(id: string) {
  if (!id || busy.value || historyBusy.value) return
  closeHistory(true)
  historyBusy.value = true
  error.value = ''
  try {
    const selected = await api<{id: string; turns: Turn[]}>('/api/conversations/' + id)
    resetConversation()
    conversation.value = selected.id
    turns.value = selected.turns
    await nextTick()
    if (history.value) history.value.scrollTop = history.value.scrollHeight
  } catch (failure) {
    error.value = (failure as Error).message
  } finally { historyBusy.value = false }
}

async function deleteConversation() {
  if (!conversation.value || !window.confirm('删除这段对话？')) return
  historyBusy.value = true
  try {
    await api('/api/conversations/' + conversation.value, {method: 'DELETE'})
    resetConversation()
    await refreshHistory()
  } catch (failure) {
    error.value = (failure as Error).message
  } finally { historyBusy.value = false }
}

async function send() {
  const submittedDraft = draft.value
  const text = submittedDraft.trim()
  if (busy.value || historyBusy.value || text.length < 2) return
  busy.value = true
  pendingQuestion.value = text
  draft.value = ''
  error.value = ''
  void nextTick(() => { if (history.value) history.value.scrollTop = history.value.scrollHeight })
  try {
    const answer = await api<Answer>('/api/questions', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({
        text, save_history: props.student, conversation_id: conversation.value || undefined,
        document: props.student ? context.value?.document : params.get('document') ?? '',
        event_id: props.student && props.collectStatistics ? crypto.randomUUID() : undefined,
      }),
    })
    turns.value.push({question: text, answer})
    if (answer.conversation_id) {
      conversation.value = answer.conversation_id
      // History refresh failure should not turn a successfully stored answer into a retry.
      void refreshHistory()
    }
    await nextTick()
    if (props.student && history.value?.lastElementChild) {
      const box = history.value.getBoundingClientRect()
      const latest = history.value.lastElementChild.getBoundingClientRect()
      history.value.scrollTop += latest.top - box.top
    }
  } catch (failure) {
    // Restore a failed question only if the user has not started the next one.
    if (!draft.value) draft.value = submittedDraft
    error.value = (failure as Error).message
  } finally {
    pendingQuestion.value = ''
    busy.value = false
  }
}
</script>

<template>
  <div class="ask-layout" :class="{'student-workspace': student}">
    <div v-if="student && historyOpen" class="history-scrim" aria-hidden="true" @click="closeHistory(true)"></div>
    <aside v-if="student" ref="historySidebar" id="student-history-panel" class="history-panel"
      :class="{'drawer-open': historyOpen}" aria-labelledby="student-history-title" @keydown="historyKeys">
      <header class="history-header">
        <h2 id="student-history-title">历史对话</h2>
        <button type="button" class="icon-control close-history" aria-label="关闭历史对话" @click="closeHistory(true)">×</button>
      </header>
      <button type="button" class="button secondary new-conversation" :disabled="busy || historyBusy" @click="resetConversation">
        <span aria-hidden="true">＋</span> 新对话
      </button>
      <div class="history-list-label"><strong>最近对话</strong><span v-if="conversations.length">{{ conversations.length }} 条</span></div>
      <p v-if="listBusy" role="status">正在加载历史…</p>
      <p v-else-if="listError" role="alert">{{ listError }} <button type="button" class="link-button" @click="refreshHistory">重试</button></p>
      <p v-else-if="!conversations.length">还没有历史对话。</p>
      <ul v-else aria-label="最近对话">
        <li v-for="(item, index) in conversations" :key="item.id">
          <button type="button" :data-conversation-id="item.id" :aria-current="conversation === item.id ? 'true' : undefined"
            :disabled="busy || historyBusy" @click="openConversation(item.id)">
            <strong>对话 {{ index + 1 }}</strong><span>{{ dateTime(item.updated_at) }}</span>
          </button>
        </li>
      </ul>
      <button v-if="conversation" type="button" class="link-button remove-conversation" :disabled="busy || historyBusy" @click="deleteConversation">删除当前对话</button>
    </aside>
    <div class="ask-card" :class="{'ask-mobile': student}">
      <div v-if="student" class="conversation-bar">
        <button ref="historyToggle" type="button" class="button secondary mobile-history" aria-controls="student-history-panel"
          :aria-expanded="historyOpen" @click="openHistory"><span aria-hidden="true">☰</span> 历史对话</button>
        <div><h1>学工问答</h1><p>政策 · 办事 · 实习就业 · 学院活动</p></div>
        <p v-if="historyBusy" class="history-status" role="status">正在加载对话…</p>
      </div>
    <div v-if="!turns.length && !pendingQuestion" class="card ask-welcome">
      <span class="shortcut-icon"><Icon name="ask" /></span>
      <h2>{{ student ? '今天想办什么？' : '查询本院议题和授权工作资料' }}</h2>
      <div class="chips">
        <button type="button" class="chip" v-for="example in (student
          ? ['实习证明需要准备哪些材料？', '就业协议与实习协议有什么区别？', '学院活动怎么报名？']
          : ['本院近期有哪些实习就业议题？', '议题事件数是怎么算出来的？'])"
          :key="example" @click="suggest(example)">{{ example }}</button>
      </div>
    </div>
    <p v-if="student && pendingQuestion" class="sr-only" role="status">正在查找相关资料</p>
    <div ref="history" class="turns" aria-live="polite" :aria-busy="busy">
      <article v-for="(turn, index) in turns" :key="index" class="turn">
        <p class="question">{{ turn.question }}</p>
        <div class="card answer-card" :class="{ notice: ['unanswered', 'unavailable'].includes(turn.answer.mode) || turn.answer.status === 'conflict' }">
          <h2>{{ outcomeLabel(turn.answer) }}</h2>
          <AnswerText v-if="student" :text="turn.answer.answer" />
          <p v-else class="preserve">{{ turn.answer.answer }}</p>
          <section v-for="(conflict, index) in turn.answer.conflicts" :key="index" class="answer-conflict">
            <h3>{{ conflict.field }}</h3>
            <ul>
              <li v-for="option in conflict.options" :key="option.title">
                <strong>{{ option.title }}</strong>（{{ option.publisher }}）：{{ option.items.join('、') }}
              </li>
            </ul>
          </section>
          <p v-if="turn.answer.pending_fields?.length && turn.answer.status !== 'conflict'" class="muted">
            待核：{{ turn.answer.pending_fields.join('、') }}
          </p>
          <p v-if="turn.answer.sources.length" class="source-heading">依据与出处 <span>{{ turn.answer.sources.length }} 项</span></p>
          <ol v-if="turn.answer.sources.length" class="citations">
            <li v-for="source in turn.answer.sources" :key="source.title + source.version">
              <strong>{{ source.title }}</strong>
              <div class="muted">{{ source.publisher }} ／ {{ source.version }}<span v-if="source.effective_on"> ／ {{ source.effective_on }}生效</span></div>
              <p class="muted">适用范围：{{ source.audience }}</p>
              <template v-if="student && source.activity">
                <p v-if="source.activity.activity_at" class="muted">时间：{{ dateTime(source.activity.activity_at) }}<span v-if="source.activity.activity_end_at"> 至 {{ dateTime(source.activity.activity_end_at) }}</span></p>
                <p v-if="source.activity.location" class="muted">地点：{{ source.activity.location }}</p>
              </template>
              <details v-if="student && source.service_fields?.length" class="inline-guide">
                <summary>办理要点</summary>
                <div class="guide-checklist">
                  <section v-for="field in source.service_fields" :key="field.label">
                    <h3>{{ field.label }}</h3>
                    <component v-if="field.items.length" :is="field.label === '办理步骤' ? 'ol' : 'ul'">
                      <li v-for="(item, index) in field.items" :key="index">{{ item }}</li>
                    </component>
                    <p v-else class="muted">现行指引未说明，请向负责部门核实。</p>
                  </section>
                </div>
              </details>
              <p v-if="source.excerpt && (!student || !source.service_fields?.length)" class="preserve">{{ source.excerpt }}</p>
              <div class="actions">
                <a class="source-link" :href="source.citation_url || source.original_url" :target="source.original_url.startsWith('/') ? undefined : '_blank'" rel="noopener noreferrer">{{ source.original_url === '/staff/definitions' ? '查看数据口径' : '查看原文' }}</a>
                <button v-if="student && source.service_guide && source.document" type="button" class="source-link follow-link" :disabled="busy" @click="follow(source)">继续问这件事</button>
                <a v-if="source.official_entry_url" class="source-link official-link" :href="source.official_entry_url" target="_blank" rel="noopener noreferrer">{{ student && source.activity ? '官方活动入口' : '官方办理入口' }} ↗</a>
              </div>
            </li>
          </ol>
          <a v-if="student && turn.answer.official_entry_url && ['unanswered', 'unavailable'].includes(turn.answer.mode)" class="source-link official-link" :href="turn.answer.official_entry_url" target="_blank" rel="noopener noreferrer">前往官方渠道核实 ↗</a>
        </div>
      </article>
      <article v-if="student && pendingQuestion" class="turn pending-turn">
        <p class="question">{{ pendingQuestion }}</p>
        <p class="answer-progress" aria-hidden="true"><span aria-hidden="true"></span>正在查找相关资料…</p>
      </article>
    </div>
    <form @submit.prevent="send" class="ask-form">
      <p v-if="error" role="alert" class="notice ask-error">{{ error }}</p>
      <div v-if="context" class="ask-guide-context">
        <span>正在追问：{{ context.title }}</span>
        <button type="button" class="link-button" :disabled="busy" @click="clearContext">换个问题</button>
      </div>
      <label class="sr-only" for="question">输入问题</label>
      <div class="input-row">
        <input id="question" ref="composer" v-model="draft" maxlength="600" minlength="2" placeholder="输入问题" required>
        <button class="button" :disabled="busy || historyBusy">{{ busy ? '查询中' : '发送' }}</button>
      </div>
    </form>
    </div>
  </div>
</template>

<style scoped>
.ask-mobile { min-width: 0; }
.ask-mobile .ask-welcome { border: 0; padding: clamp(16px, 3vw, 32px); background: transparent; gap: 8px; }
.ask-mobile .ask-welcome h2 { color: #173b60; font-size: clamp(1.22rem, 3vw, 1.7rem); }
.ask-mobile .ask-welcome .chips { gap: 7px; margin-top: 4px; }
.ask-mobile .ask-welcome .chip { color: #254d77; background: #fff; border: 1px solid #ceddf0; border-radius: 8px; }
.ask-mobile .ask-welcome .chip:hover { background: #e9f2fb; }

.student-workspace { display: grid; grid-template-columns: clamp(200px, 19vw, 258px) minmax(0, 1fr); min-width: 0; min-height: 0; flex: 1; align-items: stretch; }
.student-workspace .ask-mobile { width: min(100%, 1050px); margin-inline: auto; padding: clamp(16px, 2.3vw, 32px); overflow: visible; }
.conversation-bar { display: flex; gap: 12px; align-items: center; flex-wrap: wrap; padding-bottom: 10px; border-bottom: 1px solid #d8e4f0; color: #143555; }
.conversation-bar h1 { margin: 0; font-size: clamp(1.12rem, 2vw, 1.5rem); }
.conversation-bar p { color: #506a84; font-size: .82rem; margin: 2px 0 0; }
.history-panel { display: flex; flex-direction: column; gap: 10px; min-width: 0; min-height: 0; padding: 18px 12px; border-right: 1px solid #d6e3f0; background: #edf3fa; }
.history-header, .history-list-label { display: flex; justify-content: space-between; align-items: center; gap: 8px; padding: 0 5px; color: #1d3f64; }
.history-header h2 { font-size: 1rem; margin: 0; }
.history-list-label { font-size: .81rem; }
.history-panel .new-conversation { width: 100%; display: flex; justify-content: flex-start; gap: 6px; min-height: 40px; padding: 5px 10px; }
.history-list-label span, .history-panel li span, .history-status, .history-panel p { color: #516984; font-size: .76rem; }
.history-panel p { margin: 0; padding: 4px 5px; }
.history-panel ul { flex: 0 1 auto; min-height: 0; max-height: min(68dvh, 760px); margin: 0; padding: 0 2px 0 0; list-style: none; overflow: auto; overscroll-behavior: contain; }
.history-panel li button { width: 100%; padding: 8px; display: grid; gap: 1px; text-align: left; border: 0; border-radius: 7px; color: #234366; background: transparent; font-size: .82rem; }
.history-panel li button:hover, .history-panel li button[aria-current] { background: #dceafb; }
.remove-conversation { font-size: .8rem; align-self: flex-start; color: #854f4e; }
.mobile-history, .close-history, .history-scrim { display: none; }
@media (max-width: 850px) {
  .student-workspace { grid-template-columns: minmax(0, 1fr); }
  .mobile-history { display: inline-flex; min-height: 40px; gap: 5px; padding-inline: 8px; font-size: .8rem; }
  .history-panel { display: none; }
  .history-panel.drawer-open { display: flex; position: fixed; z-index: 20; inset: 0 auto 0 0; width: min(310px, 87vw); box-shadow: 12px 0 32px #122e5333; padding-bottom: max(16px, env(safe-area-inset-bottom)); }
  .history-panel ul { max-height: none; }
  .history-scrim { display: block; position: fixed; z-index: 19; inset: 0; background: #142a4566; }
  .close-history { display: grid; place-items: center; width: 38px; height: 38px; border: 1px solid #bccde1; background: #fff; color: #234366; border-radius: 8px; font-size: 1.35rem; }
}
.ask-mobile .answer-card { border-radius: 12px; border-left-width: 2px; padding: clamp(12px, 2vw, 20px); }
.ask-mobile .answer-card > h2 { color: #234a72; font-size: .9rem; }
.answer-progress { display: flex; align-items: center; gap: 8px; padding: 10px 12px; color: #476580; background: #edf4fb; border-radius: 9px; font-size: .84rem; }
.answer-progress span { width: 8px; height: 8px; border-radius: 50%; background: #3e7bab; box-shadow: 0 0 0 3px #d2e3f4; }
.ask-mobile .ask-form { border-color: #c5d8ec; padding: 9px; }
.ask-mobile .input-row input { border-color: #d1dfed; min-width: 0; }
.ask-mobile .input-row .button { min-width: 66px; background: #1c4c80; }
.ask-mobile .input-row .button:hover:not(:disabled) { background: #153c65; }
</style>
