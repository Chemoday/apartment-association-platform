<script setup lang="ts">
import { useSessionStore } from '@/stores/session.js'
import type { ResourceInfo } from '@/api/schema.js'
import type { EntranceRange, MeterSelection } from '@/utils/setupWizard.js'

const props = defineProps<{
  apartmentsCount: number
  isRegisterSource: boolean
  entrancesCount: number
  entranceRanges: EntranceRange[]
  parkingCount: number
  garagesCount: number
  meterSelections: MeterSelection[]
  buildingMeters: boolean
  resources: ResourceInfo[]
  entrancesError: string
  metersError: string
}>()

const emit = defineEmits<{
  (e: 'update:entrancesCount', val: number): void
  (e: 'update:entranceRanges', val: EntranceRange[]): void
  (e: 'update:parkingCount', val: number): void
  (e: 'update:garagesCount', val: number): void
  (e: 'update:meterSelections', val: MeterSelection[]): void
  (e: 'update:buildingMeters', val: boolean): void
}>()

const session = useSessionStore()

function onEntrancesCountChange(evt: Event) {
  const val = Math.max(1, Math.min(99, Math.floor(Number((evt.target as HTMLInputElement).value) || 1)))
  emit('update:entrancesCount', val)
}

function updateRange(index: number, field: 'from' | 'to', rawVal: string) {
  const num = Math.max(1, Math.floor(Number(rawVal) || 1))
  const next = props.entranceRanges.map((r, i) => (i === index ? { ...r, [field]: num } : r))
  emit('update:entranceRanges', next)
}

function onParkingChange(evt: Event) {
  const val = Math.max(0, Math.min(1000, Math.floor(Number((evt.target as HTMLInputElement).value) || 0)))
  emit('update:parkingCount', val)
}

function onGaragesChange(evt: Event) {
  const val = Math.max(0, Math.min(1000, Math.floor(Number((evt.target as HTMLInputElement).value) || 0)))
  emit('update:garagesCount', val)
}

function toggleMeter(idx: number) {
  const next = props.meterSelections.map((m, i) =>
    i === idx ? { ...m, enabled: !m.enabled } : m,
  )
  emit('update:meterSelections', next)
}

function updateMeterCount(idx: number, rawVal: string) {
  const count = Math.max(1, Math.min(4, Math.floor(Number(rawVal) || 1)))
  const next = props.meterSelections.map((m, i) => (i === idx ? { ...m, count } : m))
  emit('update:meterSelections', next)
}

function resourceLabel(type: string): string {
  const key = `resources.${type}`
  const tr = session.t(key)
  return tr && tr !== key ? tr : type
}
</script>

<template>
  <div class="space-y-6">
    <div class="space-y-1">
      <h2 class="font-headline-md text-xl font-bold text-on-surface">
        {{ session.t('setup.step3.title') }}
      </h2>
      <p class="text-sm text-on-surface-variant">
        {{ session.t('setup.step3.subtitle') }}
      </p>
    </div>

    <!-- Entrances -->
    <div class="rounded-xl bg-surface-container-lowest border border-outline-variant/40 p-5 space-y-4">
      <div class="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
        <div>
          <h3 class="font-title-sm text-sm font-bold text-on-surface">
            {{ session.t('setup.step3.entrancesTitle') }}
          </h3>
          <p class="text-xs text-on-surface-variant mt-0.5">
            {{ session.t('setup.step3.entrancesHint') }}
          </p>
        </div>
        <div class="flex items-center gap-2">
          <label for="setup-entrances-count" class="text-xs font-semibold text-on-surface">
            {{ session.t('setup.step3.entrancesCountLabel') }}
          </label>
          <input
            id="setup-entrances-count"
            data-testid="setup-entrances-count-input"
            type="number"
            min="1"
            max="99"
            :value="entrancesCount"
            class="w-20 px-3 py-1.5 rounded-lg bg-surface-container-low border border-outline-variant/50 text-sm font-semibold text-on-surface"
            @input="onEntrancesCountChange"
          />
        </div>
      </div>

      <div v-if="entrancesCount > 1" class="grid grid-cols-1 md:grid-cols-2 gap-3 pt-1">
        <div
          v-for="(r, idx) in entranceRanges"
          :key="r.entrance"
          class="flex items-center gap-2.5 p-3 rounded-lg bg-surface-container-low border border-outline-variant/30 text-xs"
        >
          <span class="font-bold text-on-surface shrink-0">
            {{ session.t('setup.step3.entranceRowLabel', { number: r.entrance }) }}
          </span>
          <span class="text-on-surface-variant">{{ session.t('setup.step3.fromPosition') }}</span>
          <input
            type="number"
            min="1"
            :max="Math.max(1, apartmentsCount)"
            :value="r.from"
            class="w-16 px-2 py-1 rounded bg-surface-container-lowest border border-outline-variant/50 text-xs font-semibold text-on-surface"
            @input="updateRange(idx, 'from', ($event.target as HTMLInputElement).value)"
          />
          <span class="text-on-surface-variant">{{ session.t('setup.step3.toPosition') }}</span>
          <input
            type="number"
            min="1"
            :max="Math.max(1, apartmentsCount)"
            :value="r.to"
            class="w-16 px-2 py-1 rounded bg-surface-container-lowest border border-outline-variant/50 text-xs font-semibold text-on-surface"
            @input="updateRange(idx, 'to', ($event.target as HTMLInputElement).value)"
          />
        </div>
      </div>

      <p v-if="entrancesError" role="alert" class="text-xs font-semibold text-error">
        {{ entrancesError }}
      </p>
    </div>

    <!-- Parking & Garages -->
    <div class="rounded-xl bg-surface-container-lowest border border-outline-variant/40 p-5 grid grid-cols-1 sm:grid-cols-2 gap-4">
      <div class="space-y-1.5">
        <label for="setup-parking-count" class="block text-sm font-bold text-on-surface">
          {{ session.t('setup.step3.parkingLabel') }}
        </label>
        <p class="text-xs text-on-surface-variant">
          {{ session.t('setup.step3.parkingHint') }}
        </p>
        <input
          id="setup-parking-count"
          data-testid="setup-parking-count-input"
          type="number"
          min="0"
          max="1000"
          :value="parkingCount"
          class="w-32 px-3 py-2 rounded-lg bg-surface-container-low border border-outline-variant/50 text-sm font-semibold text-on-surface"
          @input="onParkingChange"
        />
      </div>

      <div class="space-y-1.5">
        <label for="setup-garages-count" class="block text-sm font-bold text-on-surface">
          {{ session.t('setup.step3.garagesLabel') }}
        </label>
        <p class="text-xs text-on-surface-variant">
          {{ session.t('setup.step3.garagesHint') }}
        </p>
        <input
          id="setup-garages-count"
          data-testid="setup-garages-count-input"
          type="number"
          min="0"
          max="1000"
          :value="garagesCount"
          class="w-32 px-3 py-2 rounded-lg bg-surface-container-low border border-outline-variant/50 text-sm font-semibold text-on-surface"
          @input="onGaragesChange"
        />
      </div>
    </div>

    <!-- Apartment Meters & Building Meters -->
    <div class="rounded-xl bg-surface-container-lowest border border-outline-variant/40 p-5 space-y-4">
      <div>
        <h3 class="font-title-sm text-sm font-bold text-on-surface">
          {{ session.t('setup.step3.metersTitle') }}
        </h3>
        <p class="text-xs text-on-surface-variant mt-0.5">
          {{ session.t('setup.step3.metersHint') }}
        </p>
      </div>

      <div class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
        <div
          v-for="(m, idx) in meterSelections"
          :key="m.type"
          class="p-3 rounded-lg border flex items-center justify-between gap-2 transition-colors"
          :class="
            m.enabled
              ? 'border-primary/40 bg-primary-fixed/20'
              : 'border-outline-variant/35 bg-surface-container-low'
          "
        >
          <label class="flex items-center gap-2 text-xs font-semibold text-on-surface cursor-pointer select-none">
            <input
              type="checkbox"
              :checked="m.enabled"
              class="w-4 h-4 accent-primary cursor-pointer"
              @change="toggleMeter(idx)"
            />
            <span>{{ resourceLabel(m.type) }}</span>
          </label>
          <div v-if="m.enabled" class="flex items-center gap-1.5">
            <span class="text-[11px] text-on-surface-variant">×</span>
            <select
              :value="m.count"
              :aria-label="resourceLabel(m.type)"
              class="px-2 py-1 rounded bg-surface-container-lowest border border-outline-variant/50 text-xs font-semibold text-on-surface"
              @change="updateMeterCount(idx, ($event.target as HTMLSelectElement).value)"
            >
              <option v-for="n in [1, 2, 3, 4]" :key="n" :value="n">{{ n }}</option>
            </select>
          </div>
        </div>
      </div>

      <p v-if="metersError" role="alert" class="text-xs font-semibold text-error">
        {{ metersError }}
      </p>

      <label class="pt-3 border-t border-outline-variant/25 flex items-center gap-2.5 text-sm text-on-surface cursor-pointer select-none">
        <input
          type="checkbox"
          data-testid="setup-building-meters-checkbox"
          :checked="buildingMeters"
          class="w-4 h-4 accent-primary cursor-pointer"
          @change="$emit('update:buildingMeters', ($event.target as HTMLInputElement).checked)"
        />
        <span>{{ session.t('setup.step3.buildingMetersLabel') }}</span>
      </label>
    </div>
  </div>
</template>
