<script setup lang="ts">
import { useSessionStore } from '@/stores/session.js'
import BuildingRegisterCard from '@/views/settings/components/BuildingRegisterCard.vue'

defineProps<{
  hasBlock: boolean
  refreshing: boolean
}>()

defineEmits<{
  (e: 'refresh'): void
}>()

const session = useSessionStore()
</script>

<template>
  <div class="space-y-5">
    <div class="rounded-xl bg-surface-container-low border border-outline-variant/35 p-4 flex flex-col sm:flex-row sm:items-center justify-between gap-3">
      <div class="space-y-1">
        <h2 class="font-headline-md text-lg font-bold text-on-surface">
          {{ session.t('setup.step1.title') }}
        </h2>
        <p class="text-sm text-on-surface-variant leading-relaxed">
          {{ session.t('setup.step1.description') }}
        </p>
      </div>
      <div class="flex items-center gap-2 shrink-0">
        <span
          v-if="hasBlock"
          data-testid="setup-register-ready-badge"
          class="inline-flex items-center gap-1.5 px-3 py-1 rounded-full bg-secondary-container text-on-secondary-container text-xs font-semibold"
        >
          <span class="material-symbols-outlined text-[16px]" aria-hidden="true">check_circle</span>
          <span>{{ session.t('setup.step1.blockReady') }}</span>
        </span>
        <button
          type="button"
          :disabled="refreshing"
          class="px-3 py-1.5 rounded-lg bg-surface-container hover:bg-surface-container-high text-xs font-semibold text-on-surface transition-colors disabled:opacity-50 cursor-pointer"
          @click="$emit('refresh')"
        >
          {{ session.t('setup.step1.refreshStatusBtn') }}
        </button>
      </div>
    </div>

    <BuildingRegisterCard />
  </div>
</template>
