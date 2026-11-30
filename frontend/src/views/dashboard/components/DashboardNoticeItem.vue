<script setup>
import { computed } from 'vue'
import { useRouter } from 'vue-router'
import { useSessionStore } from '@/stores/session.js'
import { useEntityTranslation } from '@/composables/useTranslation.js'
import { formatDate } from '@/utils/dates.js'
import { formatTargetScopeLabel } from '@/utils/objectName.js'
import AuthorBadge from '@/components/domain/AuthorBadge.vue'
import PostOriginBadge from '@/components/domain/PostOriginBadge.vue'
import TranslateButton from '@/components/domain/TranslateButton.vue'

const props = defineProps({
  notice: {
    type: Object,
    required: true,
  },
})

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
    class="p-space-md rounded-lg bg-surface-container-low/60 hover:bg-surface-container-low transition-colors border border-surface-container"
  >
    <div class="flex flex-col sm:flex-row sm:items-center justify-between gap-space-xs mb-space-xs">
      <div class="flex items-center gap-2 flex-wrap">
        <AuthorBadge :badge="notice.author_badge" :is-mine="notice.is_mine" />
        <PostOriginBadge
          :origin="notice.origin"
          post-type="OFFICIAL_NOTICE"
        />
        <span class="text-xs text-on-surface-variant">•</span>
        <span class="font-label-md text-label-md text-on-surface-variant">
          {{ formatDate(notice.created_at, session.lang) }}
        </span>
      </div>
      <span
        v-if="!notice.comments_enabled"
        class="font-label-md text-[11px] text-on-surface-variant flex items-center gap-1"
      >
        <span class="material-symbols-outlined text-[14px]">comments_disabled</span>
        {{ session.t('dashboard.notices.officialNoticeBadge') }}
      </span>
    </div>

    <h3
      class="font-headline-md text-headline-md font-bold text-on-surface mb-space-xs cursor-pointer hover:text-secondary transition-colors"
      @click="router.push(`/forum/${notice.id}`)"
    >
      {{ displayTitle }}
    </h3>

    <p class="font-body-md text-body-md text-on-surface-variant mb-space-sm leading-relaxed whitespace-pre-line">
      {{ displayBody }}
    </p>

    <div class="flex flex-wrap items-center justify-between gap-space-sm pt-space-xs">
      <div class="flex flex-wrap items-center gap-2">
        <span class="text-xs text-on-surface-variant">
          {{ formatTargetScopeLabel(notice, session.t) }}
        </span>
        <TranslateButton :controller="noticeTranslation" variant="compact" />
      </div>
      <button
        type="button"
        class="font-label-md text-label-md text-primary font-semibold hover:underline flex items-center gap-1"
        @click="router.push(`/forum/${notice.id}`)"
      >
        <span>{{ session.t('dashboard.notices.readNotice') }}</span>
        <span class="material-symbols-outlined text-[14px]">arrow_forward</span>
      </button>
    </div>
  </article>
</template>
