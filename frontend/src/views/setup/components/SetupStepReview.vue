<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useSessionStore } from '@/stores/session.js'
import type { RegisterWarningView, SetupCounts } from '@/api/schema.js'
import { formatSetupWarningMessage } from '@/utils/setupWizard.js'

const props = defineProps<{
  counts: SetupCounts
  warnings: RegisterWarningView[]
  warningsAcknowledged: boolean
  applying: boolean
  applyError: string
}>()

const emit = defineEmits<{
  (e: 'update:warningsAcknowledged', val: boolean): void
  (e: 'apply'): void
}>()

const session = useSessionStore()
const confirmOpen = ref<boolean>(false)

const canStart = computed<boolean>(
  () =>
    !props.applying &&
    (props.warnings.length === 0 || props.warningsAcknowledged),
)

function handleKeydown(evt: KeyboardEvent) {
  if (evt.key === 'Escape' && confirmOpen.value && !props.applying) {
    confirmOpen.value = false
  }
}

onMounted(() => {
  if (typeof window !== 'undefined') {
    window.addEventListener('keydown', handleKeydown)
  }
})

onBeforeUnmount(() => {
  if (typeof window !== 'undefined') {
    window.removeEventListener('keydown', handleKeydown)
  }
})

function confirmAndApply() {
  confirmOpen.value = false
  emit('apply')
}
</script>

<template>
  <div class="space-y-6">
    <div class="space-y-1">
      <h2 class="font-headline-md text-xl font-bold text-on-surface">
        {{ session.t('setup.step5.title') }}
      </h2>
      <p class="text-sm text-on-surface-variant">
        {{ session.t('setup.step5.subtitle') }}
      </p>
    </div>

    <!-- Counts Grid -->
    <div class="grid grid-cols-2 sm:grid-cols-5 gap-3">
      <div class="rounded-xl bg-surface-container-lowest border border-outline-variant/40 p-4">
        <span class="text-xs text-on-surface-variant block">{{ session.t('setup.counts.apartments') }}</span>
        <span class="font-headline-md text-2xl font-bold text-on-surface font-numeric-display">{{ counts.apartments ?? 0 }}</span>
      </div>
      <div class="rounded-xl bg-surface-container-lowest border border-outline-variant/40 p-4">
        <span class="text-xs text-on-surface-variant block">{{ session.t('setup.counts.parking') }}</span>
        <span class="font-headline-md text-2xl font-bold text-on-surface font-numeric-display">{{ counts.parking ?? 0 }}</span>
      </div>
      <div class="rounded-xl bg-surface-container-lowest border border-outline-variant/40 p-4">
        <span class="text-xs text-on-surface-variant block">{{ session.t('setup.counts.garages') }}</span>
        <span class="font-headline-md text-2xl font-bold text-on-surface font-numeric-display">{{ counts.garages ?? 0 }}</span>
      </div>
      <div class="rounded-xl bg-surface-container-lowest border border-outline-variant/40 p-4">
        <span class="text-xs text-on-surface-variant block">{{ session.t('setup.counts.apartmentMeters') }}</span>
        <span class="font-headline-md text-2xl font-bold text-on-surface font-numeric-display">{{ counts.apartment_meters ?? 0 }}</span>
      </div>
      <div class="rounded-xl bg-surface-container-lowest border border-outline-variant/40 p-4">
        <span class="text-xs text-on-surface-variant block">{{ session.t('setup.counts.buildingMeters') }}</span>
        <span class="font-headline-md text-2xl font-bold text-on-surface font-numeric-display">{{ counts.building_meters ?? 0 }}</span>
      </div>
    </div>

    <!-- Register Warnings Acknowledgement -->
    <div
      v-if="warnings.length > 0"
      class="rounded-xl bg-amber-50/90 dark:bg-amber-950/40 border border-amber-300 dark:border-amber-700/70 p-4 space-y-3 text-sm text-amber-950 dark:text-amber-100"
    >
      <div class="font-bold flex items-center gap-2">
        <span class="material-symbols-outlined text-[18px]" aria-hidden="true">warning</span>
        <span>{{ session.t('setup.step4.warningsTitle', { count: warnings.length }) }}</span>
      </div>
      <ul class="list-disc pl-5 text-xs space-y-1">
        <li v-for="(w, idx) in warnings" :key="idx">
          {{ formatSetupWarningMessage(w, session.t) }}
        </li>
      </ul>
      <label class="flex items-center gap-2 text-xs font-semibold cursor-pointer select-none pt-1">
        <input
          type="checkbox"
          :checked="warningsAcknowledged"
          class="w-4 h-4 accent-primary cursor-pointer"
          @change="$emit('update:warningsAcknowledged', ($event.target as HTMLInputElement).checked)"
        />
        <span>{{ session.t('setup.step5.warningsCheckedLabel') }}</span>
      </label>
    </div>

    <!-- Irreversibility Warning -->
    <div class="rounded-xl bg-surface-container-low border border-outline-variant/40 p-4 text-sm text-on-surface-variant leading-relaxed flex items-start gap-3">
      <span class="material-symbols-outlined text-[20px] text-primary shrink-0 mt-0.5" aria-hidden="true">info</span>
      <span>{{ session.t('setup.step5.oneTimeWarning') }}</span>
    </div>

    <div
      v-if="applyError"
      role="alert"
      class="rounded-xl bg-error-container/25 border border-error/40 px-4 py-3 text-sm text-error font-medium"
    >
      {{ applyError }}
    </div>

    <div>
      <button
        type="button"
        data-testid="setup-start-apply-btn"
        :disabled="!canStart"
        class="px-6 py-3 rounded-lg bg-primary text-on-primary font-label-lg text-sm font-semibold hover:bg-primary-container transition-colors disabled:opacity-50 inline-flex items-center gap-2 cursor-pointer shadow-xs"
        @click="confirmOpen = true"
      >
        <span class="material-symbols-outlined text-[18px]" aria-hidden="true">rocket_launch</span>
        <span>{{ applying ? session.t('setup.step5.startingBtn') : session.t('setup.step5.startBtn') }}</span>
      </button>
    </div>

    <!-- Confirmation Dialog -->
    <Teleport to="body">
      <div
        v-if="confirmOpen"
        class="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/55 backdrop-blur-xs"
        role="dialog"
        aria-modal="true"
        aria-labelledby="setup-confirm-title"
      >
        <div class="w-full max-w-md rounded-xl bg-surface-container-lowest border border-outline-variant/40 shadow-xl p-6 space-y-5">
          <h3 id="setup-confirm-title" class="font-headline-md text-lg font-bold text-on-surface">
            {{ session.t('setup.step5.confirmTitle') }}
          </h3>
          <p class="text-sm text-on-surface-variant leading-relaxed">
            {{
              session.t('setup.summaryLine', {
                apartments: counts.apartments ?? 0,
                parking: counts.parking ?? 0,
                garages: counts.garages ?? 0,
                apartmentMeters: counts.apartment_meters ?? 0,
                buildingMeters: counts.building_meters ?? 0,
              })
            }}
          </p>
          <div class="flex items-center justify-end gap-2.5 pt-2">
            <button
              type="button"
              class="px-4 py-2 rounded-lg bg-surface-container hover:bg-surface-container-high text-xs font-semibold text-on-surface cursor-pointer"
              @click="confirmOpen = false"
            >
              {{ session.t('common.cancel') }}
            </button>
            <button
              type="button"
              data-testid="setup-confirm-apply-btn"
              class="px-5 py-2 rounded-lg bg-primary text-on-primary text-xs font-semibold hover:bg-primary-container cursor-pointer"
              @click="confirmAndApply"
            >
              {{ session.t('setup.step5.confirmBtn') }}
            </button>
          </div>
        </div>
      </div>
    </Teleport>
  </div>
</template>
