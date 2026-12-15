<script setup lang="ts">
defineProps<{ name: string }>()
const paths: Record<string, string> = {
  collapse: 'M3 4h18v16H3z M8 4v16m8-12-4 4 4 4',
  upload: 'M4 15v5h16v-5M12 16V4m-5 5 5-5 5 5',
  people: 'M16 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2m10-12a4 4 0 1 1-8 0 4 4 0 0 1 8 0m6 12v-2a4 4 0 0 0-3-4m0-10a4 4 0 0 1 0 8',
  tasks: 'M3 6l1.5 1.5L7 4m3 2h11M3 12l1.5 1.5L7 10m3 2h11M3 18l1.5 1.5L7 16m3 2h11',
  home: 'M3 10.5 12 3l9 7.5V21H3z M9 21v-7h6v7',
  ask: 'M4 5h16v12H9l-5 4z M8 9h8m-8 4h5',
  calendar: 'M4 6h16v15H4z M8 3v6m8-6v6M4 11h16',
  guide: 'M6 3h12v18H6z M9 8h6m-6 4h6m-6 4h4',
  career: 'M3 8h18v12H3z M8 8V5h8v3 M3 13h18m-10 0v2h2v-2',
  arrow: 'm9 6 6 6-6 6',
  trend: 'M3 4v16h18 M6 15l5-5 4 2 6-7',
  topics: 'M4 4h6v6H4z M14 4h6v6h-6z M4 14h6v6H4z M14 14h6v6h-6z',
  info: 'M12 3a9 9 0 1 0 0 18 9 9 0 1 0 0-18 M12 11v6m0-10v.1',
}
</script>
<template>
  <svg class="ui-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.65"
    stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
    <path :d="paths[name] || paths.guide" />
  </svg>
</template>
