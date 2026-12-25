<script setup lang="ts">
import {nextTick, onBeforeUnmount, onMounted, ref, watch} from 'vue'
import {api, dateTime, type Answer} from './api'

const props = defineProps<{ busy: boolean; panelId: string }>()
type Turn = {question: string; answer: Answer}
const emit = defineEmits<{reset: []; restore: [turns: Turn[]]; failure: [message: string]}>()
const desktopOpen = ref(true)
type Conversation = {id: string; updated_at: string; title: string | null; needs_title: boolean}
const conversations = ref<Conversation[]>([])
const titleError = ref('')
let naming = false
let disposed = false
let revision = 0
onBeforeUnmount(() => { disposed = true })

async function nameHistory() {
  if (naming || disposed) return
  naming = true
  titleError.value = ''
  try {
    while (!disposed) {
      const item = conversations.value.find(row => row.needs_title && row.id === conversation.value)
        ?? conversations.value.find(row => row.needs_title)
      if (!item) break
      item.needs_title = false
      const result = await api<{title: string | null}>('/api/conversations/' + item.id + '/title', {method: 'POST'})
      const current = conversations.value.find(row => row.id === item.id)
      if (current && current.updated_at === item.updated_at) {
        current.title = result.title
        current.needs_title = false
      }
    }
  } catch (failure) {
    titleError.value = (failure as Error).message
  } finally { naming = false }
}
const conversation = defineModel<string>({required: true})
const historyBusy = ref(false)
const listBusy = ref(false)
const listError = ref('')
const historyOpen = ref(false)
const historyToggle = ref<HTMLButtonElement>()
const historySidebar = ref<HTMLElement>()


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
  const request = ++revision
  listBusy.value = true
  listError.value = ''
  try {
    const rows = await api<Conversation[]>('/api/conversations')
    if (request !== revision || disposed) return
    conversations.value = rows
    void nameHistory()
  }
  catch (failure) { if (request === revision) listError.value = (failure as Error).message }
  finally { if (request === revision) listBusy.value = false }
}
// Keep only the selected ID in this browser history entry. Re-authorize every restore.
watch(conversation, id => {
  window.history.replaceState({...window.history.state, [props.panelId]: id}, '')
})
onMounted(() => {
  const id = window.history.state?.[props.panelId]
  if (id && !new URLSearchParams(location.search).has('document')) void openConversation(id)
  void refreshHistory()
})

function resetConversation() {
  closeHistory()
  conversation.value = ''
  emit('reset')
}

async function openConversation(id: string) {
  if (!id || props.busy || historyBusy.value) return
  closeHistory(true)
  historyBusy.value = true
  emit('failure', '')
  try {
    const selected = await api<{id: string; turns: Turn[]}>('/api/conversations/' + id)
    if (disposed || props.busy) return
    if (conversation.value !== selected.id) resetConversation()
    conversation.value = selected.id
    emit('restore', selected.turns)
  } catch (failure) {
    emit('failure', (failure as Error).message)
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
    emit('failure', (failure as Error).message)
  } finally { historyBusy.value = false }
}


defineExpose({refreshHistory, historyBusy})
</script>

<template>
  <div class="conversation-layout" :class="{'with-history': desktopOpen}">
    <div v-if="historyOpen" class="history-scrim" aria-hidden="true" @click="closeHistory(true)"></div>
    <aside ref="historySidebar" :id="panelId" class="history-panel"
      :class="{'drawer-open': historyOpen, 'desktop-closed': !desktopOpen}" :aria-labelledby="panelId + '-title'" @keydown="historyKeys">
      <header class="history-header">
        <h2 :id="panelId + '-title'">历史对话</h2>
        <button type="button" class="icon-control close-history" aria-label="关闭历史对话" @click="closeHistory(true)">×</button>
        <button type="button" class="link-button desktop-history" @click="desktopOpen = false">收起</button>
      </header>
      <button type="button" class="button secondary new-conversation" :disabled="busy || historyBusy" @click="resetConversation">
        <span aria-hidden="true">＋</span> 新对话
      </button>
      <div class="history-list-label"><strong>最近对话</strong><span v-if="conversations.length">{{ conversations.length }} 条</span></div>
      <p v-if="listBusy && !conversations.length" role="status">正在加载历史…</p>
      <p v-else-if="listError" role="alert">{{ listError }} <button type="button" class="link-button" @click="refreshHistory">重试</button></p>
      <p v-if="!listBusy && !listError && !conversations.length">还没有历史对话。</p>
      <ul v-if="conversations.length" aria-label="最近对话">
        <li v-for="item in conversations" :key="item.id">
          <button type="button" :data-conversation-id="item.id" :aria-current="conversation === item.id ? 'true' : undefined"
            :disabled="busy || historyBusy" @click="openConversation(item.id)">
            <strong :title="item.title || undefined">{{ item.title || '未命名对话' }}</strong><span>{{ dateTime(item.updated_at) }}</span>
          </button>
        </li>
      </ul>
      <p v-if="titleError" role="status">{{ titleError }} <button class="link-button" type="button" @click="refreshHistory">重新加载</button></p>
      <button v-if="conversation" type="button" class="link-button remove-conversation" :disabled="busy || historyBusy" @click="deleteConversation">删除当前对话</button>
    </aside>

    <div class="conversation-content">
      <button ref="historyToggle" type="button" class="button secondary mobile-history" :aria-controls="panelId"
        :aria-expanded="historyOpen" @click="openHistory"><span aria-hidden="true">☰</span> 历史对话</button>
      <button v-if="!desktopOpen" type="button" class="button secondary desktop-history" :aria-controls="panelId"
        @click="desktopOpen = true">展开历史对话</button>
      <p v-if="historyBusy" class="history-status" role="status">正在加载对话…</p>
      <slot />
    </div>
  </div>
</template>

<style scoped>
.conversation-layout { display: grid; grid-template-columns: minmax(0, 1fr); min-width: 0; min-height: 0; flex: 1; }
.conversation-layout.with-history { grid-template-columns: clamp(185px, 17vw, 248px) minmax(0, 1fr); }
.conversation-content { min-width: 0; min-height: 0; display: flex; flex-direction: column; }
.conversation-content > .button { align-self: flex-start; margin: 8px; }
@media (max-width: 850px) { .conversation-layout.with-history { grid-template-columns: minmax(0, 1fr); } }
.history-panel { display: flex; flex-direction: column; gap: 10px; min-width: 0; min-height: 0; padding: 18px 12px; border-right: 1px solid var(--border); background: var(--surface); }
.history-header, .history-list-label { display: flex; justify-content: space-between; align-items: center; gap: 8px; padding: 0 5px; color: var(--blue); }
.history-header h2 { font-size: 1rem; margin: 0; }
.history-list-label { font-size: .81rem; }
.history-panel .new-conversation { width: 100%; display: flex; justify-content: flex-start; gap: 6px; min-height: 40px; padding: 5px 10px; background: var(--paper); }
.history-list-label span, .history-panel li span, .history-status, .history-panel p { color: var(--muted); font-size: .76rem; }
.history-panel p { margin: 0; padding: 4px 5px; }
.history-panel ul { flex: 0 1 auto; min-height: 0; max-height: min(72dvh, 810px); margin: 0; padding: 0 2px 0 0; list-style: none; overflow: auto; scrollbar-width: thin; overscroll-behavior: contain; }
.history-panel li button { width: 100%; padding: 6px 8px; display: grid; gap: 1px; text-align: left; border: 0; border-radius: 12px; color: var(--navy); background: transparent; font-size: .82rem; }
.history-panel li strong { min-width: 0; overflow-wrap: anywhere; line-height: 1.45; }
.history-panel li button:hover, .history-panel li button[aria-current] { background: var(--tint); }
.remove-conversation { font-size: .8rem; align-self: flex-start; color: #854f4e; }
.mobile-history, .close-history, .history-scrim, .desktop-history { display: none; }
@media (max-width: 850px) {
  .mobile-history { display: inline-flex; min-height: 40px; gap: 5px; padding-inline: 8px; font-size: .8rem; }
  .history-panel { display: none; }
  .history-panel.drawer-open { display: flex; position: fixed; z-index: 40; inset: 0 auto 0 0; width: min(310px, 87vw); box-shadow: 12px 0 32px #122e5333; padding-bottom: max(16px, env(safe-area-inset-bottom)); }
  .history-panel ul { max-height: none; }
  .history-scrim { display: block; position: fixed; z-index: 39; inset: 0; background: #142a4566; }
  .close-history { display: grid; place-items: center; width: 38px; height: 38px; border: 1px solid var(--border); background: #fff; color: var(--blue); border-radius: 8px; font-size: 1.35rem; }
}

@media (min-width: 851px) {
  .history-panel.desktop-closed { display: none; }
  .desktop-history { display: inline-flex; }
}
</style>
