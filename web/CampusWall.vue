<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { api } from './api'

type Period = {
  start: string
  end: string
  status: 'complete' | 'empty' | 'below_threshold' | 'missing' | 'partial' | 'failed'
  displayed_count: number | null
  topics: {name: string; count: number}[]
}
const labels: Record<Period['status'], string> = {
  complete: '已收到完整批次',
  empty: '本期无热点',
  below_threshold: '暂无达到展示门槛的议题',
  missing: '未收到学院批次',
  partial: '本期仅收到部分数据',
  failed: '本期数据交付失败',
}
const periods = ref<Period[]>([])
const archiveError = ref(false)
async function loadArchive() {
  archiveError.value = false
  try {
    const data = await api<{periods: Period[]}>('/api/staff/campus-wall')
    periods.value = data.periods.filter(period => period.status !== 'missing').reverse()
  } catch {
    archiveError.value = true
  }
}
onMounted(loadArchive)
</script>

<template>
  <section class="campus-wall" aria-labelledby="campus-wall-title">
    <div class="campus-wall-heading">
      <h2 id="campus-wall-title">校园墙热点</h2>
      <a href="/staff/?view=campus-wall">查看今日与本周榜单 →</a>
    </div>
    <p v-if="archiveError" role="status" class="campus-wall-archive">
      学院批次暂未加载。 <button type="button" class="link-button" @click="loadArchive">重试</button>
    </p>
    <details v-else-if="periods.length" class="campus-wall-archive">
      <summary>查看已收到的学院批次</summary>
      <ul>
        <li v-for="period in periods" :key="period.start">
          <strong>{{ period.start }} 至 {{ period.end }}</strong>
          <span>{{ labels[period.status] }}<template v-if="period.displayed_count !== null"> · {{ period.displayed_count }} 个事件</template></span>
          <ul v-if="period.topics.length">
            <li v-for="topic in period.topics" :key="topic.name">{{ topic.name }} · {{ topic.count }} 个事件</li>
          </ul>
        </li>
      </ul>
    </details>
  </section>
</template>

<style scoped>
.campus-wall { padding: 13px 0; border-top: 1px solid var(--border); }
.campus-wall-heading { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: baseline; gap: 6px 14px; }
.campus-wall-heading h2 { font-size: .94rem; }
.campus-wall-heading a { font-size: .82rem; font-weight: 650; }
.campus-wall-archive { margin-top: 9px; color: var(--muted); font-size: .82rem; }
.campus-wall-archive summary { width: fit-content; cursor: pointer; }
.campus-wall-archive ul { list-style: none; padding: 0; margin-block: 6px 0; }
.campus-wall-archive > ul > li { display: flex; flex-wrap: wrap; gap: 4px 14px; align-items: baseline; padding-block: 8px; }
.campus-wall-archive ul ul { width: 100%; margin: 0; }
</style>
