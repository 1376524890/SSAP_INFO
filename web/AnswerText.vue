<script setup lang="ts">
import { computed } from 'vue'
import { renderAnswer } from './answerMarkdown'

const props = defineProps<{ text: string }>()
const html = computed(() => renderAnswer(props.text).trim())
</script>

<template>
  <div class="rich-answer" v-html="html"></div>
</template>

<style>
.rich-answer {
  color: #253c54;
  line-height: 1.75;
  overflow-wrap: anywhere;
  min-width: 0;
  max-width: 100%;
  font-variant-numeric: tabular-nums;
}
.rich-answer :is(p, ul, ol, pre, blockquote, h3, h4, h5, h6) { margin: 0; }
.rich-answer > * + *, .rich-answer blockquote > * + * { margin-top: .8em; }
.rich-answer .answer-break { display: block; height: .8em; }
.rich-answer :is(h3, h4, h5, h6) { color: #153e66; font-size: 1em; line-height: 1.5; text-wrap: balance; }
.rich-answer h3 { font-size: 1.08em; padding-left: .6em; border-left: 3px solid #4684bf; }
.rich-answer > * + :is(h3, h4) { margin-top: 1.25em; }
.rich-answer :is(h3, h4, h5, h6) + * { margin-top: .38em; }
.rich-answer strong { color: #164e80; font-weight: 680; }
.rich-answer a { color: #125ca0; text-decoration: underline; text-underline-offset: .2em; }
.rich-answer :is(ol, ul) { padding-inline-start: 1.65em; }
.rich-answer li::marker { color: #256397; font-weight: 650; }
.rich-answer li + li, .rich-answer li > :is(ul, ol), .rich-answer li > p + p { margin-top: .4em; }
.rich-answer blockquote { border-left: 3px solid #d7a44a; background: #fff8e9; color: #68491c; padding: .6em .9em; border-radius: 0 8px 8px 0; }
.rich-answer hr { border: none; border-top: 1px solid #dce6ef; }
.rich-answer code { background: #eef4fa; border-radius: 4px; padding: .1em .28em; }
.rich-answer pre { background: #eef4fa; border-radius: 8px; padding: .8em; white-space: pre-wrap; }
.rich-answer pre code { padding: 0; }
.rich-answer .answer-table { overflow-x: auto; border: 1px solid #d7e4f0; border-radius: 9px; }
.rich-answer table { width: 100%; border-spacing: 0; font-size: .94em; }
.rich-answer :is(th, td) { min-width: 6em; padding: .55em .8em; vertical-align: top; white-space: normal; }
.rich-answer th { color: #204e79; background: #eaf3fc; }
.rich-answer td { border-top: 1px solid #dfebf4; background: white; }
.rich-answer tr:nth-child(even) td { background: #f7fafd; }
</style>
