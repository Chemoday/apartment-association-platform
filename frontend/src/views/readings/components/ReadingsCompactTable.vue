<script setup lang="ts">
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'
import type {
  DashboardMeter,
  PeriodDTO,
  PeriodStatus,
  ReadingResponse,
  ReadingSubmitRequest,
  ReadingSummary,
  ValidationErrorItem,
} from '@/api/schema.js'
import { asApiErrorLike } from '@/api/client.js'
import { submitReading } from '@/api/endpoints/meters.js'
import {
  formatSignedDelta,
  normalizeMeterInput,
  subtractMeterValues,
  sumMeterValues,
} from '@/utils/meterValue.js'
import {
  createAnomalyFlowState,
  prepareReadingSubmission,
  resetAnomalyOnEdit,
  transitionOnReadingError,
  type AnomalyFlowState,
} from '@/utils/anomalyFlow.js'
import { formatDate, formatPeriodLabel } from '@/utils/dates.js'
import {
  getFinalWarningMonths,
  resolveResidentFormContext,
  resolveStartPreviousValueSubmission,
  type NextSubmissionMeterLike,
} from '@/utils/nextSubmission.js'
import { localizeError } from '@/locales/index.js'
import { useSessionStore } from '@/stores/session.js'
import { useRole } from '@/composables/useRole.js'
import BaseButton from '@/components/base/BaseButton.vue'
import BaseModal from '@/components/base/BaseModal.vue'
import StatusChip from '@/components/domain/StatusChip.vue'
import MeterCardAnomalyModal from './MeterCardAnomalyModal.vue'

interface WrongPeriodDraftEntry {
  value: string
  billPreviousValue: string
  billPreviousTouched: boolean
}

interface BillPreviousPatch {
  include: boolean
  value?: string | null
}

interface RowState {
  input: string
  billPreviousInput: string
  billPreviousTouched: boolean
  billPreviousError: string
  pendingBillPreviousPatch: BillPreviousPatch | null
  submitting: boolean
  flow: AnomalyFlowState
  finalConfirmPending: {
    value: string
    confirmationLevel: number
    billPreviousPatch: BillPreviousPatch | null
  } | null
}

const props = withDefaults(
  defineProps<{
    meters: DashboardMeter[]
    period?: PeriodDTO | null
    periodCode: string
    periodStatus?: PeriodStatus | ''
    canSubmit?: boolean
    useNextSubmission?: boolean
    wrongPeriodDrafts?: Record<string, WrongPeriodDraftEntry>
  }>(),
  {
    period: null,
    periodStatus: 'OPEN_FOR_RESIDENTS',
    canSubmit: true,
    useNextSubmission: true,
    wrongPeriodDrafts: () => ({}),
  },
)

const emit = defineEmits<{
  saved: [reading: ReadingResponse]
  'open-history': [readingId: string, label: string]
  'draft-change': [payload: { meterId: string; value: string; delta: string | null }]
  'wrong-period': [
    payload: {
      meterId: string
      targetPeriodCode: string | null
      draftValue: string
      billPreviousValue: string
      billPreviousTouched: boolean
    },
  ]
}>()

const session = useSessionStore()
const { canSubmitAnyMeter } = useRole()
const rowStates = reactive<Record<string, RowState>>({})
const rowInputRefs = new Map<string, HTMLInputElement>()
const batchSubmitting = ref(false)
let isUnmounted = false

onBeforeUnmount(() => {
  isUnmounted = true
  rowInputRefs.clear()
})

function setRowInputRef(meterId: string, el: HTMLInputElement | null) {
  if (el) rowInputRefs.set(meterId, el)
  else rowInputRefs.delete(meterId)
}

function getFormCtx(meter: DashboardMeter) {
  return resolveResidentFormContext(
    meter as unknown as NextSubmissionMeterLike,
    props.useNextSubmission,
  )
}

function getEffectiveReading(meter: DashboardMeter): ReadingSummary | null {
  return (getFormCtx(meter).reading as ReadingSummary | null) ?? null
}

function ensureRowState(meter: DashboardMeter): RowState {
  const ctx = getFormCtx(meter)
  const reading = (ctx.reading as ReadingSummary | null) ?? null
  const preserved = props.wrongPeriodDrafts[meter.meter_id]
  if (!rowStates[meter.meter_id]) {
    rowStates[meter.meter_id] = {
      input: preserved ? preserved.value : reading?.value || '',
      billPreviousInput: preserved?.billPreviousTouched
        ? preserved.billPreviousValue
        : ctx.initialBillPreviousValue,
      billPreviousTouched: Boolean(preserved?.billPreviousTouched),
      billPreviousError: '',
      pendingBillPreviousPatch: null,
      submitting: false,
      flow: createAnomalyFlowState(),
      finalConfirmPending: null,
    }
  }
  return rowStates[meter.meter_id]
}

let prevContextKey = ''

watch(
  () => [props.meters, props.periodCode, props.useNextSubmission, session.actingUserId] as const,
  ([meters, pCode, useNext, userId]) => {
    const contextKey = `${pCode}|${useNext}|${userId || ''}|${meters.map((m) => m.meter_id).join(',')}`
    const contextChanged = contextKey !== prevContextKey
    prevContextKey = contextKey

    const activeIds = new Set(meters.map((m) => m.meter_id))
    for (const id of Object.keys(rowStates)) {
      if (!activeIds.has(id)) delete rowStates[id]
    }
    for (const m of meters) {
      const ctx = getFormCtx(m)
      const reading = (ctx.reading as ReadingSummary | null) ?? null
      const preserved = props.wrongPeriodDrafts[m.meter_id]
      const existing = rowStates[m.meter_id]

      if (!existing || contextChanged) {
        rowStates[m.meter_id] = {
          input: preserved ? preserved.value : reading?.value || '',
          billPreviousInput: preserved?.billPreviousTouched
            ? preserved.billPreviousValue
            : ctx.initialBillPreviousValue,
          billPreviousTouched: Boolean(preserved?.billPreviousTouched),
          billPreviousError: '',
          pendingBillPreviousPatch: null,
          submitting: false,
          flow: createAnomalyFlowState(),
          finalConfirmPending: null,
        }
      } else if (preserved) {
        existing.input = preserved.value
        if (preserved.billPreviousTouched) {
          existing.billPreviousInput = preserved.billPreviousValue
          existing.billPreviousTouched = true
        }
      } else if (!isRowDirty(m)) {
        existing.input = reading?.value || ''
        if (!existing.billPreviousTouched) {
          existing.billPreviousInput = ctx.initialBillPreviousValue
        }
      }
    }
  },
  { immediate: true },
)

function unitLabel(unit: string): string {
  const key = `units.${unit}`
  const tr = session.t(key)
  if (tr && tr !== key) return tr
  return unit === 'm3' ? 'm³' : unit
}

function resourceLabel(meter: DashboardMeter): string {
  switch (meter.resource_type as string) {
    case 'COLD_WATER':
      return session.t('readings.meterCard.coldWater')
    case 'HOT_WATER':
      return session.t('readings.meterCard.hotWater')
    case 'ELECTRICITY':
      return session.t('readings.meterCard.electricity')
    case 'HEAT':
    case 'HEATING':
      return session.t('readings.meterCard.thermalEnergy')
    case 'GAS':
      return session.t('resources.GAS')
    default: {
      const key = `resources.${meter.resource_type}`
      const tr = session.t(key)
      return tr && tr !== key ? tr : meter.resource_type
    }
  }
}

function isRowDisabled(meter: DashboardMeter): boolean {
  if (!props.canSubmit) return true
  const ctx = getFormCtx(meter)
  const reading = getEffectiveReading(meter)
  const lockedByBoard = reading?.source === 'ADMIN_OVERRIDE' && !canSubmitAnyMeter.value
  if (props.useNextSubmission) {
    return !ctx.hasForm || lockedByBoard
  }
  if (props.periodStatus === 'LOCKED') return true
  if (props.periodStatus !== 'OPEN_FOR_RESIDENTS' && !canSubmitAnyMeter.value) return true
  return lockedByBoard
}

function rowLiveDelta(meter: DashboardMeter): string | null {
  const st = ensureRowState(meter)
  const ctx = getFormCtx(meter)
  const reading = getEffectiveReading(meter)
  if (isRowDisabled(meter) && reading?.previous_origin === 'START') return null
  const normalized = normalizeMeterInput(st.input)
  if (ctx.needsStart) {
    const billPrev = normalizeMeterInput(st.billPreviousInput)
    if (normalized !== null && billPrev !== null) {
      return subtractMeterValues(normalized, billPrev)
    }
    return null
  }
  if (normalized !== null && ctx.previousValue !== null) {
    return subtractMeterValues(normalized, ctx.previousValue)
  }
  if (reading?.previous_origin === 'START') return null
  return reading?.consumption_delta || null
}

function isRowDirty(meter: DashboardMeter): boolean {
  if (isRowDisabled(meter)) return false
  const st = ensureRowState(meter)
  const normalized = normalizeMeterInput(st.input)
  if (normalized === null) return false
  const reading = getEffectiveReading(meter)
  return !reading || reading.value !== normalized
}

const dirtyMeters = computed(() => props.meters.filter((m) => isRowDirty(m)))

const hasWaterMeters = computed(() =>
  props.meters.some(
    (m) => (m.resource_type === 'COLD_WATER' || m.resource_type === 'HOT_WATER') && m.unit === 'm3',
  ),
)

const hasElectricityMeters = computed(() =>
  props.meters.some((m) => m.resource_type === 'ELECTRICITY' && m.unit === 'kWh'),
)

const totalColdWaterM3 = computed(() => {
  const deltas = props.meters
    .filter((m) => m.resource_type === 'COLD_WATER' && m.unit === 'm3')
    .map((m) => rowLiveDelta(m))
    .filter((d): d is string => Boolean(d) && !d!.startsWith('-'))
  return sumMeterValues(deltas)
})

const totalHotWaterM3 = computed(() => {
  const deltas = props.meters
    .filter((m) => m.resource_type === 'HOT_WATER' && m.unit === 'm3')
    .map((m) => rowLiveDelta(m))
    .filter((d): d is string => Boolean(d) && !d!.startsWith('-'))
  return sumMeterValues(deltas)
})

const totalCombinedWaterM3 = computed(() =>
  sumMeterValues([totalColdWaterM3.value, totalHotWaterM3.value]),
)

const totalElectricityKwh = computed(() => {
  const deltas = props.meters
    .filter((m) => m.resource_type === 'ELECTRICITY' && m.unit === 'kWh')
    .map((m) => rowLiveDelta(m))
    .filter((d): d is string => Boolean(d) && !d!.startsWith('-'))
  return sumMeterValues(deltas)
})

function rowStatus(meter: DashboardMeter): string {
  const reading = getEffectiveReading(meter)
  if (!reading) return 'MISSING'
  if (reading.is_anomaly_confirmed) return 'ANOMALY_CONFIRMED'
  if (reading.source === 'ADMIN_OVERRIDE') return 'ADMIN_OVERRIDE'
  if (reading.source === 'AUTO_ESTIMATED') return 'AUTO_ESTIMATED'
  return 'SUBMITTED'
}

function rowErrorText(meter: DashboardMeter): string {
  const st = ensureRowState(meter)
  if (!st.flow.fieldError) return ''
  if (st.flow.fieldError === 'VALIDATION_ERROR') {
    return localizeError('VALIDATION_ERROR', {}, session.lang)
  }
  const ctx = getFormCtx(meter)
  const apiErr = asApiErrorLike(st.flow.apiError)
  return localizeError(
    st.flow.fieldError,
    {
      ...(apiErr.payload ?? {}),
      ...(ctx.previousValue ? { previous_value: `${ctx.previousValue} ${unitLabel(meter.unit)}` } : {}),
    },
    session.lang,
  )
}

function handleRowInput(meter: DashboardMeter, event: Event) {
  const st = ensureRowState(meter)
  const val = (event.target as HTMLInputElement | null)?.value ?? ''
  st.input = val
  if (st.flow.anomaly || st.flow.fieldError) {
    st.flow = resetAnomalyOnEdit(st.flow)
  }
  st.pendingBillPreviousPatch = null
  st.finalConfirmPending = null
  emit('draft-change', {
    meterId: meter.meter_id,
    value: val,
    delta: rowLiveDelta(meter),
  })
}

function handleBillPrevInput(meter: DashboardMeter, event: Event) {
  const st = ensureRowState(meter)
  st.billPreviousInput = (event.target as HTMLInputElement | null)?.value ?? ''
  st.billPreviousTouched = true
  st.billPreviousError = ''
  st.pendingBillPreviousPatch = null
  if (st.flow.anomaly || st.flow.fieldError) {
    st.flow = resetAnomalyOnEdit(st.flow)
  }
  emit('draft-change', {
    meterId: meter.meter_id,
    value: st.input,
    delta: rowLiveDelta(meter),
  })
}

function applyZeroConsumption(meter: DashboardMeter) {
  const ctx = getFormCtx(meter)
  if (isRowDisabled(meter) || ctx.needsStart || ctx.previousValue === null) return
  const st = ensureRowState(meter)
  st.input = ctx.previousValue
  st.flow = resetAnomalyOnEdit(st.flow)
  emit('draft-change', {
    meterId: meter.meter_id,
    value: st.input,
    delta: rowLiveDelta(meter),
  })
}

let lastWrongPeriod = false

async function performRowSubmit(
  meter: DashboardMeter,
  value: string,
  confirmationLevel: number,
  billPatch: BillPreviousPatch | null,
): Promise<boolean> {
  lastWrongPeriod = false
  const st = ensureRowState(meter)
  const ctx = getFormCtx(meter)
  const targetPeriod = ctx.periodCode || props.periodCode
  st.submitting = true
  try {
    const payload: ReadingSubmitRequest = {
      meter_id: meter.meter_id,
      period_code: targetPeriod,
      value,
      confirmation_level: confirmationLevel,
      reason: null,
    }
    if (ctx.needsStart && billPatch?.include) {
      payload.previous_value = billPatch.value ?? null
    }
    const saved = await submitReading(payload)
    if (isUnmounted) return false
    st.flow = createAnomalyFlowState()
    st.finalConfirmPending = null
    st.pendingBillPreviousPatch = null
    st.billPreviousError = ''
    st.billPreviousTouched = false
    st.input = saved.value
    emit('saved', saved)
    return true
  } catch (err) {
    if (isUnmounted) return false
    const apiErr = asApiErrorLike(err)
    if (apiErr.errorCode === 'WRONG_PERIOD') {
      lastWrongPeriod = true
      st.flow = createAnomalyFlowState()
      st.finalConfirmPending = null
      st.pendingBillPreviousPatch = null
      emit('wrong-period', {
        meterId: meter.meter_id,
        targetPeriodCode:
          typeof apiErr.payload?.target_period_code === 'string'
            ? apiErr.payload.target_period_code
            : null,
        draftValue: st.input,
        billPreviousValue: st.billPreviousInput,
        billPreviousTouched: st.billPreviousTouched,
      })
      return false
    }
    if (apiErr.errorCode === 'VALIDATION_ERROR') {
      const errs: ValidationErrorItem[] = Array.isArray(apiErr.fieldErrors)
        ? apiErr.fieldErrors
        : Array.isArray(apiErr.payload?.errors)
          ? apiErr.payload.errors
          : []
      const fields = new Set(
        errs.map((e) => (Array.isArray(e?.loc) ? String(e.loc[e.loc.length - 1] ?? '') : '')),
      )
      st.pendingBillPreviousPatch = null
      if (fields.has('previous_value')) {
        st.billPreviousError = 'invalid_number'
        if (!fields.has('value')) return false
      }
      st.flow = {
        ...createAnomalyFlowState(),
        fieldError: fields.has('value') ? 'invalid_number' : 'VALIDATION_ERROR',
      }
      return false
    }
    st.flow = transitionOnReadingError(st.flow, err)
    if (!st.flow.anomaly) st.pendingBillPreviousPatch = null
    return false
  } finally {
    if (!isUnmounted) st.submitting = false
  }
}

async function submitRow(meter: DashboardMeter, level = 0): Promise<boolean> {
  if (isUnmounted) return false
  const st = ensureRowState(meter)
  if (st.submitting || isRowDisabled(meter)) return false
  const ctx = getFormCtx(meter)

  const prep = prepareReadingSubmission(st.flow, st.input, level)
  st.flow = prep.nextState
  if (!prep.ok || prep.value === undefined || prep.confirmationLevel === undefined) {
    st.pendingBillPreviousPatch = null
    return false
  }

  let billPatch = st.pendingBillPreviousPatch
  if (prep.confirmationLevel === 0 || !billPatch) {
    const resolved = resolveStartPreviousValueSubmission({
      needsStart: ctx.needsStart,
      rawInput: st.billPreviousInput,
      initialValue: ctx.initialBillPreviousValue,
      hasPrefilled: ctx.hasPrefilledBillPrevious,
      touched: st.billPreviousTouched,
    })
    if (!resolved.ok) {
      st.billPreviousError = resolved.errorCode || 'invalid_number'
      st.pendingBillPreviousPatch = null
      return false
    }
    st.billPreviousError = ''
    billPatch = resolved
    st.pendingBillPreviousPatch = resolved
  }

  if (props.useNextSubmission && ctx.isFinal && level === 0) {
    st.finalConfirmPending = {
      value: prep.value,
      confirmationLevel: prep.confirmationLevel,
      billPreviousPatch: billPatch,
    }
    return false
  }

  return performRowSubmit(meter, prep.value, prep.confirmationLevel, billPatch)
}

async function handleRowEnter(meter: DashboardMeter, idx: number) {
  const ok = await submitRow(meter, 0)
  if (!ok) return
  for (let i = idx + 1; i < props.meters.length; i += 1) {
    const candidate = props.meters[i]
    if (!isRowDisabled(candidate)) {
      const el = rowInputRefs.get(candidate.meter_id)
      if (el) {
        el.focus()
        el.select()
        break
      }
    }
  }
}

async function submitDirtyMeters() {
  if (batchSubmitting.value || dirtyMeters.value.length === 0) return
  batchSubmitting.value = true
  try {
    for (const meter of [...dirtyMeters.value]) {
      if (isUnmounted) break
      const ok = await submitRow(meter, 0)
      if (isUnmounted) break
      if (!ok) {
        const st = rowStates[meter.meter_id]
        if (lastWrongPeriod || st?.flow.anomaly || st?.finalConfirmPending) {
          break
        }
      }
    }
  } finally {
    if (!isUnmounted) batchSubmitting.value = false
  }
}

const activeAnomalyMeter = computed(
  () => props.meters.find((m) => Boolean(rowStates[m.meter_id]?.flow.anomaly)) || null,
)
const activeFinalMeter = computed(
  () => props.meters.find((m) => Boolean(rowStates[m.meter_id]?.finalConfirmPending)) || null,
)

const activeFinalMonths = computed(() => {
  const m = activeFinalMeter.value
  if (!m) return { prevMonth: '', nextMonth: '' }
  const code = getFormCtx(m).periodCode || props.periodCode
  return code ? getFinalWarningMonths(code, session.lang) : { prevMonth: '', nextMonth: '' }
})

async function confirmFinalRow() {
  const m = activeFinalMeter.value
  if (!m) return
  const st = ensureRowState(m)
  if (!st.finalConfirmPending || st.submitting) return
  const pending = st.finalConfirmPending
  st.finalConfirmPending = null
  await performRowSubmit(m, pending.value, pending.confirmationLevel, pending.billPreviousPatch)
}

function cancelFinalRow() {
  const m = activeFinalMeter.value
  if (!m) return
  const st = ensureRowState(m)
  st.finalConfirmPending = null
  st.pendingBillPreviousPatch = null
}

defineExpose({
  submitDirtyMeters,
  dirtyCount: computed(() => dirtyMeters.value.length),
})
</script>

<template>
  <div
    class="bg-surface-container-lowest rounded-[var(--radius-card)] border border-outline-variant/45 shadow-card overflow-hidden"
    data-testid="readings-compact-table"
  >
    <!-- Table Toolbar -->
    <div class="px-4 py-3 bg-surface-container-low border-b border-outline-variant/40 flex flex-wrap items-center justify-between gap-3">
      <p class="text-xs text-on-surface-variant">
        {{ session.t('readings.tableNoDraftsHint') }}
      </p>
      <div class="flex items-center gap-2">
        <BaseButton
          v-if="canSubmit && dirtyMeters.length > 0"
          data-testid="table-submit-dirty-btn"
          variant="primary"
          size="sm"
          :loading="batchSubmitting"
          @click="submitDirtyMeters"
        >
          {{ session.t('readings.tableSubmitDrafts', { count: dirtyMeters.length }) }}
        </BaseButton>
      </div>
    </div>

    <div class="overflow-x-auto">
      <table class="w-full border-collapse text-left">
        <thead>
          <tr class="bg-surface-container-low/70 border-b border-outline-variant/45 text-[11px] uppercase tracking-wider font-semibold text-on-surface-variant">
            <th class="py-2.5 px-3 whitespace-nowrap">{{ session.t('readings.tableColStatus') }}</th>
            <th class="py-2.5 px-3 whitespace-nowrap">{{ session.t('readings.tableColMeter') }}</th>
            <th class="py-2.5 px-3 whitespace-nowrap">{{ session.t('readings.tableColLocation') }}</th>
            <th class="py-2.5 px-3 whitespace-nowrap">{{ session.t('readings.tableColTarget') }}</th>
            <th class="py-2.5 px-3 whitespace-nowrap">{{ session.t('readings.tableColPrevious') }}</th>
            <th class="py-2.5 px-3 whitespace-nowrap">{{ session.t('readings.tableColAvg') }}</th>
            <th class="py-2.5 px-3 whitespace-nowrap">{{ session.t('readings.tableColReading') }}</th>
            <th class="py-2.5 px-3 whitespace-nowrap">{{ session.t('readings.tableColDelta') }}</th>
            <th class="py-2.5 px-3 whitespace-nowrap text-right">{{ session.t('readings.tableColActions') }}</th>
          </tr>
        </thead>

        <tbody class="divide-y divide-outline-variant/30 text-xs">
          <template v-for="(meter, idx) in meters" :key="meter.meter_id">
            <tr class="hover:bg-surface-container-low/40 transition-colors">
              <!-- Status -->
              <td class="py-2.5 px-3 align-middle">
                <StatusChip :status="rowStatus(meter)" />
              </td>

              <!-- Meter & Serial -->
              <td class="py-2.5 px-3 align-middle">
                <div class="font-semibold text-on-surface">{{ resourceLabel(meter) }}</div>
                <div v-if="meter.serial_number" class="font-mono text-[11px] text-on-surface-variant">
                  #{{ meter.serial_number }}
                </div>
              </td>

              <!-- Location -->
              <td class="py-2.5 px-3 align-middle text-on-surface-variant">
                {{ meter.location_label || '—' }}
              </td>

              <!-- Target -->
              <td class="py-2.5 px-3 align-middle">
                <div class="text-on-surface font-medium whitespace-nowrap">
                  {{ formatPeriodLabel(getFormCtx(meter).periodCode || periodCode, session.lang) }}
                </div>
                <div class="flex items-center gap-1.5 mt-0.5">
                  <span
                    v-if="getFormCtx(meter).dueDate"
                    class="text-[11px] text-on-surface-variant whitespace-nowrap"
                  >
                    {{ formatDate(getFormCtx(meter).dueDate, session.lang) }}
                  </span>
                  <span
                    v-if="useNextSubmission && getFormCtx(meter).isFinal"
                    class="px-1.5 py-0.5 rounded bg-[var(--color-warning-container)] text-[var(--color-on-warning-container)] border border-[var(--color-warning-border)] text-[10px] font-bold uppercase whitespace-nowrap"
                  >
                    {{ session.t('readings.meterCard.lateFinalBadge') }}
                  </span>
                </div>
              </td>

              <!-- Previous -->
              <td class="py-2.5 px-3 align-middle font-mono tabular-nums text-on-surface whitespace-nowrap">
                {{
                  getFormCtx(meter).previousValue !== null
                    ? `${getFormCtx(meter).previousValue} ${unitLabel(meter.unit)}`
                    : '—'
                }}
              </td>

              <!-- 3-mo Avg -->
              <td class="py-2.5 px-3 align-middle font-mono tabular-nums text-on-surface-variant whitespace-nowrap">
                {{
                  getFormCtx(meter).averageDelta !== null
                    ? `${getFormCtx(meter).averageDelta} ${unitLabel(meter.unit)}`
                    : '—'
                }}
              </td>

              <!-- Input -->
              <td class="py-2.5 px-3 align-middle min-w-[170px]">
                <div class="relative">
                  <input
                    :ref="(el) => setRowInputRef(meter.meter_id, el as HTMLInputElement | null)"
                    data-testid="table-meter-input"
                    type="text"
                    inputmode="decimal"
                    :value="ensureRowState(meter).input"
                    :disabled="isRowDisabled(meter) || ensureRowState(meter).submitting"
                    :placeholder="
                      getFormCtx(meter).needsStart
                        ? getEffectiveReading(meter)?.value || '0.000'
                        : getFormCtx(meter).previousValue || '0.000'
                    "
                    class="w-full h-9 px-2.5 pr-11 rounded-[var(--radius-control)] border bg-surface-container-lowest font-mono tabular-nums text-sm font-semibold text-on-surface focus:outline-none focus:ring-2 focus:ring-primary disabled:opacity-60 disabled:bg-surface-container"
                    :class="
                      rowErrorText(meter)
                        ? 'border-error focus:ring-error'
                        : isRowDirty(meter)
                          ? 'border-[var(--color-warning)]'
                          : 'border-outline-variant'
                    "
                    @input="(e) => handleRowInput(meter, e)"
                    @keydown.enter.prevent="handleRowEnter(meter, idx)"
                  />
                  <span class="absolute right-2.5 inset-y-0 flex items-center text-[11px] text-on-surface-variant pointer-events-none">
                    {{ unitLabel(meter.unit) }}
                  </span>
                </div>
                <p v-if="rowErrorText(meter)" role="alert" class="text-[11px] text-error font-semibold mt-1">
                  {{ rowErrorText(meter) }}
                </p>
              </td>

              <!-- Live Delta -->
              <td class="py-2.5 px-3 align-middle whitespace-nowrap">
                <span
                  v-if="rowLiveDelta(meter) !== null"
                  class="inline-flex items-center px-2 py-0.5 rounded-full font-mono tabular-nums text-[11px] font-bold"
                  :class="
                    rowLiveDelta(meter)!.startsWith('-')
                      ? 'bg-error-container text-on-error-container'
                      : 'bg-[var(--color-success-container)] text-[var(--color-on-success-container)]'
                  "
                >
                  {{ formatSignedDelta(rowLiveDelta(meter)!) }} {{ unitLabel(meter.unit) }}
                </span>
                <span v-else class="text-on-surface-variant font-mono">—</span>
              </td>

              <!-- Actions -->
              <td class="py-2.5 px-3 align-middle text-right whitespace-nowrap">
                <div class="inline-flex items-center gap-1.5">
                  <button
                    v-if="!isRowDisabled(meter) && !getFormCtx(meter).needsStart && getFormCtx(meter).previousValue !== null"
                    type="button"
                    class="h-8 px-2 rounded-[var(--radius-control)] border border-outline-variant/60 bg-surface-container-lowest text-on-surface-variant hover:text-on-surface hover:bg-surface-container-low text-xs font-semibold cursor-pointer"
                    :title="
                      session.t('readings.meterCard.sameAsPreviousTooltip', {
                        value: getFormCtx(meter).previousValue || '',
                        unit: unitLabel(meter.unit),
                      })
                    "
                    @click="applyZeroConsumption(meter)"
                  >
                    {{ session.t('readings.tableSameZero') }}
                  </button>

                  <BaseButton
                    v-if="!isRowDisabled(meter)"
                    data-testid="table-save-btn"
                    variant="primary"
                    size="sm"
                    :loading="ensureRowState(meter).submitting"
                    @click="submitRow(meter, 0)"
                  >
                    {{ isRowDirty(meter) || !getEffectiveReading(meter) ? session.t('readings.tableSave') : session.t('readings.tableSaved') }}
                  </BaseButton>

                  <button
                    v-if="getEffectiveReading(meter)?.reading_id || meter.reading?.reading_id"
                    type="button"
                    class="h-8 px-2.5 rounded-[var(--radius-control)] border border-outline-variant/60 bg-surface-container-lowest text-on-surface hover:bg-surface-container-low text-xs font-semibold cursor-pointer"
                    @click="
                      emit(
                        'open-history',
                        getEffectiveReading(meter)?.reading_id || meter.reading?.reading_id || '',
                        meter.location_label ? `${resourceLabel(meter)} (${meter.location_label})` : resourceLabel(meter),
                      )
                    "
                  >
                    {{ session.t('readings.tableLog') }}
                  </button>
                </div>
              </td>
            </tr>

            <!-- Inline #038 Sub-row for meters needing a starting baseline -->
            <tr
              v-if="getFormCtx(meter).needsStart && !isRowDisabled(meter)"
              class="bg-surface-container-low/55"
            >
              <td colspan="9" class="py-2 px-4 pl-10">
                <div class="flex flex-wrap items-center gap-3 text-xs">
                  <span class="px-2 py-0.5 rounded-full bg-[var(--color-warning-container)] text-[var(--color-on-warning-container)] border border-[var(--color-warning-border)] font-semibold text-[11px]">
                    {{ session.t('readings.meterCard.lastBillReadingLabel') }} ({{ session.t('readings.meterCard.optionalTag') }})
                  </span>
                  <input
                    data-testid="table-bill-previous-input"
                    type="text"
                    inputmode="decimal"
                    :value="ensureRowState(meter).billPreviousInput"
                    :placeholder="session.t('readings.meterCard.lastBillReadingPlaceholder')"
                    class="w-44 h-8 px-2.5 rounded-[var(--radius-control)] border bg-surface-container-lowest font-mono text-xs text-on-surface focus:outline-none focus:ring-2 focus:ring-primary"
                    :class="ensureRowState(meter).billPreviousError ? 'border-error' : 'border-outline-variant'"
                    @input="(e) => handleBillPrevInput(meter, e)"
                    @keydown.enter.prevent="submitRow(meter, 0)"
                  />
                  <span class="text-[11px] text-on-surface-variant">
                    {{ session.t('readings.meterCard.lastBillReadingHelp') }}
                  </span>
                </div>
              </td>
            </tr>
          </template>
        </tbody>

        <tfoot>
          <tr class="bg-surface-container-low border-t-2 border-outline-variant/60 text-xs font-semibold">
            <td colspan="7" class="py-3 px-3 text-right text-on-surface-variant">
              {{ session.t('readings.tableTotalsLabel') }}
              <template v-if="hasWaterMeters">
                <span class="ml-2 text-on-surface font-mono">
                  {{ session.t('readings.totalColdWater') }}: {{ totalColdWaterM3 }} m³ ·
                  {{ session.t('readings.totalHotWater') }}: {{ totalHotWaterM3 }} m³
                </span>
              </template>
            </td>
            <td colspan="2" class="py-3 px-3 font-mono tabular-nums text-on-surface whitespace-nowrap">
              <span v-if="hasWaterMeters">
                {{ totalCombinedWaterM3 }} m³
              </span>
              <span v-if="hasWaterMeters && hasElectricityMeters" class="mx-2 text-outline-variant">|</span>
              <span v-if="hasElectricityMeters">
                {{ totalElectricityKwh }} kWh
              </span>
            </td>
          </tr>
        </tfoot>
      </table>
    </div>

    <!-- Late Final Confirmation Modal for Table Mode -->
    <BaseModal
      :open="Boolean(activeFinalMeter)"
      :title="session.t('readings.meterCard.finalWarningTitle')"
      :subtitle="activeFinalMeter ? resourceLabel(activeFinalMeter) : ''"
      max-width="max-w-md"
      @close="cancelFinalRow"
    >
      <div v-if="activeFinalMeter" class="space-y-3">
        <p class="text-sm text-on-surface leading-relaxed">
          {{ session.t('readings.meterCard.finalWarningBody', activeFinalMonths) }}
        </p>
        <div class="p-3 rounded-xl bg-surface-container-low border border-outline-variant/40 flex items-center justify-between text-xs">
          <span class="text-on-surface-variant">{{ session.t('readings.meterCard.newReading') }}</span>
          <strong class="font-mono text-sm text-on-surface">
            {{ ensureRowState(activeFinalMeter).finalConfirmPending?.value }}
            {{ unitLabel(activeFinalMeter.unit) }}
          </strong>
        </div>
      </div>
      <template #footer>
        <BaseButton variant="secondary" @click="cancelFinalRow">
          {{ session.t('common.cancel') }}
        </BaseButton>
        <BaseButton
          variant="primary"
          :loading="activeFinalMeter ? ensureRowState(activeFinalMeter).submitting : false"
          @click="confirmFinalRow"
        >
          {{ session.t('readings.meterCard.finalConfirmBtn', activeFinalMonths) }}
        </BaseButton>
      </template>
    </BaseModal>

    <!-- 2-Step Anomaly Confirmation Modal for Table Mode -->
    <MeterCardAnomalyModal
      :anomaly="activeAnomalyMeter ? ensureRowState(activeAnomalyMeter).flow.anomaly : null"
      :pending-value="activeAnomalyMeter ? ensureRowState(activeAnomalyMeter).flow.pendingValue || '' : ''"
      :unit="activeAnomalyMeter?.unit || 'm3'"
      :meter-label="activeAnomalyMeter ? resourceLabel(activeAnomalyMeter) : ''"
      :submitting="activeAnomalyMeter ? ensureRowState(activeAnomalyMeter).submitting : false"
      @confirm="(step) => activeAnomalyMeter && submitRow(activeAnomalyMeter, step)"
      @cancel="
        activeAnomalyMeter &&
        (ensureRowState(activeAnomalyMeter).flow = resetAnomalyOnEdit(
          ensureRowState(activeAnomalyMeter).flow,
        ))
      "
    />
  </div>
</template>
