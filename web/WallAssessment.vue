<script setup lang="ts">
import { computed } from 'vue'
import AnswerText from './AnswerText.vue'
import { assessmentSections } from './wallAssessment'

const props = defineProps<{ text: string }>()
const sections = computed(() => assessmentSections(props.text))
</script>

<template>
  <div class="assessment">
    <div v-for="(section, index) in sections" :key="index" class="assessment-part"
      :class="{ verify: section.title === '待核实事项：', advice: section.title === '工作建议：' }">
      <h3 v-if="section.title">{{ section.title }}</h3>
      <AnswerText v-if="section.lead" class="lead" :text="section.lead" />
      <ul v-if="section.lines.length > 1 || (section.lead && section.lines.length)">
        <li v-for="(line, n) in section.lines" :key="n"><AnswerText :text="line" /></li>
      </ul>
      <AnswerText v-else-if="section.lines.length" :text="section.lines[0]" />
    </div>
  </div>
</template>

<style scoped>
.assessment { margin: .85rem 0; overflow-wrap: anywhere; }
.assessment-part + .assessment-part { margin-top: .85rem; }
.assessment-part { --section-color: #23588a; }
.assessment-part h3 { margin: 0 0 .28rem; font-size: .87rem; font-weight: 680; color: var(--section-color); }
.assessment-part.verify { --section-color: #855513; }
.assessment-part.advice { --section-color: #156450; border-top: 1px solid #c7dce0; padding-top: .7rem; }
.lead { font-weight: 630; }
.assessment ul { margin: 0; padding-inline-start: 1.1rem; list-style: disc; }
.assessment li::marker { color: var(--section-color); font-size: .8em; }
.assessment li + li, .lead + ul { margin-top: .48rem; }
</style>
