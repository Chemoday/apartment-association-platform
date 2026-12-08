<script setup lang="ts">
import { RouterLink } from 'vue-router'
import { useSessionStore } from '@/stores/session.js'
import type { SetupCounts } from '@/api/schema.js'

defineProps<{
  counts: SetupCounts
}>()

const session = useSessionStore()
</script>

<template>
  <div data-testid="setup-done-screen" class="space-y-6">
    <div class="rounded-xl bg-secondary-container/40 border border-secondary/30 p-6 flex items-start gap-4">
      <div class="w-12 h-12 rounded-xl bg-secondary text-on-secondary flex items-center justify-center shrink-0">
        <span class="material-symbols-outlined text-[26px]" aria-hidden="true">check_circle</span>
      </div>
      <div class="space-y-1.5">
        <h2 class="font-headline-md text-xl font-bold text-on-surface">
          {{ session.t('setup.step6.title') }}
        </h2>
        <p class="text-sm text-on-surface-variant leading-relaxed">
          {{
            session.t('setup.step6.summaryText', {
              summary: session.t('setup.summaryLine', {
                apartments: counts.apartments ?? 0,
                parking: counts.parking ?? 0,
                garages: counts.garages ?? 0,
                apartmentMeters: counts.apartment_meters ?? 0,
                buildingMeters: counts.building_meters ?? 0,
              }),
            })
          }}
        </p>
      </div>
    </div>

    <div class="space-y-3">
      <h3 class="font-title-sm text-sm font-bold text-on-surface uppercase tracking-wider">
        {{ session.t('setup.step6.nextStepsTitle') }}
      </h3>
      <div class="grid grid-cols-1 md:grid-cols-3 gap-3">
        <RouterLink
          to="/people"
          class="rounded-xl bg-surface-container-lowest border border-outline-variant/40 hover:border-primary/50 p-4 flex flex-col justify-between gap-2 transition-colors"
        >
          <span class="material-symbols-outlined text-[22px] text-primary" aria-hidden="true">group_add</span>
          <span class="font-semibold text-sm text-on-surface">{{ session.t('setup.step6.inviteStaffLink') }}</span>
        </RouterLink>

        <RouterLink
          to="/people"
          class="rounded-xl bg-surface-container-lowest border border-outline-variant/40 hover:border-primary/50 p-4 flex flex-col justify-between gap-2 transition-colors"
        >
          <span class="material-symbols-outlined text-[22px] text-primary" aria-hidden="true">mail</span>
          <span class="font-semibold text-sm text-on-surface">{{ session.t('setup.step6.inviteOwnersLink') }}</span>
        </RouterLink>

        <RouterLink
          to="/people"
          class="rounded-xl bg-surface-container-lowest border border-outline-variant/40 hover:border-primary/50 p-4 flex flex-col justify-between gap-2 transition-colors"
        >
          <span class="material-symbols-outlined text-[22px] text-primary" aria-hidden="true">qr_code_2</span>
          <span class="font-semibold text-sm text-on-surface">{{ session.t('setup.step6.printJoinCodesLink') }}</span>
        </RouterLink>
      </div>
    </div>

    <div>
      <RouterLink
        to="/"
        class="inline-flex items-center gap-2 px-5 py-2.5 rounded-lg bg-primary text-on-primary text-sm font-semibold hover:bg-primary-container transition-colors"
      >
        <span>{{ session.t('setup.step6.backToDashboardBtn') }}</span>
        <span class="material-symbols-outlined text-[16px]" aria-hidden="true">arrow_forward</span>
      </RouterLink>
    </div>
  </div>
</template>
