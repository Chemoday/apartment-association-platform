<script setup lang="ts">
import { useSessionStore } from '@/stores/session.js'
import type { CommentView, PostType } from '@/api/schema.js'
import CommentListItem from './CommentListItem.vue'

withDefaults(
  defineProps<{
    comments?: CommentView[]
    postType?: PostType | string | null
    postOrigin?: string | null
    postHidden?: boolean
    nowMs?: number
    moderatingCommentId?: string | null
    moderationDisabled?: boolean
    editingCommentId?: string | null
    savingEditCommentId?: string | null
    editCommentError?: string
    closedEditCommentIds?: Set<string>
  }>(),
  {
    comments: () => [],
    postType: null,
    postOrigin: null,
    postHidden: false,
    nowMs: () => Date.now(),
    moderatingCommentId: null,
    moderationDisabled: false,
    editingCommentId: null,
    savingEditCommentId: null,
    editCommentError: '',
    closedEditCommentIds: () => new Set<string>(),
  },
)

const emit = defineEmits<{
  'hide-comment': [comment: CommentView]
  'unhide-comment': [comment: CommentView]
  'start-edit-comment': [comment: CommentView]
  'cancel-edit-comment': []
  'save-edit-comment': [payload: { comment: CommentView; body: string }]
  'clear-comment-edit-error': []
}>()

const session = useSessionStore()
</script>

<template>
  <div class="space-y-3">
    <div
      v-if="!comments.length"
      class="py-6 text-center text-xs text-on-surface-variant bg-surface-container-low/40 rounded-lg border border-dashed border-outline-variant/30"
    >
      {{ session.t('forum.noCommentsYet') }}
    </div>

    <CommentListItem
      v-for="comment in comments"
      :key="comment.id"
      :comment="comment"
      :post-type="postType"
      :post-origin="postOrigin"
      :post-hidden="postHidden"
      :now-ms="nowMs"
      :moderating="moderatingCommentId === comment.id"
      :moderation-disabled="moderationDisabled"
      :editing="editingCommentId === comment.id"
      :saving-edit="savingEditCommentId === comment.id"
      :edit-error="editingCommentId === comment.id ? editCommentError : ''"
      :edit-window-closed="Boolean(closedEditCommentIds?.has?.(comment.id))"
      @hide-comment="emit('hide-comment', $event)"
      @unhide-comment="emit('unhide-comment', $event)"
      @start-edit="emit('start-edit-comment', $event)"
      @cancel-edit="emit('cancel-edit-comment')"
      @save-edit="emit('save-edit-comment', $event)"
      @clear-edit-error="emit('clear-comment-edit-error')"
    />
  </div>
</template>
