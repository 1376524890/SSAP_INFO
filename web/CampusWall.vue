<script setup lang="ts">
import { computed, defineAsyncComponent, onMounted, ref } from 'vue'
import { api, dateTime } from './api'

const Trend = defineAsyncComponent(() => import('./Trend.vue'))
type Period = {
  start: string
  end: string
  status: 'complete' | 'empty' | 'below_threshold' | 'missing' | 'partial' | 'failed'
  received_at: string | null
  displayed_count: number | null
  topics: {name: string; count: number}[]
}
const labels: Record<Period['status'], string> = {
  complete: '本期已收到完整批次',
  empty: '本期无热点',
  below_threshold: '本期有事件，暂无达到展示门槛的议题',
  missing: '本期没收到数据',
  partial: '本期仅收到部分数据',
  failed: '本期数据交付失败',
}
const data = ref<{source: string; threshold: number; periods: Period[]}>()
const error = ref('')
const current = computed(() => data.value?.periods.at(-1))
const trend = computed(() => {
  const periods = data.value?.periods ?? []
  const names = [...new Set(periods.flatMap(period => period.topics.map(topic => topic.name)))]
  return [{name: '纳入展示的去重事件', style: 0, values: periods.map(period => period.displayed_count)},
    ...names.map((name, index) => ({name, style: index + 1, values: periods.map(period =>
      period.topics.find(topic => topic.name === name)?.count ?? (period.status === 'empty' ? 0 : null))}))]
})
async function load() {
  error.value = ''
  try { data.value = await api('/api/staff/campus-wall') }
  catch (failure) { error.value = (failure as Error).message }
}
onMounted(load)
</script>

<template>
  <section class="card campus-wall" aria-labelledby="campus-wall-title">
    <header class="campus-wall-heading">
      <h2 id="campus-wall-title">校园墙热点</h2>
      <a href="/staff/?view=campus-wall">查看校园议题观察 →</a>
    </header>
    <p v-if="error" role="alert">{{ error }} <button type="button" class="button secondary" @click="load">重试</button></p>
    <p v-else-if="!current" role="status">正在读取校园墙汇总…</p>
    <template v-else>
      <p role="status">{{ labels[current.status] }} · {{ current.start }} 至 {{ current.end }}</p>
      <p v-if="current.received_at">批次收到时间 {{ dateTime(current.received_at) }}</p>
      <p>来源 {{ data?.source }} · 每个议题至少 {{ data?.threshold }} 个去重事件才展示。</p>
      <ul v-if="current.topics.length"><li v-for="topic in current.topics" :key="topic.name">{{ topic.name }} · {{ topic.count }} 个事件</li></ul>
      <Trend v-if="trend.some(item => item.values.some(value => value !== null))" :labels="data?.periods.map(period => period.start.slice(5)) ?? []"
        :series="trend" hide-values />
      <details v-if="data"><summary>查看近四周的学院批次</summary><table>
        <caption>最近四周的批次和展示数量</caption>
        <thead><tr><th scope="col">统计窗口</th><th scope="col">批次情况</th><th scope="col">展示事件数</th></tr></thead>
        <tbody><tr v-for="period in data.periods" :key="period.start">
          <th scope="row">{{ period.start }} 至 {{ period.end }}</th>
          <td>{{ labels[period.status] }}</td><td>{{ period.displayed_count ?? '—' }}</td>
        </tr></tbody>
      </table></details>
    </template>
  </section>
</template>

<style scoped>
.campus-wall { margin-top: 16px; padding: 16px; }
.campus-wall-heading { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: baseline; gap: 8px; }
.campus-wall table { width: 100%; margin-top: 8px; }
.campus-wall caption { text-align: left; }
.campus-wall th, .campus-wall td { text-align: left; padding: 6px; }
</style>
