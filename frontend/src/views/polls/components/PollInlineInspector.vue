<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { useSessionStore } from '@/stores/session.js'
import { asApiErrorLike } from '@/api/client.js'
import type {
  AnswerInput,
  AnswerView,
  BallotRequest,
  BallotView,
  OptionView,
  PollStatus,
  PollView,
  QuestionView,
} from '@/api/schema.js'
import { getPoll, submitBallot } from '@/api/endpoints/governance.js'
import {
  formatPollDateTime,
  formatPollValue,
  normalizeCanonicalNumber,
  validateBallotDraft,
} from '@/utils/pollValidation.js'
import { localizeError } from '@/locales/index.js'
import { formatTargetScopeLabel, objectName, resolveAutoPickedObjectId } from '@/utils/objectName.js'
import { buildPollContentRevision, indexPollQuestionTranslations } from '@/utils/translations.js'
import { useEntityTranslation } from '@/composables/useTranslation.js'
import BaseSkeleton from '@/components/base/BaseSkeleton.vue'
import ErrorCard from '@/components/domain/ErrorCard.vue'
import TranslateButton from '@/components/domain/TranslateButton.vue'
import PollResults from './PollResults.vue'

interface QuestionDraftAnswer {
  option_ids: string[]
  value: string
}

const props = defineProps<{
  pollId: string
}>()

const emit = defineEmits<{
  (e: 'ballot-saved', poll: PollView): void
  (e: 'poll-reloaded', poll: PollView): void
}>()

const session = useSessionStore()

const poll = ref<PollView | null>(null)
const loading = ref(false)
const loadError = ref<unknown>(null)
const notFound = ref(false)

const activeTab = ref<'questions' | 'results'>('questions')
const selectedApartmentId = ref('')
const pendingSwitchAptId = ref('')
const showFullReceipt = ref(false)
const draftByQuestion = reactive<Record<string, QuestionDraftAnswer>>({})
const baselineSnapshot = ref<Record<string, QuestionDraftAnswer>>({})
const questionErrors = reactive<Record<string, string>>({})
const submitting = ref(false)
const submitError = ref('')
const savedBanner = ref(false)
const closedNoticeBanner = ref('')

const pollTranslation = useEntityTranslation({
  entityType: 'POLL',
  entityId: () => poll.value?.id,
  editedAt: () => buildPollContentRevision(poll.value),
})

const displayPollTitle = computed(
  () => pollTranslation.translatedFields.value?.title ?? poll.value?.title ?? '',
)
const displayPollDescription = computed(() => {
  const translated = pollTranslation.translatedFields.value?.description
  if (typeof translated === 'string') return translated
  return poll.value?.description ?? ''
})
const pollQuestionTranslationMaps = computed(() =>
  indexPollQuestionTranslations(pollTranslation.translatedFields.value?.questions),
)

const userMemberships = computed(() => session.memberships || [])

const answeredApartmentIdsSet = computed(() => {
  const set = new Set<string>()
  for (const b of poll.value?.my_ballots || []) {
    if (b.apartment_id) set.add(b.apartment_id)
  }
  return set
})

const answerableApartmentOptions = computed(() => {
  const ids = poll.value?.answerable_apartment_ids || []
  return ids.map((aptId) => {
    const found = userMemberships.value.find((m) => m.apartment_id === aptId)
    return {
      apartment_id: aptId,
      label: found?.apartment_number
        ? objectName(found.apartment_kind, found.apartment_number, session.t)
        : aptId,
      answered: answeredApartmentIdsSet.value.has(aptId),
    }
  })
})

const needsApartmentSelector = computed(
  () =>
    poll.value?.unit === 'APARTMENT' &&
    Array.isArray(poll.value?.answerable_apartment_ids) &&
    poll.value.answerable_apartment_ids.length > 1,
)

const answeredObjectCount = computed(() => {
  const ids = poll.value?.answerable_apartment_ids || []
  return ids.filter((id) => answeredApartmentIdsSet.value.has(id)).length
})

const hasRemainingUnanswered = computed(() => {
  if (!poll.value?.can_answer) return false
  if (poll.value.unit === 'APARTMENT' && (poll.value.answerable_apartment_ids?.length || 0) > 0) {
    return answeredObjectCount.value < (poll.value.answerable_apartment_ids?.length || 0)
  }
  return !poll.value.my_ballots || poll.value.my_ballots.length === 0
})

const activeBallotForSelection = computed(() => {
  if (!poll.value || poll.value.status === 'CANCELLED') return null
  const ballots = poll.value.my_ballots || []
  if (poll.value.unit === 'PERSON') return ballots[0] || null
  const targetAptId =
    selectedApartmentId.value ||
    poll.value.answerable_apartment_ids?.[0] ||
    ballots[0]?.apartment_id ||
    null
  if (!targetAptId) return ballots[0] || null
  return ballots.find((b) => b.apartment_id === targetAptId) || null
})

const whyCannotAnswerText = computed(() => {
  if (!poll.value || poll.value.status !== 'OPEN' || poll.value.can_answer) return ''
  if (poll.value.eligibility === 'OWNERS') {
    const hasOwnerMembership = userMemberships.value.some((m) => m.relation_type === 'OWNER')
    if (!hasOwnerMembership) {
      return session.t('polls.onlyOwnersCanAnswer')
    }
  }
  return session.t('polls.notTargetedCanNotAnswer')
})

const isDirty = computed(() => {
  if (!poll.value?.can_answer) return false
  for (const q of poll.value.questions || []) {
    const cur = draftByQuestion[q.id] || { option_ids: [], value: '' }
    const base = baselineSnapshot.value[q.id] || { option_ids: [], value: '' }
    if (String(cur.value || '') !== String(base.value || '')) return true
    const a = [...(cur.option_ids || [])].sort().join(',')
    const b = [...(base.option_ids || [])].sort().join(',')
    if (a !== b) return true
  }
  return false
})

const answeredQuestionCount = computed(() => {
  if (!poll.value?.questions?.length) return 0
  return poll.value.questions.filter((q) => {
    const d = draftByQuestion[q.id]
    if (!d) return false
    if (q.answer_mode === 'OWN_VALUE') return Boolean(d.value && d.value.trim() !== '')
    return Array.isArray(d.option_ids) && d.option_ids.length > 0
  }).length
})

function statusBadgeClass(status: PollStatus) {
  if (status === 'OPEN') {
    return 'bg-[var(--color-success-container)] text-[var(--color-on-success-container)] border-[var(--color-success-border)]'
  }
  if (status === 'CLOSED') {
    return 'bg-surface-container-high text-on-surface-variant border-outline-variant/60'
  }
  if (status === 'CANCELLED') {
    return 'bg-error-container text-on-error-container border-error/30'
  }
  return 'bg-[var(--color-warning-container)] text-[var(--color-on-warning-container)] border-[var(--color-warning-border)]'
}

function questionPromptText(q: QuestionView | null | undefined) {
  if (q?.id) {
    const translated = pollQuestionTranslationMaps.value.questionTextById.get(q.id)
    if (translated !== undefined) return translated
  }
  return q?.text || q?.prompt || ''
}

function optionDisplayValue(opt: OptionView | null | undefined, question: QuestionView | null | undefined) {
  if (opt?.id) {
    const translated = pollQuestionTranslationMaps.value.optionValueById.get(opt.id)
    if (translated !== undefined) return translated
  }
  return formatPollValue(opt?.value ?? '', question?.value_type ?? 'TEXT', session.lang)
}

function formatApartmentLabel(apartmentId: string | null | undefined) {
  if (!apartmentId) return ''
  const mem = userMemberships.value.find((m) => m.apartment_id === apartmentId)
  if (mem?.apartment_number) {
    return objectName(mem.apartment_kind, mem.apartment_number, session.t)
  }
  return ''
}

function resolveSavedAnswerDisplay(question: QuestionView, ballot: BallotView | null | undefined) {
  if (!ballot || !Array.isArray(ballot.answers)) return []
  const ans = ballot.answers.find((a) => a.question_id === question.id)
  if (!ans) return []
  if (question.answer_mode === 'SINGLE_CHOICE' || question.answer_mode === 'MULTIPLE_CHOICE') {
    return (ans.option_ids || [])
      .map((optId) => {
        const opt = (question.options || []).find((o) => o.id === optId)
        return opt ? optionDisplayValue(opt, question) : null
      })
      .filter((v): v is string => Boolean(v))
  }
  if (ans.value != null && String(ans.value).trim() !== '') {
    return [formatPollValue(ans.value, question.value_type, session.lang)]
  }
  return []
}

function formatQuestionConstraintHint(q: QuestionView) {
  const parts: string[] = []
  if (q.answer_mode === 'MULTIPLE_CHOICE') {
    const min = q.min_choices ?? 1
    const max = q.max_choices ?? (q.options ? q.options.length : 1)
    parts.push(
      min === max
        ? session.t('polls.constraints.exactChoices', { count: min })
        : session.t('polls.constraints.minMaxChoices', { min, max }),
    )
  }
  if (q.answer_mode === 'OWN_VALUE' && (q.value_type === 'NUMBER' || q.value_type === 'DATE')) {
    if (q.min_value != null && q.max_value != null) {
      parts.push(
        session.t('polls.constraints.rangeBetween', {
          min: formatPollValue(q.min_value, q.value_type, session.lang),
          max: formatPollValue(q.max_value, q.value_type, session.lang),
        }),
      )
    } else if (q.min_value != null) {
      parts.push(
        session.t('polls.constraints.minOnly', {
          min: formatPollValue(q.min_value, q.value_type, session.lang),
        }),
      )
    } else if (q.max_value != null) {
      parts.push(
        session.t('polls.constraints.maxOnly', {
          max: formatPollValue(q.max_value, q.value_type, session.lang),
        }),
      )
    }
  }
  return parts.join(' · ')
}

function formatValidationReason(reason: string, question: QuestionView | null | undefined) {
  const minChoices = question?.min_choices ?? 1
  const maxChoices = question?.max_choices ?? (question?.options?.length || 1)
  return session.t(`polls.validation.${reason}`, {
    min:
      question?.min_value != null
        ? formatPollValue(question.min_value, question.value_type, session.lang)
        : minChoices,
    max:
      question?.max_value != null
        ? formatPollValue(question.max_value, question.value_type, session.lang)
        : maxChoices,
  })
}

function clearQuestionErrors() {
  for (const key of Object.keys(questionErrors)) {
    delete questionErrors[key]
  }
}

function syncDraftFromBallot() {
  if (!poll.value) return
  clearQuestionErrors()
  const ballot = activeBallotForSelection.value
  const answersByQuestion: Record<string, AnswerView> = {}
  if (ballot && Array.isArray(ballot.answers)) {
    for (const ans of ballot.answers) {
      answersByQuestion[ans.question_id] = ans
    }
  }

  const nextBaseline: Record<string, QuestionDraftAnswer> = {}
  for (const q of poll.value.questions || []) {
    const existing = answersByQuestion[q.id]
    const entry: QuestionDraftAnswer = {
      option_ids: existing && Array.isArray(existing.option_ids) ? [...existing.option_ids] : [],
      value: existing && existing.value != null ? String(existing.value) : '',
    }
    draftByQuestion[q.id] = { option_ids: [...entry.option_ids], value: entry.value }
    nextBaseline[q.id] = entry
  }
  baselineSnapshot.value = nextBaseline
}

function selectSingleChoice(questionId: string, optionId: string | null) {
  draftByQuestion[questionId] = { option_ids: optionId ? [optionId] : [], value: '' }
  delete questionErrors[questionId]
  savedBanner.value = false
}

function toggleMultipleChoice(questionId: string, optionId: string, checked: boolean) {
  const current = draftByQuestion[questionId]?.option_ids || []
  const next = checked
    ? Array.from(new Set([...current, optionId]))
    : current.filter((id) => id !== optionId)
  draftByQuestion[questionId] = { option_ids: next, value: '' }
  delete questionErrors[questionId]
  savedBanner.value = false
}

function updateOwnValue(questionId: string, val: string) {
  draftByQuestion[questionId] = { option_ids: [], value: val }
  delete questionErrors[questionId]
  savedBanner.value = false
}

function handleMultipleChoiceChange(questionId: string, optionId: string, event: Event) {
  const checked = Boolean((event.target as HTMLInputElement | null)?.checked)
  toggleMultipleChoice(questionId, optionId, checked)
}

function handleOwnValueInput(questionId: string, event: Event) {
  const val = (event.target as HTMLInputElement | HTMLTextAreaElement | null)?.value ?? ''
  updateOwnValue(questionId, val)
}

function requestApartmentSwitch(nextAptId: string) {
  if (nextAptId === selectedApartmentId.value) return
  if (isDirty.value) {
    pendingSwitchAptId.value = nextAptId
    return
  }
  selectedApartmentId.value = nextAptId
}

function confirmApartmentSwitch() {
  if (!pendingSwitchAptId.value) return
  const next = pendingSwitchAptId.value
  pendingSwitchAptId.value = ''
  selectedApartmentId.value = next
}

function focusBallotForm() {
  if (typeof document !== 'undefined') {
    const el = document.querySelector?.('[data-testid="poll-ballot-form"]') as HTMLElement | null
    el?.scrollIntoView?.({ behavior: 'smooth', block: 'start' })
  }
}

let fetchSeq = 0
let fetchCtrl: AbortController | null = null
let isUnmounted = false

function abortFetch() {
  if (fetchCtrl) {
    try {
      fetchCtrl.abort()
    } catch {
      /* ignore */
    }
    fetchCtrl = null
  }
}

async function fetchDetail(preserveBanner = false): Promise<boolean> {
  if (!props.pollId || isUnmounted) return false
  const seq = ++fetchSeq
  abortFetch()
  const ctrl = new AbortController()
  fetchCtrl = ctrl

  loading.value = true
  loadError.value = null
  notFound.value = false
  pendingSwitchAptId.value = ''
  if (!preserveBanner) {
    savedBanner.value = false
    closedNoticeBanner.value = ''
    showFullReceipt.value = false
  }

  try {
    const res = await getPoll(props.pollId, { signal: ctrl.signal })
    if (isUnmounted || seq !== fetchSeq) return false
    poll.value = res
    // Closed polls default to Results tab when results are available
    if (!preserveBanner) {
      activeTab.value = res.status === 'CLOSED' && res.results_available ? 'results' : 'questions'
    }
    const aptIds = res.answerable_apartment_ids || []
    if (
      aptIds.length > 0 &&
      (!selectedApartmentId.value || !aptIds.includes(selectedApartmentId.value))
    ) {
      const activeAptId = session.activeMembership?.apartment_id
      selectedApartmentId.value =
        (activeAptId && aptIds.includes(activeAptId) ? activeAptId : null) ||
        resolveAutoPickedObjectId(aptIds, userMemberships.value) ||
        aptIds[0]
    }
    syncDraftFromBallot()
    return true
  } catch (err) {
    if (isUnmounted || seq !== fetchSeq) return false
    const apiErr = asApiErrorLike(err)
    if (apiErr.name === 'AbortError' || apiErr.errorCode === 'REQUEST_ABORTED') return false
    if (apiErr.status === 404 || apiErr.errorCode === 'POLL_NOT_FOUND') {
      notFound.value = true
    } else {
      loadError.value = err
    }
    return false
  } finally {
    if (seq === fetchSeq) {
      loading.value = false
      if (fetchCtrl === ctrl) fetchCtrl = null
    }
  }
}

async function handleSaveBallot() {
  if (!poll.value || !poll.value.can_answer || submitting.value) return
  clearQuestionErrors()
  submitError.value = ''
  savedBanner.value = false
  closedNoticeBanner.value = ''

  const validation = validateBallotDraft(poll.value.questions || [], draftByQuestion)
  if (!validation.valid) {
    const allErrors = Object.entries(validation.errorsByQuestionId || {})
    if (allErrors.length > 0) {
      for (const [qId, reason] of allErrors) {
        const question = (poll.value.questions || []).find((q) => q.id === qId)
        questionErrors[qId] = formatValidationReason(reason || 'VALUE', question)
      }
      if (typeof document !== 'undefined') {
        const firstId = allErrors[0][0]
        const target = document.querySelector?.(
          `[data-testid="poll-question-${firstId}"]`,
        ) as HTMLElement | null
        target?.scrollIntoView?.({ behavior: 'smooth', block: 'center' })
      }
    } else if (validation.questionId) {
      const offendingQuestion = (poll.value.questions || []).find(
        (q) => q.id === validation.questionId,
      )
      questionErrors[validation.questionId] = formatValidationReason(
        validation.reason || 'VALUE',
        offendingQuestion,
      )
    }
    return
  }

  const answersPayload: AnswerInput[] = []
  for (const q of poll.value.questions || []) {
    const entry = draftByQuestion[q.id]
    if (!entry) continue
    if (q.answer_mode === 'SINGLE_CHOICE' || q.answer_mode === 'MULTIPLE_CHOICE') {
      if (Array.isArray(entry.option_ids) && entry.option_ids.length > 0) {
        answersPayload.push({
          question_id: q.id,
          option_ids: [...entry.option_ids],
        })
      }
    } else if (q.answer_mode === 'OWN_VALUE') {
      const rawVal = entry.value != null ? String(entry.value).trim() : ''
      if (rawVal !== '') {
        answersPayload.push({
          question_id: q.id,
          value: q.value_type === 'NUMBER' ? normalizeCanonicalNumber(rawVal) : rawVal,
        })
      }
    }
  }

  const payload: BallotRequest = { answers: answersPayload }
  if (needsApartmentSelector.value && selectedApartmentId.value) {
    payload.apartment_id = selectedApartmentId.value
  }

  const startPollId = poll.value.id
  const startSeq = fetchSeq
  const startUser = session.actingUserId

  submitting.value = true
  try {
    const updated = await submitBallot(startPollId, payload)
    if (
      isUnmounted ||
      startSeq !== fetchSeq ||
      props.pollId !== startPollId ||
      session.actingUserId !== startUser
    ) {
      return
    }
    poll.value = updated
    pendingSwitchAptId.value = ''
    syncDraftFromBallot()
    savedBanner.value = true
    emit('ballot-saved', updated)
  } catch (err) {
    if (
      isUnmounted ||
      startSeq !== fetchSeq ||
      props.pollId !== startPollId ||
      session.actingUserId !== startUser
    ) {
      return
    }
    const apiErr = asApiErrorLike(err)
    const errorCode = apiErr.errorCode || apiErr.payload?.error_code
    if (apiErr.status === 422 && errorCode === 'INVALID_ANSWER') {
      const qId =
        typeof apiErr.payload?.question_id === 'string' ? apiErr.payload.question_id : ''
      const reason =
        typeof apiErr.payload?.reason === 'string' ? apiErr.payload.reason : 'VALUE'
      const offendingQuestion = (poll.value.questions || []).find((q) => q.id === qId)
      if (qId) {
        questionErrors[qId] = formatValidationReason(reason, offendingQuestion)
      } else {
        submitError.value = formatValidationReason(reason, null)
      }
    } else if (apiErr.status === 409 && errorCode === 'POLL_NOT_OPEN') {
      closedNoticeBanner.value = session.t('errors.POLL_NOT_OPEN')
      const reloaded = await fetchDetail(true)
      if (
        reloaded &&
        !isUnmounted &&
        props.pollId === startPollId &&
        session.actingUserId === startUser &&
        poll.value?.id === startPollId
      ) {
        emit('poll-reloaded', poll.value)
      }
    } else {
      submitError.value = localizeError(apiErr, {}, session.lang)
    }
  } finally {
    if (!isUnmounted) submitting.value = false
  }
}

defineExpose({
  hasUnsavedChanges: () => isDirty.value,
})

watch(selectedApartmentId, () => {
  syncDraftFromBallot()
})

watch(
  () => [props.pollId, session.actingUserId],
  () => {
    fetchDetail()
  },
)

onMounted(() => {
  fetchDetail()
})

onBeforeUnmount(() => {
  isUnmounted = true
  fetchSeq += 1
  abortFetch()
})
</script>

<template>
  <div
    data-testid="poll-inline-inspector"
    class="space-y-4"
  >
    <div
      v-if="!pollId"
      class="rounded-[var(--radius-card)] border border-dashed border-outline-variant/60 bg-surface-container-lowest p-10 text-center text-sm text-on-surface-variant"
    >
      {{ session.t('polls.inspectorSelectPrompt') }}
    </div>

    <div
      v-else-if="loading && !poll"
      class="rounded-[var(--radius-card)] border border-outline-variant/45 bg-surface-container-lowest p-6 shadow-card"
    >
      <BaseSkeleton :lines="4" />
    </div>

    <div
      v-else-if="notFound"
      data-testid="poll-not-found"
      class="rounded-[var(--radius-card)] border border-outline-variant/45 bg-surface-container-lowest p-8 text-center shadow-card"
    >
      <span class="material-symbols-outlined text-3xl text-on-surface-variant">block</span>
      <h2 class="mt-2 font-headline-md text-lg font-semibold text-on-surface">
        {{ session.t('polls.notFoundTitle') }}
      </h2>
      <p class="mt-1 text-sm text-on-surface-variant">
        {{ session.t('polls.notFoundBody') }}
      </p>
    </div>

    <ErrorCard
      v-else-if="loadError"
      :error="loadError"
      @retry="fetchDetail"
    />

    <template v-else-if="poll">
      <!-- Header Card -->
      <section class="rounded-[var(--radius-card)] border border-outline-variant/45 bg-surface-container-lowest p-4 sm:p-5 shadow-card space-y-4">
        <div class="flex flex-wrap items-start justify-between gap-2.5">
          <div class="flex flex-wrap items-center gap-2">
            <span
              class="inline-flex items-center rounded-md border px-2.5 py-0.5 text-xs font-semibold"
              :class="statusBadgeClass(poll.status)"
            >
              {{ session.t(`polls.status.${poll.status}`) }}
            </span>

            <span
              v-if="hasRemainingUnanswered"
              data-testid="detail-please-answer-badge"
              class="inline-flex items-center gap-1 rounded-md border border-[var(--color-warning-border)] bg-[var(--color-warning-container)] px-2.5 py-0.5 text-xs font-semibold text-[var(--color-on-warning-container)]"
            >
              <span class="material-symbols-outlined text-[14px]">schedule</span>
              {{ session.t('polls.pleaseAnswerBadge') }}
            </span>
          </div>

          <RouterLink
            :to="{ name: 'poll-detail', params: { pollId: poll.id } }"
            class="inline-flex items-center gap-1 rounded-[var(--radius-control)] border border-outline-variant/60 bg-surface-container-low px-2.5 py-1.5 text-xs font-semibold text-on-surface hover:bg-surface-container transition-colors"
          >
            <span>{{ session.t('polls.openPollLink') }}</span>
            <span class="material-symbols-outlined text-[15px]">open_in_new</span>
          </RouterLink>
        </div>

        <div>
          <h2 class="font-headline-md text-xl font-bold text-on-surface">
            {{ displayPollTitle }}
          </h2>
          <p
            v-if="displayPollDescription"
            class="mt-1.5 whitespace-pre-line text-sm leading-relaxed text-on-surface-variant"
          >
            {{ displayPollDescription }}
          </p>
          <div class="mt-2.5">
            <TranslateButton :controller="pollTranslation" />
          </div>
        </div>

        <dl class="grid grid-cols-2 lg:grid-cols-4 gap-2.5 pt-3 border-t border-outline-variant/35 text-xs">
          <div class="rounded-[var(--radius-control)] bg-surface-container-low/70 p-2.5">
            <dt class="font-medium text-on-surface-variant">{{ session.t('polls.meta.deadline') }}</dt>
            <dd class="mt-0.5 font-mono font-semibold text-on-surface">
              {{ formatPollDateTime(poll.closes_at, session.lang) }}
            </dd>
          </div>
          <div class="rounded-[var(--radius-control)] bg-surface-container-low/70 p-2.5">
            <dt class="font-medium text-on-surface-variant">{{ session.t('polls.meta.whoAnswers') }}</dt>
            <dd class="mt-0.5 font-semibold text-on-surface">
              {{ session.t(`polls.eligibility.${poll.eligibility}`) }}
            </dd>
          </div>
          <div class="rounded-[var(--radius-control)] bg-surface-container-low/70 p-2.5">
            <dt class="font-medium text-on-surface-variant">{{ session.t('polls.meta.countingUnit') }}</dt>
            <dd class="mt-0.5 font-semibold text-on-surface">
              {{ session.t(`polls.unit.${poll.unit}`) }}
            </dd>
          </div>
          <div class="rounded-[var(--radius-control)] bg-surface-container-low/70 p-2.5">
            <dt class="font-medium text-on-surface-variant">{{ session.t('polls.meta.scope') }}</dt>
            <dd class="mt-0.5 font-semibold text-on-surface">
              {{ formatTargetScopeLabel(poll, session.t) }}
            </dd>
          </div>
        </dl>
      </section>

      <!-- Closed reload alert -->
      <div
        v-if="closedNoticeBanner"
        role="alert"
        data-testid="poll-closed-reload-banner"
        class="flex items-center gap-2.5 rounded-[var(--radius-card)] border border-[var(--color-warning-border)] bg-[var(--color-warning-container)] px-4 py-3 text-xs font-semibold text-[var(--color-on-warning-container)]"
      >
        <span class="material-symbols-outlined text-[18px]">lock_clock</span>
        <span>{{ closedNoticeBanner }}</span>
      </div>

      <!-- Cancelled state -->
      <section
        v-if="poll.status === 'CANCELLED'"
        data-testid="poll-cancelled-notice"
        class="rounded-[var(--radius-card)] border border-error/30 bg-error-container p-5 text-sm text-on-error-container"
      >
        <div class="flex items-start gap-3">
          <span class="material-symbols-outlined text-[20px] text-error shrink-0">cancel</span>
          <div>
            <h3 class="font-semibold">{{ session.t('polls.cancelledNoticeTitle') }}</h3>
            <p class="mt-1 opacity-90 text-xs">{{ session.t('polls.cancelledNoticeBody') }}</p>
          </div>
        </div>
      </section>

      <!-- Non-Cancelled Content -->
      <template v-else>
        <!-- Questions / Results Sub-Tabs (Shown when results_available) -->
        <div
          v-if="poll.results_available"
          role="tablist"
          class="flex flex-wrap items-center gap-2"
        >
          <button
            type="button"
            role="tab"
            :aria-selected="activeTab === 'questions'"
            data-testid="inspector-tab-questions"
            class="min-h-[40px] inline-flex items-center gap-1.5 rounded-[var(--radius-control)] px-3.5 py-2 text-xs font-semibold transition-colors cursor-pointer"
            :class="
              activeTab === 'questions'
                ? 'bg-primary text-on-primary'
                : 'border border-outline-variant/50 bg-surface-container-lowest text-on-surface-variant hover:text-on-surface'
            "
            @click="activeTab = 'questions'"
          >
            <span class="material-symbols-outlined text-[16px]">ballot</span>
            <span>{{ session.t('polls.results.tabQuestions') }}</span>
          </button>

          <button
            type="button"
            role="tab"
            :aria-selected="activeTab === 'results'"
            data-testid="inspector-tab-results"
            class="min-h-[40px] inline-flex items-center gap-1.5 rounded-[var(--radius-control)] px-3.5 py-2 text-xs font-semibold transition-colors cursor-pointer"
            :class="
              activeTab === 'results'
                ? 'bg-primary text-on-primary'
                : 'border border-outline-variant/50 bg-surface-container-lowest text-on-surface-variant hover:text-on-surface'
            "
            @click="activeTab = 'results'"
          >
            <span class="material-symbols-outlined text-[16px]">bar_chart</span>
            <span>{{ session.t('polls.results.tabResults') }}</span>
          </button>
        </div>

        <!-- Results Tab -->
        <PollResults
          v-if="activeTab === 'results' && poll.results_available"
          :poll-id="poll.id"
          :poll="poll"
          :translation-maps="pollQuestionTranslationMaps"
        />

        <!-- Questions & Ballot Tab -->
        <div v-else class="space-y-4">
          <!-- Cannot Answer Read-Only Explanation -->
          <div
            v-if="poll.status === 'OPEN' && !poll.can_answer && whyCannotAnswerText"
            data-testid="poll-cannot-answer-notice"
            class="rounded-[var(--radius-card)] border border-[var(--color-warning-border)] bg-[var(--color-warning-container)] p-4 text-xs font-semibold text-[var(--color-on-warning-container)] flex items-center gap-2.5"
          >
            <span class="material-symbols-outlined text-[18px] shrink-0">info</span>
            <span>{{ whyCannotAnswerText }}</span>
          </div>

          <!-- Unified Compact Saved Ballots Summary (expandable to avoid form duplication) -->
          <section
            v-if="poll.my_ballots && poll.my_ballots.length > 0"
            data-testid="poll-my-ballots-section"
            class="rounded-[var(--radius-card)] border border-primary/35 bg-primary-fixed/35 p-4 space-y-3"
          >
            <div class="flex flex-wrap items-center justify-between gap-2">
              <div class="flex items-center gap-2">
                <span class="material-symbols-outlined text-[19px] text-primary">verified</span>
                <div>
                  <p class="text-xs font-bold text-on-surface">
                    <template v-if="needsApartmentSelector">
                      {{
                        session.t('polls.inspectorObjectsProgress', {
                          answered: answeredObjectCount,
                          total: poll.answerable_apartment_ids?.length || 0,
                        })
                      }}
                    </template>
                    <template v-else-if="poll.unit === 'APARTMENT'">
                      {{ session.t('polls.yourApartmentAnsweredTitle') }}
                    </template>
                    <template v-else>
                      {{ session.t('polls.youAnsweredTitle') }}
                    </template>
                  </p>
                  <p class="text-[11px] font-mono text-on-surface-variant">
                    {{
                      session.t('polls.savedAtLabel', {
                        date: formatPollDateTime(
                          poll.my_ballots[0]?.updated_at || poll.my_ballots[0]?.submitted_at,
                          session.lang,
                        ),
                      })
                    }}
                  </p>
                </div>
              </div>

              <div class="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  data-testid="inspector-toggle-receipt-btn"
                  class="rounded-[var(--radius-control)] border border-outline-variant/60 bg-surface-container-lowest px-2.5 py-1.5 text-xs font-semibold text-on-surface hover:bg-surface-container cursor-pointer"
                  @click="showFullReceipt = !showFullReceipt"
                >
                  {{
                    showFullReceipt
                      ? session.t('polls.inspectorHideReceipt')
                      : session.t('polls.inspectorExpandReceipt')
                  }}
                </button>
                <button
                  v-if="poll.can_answer"
                  type="button"
                  class="rounded-[var(--radius-control)] bg-primary px-2.5 py-1.5 text-xs font-semibold text-on-primary hover:brightness-95 cursor-pointer"
                  @click="focusBallotForm"
                >
                  {{ session.t('polls.inspectorEditAnswersBtn') }}
                </button>
              </div>
            </div>

            <div v-if="showFullReceipt" class="space-y-3 pt-2 border-t border-primary/20">
              <div
                v-for="(ballot, bIdx) in poll.my_ballots"
                :key="ballot.apartment_id || bIdx"
                class="space-y-1.5"
              >
                <p v-if="poll.unit === 'APARTMENT' && formatApartmentLabel(ballot.apartment_id)" class="text-xs font-semibold text-on-surface">
                  {{
                    session.t('polls.apartmentSpecificAnsweredTitle', {
                      apartment: formatApartmentLabel(ballot.apartment_id),
                    })
                  }}
                </p>
                <dl class="space-y-1.5 text-xs">
                  <div
                    v-for="(q, qIdx) in poll.questions"
                    :key="`${ballot.apartment_id || 'me'}-${q.id}`"
                    class="rounded-[var(--radius-control)] border border-outline-variant/35 bg-surface-container-lowest px-3 py-2"
                  >
                    <dt class="text-on-surface-variant">{{ qIdx + 1 }}. {{ questionPromptText(q) }}</dt>
                    <dd class="mt-0.5 font-semibold text-on-surface">
                      <template v-if="resolveSavedAnswerDisplay(q, ballot).length > 0">
                        {{ resolveSavedAnswerDisplay(q, ballot).join(', ') }}
                      </template>
                      <span v-else class="italic text-on-surface-variant">
                        {{ session.t('polls.noAnswerGiven') }}
                      </span>
                    </dd>
                  </div>
                </dl>
              </div>
            </div>
          </section>

          <!-- Interactive Ballot Form (when can_answer === true) -->
          <form
            v-if="poll.can_answer"
            data-testid="poll-ballot-form"
            class="rounded-[var(--radius-card)] border border-outline-variant/45 bg-surface-container-lowest p-4 sm:p-5 shadow-card space-y-5"
            @submit.prevent="handleSaveBallot"
          >
            <div class="flex flex-col sm:flex-row sm:items-center justify-between gap-3 pb-3 border-b border-outline-variant/35">
              <div>
                <h3 class="font-headline-md text-base font-bold text-on-surface">
                  {{
                    activeBallotForSelection
                      ? session.t('polls.updateAnswersHeading')
                      : session.t('polls.answerFormHeading')
                  }}
                </h3>
                <p class="mt-0.5 text-xs text-on-surface-variant">
                  {{
                    poll.unit === 'APARTMENT'
                      ? session.t('polls.apartmentBallotHint')
                      : session.t('polls.personBallotHint')
                  }}
                </p>
              </div>
            </div>

            <!-- Multi-Object Chips / Selector -->
            <div v-if="needsApartmentSelector" class="space-y-2">
              <p class="text-xs font-semibold text-on-surface">
                {{ session.t('polls.selectApartmentLabel') }}
              </p>
              <div class="flex flex-wrap gap-2" data-testid="poll-apartment-selector">
                <button
                  v-for="apt in answerableApartmentOptions"
                  :key="apt.apartment_id"
                  type="button"
                  :data-testid="`poll-object-btn-${apt.apartment_id}`"
                  class="min-h-[40px] inline-flex items-center gap-2 rounded-[var(--radius-control)] border px-3 py-1.5 text-xs font-semibold transition-colors cursor-pointer"
                  :class="
                    selectedApartmentId === apt.apartment_id
                      ? 'border-primary bg-primary-fixed/40 text-on-surface ring-1 ring-primary'
                      : 'border-outline-variant/50 bg-surface-container-low text-on-surface-variant hover:text-on-surface'
                  "
                  @click="requestApartmentSwitch(apt.apartment_id)"
                >
                  <span>{{ apt.label }}</span>
                  <span
                    class="rounded px-1.5 py-0.5 text-[10px] font-bold"
                    :class="
                      apt.answered
                        ? 'bg-[var(--color-success-container)] text-[var(--color-on-success-container)]'
                        : 'bg-[var(--color-warning-container)] text-[var(--color-on-warning-container)]'
                    "
                  >
                    {{
                      apt.answered
                        ? session.t('polls.inspectorObjectAnsweredTag')
                        : session.t('polls.inspectorObjectPendingTag')
                    }}
                  </span>
                </button>
              </div>

              <div
                v-if="pendingSwitchAptId"
                data-testid="poll-unsaved-switch-confirm"
                class="rounded-[var(--radius-control)] border border-[var(--color-warning-border)] bg-[var(--color-warning-container)] p-3 flex flex-wrap items-center justify-between gap-2 text-xs text-[var(--color-on-warning-container)]"
              >
                <span class="font-semibold">{{ session.t('polls.inspectorUnsavedSwitchConfirm') }}</span>
                <div class="flex items-center gap-2">
                  <button
                    type="button"
                    class="rounded-[var(--radius-control)] border border-outline-variant/60 bg-surface-container-lowest px-2.5 py-1 font-semibold text-on-surface cursor-pointer"
                    @click="pendingSwitchAptId = ''"
                  >
                    {{ session.t('common.cancel') }}
                  </button>
                  <button
                    type="button"
                    data-testid="poll-unsaved-switch-confirm-btn"
                    class="rounded-[var(--radius-control)] bg-primary px-2.5 py-1 font-semibold text-on-primary cursor-pointer"
                    @click="confirmApartmentSwitch"
                  >
                    {{ session.t('polls.inspectorConfirmSwitchBtn') }}
                  </button>
                </div>
              </div>
            </div>

            <!-- Questions -->
            <div class="space-y-4">
              <div
                v-for="(q, qIdx) in poll.questions"
                :key="q.id"
                :data-testid="`poll-question-${q.id}`"
                class="rounded-[var(--radius-control)] border p-4 transition-colors"
                :class="
                  questionErrors[q.id]
                    ? 'border-error/45 bg-error-container/25'
                    : 'border-outline-variant/45 bg-surface-container-low/45'
                "
              >
                <div class="flex flex-wrap items-start justify-between gap-2">
                  <div class="text-sm font-semibold text-on-surface">
                    {{ qIdx + 1 }}. {{ questionPromptText(q) }}
                    <span v-if="q.required" class="ml-1 text-error">*</span>
                  </div>

                  <div class="flex items-center gap-1.5">
                    <span
                      v-if="q.answer_mode === 'MULTIPLE_CHOICE'"
                      class="rounded bg-surface-container-high px-2 py-0.5 text-[11px] font-mono text-on-surface-variant"
                    >
                      {{
                        session.t('polls.inspectorMultiChoiceCounter', {
                          count: draftByQuestion[q.id]?.option_ids?.length || 0,
                        })
                      }}
                    </span>
                    <span class="rounded bg-surface-container-high px-2 py-0.5 text-[11px] font-medium text-on-surface-variant">
                      {{ q.required ? session.t('polls.requiredLabel') : session.t('polls.optionalLabel') }}
                    </span>
                  </div>
                </div>

                <p
                  v-if="formatQuestionConstraintHint(q)"
                  class="mt-1 text-xs text-on-surface-variant"
                >
                  {{ formatQuestionConstraintHint(q) }}
                </p>

                <!-- SINGLE_CHOICE -->
                <fieldset
                  v-if="q.answer_mode === 'SINGLE_CHOICE'"
                  class="mt-3 space-y-2 border-0 p-0 m-0"
                >
                  <legend class="sr-only">{{ questionPromptText(q) }}</legend>
                  <label
                    v-for="opt in q.options"
                    :key="opt.id"
                    class="min-h-[48px] flex cursor-pointer items-center gap-3 rounded-[var(--radius-control)] border border-outline-variant/45 bg-surface-container-lowest px-3.5 py-2.5 text-sm transition-colors hover:border-primary/60"
                    :class="
                      draftByQuestion[q.id]?.option_ids?.[0] === opt.id
                        ? 'border-primary ring-1 ring-primary bg-primary-fixed/40'
                        : ''
                    "
                  >
                    <input
                      type="radio"
                      :name="`inline-question-${q.id}`"
                      :value="opt.id"
                      :checked="draftByQuestion[q.id]?.option_ids?.[0] === opt.id"
                      class="h-4 w-4 accent-primary"
                      @change="selectSingleChoice(q.id, opt.id)"
                    />
                    <span class="font-medium text-on-surface">{{ optionDisplayValue(opt, q) }}</span>
                  </label>

                  <button
                    v-if="!q.required && draftByQuestion[q.id]?.option_ids?.length > 0"
                    type="button"
                    class="min-h-[40px] px-2 text-xs font-semibold text-on-surface-variant underline hover:text-on-surface cursor-pointer"
                    @click="selectSingleChoice(q.id, null)"
                  >
                    {{ session.t('polls.clearSelection') }}
                  </button>
                </fieldset>

                <!-- MULTIPLE_CHOICE -->
                <fieldset
                  v-else-if="q.answer_mode === 'MULTIPLE_CHOICE'"
                  class="mt-3 space-y-2 border-0 p-0 m-0"
                >
                  <legend class="sr-only">{{ questionPromptText(q) }}</legend>
                  <label
                    v-for="opt in q.options"
                    :key="opt.id"
                    class="min-h-[48px] flex cursor-pointer items-center gap-3 rounded-[var(--radius-control)] border border-outline-variant/45 bg-surface-container-lowest px-3.5 py-2.5 text-sm transition-colors hover:border-primary/60"
                    :class="
                      draftByQuestion[q.id]?.option_ids?.includes(opt.id)
                        ? 'border-primary ring-1 ring-primary bg-primary-fixed/40'
                        : ''
                    "
                  >
                    <input
                      type="checkbox"
                      :value="opt.id"
                      :checked="draftByQuestion[q.id]?.option_ids?.includes(opt.id)"
                      class="h-4 w-4 rounded accent-primary"
                      @change="handleMultipleChoiceChange(q.id, opt.id, $event)"
                    />
                    <span class="font-medium text-on-surface">{{ optionDisplayValue(opt, q) }}</span>
                  </label>
                </fieldset>

                <!-- OWN_VALUE TEXT -->
                <div
                  v-else-if="q.answer_mode === 'OWN_VALUE' && q.value_type === 'TEXT'"
                  class="mt-3 space-y-1"
                >
                  <textarea
                    :value="draftByQuestion[q.id]?.value || ''"
                    rows="3"
                    maxlength="2000"
                    :placeholder="session.t('polls.textPlaceholder')"
                    class="block w-full rounded-[var(--radius-control)] border border-outline-variant/50 bg-surface-container-lowest px-3.5 py-2.5 text-sm text-on-surface placeholder:text-on-surface-variant/60 focus:border-primary focus:outline-none"
                    @input="handleOwnValueInput(q.id, $event)"
                  />
                  <div class="text-right font-mono text-[11px] text-on-surface-variant">
                    {{
                      session.t('polls.inspectorCharsCounter', {
                        count: (draftByQuestion[q.id]?.value || '').length,
                      })
                    }}
                  </div>
                </div>

                <!-- OWN_VALUE NUMBER -->
                <div
                  v-else-if="q.answer_mode === 'OWN_VALUE' && q.value_type === 'NUMBER'"
                  class="mt-3 max-w-xs"
                >
                  <input
                    type="text"
                    inputmode="decimal"
                    :value="draftByQuestion[q.id]?.value || ''"
                    :placeholder="session.t('polls.numberPlaceholder')"
                    class="block w-full min-h-[44px] rounded-[var(--radius-control)] border border-outline-variant/50 bg-surface-container-lowest px-3.5 py-2 font-mono text-sm text-on-surface placeholder:text-on-surface-variant/60 focus:border-primary focus:outline-none"
                    @input="handleOwnValueInput(q.id, $event)"
                  />
                </div>

                <!-- OWN_VALUE DATE -->
                <div
                  v-else-if="q.answer_mode === 'OWN_VALUE' && q.value_type === 'DATE'"
                  class="mt-3 max-w-xs"
                >
                  <input
                    type="date"
                    :min="q.min_value || undefined"
                    :max="q.max_value || undefined"
                    :value="draftByQuestion[q.id]?.value || ''"
                    class="block w-full min-h-[44px] rounded-[var(--radius-control)] border border-outline-variant/50 bg-surface-container-lowest px-3.5 py-2 font-mono text-sm text-on-surface focus:border-primary focus:outline-none"
                    @input="handleOwnValueInput(q.id, $event)"
                  />
                </div>

                <p
                  v-if="questionErrors[q.id]"
                  :data-testid="`poll-question-error-${q.id}`"
                  class="mt-2 flex items-center gap-1.5 text-xs font-semibold text-error"
                >
                  <span class="material-symbols-outlined text-[15px]">error</span>
                  <span>{{ questionErrors[q.id] }}</span>
                </p>
              </div>
            </div>

            <div
              v-if="submitError"
              role="alert"
              class="rounded-[var(--radius-control)] border border-error/30 bg-error-container px-4 py-3 text-xs font-semibold text-on-error-container"
            >
              {{ submitError }}
            </div>

            <!-- Sticky Ballot Progress & Submit Footer -->
            <div class="sticky bottom-2 z-10 flex flex-wrap items-center justify-between gap-3 rounded-[var(--radius-control)] border border-outline-variant/50 bg-surface-container-low/95 backdrop-blur-xs px-4 py-3 shadow-card">
              <div class="flex flex-wrap items-center gap-2 text-xs">
                <span class="font-mono font-semibold text-on-surface-variant">
                  {{
                    session.t('polls.inspectorAnsweredQuestionsProgress', {
                      answered: answeredQuestionCount,
                      total: poll.questions?.length || 0,
                    })
                  }}
                </span>
                <span
                  v-if="savedBanner"
                  role="status"
                  data-testid="poll-saved-banner"
                  class="inline-flex items-center gap-1 rounded bg-[var(--color-success-container)] px-2 py-0.5 font-semibold text-[var(--color-on-success-container)]"
                >
                  <span class="material-symbols-outlined text-[14px]">check_circle</span>
                  <span>{{ session.t('polls.ballotSavedBanner') }}</span>
                </span>
              </div>

              <button
                type="submit"
                data-testid="poll-submit-ballot-btn"
                :disabled="submitting"
                class="min-h-[44px] inline-flex items-center gap-2 rounded-[var(--radius-control)] bg-primary px-5 py-2 text-sm font-semibold text-on-primary transition-all hover:brightness-95 cursor-pointer disabled:opacity-50"
              >
                <span class="material-symbols-outlined text-[18px]">check</span>
                <span>
                  {{
                    submitting
                      ? session.t('common.saving')
                      : activeBallotForSelection
                        ? session.t('polls.updateBallotBtn')
                        : session.t('polls.submitBallotBtn')
                  }}
                </span>
              </button>
            </div>
          </form>

          <!-- Read-only Preview (when can_answer === false and not CANCELLED) -->
          <section
            v-else
            data-testid="poll-questions-readonly"
            class="rounded-[var(--radius-card)] border border-outline-variant/45 bg-surface-container-lowest p-4 sm:p-5 shadow-card space-y-4"
          >
            <h3 class="font-headline-md text-base font-bold text-on-surface">
              {{ session.t('polls.questionsReadonlyHeading') }}
            </h3>

            <div class="space-y-3">
              <div
                v-for="(q, qIdx) in poll.questions"
                :key="q.id"
                class="rounded-[var(--radius-control)] border border-outline-variant/40 bg-surface-container-low/50 p-4"
              >
                <div class="flex flex-wrap items-start justify-between gap-2">
                  <p class="text-sm font-semibold text-on-surface">
                    {{ qIdx + 1 }}. {{ questionPromptText(q) }}
                  </p>
                  <span class="rounded bg-surface-container-high px-2 py-0.5 text-[11px] font-medium text-on-surface-variant">
                    {{ q.required ? session.t('polls.requiredLabel') : session.t('polls.optionalLabel') }}
                  </span>
                </div>

                <p
                  v-if="formatQuestionConstraintHint(q)"
                  class="mt-1 text-xs text-on-surface-variant"
                >
                  {{ formatQuestionConstraintHint(q) }}
                </p>

                <ul
                  v-if="q.options && q.options.length > 0"
                  class="mt-3 space-y-1.5 text-sm text-on-surface"
                >
                  <li
                    v-for="opt in q.options"
                    :key="opt.id"
                    class="flex items-center gap-2 rounded-[var(--radius-control)] border border-outline-variant/40 bg-surface-container-lowest px-3 py-2"
                  >
                    <span class="material-symbols-outlined text-[16px] text-on-surface-variant">
                      {{ q.answer_mode === 'SINGLE_CHOICE' ? 'radio_button_unchecked' : 'check_box_outline_blank' }}
                    </span>
                    <span>{{ optionDisplayValue(opt, q) }}</span>
                  </li>
                </ul>

                <div
                  v-else
                  class="mt-3 rounded-[var(--radius-control)] border border-dashed border-outline-variant/50 bg-surface-container-lowest/70 px-3 py-2 text-xs italic text-on-surface-variant"
                >
                  {{
                    q.value_type === 'NUMBER'
                      ? session.t('polls.inspectorNumberPreview')
                      : q.value_type === 'DATE'
                        ? session.t('polls.inspectorDatePreview')
                        : session.t('polls.inspectorFreeTextPreview')
                  }}
                </div>
              </div>
            </div>
          </section>
        </div>
      </template>
    </template>
  </div>
</template>
