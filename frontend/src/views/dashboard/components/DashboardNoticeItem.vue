<script setup lang="ts">
import { computed } from 'vue'
import { useRouter } from 'vue-router'
import type { PostView } from '@/api/schema.js'
import { useSessionStore } from '@/stores/session.js'
import { useEntityTranslation } from '@/composables/useTranslation.js'
import { formatDate } from '@/utils/dates.js'
import { formatTargetScopeLabel } from '@/utils/objectName.js'
import AuthorBadge from '@/components/domain/AuthorBadge.vue'
import PostOriginBadge from '@/components/domain/PostOriginBadge.vue'
import TranslateButton from '@/components/domain/TranslateButton.vue'

const props = defineProps<{
  notice: PostView
}>()

const router = useRouter()
const session = useSessionStore()

const noticeTranslation = useEntityTranslation({
  entityType: 'POST',
  entityId: () => props.notice?.id,
  editedAt: () => props.notice?.edited_at,
  isMine: () => Boolean(props.notice?.is_mine),
  disabled: () => Boolean(props.notice?.hidden_at),
})

const displayTitle = computed(
  () => noticeTranslation.translatedFields.value?.title ?? props.notice.title,
)
const displayBody = computed(
  () => noticeTranslation.translatedFields.value?.body ?? props.notice.body ?? '',
)
</script>

<template>
  <article
    data-testid="dashboard-editorial-notice"
    class="py-space-md first:pt-1 last:pb-1 space-y-2"
  >
    <div class="flex flex-wrap items-center justify-between gap-2 text-xs text-on-surface-variant">
      <div class="flex flex-wrap items-center gap-2">
        <PostOriginBadge :origin="notice.origin" post-type="OFFICIAL_NOTICE" />
        <span aria-hidden="true">·</span>
        <span>{{ formatDate(notice.created_at, session.lang) }}</span>
        <span aria-hidden="true">·</span>
        <span>{{ formatTargetScopeLabel(notice, session.t) }}</span>
      </div>
      <AuthorBadge :badge="notice.author_badge" :is-mine="notice.is_mine" />
    </div>

    <h3 class="text-base sm:text-lg font-bold text-on-surface leading-snug">
      <button
        type="button"
        class="text-left hover:text-primary transition-colors cursor-pointer"
        @click="router.push(`/forum/${notice.id}`)"
      >
        {{ displayTitle }}
      </button>
    </h3>

    <p
      v-if="displayBody"
      class="text-sm text-on-surface-variant leading-relaxed line-clamp-3 whitespace-pre-line"
    >
      {{ displayBody }}
    </p>

    <div class="flex flex-wrap items-center justify-between gap-2 pt-1">
      <TranslateButton :controller="noticeTranslation" variant="compact" />
      <button
        type="button"
        class="inline-flex items-center gap-1 text-xs font-semibold text-primary hover:underline cursor-pointer"
        @click="router.push(`/forum/${notice.id}`)"
      >
        <span>{{ session.t('dashboard.notices.readNotice') }}</span>
        <span class="material-symbols-outlined text-[14px]" aria-hidden="true">arrow_forward</span>
      </button>
    </div>
  </article>
</template>
