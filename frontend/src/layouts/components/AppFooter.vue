<script setup lang="ts">
import { computed } from 'vue'
import { RouterLink, useRoute } from 'vue-router'
import { useSessionStore } from '@/stores/session.js'
import { canAccessDocuments } from '@/router/access.js'

const route = useRoute()
const session = useSessionStore()

const isDev = Boolean(import.meta.env?.DEV)
const showAssociationInfo = computed<boolean>(
  () => !route.meta?.public && Boolean(session.actingUserId) && Boolean(session.buildingName),
)
const showDocumentsLink = computed<boolean>(
  () => !route.meta?.public && Boolean(session.actingUserId) && canAccessDocuments(session),
)
</script>

<template>
  <footer class="w-full bg-surface-container-low/65 border-t border-outline-variant/45 mt-space-xl pb-20 md:pb-0">
    <div class="w-full max-w-[1280px] mx-auto px-gutter py-4 flex flex-col sm:flex-row items-center justify-between gap-2 text-xs text-on-surface-variant">
      <div class="flex flex-wrap items-center gap-x-3 gap-y-1">
        <template v-if="showAssociationInfo">
          <span class="font-semibold text-on-surface">{{ session.buildingName }}</span>
          <template v-if="session.buildingRegistryCode">
            <span aria-hidden="true">·</span>
            <span>{{ session.t('footer.registryCode', { code: session.buildingRegistryCode }) }}</span>
          </template>
          <template v-if="session.buildingAddress">
            <span aria-hidden="true">·</span>
            <span>{{ session.buildingAddress }}</span>
          </template>
        </template>
        <span v-else class="font-label-md text-on-surface-variant">
          {{ session.t('footer.platformTagline') }}
        </span>
      </div>

      <div class="flex items-center gap-3">
        <RouterLink
          v-if="showDocumentsLink"
          to="/documents"
          class="hover:text-on-surface transition-colors"
        >
          {{ session.t('nav.documents') }}
        </RouterLink>
        <template v-if="showAssociationInfo">
          <span v-if="showDocumentsLink" class="text-outline-variant/40" aria-hidden="true">·</span>
          <span class="text-on-surface-variant/80">
            {{ session.t('footer.platformTagline') }}
          </span>
        </template>
        <template v-if="isDev">
          <span class="text-outline-variant/40" aria-hidden="true">·</span>
          <RouterLink
            to="/theme-lab"
            :title="session.t('footer.themeLab')"
            class="inline-flex items-center gap-1 text-on-surface-variant/70 hover:text-on-surface transition-colors"
          >
            <span>{{ session.t('footer.themeLab') }}</span>
          </RouterLink>
        </template>
      </div>
    </div>
  </footer>
</template>
