<script setup lang="ts">
import { useSessionStore } from '@/stores/session.js'
import type { PostView } from '@/api/schema.js'
import PostListItem from './PostListItem.vue'
import BaseSkeleton from '@/components/base/BaseSkeleton.vue'
import BaseEmptyState from '@/components/base/BaseEmptyState.vue'

withDefaults(
  defineProps<{
    posts?: PostView[]
    selectedPostId?: string | null
    loading?: boolean
    moderatingPostId?: string | null
    moderationDisabled?: boolean
  }>(),
  {
    posts: () => [],
    selectedPostId: null,
    loading: false,
    moderatingPostId: null,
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
</script>

<template>
  <div class="space-y-3">
    <div v-if="loading" class="space-y-3">
      <BaseSkeleton :lines="4" />
    </div>

    <BaseEmptyState
      v-else-if="!posts.length"
      icon="forum"
      :title="session.t('forum.noDiscussionsFound')"
    />

    <div v-else class="space-y-2.5">
      <PostListItem
        v-for="post in posts"
        :key="post.id"
        :post="post"
        :selected="post.id === selectedPostId"
        :moderating="moderatingPostId === post.id"
        :moderation-disabled="moderationDisabled"
        @select="emit('select', $event)"
        @open-detail="emit('open-detail', $event)"
        @delete-post="emit('delete-post', $event)"
        @hide-post="emit('hide-post', $event)"
        @unhide-post="emit('unhide-post', $event)"
      />
    </div>
  </div>
</template>
