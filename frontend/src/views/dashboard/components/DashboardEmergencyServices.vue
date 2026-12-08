<script setup lang="ts">
import { computed } from 'vue'
import { useRouter } from 'vue-router'
import { useSessionStore } from '@/stores/session.js'
import {
  formatEmergencyPhoneDisplay,
  resolveEmergencyRoleIcon,
  resolveEmergencyRoleLabel,
  resolveEmergencyTelHref,
  sortEmergencyServices,
  type EmergencyServiceItem,
} from '@/utils/emergencyServices.js'

const props = withDefaults(
  defineProps<{
    services?: EmergencyServiceItem[] | null
    isPlaceholder?: boolean
    canManage?: boolean
    showReportIssue?: boolean
  }>(),
  {
    services: null,
    isPlaceholder: false,
    canManage: false,
    showReportIssue: false,
  },
)

const router = useRouter()
const session = useSessionStore()

// Never render invented contacts (#075): only display explicitly provided API or demo-sandbox entries.
const resolvedServices = computed<EmergencyServiceItem[]>(() => {
  if (!Array.isArray(props.services) || props.services.length === 0) return []
  return sortEmergencyServices(props.services)
})

const showSampleBadge = computed<boolean>(
  () => resolvedServices.value.length > 0 && Boolean(props.isPlaceholder),
)

function serviceRoleLabel(item: EmergencyServiceItem): string {
  return resolveEmergencyRoleLabel(item, session.t)
}

function serviceRoleIcon(item: EmergencyServiceItem): string {
  return resolveEmergencyRoleIcon(item.role)
}

function phoneHref(item: EmergencyServiceItem): string | null {
  return resolveEmergencyTelHref(item.phone)
}

function phoneDisplay(item: EmergencyServiceItem): string {
  return formatEmergencyPhoneDisplay(item.phone)
}
</script>

<template>
  <section
    data-testid="dashboard-emergency-services"
    class="bg-surface-container-lowest rounded-[var(--radius-card)] border border-outline-variant/45 shadow-card overflow-hidden"
  >
    <div class="px-space-lg py-space-md border-b border-outline-variant/40 flex flex-wrap items-center justify-between gap-2 bg-surface-container-low/45">
      <div class="flex items-center gap-2 min-w-0">
        <span class="material-symbols-outlined text-[19px] text-[var(--color-warning)] shrink-0" aria-hidden="true">
          emergency
        </span>
        <div class="min-w-0">
          <h2 class="font-title-sm text-sm font-bold text-on-surface tracking-tight">
            {{ session.t('dashboard.emergencyServices.title') }}
          </h2>
          <p class="text-[11px] text-on-surface-variant truncate">
            {{ session.t('dashboard.emergencyServices.subtitle') }}
          </p>
        </div>
      </div>

      <span
        v-if="showSampleBadge"
        data-testid="emergency-services-placeholder-badge"
        class="inline-flex items-center px-2 py-0.5 rounded-full bg-surface-container text-on-surface-variant text-[10px] font-semibold uppercase tracking-wider shrink-0"
      >
        {{ session.t('dashboard.emergencyServices.sampleBadge') }}
      </span>
    </div>

    <div v-if="resolvedServices.length > 0" class="divide-y divide-outline-variant/35">
      <div
        v-for="service in resolvedServices"
        :key="service.id"
        :data-testid="`emergency-service-row-${service.id}`"
        class="px-space-lg py-3 flex items-start justify-between gap-3 hover:bg-surface-container-low/35 transition-colors"
      >
        <div class="flex items-start gap-2.5 min-w-0">
          <span
            class="material-symbols-outlined text-[18px] mt-0.5 shrink-0"
            :class="service.is_24h ? 'text-[var(--color-warning)]' : 'text-primary'"
            aria-hidden="true"
          >
            {{ serviceRoleIcon(service) }}
          </span>
          <div class="min-w-0">
            <div class="flex flex-wrap items-center gap-1.5">
              <span class="text-xs font-bold text-on-surface">
                {{ serviceRoleLabel(service) }}
              </span>
              <span
                v-if="service.is_24h"
                class="inline-flex items-center px-1.5 py-0.5 rounded bg-[var(--color-warning-container)] text-[var(--color-on-warning-container)] text-[10px] font-bold uppercase tracking-wide"
              >
                {{ session.t('dashboard.emergencyServices.hours247') }}
              </span>
              <span
                v-else-if="service.hours"
                class="text-[11px] text-on-surface-variant font-medium"
              >
                {{ service.hours }}
              </span>
            </div>
            <p class="text-xs text-on-surface-variant truncate mt-0.5">
              {{ service.service_name }}
            </p>
            <p v-if="service.note" class="text-[11px] text-on-surface-variant/85 mt-0.5">
              {{ service.note }}
            </p>
          </div>
        </div>

        <a
          v-if="phoneHref(service)"
          :href="phoneHref(service)!"
          class="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-[var(--radius-control)] border border-outline-variant/60 bg-surface-container-low hover:bg-primary hover:text-on-primary hover:border-primary text-xs font-mono font-semibold text-on-surface transition-colors whitespace-nowrap shrink-0 tabular-nums"
        >
          <span class="material-symbols-outlined text-[14px]" aria-hidden="true">call</span>
          <span>{{ phoneDisplay(service) }}</span>
        </a>
        <span
          v-else
          class="text-xs font-mono text-on-surface-variant whitespace-nowrap shrink-0 tabular-nums"
        >
          {{ phoneDisplay(service) }}
        </span>
      </div>
    </div>

    <p
      v-else
      data-testid="emergency-services-empty"
      class="px-space-lg py-4 text-xs text-on-surface-variant"
    >
      {{ session.t('dashboard.emergencyServices.emptyState') }}
    </p>

    <div
      v-if="showReportIssue || canManage"
      class="px-space-lg py-3 border-t border-outline-variant/40 bg-surface-container-low/35 flex flex-col gap-2"
    >
      <button
        v-if="showReportIssue"
        type="button"
        data-testid="emergency-report-issue-btn"
        class="w-full py-2 px-3 rounded-[var(--radius-control)] border border-outline-variant/60 bg-surface-container-lowest hover:bg-surface-container text-xs font-semibold text-on-surface transition-colors flex items-center justify-center gap-1.5 cursor-pointer"
        @click="router.push({ path: '/issues', query: { report: '1' } })"
      >
        <span class="material-symbols-outlined text-[15px]" aria-hidden="true">report_problem</span>
        <span>{{ session.t('dashboard.emergencyServices.reportIssueBtn') }}</span>
      </button>

      <p
        v-if="canManage"
        data-testid="emergency-chairman-hint"
        class="text-[11px] text-on-surface-variant flex items-center gap-1.5"
      >
        <span class="material-symbols-outlined text-[14px] shrink-0" aria-hidden="true">tune</span>
        <span>{{ session.t('dashboard.emergencyServices.chairmanManageHint') }}</span>
      </p>
    </div>
  </section>
</template>
