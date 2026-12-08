<script setup lang="ts">
import { computed, onMounted, watch } from 'vue'
import { useRouter } from 'vue-router'
import { useSessionStore } from '@/stores/session.js'
import { useSetupGate } from '@/composables/useSetupGate.js'
import { hasSavedWizardDraft } from '@/utils/setupWizard.js'

const router = useRouter()
const session = useSessionStore()
const { isSetupOpen, isEligibleChairman, ensureSetupState } = useSetupGate()

const hasDraft = computed<boolean>(() => {
  void session.sessionRevision
  return hasSavedWizardDraft()
})

onMounted(() => {
  if (isEligibleChairman.value) {
    ensureSetupState()
  }
})

watch(
  () => [session.isSignedIn, session.buildingRole, session.sessionRevision],
  () => {
    ensureSetupState()
  },
)
</script>

<template>
  <section
    v-if="isSetupOpen"
    data-testid="dashboard-setup-card"
    class="w-full mb-space-lg rounded-[var(--radius-card)] bg-primary-fixed/40 dark:bg-primary/15 border border-primary/30 p-space-lg shadow-xs flex flex-col sm:flex-row sm:items-center justify-between gap-space-md"
  >
    <div class="flex items-start gap-3.5 min-w-0">
      <div class="w-11 h-11 rounded-xl bg-primary text-on-primary flex items-center justify-center shrink-0 shadow-xs">
        <span class="material-symbols-outlined text-[24px]" aria-hidden="true">domain_add</span>
      </div>
      <div class="min-w-0 space-y-1">
        <span class="font-label-md text-[11px] uppercase tracking-wider font-bold text-primary">
          {{ session.t('setup.dashboardCard.kicker') }}
        </span>
        <h2 class="font-headline-md text-lg font-bold text-on-surface tracking-tight">
          {{ session.t('setup.dashboardCard.title') }}
        </h2>
        <p class="font-body-sm text-sm text-on-surface-variant leading-relaxed">
          {{ session.t('setup.dashboardCard.description') }}
        </p>
      </div>
    </div>

    <button
      type="button"
      data-testid="dashboard-setup-cta"
      class="self-start sm:self-center px-5 py-2.5 rounded-lg bg-primary text-on-primary font-label-lg text-sm font-semibold hover:bg-primary-container transition-colors inline-flex items-center gap-2 shrink-0 whitespace-nowrap cursor-pointer shadow-xs"
      @click="router.push({ name: 'setup' })"
    >
      <span>
        {{
          hasDraft
            ? session.t('setup.dashboardCard.continueBtn')
            : session.t('setup.dashboardCard.startBtn')
        }}
      </span>
      <span class="material-symbols-outlined text-[18px]" aria-hidden="true">arrow_forward</span>
    </button>
  </section>
</template>
