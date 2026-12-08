<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import type {
  ApartmentReadingsResponse,
  DashboardMeter,
  DashboardResponse,
  PeriodDTO,
  ReadingResponse,
} from '@/api/schema.js'
import { asApiErrorLike } from '@/api/client.js'
import { getApartmentReadings, getMyDashboard, listPeriods } from '@/api/endpoints/meters.js'
import { useSessionStore } from '@/stores/session.js'
import { useRole } from '@/composables/useRole.js'
import { useApartmentConsumption } from '@/composables/useApartmentConsumption.js'
import {
  compareMeterValues,
  formatSignedDelta,
  normalizeMeterInput,
  subtractMeterValues,
  sumMeterValues,
} from '@/utils/meterValue.js'
import { formatDate, formatMonthName, formatPeriodLabel } from '@/utils/dates.js'
import { objectName } from '@/utils/objectName.js'
import MeterCard from './components/MeterCard.vue'
import MeterInlineInspector from './components/MeterInlineInspector.vue'
import ReadingsCompactTable from './components/ReadingsCompactTable.vue'
import ReadingHistoryModal from './components/ReadingHistoryModal.vue'
import ConsumptionChart from '@/components/domain/ConsumptionChart.vue'
import BaseButton from '@/components/base/BaseButton.vue'
import BaseSkeleton from '@/components/base/BaseSkeleton.vue'
import BaseEmptyState from '@/components/base/BaseEmptyState.vue'
import ErrorCard from '@/components/domain/ErrorCard.vue'
import StatusChip from '@/components/domain/StatusChip.vue'

type ViewMode = 'split' | 'table'
type SplitQueueFilter = 'ALL' | 'PENDING' | 'SUBMITTED'

interface WrongPeriodDraftEntry {
  value: string
  billPreviousValue: string
  billPreviousTouched: boolean
}

const VIEW_MODE_STORAGE_KEY = 'kortermaja_readings_view_mode'

function readStoredViewMode(): ViewMode {
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      const saved = window.localStorage.getItem(VIEW_MODE_STORAGE_KEY)
      if (saved === 'split' || saved === 'table') return saved
    }
  } catch {
    // Ignore storage read errors
  }
  return 'split'
}

const route = useRoute()
const router = useRouter()
const session = useSessionStore()
const { canViewMatrix } = useRole()

const viewMode = ref<ViewMode>(readStoredViewMode())
const splitFilter = ref<SplitQueueFilter>('ALL')
const selectedMeterId = ref('')
const tableChartVisible = ref(true)

function setViewMode(mode: ViewMode) {
  viewMode.value = mode
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      window.localStorage.setItem(VIEW_MODE_STORAGE_KEY, mode)
    }
  } catch {
    // Ignore storage write errors
  }
}

const periodCode = ref(typeof route.query?.period === 'string' ? route.query.period : '')
const periodsList = ref<PeriodDTO[]>([])
const periods = computed(() =>
  periodsList.value.length > 0
    ? periodsList.value.map((p) => p.period_code)
    : ['2026-11', '2026-10', '2026-09', '2026-08', '2026-07'],
)

const dashboard = ref<DashboardResponse | null>(null)
const loading = ref(true)
const error = ref<unknown>(null)

const apartmentReadings = ref<ApartmentReadingsResponse | null>(null)
const apartmentReadingsLoading = ref(false)

// Track live draft deltas & unsaved values per meter_id
const draftDeltas = ref<Record<string, string | null>>({})
const draftValues = ref<Record<string, string>>({})
const wrongPeriodDrafts = ref<Record<string, WrongPeriodDraftEntry>>({})
const selectedMeterCardRef = ref<InstanceType<typeof MeterCard> | null>(null)
const compactTableRef = ref<InstanceType<typeof ReadingsCompactTable> | null>(null)
const submitBannerMessage = ref('')
const wrongPeriodBanner = ref('')
const batchSubmitting = ref(false)

// History modal state
const historyReadingId = ref('')
const historyTitle = ref('')

let loadDashboardSeq = 0
let dashboardAbort: AbortController | null = null
let readingsAbort: AbortController | null = null
let readingsSeq = 0

function isAbortError(err: unknown): boolean {
  return asApiErrorLike(err).errorCode === 'REQUEST_ABORTED'
}

async function loadApartmentReadings(aptId: string) {
  if (readingsAbort) readingsAbort.abort()
  if (!aptId) {
    apartmentReadings.value = null
    return
  }
  const seq = ++readingsSeq
  readingsAbort = new AbortController()
  apartmentReadingsLoading.value = true
  try {
    const res = await getApartmentReadings(aptId, { signal: readingsAbort.signal })
    if (seq === readingsSeq) {
      apartmentReadings.value = res
    }
  } catch (err) {
    if (isAbortError(err) || seq !== readingsSeq) return
    apartmentReadings.value = null
  } finally {
    if (seq === readingsSeq) {
      apartmentReadingsLoading.value = false
    }
  }
}

let appliedInitialQueryPeriod = false

async function loadDashboard({ quiet = false }: { quiet?: boolean } = {}) {
  if (!session.actingUserId) return
  if (dashboardAbort) dashboardAbort.abort()
  dashboardAbort = new AbortController()
  const signal = dashboardAbort.signal
  const seq = ++loadDashboardSeq

  if (!quiet) {
    loading.value = true
    submitBannerMessage.value = ''
    wrongPeriodBanner.value = ''
  }
  error.value = null

  try {
    if (!periodsList.value.length || quiet) {
      const pList = await listPeriods({ signal }).catch(() => [] as PeriodDTO[])
      if (seq !== loadDashboardSeq) return
      if (Array.isArray(pList) && pList.length > 0) {
        periodsList.value = pList
      }
    }
    if (
      !appliedInitialQueryPeriod &&
      typeof route.query?.period === 'string' &&
      periods.value.includes(route.query.period)
    ) {
      periodCode.value = route.query.period
    } else if (periodCode.value && !periods.value.includes(periodCode.value)) {
      periodCode.value = ''
    }
    appliedInitialQueryPeriod = true
    const res = await getMyDashboard(periodCode.value || null, { signal })
    if (seq !== loadDashboardSeq) return
    dashboard.value = res
    if (!periodCode.value && res.period?.period_code) {
      periodCode.value = res.period.period_code
    }
    if (!quiet) {
      draftDeltas.value = {}
      draftValues.value = {}
    }
    const firstApartment = res.apartments?.[0]
    if (firstApartment) {
      const exists = res.apartments.some((a) => a.apartment_id === session.selectedApartmentId)
      if (!exists) {
        session.selectApartment(firstApartment.apartment_id)
      }
    }
  } catch (err) {
    if (isAbortError(err) || seq !== loadDashboardSeq) return
    error.value = err
  } finally {
    if (seq === loadDashboardSeq) {
      loading.value = false
    }
  }
}

onMounted(() => loadDashboard())

watch(
  () => [session.actingUserId, session.sessionRevision],
  () => {
    wrongPeriodDrafts.value = {}
    wrongPeriodBanner.value = ''
    draftDeltas.value = {}
    draftValues.value = {}
    dashboard.value = null
    apartmentReadings.value = null
    resetConsumption()
    loadDashboard()
  },
)

watch(
  () => route.query?.period,
  (nextQueryPeriod) => {
    if (
      typeof nextQueryPeriod === 'string' &&
      periods.value.includes(nextQueryPeriod) &&
      nextQueryPeriod !== periodCode.value
    ) {
      periodCode.value = nextQueryPeriod
    }
  },
)

watch(
  () => periodCode.value,
  (newCode, oldCode) => {
    if (newCode === oldCode) return
    if (!oldCode && dashboard.value?.period?.period_code === newCode) return
    loadDashboard()
  },
)

const apartments = computed(() => dashboard.value?.apartments || [])

const activeApartment = computed(() => {
  if (!apartments.value.length) return null
  return (
    apartments.value.find((a) => a.apartment_id === session.selectedApartmentId) ||
    apartments.value[0] ||
    null
  )
})

const {
  data: consumptionData,
  loading: consumptionLoading,
  error: consumptionError,
  load: loadConsumption,
  reset: resetConsumption,
} = useApartmentConsumption()

watch(
  () => activeApartment.value?.apartment_id,
  (aptId, prevAptId) => {
    if (aptId !== prevAptId) {
      draftDeltas.value = {}
      draftValues.value = {}
      selectedMeterId.value = ''
    }
    if (!aptId) {
      resetConsumption()
      apartmentReadings.value = null
      return
    }
    loadConsumption(aptId, 12)
    loadApartmentReadings(aptId)
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  loadDashboardSeq += 1
  readingsSeq += 1
  if (dashboardAbort) dashboardAbort.abort()
  if (readingsAbort) readingsAbort.abort()
})

const period = computed(() => dashboard.value?.period || null)

const openPeriodCode = computed(() => {
  const openPeriod = periodsList.value.find((p) => p.status === 'OPEN_FOR_RESIDENTS')
  return openPeriod?.period_code || periodsList.value[0]?.period_code || ''
})

const isHistoricalPeriod = computed(() => {
  if (!period.value) return false
  if (period.value.status === 'LOCKED') return true
  if (period.value.status !== 'OPEN_FOR_RESIDENTS' && openPeriodCode.value) {
    return period.value.period_code !== openPeriodCode.value
  }
  return false
})

const useNextSubmission = computed(() => !isHistoricalPeriod.value)

const meters = computed(() => activeApartment.value?.meters || [])

watch(
  meters,
  (list) => {
    if (!list.length) {
      selectedMeterId.value = ''
      return
    }
    if (!list.some((m) => m.meter_id === selectedMeterId.value)) {
      const firstPending = list.find((m) => !getMeterReading(m))
      selectedMeterId.value = (firstPending || list[0]).meter_id
    }
  },
  { immediate: true },
)

function getMeterReading(meter: DashboardMeter) {
  return useNextSubmission.value && meter.next_submission && typeof meter.next_submission === 'object'
    ? meter.next_submission.reading
    : meter.reading
}

function isMeterSubmitted(meter: DashboardMeter): boolean {
  return Boolean(getMeterReading(meter))
}

function isMeterDirty(meter: DashboardMeter): boolean {
  if (!activeApartment.value?.can_submit_readings || isHistoricalPeriod.value) return false
  const raw = draftValues.value[meter.meter_id]
  if (raw === undefined) return false
  const norm = normalizeMeterInput(raw)
  if (norm === null) return false
  const reading = getMeterReading(meter)
  return !reading || reading.value !== norm
}

const submittedMetersCount = computed(() => meters.value.filter((m) => isMeterSubmitted(m)).length)
const pendingMetersCount = computed(() => meters.value.length - submittedMetersCount.value)
const dirtyMetersCount = computed(() => meters.value.filter((m) => isMeterDirty(m)).length)

const filteredQueueMeters = computed(() => {
  if (splitFilter.value === 'PENDING') {
    return meters.value.filter((m) => !isMeterSubmitted(m) || isMeterDirty(m))
  }
  if (splitFilter.value === 'SUBMITTED') {
    return meters.value.filter((m) => isMeterSubmitted(m) && !isMeterDirty(m))
  }
  return meters.value
})

const selectedMeter = computed<DashboardMeter | null>(
  () =>
    meters.value.find((m) => m.meter_id === selectedMeterId.value) ||
    filteredQueueMeters.value[0] ||
    meters.value[0] ||
    null,
)

const selectedMeterHistory = computed(() => {
  if (!selectedMeter.value || !apartmentReadings.value) return null
  return (
    apartmentReadings.value.meters.find((m) => m.meter_id === selectedMeter.value?.meter_id) || null
  )
})

const hasOpenSubmissions = computed(() => {
  if (isHistoricalPeriod.value || !activeApartment.value?.can_submit_readings) return false
  if (!meters.value.length) return false
  return meters.value.some((m) =>
    m.next_submission !== undefined
      ? m.next_submission !== null
      : period.value?.status !== 'LOCKED',
  )
})

function getEffectiveDelta(meter: DashboardMeter): string | null {
  if (draftDeltas.value[meter.meter_id] !== undefined) {
    return draftDeltas.value[meter.meter_id] ?? null
  }
  const reading = getMeterReading(meter)
  if (!reading || reading.previous_origin === 'START') {
    return null
  }
  return reading.consumption_delta || null
}

const hasWaterMeters = computed(() =>
  meters.value.some(
    (m) => (m.resource_type === 'COLD_WATER' || m.resource_type === 'HOT_WATER') && m.unit === 'm3',
  ),
)

const hasColdWaterMeters = computed(() =>
  meters.value.some((m) => m.resource_type === 'COLD_WATER' && m.unit === 'm3'),
)

const hasHotWaterMeters = computed(() =>
  meters.value.some((m) => m.resource_type === 'HOT_WATER' && m.unit === 'm3'),
)

const hasElectricityMeters = computed(() =>
  meters.value.some((m) => m.resource_type === 'ELECTRICITY' && m.unit === 'kWh'),
)

const totalColdWaterM3 = computed(() => {
  const deltas = meters.value
    .filter((m) => m.resource_type === 'COLD_WATER' && m.unit === 'm3')
    .map((m) => getEffectiveDelta(m))
    .filter((d): d is string => typeof d === 'string' && d.length > 0 && !d.startsWith('-'))
  return sumMeterValues(deltas)
})

const totalHotWaterM3 = computed(() => {
  const deltas = meters.value
    .filter((m) => m.resource_type === 'HOT_WATER' && m.unit === 'm3')
    .map((m) => getEffectiveDelta(m))
    .filter((d): d is string => typeof d === 'string' && d.length > 0 && !d.startsWith('-'))
  return sumMeterValues(deltas)
})

const totalCombinedWaterM3 = computed(() =>
  sumMeterValues([totalColdWaterM3.value, totalHotWaterM3.value]),
)

const apartmentWaterAverageM3 = computed(() => {
  const avgs = meters.value
    .filter((m) => (m.resource_type === 'COLD_WATER' || m.resource_type === 'HOT_WATER') && m.unit === 'm3')
    .map((m) => (useNextSubmission.value ? m.next_submission?.average_delta ?? m.average_delta : m.average_delta))
    .filter((avg): avg is string => Boolean(avg))
  return avgs.length > 0 ? sumMeterValues(avgs) : null
})

const apartmentWaterPreviousM3 = computed(() => {
  const prevs = meters.value
    .filter((m) => (m.resource_type === 'COLD_WATER' || m.resource_type === 'HOT_WATER') && m.unit === 'm3')
    .map((m) => m.previous_delta)
    .filter((prev): prev is string => Boolean(prev))
  return prevs.length > 0 ? sumMeterValues(prevs) : null
})

const diffVsOwnAverageM3 = computed(() => {
  if (!apartmentWaterAverageM3.value) return null
  return subtractMeterValues(totalCombinedWaterM3.value, apartmentWaterAverageM3.value)
})

const isAboveOwnAverage = computed(() => {
  if (!diffVsOwnAverageM3.value || !apartmentWaterAverageM3.value) return false
  const cmp = compareMeterValues(totalCombinedWaterM3.value, apartmentWaterAverageM3.value)
  return cmp !== null && cmp > 0
})

const totalElectricityKwh = computed(() => {
  const deltas = meters.value
    .filter((m) => m.resource_type === 'ELECTRICITY' && m.unit === 'kWh')
    .map((m) => getEffectiveDelta(m))
    .filter((d): d is string => typeof d === 'string' && d.length > 0 && !d.startsWith('-'))
  return sumMeterValues(deltas)
})

function meterResourceLabel(meter: DashboardMeter): string {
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

function resourceDotClass(resourceType: string): string {
  if (resourceType === 'COLD_WATER') return 'bg-sky-600'
  if (resourceType === 'HOT_WATER') return 'bg-rose-600'
  if (resourceType === 'ELECTRICITY') return 'bg-[var(--color-warning)]'
  return 'bg-primary'
}

function getPreservedBillPreviousDraft(meterId: string): { value: string; touched: boolean } | null {
  const draft = wrongPeriodDrafts.value[meterId]
  if (!draft?.billPreviousTouched) return null
  return {
    value: draft.billPreviousValue,
    touched: true,
  }
}

function handleDraftChange({
  meterId,
  value,
  delta,
}: {
  meterId: string
  value?: string
  delta: string | null
}) {
  draftDeltas.value = {
    ...draftDeltas.value,
    [meterId]: delta,
  }
  if (value !== undefined) {
    draftValues.value = {
      ...draftValues.value,
      [meterId]: value,
    }
  }
  if (wrongPeriodDrafts.value[meterId] !== undefined) {
    const nextDrafts = { ...wrongPeriodDrafts.value }
    delete nextDrafts[meterId]
    wrongPeriodDrafts.value = nextDrafts
  }
}

async function handleWrongPeriod({
  meterId,
  targetPeriodCode,
  draftValue,
  billPreviousValue = '',
  billPreviousTouched = false,
}: {
  meterId: string
  targetPeriodCode: string | null
  draftValue: string
  billPreviousValue?: string
  billPreviousTouched?: boolean
}) {
  wrongPeriodDrafts.value = {
    ...wrongPeriodDrafts.value,
    [meterId]: {
      value: draftValue,
      billPreviousValue,
      billPreviousTouched: Boolean(billPreviousTouched),
    },
  }
  submitBannerMessage.value = ''
  const monthLabel = targetPeriodCode
    ? formatMonthName(targetPeriodCode, session.lang, { capitalize: true })
    : ''
  wrongPeriodBanner.value = session.t('readings.wrongPeriodBanner', { month: monthLabel })
  await loadDashboard({ quiet: true })
}

async function handleMeterSaved(savedReading: ReadingResponse) {
  if (!dashboard.value) return
  const savedUser = session.actingUserId
  const savedRevision = session.sessionRevision
  if (wrongPeriodDrafts.value[savedReading.meter_id] !== undefined) {
    const nextDrafts = { ...wrongPeriodDrafts.value }
    delete nextDrafts[savedReading.meter_id]
    wrongPeriodDrafts.value = nextDrafts
  }
  wrongPeriodBanner.value = ''
  submitBannerMessage.value = session.t('readings.savedBanner', { value: savedReading.value })

  if (draftValues.value[savedReading.meter_id] !== undefined) {
    const nextVals = { ...draftValues.value }
    delete nextVals[savedReading.meter_id]
    draftValues.value = nextVals
  }
  if (draftDeltas.value[savedReading.meter_id] !== undefined) {
    const nextDeltas = { ...draftDeltas.value }
    delete nextDeltas[savedReading.meter_id]
    draftDeltas.value = nextDeltas
  }

  await loadDashboard({ quiet: true })
  if (session.actingUserId !== savedUser || session.sessionRevision !== savedRevision) return
  if (activeApartment.value?.apartment_id) {
    await Promise.all([
      loadConsumption(activeApartment.value.apartment_id, 12, { preserveDataOnReload: true }),
      loadApartmentReadings(activeApartment.value.apartment_id),
    ])
  }
}

async function submitCurrentContext() {
  if (batchSubmitting.value) return
  batchSubmitting.value = true
  try {
    if (viewMode.value === 'table' && compactTableRef.value) {
      await compactTableRef.value.submitDirtyMeters()
    } else if (selectedMeterCardRef.value && selectedMeterCardRef.value.hasUnsavedDraft()) {
      await selectedMeterCardRef.value.submit(0)
    } else if (viewMode.value === 'split') {
      const firstDirty = meters.value.find((m) => isMeterDirty(m))
      if (firstDirty) {
        selectedMeterId.value = firstDirty.meter_id
      }
    }
  } finally {
    batchSubmitting.value = false
  }
}

function jumpToOpenPeriod() {
  if (openPeriodCode.value) {
    periodCode.value = openPeriodCode.value
  }
}

function openHistory(readingId: string, label: string) {
  historyReadingId.value = readingId
  historyTitle.value = label
}
</script>

<template>
  <div class="w-full flex flex-col">
    <div class="w-full max-w-[1280px] mx-auto px-3 sm:px-gutter py-space-lg flex-1">
      <ErrorCard v-if="error" :error="error" @retry="loadDashboard" />

      <div v-else-if="loading" class="py-8">
        <BaseSkeleton :lines="6" />
      </div>

      <!-- User has no apartment (e.g. Chairman or Accountant) -->
      <div v-else-if="!activeApartment" class="py-4">
        <BaseEmptyState
          icon="domain"
          :title="session.t('readings.noPersonalApartmentTitle')"
          :description="session.t('readings.noPersonalApartmentDesc')"
        >
          <div v-if="canViewMatrix" class="mt-2 flex flex-wrap items-center justify-center gap-2.5">
            <button
              type="button"
              class="px-5 py-2.5 rounded-[var(--radius-control)] bg-primary text-on-primary font-label-lg text-sm font-semibold hover:bg-primary-container transition-colors inline-flex items-center gap-2 cursor-pointer"
              @click="router.push('/accounting')"
            >
              <span class="material-symbols-outlined text-[18px]">table_view</span>
              <span>{{ session.t('readings.openBuildingMatrixBtn') }}</span>
            </button>
            <button
              type="button"
              data-testid="readings-staff-consumption-link"
              class="px-5 py-2.5 rounded-[var(--radius-control)] bg-surface-container-low border border-outline-variant/50 text-on-surface font-label-lg text-sm font-semibold hover:bg-surface-container transition-colors inline-flex items-center gap-2 cursor-pointer"
              @click="router.push({ name: 'accounting', query: { tab: 'consumption' } })"
            >
              <span class="material-symbols-outlined text-[18px]">monitoring</span>
              <span>{{ session.t('buildingConsumption.openConsumptionLink') }}</span>
            </button>
          </div>
        </BaseEmptyState>
      </div>

      <template v-else>
        <!-- Title, Period, Apartment & Top View-Mode Switcher -->
        <div class="flex flex-col lg:flex-row lg:items-center justify-between gap-space-md pb-space-md border-b border-outline-variant/45">
          <div>
            <h1 class="font-headline-lg text-headline-lg text-on-surface tracking-tight">
              {{
                session.t('readings.objectMeterSubmissionTitle', {
                  object: objectName(
                    activeApartment.apartment_kind,
                    activeApartment.apartment_number,
                    session.t,
                  ),
                })
              }}
            </h1>
            <p class="font-body-sm text-body-sm text-on-surface-variant mt-0.5">
              {{ session.t('readings.billingPeriodLabel') }}
              {{ period ? formatPeriodLabel(period.period_code, session.lang) : periodCode }}
              <template v-if="period?.due_date">
                • {{ session.t('readings.dueByLabel') }} {{ formatDate(period.due_date, session.lang) }}
              </template>
            </p>
            <p v-if="hasOpenSubmissions" class="text-xs text-primary font-medium mt-1 inline-flex items-center gap-1">
              <span class="material-symbols-outlined text-[15px]">keyboard</span>
              <span>{{ session.t('readings.fastEntryHint') }}</span>
            </p>
          </div>

          <div class="flex flex-wrap items-center gap-2.5">
            <!-- Top View-Mode Switcher (Master–Detail Split vs Compact Table) -->
            <div
              v-if="meters.length > 0"
              data-testid="readings-view-mode-switcher"
              role="group"
              :aria-label="session.t('readings.viewModeLabel')"
              class="inline-flex items-center gap-1 p-1 rounded-[var(--radius-control)] bg-surface-container-low border border-outline-variant/50"
            >
              <button
                type="button"
                data-testid="readings-mode-split"
                :aria-pressed="viewMode === 'split'"
                class="px-3 py-1.5 rounded-[7px] text-xs font-semibold transition-colors inline-flex items-center gap-1.5 cursor-pointer"
                :class="
                  viewMode === 'split'
                    ? 'bg-primary text-on-primary shadow-xs'
                    : 'text-on-surface-variant hover:text-on-surface'
                "
                @click="setViewMode('split')"
              >
                <span class="material-symbols-outlined text-[15px]">vertical_split</span>
                <span>{{ session.t('readings.viewModeSplit') }}</span>
              </button>
              <button
                type="button"
                data-testid="readings-mode-table"
                :aria-pressed="viewMode === 'table'"
                class="px-3 py-1.5 rounded-[7px] text-xs font-semibold transition-colors inline-flex items-center gap-1.5 cursor-pointer"
                :class="
                  viewMode === 'table'
                    ? 'bg-primary text-on-primary shadow-xs'
                    : 'text-on-surface-variant hover:text-on-surface'
                "
                @click="setViewMode('table')"
              >
                <span class="material-symbols-outlined text-[15px]">table_rows</span>
                <span>{{ session.t('readings.viewModeTable') }}</span>
              </button>
            </div>

            <label for="readings-period-select" class="sr-only">
              {{ session.t('readings.billingPeriodLabel') }}
            </label>
            <select
              id="readings-period-select"
              v-model="periodCode"
              class="h-9 px-3.5 rounded-full bg-surface-container-lowest border border-outline-variant/60 text-on-surface font-label-md text-xs font-semibold focus:outline-none focus:ring-2 focus:ring-primary"
            >
              <option v-for="code in periods" :key="code" :value="code">
                {{ formatPeriodLabel(code, session.lang) }} ({{ code }})
              </option>
            </select>

            <div
              v-if="apartments.length > 1"
              class="inline-flex items-center gap-1 p-1 rounded-full bg-surface-container-low border border-outline-variant/50"
            >
              <button
                v-for="apt in apartments"
                :key="apt.apartment_id"
                type="button"
                class="px-3 py-1.5 rounded-full font-label-md text-xs transition-colors inline-flex items-center gap-1.5 cursor-pointer"
                :class="
                  apt.apartment_id === activeApartment?.apartment_id
                    ? 'bg-primary text-on-primary font-semibold'
                    : 'text-on-surface-variant hover:text-on-surface'
                "
                @click="session.selectApartment(apt.apartment_id)"
              >
                <span>{{ objectName(apt.apartment_kind, apt.apartment_number, session.t) }}</span>
                <span
                  v-if="!apt.meters || apt.meters.length === 0"
                  class="text-[10px] opacity-80"
                >
                  ({{ session.t('readings.noMetersBadge') }})
                </span>
              </button>
            </div>

            <StatusChip v-if="period" :status="period.status" />

            <button
              v-if="canViewMatrix"
              type="button"
              data-testid="readings-header-consumption-link"
              class="px-3 py-1.5 rounded-full bg-surface-container-low border border-outline-variant/50 text-on-surface font-label-md text-xs font-semibold hover:bg-surface-container transition-colors inline-flex items-center gap-1.5 cursor-pointer"
              @click="router.push({ name: 'accounting', query: { tab: 'consumption' } })"
            >
              <span class="material-symbols-outlined text-[15px]">monitoring</span>
              <span>{{ session.t('buildingConsumption.openConsumptionLink') }}</span>
            </button>

            <span
              v-if="!activeApartment.can_submit_readings"
              class="px-3 py-1 rounded-full bg-error-container text-on-error-container font-label-md text-xs font-semibold"
            >
              {{ session.t('readings.viewOnlyBadge') }}
            </span>
          </div>
        </div>

        <!-- Historical Locked Period Read-Only Banner -->
        <div
          v-if="isHistoricalPeriod && meters.length > 0"
          data-testid="readings-historical-banner"
          role="status"
          class="mt-space-md p-3 rounded-[var(--radius-card)] bg-surface-container-low border border-outline-variant/50 text-xs text-on-surface flex flex-wrap items-center justify-between gap-3"
        >
          <div class="flex items-center gap-2">
            <span class="material-symbols-outlined text-[18px] text-primary">history</span>
            <span>
              {{
                session.t('readings.historicalBanner', {
                  month: period ? formatPeriodLabel(period.period_code, session.lang) : periodCode,
                })
              }}
            </span>
          </div>
          <BaseButton
            v-if="openPeriodCode"
            variant="primary"
            size="sm"
            @click="jumpToOpenPeriod"
          >
            {{ session.t('readings.jumpToOpenPeriod') }}
          </BaseButton>
        </div>

        <!-- Wrong Period Info Banner (409 WRONG_PERIOD) -->
        <div
          v-if="wrongPeriodBanner"
          role="status"
          class="mt-space-md p-3 rounded-[var(--radius-card)] bg-[var(--color-warning-container)] text-[var(--color-on-warning-container)] border border-[var(--color-warning-border)] font-label-md text-xs font-semibold flex items-center justify-between gap-2"
        >
          <div class="flex items-center gap-2">
            <span class="material-symbols-outlined text-[18px]">update</span>
            <span>{{ wrongPeriodBanner }}</span>
          </div>
          <button
            type="button"
            class="text-xs underline shrink-0 cursor-pointer"
            @click="wrongPeriodBanner = ''"
          >
            {{ session.t('common.dismiss') }}
          </button>
        </div>

        <!-- Feedback Toast Banner -->
        <div
          v-if="submitBannerMessage"
          role="status"
          class="mt-space-md p-3 rounded-[var(--radius-card)] bg-[var(--color-success-container)] text-[var(--color-on-success-container)] font-label-md text-xs font-semibold flex items-center justify-between"
        >
          <div class="flex items-center gap-2">
            <span class="material-symbols-outlined text-[18px]">check_circle</span>
            <span>{{ submitBannerMessage }}</span>
          </div>
          <button
            type="button"
            class="text-xs underline cursor-pointer"
            @click="submitBannerMessage = ''"
          >
            {{ session.t('common.dismiss') }}
          </button>
        </div>

        <!-- Unmetered object empty state (e.g. parking space with meters: []) -->
        <div
          v-if="meters.length === 0"
          data-testid="readings-object-no-meters"
          class="mt-space-lg"
        >
          <BaseEmptyState
            icon="speed"
            :title="
              session.t('readings.noMetersForObjectTitle', {
                object: objectName(
                  activeApartment.apartment_kind,
                  activeApartment.apartment_number,
                  session.t,
                ),
              })
            "
            :description="session.t('readings.noMetersForObjectDesc')"
          />
        </div>

        <!-- MODE 1: MASTER–DETAIL SPLIT WORKBENCH -->
        <div
          v-else-if="viewMode === 'split'"
          class="mt-space-lg grid grid-cols-1 lg:grid-cols-12 gap-space-lg items-start"
        >
          <!-- Left Sticky Queue + Totals (4 cols) -->
          <aside class="lg:col-span-4 bg-surface-container-lowest rounded-[var(--radius-card)] border border-outline-variant/45 shadow-card overflow-hidden lg:sticky lg:top-20">
            <div class="p-3.5 bg-surface-container-low border-b border-outline-variant/40 space-y-2.5">
              <div class="flex items-center justify-between gap-2">
                <strong class="text-xs font-semibold text-on-surface">
                  {{ session.t('readings.queueTitle', { count: meters.length }) }}
                </strong>
                <span class="text-[11px] font-mono text-on-surface-variant">
                  {{ submittedMetersCount }}/{{ meters.length }}
                </span>
              </div>

              <div class="grid grid-cols-3 gap-1 p-1 rounded-[var(--radius-control)] bg-surface-container border border-outline-variant/35">
                <button
                  type="button"
                  data-testid="split-filter-all"
                  class="py-1 px-2 rounded-[6px] text-[11px] font-semibold transition-colors cursor-pointer"
                  :class="
                    splitFilter === 'ALL'
                      ? 'bg-surface-container-lowest text-on-surface shadow-xs'
                      : 'text-on-surface-variant hover:text-on-surface'
                  "
                  @click="splitFilter = 'ALL'"
                >
                  {{ session.t('readings.queueAll', { count: meters.length }) }}
                </button>
                <button
                  type="button"
                  data-testid="split-filter-pending"
                  class="py-1 px-2 rounded-[6px] text-[11px] font-semibold transition-colors cursor-pointer"
                  :class="
                    splitFilter === 'PENDING'
                      ? 'bg-surface-container-lowest text-on-surface shadow-xs'
                      : 'text-on-surface-variant hover:text-on-surface'
                  "
                  @click="splitFilter = 'PENDING'"
                >
                  {{ session.t('readings.queuePending', { count: pendingMetersCount }) }}
                </button>
                <button
                  type="button"
                  data-testid="split-filter-submitted"
                  class="py-1 px-2 rounded-[6px] text-[11px] font-semibold transition-colors cursor-pointer"
                  :class="
                    splitFilter === 'SUBMITTED'
                      ? 'bg-surface-container-lowest text-on-surface shadow-xs'
                      : 'text-on-surface-variant hover:text-on-surface'
                  "
                  @click="splitFilter = 'SUBMITTED'"
                >
                  {{ session.t('readings.queueSubmitted', { count: submittedMetersCount }) }}
                </button>
              </div>
            </div>

            <div class="divide-y divide-outline-variant/30 max-h-[340px] overflow-y-auto">
              <div
                v-if="filteredQueueMeters.length === 0"
                class="py-6 px-4 text-center text-xs text-on-surface-variant"
              >
                {{ session.t('readings.queueEmpty') }}
              </div>

              <button
                v-for="m in filteredQueueMeters"
                :key="m.meter_id"
                type="button"
                data-testid="split-meter-row"
                class="w-full text-left px-3.5 py-2.5 flex items-center justify-between gap-2.5 transition-colors cursor-pointer"
                :class="
                  selectedMeter?.meter_id === m.meter_id
                    ? 'bg-primary-fixed/65 text-on-primary-fixed border-l-3 border-l-primary'
                    : 'hover:bg-surface-container-low text-on-surface'
                "
                @click="selectedMeterId = m.meter_id"
              >
                <div class="flex items-center gap-2.5 min-w-0">
                  <span class="w-2 h-2 rounded-full shrink-0" :class="resourceDotClass(m.resource_type)" />
                  <div class="min-w-0">
                    <div class="text-xs font-semibold truncate">
                      {{ meterResourceLabel(m) }}
                    </div>
                    <div class="text-[11px] text-on-surface-variant truncate">
                      {{ m.location_label || (m.serial_number ? `#${m.serial_number}` : '') }}
                    </div>
                  </div>
                </div>

                <div class="text-right shrink-0">
                  <div class="font-mono tabular-nums text-xs font-semibold">
                    {{
                      getEffectiveDelta(m) !== null
                        ? `${formatSignedDelta(getEffectiveDelta(m)!)} ${m.unit === 'm3' ? 'm³' : m.unit}`
                        : '—'
                    }}
                  </div>
                  <div class="text-[10px] text-on-surface-variant">
                    {{
                      isMeterDirty(m)
                        ? session.t('readings.queueStatusDraft')
                        : isMeterSubmitted(m)
                          ? session.t('readings.queueStatusSaved')
                          : session.t('readings.queueStatusPending')
                    }}
                  </div>
                </div>
              </button>
            </div>

            <!-- Live Unit Totals + Benchmark -->
            <div class="p-3.5 bg-surface-container-low border-t border-outline-variant/45 space-y-2.5 text-xs">
              <div class="font-semibold text-on-surface">
                {{ session.t('readings.totalConsumptionTitle') }}
              </div>

              <template v-if="hasWaterMeters">
                <div v-if="hasColdWaterMeters" class="flex items-center justify-between text-on-surface-variant">
                  <span>{{ session.t('readings.totalColdWater') }}</span>
                  <span class="font-mono tabular-nums font-semibold text-on-surface">{{ totalColdWaterM3 }} m³</span>
                </div>
                <div v-if="hasHotWaterMeters" class="flex items-center justify-between text-on-surface-variant">
                  <span>{{ session.t('readings.totalHotWater') }}</span>
                  <span class="font-mono tabular-nums font-semibold text-on-surface">{{ totalHotWaterM3 }} m³</span>
                </div>
                <div class="flex items-center justify-between pt-1.5 border-t border-outline-variant/35 font-semibold text-on-surface">
                  <span>{{ session.t('readings.totalWaterCombined') }}</span>
                  <span class="font-mono tabular-nums text-sm">{{ totalCombinedWaterM3 }} m³</span>
                </div>
              </template>

              <div v-if="hasElectricityMeters" class="flex items-center justify-between pt-1 text-on-surface">
                <span>{{ session.t('readings.totalElectricity') }}</span>
                <span class="font-mono tabular-nums font-semibold">{{ totalElectricityKwh }} kWh</span>
              </div>

              <div
                v-if="hasWaterMeters && (apartmentWaterAverageM3 || apartmentWaterPreviousM3)"
                class="p-2.5 rounded-[var(--radius-control)] bg-secondary-container/45 text-on-secondary-container space-y-1 text-[11px]"
              >
                <div v-if="apartmentWaterAverageM3" class="flex items-center justify-between">
                  <span class="flex items-center gap-1">
                    <span class="material-symbols-outlined text-[14px]">
                      {{ isAboveOwnAverage ? 'trending_up' : 'trending_down' }}
                    </span>
                    <span>{{ session.t('readings.your3MonthAvg') }}</span>
                  </span>
                  <strong class="font-mono">{{ apartmentWaterAverageM3 }} m³</strong>
                </div>
                <div v-if="diffVsOwnAverageM3" class="flex items-center justify-between font-semibold">
                  <span>{{ session.t('readings.diffVsAvg') }}</span>
                  <span class="font-mono">{{ formatSignedDelta(diffVsOwnAverageM3) }} m³</span>
                </div>
              </div>

              <BaseButton
                v-if="hasOpenSubmissions && dirtyMetersCount > 0"
                variant="primary"
                class="w-full"
                :loading="batchSubmitting"
                @click="submitCurrentContext"
              >
                {{ session.t('readings.tableSubmitDrafts', { count: dirtyMetersCount }) }}
              </BaseButton>
            </div>
          </aside>

          <!-- Right Selected Meter Card + Inline Inspector (8 cols) -->
          <div class="lg:col-span-8 min-w-0">
            <template v-if="selectedMeter">
              <MeterCard
                :key="selectedMeter.meter_id"
                ref="selectedMeterCardRef"
                :meter="selectedMeter"
                :period-code="period?.period_code || periodCode"
                :period-status="period?.status || 'OPEN_FOR_RESIDENTS'"
                :can-submit="activeApartment.can_submit_readings"
                :use-next-submission="useNextSubmission"
                :preserved-draft="
                  draftValues[selectedMeter.meter_id] ??
                  wrongPeriodDrafts[selectedMeter.meter_id]?.value ??
                  null
                "
                :preserved-bill-previous-draft="getPreservedBillPreviousDraft(selectedMeter.meter_id)"
                @saved="handleMeterSaved"
                @wrong-period="handleWrongPeriod"
                @draft-change="handleDraftChange"
                @open-history="openHistory"
              />

              <MeterInlineInspector
                :meter="selectedMeter"
                :meter-history="selectedMeterHistory"
                :periods="apartmentReadings?.periods || []"
                :loading="apartmentReadingsLoading"
                :live-delta="getEffectiveDelta(selectedMeter)"
                :active-period-code="
                  (useNextSubmission ? selectedMeter.next_submission?.period_code : null) ||
                  period?.period_code ||
                  periodCode
                "
                @open-history="openHistory"
              />
            </template>
          </div>
        </div>

        <!-- MODE 2: COMPACT OVERVIEW TABLE + COLLAPSIBLE 12-MONTH CHART -->
        <div v-else class="mt-space-lg space-y-space-lg">
          <ReadingsCompactTable
            ref="compactTableRef"
            :meters="meters"
            :period="period"
            :period-code="period?.period_code || periodCode"
            :period-status="period?.status || 'OPEN_FOR_RESIDENTS'"
            :can-submit="activeApartment.can_submit_readings"
            :use-next-submission="useNextSubmission"
            :wrong-period-drafts="wrongPeriodDrafts"
            @saved="handleMeterSaved"
            @wrong-period="handleWrongPeriod"
            @draft-change="handleDraftChange"
            @open-history="openHistory"
          />

          <div>
            <div class="flex justify-end mb-2">
              <button
                type="button"
                data-testid="readings-toggle-chart-btn"
                class="px-3 py-1.5 rounded-[var(--radius-control)] border border-outline-variant/50 bg-surface-container-lowest text-xs font-semibold text-on-surface hover:bg-surface-container-low transition-colors inline-flex items-center gap-1.5 cursor-pointer"
                @click="tableChartVisible = !tableChartVisible"
              >
                <span class="material-symbols-outlined text-[16px]">
                  {{ tableChartVisible ? 'expand_less' : 'bar_chart' }}
                </span>
                <span>
                  {{ tableChartVisible ? session.t('readings.toggleChartHide') : session.t('readings.toggleChartShow') }}
                </span>
              </button>
            </div>

            <ConsumptionChart
              v-if="tableChartVisible"
              :periods="consumptionData?.periods || []"
              :series="consumptionData?.resources || []"
              :loading="consumptionLoading"
              :error="consumptionError"
              :title="session.t('consumptionChart.sectionTitle')"
              :subtitle="session.t('consumptionChart.sectionSubtitle')"
              @retry="loadConsumption(activeApartment?.apartment_id || '')"
            />
          </div>
        </div>
      </template>
    </div>

    <!-- Reading Audit History Modal -->
    <ReadingHistoryModal
      :reading-id="historyReadingId"
      :title-label="historyTitle"
      @close="historyReadingId = ''"
    />
  </div>
</template>
