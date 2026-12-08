<script setup lang="ts">
import { computed } from 'vue'
import type {
  ApartmentMeterHistory,
  ApartmentReading,
  DashboardMeter,
  PeriodDTO,
} from '@/api/schema.js'
import { useSessionStore } from '@/stores/session.js'
import { formatMonthName, formatPeriodLabel } from '@/utils/dates.js'
import { formatSignedDelta, toScaledBigInt } from '@/utils/meterValue.js'
import { getResourceChartStyle } from '@/utils/consumption.js'
import BaseSkeleton from '@/components/base/BaseSkeleton.vue'
import StatusChip from '@/components/domain/StatusChip.vue'

const props = withDefaults(
  defineProps<{
    meter: DashboardMeter
    meterHistory?: ApartmentMeterHistory | null
    periods?: PeriodDTO[]
    loading?: boolean
    liveDelta?: string | null
    activePeriodCode?: string
  }>(),
  {
    meterHistory: null,
    periods: () => [],
    loading: false,
    liveDelta: null,
    activePeriodCode: '',
  },
)

const emit = defineEmits<{
  'open-history': [readingId: string, label: string]
}>()

const session = useSessionStore()

const displayUnit = computed(() => {
  const unitKey = `units.${props.meter.unit}`
  const translated = session.t(unitKey)
  if (translated && translated !== unitKey) return translated
  return props.meter.unit === 'm3' ? 'm³' : props.meter.unit
})

const resourceLabel = computed(() => {
  switch (props.meter.resource_type as string) {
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
      const key = `resources.${props.meter.resource_type}`
      const translated = session.t(key)
      return translated && translated !== key ? translated : props.meter.resource_type
    }
  }
})

const chartStyle = computed(() => getResourceChartStyle(props.meter.resource_type))

const readingsByPeriod = computed(() => {
  const map = new Map<string, ApartmentReading>()
  for (const r of props.meterHistory?.readings || []) {
    map.set(r.period_code, r)
  }
  return map
})

const historyRows = computed(() => {
  const list = [...(props.meterHistory?.readings || [])]
  list.sort((a, b) => b.period_code.localeCompare(a.period_code))
  return list
})

interface ChartPoint {
  periodCode: string
  shortLabel: string
  numericVal: number | null
  valueStr: string
  isDraft: boolean
  isOpen: boolean
  isEstimated: boolean
}

const chartPoints = computed<ChartPoint[]>(() => {
  const sortedPeriods = [...props.periods].sort((a, b) => a.period_code.localeCompare(b.period_code))
  const visible = sortedPeriods.slice(-12)
  return visible.map((p) => {
    const reading = readingsByPeriod.value.get(p.period_code)
    let rawDelta: string | null =
      reading && reading.previous_origin !== 'START' ? reading.consumption_delta : null
    let isDraft = false
    if (
      p.period_code === props.activePeriodCode &&
      props.liveDelta &&
      !props.liveDelta.startsWith('-')
    ) {
      if (!reading || reading.consumption_delta !== props.liveDelta) {
        rawDelta = props.liveDelta
        isDraft = true
      }
    }
    const scaled = rawDelta !== null ? toScaledBigInt(rawDelta) : null
    const numericVal = scaled !== null && scaled >= 0n ? Number(scaled) / 1000 : null
    return {
      periodCode: p.period_code,
      shortLabel: formatMonthName(p.period_code, session.lang, { capitalize: true }).slice(0, 3),
      numericVal,
      valueStr: rawDelta ?? '0.000',
      isDraft,
      isOpen: p.status === 'OPEN_FOR_RESIDENTS',
      isEstimated: reading?.source === 'AUTO_ESTIMATED',
    }
  })
})

const svgLayout = computed(() => {
  const pts = chartPoints.value
  const W = 440
  const H = 166
  const padL = 34
  const padR = 10
  const padT = 18
  const padB = 26
  const plotW = W - padL - padR
  const plotH = H - padT - padB

  let maxVal = 1
  for (const pt of pts) {
    if (pt.numericVal !== null && pt.numericVal > maxVal) {
      maxVal = pt.numericVal
    }
  }
  maxVal = maxVal * 1.18

  const step = pts.length > 0 ? plotW / pts.length : plotW
  const barW = Math.min(26, Math.max(10, step * 0.56))

  const bars = pts.map((pt, idx) => {
    const cx = padL + step * idx + step / 2
    const x = cx - barW / 2
    const h = pt.numericVal !== null ? Math.max(3, (pt.numericVal / maxVal) * plotH) : 0
    const y = padT + plotH - h
    return {
      ...pt,
      cx,
      x,
      y,
      w: barW,
      h,
      baseY: padT + plotH,
    }
  })

  const gridLines = [0, 1, 2, 3].map((g) => {
    const y = padT + (plotH * g) / 3
    const val = (maxVal * (3 - g)) / 3
    return {
      y,
      label: val >= 20 ? val.toFixed(0) : val.toFixed(1),
    }
  })

  return { W, H, padL, padR, bars, gridLines }
})

function rowStatus(r: ApartmentReading): string {
  if (r.is_anomaly_confirmed) return 'ANOMALY_CONFIRMED'
  if (r.source === 'ADMIN_OVERRIDE') return 'ADMIN_OVERRIDE'
  if (r.source === 'AUTO_ESTIMATED') return 'AUTO_ESTIMATED'
  return 'SUBMITTED'
}
</script>

<template>
  <div class="grid grid-cols-1 xl:grid-cols-2 gap-space-md mt-space-md" data-testid="meter-inline-inspector">
    <!-- Left Card: Per-Meter Visible Periods Bar Chart -->
    <div class="bg-surface-container-lowest rounded-[var(--radius-card)] border border-outline-variant/45 p-space-md shadow-card flex flex-col justify-between gap-3">
      <div class="flex items-center justify-between gap-2">
        <h3 class="font-headline-md text-sm font-semibold text-on-surface">
          {{ session.t('readings.inlineTrendTitle', { count: chartPoints.length }) }}
        </h3>
        <span class="text-[11px] font-mono text-on-surface-variant">
          {{ displayUnit }}
        </span>
      </div>

      <div v-if="loading" class="py-4">
        <BaseSkeleton :lines="3" />
      </div>

      <div
        v-else-if="chartPoints.length === 0"
        class="py-8 text-center text-xs text-on-surface-variant"
      >
        {{ session.t('readings.inlineTrendNoData') }}
      </div>

      <div v-else class="w-full overflow-x-auto">
        <svg
          :viewBox="`0 0 ${svgLayout.W} ${svgLayout.H}`"
          class="w-full min-w-[300px] h-auto block"
          role="img"
          :aria-label="resourceLabel"
        >
          <g v-for="(gl, idx) in svgLayout.gridLines" :key="idx">
            <line
              :x1="svgLayout.padL"
              :y1="gl.y"
              :x2="svgLayout.W - svgLayout.padR"
              :y2="gl.y"
              class="stroke-outline-variant/60"
              stroke-dasharray="3 3"
              stroke-width="1"
            />
            <text
              :x="svgLayout.padL - 5"
              :y="gl.y + 3"
              text-anchor="end"
              font-size="9.5"
              class="fill-on-surface-variant font-mono"
            >
              {{ gl.label }}
            </text>
          </g>

          <g v-for="(bar, bIdx) in svgLayout.bars" :key="bar.periodCode">
            <rect
              v-if="bar.numericVal === null"
              :x="bar.x"
              :y="bar.baseY - 7"
              :width="bar.w"
              height="7"
              rx="2"
              fill="none"
              class="stroke-outline-variant"
              stroke-dasharray="3 2"
            />
            <template v-else>
              <rect
                :x="bar.x"
                :y="bar.y"
                :width="bar.w"
                :height="bar.h"
                rx="3"
                :class="[chartStyle.barClass, bar.isEstimated ? 'opacity-55' : bar.isDraft ? 'opacity-75' : 'opacity-90']"
              />
              <rect
                v-if="bar.isDraft"
                :x="bar.x - 1.5"
                :y="bar.y - 1.5"
                :width="bar.w + 3"
                :height="bar.h + 3"
                rx="4"
                fill="none"
                stroke="var(--color-warning)"
                stroke-width="1.5"
                stroke-dasharray="3 2"
              />
              <text
                v-if="bar.isOpen || bIdx === svgLayout.bars.length - 1"
                :x="bar.cx"
                :y="bar.y - 4"
                text-anchor="middle"
                font-size="9.5"
                font-weight="700"
                class="fill-on-surface font-mono"
              >
                {{ bar.numericVal >= 20 ? bar.numericVal.toFixed(1) : bar.numericVal.toFixed(2) }}
              </text>
            </template>

            <text
              :x="bar.cx"
              :y="svgLayout.H - 8"
              text-anchor="middle"
              font-size="9.5"
              :font-weight="bar.isOpen ? '700' : '500'"
              :class="bar.isOpen ? 'fill-primary' : 'fill-on-surface-variant'"
            >
              {{ bar.shortLabel }}
            </text>
          </g>
        </svg>
      </div>

      <p class="text-[11px] text-on-surface-variant border-t border-outline-variant/30 pt-2">
        {{ session.t('readings.inlineHistoryRestricted') }}
      </p>
    </div>

    <!-- Right Card: Inline Per-Meter History List -->
    <div class="bg-surface-container-lowest rounded-[var(--radius-card)] border border-outline-variant/45 p-space-md shadow-card flex flex-col gap-3">
      <div class="flex items-center justify-between gap-2">
        <h3 class="font-headline-md text-sm font-semibold text-on-surface">
          {{ session.t('readings.inlineHistoryTitle') }}
        </h3>
        <span class="text-[11px] text-on-surface-variant font-mono">
          {{ historyRows.length }}
        </span>
      </div>

      <div v-if="loading" class="py-4">
        <BaseSkeleton :lines="3" />
      </div>

      <div
        v-else-if="historyRows.length === 0"
        class="py-8 text-center text-xs text-on-surface-variant"
      >
        {{ session.t('readings.inlineHistoryEmpty') }}
      </div>

      <div v-else class="divide-y divide-outline-variant/30 max-h-[240px] overflow-y-auto pr-1">
        <div
          v-for="row in historyRows"
          :key="row.reading_id"
          class="py-2 flex items-center justify-between gap-2 text-xs"
        >
          <div class="min-w-0">
            <div class="flex items-center gap-2 flex-wrap">
              <span class="font-semibold text-on-surface">
                {{ formatPeriodLabel(row.period_code, session.lang) }}
              </span>
              <span class="font-mono tabular-nums text-on-surface-variant">
                {{ row.value }} {{ displayUnit }}
              </span>
            </div>
            <div class="mt-1 flex items-center gap-1.5 flex-wrap">
              <StatusChip :status="rowStatus(row)" />
              <span
                v-if="row.previous_origin !== 'START'"
                class="font-mono tabular-nums text-[11px] font-semibold text-primary"
              >
                {{ formatSignedDelta(row.consumption_delta) }} {{ displayUnit }}
              </span>
            </div>
          </div>

          <button
            type="button"
            class="px-2.5 py-1.5 rounded-[var(--radius-control)] border border-outline-variant/50 bg-surface-container-low text-[11px] font-semibold text-on-surface hover:bg-surface-container transition-colors shrink-0 cursor-pointer"
            @click="
              emit(
                'open-history',
                row.reading_id,
                meter.location_label ? `${resourceLabel} (${meter.location_label})` : resourceLabel,
              )
            "
          >
            {{ session.t('readings.inlineHistoryOpenAudit') }}
          </button>
        </div>
      </div>
    </div>
  </div>
</template>
