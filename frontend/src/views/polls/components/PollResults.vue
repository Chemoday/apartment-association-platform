<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useSessionStore } from '@/stores/session.js'
import { asApiErrorLike } from '@/api/client.js'
import type {
  PollResults as PollResultsData,
  PollStatus,
  PollView,
  QuestionView,
} from '@/api/schema.js'
import { getPollResults } from '@/api/endpoints/governance.js'
import { formatPollValue } from '@/utils/pollValidation.js'
import BaseSkeleton from '@/components/base/BaseSkeleton.vue'
import ErrorCard from '@/components/domain/ErrorCard.vue'

interface PollTranslationMaps {
  questionTextById: Map<string, string>
  optionValueById: Map<string, string>
}

const props = withDefaults(
  defineProps<{
    pollId: string
    poll?: PollView | null
    translationMaps?: PollTranslationMaps | null
  }>(),
  {
    poll: null,
    translationMaps: null,
  },
)

const session = useSessionStore()

const results = ref<PollResultsData | null>(null)
const loading = ref(false)
const loadError = ref<unknown>(null)
const notFound = ref(false)
const unavailableStatus = ref<PollStatus | string | null>(null)

const myVotedOptionsByQuestion = computed(() => {
  const map = new Map<string, Set<string>>()
  for (const ballot of props.poll?.my_ballots || []) {
    for (const ans of ballot.answers || []) {
      if (!Array.isArray(ans.option_ids) || !ans.option_ids.length) continue
      let set = map.get(ans.question_id)
      if (!set) {
        set = new Set<string>()
        map.set(ans.question_id, set)
      }
      for (const optId of ans.option_ids) {
        set.add(optId)
      }
    }
  }
  return map
})

const participationPercent = computed(() => {
  const part = results.value?.participation
  if (!part || !part.electorate || part.electorate <= 0) return 0
  return Math.min(100, Math.round((part.answered * 100) / part.electorate))
})

const participationText = computed(() => {
  const part = results.value?.participation
  if (!part) return ''
  const unit = results.value?.unit || props.poll?.unit || 'APARTMENT'
  return unit === 'PERSON'
    ? session.t('polls.results.participationPeople', {
        answered: part.answered,
        electorate: part.electorate,
      })
    : session.t('polls.results.participationApartments', {
        answered: part.answered,
        electorate: part.electorate,
      })
})

const enrichedQuestions = computed(() => {
  if (!results.value) return []
  const pollQuestions = props.poll?.questions || []
  const byId = new Map(pollQuestions.map((q) => [q.id, q]))

  return (results.value.questions || []).map((qr, idx) => {
    const qMeta: Partial<QuestionView> = byId.get(qr.question_id) || pollQuestions[idx] || {}
    const valueType = qMeta.value_type || 'TEXT'
    const answerMode =
      qMeta.answer_mode || (Array.isArray(qr.options) ? 'SINGLE_CHOICE' : 'OWN_VALUE')
    const optionMap = new Map((qMeta.options || []).map((o) => [o.id, o]))
    const myVotedSet = myVotedOptionsByQuestion.value.get(qr.question_id)

    const maxOptCount = Array.isArray(qr.options)
      ? Math.max(0, ...qr.options.map((o) => o.count || 0))
      : 0

    const optionsWithLabels = Array.isArray(qr.options)
      ? qr.options.map((optRes, oIdx) => {
          const metaOpt = optionMap.get(optRes.option_id) || (qMeta.options || [])[oIdx]
          const rawVal = metaOpt?.value ?? ''
          const pct =
            qr.answered > 0 ? Math.round((optRes.count * 100) / qr.answered) : 0
          return {
            option_id: optRes.option_id,
            count: optRes.count,
            pct,
            barWidth: Math.min(100, pct),
            label: formatPollValue(rawVal, valueType, session.lang) || rawVal,
            isLeading: maxOptCount > 0 && optRes.count === maxOptCount,
            isMyVote: Boolean(myVotedSet?.has(optRes.option_id)),
          }
        })
      : null

    const datesWithLabels = Array.isArray(qr.dates)
      ? qr.dates.map((d) => {
          const pct = qr.answered > 0 ? Math.round((d.count * 100) / qr.answered) : 0
          return {
            value: d.value,
            label: formatPollValue(d.value, 'DATE', session.lang),
            count: d.count,
            pct,
            barWidth: Math.min(100, pct),
          }
        })
      : null

    return {
      question_id: qr.question_id,
      index: idx + 1,
      text: qMeta.text || qMeta.prompt || '',
      answer_mode: answerMode,
      value_type: valueType,
      answered: qr.answered,
      options: optionsWithLabels,
      number: qr.number || null,
      dates: datesWithLabels,
      texts: Array.isArray(qr.texts) ? qr.texts : null,
    }
  })
})

let fetchResultsSeq = 0
let resultsController: AbortController | null = null
let isUnmounted = false

function abortResultsRequest() {
  if (resultsController) {
    try {
      resultsController.abort()
    } catch {
      /* ignore */
    }
    resultsController = null
  }
}

async function fetchResults() {
  if (!props.pollId || isUnmounted) return
  const seq = ++fetchResultsSeq
  abortResultsRequest()
  const ctrl = new AbortController()
  resultsController = ctrl

  loading.value = true
  loadError.value = null
  notFound.value = false
  unavailableStatus.value = null

  try {
    const data = await getPollResults(props.pollId, { signal: ctrl.signal })
    if (isUnmounted || seq !== fetchResultsSeq) return
    results.value = data
  } catch (err) {
    if (isUnmounted || seq !== fetchResultsSeq) return
    const apiErr = asApiErrorLike(err)
    if (apiErr.name === 'AbortError' || apiErr.errorCode === 'REQUEST_ABORTED') return
    const code = apiErr.errorCode || apiErr.payload?.error_code
    if (apiErr.status === 404 || code === 'POLL_NOT_FOUND') {
      notFound.value = true
      results.value = null
    } else if (apiErr.status === 409 || code === 'RESULTS_NOT_AVAILABLE') {
      const payloadStatus =
        typeof apiErr.payload?.status === 'string' ? apiErr.payload.status : null
      unavailableStatus.value = payloadStatus || props.poll?.status || 'OPEN'
      results.value = null
    } else {
      loadError.value = err
    }
  } finally {
    if (seq === fetchResultsSeq) {
      loading.value = false
      if (resultsController === ctrl) resultsController = null
    }
  }
}

defineExpose({
  refresh: fetchResults,
})

watch(
  () => [
    props.pollId,
    props.poll?.status,
    props.poll?.closes_at,
    props.poll?.my_ballots?.length,
    (props.poll?.my_ballots || []).map((b) => b.updated_at).join(','),
    session.actingUserId,
  ],
  () => {
    fetchResults()
  },
)

onMounted(() => {
  fetchResults()
})

onBeforeUnmount(() => {
  isUnmounted = true
  fetchResultsSeq += 1
  abortResultsRequest()
})
</script>

<template>
  <section
    data-testid="poll-results-section"
    class="space-y-5"
  >
    <!-- 404 Not Found -->
    <div
      v-if="notFound"
      data-testid="poll-results-not-found"
      class="rounded-[var(--radius-card)] border border-outline-variant/45 bg-surface-container-lowest p-8 text-center shadow-card"
    >
      <span class="material-symbols-outlined text-3xl text-on-surface-variant">block</span>
      <h2 class="mt-2 font-headline-md text-base font-semibold text-on-surface">
        {{ session.t('polls.notFoundTitle') }}
      </h2>
      <p class="mt-1 text-sm text-on-surface-variant">
        {{ session.t('polls.notFoundBody') }}
      </p>
    </div>

    <!-- 409 RESULTS_NOT_AVAILABLE -->
    <div
      v-else-if="unavailableStatus"
      data-testid="poll-results-unavailable"
      class="rounded-[var(--radius-card)] border border-[var(--color-warning-border)] bg-[var(--color-warning-container)] p-5 text-sm text-[var(--color-on-warning-container)]"
    >
      <div class="flex items-start gap-3">
        <span class="material-symbols-outlined text-[22px] text-[var(--color-warning)] shrink-0">
          hourglass_top
        </span>
        <div>
          <h2 class="font-semibold">
            {{
              unavailableStatus === 'OPEN'
                ? session.t('polls.results.availableAfterClose')
                : session.t('polls.results.notAvailable')
            }}
          </h2>
        </div>
      </div>
    </div>

    <!-- Error Card -->
    <ErrorCard
      v-else-if="loadError"
      :error="loadError"
      @retry="fetchResults"
    />

    <!-- Loading -->
    <div
      v-else-if="loading && !results"
      class="rounded-[var(--radius-card)] border border-outline-variant/45 bg-surface-container-lowest p-6 shadow-card"
    >
      <BaseSkeleton :lines="3" />
    </div>

    <!-- Results Content -->
    <template v-else-if="results">
      <!-- Board Live Results Banner (when status === 'OPEN') -->
      <div
        v-if="results.status === 'OPEN'"
        data-testid="poll-results-live-banner"
        class="flex items-start gap-3 rounded-[var(--radius-card)] border border-primary/30 bg-primary-fixed/40 px-4 py-3.5 text-sm text-on-surface"
      >
        <span class="material-symbols-outlined text-[20px] text-primary shrink-0">
          insights
        </span>
        <div>
          <p class="font-semibold">
            {{ session.t('polls.results.liveBadge') }}
          </p>
          <p class="mt-0.5 text-xs text-on-surface-variant">
            {{ session.t('polls.results.liveNotice') }}
          </p>
        </div>
      </div>

      <!-- Participation Card -->
      <div
        data-testid="poll-results-participation"
        class="rounded-[var(--radius-card)] border border-outline-variant/45 bg-surface-container-lowest p-5 shadow-card"
      >
        <div class="flex flex-wrap items-baseline justify-between gap-2">
          <div>
            <p class="text-xs font-semibold uppercase tracking-wider text-on-surface-variant">
              {{ session.t('polls.results.participationHeading') }}
            </p>
            <p class="mt-1 text-base font-bold text-on-surface">
              {{ participationText }}
            </p>
          </div>
          <span class="font-mono text-sm font-semibold text-primary">
            {{ participationPercent }}%
          </span>
        </div>

        <div
          role="progressbar"
          :aria-valuenow="participationPercent"
          aria-valuemin="0"
          aria-valuemax="100"
          :aria-label="session.t('polls.results.participationHeading')"
          class="mt-3 h-2.5 w-full overflow-hidden rounded-full bg-surface-container-high"
        >
          <div
            class="h-full rounded-full bg-primary transition-all duration-300"
            :style="{ width: `${participationPercent}%` }"
          />
        </div>
      </div>

      <!-- Per-Question Results -->
      <div class="space-y-4">
        <div
          v-for="q in enrichedQuestions"
          :key="q.question_id"
          :data-testid="`poll-result-question-${q.question_id}`"
          class="rounded-[var(--radius-card)] border border-outline-variant/45 bg-surface-container-lowest p-5 shadow-card"
        >
          <div class="flex flex-wrap items-start justify-between gap-2 border-b border-outline-variant/35 pb-3">
            <h3 class="text-sm font-semibold text-on-surface">
              {{ q.index }}. {{ props.translationMaps?.questionTextById?.get(q.question_id) ?? q.text }}
            </h3>
            <span class="rounded-[var(--radius-control)] bg-surface-container-low px-2.5 py-0.5 font-mono text-xs font-medium text-on-surface-variant">
              {{ session.t('polls.results.questionAnsweredCount', { count: q.answered }) }}
            </span>
          </div>

          <!-- 1. Choice Questions (SINGLE_CHOICE / MULTIPLE_CHOICE) -->
          <div v-if="q.options" class="mt-4 space-y-3">
            <div
              v-for="opt in q.options"
              :key="opt.option_id"
              :data-testid="`poll-result-option-${opt.option_id}`"
              class="space-y-1.5 rounded-[var(--radius-control)] p-2 -mx-2 transition-colors"
              :class="opt.isMyVote ? 'bg-primary-fixed/30' : ''"
            >
              <div class="flex flex-wrap items-baseline justify-between gap-2 text-sm">
                <div class="flex flex-wrap items-center gap-2 min-w-0">
                  <span class="font-medium text-on-surface">
                    {{ props.translationMaps?.optionValueById?.get(opt.option_id) ?? opt.label }}
                  </span>
                  <span
                    v-if="opt.isMyVote"
                    :data-testid="`poll-result-my-vote-${opt.option_id}`"
                    class="inline-flex items-center gap-1 rounded-md bg-primary-fixed px-2 py-0.5 text-[10px] font-bold text-on-primary-fixed"
                  >
                    {{ session.t('polls.results.yourVoteBadge') }}
                  </span>
                </div>
                <span class="shrink-0 font-mono text-xs font-semibold text-on-surface-variant">
                  {{ opt.count }} ({{ opt.pct }}%)
                </span>
              </div>
              <div
                role="progressbar"
                :aria-valuenow="opt.pct"
                aria-valuemin="0"
                aria-valuemax="100"
                class="h-2 w-full overflow-hidden rounded-full bg-surface-container-high"
              >
                <div
                  class="h-full rounded-full transition-all duration-300"
                  :class="opt.isLeading ? 'bg-primary' : 'bg-primary/50'"
                  :style="{ width: `${opt.barWidth}%` }"
                />
              </div>
            </div>
          </div>

          <!-- 2. OWN_VALUE NUMBER -->
          <div
            v-else-if="q.answer_mode === 'OWN_VALUE' && q.value_type === 'NUMBER'"
            class="mt-4"
          >
            <dl
              v-if="q.number"
              data-testid="poll-result-number-stats"
              class="grid grid-cols-1 gap-3 sm:grid-cols-3"
            >
              <div class="rounded-[var(--radius-control)] border border-outline-variant/40 bg-surface-container-low p-3.5">
                <dt class="text-xs font-medium text-on-surface-variant">
                  {{ session.t('polls.results.numberMin') }}
                </dt>
                <dd class="mt-1 font-mono text-base font-bold text-on-surface">
                  {{ formatPollValue(q.number.min, 'NUMBER', session.lang) }}
                </dd>
              </div>

              <div class="rounded-[var(--radius-control)] border border-outline-variant/40 bg-surface-container-low p-3.5">
                <dt class="text-xs font-medium text-on-surface-variant">
                  {{ session.t('polls.results.numberAverage') }}
                </dt>
                <dd class="mt-1 font-mono text-base font-bold text-primary">
                  {{ formatPollValue(q.number.average, 'NUMBER', session.lang) }}
                </dd>
              </div>

              <div class="rounded-[var(--radius-control)] border border-outline-variant/40 bg-surface-container-low p-3.5">
                <dt class="text-xs font-medium text-on-surface-variant">
                  {{ session.t('polls.results.numberMax') }}
                </dt>
                <dd class="mt-1 font-mono text-base font-bold text-on-surface">
                  {{ formatPollValue(q.number.max, 'NUMBER', session.lang) }}
                </dd>
              </div>
            </dl>

            <p v-else class="text-sm italic text-on-surface-variant">
              {{ session.t('polls.results.noAnswersYet') }}
            </p>
          </div>

          <!-- 3. OWN_VALUE DATE -->
          <div
            v-else-if="q.answer_mode === 'OWN_VALUE' && q.value_type === 'DATE'"
            class="mt-4"
          >
            <div
              v-if="q.dates && q.dates.length > 0"
              data-testid="poll-result-dates-list"
              class="space-y-3"
            >
              <div
                v-for="item in q.dates"
                :key="item.value"
                class="space-y-1.5"
              >
                <div class="flex items-baseline justify-between gap-3 text-sm">
                  <span class="font-mono font-medium text-on-surface">
                    {{ item.label }}
                  </span>
                  <span class="shrink-0 font-mono text-xs font-semibold text-on-surface-variant">
                    {{ item.count }} ({{ item.pct }}%)
                  </span>
                </div>
                <div
                  role="progressbar"
                  :aria-valuenow="item.pct"
                  aria-valuemin="0"
                  aria-valuemax="100"
                  class="h-2 w-full overflow-hidden rounded-full bg-surface-container-high"
                >
                  <div
                    class="h-full rounded-full bg-primary transition-all duration-300"
                    :style="{ width: `${item.barWidth}%` }"
                  />
                </div>
              </div>
            </div>

            <p v-else class="text-sm italic text-on-surface-variant">
              {{ session.t('polls.results.noAnswersYet') }}
            </p>
          </div>

          <!-- 4. OWN_VALUE TEXT -->
          <div
            v-else
            class="mt-4"
          >
            <template v-if="q.texts !== null">
              <ul
                v-if="q.texts.length > 0"
                data-testid="poll-result-texts-list"
                class="space-y-2"
              >
                <li
                  v-for="(item, tIdx) in q.texts"
                  :key="tIdx"
                  class="flex items-start justify-between gap-3 rounded-[var(--radius-control)] border border-outline-variant/40 bg-surface-container-low/70 px-3.5 py-2.5 text-sm"
                >
                  <span class="whitespace-pre-line text-on-surface">
                    {{ item.value }}
                  </span>
                  <span class="shrink-0 rounded-md bg-surface-container-high px-2 py-0.5 font-mono text-xs font-semibold text-on-surface-variant">
                    ×{{ item.count }}
                  </span>
                </li>
              </ul>
              <p v-else class="text-sm italic text-on-surface-variant">
                {{ session.t('polls.results.noAnswersYet') }}
              </p>
            </template>

            <div
              v-else
              data-testid="poll-result-texts-hidden-note"
              class="flex items-center gap-2 rounded-[var(--radius-control)] border border-outline-variant/40 bg-surface-container-low/60 px-3.5 py-2.5 text-xs text-on-surface-variant"
            >
              <span class="material-symbols-outlined text-[16px] shrink-0">lock</span>
              <span>{{ session.t('polls.results.textBoardOnlyNote') }}</span>
            </div>
          </div>
        </div>
      </div>
    </template>
  </section>
</template>
