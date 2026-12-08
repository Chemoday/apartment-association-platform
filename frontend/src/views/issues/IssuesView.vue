<script setup lang="ts">
import { ref, computed, onMounted, onBeforeUnmount, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useSessionStore } from '@/stores/session.js'
import { asApiErrorLike } from '@/api/client.js'
import type { IssueCategory, IssueStatus, IssueSummary, IssueView } from '@/api/schema.js'
import { listIssues, getIssueForm, followIssue } from '@/api/endpoints/issues.js'
import type { ListIssuesParams } from '@/api/endpoints/issues.js'
import { localizeError } from '@/locales/index.js'
import {
  ISSUE_CATEGORIES,
  ALL_ISSUE_STATUSES,
  isIssueOpen,
} from '@/utils/issues.js'
import { formatDate as formatTallinnDate } from '@/utils/dates.js'
import ErrorCard from '@/components/domain/ErrorCard.vue'
import ForbiddenView from '@/views/errors/ForbiddenView.vue'
import IssueFormModal from './components/IssueFormModal.vue'
import IssueInlineInspector from './components/IssueInlineInspector.vue'
import IssuesCompactTable from './components/IssuesCompactTable.vue'

type ViewMode = 'split' | 'table'

const VIEW_MODE_STORAGE_KEY = 'kortermaja_issues_view_mode'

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

const route = useRoute()
const router = useRouter()
const session = useSessionStore()

const viewMode = ref<ViewMode>(readStoredViewMode())
const selectedIssueId = ref('')
const expandedTableId = ref('')

function setViewMode(mode: ViewMode) {
  viewMode.value = mode
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      window.localStorage.setItem(VIEW_MODE_STORAGE_KEY, mode)
    }
  } catch {
    // Ignore storage write errors
  }
}

const issues = ref<IssueSummary[]>([])
const entrances = ref<number[]>([1, 2])
const isLoading = ref(true)
const loadError = ref<unknown>(null)
const followError = ref('')

const isForbidden = computed(
  () => loadError.value != null && asApiErrorLike(loadError.value).status === 403,
)

const statusTab = ref<'ALL' | 'OPEN' | 'ENDED' | IssueStatus>('ALL')
const selectedCategory = ref<'' | IssueCategory>('')
const selectedEntrance = ref('')
const includeOld = ref(false)
const personalScope = ref<'ALL' | 'MY_REPORTED' | 'TRACKED'>('ALL')
const urgentOnly = ref(false)
const searchQuery = ref('')

const showReportModal = ref(false)
const editingIssue = ref<IssueView | null>(null)
const followingId = ref('')
const inspectorRef = ref<InstanceType<typeof IssueInlineInspector> | null>(null)

const isBoardOrChairman = computed(() =>
  ['CHAIRMAN', 'BOARD'].includes(session.me?.building_role || ''),
)

const myReportedCount = computed(() => issues.value.filter((i) => i.i_reported).length)
const myFollowedCount = computed(() => issues.value.filter((i) => i.i_follow).length)
const urgentCount = computed(
  () => issues.value.filter((i) => i.urgent && isIssueOpen(i.status)).length,
)

const hasAnyActiveFilter = computed(
  () =>
    statusTab.value !== 'ALL' ||
    personalScope.value !== 'ALL' ||
    urgentOnly.value ||
    searchQuery.value.trim().length > 0 ||
    selectedCategory.value !== '' ||
    selectedEntrance.value !== '' ||
    includeOld.value,
)

const CATEGORY_ICONS: Record<IssueCategory, string> = {
  LIGHTING: 'lightbulb',
  DOORS_AND_LOCKS: 'door_front',
  LIFT: 'elevator',
  HEATING: 'thermostat',
  WATER_AND_SEWAGE: 'water_drop',
  ELECTRICITY: 'bolt',
  CLEANING: 'cleaning_services',
  WASTE: 'delete',
  YARD: 'park',
  ROOF_AND_FACADE: 'roofing',
  OTHER: 'build',
}

function getCategoryIcon(category: IssueCategory) {
  return CATEGORY_ICONS[category] || 'report_problem'
}

function statusBadgeClass(status: IssueStatus) {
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

let metaAbortController: AbortController | null = null

async function fetchFormMetadata() {
  if (metaAbortController) {
    try {
      metaAbortController.abort()
    } catch {
      /* ignore */
    }
  }
  metaAbortController = new AbortController()
  try {
    const meta = await getIssueForm({ signal: metaAbortController.signal })
    if (Array.isArray(meta?.entrances) && meta.entrances.length > 0) {
      entrances.value = meta.entrances
    }
  } catch {
    // Keep default entrances [1, 2]
  }
}

let issuesLoadSeq = 0
let issuesAbortController: AbortController | null = null

async function loadIssues() {
  const seq = ++issuesLoadSeq
  if (issuesAbortController) {
    try {
      issuesAbortController.abort()
    } catch {
      /* ignore */
    }
  }
  issuesAbortController = new AbortController()
  const signal = issuesAbortController.signal
  const startActingUserId = session.actingUserId

  isLoading.value = true
  loadError.value = null
  try {
    const params: ListIssuesParams = { signal }
    if (statusTab.value && statusTab.value !== 'ALL') {
      params.status = statusTab.value
    }
    if (selectedCategory.value) {
      params.category = selectedCategory.value
    }
    if (selectedEntrance.value !== '') {
      params.entrance = selectedEntrance.value
    }
    if (isBoardOrChairman.value && includeOld.value) {
      params.include_old = true
    }
    const data = await listIssues(params)
    if (seq !== issuesLoadSeq || session.actingUserId !== startActingUserId) return
    issues.value = Array.isArray(data) ? data : []
  } catch (err) {
    const apiErr = asApiErrorLike(err)
    if (seq !== issuesLoadSeq || apiErr.errorCode === 'REQUEST_ABORTED') return
    loadError.value = err
  } finally {
    if (seq === issuesLoadSeq) {
      isLoading.value = false
    }
  }
}

const filteredIssues = computed(() => {
  const q = searchQuery.value.trim().toLowerCase()
  return issues.value.filter((item) => {
    if (personalScope.value === 'MY_REPORTED' && !item.i_reported) return false
    if (personalScope.value === 'TRACKED' && !item.i_follow) return false
    if (urgentOnly.value && !item.urgent) return false
    if (q) {
      const matchTitle = (item.title || '').toLowerCase().includes(q)
      const matchPlace = (item.place || '').toLowerCase().includes(q)
      const catLabel = session.t(`issues.categories.${item.category}`).toLowerCase()
      if (!matchTitle && !matchPlace && !catLabel.includes(q)) return false
    }
    return true
  })
})

const openIssuesList = computed(() =>
  filteredIssues.value.filter((item) => isIssueOpen(item.status)),
)
const endedIssuesList = computed(() =>
  filteredIssues.value.filter((item) => !isIssueOpen(item.status)),
)

watch(
  filteredIssues,
  (list) => {
    if (!list.length) {
      selectedIssueId.value = ''
      return
    }
    if (!list.some((item) => item.id === selectedIssueId.value)) {
      selectedIssueId.value = list[0].id
    }
  },
  { immediate: true },
)

function formatLocation(issue: Pick<IssueSummary, 'entrance' | 'place'>) {
  const base =
    issue.entrance === null || issue.entrance === undefined
      ? session.t('issues.locationOutside')
      : session.t('issues.locationEntrance', { n: issue.entrance })
  return issue.place ? `${base} · ${issue.place}` : base
}

function formatDate(isoStr: string | null | undefined) {
  if (!isoStr) return ''
  return formatTallinnDate(isoStr, session.lang || 'en')
}

let isUnmounted = false

async function handleQuickFollow(issue: IssueSummary, event?: Event) {
  event?.stopPropagation()
  if (!issue?.can_follow || followingId.value) return
  const startUser = session.actingUserId
  followingId.value = issue.id
  followError.value = ''
  try {
    const updated = await followIssue(issue.id)
    if (isUnmounted || session.actingUserId !== startUser) return
    const idx = issues.value.findIndex((i) => i.id === issue.id)
    if (idx !== -1 && updated) {
      issues.value[idx] = { ...issues.value[idx], ...updated }
    }
    if (selectedIssueId.value === issue.id && inspectorRef.value) {
      await inspectorRef.value.refresh()
    }
  } catch (err) {
    if (isUnmounted || session.actingUserId !== startUser) return
    followError.value = localizeError(asApiErrorLike(err), session.lang)
    await loadIssues()
  } finally {
    if (!isUnmounted && session.actingUserId === startUser) {
      followingId.value = ''
    }
  }
}

function handleInspectorUpdated(updated: IssueView) {
  const idx = issues.value.findIndex((i) => i.id === updated.id)
  if (idx !== -1) {
    issues.value[idx] = { ...issues.value[idx], ...updated }
  } else {
    loadIssues()
  }
}

function openCreateModal() {
  editingIssue.value = null
  showReportModal.value = true
}

function openEditModal(issue: IssueView) {
  editingIssue.value = issue
  showReportModal.value = true
}

function handleModalSaved(saved?: IssueView) {
  showReportModal.value = false
  editingIssue.value = null
  if (saved?.id) {
    selectedIssueId.value = saved.id
    loadIssues()
    if (inspectorRef.value && selectedIssueId.value === saved.id) {
      inspectorRef.value.refresh()
    }
  } else {
    loadIssues()
  }
}

function handleSuggestionFollowed(updated?: IssueView) {
  showReportModal.value = false
  editingIssue.value = null
  if (updated?.id) {
    selectedIssueId.value = updated.id
  }
  loadIssues()
}

function handleToggleTableExpand(issueId: string) {
  expandedTableId.value = expandedTableId.value === issueId ? '' : issueId
}

function selectIssueInView(issueId: string) {
  selectedIssueId.value = issueId
  if (viewMode.value === 'table') {
    expandedTableId.value = issueId
  }
}

function resetFilters() {
  statusTab.value = 'ALL'
  selectedCategory.value = ''
  selectedEntrance.value = ''
  includeOld.value = false
  personalScope.value = 'ALL'
  urgentOnly.value = false
  searchQuery.value = ''
}

function clearReportQueryParam() {
  if (route.query?.report) {
    const nextQuery = { ...route.query }
    delete nextQuery.report
    router.replace({ query: nextQuery }).catch(() => {})
  }
}

watch([statusTab, selectedCategory, selectedEntrance, includeOld], () => {
  loadIssues()
})

watch(
  () => session.actingUserId,
  () => {
    followingId.value = ''
    followError.value = ''
    if (!isBoardOrChairman.value && includeOld.value) {
      includeOld.value = false
    }
    fetchFormMetadata()
    loadIssues()
  },
)

onMounted(() => {
  if (route.query?.report === '1') {
    openCreateModal()
    clearReportQueryParam()
  }
  fetchFormMetadata()
  loadIssues()
})

watch(
  () => route.query?.report,
  (val) => {
    if (val === '1') {
      openCreateModal()
      clearReportQueryParam()
    }
  },
)

onBeforeUnmount(() => {
  isUnmounted = true
  if (issuesAbortController) {
    try {
      issuesAbortController.abort()
    } catch {
      /* ignore */
    }
    issuesAbortController = null
  }
  if (metaAbortController) {
    try {
      metaAbortController.abort()
    } catch {
      /* ignore */
    }
    metaAbortController = null
  }
})
</script>

<template>
  <ForbiddenView v-if="isForbidden" />

  <div v-else class="w-full max-w-[1280px] mx-auto px-3 sm:px-gutter py-space-lg space-y-5">
    <!-- Page Header + Top View-Mode Switcher -->
    <header
      class="flex flex-col gap-3 lg:flex-row lg:items-end lg:justify-between border-b border-outline-variant/45 pb-4"
    >
      <div>
        <h1 class="font-headline-xl text-2xl font-bold tracking-tight text-on-surface sm:text-3xl">
          {{ session.t('issues.title') }}
        </h1>
        <p class="mt-1 text-sm text-on-surface-variant">
          {{ session.t('issues.subtitle') }}
        </p>
      </div>

      <div class="flex flex-wrap items-center gap-2.5">
        <div
          data-testid="issues-view-mode-switcher"
          role="group"
          :aria-label="session.t('issues.viewModeLabel')"
          class="inline-flex items-center gap-1 p-1 rounded-[var(--radius-control)] bg-surface-container-low border border-outline-variant/50"
        >
          <button
            type="button"
            data-testid="issues-mode-split"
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
            <span>{{ session.t('issues.viewModeSplit') }}</span>
          </button>
          <button
            type="button"
            data-testid="issues-mode-table"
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
            <span>{{ session.t('issues.viewModeTable') }}</span>
          </button>
        </div>

        <button
          v-if="!loadError"
          type="button"
          data-testid="report-issue-button"
          class="inline-flex items-center gap-2 rounded-[var(--radius-control)] bg-primary px-4 py-2 text-sm font-semibold text-on-primary transition-colors hover:bg-primary-container cursor-pointer"
          @click="openCreateModal"
        >
          <span class="material-symbols-outlined text-[18px]">add_alert</span>
          <span>{{ session.t('issues.reportButton') }}</span>
        </button>
      </div>
    </header>

    <!-- Error state -->
    <ErrorCard
      v-if="loadError"
      :error="loadError"
      @retry="loadIssues"
    />

    <template v-else>
      <!-- Quick Follow Error Banner -->
      <div
        v-if="followError"
        role="alert"
        class="rounded-[var(--radius-card)] border border-error/30 bg-error-container px-4 py-2.5 text-xs font-semibold text-on-error-container flex items-center justify-between gap-2"
      >
        <span>{{ followError }}</span>
        <button type="button" class="underline cursor-pointer" @click="followError = ''">
          {{ session.t('common.dismiss') }}
        </button>
      </div>

      <!-- Filters bar -->
      <div
        class="rounded-[var(--radius-card)] border border-outline-variant/45 bg-surface-container-lowest p-4 shadow-card"
      >
        <div class="space-y-3">
          <div class="flex flex-wrap items-center justify-between gap-3 border-b border-outline-variant/35 pb-3">
            <div class="flex flex-wrap items-center gap-2">
              <div class="flex items-center gap-1 p-0.5 rounded-lg bg-surface-container border border-outline-variant/45" role="tablist">
                <button
                  v-for="tab in (['ALL', 'OPEN', 'ENDED'] as const)"
                  :key="tab"
                  type="button"
                  role="tab"
                  :data-testid="`issues-status-tab-${tab}`"
                  :aria-selected="statusTab === tab"
                  class="rounded-md px-3 py-1.5 text-xs font-semibold transition-colors cursor-pointer"
                  :class="
                    statusTab === tab
                      ? 'bg-surface-container-lowest text-primary shadow-xs'
                      : 'text-on-surface-variant hover:text-on-surface'
                  "
                  @click="statusTab = tab"
                >
                  {{ session.t(`issues.filters.statusTabs.${tab}`) }}
                </button>
              </div>

              <div class="flex flex-wrap items-center gap-1.5">
                <button
                  type="button"
                  data-testid="issues-scope-all"
                  class="rounded-lg px-2.5 py-1.5 text-xs font-semibold transition-colors cursor-pointer"
                  :class="
                    personalScope === 'ALL'
                      ? 'bg-secondary-container text-on-secondary-container'
                      : 'bg-surface-container-low text-on-surface-variant hover:bg-surface-container'
                  "
                  @click="personalScope = 'ALL'"
                >
                  {{ session.t('issues.filters.scopeAll') }}
                </button>
                <button
                  type="button"
                  data-testid="issues-scope-my-reported"
                  class="rounded-lg px-2.5 py-1.5 text-xs font-semibold transition-colors inline-flex items-center gap-1 cursor-pointer"
                  :class="
                    personalScope === 'MY_REPORTED'
                      ? 'bg-secondary-container text-on-secondary-container'
                      : 'bg-surface-container-low text-on-surface-variant hover:bg-surface-container'
                  "
                  @click="personalScope = 'MY_REPORTED'"
                >
                  <span>{{ session.t('issues.filters.scopeMyReported') }}</span>
                  <span
                    v-if="myReportedCount > 0"
                    class="px-1.5 py-0.5 rounded-full bg-surface-container-highest text-[10px] font-bold"
                  >
                    {{ myReportedCount }}
                  </span>
                </button>
                <button
                  type="button"
                  data-testid="issues-scope-tracked"
                  class="rounded-lg px-2.5 py-1.5 text-xs font-semibold transition-colors inline-flex items-center gap-1 cursor-pointer"
                  :class="
                    personalScope === 'TRACKED'
                      ? 'bg-secondary-container text-on-secondary-container'
                      : 'bg-surface-container-low text-on-surface-variant hover:bg-surface-container'
                  "
                  @click="personalScope = 'TRACKED'"
                >
                  <span>{{ session.t('issues.filters.scopeTracked') }}</span>
                  <span
                    v-if="myFollowedCount > 0"
                    class="px-1.5 py-0.5 rounded-full bg-surface-container-highest text-[10px] font-bold"
                  >
                    {{ myFollowedCount }}
                  </span>
                </button>
              </div>
            </div>

            <button
              type="button"
              data-testid="issues-urgent-filter-toggle"
              class="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold transition-colors cursor-pointer border"
              :class="
                urgentOnly
                  ? 'bg-error-container text-on-error-container border-error/35 shadow-xs'
                  : 'bg-surface-container-low text-on-surface-variant border-outline-variant/45 hover:bg-surface-container'
              "
              @click="urgentOnly = !urgentOnly"
            >
              <span class="material-symbols-outlined text-[15px] text-error">priority_high</span>
              <span>{{ session.t('issues.filters.urgentOnly') }}</span>
              <span
                v-if="urgentCount > 0"
                class="px-1.5 py-0.5 rounded-full bg-error/15 text-error text-[10px] font-bold"
              >
                {{ urgentCount }}
              </span>
            </button>
          </div>

          <div class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-2.5 items-center">
            <div class="relative">
              <span class="material-symbols-outlined text-[18px] text-on-surface-variant absolute left-3 top-1/2 -translate-y-1/2">
                search
              </span>
              <input
                v-model="searchQuery"
                data-testid="issues-search-input"
                type="search"
                :placeholder="session.t('issues.filters.searchPlaceholder')"
                class="w-full rounded-lg border border-outline-variant/50 bg-surface-container-low pl-9 pr-3 py-1.5 text-xs text-on-surface placeholder:text-on-surface-variant focus:outline-none focus:border-primary"
              />
            </div>

            <div>
              <label for="issues-filter-category" class="sr-only">
                {{ session.t('issues.filters.categoryLabel') }}
              </label>
              <select
                id="issues-filter-category"
                v-model="selectedCategory"
                data-testid="issues-filter-category"
                class="w-full rounded-lg border border-outline-variant/50 bg-surface-container-low px-3 py-1.5 text-xs font-medium text-on-surface"
              >
                <option value="">{{ session.t('issues.filters.allCategories') }}</option>
                <option v-for="cat in ISSUE_CATEGORIES" :key="cat" :value="cat">
                  {{ session.t(`issues.categories.${cat}`) }}
                </option>
              </select>
            </div>

            <div>
              <label for="issues-filter-entrance" class="sr-only">
                {{ session.t('issues.filters.locationLabel') }}
              </label>
              <select
                id="issues-filter-entrance"
                v-model="selectedEntrance"
                data-testid="issues-filter-entrance"
                class="w-full rounded-lg border border-outline-variant/50 bg-surface-container-low px-3 py-1.5 text-xs font-medium text-on-surface"
              >
                <option value="">{{ session.t('issues.filters.allLocations') }}</option>
                <option value="0">{{ session.t('issues.locationOutside') }}</option>
                <option v-for="ent in entrances" :key="ent" :value="String(ent)">
                  {{ session.t('issues.locationEntrance', { n: ent }) }}
                </option>
              </select>
            </div>

            <div class="flex items-center gap-1.5">
              <label for="issues-filter-status" class="sr-only">
                {{ session.t('issues.filters.statusLabel') }}
              </label>
              <select
                id="issues-filter-status"
                v-model="statusTab"
                data-testid="issues-filter-status"
                class="flex-1 rounded-lg border border-outline-variant/50 bg-surface-container-low px-3 py-1.5 text-xs font-medium text-on-surface"
              >
                <option value="ALL">{{ session.t('issues.filters.statusTabs.ALL') }}</option>
                <option value="OPEN">{{ session.t('issues.filters.statusTabs.OPEN') }}</option>
                <option value="ENDED">{{ session.t('issues.filters.statusTabs.ENDED') }}</option>
                <optgroup :label="session.t('issues.filters.specificStatusGroup')">
                  <option v-for="st in ALL_ISSUE_STATUSES" :key="st" :value="st">
                    {{ session.t(`issues.statuses.${st}`) }}
                  </option>
                </optgroup>
              </select>

              <button
                v-if="hasAnyActiveFilter"
                type="button"
                data-testid="issues-reset-secondary-filters-btn"
                class="px-2.5 py-1.5 rounded-lg bg-surface-container hover:bg-surface-container-high text-xs font-semibold text-on-surface-variant hover:text-on-surface transition-colors cursor-pointer shrink-0 inline-flex items-center gap-1"
                :title="session.t('issues.filters.clearFilters')"
                @click="resetFilters"
              >
                <span class="material-symbols-outlined text-[16px]">filter_alt_off</span>
                <span class="hidden xl:inline">{{ session.t('issues.filters.clearFilters') }}</span>
              </button>
            </div>
          </div>
        </div>

        <div
          v-if="isBoardOrChairman"
          class="mt-3 pt-3 border-t border-outline-variant/35 flex flex-wrap items-center justify-between gap-2"
        >
          <label
            for="issues-include-old-toggle"
            class="inline-flex items-center gap-2.5 text-xs font-semibold text-on-surface cursor-pointer select-none"
          >
            <input
              id="issues-include-old-toggle"
              v-model="includeOld"
              type="checkbox"
              data-testid="issues-include-old-toggle"
              class="h-4 w-4 rounded border-outline-variant text-primary focus:ring-primary cursor-pointer"
            />
            <span>{{ session.t('issues.filters.includeOld') }}</span>
          </label>
          <span class="text-xs text-on-surface-variant">
            {{ session.t('issues.filters.includeOldHint') }}
          </span>
        </div>
      </div>

      <!-- Loading state -->
      <div
        v-if="isLoading"
        class="rounded-[var(--radius-card)] border border-outline-variant/45 bg-surface-container-lowest p-8 text-center text-sm text-on-surface-variant"
      >
        {{ session.t('common.loading') }}
      </div>

      <!-- Empty state (both server-empty and zero-result client filters!) -->
      <div
        v-else-if="filteredIssues.length === 0"
        data-testid="issues-empty-state"
        class="rounded-[var(--radius-card)] border border-dashed border-outline-variant/60 bg-surface-container-lowest p-10 text-center"
      >
        <span class="material-symbols-outlined text-3xl text-on-surface-variant/60">
          check_circle
        </span>
        <h2 class="mt-2 text-base font-semibold text-on-surface">
          {{ hasAnyActiveFilter ? session.t('issues.emptyTitle') : session.t('issues.emptyAllTitle') }}
        </h2>
        <p class="mt-1 text-sm text-on-surface-variant">
          {{ hasAnyActiveFilter ? session.t('issues.emptyBody') : session.t('issues.emptyAllBody') }}
        </p>
        <div class="mt-4 flex flex-wrap items-center justify-center gap-3">
          <button
            v-if="hasAnyActiveFilter"
            type="button"
            data-testid="issues-reset-filters-btn"
            class="rounded-[var(--radius-control)] border border-outline-variant/60 bg-surface-container-low px-3.5 py-2 text-xs font-semibold text-on-surface hover:bg-surface-container cursor-pointer"
            @click="resetFilters"
          >
            {{ session.t('issues.filters.clearFilters') }}
          </button>
          <button
            type="button"
            class="rounded-[var(--radius-control)] bg-primary px-3.5 py-2 text-xs font-semibold text-on-primary hover:bg-primary-container cursor-pointer"
            @click="openCreateModal"
          >
            {{ session.t('issues.reportButton') }}
          </button>
        </div>
      </div>

      <!-- MODE 1: MASTER–DETAIL SPLIT WORKBENCH -->
      <div
        v-else-if="viewMode === 'split'"
        class="grid grid-cols-1 lg:grid-cols-12 gap-space-lg items-start"
      >
        <!-- Left Sticky Queue (4 cols) -->
        <aside class="lg:col-span-4 space-y-4 lg:sticky lg:top-20 lg:max-h-[calc(100vh-6rem)] lg:overflow-y-auto pr-0.5">
          <!-- Open Issues Group -->
          <section v-if="openIssuesList.length > 0" class="space-y-2">
            <h2 class="text-[11px] font-bold uppercase tracking-wider text-on-surface-variant px-1">
              {{ session.t('issues.sections.openIssues', { count: openIssuesList.length }) }}
            </h2>

            <div class="space-y-2">
              <div
                v-for="issue in openIssuesList"
                :key="issue.id"
                :data-testid="`issue-card-${issue.id}`"
                class="rounded-[var(--radius-card)] border p-3.5 transition-colors"
                :class="
                  selectedIssueId === issue.id
                    ? 'bg-primary-fixed/40 border-primary/50 shadow-card'
                    : 'bg-surface-container-lowest border-outline-variant/45 hover:border-primary/40'
                "
              >
                <div class="flex items-start justify-between gap-2">
                  <div class="flex items-center gap-2 min-w-0">
                    <div class="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-secondary-container/60 text-on-secondary-container">
                      <span class="material-symbols-outlined text-[17px]">
                        {{ getCategoryIcon(issue.category) }}
                      </span>
                    </div>
                    <div class="flex flex-wrap items-center gap-1.5 min-w-0">
                      <span
                        class="inline-flex items-center rounded border px-1.5 py-0.5 text-[11px] font-semibold"
                        :class="statusBadgeClass(issue.status)"
                      >
                        {{ session.t(`issues.statuses.${issue.status}`) }}
                      </span>
                      <span
                        v-if="issue.urgent"
                        data-testid="issue-urgent-badge"
                        class="inline-flex items-center gap-0.5 rounded bg-error-container px-1.5 py-0.5 text-[10px] font-bold text-on-error-container"
                      >
                        {{ session.t('issues.urgentBadge') }}
                      </span>
                    </div>
                  </div>

                  <button
                    type="button"
                    data-testid="issues-split-row"
                    class="text-[11px] font-semibold text-primary hover:underline cursor-pointer shrink-0"
                    @click="selectedIssueId = issue.id"
                  >
                    {{ session.t('issues.tableExpand') }}
                  </button>
                </div>

                <div class="mt-2">
                  <button
                    type="button"
                    class="text-left text-sm font-semibold text-on-surface hover:text-primary line-clamp-2 cursor-pointer w-full"
                    @click="selectedIssueId = issue.id"
                  >
                    {{ issue.title }}
                  </button>
                  <p class="mt-1 text-[11px] text-on-surface-variant truncate">
                    {{ session.t(`issues.categories.${issue.category}`) }} · {{ formatLocation(issue) }}
                  </p>
                </div>

                <div class="mt-2.5 pt-2 border-t border-outline-variant/30 flex items-center justify-between gap-2 text-[11px]">
                  <div class="flex items-center gap-2 text-on-surface-variant">
                    <span>{{ formatDate(issue.created_at) }}</span>
                    <span
                      v-if="issue.photos && issue.photos.length > 0"
                      :data-testid="`issue-photos-badge-${issue.id}`"
                      class="inline-flex items-center gap-0.5 font-semibold"
                    >
                      <span class="material-symbols-outlined text-[14px]">photo_camera</span>
                      {{ issue.photos.length }}
                    </span>
                    <span class="inline-flex items-center gap-0.5 font-semibold text-on-surface">
                      <span class="material-symbols-outlined text-[14px]">group</span>
                      {{ issue.followers }}
                    </span>
                  </div>

                  <button
                    v-if="issue.can_follow"
                    type="button"
                    :data-testid="`issue-follow-btn-${issue.id}`"
                    :disabled="followingId === issue.id"
                    class="inline-flex items-center gap-1 rounded-md border border-outline-variant/60 bg-surface-container-low px-2 py-1 text-[11px] font-semibold text-on-surface hover:bg-surface-container cursor-pointer disabled:opacity-60"
                    @click="handleQuickFollow(issue, $event)"
                  >
                    <span>{{ session.t('issues.followShort') }}</span>
                  </button>
                  <span
                    v-else-if="issue.i_follow"
                    class="inline-flex items-center gap-1 rounded bg-primary-fixed px-2 py-0.5 text-[11px] font-semibold text-on-primary-fixed"
                  >
                    {{ session.t('issues.youFollowBadge') }}
                  </span>
                </div>
              </div>
            </div>
          </section>

          <!-- Ended Issues Group -->
          <section v-if="endedIssuesList.length > 0" class="space-y-2">
            <h2 class="text-[11px] font-bold uppercase tracking-wider text-on-surface-variant px-1">
              {{
                isBoardOrChairman && includeOld
                  ? session.t('issues.sections.endedIssuesAll', { count: endedIssuesList.length })
                  : session.t('issues.sections.endedIssues', { count: endedIssuesList.length })
              }}
            </h2>

            <div class="space-y-2">
              <div
                v-for="issue in endedIssuesList"
                :key="issue.id"
                :data-testid="`issue-card-${issue.id}`"
                class="rounded-[var(--radius-card)] border p-3.5 opacity-90 transition-colors"
                :class="
                  selectedIssueId === issue.id
                    ? 'bg-primary-fixed/35 border-primary/50 opacity-100'
                    : 'bg-surface-container-lowest border-outline-variant/45 hover:opacity-100'
                "
              >
                <div class="flex items-center justify-between gap-2">
                  <span
                    class="inline-flex items-center rounded border px-1.5 py-0.5 text-[11px] font-semibold"
                    :class="statusBadgeClass(issue.status)"
                  >
                    {{ session.t(`issues.statuses.${issue.status}`) }}
                  </span>
                  <button
                    type="button"
                    data-testid="issues-split-row"
                    class="text-[11px] font-semibold text-primary hover:underline cursor-pointer"
                    @click="selectedIssueId = issue.id"
                  >
                    {{ session.t('issues.tableExpand') }}
                  </button>
                </div>
                <button
                  type="button"
                  class="mt-1.5 text-left text-sm font-semibold text-on-surface hover:text-primary line-clamp-2 cursor-pointer w-full"
                  @click="selectedIssueId = issue.id"
                >
                  {{ issue.title }}
                </button>
                <div class="mt-1.5 flex items-center justify-between text-[11px] text-on-surface-variant">
                  <span>{{ session.t('issues.endedOn', { date: formatDate(issue.ended_at || issue.updated_at) }) }}</span>
                  <span class="font-mono font-semibold">{{ issue.followers }}</span>
                </div>
              </div>
            </div>
          </section>
        </aside>

        <!-- Right Live Inspector (8 cols) -->
        <div class="lg:col-span-8 min-w-0">
          <IssueInlineInspector
            ref="inspectorRef"
            :issue-id="selectedIssueId"
            @updated="handleInspectorUpdated"
            @edit="openEditModal"
            @select-issue="selectIssueInView"
          />
        </div>
      </div>

      <!-- MODE 2: COMPACT OVERVIEW TABLE -->
      <IssuesCompactTable
        v-else
        :issues="filteredIssues"
        :following-id="followingId"
        :expanded-id="expandedTableId"
        @follow="handleQuickFollow"
        @toggle-expand="handleToggleTableExpand"
        @edit="openEditModal"
        @updated="handleInspectorUpdated"
        @select-issue="selectIssueInView"
      />
    </template>

    <!-- Create / Edit Issue Modal -->
    <IssueFormModal
      :open="showReportModal"
      :mode="editingIssue ? 'edit' : 'create'"
      :issue="editingIssue"
      @close="showReportModal = false; editingIssue = null"
      @saved="handleModalSaved"
      @followed="handleSuggestionFollowed"
    />
  </div>
</template>
