<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useSessionStore } from '@/stores/session.js'
import { asApiErrorLike } from '@/api/client.js'
import type {
  DocumentAudience,
  DocumentCategory,
  DocumentUploadOptions,
  DocumentView,
} from '@/api/schema.js'
import { deleteDocument, downloadDocumentFile } from '@/api/endpoints/documents.js'
import {
  DOCUMENT_CATEGORIES,
  MAX_DOCUMENT_BYTES,
  formatDocumentErrorMessage,
  formatDocumentSize,
  isStaffRole,
  parseContentDispositionFilename,
  resolveDocumentCategoryKey,
} from '@/utils/documents.js'
import { formatDate } from '@/utils/dates.js'
import BaseChip from '@/components/base/BaseChip.vue'
import BaseButton from '@/components/base/BaseButton.vue'
import BaseEmptyState from '@/components/base/BaseEmptyState.vue'
import BaseSkeleton from '@/components/base/BaseSkeleton.vue'
import ErrorCard from '@/components/domain/ErrorCard.vue'
import DocumentInlineInspector from './DocumentInlineInspector.vue'
import DocumentsCompactTable from './DocumentsCompactTable.vue'

const CATEGORY_ICONS: Record<DocumentCategory, string> = {
  ARTICLES: 'gavel',
  GENERAL_MEETING_MINUTES: 'assignment',
  BOARD_MINUTES: 'groups',
  CONTRACT: 'handshake',
  INVOICE: 'receipt_long',
  FINANCIAL_REPORT: 'account_balance',
  INSURANCE: 'verified_user',
  HOUSE_RULES: 'menu_book',
  OTHER: 'description',
}

const props = withDefaults(
  defineProps<{
    documents?: DocumentView[]
    uploadOptions?: DocumentUploadOptions
    selectedCategory?: string
    viewMode?: 'split' | 'table'
    loading?: boolean
    error?: unknown
    page?: number
    canLoadPrev?: boolean
    hasMore?: boolean
    feedbackMessage?: string
  }>(),
  {
    documents: () => [],
    uploadOptions: () => ({
      can_upload: false,
      audiences: [],
      categories: DOCUMENT_CATEGORIES,
      max_bytes: MAX_DOCUMENT_BYTES,
    }),
    selectedCategory: '',
    viewMode: 'split',
    loading: false,
    page: 1,
    canLoadPrev: false,
    hasMore: false,
    feedbackMessage: '',
  },
)

const emit = defineEmits<{
  (e: 'update:selectedCategory', value: string): void
  (e: 'prev-page'): void
  (e: 'next-page'): void
  (e: 'retry'): void
  (e: 'open-upload'): void
  (e: 'open-edit', doc: DocumentView): void
  (e: 'deleted', doc: DocumentView): void
}>()

const session = useSessionStore()

const searchQuery = ref('')
const selectedDocId = ref('')
const expandedTableId = ref('')
const downloadingId = ref('')
const confirmingDeleteId = ref('')
const deletingId = ref('')
const actionErrors = ref<Record<string, string>>({})

let isUnmounted = false
let roleEpoch = 0
const activeControllers = new Map<string, AbortController>()
interface PendingRevokeEntry {
  timerId: ReturnType<typeof setTimeout> | null
  url: string
}
const pendingRevokes = new Set<PendingRevokeEntry>()

const isStaff = computed(() => isStaffRole(session.buildingRole))
const canUpload = computed(() => Boolean(props.uploadOptions?.can_upload))
const categoryFilterOptions = computed<string[]>(() => {
  const fromServer = Array.isArray(props.uploadOptions?.categories)
    ? props.uploadOptions.categories
    : []
  const merged: string[] = [...DOCUMENT_CATEGORIES]
  for (const c of fromServer) {
    if (c && !merged.includes(c)) merged.push(c)
  }
  return merged
})

const filteredDocuments = computed(() => {
  const q = searchQuery.value.trim().toLowerCase()
  if (!q) return props.documents
  return props.documents.filter((doc) => {
    const titleMatch = (doc.title || '').toLowerCase().includes(q)
    const catMatch = localizedCategory(doc.category).toLowerCase().includes(q)
    return titleMatch || catMatch
  })
})

const selectedDocument = computed<DocumentView | null>(() => {
  if (!filteredDocuments.value.length) return null
  return (
    filteredDocuments.value.find((doc) => doc.id === selectedDocId.value) ||
    filteredDocuments.value[0] ||
    null
  )
})

const hasActiveFilter = computed(
  () => Boolean(props.selectedCategory) || searchQuery.value.trim().length > 0,
)

const isForbiddenError = computed(() => {
  const err = props.error
  if (!err) return false
  const apiErr = asApiErrorLike(err)
  return (
    apiErr.status === 403 ||
    apiErr.errorCode === 'FORBIDDEN' ||
    apiErr.payload?.error_code === 'FORBIDDEN'
  )
})

watch(
  filteredDocuments,
  (list) => {
    if (!list.length) {
      selectedDocId.value = ''
      expandedTableId.value = ''
      return
    }
    if (!list.some((doc) => doc.id === selectedDocId.value)) {
      selectedDocId.value = list[0].id
    }
    if (expandedTableId.value && !list.some((doc) => doc.id === expandedTableId.value)) {
      expandedTableId.value = ''
    }
  },
  { immediate: true },
)

function isAbortErr(err: unknown) {
  const apiErr = asApiErrorLike(err)
  return (
    apiErr.name === 'AbortError' ||
    apiErr.errorCode === 'REQUEST_ABORTED' ||
    apiErr.errorCode === 'UPLOAD_ABORTED'
  )
}

function scheduleObjectUrlRevoke(url: string) {
  const entry: PendingRevokeEntry = { timerId: null, url }
  entry.timerId = setTimeout(() => {
    pendingRevokes.delete(entry)
    try {
      URL.revokeObjectURL(entry.url)
    } catch {
      /* ignore */
    }
  }, 1000)
  pendingRevokes.add(entry)
}

function clearPendingRevokes() {
  for (const entry of pendingRevokes) {
    if (entry.timerId) clearTimeout(entry.timerId)
    try {
      URL.revokeObjectURL(entry.url)
    } catch {
      /* ignore */
    }
  }
  pendingRevokes.clear()
}

function abortController(key: string) {
  const ctrl = activeControllers.get(key)
  if (ctrl) {
    try {
      ctrl.abort()
    } catch {
      /* ignore */
    }
    activeControllers.delete(key)
  }
}

function abortAllControllers() {
  for (const key of Array.from(activeControllers.keys())) {
    abortController(key)
  }
}

watch(
  () => [session.actingUserId, session.sessionRevision],
  () => {
    roleEpoch += 1
    abortAllControllers()
    searchQuery.value = ''
    selectedDocId.value = ''
    expandedTableId.value = ''
    downloadingId.value = ''
    confirmingDeleteId.value = ''
    deletingId.value = ''
    actionErrors.value = {}
  },
)

onBeforeUnmount(() => {
  isUnmounted = true
  roleEpoch += 1
  abortAllControllers()
  clearPendingRevokes()
})

function categoryIcon(category: string | undefined) {
  return CATEGORY_ICONS[resolveDocumentCategoryKey(category)] || 'description'
}

function localizedCategory(category: string | undefined) {
  const key = resolveDocumentCategoryKey(category)
  return session.t(`documents.categories.${key}`)
}

function audienceTone(audience: DocumentAudience | string | undefined): 'warning' | 'dark' | 'neutral' {
  if (audience === 'BOARD') return 'warning'
  if (audience === 'BOARD_AND_ACCOUNTANT') return 'dark'
  return 'neutral'
}

function documentDateDisplay(doc: DocumentView) {
  return formatDate(doc.document_date || doc.created_at, session.lang)
}

function setDocActionError(docId: string, message: string) {
  actionErrors.value = { ...actionErrors.value, [docId]: message }
}

function clearDocActionError(docId: string) {
  if (!actionErrors.value[docId]) return
  const next = { ...actionErrors.value }
  delete next[docId]
  actionErrors.value = next
}

function handleCategorySelect(event: Event) {
  const target = event.target as HTMLSelectElement | null
  emit('update:selectedCategory', target?.value ?? '')
}

function handleResetFilters() {
  searchQuery.value = ''
  if (props.selectedCategory) {
    emit('update:selectedCategory', '')
  }
}

function handleToggleTableExpand(docId: string) {
  expandedTableId.value = expandedTableId.value === docId ? '' : docId
}

async function handleDownload(doc: DocumentView) {
  if (!doc || downloadingId.value) return
  clearDocActionError(doc.id)
  downloadingId.value = doc.id

  const myEpoch = roleEpoch
  const ctrlKey = `dl:${doc.id}`
  abortController(ctrlKey)
  const ctrl = new AbortController()
  activeControllers.set(ctrlKey, ctrl)

  try {
    const response = await downloadDocumentFile(doc.id, { signal: ctrl.signal })
    if (isUnmounted || myEpoch !== roleEpoch) return
    const blob = await response.blob()
    if (isUnmounted || myEpoch !== roleEpoch) return

    const disposition =
      response?.headers && typeof response.headers.get === 'function'
        ? response.headers.get('content-disposition')
        : ''
    const fileName = parseContentDispositionFilename(disposition, doc.title)
    const objectUrl = URL.createObjectURL(blob)
    const link = document.createElement('a')
    try {
      link.href = objectUrl
      link.download = fileName
      link.rel = 'noopener'
      link.style.display = 'none'
      document.body.appendChild(link)
      link.click()
    } finally {
      if (link.parentNode) {
        link.parentNode.removeChild(link)
      }
      scheduleObjectUrlRevoke(objectUrl)
    }
  } catch (err) {
    if (isUnmounted || myEpoch !== roleEpoch) return
    if (isAbortErr(err)) return
    setDocActionError(doc.id, formatDocumentErrorMessage(err, session.t, session.lang))
  } finally {
    if (activeControllers.get(ctrlKey) === ctrl) {
      activeControllers.delete(ctrlKey)
    }
    if (myEpoch === roleEpoch && downloadingId.value === doc.id) {
      downloadingId.value = ''
    }
  }
}

async function confirmDelete(doc: DocumentView) {
  if (!doc || !doc.can_delete || deletingId.value) return
  clearDocActionError(doc.id)
  deletingId.value = doc.id

  const myEpoch = roleEpoch
  const ctrlKey = `del:${doc.id}`
  abortController(ctrlKey)
  const ctrl = new AbortController()
  activeControllers.set(ctrlKey, ctrl)

  try {
    await deleteDocument(doc.id, { signal: ctrl.signal })
    if (isUnmounted || myEpoch !== roleEpoch) return
    confirmingDeleteId.value = ''
    emit('deleted', doc)
  } catch (err) {
    if (isUnmounted || myEpoch !== roleEpoch) return
    if (isAbortErr(err)) return
    confirmingDeleteId.value = ''
    setDocActionError(doc.id, formatDocumentErrorMessage(err, session.t, session.lang))
  } finally {
    if (activeControllers.get(ctrlKey) === ctrl) {
      activeControllers.delete(ctrlKey)
    }
    if (myEpoch === roleEpoch && deletingId.value === doc.id) {
      deletingId.value = ''
    }
  }
}
</script>

<template>
  <section class="space-y-4">
    <!-- Section Header + Search & Category Filter Toolbar -->
    <div class="rounded-[var(--radius-card)] border border-outline-variant/45 bg-surface-container-lowest p-4 shadow-card space-y-3.5">
      <div class="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
        <div class="flex items-center gap-2.5 min-w-0">
          <span class="w-9 h-9 rounded-[var(--radius-control)] bg-primary-fixed/50 text-primary inline-flex items-center justify-center shrink-0">
            <span class="material-symbols-outlined text-[19px]">folder_open</span>
          </span>
          <div class="min-w-0">
            <h2 class="font-headline-md text-headline-md font-bold text-on-surface">
              {{ session.t('documents.filesTitle') }}
            </h2>
            <p class="text-xs text-on-surface-variant">
              {{ session.t('documents.filesSub') }}
            </p>
          </div>
        </div>

        <BaseButton
          v-if="canUpload && !error"
          variant="primary"
          size="sm"
          class="min-h-[40px] shrink-0"
          @click="$emit('open-upload')"
        >
          <span class="material-symbols-outlined text-[16px]">upload_file</span>
          <span>{{ session.t('documents.uploadButton') }}</span>
        </BaseButton>
      </div>

      <div
        v-if="!isForbiddenError"
        class="grid grid-cols-1 sm:grid-cols-12 gap-2.5 items-center"
      >
        <div class="sm:col-span-7 relative">
          <span class="material-symbols-outlined text-[18px] text-on-surface-variant absolute left-3 top-1/2 -translate-y-1/2">
            search
          </span>
          <input
            v-model="searchQuery"
            data-testid="documents-search-input"
            type="search"
            :placeholder="session.t('documents.searchPlaceholder')"
            class="w-full min-h-[40px] rounded-[var(--radius-control)] border border-outline-variant/50 bg-surface-container-low pl-9 pr-3 py-1.5 text-xs text-on-surface placeholder:text-on-surface-variant focus:outline-none focus:border-primary"
          />
        </div>

        <div class="sm:col-span-5">
          <select
            :value="selectedCategory"
            data-testid="documents-category-select"
            :aria-label="session.t('documents.categoryLabel')"
            class="w-full min-h-[40px] rounded-[var(--radius-control)] border border-outline-variant/50 bg-surface-container-low px-3 py-1.5 text-xs font-medium text-on-surface focus:outline-none focus:border-primary"
            @change="handleCategorySelect"
          >
            <option value="">{{ session.t('documents.allCategories') }}</option>
            <option
              v-for="cat in categoryFilterOptions"
              :key="cat"
              :value="cat"
            >
              {{ session.t(`documents.categories.${resolveDocumentCategoryKey(cat)}`) }}
            </option>
          </select>
        </div>
      </div>

      <!-- Brief feedback toast/banner -->
      <div
        v-if="feedbackMessage"
        role="status"
        class="px-3.5 py-2.5 rounded-[var(--radius-control)] bg-primary-fixed/40 border border-primary/25 text-xs font-semibold text-primary flex items-center gap-2"
      >
        <span class="material-symbols-outlined text-[16px]">check_circle</span>
        <span>{{ feedbackMessage }}</span>
      </div>
    </div>

    <!-- Loading -->
    <div
      v-if="loading"
      class="rounded-[var(--radius-card)] border border-outline-variant/45 bg-surface-container-lowest p-5 shadow-card"
    >
      <BaseSkeleton :lines="3" />
    </div>

    <!-- 403 Forbidden -->
    <BaseEmptyState
      v-else-if="isForbiddenError"
      icon="lock"
      :title="session.t('documents.forbiddenTitle')"
      :description="session.t('documents.forbiddenSub')"
    />

    <!-- Other API Error -->
    <ErrorCard
      v-else-if="error"
      :error="error"
      @retry="$emit('retry')"
    />

    <!-- Empty State (Server-empty, Category-empty, or Zero-result Search) -->
    <div v-else-if="!filteredDocuments.length" data-testid="documents-empty-state">
      <BaseEmptyState
        :icon="hasActiveFilter ? 'search_off' : 'inbox'"
        :title="
          searchQuery.trim()
            ? session.t('documents.emptySearchTitle')
            : selectedCategory
              ? session.t('documents.emptyFilteredTitle')
              : session.t('documents.emptyTitle')
        "
        :description="
          searchQuery.trim()
            ? session.t('documents.emptySearchSub')
            : selectedCategory
              ? session.t('documents.emptyFilteredSub')
              : session.t('documents.emptySub')
        "
      >
        <BaseButton
          v-if="hasActiveFilter"
          data-testid="documents-reset-filters-btn"
          variant="secondary"
          size="sm"
          @click="handleResetFilters"
        >
          {{ session.t('documents.resetFiltersBtn') }}
        </BaseButton>
      </BaseEmptyState>
    </div>

    <!-- MODE 1: MASTER–DETAIL SPLIT -->
    <div
      v-else-if="viewMode === 'split'"
      class="grid grid-cols-1 lg:grid-cols-12 gap-space-lg items-start"
    >
      <!-- Left Sticky Document Queue (5 cols) -->
      <aside class="lg:col-span-5 space-y-2 lg:sticky lg:top-20 lg:max-h-[calc(100vh-6rem)] lg:overflow-y-auto pr-0.5">
        <button
          v-for="doc in filteredDocuments"
          :key="doc.id"
          type="button"
          data-testid="documents-split-row"
          class="w-full text-left rounded-[var(--radius-card)] border p-3.5 transition-colors cursor-pointer space-y-2"
          :class="
            selectedDocument?.id === doc.id
              ? 'bg-primary-fixed/40 border-primary/50 shadow-card'
              : 'bg-surface-container-lowest border-outline-variant/45 hover:border-primary/40'
          "
          @click="selectedDocId = doc.id"
        >
          <div class="flex items-start gap-3">
            <div class="w-9 h-9 rounded-[var(--radius-control)] bg-surface-container-low border border-outline-variant/40 flex items-center justify-center text-primary shrink-0">
              <span class="material-symbols-outlined text-[18px]">
                {{ categoryIcon(doc.category) }}
              </span>
            </div>

            <div class="min-w-0 flex-1 space-y-1">
              <p class="text-sm font-semibold text-on-surface leading-snug line-clamp-2 break-words">
                {{ doc.title }}
              </p>

              <div class="flex flex-wrap items-center gap-1.5 text-[11px] text-on-surface-variant">
                <BaseChip tone="neutral">
                  {{ localizedCategory(doc.category) }}
                </BaseChip>
                <BaseChip
                  v-if="isStaff && doc.audience"
                  :tone="audienceTone(doc.audience)"
                >
                  {{ session.t(`documents.audiences.${doc.audience}`) }}
                </BaseChip>
              </div>
            </div>
          </div>

          <div class="flex items-center justify-between gap-2 pt-1.5 border-t border-outline-variant/30 text-[11px] font-mono text-on-surface-variant">
            <span>{{ documentDateDisplay(doc) }}</span>
            <span>PDF · {{ formatDocumentSize(doc.size_bytes, session.lang) }}</span>
          </div>
        </button>
      </aside>

      <!-- Right Live Document Inspector (7 cols) -->
      <div class="lg:col-span-7 min-w-0">
        <DocumentInlineInspector
          :document="selectedDocument"
          :is-staff="isStaff"
          :downloading-id="downloadingId"
          :confirming-delete-id="confirmingDeleteId"
          :deleting-id="deletingId"
          :action-error="selectedDocument ? actionErrors[selectedDocument.id] || '' : ''"
          @download="handleDownload"
          @edit="emit('open-edit', $event)"
          @request-delete="confirmingDeleteId = $event"
          @cancel-delete="confirmingDeleteId = ''"
          @confirm-delete="confirmDelete"
        />
      </div>
    </div>

    <!-- MODE 2: COMPACT OVERVIEW TABLE -->
    <DocumentsCompactTable
      v-else
      :documents="filteredDocuments"
      :is-staff="isStaff"
      :downloading-id="downloadingId"
      :confirming-delete-id="confirmingDeleteId"
      :deleting-id="deletingId"
      :expanded-id="expandedTableId"
      :action-errors="actionErrors"
      @download="handleDownload"
      @edit="emit('open-edit', $event)"
      @request-delete="confirmingDeleteId = $event"
      @cancel-delete="confirmingDeleteId = ''"
      @confirm-delete="confirmDelete"
      @toggle-expand="handleToggleTableExpand"
    />

    <!-- Pagination (rendered outside list/empty states so Previous remains reachable on empty page >= 2) -->
    <div
      v-if="!loading && !error && (canLoadPrev || hasMore)"
      class="rounded-[var(--radius-card)] border border-outline-variant/45 bg-surface-container-lowest px-4 py-3 flex items-center justify-between shadow-card"
    >
      <BaseButton
        variant="secondary"
        size="sm"
        :disabled="!canLoadPrev || loading"
        @click="$emit('prev-page')"
      >
        <span class="material-symbols-outlined text-[16px]">chevron_left</span>
        <span>{{ session.t('documents.prevPageBtn') }}</span>
      </BaseButton>

      <span class="text-xs font-mono text-on-surface-variant">
        {{ session.t('documents.pageIndicator', { page }) }}
      </span>

      <BaseButton
        variant="secondary"
        size="sm"
        :disabled="!hasMore || loading"
        @click="$emit('next-page')"
      >
        <span>{{ session.t('documents.nextPageBtn') }}</span>
        <span class="material-symbols-outlined text-[16px]">chevron_right</span>
      </BaseButton>
    </div>
  </section>
</template>
