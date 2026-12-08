<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import { useSessionStore } from '@/stores/session.js'
import type {
  CheckResponse,
  ColumnInfo,
  LeftOutView,
  ObjectKind,
  ProblemView,
  ResourceInfo,
  ResourceType,
  SetupRow,
} from '@/api/schema.js'
import {
  formatSetupProblemMessage,
  formatSetupWarningMessage,
  getRowObjectKey,
  isBuildingMeterRow,
  normalizeSetupKind,
  resolveRowDisplayLabel,
} from '@/utils/setupWizard.js'

const ROW_HEIGHT_PX = 48
const VIRTUAL_THRESHOLD = 150
const OVERSCAN_ROWS = 12

const props = defineProps<{
  rows: SetupRow[]
  columns: ColumnInfo[]
  resources: ResourceInfo[]
  checkResult: CheckResponse | null
  checking: boolean
  dirtySinceCheck: boolean
  fromUploadedCsv: boolean
  leftOut: LeftOutView[]
  ignoredColumns: string[]
}>()

const emit = defineEmits<{
  (e: 'update-cell', refNum: number, column: string, value: string): void
  (e: 'paste-column', refNum: number, column: string, text: string): void
  (e: 'add-meter', refNum: number): void
  (e: 'delete-meter', refNum: number): void
  (e: 'delete-object', refNum: number): void
  (e: 'add-object', kind: ObjectKind): void
  (e: 'add-building-meter'): void
  (e: 'bulk-fill-location', resource: ResourceType, location: string): void
  (e: 'bulk-set-unit', resource: ResourceType, unit: string): void
  (e: 'download-csv'): void
  (e: 'dismiss-left-out'): void
}>()

const session = useSessionStore()
const scrollBoxRef = ref<HTMLElement | null>(null)
const scrollTop = ref<number>(0)
const warningsExpanded = ref<boolean>(false)
const bulkOpen = ref<boolean>(false)
const bulkResource = ref<ResourceType>('HOT_WATER')
const bulkLocation = ref<string>('')
const bulkUnitResource = ref<ResourceType>('ELECTRICITY')
const bulkUnit = ref<string>('kWh')

const resourceMap = computed(() => new Map(props.resources.map((r) => [r.type, r])))

// Split object rows and building meter rows while keeping each row's original ref
const objectRows = computed(() => props.rows.filter((r) => !isBuildingMeterRow(r)))
const buildingMeterRows = computed(() => props.rows.filter((r) => isBuildingMeterRow(r)))

// Index problems by `${ref}::${column}` and collect global (`ref === 0`) problems
const problemsByCell = computed(() => {
  const map = new Map<string, ProblemView[]>()
  for (const p of props.checkResult?.problems || []) {
    if (p.ref === 0) continue
    const k = `${p.ref}::${p.column}`
    const arr = map.get(k)
    if (arr) arr.push(p)
    else map.set(k, [p])
  }
  return map
})

const globalProblems = computed(() =>
  (props.checkResult?.problems || []).filter((p) => p.ref === 0),
)

const allProblems = computed(() => props.checkResult?.problems || [])
const warnings = computed(() => props.checkResult?.warnings || [])
const counts = computed(() => props.checkResult?.counts || null)

// Virtualization for objectRows when > VIRTUAL_THRESHOLD
const useVirtual = computed(() => objectRows.value.length > VIRTUAL_THRESHOLD)
const visibleWindow = computed(() => {
  const list = objectRows.value
  if (!useVirtual.value) {
    return { start: 0, end: list.length, topPad: 0, bottomPad: 0 }
  }
  const viewportHeight = 560
  const start = Math.max(0, Math.floor(scrollTop.value / ROW_HEIGHT_PX) - OVERSCAN_ROWS)
  const visibleCount = Math.ceil(viewportHeight / ROW_HEIGHT_PX) + OVERSCAN_ROWS * 2
  const end = Math.min(list.length, start + visibleCount)
  return {
    start,
    end,
    topPad: start * ROW_HEIGHT_PX,
    bottomPad: Math.max(0, (list.length - end) * ROW_HEIGHT_PX),
  }
})

const visibleObjectRows = computed(() =>
  objectRows.value.slice(visibleWindow.value.start, visibleWindow.value.end),
)

function onTableScroll(evt: Event) {
  scrollTop.value = (evt.target as HTMLElement).scrollTop
}

function isRepeatedObjectRow(absoluteIndex: number): boolean {
  if (absoluteIndex <= 0) return false
  const prevKey = getRowObjectKey(objectRows.value[absoluteIndex - 1])
  const currKey = getRowObjectKey(objectRows.value[absoluteIndex])
  return Boolean(prevKey && currKey && prevKey === currKey)
}

function cellProblems(refNum: number, col: string): ProblemView[] {
  return problemsByCell.value.get(`${refNum}::${col}`) || []
}

function unitsForRow(row: SetupRow): string[] {
  const res = (row.cells.resource || '').trim().toUpperCase() as ResourceType
  return resourceMap.value.get(res)?.units || []
}

function placeholderForCell(row: SetupRow, col: string): string {
  const res = (row.cells.resource || '').trim().toUpperCase() as ResourceType
  const info = resourceMap.value.get(res)
  if (!info) return ''
  if (col === 'unit') return info.default_unit
  if (col === 'max_monthly_delta') {
    return isBuildingMeterRow(row) ? info.building_default_limit : info.default_limit
  }
  if (col === 'location') return 'Main'
  return ''
}

function handleCellPaste(evt: ClipboardEvent, refNum: number, col: string) {
  const text = evt.clipboardData?.getData('text/plain') || ''
  if (text.includes('\n')) {
    evt.preventDefault()
    emit('paste-column', refNum, col, text)
  }
}

async function scrollToProblem(p: ProblemView) {
  if (p.ref === 0) return
  const objIdx = objectRows.value.findIndex((r) => r.ref === p.ref)
  if (objIdx >= 0 && useVirtual.value && scrollBoxRef.value) {
    scrollBoxRef.value.scrollTop = Math.max(0, objIdx * ROW_HEIGHT_PX - 120)
    scrollTop.value = scrollBoxRef.value.scrollTop
    await nextTick()
  }
  const el = document.querySelector<HTMLElement>(
    `[data-setup-cell="${p.ref}::${p.column}"]`,
  )
  if (el) {
    el.scrollIntoView({ behavior: 'smooth', block: 'center', inline: 'center' })
    el.focus()
  }
}

function applyBulkLocation() {
  emit('bulk-fill-location', bulkResource.value, bulkLocation.value)
  bulkLocation.value = ''
}

function applyBulkUnit() {
  emit('bulk-set-unit', bulkUnitResource.value, bulkUnit.value)
}

const bulkUnitOptions = computed(() => {
  return resourceMap.value.get(bulkUnitResource.value)?.units || []
})

function onBulkUnitResourceChange(val: string) {
  const res = val as ResourceType
  bulkUnitResource.value = res
  const info = resourceMap.value.get(res)
  if (info) bulkUnit.value = info.default_unit
}

function formatProblemText(p: ProblemView): string {
  return formatSetupProblemMessage(p, props.rows, props.fromUploadedCsv, session.t)
}

function rowLabel(refNum: number): string {
  return resolveRowDisplayLabel(refNum, props.rows, props.fromUploadedCsv)
}

function resourceLabel(type: string): string {
  const key = `resources.${type}`
  const tr = session.t(key)
  return tr && tr !== key ? tr : type
}
</script>

<template>
  <div class="space-y-4">
    <!-- Top Status & Action Bar -->
    <div class="flex flex-wrap items-center justify-between gap-3 rounded-xl bg-surface-container-lowest border border-outline-variant/40 px-4 py-3">
      <div class="flex flex-wrap items-center gap-3">
        <!-- Live Check Status Pill -->
        <span
          data-testid="setup-check-status"
          class="inline-flex items-center gap-1.5 px-3 py-1 rounded-full text-xs font-bold"
          :class="
            checking || dirtySinceCheck
              ? 'bg-surface-container text-on-surface-variant'
              : checkResult?.ok
                ? 'bg-secondary-container text-on-secondary-container'
                : 'bg-error-container text-on-error-container'
          "
        >
          <span class="material-symbols-outlined text-[15px]" aria-hidden="true">
            {{
              checking || dirtySinceCheck
                ? 'sync'
                : checkResult?.ok
                  ? 'check_circle'
                  : 'error'
            }}
          </span>
          <span>
            {{
              checking || dirtySinceCheck
                ? session.t('setup.step4.statusChecking')
                : checkResult?.ok
                  ? session.t('setup.step4.statusAllGood')
                  : session.t('setup.step4.statusProblems', { count: allProblems.length })
            }}
          </span>
        </span>

        <!-- Summary Counts Line -->
        <span
          v-if="counts && checkResult?.ok"
          data-testid="setup-counts-summary"
          class="text-xs font-medium text-on-surface-variant"
        >
          {{
            session.t('setup.summaryLine', {
              apartments: counts.apartments ?? 0,
              parking: counts.parking ?? 0,
              garages: counts.garages ?? 0,
              apartmentMeters: counts.apartment_meters ?? 0,
              buildingMeters: counts.building_meters ?? 0,
            })
          }}
          <template v-if="(counts.rounded_areas ?? 0) > 0">
            · {{ session.t('setup.roundedAreasNote', { count: counts.rounded_areas }) }}
          </template>
        </span>
      </div>

      <div class="flex items-center gap-2">
        <button
          type="button"
          class="px-3 py-1.5 rounded-lg bg-surface-container hover:bg-surface-container-high text-xs font-semibold text-on-surface inline-flex items-center gap-1.5 cursor-pointer"
          @click="bulkOpen = !bulkOpen"
        >
          <span class="material-symbols-outlined text-[15px]" aria-hidden="true">auto_fix_high</span>
          <span>{{ session.t('setup.step4.bulkHelpersBtn') }}</span>
        </button>

        <button
          type="button"
          data-testid="setup-download-current-csv"
          class="px-3 py-1.5 rounded-lg bg-surface-container hover:bg-surface-container-high text-xs font-semibold text-on-surface inline-flex items-center gap-1.5 cursor-pointer"
          @click="$emit('download-csv')"
        >
          <span class="material-symbols-outlined text-[15px]" aria-hidden="true">download</span>
          <span>{{ session.t('setup.step4.downloadCsvBtn') }}</span>
        </button>
      </div>
    </div>

    <!-- Ignored Columns Notice (from CSV upload) -->
    <div
      v-if="ignoredColumns.length > 0"
      class="rounded-xl bg-surface-container-low border border-outline-variant/35 px-4 py-2.5 text-xs text-on-surface-variant"
    >
      {{ session.t('setup.step4.ignoredColumnsNote', { columns: ignoredColumns.join(', ') }) }}
    </div>

    <!-- Left-out Register Parts Notice -->
    <div
      v-if="leftOut.length > 0"
      class="rounded-xl bg-amber-50/90 dark:bg-amber-950/40 border border-amber-300 dark:border-amber-700/70 px-4 py-3 text-xs text-amber-950 dark:text-amber-100 flex items-center justify-between gap-3"
    >
      <span>
        {{ session.t('setup.step4.leftOutNote', { count: leftOut.length }) }}
      </span>
      <button
        type="button"
        class="text-xs font-semibold underline shrink-0 cursor-pointer"
        @click="$emit('dismiss-left-out')"
      >
        {{ session.t('common.dismiss') }}
      </button>
    </div>

    <!-- Bulk Helpers Drawer -->
    <div
      v-if="bulkOpen"
      class="rounded-xl bg-surface-container-low border border-outline-variant/40 p-4 grid grid-cols-1 lg:grid-cols-2 gap-4 text-xs"
    >
      <div class="flex flex-wrap items-center gap-2">
        <span class="font-semibold text-on-surface">{{ session.t('setup.step4.bulkLocationLabel') }}</span>
        <select
          v-model="bulkResource"
          class="px-2 py-1 rounded bg-surface-container-lowest border border-outline-variant/50 text-on-surface"
        >
          <option v-for="r in resources" :key="r.type" :value="r.type">
            {{ resourceLabel(r.type) }}
          </option>
        </select>
        <input
          v-model="bulkLocation"
          type="text"
          :placeholder="session.t('setup.step4.bulkLocationPlaceholder')"
          class="px-2.5 py-1 rounded bg-surface-container-lowest border border-outline-variant/50 text-on-surface w-36"
        />
        <button
          type="button"
          class="px-3 py-1 rounded bg-primary text-on-primary font-semibold cursor-pointer"
          @click="applyBulkLocation"
        >
          {{ session.t('setup.step4.bulkApplyBtn') }}
        </button>
      </div>

      <div class="flex flex-wrap items-center gap-2">
        <span class="font-semibold text-on-surface">{{ session.t('setup.step4.bulkUnitLabel') }}</span>
        <select
          :value="bulkUnitResource"
          class="px-2 py-1 rounded bg-surface-container-lowest border border-outline-variant/50 text-on-surface"
          @change="onBulkUnitResourceChange(($event.target as HTMLSelectElement).value)"
        >
          <option v-for="r in resources" :key="r.type" :value="r.type">
            {{ resourceLabel(r.type) }}
          </option>
        </select>
        <select
          v-model="bulkUnit"
          class="px-2 py-1 rounded bg-surface-container-lowest border border-outline-variant/50 text-on-surface"
        >
          <option v-for="u in bulkUnitOptions" :key="u" :value="u">{{ u }}</option>
        </select>
        <button
          type="button"
          class="px-3 py-1 rounded bg-primary text-on-primary font-semibold cursor-pointer"
          @click="applyBulkUnit"
        >
          {{ session.t('setup.step4.bulkApplyBtn') }}
        </button>
      </div>
    </div>

    <!-- Global (ref === 0) Problems -->
    <div
      v-if="globalProblems.length > 0"
      role="alert"
      class="rounded-xl bg-error-container/25 border border-error/40 px-4 py-3 text-xs text-error font-semibold space-y-1"
    >
      <div v-for="(gp, i) in globalProblems" :key="i">
        {{ formatProblemText(gp) }}
      </div>
    </div>

    <!-- Clickable Problem Jump List -->
    <div
      v-if="allProblems.length > 0"
      data-testid="setup-problems-list"
      class="rounded-xl bg-error-container/15 border border-error/30 px-4 py-3 text-xs space-y-2"
    >
      <div class="font-bold text-error">
        {{ session.t('setup.step4.problemsListTitle', { count: allProblems.length }) }}
      </div>
      <div class="flex flex-wrap gap-1.5">
        <button
          v-for="(p, idx) in allProblems.slice(0, 30)"
          :key="`${p.ref}-${p.column}-${idx}`"
          type="button"
          class="px-2.5 py-1 rounded-md bg-surface-container-lowest border border-error/35 text-error hover:bg-error-container/30 transition-colors cursor-pointer"
          @click="scrollToProblem(p)"
        >
          <template v-if="p.ref > 0">
            {{ session.t('setup.step4.problemJumpItem', { row: rowLabel(p.ref), column: p.column }) }}
          </template>
          <template v-else>
            {{ formatProblemText(p) }}
          </template>
        </button>
        <span v-if="allProblems.length > 30" class="self-center text-on-surface-variant px-1">
          +{{ allProblems.length - 30 }}
        </span>
      </div>
    </div>

    <!-- Collapsible Register Warnings -->
    <div
      v-if="warnings.length > 0"
      data-testid="setup-warnings-box"
      class="rounded-xl bg-amber-50/90 dark:bg-amber-950/40 border border-amber-300 dark:border-amber-700/70 px-4 py-3 text-xs text-amber-950 dark:text-amber-100"
    >
      <button
        type="button"
        class="w-full flex items-center justify-between gap-2 font-bold cursor-pointer"
        @click="warningsExpanded = !warningsExpanded"
      >
        <span class="flex items-center gap-1.5">
          <span class="material-symbols-outlined text-[16px]" aria-hidden="true">warning</span>
          <span>{{ session.t('setup.step4.warningsTitle', { count: warnings.length }) }}</span>
        </span>
        <span class="material-symbols-outlined text-[18px]" aria-hidden="true">
          {{ warningsExpanded ? 'expand_less' : 'expand_more' }}
        </span>
      </button>
      <ul v-if="warningsExpanded" class="mt-2 space-y-1 list-disc pl-5">
        <li v-for="(w, idx) in warnings" :key="idx">
          {{ formatSetupWarningMessage(w, session.t) }}
        </li>
      </ul>
    </div>

    <!-- Main Editable Table -->
    <div
      ref="scrollBoxRef"
      class="rounded-xl bg-surface-container-lowest border border-outline-variant/45 overflow-auto max-h-[65vh]"
      @scroll="onTableScroll"
    >
      <table class="w-full border-collapse text-xs">
        <thead class="sticky top-0 z-10 bg-surface-container text-on-surface-variant uppercase tracking-wider text-[11px] border-b border-outline-variant/40">
          <tr>
            <th class="px-2 py-2.5 text-left font-bold whitespace-nowrap w-12">#</th>
            <th
              v-for="col in columns"
              :key="col.name"
              class="px-2 py-2.5 text-left font-bold whitespace-nowrap"
            >
              <span>{{ col.name }}</span>
              <span v-if="col.required" class="text-error ml-0.5">*</span>
            </th>
            <th class="px-2 py-2.5 text-right font-bold whitespace-nowrap">
              {{ session.t('setup.step4.actionsCol') }}
            </th>
          </tr>
        </thead>

        <tbody class="divide-y divide-outline-variant/25">
          <tr v-if="visibleWindow.topPad > 0" aria-hidden="true">
            <td :colspan="columns.length + 2" :style="{ height: `${visibleWindow.topPad}px`, padding: 0 }" />
          </tr>

          <tr
            v-for="(row, localIdx) in visibleObjectRows"
            :key="row.ref"
            :data-setup-row="row.ref"
            class="align-top transition-colors"
            :class="
              isRepeatedObjectRow(visibleWindow.start + localIdx)
                ? 'bg-surface-container-low/40'
                : 'bg-surface-container-lowest'
            "
          >
            <td class="px-2 py-2 font-mono text-[11px] text-on-surface-variant whitespace-nowrap">
              {{ row.ref }}
            </td>

            <td v-for="col in columns" :key="col.name" class="px-1.5 py-1.5 min-w-[100px]">
              <!-- kind select -->
              <select
                v-if="col.name === 'kind'"
                :data-setup-cell="`${row.ref}::kind`"
                :value="row.cells.kind || 'APARTMENT'"
                class="w-full px-2 py-1 rounded border text-xs bg-surface-container-lowest text-on-surface"
                :class="[
                  cellProblems(row.ref, col.name).length > 0 ? 'border-error ring-1 ring-error/40' : 'border-outline-variant/45',
                  isRepeatedObjectRow(visibleWindow.start + localIdx) ? 'opacity-60' : '',
                ]"
                @change="$emit('update-cell', row.ref, 'kind', ($event.target as HTMLSelectElement).value)"
              >
                <option value="APARTMENT">APARTMENT</option>
                <option value="PARKING">PARKING</option>
                <option value="GARAGE">GARAGE</option>
              </select>

              <!-- resource select -->
              <select
                v-else-if="col.name === 'resource'"
                :data-setup-cell="`${row.ref}::resource`"
                :value="row.cells.resource || ''"
                class="w-full px-2 py-1 rounded border text-xs bg-surface-container-lowest text-on-surface"
                :class="cellProblems(row.ref, col.name).length > 0 ? 'border-error ring-1 ring-error/40' : 'border-outline-variant/45'"
                @change="$emit('update-cell', row.ref, 'resource', ($event.target as HTMLSelectElement).value)"
              >
                <option value="">—</option>
                <option v-for="r in resources" :key="r.type" :value="r.type">
                  {{ resourceLabel(r.type) }}
                </option>
              </select>

              <!-- unit select (depends on resource) -->
              <select
                v-else-if="col.name === 'unit'"
                :data-setup-cell="`${row.ref}::unit`"
                :value="row.cells.unit || ''"
                :disabled="!row.cells.resource"
                class="w-full px-2 py-1 rounded border text-xs bg-surface-container-lowest text-on-surface disabled:opacity-40"
                :class="cellProblems(row.ref, col.name).length > 0 ? 'border-error ring-1 ring-error/40' : 'border-outline-variant/45'"
                @change="$emit('update-cell', row.ref, 'unit', ($event.target as HTMLSelectElement).value)"
              >
                <option value="">{{ placeholderForCell(row, 'unit') || '—' }}</option>
                <option v-for="u in unitsForRow(row)" :key="u" :value="u">{{ u }}</option>
              </select>

              <!-- text input (never type="number" so decimal commas survive verbatim) -->
              <input
                v-else
                type="text"
                :data-setup-cell="`${row.ref}::${col.name}`"
                :value="row.cells[col.name] || ''"
                :placeholder="placeholderForCell(row, col.name)"
                :disabled="
                  col.name === 'entrance' &&
                  normalizeSetupKind(row.cells.kind) !== 'APARTMENT'
                "
                class="w-full px-2 py-1 rounded border text-xs bg-surface-container-lowest text-on-surface disabled:opacity-40"
                :class="[
                  cellProblems(row.ref, col.name).length > 0 ? 'border-error ring-1 ring-error/40' : 'border-outline-variant/45',
                  isRepeatedObjectRow(visibleWindow.start + localIdx) &&
                  ['apartment', 'entrance', 'floor', 'area_m2'].includes(col.name)
                    ? 'opacity-60'
                    : '',
                ]"
                @input="$emit('update-cell', row.ref, col.name, ($event.target as HTMLInputElement).value)"
                @paste="handleCellPaste($event, row.ref, col.name)"
              />

              <!-- Cell problems -->
              <div
                v-for="(p, pIdx) in cellProblems(row.ref, col.name)"
                :key="pIdx"
                class="text-[10px] leading-snug text-error font-medium mt-0.5"
              >
                {{ formatProblemText(p) }}
              </div>
            </td>

            <!-- Row actions -->
            <td class="px-2 py-1.5 text-right whitespace-nowrap">
              <div class="inline-flex items-center gap-1">
                <button
                  type="button"
                  :title="session.t('setup.step4.addMeterToObject')"
                  class="p-1 rounded hover:bg-surface-container text-primary cursor-pointer"
                  @click="$emit('add-meter', row.ref)"
                >
                  <span class="material-symbols-outlined text-[16px]" aria-hidden="true">add_circle</span>
                </button>
                <button
                  type="button"
                  :title="session.t('setup.step4.deleteMeterRow')"
                  class="p-1 rounded hover:bg-surface-container text-on-surface-variant hover:text-error cursor-pointer"
                  @click="$emit('delete-meter', row.ref)"
                >
                  <span class="material-symbols-outlined text-[16px]" aria-hidden="true">remove_circle</span>
                </button>
                <button
                  type="button"
                  :title="session.t('setup.step4.deleteObject')"
                  class="p-1 rounded hover:bg-error-container/40 text-error cursor-pointer"
                  @click="$emit('delete-object', row.ref)"
                >
                  <span class="material-symbols-outlined text-[16px]" aria-hidden="true">delete</span>
                </button>
              </div>
            </td>
          </tr>

          <tr v-if="visibleWindow.bottomPad > 0" aria-hidden="true">
            <td :colspan="columns.length + 2" :style="{ height: `${visibleWindow.bottomPad}px`, padding: 0 }" />
          </tr>

          <!-- Building Meters Section -->
          <tr v-if="buildingMeterRows.length > 0" class="bg-surface-container/60">
            <td :colspan="columns.length + 2" class="px-3 py-2 font-bold text-on-surface text-xs">
              {{ session.t('setup.step4.buildingMetersHeading') }}
            </td>
          </tr>

          <tr
            v-for="row in buildingMeterRows"
            :key="row.ref"
            :data-setup-row="row.ref"
            class="align-top bg-surface-container-low/50"
          >
            <td class="px-2 py-2 font-mono text-[11px] text-on-surface-variant whitespace-nowrap">
              {{ row.ref }}
            </td>

            <td v-for="col in columns" :key="col.name" class="px-1.5 py-1.5 min-w-[100px]">
              <template v-if="['apartment', 'entrance', 'floor', 'area_m2', 'kind'].includes(col.name)">
                <span class="text-on-surface-variant/50 px-2 py-1 block">—</span>
              </template>
              <select
                v-else-if="col.name === 'resource'"
                :data-setup-cell="`${row.ref}::resource`"
                :value="row.cells.resource || ''"
                class="w-full px-2 py-1 rounded border text-xs bg-surface-container-lowest text-on-surface"
                :class="cellProblems(row.ref, col.name).length > 0 ? 'border-error ring-1 ring-error/40' : 'border-outline-variant/45'"
                @change="$emit('update-cell', row.ref, 'resource', ($event.target as HTMLSelectElement).value)"
              >
                <option value="">—</option>
                <option v-for="r in resources" :key="r.type" :value="r.type">
                  {{ resourceLabel(r.type) }}
                </option>
              </select>
              <select
                v-else-if="col.name === 'unit'"
                :data-setup-cell="`${row.ref}::unit`"
                :value="row.cells.unit || ''"
                :disabled="!row.cells.resource"
                class="w-full px-2 py-1 rounded border text-xs bg-surface-container-lowest text-on-surface disabled:opacity-40"
                :class="cellProblems(row.ref, col.name).length > 0 ? 'border-error ring-1 ring-error/40' : 'border-outline-variant/45'"
                @change="$emit('update-cell', row.ref, 'unit', ($event.target as HTMLSelectElement).value)"
              >
                <option value="">{{ placeholderForCell(row, 'unit') || '—' }}</option>
                <option v-for="u in unitsForRow(row)" :key="u" :value="u">{{ u }}</option>
              </select>
              <input
                v-else
                type="text"
                :data-setup-cell="`${row.ref}::${col.name}`"
                :value="row.cells[col.name] || ''"
                :placeholder="placeholderForCell(row, col.name)"
                class="w-full px-2 py-1 rounded border text-xs bg-surface-container-lowest text-on-surface"
                :class="cellProblems(row.ref, col.name).length > 0 ? 'border-error ring-1 ring-error/40' : 'border-outline-variant/45'"
                @input="$emit('update-cell', row.ref, col.name, ($event.target as HTMLInputElement).value)"
              />

              <div
                v-for="(p, pIdx) in cellProblems(row.ref, col.name)"
                :key="pIdx"
                class="text-[10px] leading-snug text-error font-medium mt-0.5"
              >
                {{ formatProblemText(p) }}
              </div>
            </td>

            <td class="px-2 py-1.5 text-right whitespace-nowrap">
              <button
                type="button"
                :title="session.t('setup.step4.deleteMeterRow')"
                class="p-1 rounded hover:bg-error-container/40 text-error cursor-pointer"
                @click="$emit('delete-meter', row.ref)"
              >
                <span class="material-symbols-outlined text-[16px]" aria-hidden="true">delete</span>
              </button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <!-- Add Row Action Bar -->
    <div class="flex flex-wrap items-center gap-2">
      <button
        type="button"
        class="px-3 py-1.5 rounded-lg bg-surface-container hover:bg-surface-container-high text-xs font-semibold text-on-surface inline-flex items-center gap-1 cursor-pointer"
        @click="$emit('add-object', 'APARTMENT')"
      >
        <span class="material-symbols-outlined text-[15px]" aria-hidden="true">add</span>
        <span>{{ session.t('setup.step4.addApartmentBtn') }}</span>
      </button>
      <button
        type="button"
        class="px-3 py-1.5 rounded-lg bg-surface-container hover:bg-surface-container-high text-xs font-semibold text-on-surface inline-flex items-center gap-1 cursor-pointer"
        @click="$emit('add-object', 'PARKING')"
      >
        <span class="material-symbols-outlined text-[15px]" aria-hidden="true">add</span>
        <span>{{ session.t('setup.step4.addParkingBtn') }}</span>
      </button>
      <button
        type="button"
        class="px-3 py-1.5 rounded-lg bg-surface-container hover:bg-surface-container-high text-xs font-semibold text-on-surface inline-flex items-center gap-1 cursor-pointer"
        @click="$emit('add-object', 'GARAGE')"
      >
        <span class="material-symbols-outlined text-[15px]" aria-hidden="true">add</span>
        <span>{{ session.t('setup.step4.addGarageBtn') }}</span>
      </button>
      <button
        type="button"
        class="px-3 py-1.5 rounded-lg bg-surface-container hover:bg-surface-container-high text-xs font-semibold text-on-surface inline-flex items-center gap-1 cursor-pointer"
        @click="$emit('add-building-meter')"
      >
        <span class="material-symbols-outlined text-[15px]" aria-hidden="true">add</span>
        <span>{{ session.t('setup.step4.addBuildingMeterBtn') }}</span>
      </button>
    </div>
  </div>
</template>
