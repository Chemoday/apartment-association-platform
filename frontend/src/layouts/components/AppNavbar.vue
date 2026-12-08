<script setup lang="ts">
import { computed } from 'vue'
import { RouterLink } from 'vue-router'
import { useSessionStore } from '@/stores/session.js'
import { useChatState } from '@/composables/useChatState.js'
import AppNavbarRoleSwitcher from './AppNavbarRoleSwitcher.vue'
import AppNavbarPrivacySelector from './AppNavbarPrivacySelector.vue'
import AppNotificationBell from './AppNotificationBell.vue'
import AppNavbarUserMenu from './AppNavbarUserMenu.vue'
import AppNavbarLanguageDropdown from './AppNavbarLanguageDropdown.vue'
import AppIcon from '@/components/base/AppIcon.vue'

const session = useSessionStore()
const { canShowChat, recentCount, recentMinutes } = useChatState()

const chatTooltip = computed<string>(() => {
  if (recentCount.value > 0) {
    return session.t('chat.indicatorActiveTooltip', {
      count: recentCount.value,
      minutes: recentMinutes.value,
    })
  }
  return session.t('chat.indicatorTitle')
})

const chatCountLabel = computed<string>(() => {
  if (recentCount.value <= 0) return ''
  return recentCount.value > 99 ? '99+' : String(recentCount.value)
})
</script>

<template>
  <div class="h-14 sm:h-16 w-full max-w-[1280px] mx-auto px-3 sm:px-gutter flex items-center justify-between gap-2 sm:gap-4">
    <!-- Brand (Mobile) & Subtle Building Context (md+ where Sidebar holds brand) -->
    <div class="flex items-center gap-3 min-w-0">
      <RouterLink to="/" class="flex md:hidden flex-col group min-w-0">
        <div class="flex items-center gap-1.5 min-w-0">
          <span class="font-headline-md text-base font-semibold tracking-tight text-on-surface whitespace-nowrap truncate">
            {{ session.buildingName || session.t('dashboard.portalBadge') }}
          </span>
          <span
            v-if="session.building?.district"
            class="hidden sm:inline-flex items-center px-2 py-0.5 rounded-full bg-secondary-container text-on-secondary-container font-label-md text-[11px] font-semibold shrink-0"
          >
            {{ session.building.district }}
          </span>
        </div>
      </RouterLink>

      <div
        v-if="session.buildingAddress || session.building?.district"
        class="hidden md:flex items-center gap-2 min-w-0 text-xs text-on-surface-variant"
      >
        <AppIcon name="location_on" :size="15" class="text-primary" />
        <span v-if="session.buildingAddress" class="font-medium text-on-surface truncate">{{ session.buildingAddress }}</span>
        <span
          v-if="session.buildingAddress && session.building?.district"
          class="text-outline-variant"
          aria-hidden="true"
        >·</span>
        <span
          v-if="session.building?.district"
          class="font-label-md text-[11px] px-2 py-0.5 rounded-full bg-secondary-container text-on-secondary-container shrink-0"
        >
          {{ session.building.district }}
        </span>
      </div>
    </div>

    <!-- Right Controls -->
    <div class="flex items-center gap-1.5 sm:gap-2 shrink-0">
      <!-- Demo Mode: Role Switcher + Sign in link -->
      <template v-if="!session.isSignedIn">
        <AppNavbarRoleSwitcher />
        <RouterLink
          to="/login"
          class="px-2.5 py-1.5 rounded-lg text-xs font-semibold text-primary hover:bg-surface-container-low transition-colors whitespace-nowrap shrink-0"
        >
          {{ session.t('auth.signInLink') }}
        </RouterLink>
      </template>

      <AppNavbarPrivacySelector />

      <!-- Building Chat Icon (visible on desktop & mobile only while enabled and caller can take part) -->
      <RouterLink
        v-if="canShowChat"
        to="/chat"
        data-testid="navbar-chat-link"
        :title="chatTooltip"
        :aria-label="chatTooltip"
        class="relative inline-flex items-center justify-center w-9 h-9 rounded-full text-on-surface-variant hover:text-on-surface hover:bg-surface-container transition-colors shrink-0"
      >
        <AppIcon name="chat" :size="19" />
        <span
          v-if="recentCount > 0"
          data-testid="navbar-chat-activity-dot"
          class="absolute -top-0.5 -right-0.5 min-w-[18px] h-[18px] px-1 rounded-full bg-secondary text-on-secondary font-label-md text-[10px] font-bold inline-flex items-center justify-center gap-0.5 leading-none shadow-xs"
        >
          <span class="w-1.5 h-1.5 rounded-full bg-current shrink-0" aria-hidden="true" />
          <span>{{ chatCountLabel }}</span>
        </span>
      </RouterLink>

      <!-- Notification Bell (sits left of user menu in both modes) -->
      <AppNotificationBell />

      <!-- Language Switcher Dropdown (EN / ET / RU) -->
      <AppNavbarLanguageDropdown />

      <!-- User Menu (Role chip + Apt label + Settings / Sign out dropdown) -->
      <AppNavbarUserMenu />
    </div>
  </div>
</template>
