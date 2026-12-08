<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { useSessionStore } from '@/stores/session.js'
import { asApiErrorLike } from '@/api/client.js'
import type { IssuePhoto, IssueStatus, IssueSummary, IssueView } from '@/api/schema.js'
import { localizeError } from '@/locales/index.js'
import {
  followIssue,
  getIssue,
  unfollowIssue,
  withdrawIssue,
} from '@/api/endpoints/issues.js'
import { MAX_ISSUE_PHOTOS, isIssueOpen } from '@/utils/issues.js'
import AuthorBadge from '@/components/domain/AuthorBadge.vue'
import ErrorCard from '@/components/domain/ErrorCard.vue'
import IssuePhotos from '@/components/domain/IssuePhotos.vue'
import TranslateButton from '@/components/domain/TranslateButton.vue'
import BaseButton from '@/components/base/BaseButton.vue'
import BaseModal from '@/components/base/BaseModal.vue'
import BaseSkeleton from '@/components/base/BaseSkeleton.vue'
import IssueBoardActions from './IssueBoardActions.vue'
import { useEntityTranslation } from '@/composables/useTranslation.js'

const props = defineProps<{
  issueId: string
}>()

const emit = defineEmits<{
  updated: [issue: IssueView]
  edit: [issue: IssueView]
  'select-issue': [issueId: string]
}>()

const session = useSessionStore()

const issue = ref<IssueView | null>(null)
const isLoading = ref(false)
const notFound = ref(false)
const loadError = ref<unknown>(null)
const actionError = ref('')
const conflictNotice = ref('')
const isFollowBusy = ref(false)
const isWithdrawing = ref(false)
const showWithdrawConfirm = ref(false)

const issueTranslation = useEntityTranslation({
  entityType: 'ISSUE',
  entityId: () => issue.value?.id,
  editedAt: () => issue.value?.updated_at,
  isMine: () => Boolean(issue.value?.i_reported),
})

const displayTitle = computed(
  () => issueTranslation.translatedFields.value?.title ?? issue.value?.title ?? '',
)
const displayDescription = computed(
  () => issueTranslation.translatedFields.value?.description ?? issue.value?.description ?? '',
)

const isOpenStatus = computed(() => Boolean(issue.value && isIssueOpen(issue.value.status)))
const isBoardOrChairman = computed(() =>
  ['CHAIRMAN', 'BOARD'].includes(session.me?.building_role || ''),
)

function statusBadgeClass(status: IssueStatus): string {
  if (status === 'REPORTED') {
    return 'bg-primary-fixed text-on-primary-fixed border-primary/20'
  }
  if (status === 'IN_PROGRESS' || status === 'WAITING_FOR_CONTRACTOR') {
    return 'bg-[var(--color-warning-container)] text-[var(--color-on-warning-container)] border-[var(--color-warning-border)]'
  }
  if (status === 'RESOLVED') {
    return 'bg-[var(--color-success-container)] text-[var(--color-on-success-container)] border-[var(--color-success)]/25'
  }
  return 'bg-surface-container text-on-surface-variant border-outline-variant/50'
}

function formatLocation(item: Pick<IssueSummary, 'entrance' | 'place'> | null | undefined) {
  if (!item) return ''
  const base =
    item.entrance === null || item.entrance === undefined
      ? session.t('issues.locationOutside')
      : session.t('issues.locationEntrance', { n: item.entrance })
  return item.place ? `${base} · ${item.place}` : base
}

function formatDateTime(isoStr: string | null | undefined) {
  if (!isoStr) return ''
  try {
    return new Intl.DateTimeFormat(session.lang || 'en', {
      year: 'numeric',
      month: 'short',
      day: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
      timeZone: 'Europe/Tallinn',
    }).format(new Date(isoStr))
  } catch {
    return isoStr.replace('T', ' ').slice(0, 16)
  }
}

let loadSeq = 0
let refreshSeq = 0
let abortCtrl: AbortController | null = null
let isUnmounted = false

function abortInFlight() {
  refreshSeq += 1
  if (abortCtrl) {
    try {
      abortCtrl.abort()
    } catch {
      /* ignore */
    }
    abortCtrl = null
  }
}

onBeforeUnmount(() => {
  isUnmounted = true
  abortInFlight()
})

async function loadDetail({ preserveNotices = false } = {}) {
  const id = props.issueId
  if (!id) {
    issue.value = null
    return
  }
  const seq = ++loadSeq
  const startUser = session.actingUserId
  abortInFlight()
  abortCtrl = new AbortController()
  const signal = abortCtrl.signal

  isLoading.value = true
  notFound.value = false
  loadError.value = null
  if (!preserveNotices) {
    actionError.value = ''
    conflictNotice.value = ''
  }

  try {
    const loaded = await getIssue(id, { signal })
    if (seq !== loadSeq || props.issueId !== id || session.actingUserId !== startUser) return
    issue.value = loaded
  } catch (err) {
    const apiErr = asApiErrorLike(err)
    if (seq !== loadSeq || apiErr.errorCode === 'REQUEST_ABORTED') return
    if (apiErr.status === 404 || apiErr.errorCode === 'ISSUE_NOT_FOUND') {
      notFound.value = true
      issue.value = null
    } else {
      loadError.value = err
    }
  } finally {
    if (seq === loadSeq) {
      isLoading.value = false
    }
  }
}

async function refreshQuietly() {
  const id = issue.value?.id
  if (!id) return
  if (!abortCtrl || abortCtrl.signal.aborted) {
    abortCtrl = new AbortController()
  }
  const signal = abortCtrl.signal
  const seq = ++refreshSeq
  const expectedLoad = loadSeq
  const startUser = session.actingUserId
  try {
    const refreshed = await getIssue(id, { signal })
    if (
      signal.aborted ||
      seq !== refreshSeq ||
      expectedLoad !== loadSeq ||
      session.actingUserId !== startUser ||
      issue.value?.id !== id
    ) {
      return
    }
    issue.value = refreshed
    emit('updated', refreshed)
  } catch {
    // Preserve current inspector view on quiet refresh failure
  }
}

function handlePhotoUploaded(photo: IssuePhoto | null | undefined) {
  if (!issue.value || !photo?.id) {
    refreshQuietly()
    return
  }
  const existing = issue.value.photos || []
  const nextPhotos = existing.some((p) => p.id === photo.id) ? existing : [...existing, photo]
  issue.value = {
    ...issue.value,
    photos: nextPhotos,
    can_add_photo:
      nextPhotos.length < MAX_ISSUE_PHOTOS ? Boolean(issue.value.can_add_photo) : false,
  }
  emit('updated', issue.value)
  refreshQuietly()
}

function handlePhotoDeleted(photoId: string) {
  if (!issue.value) return
  const nextPhotos = (issue.value.photos || []).filter((p) => p.id !== photoId)
  issue.value = {
    ...issue.value,
    photos: nextPhotos,
    photos_delete_at: nextPhotos.length > 0 ? issue.value.photos_delete_at : null,
  }
  emit('updated', issue.value)
  refreshQuietly()
}

function handlePhotoGone(photoId: string) {
  if (!issue.value) return
  const nextPhotos = (issue.value.photos || []).filter((p) => p.id !== photoId)
  issue.value = {
    ...issue.value,
    photos: nextPhotos,
    photos_delete_at: nextPhotos.length > 0 ? issue.value.photos_delete_at : null,
  }
  emit('updated', issue.value)
}

async function handleToggleFollow(shouldFollow: boolean) {
  if (!issue.value || isFollowBusy.value) return
  const startId = issue.value.id
  const startUser = session.actingUserId
  const startSeq = loadSeq
  isFollowBusy.value = true
  actionError.value = ''
  conflictNotice.value = ''
  refreshSeq += 1
  try {
    const updated = shouldFollow
      ? await followIssue(startId)
      : await unfollowIssue(startId)
    if (
      isUnmounted ||
      loadSeq !== startSeq ||
      props.issueId !== startId ||
      session.actingUserId !== startUser
    ) {
      return
    }
    refreshSeq += 1
    issue.value = updated
    emit('updated', updated)
  } catch (err) {
    if (isUnmounted || loadSeq !== startSeq || session.actingUserId !== startUser) return
    actionError.value = localizeError(asApiErrorLike(err), session.lang)
  } finally {
    if (!isUnmounted) isFollowBusy.value = false
  }
}

async function handleConfirmWithdraw() {
  if (!issue.value || isWithdrawing.value) return
  const startId = issue.value.id
  const startUser = session.actingUserId
  const startSeq = loadSeq
  isWithdrawing.value = true
  actionError.value = ''
  conflictNotice.value = ''
  refreshSeq += 1
  try {
    const updated = await withdrawIssue(startId)
    if (
      isUnmounted ||
      loadSeq !== startSeq ||
      props.issueId !== startId ||
      session.actingUserId !== startUser
    ) {
      return
    }
    refreshSeq += 1
    issue.value = updated
    showWithdrawConfirm.value = false
    emit('updated', updated)
  } catch (err) {
    if (isUnmounted || loadSeq !== startSeq || session.actingUserId !== startUser) return
    actionError.value = localizeError(asApiErrorLike(err), session.lang)
    showWithdrawConfirm.value = false
  } finally {
    if (!isUnmounted) isWithdrawing.value = false
  }
}

function handleBoardUpdated(updated: IssueView) {
  issue.value = updated
  emit('updated', updated)
}

async function handleBoardConflictReload(message: string) {
  conflictNotice.value = message
  await loadDetail({ preserveNotices: true })
}

watch(
  () => [props.issueId, session.actingUserId] as const,
  () => {
    loadDetail()
  },
  { immediate: true },
)

defineExpose({
  refresh: loadDetail,
})
</script>

<template>
  <div data-testid="issue-inline-inspector" class="space-y-4">
    <div
      v-if="!issueId"
      class="rounded-[var(--radius-card)] border border-dashed border-outline-variant/60 bg-surface-container-lowest p-10 text-center text-sm text-on-surface-variant"
    >
      {{ session.t('issues.inspectorSelectPrompt') }}
    </div>

    <div
      v-else-if="isLoading"
      class="rounded-[var(--radius-card)] border border-outline-variant/45 bg-surface-container-lowest p-6 shadow-card"
    >
      <BaseSkeleton :lines="5" />
    </div>

    <div
      v-else-if="notFound"
      class="rounded-[var(--radius-card)] border border-dashed border-outline-variant/60 bg-surface-container-lowest p-8 text-center"
    >
      <h3 class="text-base font-semibold text-on-surface">
        {{ session.t('issues.notAvailableTitle') }}
      </h3>
      <p class="mt-1 text-xs text-on-surface-variant">
        {{ session.t('issues.notAvailableBody') }}
      </p>
    </div>

    <ErrorCard v-else-if="loadError" :error="loadError" @retry="loadDetail" />

    <template v-else-if="issue">
      <!-- Conflict notice -->
      <div
        v-if="conflictNotice"
        class="flex items-start gap-2.5 rounded-[var(--radius-card)] border border-[var(--color-warning-border)] bg-[var(--color-warning-container)] p-3 text-xs text-[var(--color-on-warning-container)]"
      >
        <span class="material-symbols-outlined text-[18px] shrink-0 mt-0.5">sync_problem</span>
        <span>{{ conflictNotice }}</span>
      </div>

      <!-- Action error -->
      <div
        v-if="actionError"
        role="alert"
        class="rounded-[var(--radius-card)] border border-error/30 bg-error-container p-3 text-xs text-on-error-container"
      >
        {{ actionError }}
      </div>

      <!-- Duplicate banner -->
      <div
        v-if="issue.status === 'DUPLICATE' && issue.duplicate_of"
        class="flex flex-wrap items-center justify-between gap-3 rounded-[var(--radius-card)] border border-[var(--color-warning-border)] bg-[var(--color-warning-container)] p-3.5 text-xs text-[var(--color-on-warning-container)]"
      >
        <div class="flex items-start gap-2.5">
          <span class="material-symbols-outlined text-[18px] shrink-0 mt-0.5">content_copy</span>
          <div>
            <p class="font-semibold">{{ session.t('issues.detail.duplicateBannerTitle') }}</p>
            <p class="opacity-90 mt-0.5">{{ session.t('issues.detail.duplicateBannerBody') }}</p>
          </div>
        </div>
        <button
          type="button"
          class="rounded-[var(--radius-control)] bg-secondary px-3 py-1.5 font-semibold text-on-secondary hover:opacity-90 cursor-pointer shrink-0"
          @click="emit('select-issue', issue.duplicate_of)"
        >
          {{ session.t('issues.detail.viewOriginalIssue') }}
        </button>
      </div>

      <!-- Main Inspector Card -->
      <section class="rounded-[var(--radius-card)] border border-outline-variant/45 bg-surface-container-lowest p-5 shadow-card space-y-4">
        <div class="flex flex-col sm:flex-row sm:items-start justify-between gap-3">
          <div class="space-y-1.5 min-w-0">
            <div class="flex flex-wrap items-center gap-2">
              <span
                class="inline-flex items-center rounded-md border px-2.5 py-0.5 text-xs font-semibold"
                :class="statusBadgeClass(issue.status)"
              >
                {{ session.t(`issues.statuses.${issue.status}`) }}
              </span>
              <span
                v-if="issue.urgent"
                class="inline-flex items-center gap-1 rounded-md bg-error-container px-2.5 py-0.5 text-xs font-bold text-on-error-container"
              >
                <span class="material-symbols-outlined text-[14px]">priority_high</span>
                {{ session.t('issues.urgentBadge') }}
              </span>
              <span class="text-xs font-semibold uppercase tracking-wider text-primary">
                {{ session.t(`issues.categories.${issue.category}`) }}
              </span>
              <span class="text-xs text-on-surface-variant">·</span>
              <span class="text-xs text-on-surface-variant">{{ formatLocation(issue) }}</span>
            </div>

            <h2 class="font-headline-md text-lg sm:text-xl font-bold text-on-surface">
              {{ displayTitle }}
            </h2>

            <div class="flex flex-wrap items-center gap-2.5 text-xs text-on-surface-variant">
              <span>{{ session.t('issues.reportedOn', { date: formatDateTime(issue.created_at) }) }}</span>
              <template v-if="issue.i_reported">
                <span>·</span>
                <span class="font-semibold text-primary">{{ session.t('issues.reportedByYou') }}</span>
              </template>
            </div>
          </div>

          <div class="flex flex-wrap items-center gap-2 shrink-0">
            <RouterLink
              :to="{ name: 'issue-detail', params: { issueId: issue.id } }"
              class="inline-flex items-center gap-1 rounded-[var(--radius-control)] border border-outline-variant/60 bg-surface-container-low px-2.5 py-1.5 text-xs font-semibold text-on-surface hover:bg-surface-container transition-colors"
            >
              <span>{{ session.t('issues.inspectorOpenFull') }}</span>
              <span class="material-symbols-outlined text-[15px]">open_in_new</span>
            </RouterLink>

            <button
              v-if="issue.can_edit"
              type="button"
              data-testid="inspector-edit-btn"
              class="inline-flex items-center gap-1 rounded-[var(--radius-control)] border border-outline-variant/60 bg-surface-container-low px-2.5 py-1.5 text-xs font-semibold text-on-surface hover:bg-surface-container cursor-pointer transition-colors"
              @click="emit('edit', issue)"
            >
              <span class="material-symbols-outlined text-[15px]">edit</span>
              <span>{{ session.t('issues.detail.editButton') }}</span>
            </button>

            <button
              v-if="issue.can_edit"
              type="button"
              data-testid="inspector-withdraw-btn"
              class="inline-flex items-center gap-1 rounded-[var(--radius-control)] border border-error/30 bg-error-container/30 px-2.5 py-1.5 text-xs font-semibold text-error hover:bg-error-container/50 cursor-pointer transition-colors"
              @click="showWithdrawConfirm = true"
            >
              <span class="material-symbols-outlined text-[15px]">cancel</span>
              <span>{{ session.t('issues.detail.withdrawButton') }}</span>
            </button>
          </div>
        </div>

        <!-- 3-Step Lifecycle Pipeline -->
        <div class="rounded-[var(--radius-control)] border border-outline-variant/40 bg-surface-container-low/70 p-3.5">
          <div class="flex items-center justify-between text-xs font-semibold text-on-surface-variant mb-2.5">
            <span class="inline-flex items-center gap-1.5">
              <span class="material-symbols-outlined text-[16px] text-primary">timeline</span>
              <span>{{ session.t('issues.detail.lifecycleTitle') }}</span>
            </span>
            <span class="font-normal">{{ session.t(`issues.statuses.${issue.status}`) }}</span>
          </div>

          <div
            v-if="['DECLINED', 'DUPLICATE', 'WITHDRAWN'].includes(issue.status)"
            class="flex items-center gap-2.5 p-2.5 rounded-lg bg-surface-container text-xs"
          >
            <span class="material-symbols-outlined text-[18px] text-on-surface-variant">
              {{ issue.status === 'DUPLICATE' ? 'content_copy' : issue.status === 'WITHDRAWN' ? 'undo' : 'block' }}
            </span>
            <div>
              <span class="font-semibold text-on-surface">{{ session.t(`issues.statuses.${issue.status}`) }}</span>
              <span v-if="issue.ended_at" class="text-on-surface-variant ml-2">({{ formatDateTime(issue.ended_at) }})</span>
            </div>
          </div>

          <div v-else class="grid grid-cols-3 gap-2 pt-1">
            <!-- Step 1 -->
            <div class="flex flex-col items-center sm:items-start text-center sm:text-left gap-1">
              <div class="flex items-center justify-center sm:justify-start w-full">
                <div
                  class="w-6 h-6 rounded-full flex items-center justify-center text-[11px] font-bold shrink-0"
                  :class="
                    ['IN_PROGRESS', 'WAITING_FOR_CONTRACTOR', 'RESOLVED'].includes(issue.status)
                      ? 'bg-[var(--color-success)] text-on-primary'
                      : 'bg-primary text-on-primary ring-4 ring-primary/15'
                  "
                >
                  <span v-if="['IN_PROGRESS', 'WAITING_FOR_CONTRACTOR', 'RESOLVED'].includes(issue.status)" class="material-symbols-outlined text-[14px]">check</span>
                  <span v-else>1</span>
                </div>
                <div
                  class="hidden sm:block flex-1 h-0.5 mx-2 rounded"
                  :class="['IN_PROGRESS', 'WAITING_FOR_CONTRACTOR', 'RESOLVED'].includes(issue.status) ? 'bg-[var(--color-success)]' : 'bg-surface-container-high'"
                />
              </div>
              <span class="text-xs font-semibold text-on-surface">{{ session.t('issues.detail.lifecycleReported') }}</span>
            </div>

            <!-- Step 2 -->
            <div class="flex flex-col items-center sm:items-start text-center sm:text-left gap-1">
              <div class="flex items-center justify-center sm:justify-start w-full">
                <div
                  class="w-6 h-6 rounded-full flex items-center justify-center text-[11px] font-bold shrink-0"
                  :class="
                    issue.status === 'RESOLVED'
                      ? 'bg-[var(--color-success)] text-on-primary'
                      : ['IN_PROGRESS', 'WAITING_FOR_CONTRACTOR'].includes(issue.status)
                        ? 'bg-secondary text-on-secondary ring-4 ring-secondary/15'
                        : 'bg-surface-container-high text-on-surface-variant'
                  "
                >
                  <span v-if="issue.status === 'RESOLVED'" class="material-symbols-outlined text-[14px]">check</span>
                  <span v-else-if="['IN_PROGRESS', 'WAITING_FOR_CONTRACTOR'].includes(issue.status)" class="material-symbols-outlined text-[14px]">handyman</span>
                  <span v-else>2</span>
                </div>
                <div
                  class="hidden sm:block flex-1 h-0.5 mx-2 rounded"
                  :class="issue.status === 'RESOLVED' ? 'bg-[var(--color-success)]' : 'bg-surface-container-high'"
                />
              </div>
              <span
                class="text-xs font-semibold"
                :class="['IN_PROGRESS', 'WAITING_FOR_CONTRACTOR', 'RESOLVED'].includes(issue.status) ? 'text-on-surface' : 'text-on-surface-variant'"
              >
                {{ issue.status === 'WAITING_FOR_CONTRACTOR' ? session.t('issues.statuses.WAITING_FOR_CONTRACTOR') : session.t('issues.detail.lifecycleInProgress') }}
              </span>
            </div>

            <!-- Step 3 -->
            <div class="flex flex-col items-center sm:items-start text-center sm:text-left gap-1">
              <div class="flex items-center justify-center sm:justify-start w-full">
                <div
                  class="w-6 h-6 rounded-full flex items-center justify-center text-[11px] font-bold shrink-0"
                  :class="
                    issue.status === 'RESOLVED'
                      ? 'bg-[var(--color-success)] text-on-primary ring-4 ring-[var(--color-success)]/20'
                      : 'bg-surface-container-high text-on-surface-variant'
                  "
                >
                  <span v-if="issue.status === 'RESOLVED'" class="material-symbols-outlined text-[14px]">check</span>
                  <span v-else>3</span>
                </div>
              </div>
              <span
                class="text-xs font-semibold"
                :class="issue.status === 'RESOLVED' ? 'text-[var(--color-success)]' : 'text-on-surface-variant'"
              >
                {{ session.t('issues.detail.lifecycleResolved') }}
              </span>
            </div>
          </div>
        </div>

        <!-- Description -->
        <div class="rounded-[var(--radius-control)] border border-outline-variant/35 bg-surface-container-low/55 p-3.5 text-sm text-on-surface whitespace-pre-line space-y-2.5">
          <p v-if="displayDescription">{{ displayDescription }}</p>
          <p v-else class="italic text-on-surface-variant">{{ session.t('issues.detail.noDescription') }}</p>
          <TranslateButton :controller="issueTranslation" />
        </div>

        <!-- Follow Bar -->
        <div class="flex flex-wrap items-center justify-between gap-3 pt-2 border-t border-outline-variant/35">
          <div class="flex items-center gap-2 text-xs">
            <span class="material-symbols-outlined text-[18px] text-on-surface-variant">group</span>
            <strong class="text-on-surface">{{ session.t('issues.followersCount', { count: issue.followers }) }}</strong>
            <span class="text-on-surface-variant hidden sm:inline">· {{ session.t('issues.detail.followersPrivacyHint') }}</span>
          </div>

          <div class="flex items-center gap-2">
            <BaseButton
              v-if="issue.can_follow"
              data-testid="inspector-follow-btn"
              variant="primary"
              size="sm"
              :loading="isFollowBusy"
              @click="handleToggleFollow(true)"
            >
              {{ session.t('issues.followAction') }}
            </BaseButton>
            <template v-else-if="issue.i_follow">
              <span class="inline-flex items-center gap-1 rounded-[var(--radius-control)] bg-primary-fixed px-2.5 py-1 text-xs font-semibold text-on-primary-fixed">
                <span class="material-symbols-outlined text-[15px]">check_circle</span>
                {{ session.t('issues.detail.youFollowThisIssue') }}
              </span>
              <BaseButton
                v-if="isOpenStatus"
                data-testid="inspector-unfollow-btn"
                variant="secondary"
                size="sm"
                :loading="isFollowBusy"
                @click="handleToggleFollow(false)"
              >
                {{ session.t('issues.detail.stopFollowing') }}
              </BaseButton>
            </template>
          </div>
        </div>
      </section>

      <!-- Photos Section -->
      <IssuePhotos
        :issue-id="issue.id"
        :photos="issue.photos || []"
        :can-add-photo="Boolean(issue.can_add_photo)"
        :issue-open="isOpenStatus"
        :photos-delete-at="issue.photos_delete_at || null"
        @uploaded="handlePhotoUploaded"
        @deleted="handlePhotoDeleted"
        @photo-gone="handlePhotoGone"
        @sync-needed="refreshQuietly"
      />

      <!-- Board Panel (BOARD/CHAIRMAN only) -->
      <IssueBoardActions
        v-if="isBoardOrChairman"
        :issue="issue"
        :is-open-status="isOpenStatus"
        :status-badge-class="statusBadgeClass"
        :format-location="formatLocation"
        @updated="handleBoardUpdated"
        @action-error="actionError = $event; conflictNotice = ''"
        @conflict-reload="handleBoardConflictReload"
        @before-mutation="refreshSeq += 1"
      />

      <!-- Status Timeline -->
      <section class="rounded-[var(--radius-card)] border border-outline-variant/45 bg-surface-container-lowest p-4 sm:p-5 shadow-card space-y-3">
        <h3 class="text-xs font-bold uppercase tracking-wider text-on-surface-variant">
          {{ isBoardOrChairman ? session.t('issues.board.actionLogTitle') : session.t('issues.detail.timelineTitle') }}
        </h3>
        <ol class="relative border-s border-outline-variant/50 ms-2.5 space-y-4">
          <li
            v-for="(entry, idx) in issue.timeline"
            :key="`${entry.action}-${entry.status}-${entry.at}-${idx}`"
            class="ms-4"
          >
            <span
              class="absolute -start-2 flex h-4 w-4 items-center justify-center rounded-full ring-4 ring-surface-container-lowest"
              :class="idx === issue.timeline.length - 1 ? 'bg-primary' : 'bg-surface-container-high'"
            />
            <div class="flex flex-wrap items-center justify-between gap-2 text-xs">
              <div class="flex flex-wrap items-center gap-2">
                <span
                  class="inline-flex items-center rounded-md border px-2 py-0.5 font-semibold"
                  :class="statusBadgeClass(entry.status)"
                >
                  {{
                    entry.action === 'URGENT_CLEARED'
                      ? session.t('issues.detail.urgentClearedAction')
                      : session.t(`issues.statuses.${entry.status}`)
                  }}
                </span>
                <AuthorBadge v-if="isBoardOrChairman && entry.changed_by" :badge="entry.changed_by" />
              </div>
              <time class="text-on-surface-variant">{{ formatDateTime(entry.at) }}</time>
            </div>
          </li>
        </ol>
      </section>
    </template>

    <!-- Withdraw Confirmation Modal (uses BaseModal for Escape + focus hygiene) -->
    <BaseModal
      :open="showWithdrawConfirm"
      :title="session.t('issues.detail.withdrawConfirmTitle')"
      max-width="max-w-md"
      @close="!isWithdrawing && (showWithdrawConfirm = false)"
    >
      <div class="space-y-3">
        <p class="text-sm text-on-surface-variant">
          {{ session.t('issues.detail.withdrawConfirmBody') }}
        </p>
        <p
          v-if="(issue?.photos?.length || 0) > 0"
          class="rounded-xl border border-[var(--color-warning-border)] bg-[var(--color-warning-container)] px-3 py-2 text-xs font-medium text-[var(--color-on-warning-container)] flex items-center gap-2"
        >
          <span class="material-symbols-outlined text-[16px] shrink-0">photo_library</span>
          <span>{{ session.t('issues.photos.confirmPhotosDeletedWarning') }}</span>
        </p>
      </div>
      <template #footer>
        <BaseButton variant="secondary" :disabled="isWithdrawing" @click="showWithdrawConfirm = false">
          {{ session.t('common.cancel') }}
        </BaseButton>
        <BaseButton variant="danger" :loading="isWithdrawing" @click="handleConfirmWithdraw">
          {{ session.t('issues.detail.withdrawButton') }}
        </BaseButton>
      </template>
    </BaseModal>
  </div>
</template>
