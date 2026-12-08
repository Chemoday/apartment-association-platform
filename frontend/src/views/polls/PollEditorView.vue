<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { useSessionStore } from '@/stores/session.js'
import { asApiErrorLike } from '@/api/client.js'
import type {
  AnswerMode,
  ApartmentSummary,
  Eligibility,
  ObjectKind,
  PollUnit,
  TargetScope,
  ValueType,
} from '@/api/schema.js'
import { createPollDraft, getPoll, replacePollDraft } from '@/api/endpoints/governance.js'
import { listApartments } from '@/api/endpoints/property.js'
import { isoToLocalDateInput, validatePollDraft } from '@/utils/pollValidation.js'
import { localizeError } from '@/locales/index.js'
import QuestionEditor from './components/QuestionEditor.vue'
import TargetScopePicker from '@/components/domain/TargetScopePicker.vue'
import ErrorCard from '@/components/domain/ErrorCard.vue'
import BaseConfirmDialog from '@/components/base/BaseConfirmDialog.vue'
import { useUnsavedChangesGuard } from '@/composables/useUnsavedChangesGuard.js'

interface PollQuestionEditorModel {
  text: string
  answer_mode: AnswerMode
  value_type: ValueType
  required: boolean
  min_choices: number | null
  max_choices: number | null
  min_value: string
  max_value: string
  options: string[]
}

const route = useRoute()
const router = useRouter()
const session = useSessionStore()

const isBoardOrChairman = computed(() =>
  ['CHAIRMAN', 'BOARD'].includes(session.me?.building_role || ''),
)
const isEditMode = computed(() => Boolean(route.params.pollId))
const pollId = computed(() => String(route.params.pollId || ''))

const loading = ref(false)
const loadError = ref<unknown>(null)
const notEditableError = ref(false)
const apartments = ref<ApartmentSummary[]>([])

function defaultDeadlineDate() {
  const dt = new Date(Date.now() + 14 * 86400 * 1000)
  return dt.toISOString().slice(0, 10)
}

function makeEmptyQuestion(): PollQuestionEditorModel {
  return {
    text: '',
    answer_mode: 'SINGLE_CHOICE',
    value_type: 'TEXT',
    required: true,
    min_choices: null,
    max_choices: null,
    min_value: '',
    max_value: '',
    options: ['', ''],
  }
}

const form = reactive<{
  title: string
  description: string
  target_scope: TargetScope
  target_entrance: number | null
  target_apartment_ids: string[]
  target_kinds: ObjectKind[]
  eligibility: Eligibility
  unit: PollUnit
  closes_date: string
  questions: PollQuestionEditorModel[]
}>({
  title: '',
  description: '',
  target_scope: 'ALL_BUILDING',
  target_entrance: 1,
  target_apartment_ids: [],
  target_kinds: [],
  eligibility: 'RESIDENTS',
  unit: 'APARTMENT',
  closes_date: defaultDeadlineDate(),
  questions: [makeEmptyQuestion()],
})

const fieldErrors = reactive<Record<string, string>>({})
const questionErrors = reactive<Record<number, Record<string, string>>>({})
const serverValidationDetails = ref<string[]>([])
const submitError = ref('')
const saving = ref(false)
const baselineSnapshot = ref(JSON.stringify(form))

function markFormClean() {
  baselineSnapshot.value = JSON.stringify(form)
}

const isFormDirty = computed(
  () => !loading.value && !saving.value && JSON.stringify(form) !== baselineSnapshot.value,
)

const {
  showLeaveModal: showUnsavedLeaveModal,
  confirmLeave: confirmUnsavedLeave,
  cancelLeave: cancelUnsavedLeave,
} = useUnsavedChangesGuard(isFormDirty)

const availableEntrances = computed(() => {
  const count =
    session.building?.entrance_count ||
    session.building?.entrances_count ||
    session.building?.total_entrances ||
    2
  const set = new Set<number>()
  for (let i = 1; i <= count; i += 1) set.add(i)
  for (const a of apartments.value) {
    if (a.entrance) set.add(a.entrance)
  }
  return Array.from(set).sort((a, b) => a - b)
})

interface TargetModelValue {
  target_scope?: TargetScope
  target_entrance?: number | null
  target_apartment_ids?: string[] | null
  target_kinds?: ObjectKind[] | null
  [key: string]: unknown
}

const targetModel = computed<TargetModelValue>({
  get() {
    return {
      target_scope: form.target_scope,
      target_entrance: form.target_entrance,
      target_apartment_ids: form.target_apartment_ids,
      target_kinds: form.target_kinds,
    }
  },
  set(val) {
    if (!val) return
    form.target_scope = val.target_scope || 'ALL_BUILDING'
    form.target_entrance = val.target_entrance ?? 1
    form.target_apartment_ids = Array.isArray(val.target_apartment_ids) ? val.target_apartment_ids : []
    form.target_kinds = Array.isArray(val.target_kinds) ? val.target_kinds : []
    delete fieldErrors.target
  },
})

function clearErrors() {
  for (const k of Object.keys(fieldErrors)) delete fieldErrors[k]
  for (const k of Object.keys(questionErrors)) delete questionErrors[Number(k)]
  serverValidationDetails.value = []
  submitError.value = ''
}

function resolveFieldError(code: string | undefined) {
  if (!code) return ''
  return session.t(`polls.editor.validation.${code}`)
}

function updateQuestion(idx: number, nextQuestion: PollQuestionEditorModel) {
  form.questions.splice(idx, 1, nextQuestion)
  delete questionErrors[idx]
}

function addQuestion() {
  if (form.questions.length >= 20) return
  form.questions.push(makeEmptyQuestion())
}

function removeQuestion(idx: number) {
  if (form.questions.length <= 1) return
  form.questions.splice(idx, 1)
  clearErrors()
}

function moveQuestion(idx: number, delta: number) {
  const targetIdx = idx + delta
  if (targetIdx < 0 || targetIdx >= form.questions.length) return
  const copy = [...form.questions]
  const [moved] = copy.splice(idx, 1)
  copy.splice(targetIdx, 0, moved)
  form.questions = copy
  clearErrors()
}

let loadSeq = 0
let isUnmounted = false

async function loadInitialData() {
  if (!isBoardOrChairman.value) return
  const seq = ++loadSeq
  loading.value = true
  loadError.value = null
  notEditableError.value = false

  try {
    const [aptsRes, existingPoll] = await Promise.all([
      listApartments().catch(() => ({ apartments: [] as ApartmentSummary[] })),
      isEditMode.value ? getPoll(pollId.value) : Promise.resolve(null),
    ])
    if (seq !== loadSeq || isUnmounted) return

    apartments.value = Array.isArray(aptsRes?.apartments) ? aptsRes.apartments : []

    if (isEditMode.value && existingPoll) {
      if (existingPoll.status !== 'DRAFT') {
        notEditableError.value = true
        return
      }
      form.title = existingPoll.title || ''
      form.description = existingPoll.description || ''
      form.target_scope = existingPoll.target_scope || 'ALL_BUILDING'
      form.target_entrance = existingPoll.target_entrance || 1
      form.target_apartment_ids = Array.isArray(existingPoll.target_apartment_ids)
        ? [...existingPoll.target_apartment_ids]
        : []
      form.target_kinds = Array.isArray(existingPoll.target_kinds)
        ? [...existingPoll.target_kinds]
        : []
      form.eligibility = existingPoll.eligibility || 'RESIDENTS'
      form.unit = existingPoll.unit || 'APARTMENT'
      form.closes_date = isoToLocalDateInput(existingPoll.closes_at) || defaultDeadlineDate()
      form.questions =
        Array.isArray(existingPoll.questions) && existingPoll.questions.length > 0
          ? existingPoll.questions.map((q) => ({
              text: q.text || q.prompt || '',
              answer_mode: q.answer_mode || 'SINGLE_CHOICE',
              value_type: q.value_type || 'TEXT',
              required: q.required !== false,
              min_choices: q.min_choices ?? null,
              max_choices: q.max_choices ?? null,
              min_value: q.min_value ?? '',
              max_value: q.max_value ?? '',
              options:
                Array.isArray(q.options) && q.options.length > 0
                  ? q.options.map((o) => String(o.value ?? o))
                  : q.answer_mode === 'OWN_VALUE'
                    ? []
                    : ['', ''],
            }))
          : [makeEmptyQuestion()]
    }
    markFormClean()
  } catch (err) {
    if (seq !== loadSeq || isUnmounted) return
    loadError.value = err
  } finally {
    if (seq === loadSeq && !isUnmounted) {
      loading.value = false
    }
  }
}

async function handleSaveDraft() {
  if (saving.value) return
  clearErrors()

  const check = validatePollDraft(form)
  if (!check.valid || !check.payload) {
    for (const [k, v] of Object.entries(check.fieldErrors)) {
      fieldErrors[k] = v
    }
    for (const [qIdx, qErrObj] of Object.entries(check.questionErrors)) {
      questionErrors[Number(qIdx)] = qErrObj
    }
    return
  }

  saving.value = true
  try {
    const saved = isEditMode.value
      ? await replacePollDraft(pollId.value, check.payload)
      : await createPollDraft(check.payload)

    if (isUnmounted) return
    markFormClean()
    router.push({ name: 'poll-detail', params: { pollId: saved.id } })
  } catch (err) {
    if (isUnmounted) return
    const apiErr = asApiErrorLike(err)
    const errorCode = apiErr.errorCode || apiErr.payload?.error_code
    if (apiErr.status === 422 && errorCode === 'INVALID_TARGET') {
      fieldErrors.target = 'INVALID_TARGET'
    } else if (apiErr.status === 422 && errorCode === 'INVALID_DEADLINE') {
      fieldErrors.closes_at = 'INVALID_DEADLINE'
    } else if (apiErr.status === 422 && errorCode === 'VALIDATION_ERROR') {
      const rawErrors = apiErr.payload?.errors
      if (Array.isArray(rawErrors)) {
        serverValidationDetails.value = rawErrors.map((item) => {
          const itemObj = item as unknown as Record<string, unknown>
          const field =
            Array.isArray(item.loc) && item.loc.length > 0
              ? item.loc.join('.')
              : typeof itemObj.field === 'string' && itemObj.field
                ? itemObj.field
                : 'poll'
          return `${field}: ${item.message || item.type || 'invalid'}`
        })
      }
      submitError.value = localizeError(apiErr, {}, session.lang)
    } else if (apiErr.status === 409 && errorCode === 'POLL_NOT_DRAFT') {
      notEditableError.value = true
    } else {
      submitError.value = localizeError(apiErr, {}, session.lang)
    }
  } finally {
    if (!isUnmounted) {
      saving.value = false
    }
  }
}

watch(
  () => [route.params.pollId, session.actingUserId, session.sessionRevision],
  () => {
    loadInitialData()
  },
)

onMounted(() => {
  isUnmounted = false
  loadInitialData()
})

onBeforeUnmount(() => {
  isUnmounted = true
  ++loadSeq
})
</script>

<template>
  <div class="w-full max-w-4xl mx-auto px-gutter py-space-lg space-y-6">
    <!-- Back Link -->
    <div>
      <RouterLink
        :to="isEditMode ? { name: 'poll-detail', params: { pollId } } : { name: 'polls' }"
        class="inline-flex items-center gap-1.5 text-sm font-medium text-on-surface-variant hover:text-primary transition-colors"
      >
        <span class="material-symbols-outlined text-[18px]">arrow_back</span>
        {{ isEditMode ? session.t('polls.editor.backToPoll') : session.t('polls.backToPolls') }}
      </RouterLink>
    </div>

    <!-- Role Guard -->
    <div
      v-if="!isBoardOrChairman"
      data-testid="poll-editor-no-access"
      class="rounded-2xl border border-surface-container bg-surface-container-lowest p-8 text-center"
    >
      <span class="material-symbols-outlined text-3xl text-on-surface-variant">lock</span>
      <h1 class="mt-2 text-lg font-semibold text-on-surface">
        {{ session.t('common.noAccessTitle') }}
      </h1>
    </div>

    <!-- Not Draft Error -->
    <div
      v-else-if="notEditableError"
      class="rounded-2xl border border-amber-500/30 bg-amber-500/10 p-6 text-sm text-amber-900 dark:text-amber-200"
    >
      <p class="font-semibold">{{ session.t('errors.POLL_NOT_EDITABLE') }}</p>
    </div>

    <!-- Error Card -->
    <ErrorCard
      v-else-if="loadError"
      :error="loadError"
      @retry="loadInitialData"
    />

    <!-- Loading -->
    <div
      v-else-if="loading"
      class="rounded-2xl border border-surface-container bg-surface-container-lowest p-8 text-center text-sm text-on-surface-variant"
    >
      {{ session.t('common.loading') }}
    </div>

    <!-- Draft Editor Form -->
    <form
      v-else
      data-testid="poll-editor-form"
      class="space-y-6 rounded-2xl border border-surface-container bg-surface-container-lowest p-6"
      @submit.prevent="handleSaveDraft"
    >
      <header class="border-b border-surface-container pb-4">
        <p class="text-xs font-semibold uppercase tracking-wider text-primary">
          {{ session.t('polls.eyebrow') }}
        </p>
        <h1 class="mt-1 font-headline-md text-2xl font-bold tracking-tight text-on-surface">
          {{ isEditMode ? session.t('polls.editor.editTitle') : session.t('polls.editor.createTitle') }}
        </h1>
        <p class="mt-1 text-sm text-on-surface-variant">
          {{ session.t('polls.editor.subtitle') }}
        </p>
      </header>

      <!-- Title & Description -->
      <div class="space-y-4">
        <div>
          <label
            for="poll-draft-title"
            class="block text-sm font-semibold text-on-surface"
          >
            {{ session.t('polls.editor.titleLabel') }} *
          </label>
          <input
            id="poll-draft-title"
            v-model="form.title"
            type="text"
            maxlength="255"
            data-testid="poll-draft-title-input"
            :placeholder="session.t('polls.editor.titlePlaceholder')"
            class="mt-1 block w-full rounded-lg border border-surface-container-high bg-surface-container-low/40 px-3.5 py-2.5 text-sm text-on-surface placeholder:text-on-surface-variant/60 focus:border-primary focus:outline-none"
            @input="delete fieldErrors.title"
          />
          <p
            v-if="fieldErrors.title"
            class="mt-1 text-xs font-semibold text-error"
          >
            {{ resolveFieldError(fieldErrors.title) }}
          </p>
        </div>

        <div>
          <label
            for="poll-draft-desc"
            class="block text-sm font-semibold text-on-surface"
          >
            {{ session.t('polls.editor.descriptionLabel') }}
          </label>
          <textarea
            id="poll-draft-desc"
            v-model="form.description"
            rows="3"
            maxlength="5000"
            data-testid="poll-draft-description-input"
            :placeholder="session.t('polls.editor.descriptionPlaceholder')"
            class="mt-1 block w-full rounded-lg border border-surface-container-high bg-surface-container-low/40 px-3.5 py-2.5 text-sm text-on-surface placeholder:text-on-surface-variant/60 focus:border-primary focus:outline-none"
            @input="delete fieldErrors.description"
          />
          <p
            v-if="fieldErrors.description"
            class="mt-1 text-xs font-semibold text-error"
          >
            {{ resolveFieldError(fieldErrors.description) }}
          </p>
        </div>
      </div>

      <!-- Audience, Eligibility, Unit & Deadline -->
      <div class="grid grid-cols-1 gap-4 border-t border-surface-container pt-5 sm:grid-cols-2">
        <!-- Target Scope -->
        <div class="sm:col-span-2">
          <TargetScopePicker
            v-model="targetModel"
            :apartments="apartments"
            :available-entrances="availableEntrances"
            :error-message="fieldErrors.target ? resolveFieldError(fieldErrors.target) : ''"
            test-id-prefix="poll-draft"
            @change="delete fieldErrors.target"
          />
        </div>

        <!-- Deadline Date Picker (sent as end-of-day 23:59:59 local time) -->
        <div class="sm:col-span-2">
          <label
            for="poll-draft-deadline"
            class="block text-sm font-semibold text-on-surface"
          >
            {{ session.t('polls.editor.deadlineDateLabel') }} *
          </label>
          <input
            id="poll-draft-deadline"
            v-model="form.closes_date"
            type="date"
            data-testid="poll-draft-deadline-input"
            class="mt-1 block w-full rounded-lg border border-surface-container-high bg-surface-container-low/40 px-3.5 py-2 font-mono text-sm text-on-surface focus:border-primary focus:outline-none"
            @input="delete fieldErrors.closes_at"
          />
          <p class="mt-1 text-xs text-on-surface-variant">
            {{ session.t('polls.editor.deadlineEndOfDayHint') }}
          </p>
          <p
            v-if="fieldErrors.closes_at"
            class="mt-1 text-xs font-semibold text-error"
          >
            {{ resolveFieldError(fieldErrors.closes_at) }}
          </p>
        </div>

        <!-- Eligibility -->
        <div>
          <label class="block text-sm font-semibold text-on-surface">
            {{ session.t('polls.meta.whoAnswers') }}
          </label>
          <select
            v-model="form.eligibility"
            data-testid="poll-draft-eligibility"
            class="mt-1 block w-full rounded-lg border border-surface-container-high bg-surface-container-low/40 px-3.5 py-2 text-sm text-on-surface focus:border-primary focus:outline-none"
          >
            <option value="RESIDENTS">{{ session.t('polls.eligibility.RESIDENTS') }}</option>
            <option value="OWNERS">{{ session.t('polls.eligibility.OWNERS') }}</option>
          </select>
          <p class="mt-1 text-xs text-on-surface-variant">
            {{
              form.eligibility === 'OWNERS'
                ? session.t('polls.editor.eligibilityOwnersExplain')
                : session.t('polls.editor.eligibilityResidentsExplain')
            }}
          </p>
        </div>

        <!-- Counting Unit -->
        <div>
          <label class="block text-sm font-semibold text-on-surface">
            {{ session.t('polls.meta.countingUnit') }}
          </label>
          <select
            v-model="form.unit"
            data-testid="poll-draft-unit"
            class="mt-1 block w-full rounded-lg border border-surface-container-high bg-surface-container-low/40 px-3.5 py-2 text-sm text-on-surface focus:border-primary focus:outline-none"
          >
            <option value="APARTMENT">{{ session.t('polls.unit.APARTMENT') }}</option>
            <option value="PERSON">{{ session.t('polls.unit.PERSON') }}</option>
          </select>
          <p class="mt-1 text-xs text-on-surface-variant">
            {{
              form.unit === 'APARTMENT'
                ? session.t('polls.editor.unitApartmentExplain')
                : session.t('polls.editor.unitPersonExplain')
            }}
          </p>
        </div>
      </div>

      <!-- Small-group Privacy Warning -->
      <div
        data-testid="poll-editor-privacy-note"
        class="flex items-start gap-2.5 rounded-xl border px-4 py-3 text-xs"
        :class="
          form.target_scope !== 'ALL_BUILDING' && form.target_scope !== 'ALL_OBJECTS'
            ? 'border-amber-500/30 bg-amber-500/10 text-amber-900 dark:text-amber-200'
            : 'border-surface-container bg-surface-container-low text-on-surface-variant'
        "
      >
        <span class="material-symbols-outlined text-[18px] shrink-0">privacy_tip</span>
        <span>{{ session.t('polls.editor.smallGroupPrivacyWarning') }}</span>
      </div>

      <!-- Questions Editor Section -->
      <section class="space-y-4 border-t border-surface-container pt-5">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 class="text-base font-semibold text-on-surface">
              {{ session.t('polls.editor.questionsSectionTitle') }}
            </h2>
            <p class="text-xs text-on-surface-variant">
              {{ session.t('polls.editor.questionsSectionSubtitle') }}
            </p>
          </div>

          <button
            v-if="form.questions.length < 20"
            type="button"
            data-testid="poll-editor-add-question-btn"
            class="inline-flex items-center gap-1.5 rounded-lg border border-surface-container-high bg-surface-container-low px-3.5 py-2 text-xs font-semibold text-on-surface hover:bg-surface-container transition-colors"
            @click="addQuestion"
          >
            <span class="material-symbols-outlined text-[16px]">add</span>
            <span>{{ session.t('polls.editor.addQuestionBtn') }}</span>
          </button>
        </div>

        <div class="space-y-4">
          <QuestionEditor
            v-for="(q, idx) in form.questions"
            :key="idx"
            :index="idx"
            :question="q"
            :errors="questionErrors[idx] || {}"
            :can-remove="form.questions.length > 1"
            :can-move-up="idx > 0"
            :can-move-down="idx < form.questions.length - 1"
            @update="updateQuestion(idx, $event)"
            @remove="removeQuestion(idx)"
            @move-up="moveQuestion(idx, -1)"
            @move-down="moveQuestion(idx, 1)"
          />
        </div>
      </section>

      <!-- Server Validation Details -->
      <div
        v-if="submitError || serverValidationDetails.length > 0"
        role="alert"
        class="rounded-xl border border-error/30 bg-error-container/30 p-4 text-sm text-on-error-container"
      >
        <p v-if="submitError" class="font-semibold">{{ submitError }}</p>
        <ul v-if="serverValidationDetails.length > 0" class="mt-1 list-disc pl-5 text-xs">
          <li v-for="(msg, i) in serverValidationDetails" :key="i">{{ msg }}</li>
        </ul>
      </div>

      <!-- Form Actions -->
      <div class="flex items-center justify-end gap-3 border-t border-surface-container pt-4">
        <RouterLink
          :to="isEditMode ? { name: 'poll-detail', params: { pollId } } : { name: 'polls' }"
          class="rounded-xl border border-surface-container-high bg-surface-container-low px-4 py-2.5 text-sm font-medium text-on-surface hover:bg-surface-container transition-colors"
        >
          {{ session.t('common.cancel') }}
        </RouterLink>

        <button
          type="submit"
          data-testid="poll-draft-save-btn"
          :disabled="saving"
          class="inline-flex items-center gap-2 rounded-xl bg-primary px-5 py-2.5 text-sm font-semibold text-on-primary hover:bg-primary-container transition-colors disabled:opacity-50"
        >
          <span class="material-symbols-outlined text-[18px]">save</span>
          <span>
            {{ saving ? session.t('common.saving') : session.t('polls.editor.saveDraftBtn') }}
          </span>
        </button>
      </div>
    </form>

    <BaseConfirmDialog
      :open="showUnsavedLeaveModal"
      :title="session.t('common.unsavedChangesTitle')"
      :message="session.t('common.unsavedChangesBody')"
      :confirm-label="session.t('common.leavePage')"
      :cancel-label="session.t('common.stayOnPage')"
      @confirm="confirmUnsavedLeave"
      @cancel="cancelUnsavedLeave"
    />
  </div>
</template>
