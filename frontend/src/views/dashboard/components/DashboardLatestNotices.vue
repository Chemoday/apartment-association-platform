<script setup>
import { RouterLink } from 'vue-router'
import { useSessionStore } from '@/stores/session.js'
import BaseEmptyState from '@/components/base/BaseEmptyState.vue'
import DashboardNoticeItem from './DashboardNoticeItem.vue'

defineProps({
  notices: {
    type: Array,
    default: () => [],
  },
})

const session = useSessionStore()
</script>

<template>
  <div class="bg-surface-container-lowest rounded-xl p-space-lg shadow-xs border border-surface-container">
    <div class="flex items-center justify-between mb-space-md pb-space-sm border-b border-surface-container">
      <div class="flex items-center gap-space-xs">
        <span class="material-symbols-outlined text-primary text-[20px]">campaign</span>
        <h2 class="font-headline-md text-headline-md font-bold text-on-surface">
          {{ session.t('dashboard.notices.title') }}
        </h2>
      </div>
      <RouterLink
        to="/documents"
        class="font-label-md text-label-md text-primary font-semibold hover:underline flex items-center gap-1"
      >
        <span>{{ session.t('common.archive') }}</span>
        <span class="material-symbols-outlined text-[16px]">chevron_right</span>
      </RouterLink>
    </div>

    <div v-if="notices.length > 0" class="flex flex-col gap-space-md">
      <DashboardNoticeItem
        v-for="notice in notices"
        :key="notice.id"
        :notice="notice"
      />
    </div>

    <BaseEmptyState
      v-else
      icon="campaign"
      :title="session.t('dashboard.notices.emptyTitle')"
      :description="session.t('dashboard.notices.emptyDesc')"
    />
  </div>
</template>
