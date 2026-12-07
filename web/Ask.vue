<script setup lang="ts">
import { nextTick, onMounted, ref } from 'vue'
import Icon from './Icon.vue'
import { api, dateTime, params, type Answer, type Citation } from './api'

const outcomeLabel = (answer: Answer) => {
  const labels = {clarify: '需要补充', partial: '部分已确认', conflict: '口径待核',
    no_evidence: '暂无适用依据', unavailable: '服务暂不可用'}
  if (answer.status && answer.status !== 'answered') return labels[answer.status]
  return answer.mode === 'evidence' ? '已审核依据' : '问答结果'
}

const props = defineProps<{ student: boolean }>()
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
const consent = ref(false)
const busy = ref(false)
const error = ref('')
const history = ref<HTMLElement>()
type Turn = {question: string; answer: Answer}
const turns = ref<Turn[]>([])
const conversations = ref<{id: string; updated_at: string}[]>([])
const conversation = ref('')
const historyBusy = ref(false)

async function refreshHistory() {
  conversations.value = await api<typeof conversations.value>('/api/conversations')
}

onMounted(async () => {
  if (!props.student) return
  try { await refreshHistory() }
  catch (failure) { error.value = (failure as Error).message }
})

function resetConversation() {
  conversation.value = ''
  turns.value = []
  draft.value = ''
  clearContext()
}

async function openConversation(id: string) {
  if (!id || busy.value) return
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
  draft.value = ''
  error.value = ''
  try {
    const answer = await api<Answer>('/api/questions', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({
        text, save_history: props.student, conversation_id: conversation.value || undefined,
        document: props.student ? context.value?.document : params.get('document') ?? '',
        event_id: props.student && consent.value ? crypto.randomUUID() : undefined,
      }),
    })
    turns.value.push({question: text, answer})
    if (answer.conversation_id) {
      conversation.value = answer.conversation_id
      // History refresh failure should not turn a successfully stored answer into a retry.
      void refreshHistory().catch(() => {})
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
    busy.value = false
  }
}
</script>

<template>
  <div class="ask-card" :class="{'ask-mobile': student}">
    <div v-if="student" class="student-history">
      <label class="sr-only" for="student-history">历史对话</label>
      <select id="student-history" :value="conversation" :disabled="busy || historyBusy"
        @change="openConversation(($event.target as HTMLSelectElement).value)">
        <option value="" disabled>历史对话</option>
        <option v-for="(item, index) in conversations" :key="item.id" :value="item.id">对话 {{ index + 1 }} · {{ dateTime(item.updated_at) }}</option>
      </select>
      <button type="button" class="link-button" :disabled="busy || historyBusy" @click="resetConversation">新对话</button>
      <button v-if="conversation" type="button" class="link-button" :disabled="busy || historyBusy" @click="deleteConversation">删除对话</button>
    </div>
    <div v-if="!turns.length" class="card ask-welcome">
      <span class="shortcut-icon"><Icon name="ask" /></span>
      <h2>{{ student ? '今天想办什么？' : '查询本院议题和授权工作资料' }}</h2>
      <div class="chips">
        <button type="button" class="chip" v-for="example in (student
          ? ['实习证明需要准备哪些材料？', '就业协议与实习协议有什么区别？', '学院活动怎么报名？']
          : ['本院近期有哪些实习就业议题？', '议题事件数是怎么算出来的？'])"
          :key="example" @click="suggest(example)">{{ example }}</button>
      </div>
    </div>
    <div ref="history" class="turns" aria-live="polite" :aria-busy="busy">
      <article v-for="(turn, index) in turns" :key="index" class="turn">
        <p class="question">{{ turn.question }}</p>
        <div class="card answer-card" :class="{ notice: ['unanswered', 'unavailable'].includes(turn.answer.mode) || turn.answer.status === 'conflict' }">
          <h2>{{ outcomeLabel(turn.answer) }}</h2>
          <p class="preserve">{{ turn.answer.answer }}</p>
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
      <label v-if="student" class="consent"><input v-model="consent" type="checkbox">自愿纳入匿名主题统计，仅记录主题及是否有答复</label>
    </form>
  </div>
</template>
