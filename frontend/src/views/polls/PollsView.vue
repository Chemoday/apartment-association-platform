<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { useSessionStore } from '@/stores/session.js'
import { asApiErrorLike } from '@/api/client.js'
import type { PollStatus, PollSummary, PollView } from '@/api/schema.js'
import { listPolls } from '@/api/endpoints/governance.js'
import { formatPollDateTime } from '@/utils/pollValidation.js'
import { formatTargetScopeLabel } from '@/utils/objectName.js'
import BaseEmptyState from '@/components/base/BaseEmptyState.vue'
import BaseButton from '@/components/base/BaseButton.vue'
import BaseSkeleton from '@/components/base/BaseSkeleton.vue'
import ErrorCard from '@/components/domain/ErrorCard.vue'
import PollInlineInspector from './components/PollInlineInspector.vue'
import PollsCompactTable from './components/PollsCompactTable.vue'

type ViewMode = 'split' | 'table'
type PollFilterTabKey = 'ALL' | 'NEEDS_VOTE' | 'VOTED' | PollStatus

interface PollFilterTab {
  key: PollFilterTabKey
  label: string
  count: number
  highlight?: boolean
  icon?: string
}

const VIEW_MODE_STORAGE_KEY = 'kortermaja_polls_view_mode'

function readStoredViewMode(): ViewMode {
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      const saved = window.localStorage.getItem(VIEW_MODE_STORAGE_KEY)
      if (saved === 'split' || saved === 'table') return saved
    }
  } catch {
    // Ignore storage read errors
  }
  return 'split'
}

const session = useSessionStore()

const viewMode = ref<ViewMode>(readStoredViewMode())
const selectedPollId = ref('')
const expandedTableId = ref('')
const pendingSwitchTarget = ref<{ kind: 'split' | 'table' | 'filter'; id: string } | null>(
  null,
)

const splitInspectorRef = ref<InstanceType<typeof PollInlineInspector> | null>(null)
const tableRef = ref<InstanceType<typeof PollsCompactTable> | null>(null)

function setViewMode(mode: ViewMode) {
  viewMode.value = mode
  pendingSwitchTarget.value = null
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      window.localStorage.setItem(VIEW_MODE_STORAGE_KEY, mode)
    }
  } catch {
    // Ignore storage write errors
  }
}

const polls = ref<PollSummary[]>([])
const loading = ref(false)
const loadError = ref<unknown>(null)
const statusFilter = ref<PollFilterTabKey>('ALL')
const searchQuery = ref('')

const isBoardOrChairman = computed(() =>
  ['CHAIRMAN', 'BOARD'].includes(session.me?.building_role || ''),
)

const needsVoteCount = computed(
  () => polls.value.filter((p) => p.can_answer && !p.answered && p.status === 'OPEN').length,
)
const openCount = computed(
  () => polls.value.filter((p) => p.status === 'OPEN').length,
)
const votedCount = computed(
  () => polls.value.filter((p) => p.answered).length,
)
const closedCount = computed(
  () => polls.value.filter((p) => p.status === 'CLOSED').length,
)
const cancelledCount = computed(
  () => polls.value.filter((p) => p.status === 'CANCELLED').length,
)

const filterTabs = computed<PollFilterTab[]>(() => {
  const base: PollFilterTab[] = [
    { key: 'ALL', label: session.t('polls.filters.all'), count: polls.value.length },
    {
      key: 'NEEDS_VOTE',
      label: session.t('polls.filters.needsVote'),
      count: needsVoteCount.value,
      highlight: needsVoteCount.value > 0,
      icon: 'schedule',
    },
    { key: 'OPEN', label: session.t('polls.filters.open'), count: openCount.value },
    { key: 'VOTED', label: session.t('polls.filters.voted'), count: votedCount.value },
    { key: 'CLOSED', label: session.t('polls.filters.closed'), count: closedCount.value },
    { key: 'CANCELLED', label: session.t('polls.filters.cancelled'), count: cancelledCount.value },
  ]
  if (isBoardOrChairman.value) {
    base.splice(4, 0, {
      key: 'DRAFT',
      label: session.t('polls.filters.draft'),
      count: polls.value.filter((p) => p.status === 'DRAFT').length,
    })
  }
  return base
})

const filteredPolls = computed(() => {
  let list = polls.value
  if (statusFilter.value === 'NEEDS_VOTE') {
    list = list.filter((p) => p.can_answer && !p.answered && p.status === 'OPEN')
  } else if (statusFilter.value === 'VOTED') {
    list = list.filter((p) => p.answered)
  } else if (statusFilter.value !== 'ALL') {
    list = list.filter((p) => p.status === statusFilter.value)
  }

  const q = searchQuery.value.trim().toLowerCase()
  if (!q) return list
  return list.filter(
    (p) =>
      String(p.title || '').toLowerCase().includes(q) ||
      String(p.description || '').toLowerCase().includes(q),
  )
})

const hasActiveFilter = computed(
  () => statusFilter.value !== 'ALL' || searchQuery.value.trim().length > 0,
)

watch(
  filteredPolls,
  (list) => {
    if (!list.length) {
      selectedPollId.value = ''
      expandedTableId.value = ''
      return
    }
    if (!list.some((p) => p.id === selectedPollId.value)) {
      selectedPollId.value = list[0].id
    }
    if (expandedTableId.value && !list.some((p) => p.id === expandedTableId.value)) {
      expandedTableId.value = ''
    }
  },
  { immediate: true },
)

let fetchPollsSeq = 0
let pollsController: AbortController | null = null
let isUnmounted = false

function abortPollsRequest() {
  if (pollsController) {
    try {
      pollsController.abort()
    } catch {
      /* ignore */
    }
    pollsController = null
  }
}

async function fetchPolls() {
  if (isUnmounted) return
  const seq = ++fetchPollsSeq
  abortPollsRequest()
  const ctrl = new AbortController()
  pollsController = ctrl

  loading.value = true
  loadError.value = null
  pendingSwitchTarget.value = null

  try {
    const res = await listPolls({ signal: ctrl.signal })
    if (isUnmounted || seq !== fetchPollsSeq) return
    polls.value = Array.isArray(res) ? res : []
  } catch (err) {
    if (isUnmounted || seq !== fetchPollsSeq) return
    const apiErr = asApiErrorLike(err)
    if (apiErr.name === 'AbortError' || apiErr.errorCode === 'REQUEST_ABORTED') return
    loadError.value = err
  } finally {
    if (seq === fetchPollsSeq) {
      loading.value = false
      if (pollsController === ctrl) pollsController = null
    }
  }
}

function resetFilters() {
  statusFilter.value = 'ALL'
  searchQuery.value = ''
}

function selectStatusFilter(nextKey: PollFilterTabKey) {
  if (nextKey === statusFilter.value) return
  const hasUnsaved =
    viewMode.value === 'split'
      ? Boolean(splitInspectorRef.value?.hasUnsavedChanges?.())
      : Boolean(expandedTableId.value && tableRef.value?.hasUnsavedChanges?.())
  if (hasUnsaved) {
    pendingSwitchTarget.value = { kind: 'filter', id: nextKey }
    return
  }
  pendingSwitchTarget.value = null
  statusFilter.value = nextKey
}

function selectPollInSplit(pollId: string) {
  if (pollId === selectedPollId.value) return
  if (splitInspectorRef.value?.hasUnsavedChanges?.()) {
    pendingSwitchTarget.value = { kind: 'split', id: pollId }
    return
  }
  pendingSwitchTarget.value = null
  selectedPollId.value = pollId
}

function toggleTableExpand(pollId: string) {
  const nextId = expandedTableId.value === pollId ? '' : pollId
  if (expandedTableId.value && tableRef.value?.hasUnsavedChanges?.()) {
    pendingSwitchTarget.value = { kind: 'table', id: nextId }
    return
  }
  pendingSwitchTarget.value = null
  expandedTableId.value = nextId
}

function confirmPendingSwitch() {
  if (!pendingSwitchTarget.value) return
  const target = pendingSwitchTarget.value
  pendingSwitchTarget.value = null
  if (target.kind === 'split') {
    selectedPollId.value = target.id
  } else if (target.kind === 'table') {
    expandedTableId.value = target.id
  } else {
    statusFilter.value = target.id as PollFilterTabKey
  }
}

function syncSummaryFromPollView(updated: PollView) {
  const aptIds = updated.answerable_apartment_ids || []
  const answeredSet = new Set((updated.my_ballots || []).map((b) => b.apartment_id).filter(Boolean))
  const isAllAnswered =
    updated.status === 'CANCELLED'
      ? false
      : updated.unit === 'APARTMENT' && aptIds.length > 0
        ? aptIds.every((id) => answeredSet.has(id))
        : (updated.my_ballots || []).length > 0

  polls.value = polls.value.map((p) =>
    p.id === updated.id
      ? {
          ...p,
          status: updated.status,
          closes_at: updated.closes_at,
          closed_at: updated.closed_at,
          cancelled_at: updated.cancelled_at,
          can_answer: updated.can_answer,
          results_available: updated.results_available,
          answerable_apartment_ids: updated.answerable_apartment_ids,
          answered: isAllAnswered,
        }
      : p,
  )
}

function statusBadgeClass(status: PollStatus) {
  if (status === 'OPEN') {
    return 'bg-[var(--color-success-container)] text-[var(--color-on-success-container)] border-[var(--color-success-border)]'
  }
  if (status === 'CLOSED') {
    return 'bg-surface-container-high text-on-surface-variant border-outline-variant/60'
  }
  if (status === 'CANCELLED') {
    return 'bg-error-container text-on-error-container border-error/30'
  }
  return 'bg-[var(--color-warning-container)] text-[var(--color-on-warning-container)] border-[var(--color-warning-border)]'
}

watch(
  () => [session.actingUserId, session.sessionRevision],
  () => {
    fetchPolls()
  },
)

onMounted(() => {
  fetchPolls()
})

onBeforeUnmount(() => {
  isUnmounted = true
  fetchPollsSeq += 1
  abortPollsRequest()
})
</script>

<template>
  <div class="w-full max-w-[1280px] mx-auto px-3 sm:px-gutter py-space-lg space-y-5">
    <!-- Page Header + Top View-Mode Switcher -->
    <header class="flex flex-col gap-3 lg:flex-row lg:items-end lg:justify-between border-b border-outline-variant/45 pb-4">
      <div>
        <p class="font-label-md text-xs font-semibold uppercase tracking-wider text-primary">
          {{ session.t('polls.eyebrow') }}
        </p>
        <h1 class="mt-1 font-headline-xl text-2xl font-bold tracking-tight text-on-surface sm:text-3xl">
          {{ session.t('polls.title') }}
        </h1>
        <p class="mt-1 text-sm text-on-surface-variant">
          {{ session.t('polls.subtitle') }}
        </p>
      </div>

      <div class="flex flex-wrap items-center gap-2.5">
        <div
          data-testid="polls-view-mode-switcher"
          role="group"
          :aria-label="session.t('polls.viewModeLabel')"
          class="inline-flex items-center gap-1 p-1 rounded-[var(--radius-control)] bg-surface-container-low border border-outline-variant/50"
        >
          <button
            type="button"
            data-testid="polls-mode-split"
            :aria-pressed="viewMode === 'split'"
            class="px-3 py-1.5 rounded-[7px] text-xs font-semibold transition-colors inline-flex items-center gap-1.5 cursor-pointer"
            :class="
              viewMode === 'split'
                ? 'bg-primary text-on-primary shadow-xs'
                : 'text-on-surface-variant hover:text-on-surface'
            "
            @click="setViewMode('split')"
          >
            <span class="material-symbols-outlined text-[15px]">vertical_split</span>
            <span>{{ session.t('polls.viewModeSplit') }}</span>
          </button>
          <button
            type="button"
            data-testid="polls-mode-table"
            :aria-pressed="viewMode === 'table'"
            class="px-3 py-1.5 rounded-[7px] text-xs font-semibold transition-colors inline-flex items-center gap-1.5 cursor-pointer"
            :class="
              viewMode === 'table'
                ? 'bg-primary text-on-primary shadow-xs'
                : 'text-on-surface-variant hover:text-on-surface'
            "
            @click="setViewMode('table')"
          >
            <span class="material-symbols-outlined text-[15px]">table_rows</span>
            <span>{{ session.t('polls.viewModeTable') }}</span>
          </button>
        </div>

        <RouterLink
          v-if="isBoardOrChairman"
          :to="{ name: 'poll-new' }"
          data-testid="polls-new-poll-btn"
          class="min-h-[40px] inline-flex items-center gap-2 rounded-[var(--radius-control)] bg-primary px-4 py-2 text-sm font-semibold text-on-primary transition-all hover:brightness-95"
        >
          <span class="material-symbols-outlined text-[18px]">add</span>
          <span>{{ session.t('polls.board.newPollBtn') }}</span>
        </RouterLink>
      </div>
    </header>

    <!-- Status Filter & Search Bar -->
    <div class="rounded-[var(--radius-card)] border border-outline-variant/45 bg-surface-container-lowest p-3.5 shadow-card flex flex-col sm:flex-row sm:items-center justify-between gap-3">
      <div
        class="flex flex-wrap items-center gap-1.5"
        role="tablist"
        :aria-label="session.t('polls.filters.ariaLabel')"
      >
        <button
          v-for="tab in filterTabs"
          :key="tab.key"
          type="button"
          role="tab"
          :aria-selected="statusFilter === tab.key"
          :data-testid="`polls-filter-${tab.key.toLowerCase()}`"
          class="min-h-[40px] inline-flex items-center gap-1.5 rounded-[var(--radius-control)] px-3 py-1.5 text-xs font-semibold transition-colors cursor-pointer"
          :class="
            statusFilter === tab.key
              ? tab.key === 'NEEDS_VOTE'
                ? 'bg-secondary text-on-secondary shadow-2xs'
                : 'bg-primary text-on-primary shadow-2xs'
              : tab.highlight
                ? 'bg-[var(--color-warning-container)] text-[var(--color-on-warning-container)] border border-[var(--color-warning-border)] hover:brightness-95'
                : 'bg-surface-container-low text-on-surface-variant hover:bg-surface-container hover:text-on-surface border border-outline-variant/45'
          "
          @click="selectStatusFilter(tab.key)"
        >
          <span v-if="tab.icon" class="material-symbols-outlined text-[15px]">{{ tab.icon }}</span>
          <span>{{ tab.label }}</span>
          <span
            class="px-1.5 py-0.5 rounded-full text-[10px] font-bold"
            :class="
              statusFilter === tab.key
                ? tab.key === 'NEEDS_VOTE'
                  ? 'bg-on-secondary/15 text-on-secondary'
                  : 'bg-on-primary/15 text-on-primary'
                : tab.highlight
                  ? 'bg-[var(--color-warning-border)]/40 text-[var(--color-on-warning-container)]'
                  : 'bg-surface-container-highest text-on-surface-variant'
            "
          >
            {{ tab.count }}
          </span>
        </button>
      </div>

      <div class="relative w-full sm:w-64 shrink-0">
        <span class="material-symbols-outlined text-[17px] text-on-surface-variant absolute left-2.5 top-1/2 -translate-y-1/2">
          search
        </span>
        <input
          v-model="searchQuery"
          data-testid="polls-search-input"
          type="search"
          :placeholder="session.t('polls.searchPlaceholder')"
          class="w-full min-h-[40px] rounded-[var(--radius-control)] border border-outline-variant/50 bg-surface-container-low pl-8 pr-3 py-1.5 text-xs text-on-surface placeholder:text-on-surface-variant focus:outline-none focus:border-primary"
        />
      </div>
    </div>

    <!-- Error State -->
    <ErrorCard
      v-if="loadError"
      :error="loadError"
      @retry="fetchPolls"
    />

    <!-- Loading State -->
    <div
      v-else-if="loading"
      class="rounded-[var(--radius-card)] border border-outline-variant/45 bg-surface-container-lowest p-6 shadow-card"
    >
      <BaseSkeleton :lines="4" />
    </div>

    <!-- Empty State -->
    <div v-else-if="filteredPolls.length === 0" data-testid="polls-empty-state">
      <BaseEmptyState
        :icon="hasActiveFilter ? 'search_off' : 'how_to_vote'"
        :title="hasActiveFilter ? session.t('polls.emptySearchTitle') : session.t('polls.emptyTitle')"
        :description="hasActiveFilter ? session.t('polls.emptySearchSubtitle') : session.t('polls.emptySubtitle')"
      >
        <BaseButton
          v-if="hasActiveFilter"
          data-testid="polls-reset-filters-btn"
          variant="secondary"
          size="sm"
          @click="resetFilters"
        >
          {{ session.t('polls.resetFiltersBtn') }}
        </BaseButton>
      </BaseEmptyState>
    </div>

    <template v-else>
      <!-- Inline Unsaved Changes Switch Guard -->
      <div
        v-if="pendingSwitchTarget"
        data-testid="polls-unsaved-switch-banner"
        class="rounded-[var(--radius-card)] border border-[var(--color-warning-border)] bg-[var(--color-warning-container)] p-3.5 flex flex-wrap items-center justify-between gap-3 text-xs text-[var(--color-on-warning-container)]"
      >
        <span class="font-semibold">{{ session.t('polls.inspectorUnsavedSwitchConfirm') }}</span>
        <div class="flex items-center gap-2">
          <button
            type="button"
            class="rounded-[var(--radius-control)] border border-outline-variant/60 bg-surface-container-lowest px-3 py-1.5 font-semibold text-on-surface cursor-pointer"
            @click="pendingSwitchTarget = null"
          >
            {{ session.t('common.cancel') }}
          </button>
          <button
            type="button"
            data-testid="polls-confirm-switch-btn"
            class="rounded-[var(--radius-control)] bg-primary px-3 py-1.5 font-semibold text-on-primary cursor-pointer"
            @click="confirmPendingSwitch"
          >
            {{ session.t('polls.inspectorConfirmSwitchBtn') }}
          </button>
        </div>
      </div>

      <!-- MODE 1: MASTER–DETAIL SPLIT -->
      <div
        v-if="viewMode === 'split'"
        class="grid grid-cols-1 lg:grid-cols-12 gap-space-lg items-start"
      >
        <aside
          data-testid="polls-list"
          class="lg:col-span-4 space-y-2.5 lg:sticky lg:top-20 lg:max-h-[calc(100vh-6rem)] lg:overflow-y-auto pr-0.5"
        >
          <button
            v-for="poll in filteredPolls"
            :key="poll.id"
            type="button"
            data-testid="polls-split-row"
            class="w-full text-left rounded-[var(--radius-card)] border p-3.5 transition-colors cursor-pointer space-y-2"
            :class="
              selectedPollId === poll.id
                ? 'bg-primary-fixed/40 border-primary/50 shadow-card'
                : 'bg-surface-container-lowest border-outline-variant/45 hover:border-primary/40'
            "
            @click="selectPollInSplit(poll.id)"
          >
            <div class="flex flex-wrap items-center gap-1.5">
              <span
                class="inline-flex items-center rounded border px-1.5 py-0.5 text-[11px] font-semibold"
                :class="statusBadgeClass(poll.status)"
              >
                {{ session.t(`polls.status.${poll.status}`) }}
              </span>

              <span
                v-if="poll.can_answer && !poll.answered"
                data-testid="poll-please-answer-badge"
                class="inline-flex items-center gap-1 rounded border border-[var(--color-warning-border)] bg-[var(--color-warning-container)] px-1.5 py-0.5 text-[11px] font-semibold text-[var(--color-on-warning-container)]"
              >
                <span class="material-symbols-outlined text-[13px]">schedule</span>
                {{ session.t('polls.pleaseAnswerBadge') }}
              </span>

              <span
                v-else-if="poll.answered && poll.status !== 'CANCELLED'"
                data-testid="poll-answered-badge"
                class="inline-flex items-center gap-1 rounded bg-secondary-container px-1.5 py-0.5 text-[11px] font-semibold text-on-secondary-container"
              >
                <span class="material-symbols-outlined text-[13px]">check_circle</span>
                {{
                  poll.unit === 'APARTMENT'
                    ? session.t('polls.yourApartmentAnsweredBadge')
                    : session.t('polls.youAnsweredBadge')
                }}
              </span>
            </div>

            <h2 class="text-sm font-semibold text-on-surface leading-snug line-clamp-2">
              {{ poll.title }}
            </h2>

            <div class="flex flex-wrap items-center justify-between gap-2 pt-1.5 border-t border-outline-variant/30 text-[11px] text-on-surface-variant">
              <span class="font-mono">
                <template v-if="poll.status === 'OPEN'">
                  {{ session.t('polls.closesAtLabel', { date: formatPollDateTime(poll.closes_at, session.lang) }) }}
                </template>
                <template v-else-if="poll.status === 'CLOSED'">
                  {{ session.t('polls.closedAtLabel', { date: formatPollDateTime(poll.closed_at || poll.closes_at, session.lang) }) }}
                </template>
                <template v-else-if="poll.status === 'CANCELLED'">
                  {{ session.t('polls.cancelledAtLabel', { date: formatPollDateTime(poll.cancelled_at || poll.closes_at, session.lang) }) }}
                </template>
                <template v-else>
                  {{ session.t('polls.closesAtLabel', { date: formatPollDateTime(poll.closes_at, session.lang) }) }}
                </template>
              </span>
              <span class="truncate max-w-[140px]">{{ formatTargetScopeLabel(poll, session.t) }}</span>
            </div>
          </button>
        </aside>

        <div class="lg:col-span-8 min-w-0">
          <PollInlineInspector
            ref="splitInspectorRef"
            :poll-id="selectedPollId"
            @ballot-saved="syncSummaryFromPollView"
            @poll-reloaded="syncSummaryFromPollView"
          />
        </div>
      </div>

      <!-- MODE 2: COMPACT OVERVIEW TABLE -->
      <PollsCompactTable
        v-else
        ref="tableRef"
        :polls="filteredPolls"
        :expanded-id="expandedTableId"
        @toggle-expand="toggleTableExpand"
        @ballot-saved="syncSummaryFromPollView"
        @poll-reloaded="syncSummaryFromPollView"
      />
    </template>
  </div>
</template>
