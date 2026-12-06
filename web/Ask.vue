<script setup lang="ts">
import { nextTick, ref } from 'vue'
import Icon from './Icon.vue'
import { api, params, route, type Answer, type Material } from './api'

const props = defineProps<{ student: boolean; guide?: Material }>()
const draft = ref((params.get('q') ?? '').slice(0, 600))
const document = params.get('document') ?? ''
const consent = ref(false)
const busy = ref(false)
const error = ref('')
const history = ref<HTMLElement>()
const turns = ref<{question: string; answer: Answer}[]>([])

async function send() {
  const submittedDraft = draft.value
  const text = submittedDraft.trim()
  if (busy.value || text.length < 2) return
  busy.value = true
  draft.value = ''
  error.value = ''
  try {
    const answer = await api<Answer>('/api/questions', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({
        text, document,
        event_id: props.student && consent.value ? crypto.randomUUID() : undefined,
      }),
    })
    turns.value.push({question: text, answer})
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
    <div v-if="guide" class="ask-guide-context">
      <a :href="route('/services', {id: guide.document})">{{ guide.title }} · 办理详情</a>
      <span class="muted">本次只查询这项指引</span>
      <a href="/ask">换个事项</a>
    </div>
    <div v-if="!turns.length" class="card ask-welcome">
      <span class="shortcut-icon"><Icon name="ask" /></span>
      <h2>{{ student ? '你想了解哪项政策或办事流程？' : '查询本院议题和授权工作资料' }}</h2>
      <div class="chips">
        <button type="button" class="chip" v-for="example in (student
          ? (guide ? ['需要准备哪些材料？', '办理步骤是什么？'] : ['实习证明在哪里办？', '就业协议与实习协议有什么区别？'])
          : ['本院近期有哪些实习就业议题？', '议题事件数是怎么算出来的？'])"
          :key="example" @click="draft = example">{{ example }}</button>
      </div>
    </div>
    <div ref="history" class="turns" aria-live="polite" :aria-busy="busy">
      <article v-for="(turn, index) in turns" :key="index" class="turn">
        <p class="question">{{ turn.question }}</p>
        <div class="card answer-card" :class="{ notice: ['unanswered', 'unavailable'].includes(turn.answer.mode) }">
          <h2>{{ turn.answer.mode === 'evidence' ? '已审核依据' : '问答结果' }}</h2>
          <p class="preserve">{{ turn.answer.answer }}</p>
          <p v-if="turn.answer.sources.length" class="source-heading">依据与出处 <span>{{ turn.answer.sources.length }} 项</span></p>
          <ol v-if="turn.answer.sources.length" class="citations">
            <li v-for="source in turn.answer.sources" :key="source.title + source.version">
              <strong>{{ source.title }}</strong>
              <div class="muted">{{ source.publisher }} ／ {{ source.version }}<span v-if="source.effective_on"> ／ {{ source.effective_on }}生效</span></div>
              <p class="muted">适用范围：{{ source.audience }}</p>
              <p v-if="source.excerpt" class="preserve">{{ source.excerpt }}</p>
              <div class="actions">
                <a class="source-link" :href="source.citation_url || source.original_url" :target="source.original_url.startsWith('/') ? undefined : '_blank'" rel="noopener noreferrer">{{ source.original_url === '/staff/definitions' ? '查看数据口径' : '查看原文' }}</a>
                <a v-if="student && !guide && source.service_guide && source.document" class="source-link" :href="route('/services', {id: source.document})">查看办理详情</a>
                <a v-if="source.official_entry_url" class="source-link official-link" :href="source.official_entry_url" target="_blank" rel="noopener noreferrer">官方办理入口 ↗</a>
              </div>
            </li>
          </ol>
          <a v-if="student && guide && turn.answer.official_entry_url && ['unanswered', 'unavailable'].includes(turn.answer.mode)" class="source-link official-link" :href="turn.answer.official_entry_url" target="_blank" rel="noopener noreferrer">前往官方渠道核实 ↗</a>
          <a v-if="student && !guide" class="button secondary" href="/services">查看办事指引</a>
        </div>
      </article>
    </div>
    <form @submit.prevent="send" class="ask-form">
      <p v-if="error" role="alert" class="notice ask-error">{{ error }}</p>
      <label class="sr-only" for="question">输入问题</label>
      <div class="input-row">
        <input id="question" v-model="draft" maxlength="600" minlength="2" placeholder="输入问题" required>
        <button class="button" :disabled="busy">{{ busy ? '查询中' : '发送' }}</button>
      </div>
      <label v-if="student" class="consent"><input v-model="consent" type="checkbox">自愿纳入匿名主题统计，仅记录主题及是否有答复</label>
    </form>
  </div>
</template>
