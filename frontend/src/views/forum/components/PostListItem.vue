<script setup lang="ts">
import { computed } from 'vue'
import { useSessionStore } from '@/stores/session.js'
import { useRole } from '@/composables/useRole.js'
import type { PostView } from '@/api/schema.js'
import AuthorBadge from '@/components/domain/AuthorBadge.vue'
import PostOriginBadge from '@/components/domain/PostOriginBadge.vue'
import TranslateButton from '@/components/domain/TranslateButton.vue'
import BaseChip from '@/components/base/BaseChip.vue'
import { useEntityTranslation } from '@/composables/useTranslation.js'
import { formatDateTime } from '@/utils/dates.js'
import { isPostHidden, isPostHideable } from '@/utils/communication.js'
import { formatTargetScopeLabel } from '@/utils/objectName.js'

const props = withDefaults(
  defineProps<{
    post: PostView
    selected?: boolean
    moderating?: boolean
    moderationDisabled?: boolean
  }>(),
  {
    selected: false,
    moderating: false,
    moderationDisabled: false,
  },
)

const emit = defineEmits<{
  select: [post: PostView]
  'open-detail': [post: PostView]
  'delete-post': [post: PostView]
  'hide-post': [post: PostView]
  'unhide-post': [post: PostView]
}>()
const session = useSessionStore()
const { canDeleteForumTopic, canModerateForum } = useRole()

const isPinnedNotice = computed(() => props.post.post_type === 'OFFICIAL_NOTICE')
const hidden = computed(() => isPostHidden(props.post))
const hideable = computed(() => canModerateForum.value && isPostHideable(props.post))
const postTranslation = useEntityTranslation({
  entityType: 'POST',
  entityId: () => props.post?.id,
  editedAt: () => props.post?.edited_at,
  isMine: () => Boolean(props.post?.is_mine),
  disabled: () => hidden.value,
})
const displayTitle = computed(
  () => postTranslation.translatedFields.value?.title ?? props.post.title,
)
const displayBody = computed(
  () => postTranslation.translatedFields.value?.body ?? props.post.body ?? '',
)
const targetChipLabel = computed(() => {
  if (!props.post?.target_scope || props.post.target_scope === 'ALL_BUILDING') return ''
  return formatTargetScopeLabel(props.post, session.t)
})

const categoryLabel = computed(() => {
  if (props.post.post_type === 'OFFICIAL_NOTICE') {
    return session.t('forum.officialNoticeBadge')
  }
  switch (props.post.category) {
    case 'MAINTENANCE':
      return session.t('forum.filterMaintenance')
    case 'WATER_SHUTOFF':
      return session.t('forum.waterShutoffCategory')
    case 'MARKETPLACE':
      return session.t('forum.filterMarketplace')
    default:
      return session.t('forum.filterGeneral')
  }
})

const categoryTone = computed<'warning' | 'neutral'>(() => {
  if (props.post.post_type === 'OFFICIAL_NOTICE') return 'neutral'
  if (props.post.category === 'MAINTENANCE' || props.post.category === 'WATER_SHUTOFF') return 'warning'
  return 'neutral'
})

const displayTimestamp = computed(() => {
  return formatDateTime(props.post.last_activity_at || props.post.created_at, session.lang)
})
</script>

<template>
  <article
    class="rounded-xl p-4 transition-all cursor-pointer relative overflow-hidden group border"
    :class="[
      selected
        ? 'bg-surface-container-lowest border-primary ring-2 ring-primary/20 shadow-sm'
        : isPinnedNotice
          ? 'bg-primary/5 border-primary/25 hover:border-primary/60 shadow-2xs'
          : 'bg-surface-container-lowest/90 border-surface-container-high hover:bg-surface-container-lowest hover:border-primary/40 shadow-2xs',
    ]"
    @click="emit('select', post)"
  >
    <div class="flex items-center justify-between gap-2 mb-1.5">
      <div class="flex items-center gap-1.5 flex-wrap min-w-0">
        <BaseChip :tone="categoryTone">
          <span v-if="isPinnedNotice" class="material-symbols-outlined text-[13px] mr-0.5">campaign</span>
          <span>{{ categoryLabel }}</span>
        </BaseChip>
        <BaseChip v-if="targetChipLabel" tone="neutral" data-testid="post-list-target-chip">
          <span class="material-symbols-outlined text-[13px] mr-0.5" aria-hidden="true">group</span>
          <span>{{ targetChipLabel }}</span>
        </BaseChip>
        <BaseChip v-if="post.hidden_at" tone="warning">
          <span class="material-symbols-outlined text-[13px] mr-0.5" aria-hidden="true">visibility_off</span>
          <span>{{ session.t('forum.hiddenTopicBadge') }}</span>
        </BaseChip>
        <PostOriginBadge
          :origin="post.origin"
          :post-type="post.post_type"
        />
      </div>

      <div class="flex items-center gap-1.5 shrink-0">
        <span class="text-[11px] font-mono text-on-surface-variant">
          {{ displayTimestamp }}
        </span>
        <span
          v-if="post.edited_at"
          class="text-[11px] text-on-surface-variant italic underline decoration-dotted cursor-help"
          :title="
            session.t('forum.editedAtTooltip', {
              time: formatDateTime(post.edited_at, session.lang),
            })
          "
        >
          {{ session.t('forum.editedLabel') }}
        </span>

        <button
          v-if="hideable"
          type="button"
          :disabled="moderating || moderationDisabled"
          class="p-1 rounded text-on-surface-variant hover:text-warning hover:bg-warning-container/30 transition-colors disabled:opacity-50"
          :title="hidden ? session.t('forum.unhideBtn') : session.t('forum.hideBtn')"
          :aria-label="hidden ? session.t('forum.unhideBtn') : session.t('forum.hideBtn')"
          @click.stop="hidden ? emit('unhide-post', post) : emit('hide-post', post)"
        >
          <span class="material-symbols-outlined text-[15px]" aria-hidden="true">
            {{ hidden ? 'visibility' : 'visibility_off' }}
          </span>
        </button>

        <button
          v-if="canDeleteForumTopic && post.post_type === 'FORUM_TOPIC'"
          type="button"
          :disabled="moderationDisabled"
          class="p-1 rounded text-on-surface-variant hover:text-error hover:bg-error-container/30 transition-colors disabled:opacity-50"
          :title="session.t('common.delete')"
          :aria-label="session.t('common.delete')"
          @click.stop="emit('delete-post', post)"
        >
          <span class="material-symbols-outlined text-[15px]">delete</span>
        </button>

        <button
          type="button"
          class="p-1 rounded text-on-surface-variant hover:text-primary hover:bg-primary/10 transition-colors"
          :title="session.t('forum.fullThreadBtn')"
          :aria-label="session.t('forum.fullThreadBtn')"
          @click.stop="emit('open-detail', post)"
        >
          <span class="material-symbols-outlined text-[15px]">open_in_new</span>
        </button>
      </div>
    </div>

    <h3
      class="text-sm sm:text-base font-bold mb-1 leading-snug line-clamp-1 transition-colors"
      :class="selected ? 'text-primary' : 'text-on-surface group-hover:text-primary'"
    >
      {{ displayTitle }}
    </h3>

    <p class="text-xs text-on-surface-variant leading-relaxed mb-2.5 line-clamp-2 whitespace-pre-line">
      {{ displayBody }}
    </p>

    <div class="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-surface-container-high/80 text-xs">
      <div class="flex flex-wrap items-center gap-2 min-w-0">
        <div class="min-w-0 truncate">
          <AuthorBadge
            v-if="post.author_badge"
            :badge="post.author_badge"
            :is-mine="post.is_mine"
          />
        </div>
        <TranslateButton :controller="postTranslation" variant="compact" />
      </div>

      <div
        class="inline-flex items-center gap-1 font-mono text-xs shrink-0 px-2 py-0.5 rounded-md"
        :class="
          (post.comments_count ?? 0) > 0
            ? 'bg-primary/10 text-primary font-semibold'
            : 'text-on-surface-variant'
        "
      >
        <span class="material-symbols-outlined text-[14px]">chat_bubble</span>
        <span class="tabular-nums">{{ post.comments_count ?? 0 }}</span>
      </div>
    </div>
  </article>
</template>
