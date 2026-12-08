<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { asApiErrorLike } from '@/api/client.js'
import {
  applySetupRows,
  checkSetupRows,
  downloadSetupDraftCsv,
  draftSetup,
  uploadSetupCsv,
} from '@/api/endpoints/setup.js'
import type {
  CheckResponse,
  DraftRequest,
  LeftOutView,
  ObjectKind,
  ResourceType,
  SetupCounts,
  SetupRow,
} from '@/api/schema.js'
import { useSetupGate } from '@/composables/useSetupGate.js'
import { useSessionStore } from '@/stores/session.js'
import {
  addBuildingMeterRow,
  addMeterRowToObject,
  addObjectRow,
  applyPastedColumn,
  buildEntrancesString,
  buildMetersString,
  buildSetupCsvFromRows,
  bulkFillLocationByResource,
  bulkSetUnitByResource,
  clearWizardDraft,
  computeNextRef,
  createDefaultMeterSelections,
  DEFAULT_SETUP_COLUMNS,
  DEFAULT_SETUP_RESOURCES,
  deleteMeterRow,
  deleteObjectRows,
  formatSetupUploadError,
  loadWizardDraft,
  saveWizardDraft,
  splitEntrancesEvenly,
  updateRowCellSynced,
  type EntranceRange,
  type MeterSelection,
  type WizardSourceChoice,
} from '@/utils/setupWizard.js'
import BaseSkeleton from '@/components/base/BaseSkeleton.vue'
import SetupStepRegister from './components/SetupStepRegister.vue'
import SetupStepSource from './components/SetupStepSource.vue'
import SetupStepOptions from './components/SetupStepOptions.vue'
import SetupStepTable from './components/SetupStepTable.vue'
import SetupStepReview from './components/SetupStepReview.vue'
import SetupStepDone from './components/SetupStepDone.vue'

const DESKTOP_MIN_WIDTH = 1024
const LIVE_CHECK_DEBOUNCE_MS = 1000

const router = useRouter()
const session = useSessionStore()
const {
  setupState,
  setupLoading,
  isEligibleChairman,
  ensureSetupState,
  refreshSetupState,
} = useSetupGate()

const viewportWidth = ref<number>(typeof window !== 'undefined' ? window.innerWidth : 1280)
const isDesktop = computed<boolean>(() => viewportWidth.value >= DESKTOP_MIN_WIDTH)
const currentPageUrl = computed<string>(() =>
  typeof window !== 'undefined' ? window.location.href : '/setup',
)

const columns = computed(() => setupState.value?.columns || DEFAULT_SETUP_COLUMNS)
const resources = computed(() => setupState.value?.resources || DEFAULT_SETUP_RESOURCES)
const registerEnabled = computed(() => Boolean(setupState.value?.register?.enabled))
const registerHasBlock = computed(() => Boolean(setupState.value?.register?.has_block))

// Wizard state (mirrored to sessionStorage, never localStorage)
const step = ref<number>(1)
const source = ref<WizardSourceChoice>('COUNT')
const apartmentsCount = ref<number>(24)
const entrancesCount = ref<number>(1)
const entranceRanges = ref<EntranceRange[]>(splitEntrancesEvenly(24, 1))
const parkingCount = ref<number>(0)
const garagesCount = ref<number>(0)
const meterSelections = ref<MeterSelection[]>(createDefaultMeterSelections())
const buildingMeters = ref<boolean>(true)
const rows = ref<SetupRow[]>([])
const nextRef = ref<number>(1)
const fromUploadedCsv = ref<boolean>(false)
const leftOut = ref<LeftOutView[]>([])
const ignoredColumns = ref<string[]>([])
const lastCheck = ref<CheckResponse | null>(null)
const dirtySinceCheck = ref<boolean>(false)
const warningsAcknowledged = ref<boolean>(false)

// Async flags & error states
const drafting = ref<boolean>(false)
const uploading = ref<boolean>(false)
const downloadingTemplate = ref<boolean>(false)
const checking = ref<boolean>(false)
const applying = ref<boolean>(false)
const doneCounts = ref<SetupCounts | null>(null)
const uploadError = ref<string>('')
const entrancesError = ref<string>('')
const metersError = ref<string>('')
const draftError = ref<string>('')
const applyError = ref<string>('')
const alreadySetupBanner = ref<string>('')

let checkDebounceTimer: ReturnType<typeof setTimeout> | null = null
let checkController: AbortController | null = null
let checkSeq = 0

const stepItems = computed(() => {
  const items: Array<{ id: number; label: string }> = []
  if (registerEnabled.value) {
    items.push({ id: 1, label: session.t('setup.steps.register') })
  }
  items.push({ id: 2, label: session.t('setup.steps.source') })
  if (source.value !== 'CSV') {
    items.push({ id: 3, label: session.t('setup.steps.options') })
  }
  items.push({ id: 4, label: session.t('setup.steps.table') })
  items.push({ id: 5, label: session.t('setup.steps.review') })
  return items
})

const hasUnsavedWork = computed<boolean>(
  () => step.value < 6 && (rows.value.length > 0 || step.value > (registerEnabled.value ? 1 : 2)),
)

function persistDraft() {
  if (step.value >= 6) return
  saveWizardDraft({
    step: step.value,
    source: source.value,
    apartmentsCount: apartmentsCount.value,
    entrancesCount: entrancesCount.value,
    entranceRanges: entranceRanges.value,
    parkingCount: parkingCount.value,
    garagesCount: garagesCount.value,
    meterSelections: meterSelections.value,
    buildingMeters: buildingMeters.value,
    rows: rows.value,
    nextRef: nextRef.value,
    fromUploadedCsv: fromUploadedCsv.value,
    leftOut: leftOut.value,
    ignoredColumns: ignoredColumns.value,
    lastCheck: lastCheck.value,
    dirtySinceCheck: dirtySinceCheck.value,
    warningsAcknowledged: warningsAcknowledged.value,
  })
}

function restoreDraftIfPresent() {
  const saved = loadWizardDraft()
  if (!saved) {
    step.value = registerEnabled.value ? 1 : 2
    meterSelections.value = createDefaultMeterSelections(resources.value)
    return
  }
  step.value = saved.step || (registerEnabled.value ? 1 : 2)
  if (!registerEnabled.value && step.value === 1) step.value = 2
  source.value = saved.source || 'COUNT'
  apartmentsCount.value = saved.apartmentsCount || 24
  entrancesCount.value = saved.entrancesCount || 1
  entranceRanges.value =
    Array.isArray(saved.entranceRanges) && saved.entranceRanges.length > 0
      ? saved.entranceRanges
      : splitEntrancesEvenly(apartmentsCount.value, entrancesCount.value)
  parkingCount.value = saved.parkingCount ?? 0
  garagesCount.value = saved.garagesCount ?? 0
  meterSelections.value =
    Array.isArray(saved.meterSelections) && saved.meterSelections.length > 0
      ? saved.meterSelections
      : createDefaultMeterSelections(resources.value)
  buildingMeters.value = saved.buildingMeters !== false
  rows.value = Array.isArray(saved.rows) ? saved.rows : []
  nextRef.value = computeNextRef(rows.value, saved.nextRef || 1)
  fromUploadedCsv.value = Boolean(saved.fromUploadedCsv)
  leftOut.value = Array.isArray(saved.leftOut) ? saved.leftOut : []
  ignoredColumns.value = Array.isArray(saved.ignoredColumns) ? saved.ignoredColumns : []
  lastCheck.value = saved.lastCheck || null
  dirtySinceCheck.value = Boolean(saved.dirtySinceCheck)
  warningsAcknowledged.value = Boolean(saved.warningsAcknowledged)
}

function abortActiveCheck() {
  if (checkDebounceTimer !== null) {
    clearTimeout(checkDebounceTimer)
    checkDebounceTimer = null
  }
  checkSeq += 1
  if (checkController) {
    try {
      checkController.abort()
    } catch {
      /* ignore */
    }
    checkController = null
  }
  checking.value = false
}

async function runLiveCheckNow() {
  abortActiveCheck()
  const seq = ++checkSeq
  const controller = new AbortController()
  checkController = controller
  checking.value = true

  try {
    const res = await checkSetupRows(rows.value, { signal: controller.signal })
    if (seq !== checkSeq) return
    lastCheck.value = res
    dirtySinceCheck.value = false
    persistDraft()
  } catch (err: unknown) {
    const errLike = asApiErrorLike(err)
    if (
      seq !== checkSeq ||
      errLike.errorCode === 'REQUEST_ABORTED' ||
      errLike.name === 'AbortError'
    ) {
      return
    }
    if (errLike.status === 409 || errLike.errorCode === 'SETUP_NOT_OPEN') {
      handleAlreadySetUp()
    }
  } finally {
    if (seq === checkSeq) {
      checking.value = false
      checkController = null
    }
  }
}

function scheduleLiveCheck() {
  dirtySinceCheck.value = true
  warningsAcknowledged.value = false
  persistDraft()
  if (checkDebounceTimer !== null) {
    clearTimeout(checkDebounceTimer)
  }
  checkDebounceTimer = setTimeout(() => {
    checkDebounceTimer = null
    runLiveCheckNow()
  }, LIVE_CHECK_DEBOUNCE_MS)
}

function handleAlreadySetUp() {
  clearWizardDraft()
  alreadySetupBanner.value = session.t('setup.errors.alreadySetUp')
  refreshSetupState().catch(() => {})
  setTimeout(() => {
    router.replace({ name: 'dashboard' })
  }, 1500)
}

function handleResize() {
  if (typeof window !== 'undefined') {
    viewportWidth.value = window.innerWidth
  }
}

function handleBeforeUnload(evt: BeforeUnloadEvent) {
  if (hasUnsavedWork.value) {
    evt.preventDefault()
    evt.returnValue = ''
  }
}

onMounted(async () => {
  if (typeof window !== 'undefined') {
    window.addEventListener('resize', handleResize)
    window.addEventListener('beforeunload', handleBeforeUnload)
  }
  if (!isEligibleChairman.value) {
    router.replace({ name: 'dashboard' })
    return
  }
  const st = await ensureSetupState()
  if (!st || st.state !== 'OPEN') {
    router.replace({ name: 'dashboard' })
    return
  }
  restoreDraftIfPresent()
  if (step.value === 4 && rows.value.length > 0 && (!lastCheck.value || dirtySinceCheck.value)) {
    runLiveCheckNow()
  }
})

onBeforeUnmount(() => {
  abortActiveCheck()
  if (typeof window !== 'undefined') {
    window.removeEventListener('resize', handleResize)
    window.removeEventListener('beforeunload', handleBeforeUnload)
  }
})

// Recompute even entrance split when apartmentsCount or entrancesCount changes
watch([apartmentsCount, entrancesCount], ([apts, ents]) => {
  entranceRanges.value = splitEntrancesEvenly(apts, ents)
  persistDraft()
})

function buildDraftPayload(): DraftRequest {
  const payload: DraftRequest = {
    source: source.value === 'REGISTER' ? 'REGISTER' : 'COUNT',
    parking: parkingCount.value,
    garages: garagesCount.value,
    building_meters: buildingMeters.value,
  }
  if (payload.source === 'COUNT') {
    payload.apartments = apartmentsCount.value
  }
  const entrancesStr =
    entrancesCount.value === 1
      ? `1-${Math.max(1, apartmentsCount.value)}`
      : buildEntrancesString(entranceRanges.value)
  if (entrancesStr) {
    payload.entrances = entrancesStr
  }
  const metersStr = buildMetersString(meterSelections.value)
  if (metersStr) {
    payload.meters = metersStr
  }
  return payload
}

async function handleDownloadTemplate() {
  downloadingTemplate.value = true
  uploadError.value = ''
  try {
    const req: DraftRequest = registerHasBlock.value
      ? { source: 'REGISTER' }
      : { source: 'COUNT', apartments: Math.max(1, apartmentsCount.value || 1) }
    const blob = await downloadSetupDraftCsv(req)
    triggerBlobDownload(blob, 'building-template.csv')
  } catch (err: unknown) {
    uploadError.value = formatSetupUploadError(asApiErrorLike(err), session.t)
  } finally {
    downloadingTemplate.value = false
  }
}

async function handleUploadCsv(file: File) {
  uploading.value = true
  uploadError.value = ''
  try {
    const res = await uploadSetupCsv(file)
    rows.value = res.rows || []
    nextRef.value = computeNextRef(rows.value, 1)
    fromUploadedCsv.value = true
    ignoredColumns.value = res.ignored_columns || []
    leftOut.value = []
    lastCheck.value = null
    dirtySinceCheck.value = true
    step.value = 4
    persistDraft()
    await runLiveCheckNow()
  } catch (err: unknown) {
    const errLike = asApiErrorLike(err)
    if (errLike.status === 409 || errLike.errorCode === 'SETUP_NOT_OPEN') {
      handleAlreadySetUp()
      return
    }
    uploadError.value = formatSetupUploadError(errLike, session.t)
  } finally {
    uploading.value = false
  }
}

async function handleNext() {
  draftError.value = ''
  entrancesError.value = ''
  metersError.value = ''

  if (step.value === 1) {
    await refreshSetupState()
    step.value = 2
    persistDraft()
    return
  }

  if (step.value === 2) {
    if (source.value === 'CSV') {
      if (rows.value.length > 0) {
        step.value = 4
        persistDraft()
        if (!lastCheck.value || dirtySinceCheck.value) runLiveCheckNow()
      }
      return
    }
    step.value = 3
    persistDraft()
    return
  }

  if (step.value === 3) {
    drafting.value = true
    try {
      const res = await draftSetup(buildDraftPayload())
      rows.value = res.rows || []
      nextRef.value = computeNextRef(rows.value, 1)
      fromUploadedCsv.value = false
      leftOut.value = res.left_out || []
      ignoredColumns.value = []
      lastCheck.value = null
      dirtySinceCheck.value = true
      step.value = 4
      persistDraft()
      await runLiveCheckNow()
    } catch (err: unknown) {
      const errLike = asApiErrorLike(err)
      if (errLike.status === 409 || errLike.errorCode === 'SETUP_NOT_OPEN') {
        handleAlreadySetUp()
        return
      }
      if (errLike.errorCode === 'SETUP_DRAFT_INVALID') {
        const reason = String(errLike.payload?.reason || '')
        if (reason === 'INVALID_ENTRANCES') {
          entrancesError.value = errLike.message || session.t('setup.errors.invalidEntrances')
        } else if (reason === 'INVALID_METERS') {
          metersError.value = errLike.message || session.t('setup.errors.invalidMeters')
        } else if (reason === 'NO_REGISTER_BLOCK') {
          draftError.value = session.t('setup.errors.noRegisterBlock')
        } else if (reason === 'REGISTER_EMPTY') {
          draftError.value = session.t('setup.errors.registerEmpty')
        } else {
          draftError.value = errLike.message || session.t('setup.errors.draftFailed')
        }
      } else {
        draftError.value = errLike.message || session.t('setup.errors.draftFailed')
      }
    } finally {
      drafting.value = false
    }
    return
  }

  if (step.value === 4) {
    if (lastCheck.value?.ok && !dirtySinceCheck.value && !checking.value) {
      step.value = 5
      persistDraft()
    }
  }
}

function handleBack() {
  if (step.value === 5) {
    step.value = 4
  } else if (step.value === 4) {
    step.value = source.value === 'CSV' ? 2 : 3
  } else if (step.value === 3) {
    step.value = 2
  } else if (step.value === 2 && registerEnabled.value) {
    step.value = 1
  }
  persistDraft()
}

// Table editing handlers
function onUpdateCell(refNum: number, col: string, val: string) {
  rows.value = updateRowCellSynced(rows.value, refNum, col, val)
  scheduleLiveCheck()
}

function onPasteColumn(refNum: number, col: string, text: string) {
  rows.value = applyPastedColumn(rows.value, refNum, col, text)
  scheduleLiveCheck()
}

function onAddMeter(refNum: number) {
  const res = addMeterRowToObject(rows.value, refNum, nextRef.value)
  rows.value = res.rows
  nextRef.value = res.nextRef
  scheduleLiveCheck()
}

function onDeleteMeter(refNum: number) {
  rows.value = deleteMeterRow(rows.value, refNum)
  scheduleLiveCheck()
}

function onDeleteObject(refNum: number) {
  rows.value = deleteObjectRows(rows.value, refNum)
  scheduleLiveCheck()
}

function onAddObject(kind: ObjectKind) {
  const res = addObjectRow(rows.value, kind, nextRef.value)
  rows.value = res.rows
  nextRef.value = res.nextRef
  scheduleLiveCheck()
}

function onAddBuildingMeter() {
  const res = addBuildingMeterRow(rows.value, nextRef.value)
  rows.value = res.rows
  nextRef.value = res.nextRef
  scheduleLiveCheck()
}

function onBulkFillLocation(resource: ResourceType, loc: string) {
  rows.value = bulkFillLocationByResource(rows.value, resource, loc)
  scheduleLiveCheck()
}

function onBulkSetUnit(resource: ResourceType, unit: string) {
  rows.value = bulkSetUnitByResource(rows.value, resource, unit)
  scheduleLiveCheck()
}

function onDownloadCurrentCsv() {
  const csv = buildSetupCsvFromRows(rows.value, columns.value)
  const blob = new Blob([csv], { type: 'text/csv;charset=utf-8' })
  triggerBlobDownload(blob, 'building-setup-draft.csv')
}

function triggerBlobDownload(blob: Blob, filename: string) {
  if (typeof URL === 'undefined' || typeof document === 'undefined') return
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  document.body.appendChild(a)
  a.click()
  document.body.removeChild(a)
  URL.revokeObjectURL(url)
}

async function handleApply() {
  if (applying.value) return
  applying.value = true
  applyError.value = ''
  try {
    const res = await applySetupRows(rows.value)
    doneCounts.value = res.counts
    clearWizardDraft()
    step.value = 6
    await Promise.all([refreshSetupState(), session.refreshBuilding()])
  } catch (err: unknown) {
    const errLike = asApiErrorLike(err)
    if (errLike.status === 409 || errLike.errorCode === 'SETUP_NOT_OPEN') {
      handleAlreadySetUp()
      return
    }
    if (errLike.errorCode === 'LAYOUT_INVALID' && Array.isArray(errLike.payload?.problems)) {
      lastCheck.value = {
        ok: false,
        problems: errLike.payload.problems as CheckResponse['problems'],
        warnings: lastCheck.value?.warnings || [],
        counts: {
          apartments: 0,
          parking: 0,
          garages: 0,
          apartment_meters: 0,
          building_meters: 0,
          rounded_areas: 0,
        },
      }
      dirtySinceCheck.value = false
      step.value = 4
      persistDraft()
      return
    }
    applyError.value = errLike.message || session.t('setup.errors.applyFailed')
  } finally {
    applying.value = false
  }
}

const canProceedNext = computed<boolean>(() => {
  if (step.value === 1) return true
  if (step.value === 2) {
    if (source.value === 'REGISTER') return registerHasBlock.value
    if (source.value === 'COUNT') return apartmentsCount.value >= 1 && apartmentsCount.value <= 1000
    return rows.value.length > 0
  }
  if (step.value === 3) return !drafting.value
  if (step.value === 4) {
    return Boolean(lastCheck.value?.ok && !dirtySinceCheck.value && !checking.value)
  }
  return false
})
</script>

<template>
  <div class="w-full max-w-[1360px] mx-auto px-gutter py-space-lg space-y-6">
    <!-- Narrow Screen Gate (computer only, #076) -->
    <div
      v-if="!isDesktop"
      data-testid="setup-desktop-only-notice"
      class="rounded-xl bg-surface-container-lowest border border-outline-variant/45 p-8 text-center space-y-4 max-w-md mx-auto"
    >
      <div class="w-12 h-12 rounded-xl bg-primary-fixed text-on-primary-fixed mx-auto flex items-center justify-center">
        <span class="material-symbols-outlined text-[26px]" aria-hidden="true">desktop_windows</span>
      </div>
      <h1 class="font-headline-md text-xl font-bold text-on-surface">
        {{ session.t('setup.desktopOnlyTitle') }}
      </h1>
      <p class="text-sm text-on-surface-variant leading-relaxed">
        {{ session.t('setup.desktopOnlyDesc') }}
      </p>
      <code class="block px-3 py-2 rounded-lg bg-surface-container-low text-xs font-mono text-on-surface break-all">
        {{ currentPageUrl }}
      </code>
    </div>

    <!-- Loading Gate -->
    <div v-else-if="setupLoading && !setupState" class="py-8">
      <BaseSkeleton :lines="6" />
    </div>

    <!-- Already Set Up Banner -->
    <div
      v-else-if="alreadySetupBanner"
      role="status"
      class="rounded-xl bg-secondary-container/40 border border-secondary/30 p-6 text-center text-sm font-semibold text-on-surface"
    >
      {{ alreadySetupBanner }}
    </div>

    <!-- Main Desktop Wizard -->
    <template v-else>
      <div class="space-y-4">
        <div class="flex items-center justify-between gap-4">
          <div>
            <span class="text-[11px] font-bold uppercase tracking-widest text-primary block">
              {{ session.buildingName || session.t('dashboard.portalBadge') }}
            </span>
            <h1 class="font-headline-lg text-2xl font-bold text-on-surface tracking-tight">
              {{ session.t('setup.title') }}
            </h1>
          </div>
        </div>

        <!-- Stepper -->
        <nav
          v-if="step < 6"
          aria-label="Setup steps"
          class="flex flex-wrap items-center gap-2 rounded-xl bg-surface-container-lowest border border-outline-variant/35 p-3"
        >
          <div
            v-for="(item, idx) in stepItems"
            :key="item.id"
            class="flex items-center gap-2 text-xs font-semibold"
          >
            <span
              class="w-6 h-6 rounded-full flex items-center justify-center text-[11px] font-bold"
              :class="
                step === item.id
                  ? 'bg-primary text-on-primary'
                  : step > item.id
                    ? 'bg-secondary-container text-on-secondary-container'
                    : 'bg-surface-container text-on-surface-variant'
              "
            >
              {{ idx + 1 }}
            </span>
            <span :class="step === item.id ? 'text-on-surface' : 'text-on-surface-variant'">
              {{ item.label }}
            </span>
            <span
              v-if="idx < stepItems.length - 1"
              class="text-outline-variant/60 mx-1"
              aria-hidden="true"
            >
              →
            </span>
          </div>
        </nav>
      </div>

      <!-- Step Content -->
      <SetupStepRegister
        v-if="step === 1"
        :has-block="registerHasBlock"
        :refreshing="setupLoading"
        @refresh="refreshSetupState()"
      />

      <SetupStepSource
        v-else-if="step === 2"
        :source="source"
        :apartments-count="apartmentsCount"
        :register-enabled="registerEnabled"
        :register-has-block="registerHasBlock"
        :columns="columns"
        :uploading="uploading"
        :downloading-template="downloadingTemplate"
        :upload-error="uploadError"
        @update:source="source = $event; persistDraft()"
        @update:apartments-count="apartmentsCount = $event"
        @download-template="handleDownloadTemplate"
        @upload-csv="handleUploadCsv"
      />

      <SetupStepOptions
        v-else-if="step === 3"
        :apartments-count="apartmentsCount"
        :is-register-source="source === 'REGISTER'"
        :entrances-count="entrancesCount"
        :entrance-ranges="entranceRanges"
        :parking-count="parkingCount"
        :garages-count="garagesCount"
        :meter-selections="meterSelections"
        :building-meters="buildingMeters"
        :resources="resources"
        :entrances-error="entrancesError"
        :meters-error="metersError"
        @update:entrances-count="entrancesCount = $event"
        @update:entrance-ranges="entranceRanges = $event; persistDraft()"
        @update:parking-count="parkingCount = $event; persistDraft()"
        @update:garages-count="garagesCount = $event; persistDraft()"
        @update:meter-selections="meterSelections = $event; persistDraft()"
        @update:building-meters="buildingMeters = $event; persistDraft()"
      />

      <SetupStepTable
        v-else-if="step === 4"
        :rows="rows"
        :columns="columns"
        :resources="resources"
        :check-result="lastCheck"
        :checking="checking"
        :dirty-since-check="dirtySinceCheck"
        :from-uploaded-csv="fromUploadedCsv"
        :left-out="leftOut"
        :ignored-columns="ignoredColumns"
        @update-cell="onUpdateCell"
        @paste-column="onPasteColumn"
        @add-meter="onAddMeter"
        @delete-meter="onDeleteMeter"
        @delete-object="onDeleteObject"
        @add-object="onAddObject"
        @add-building-meter="onAddBuildingMeter"
        @bulk-fill-location="onBulkFillLocation"
        @bulk-set-unit="onBulkSetUnit"
        @download-csv="onDownloadCurrentCsv"
        @dismiss-left-out="leftOut = []"
      />

      <SetupStepReview
        v-else-if="step === 5"
        :counts="lastCheck?.counts || {}"
        :warnings="lastCheck?.warnings || []"
        :warnings-acknowledged="warningsAcknowledged"
        :applying="applying"
        :apply-error="applyError"
        @update:warnings-acknowledged="warningsAcknowledged = $event; persistDraft()"
        @apply="handleApply"
      />

      <SetupStepDone
        v-else-if="step === 6"
        :counts="doneCounts || lastCheck?.counts || {}"
      />

      <div
        v-if="draftError"
        role="alert"
        class="rounded-xl bg-error-container/25 border border-error/40 px-4 py-3 text-sm text-error font-medium"
      >
        {{ draftError }}
      </div>

      <!-- Back / Next Footer Bar -->
      <div
        v-if="step < 6"
        class="pt-4 border-t border-outline-variant/35 flex items-center justify-between gap-3"
      >
        <button
          v-if="step > (registerEnabled ? 1 : 2)"
          type="button"
          data-testid="setup-back-btn"
          class="px-4 py-2.5 rounded-lg bg-surface-container hover:bg-surface-container-high text-sm font-semibold text-on-surface inline-flex items-center gap-1.5 cursor-pointer"
          @click="handleBack"
        >
          <span class="material-symbols-outlined text-[16px]" aria-hidden="true">arrow_back</span>
          <span>{{ session.t('setup.nav.back') }}</span>
        </button>
        <div v-else />

        <button
          v-if="step < 5"
          type="button"
          data-testid="setup-next-btn"
          :disabled="!canProceedNext"
          class="px-5 py-2.5 rounded-lg bg-primary text-on-primary text-sm font-semibold hover:bg-primary-container transition-colors disabled:opacity-50 inline-flex items-center gap-1.5 cursor-pointer"
          @click="handleNext"
        >
          <span>
            {{
              drafting
                ? session.t('setup.nav.buildingDraft')
                : step === 1 && !registerHasBlock
                  ? session.t('setup.nav.skip')
                  : session.t('setup.nav.next')
            }}
          </span>
          <span class="material-symbols-outlined text-[16px]" aria-hidden="true">arrow_forward</span>
        </button>
      </div>
    </template>
  </div>
</template>
