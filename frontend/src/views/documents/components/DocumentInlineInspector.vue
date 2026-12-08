<script setup lang="ts">
import { useSessionStore } from '@/stores/session.js'
import type { DocumentAudience, DocumentCategory, DocumentView } from '@/api/schema.js'
import { formatDocumentSize, resolveDocumentCategoryKey } from '@/utils/documents.js'
import { formatDate, formatDateTime } from '@/utils/dates.js'
import BaseButton from '@/components/base/BaseButton.vue'
import BaseChip from '@/components/base/BaseChip.vue'
import AuthorBadge from '@/components/domain/AuthorBadge.vue'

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

withDefaults(
  defineProps<{
    document: DocumentView | null
    isStaff?: boolean
    downloadingId?: string
    confirmingDeleteId?: string
    deletingId?: string
    actionError?: string
  }>(),
  {
    isStaff: false,
    downloadingId: '',
    confirmingDeleteId: '',
    deletingId: '',
    actionError: '',
  },
)

const emit = defineEmits<{
  (e: 'download', doc: DocumentView): void
  (e: 'edit', doc: DocumentView): void
  (e: 'request-delete', docId: string): void
  (e: 'cancel-delete'): void
  (e: 'confirm-delete', doc: DocumentView): void
}>()

const session = useSessionStore()

function categoryIcon(category: string | undefined) {
  return CATEGORY_ICONS[resolveDocumentCategoryKey(category)] || 'description'
}

function localizedCategory(category: string | undefined) {
  return session.t(`documents.categories.${resolveDocumentCategoryKey(category)}`)
}

function audienceTone(audience: DocumentAudience | string | undefined): 'warning' | 'dark' | 'neutral' {
  if (audience === 'BOARD') return 'warning'
  if (audience === 'BOARD_AND_ACCOUNTANT') return 'dark'
  return 'neutral'
}
</script>

<template>
  <div
    data-testid="document-inline-inspector"
    class="rounded-[var(--radius-card)] border border-outline-variant/45 bg-surface-container-lowest p-5 shadow-card"
  >
    <div
      v-if="!document"
      class="py-10 text-center text-sm text-on-surface-variant"
    >
      {{ session.t('documents.inspectorSelectPrompt') }}
    </div>

    <div v-else class="space-y-4">
      <!-- Header -->
      <div class="flex items-start gap-3.5">
        <div
          class="w-11 h-11 rounded-[var(--radius-control)] bg-primary-fixed/50 border border-outline-variant/45 flex items-center justify-center text-primary shrink-0"
        >
          <span class="material-symbols-outlined text-[22px]">
            {{ categoryIcon(document.category) }}
          </span>
        </div>

        <div class="min-w-0 flex-1 space-y-1.5">
          <div class="flex flex-wrap items-center gap-1.5">
            <BaseChip tone="neutral">
              {{ localizedCategory(document.category) }}
            </BaseChip>
            <BaseChip
              v-if="isStaff && document.audience"
              :tone="audienceTone(document.audience)"
            >
              {{ session.t(`documents.audiences.${document.audience}`) }}
            </BaseChip>
          </div>

          <h3 class="font-headline-md text-headline-md font-bold text-on-surface break-words">
            {{ document.title }}
          </h3>
        </div>
      </div>

      <!-- Metadata Grid -->
      <dl class="grid grid-cols-1 sm:grid-cols-3 gap-3 rounded-[var(--radius-control)] bg-surface-container-low/70 border border-outline-variant/35 p-3.5 text-xs">
        <div>
          <dt class="font-semibold uppercase tracking-wider text-[10px] text-on-surface-variant">
            {{ session.t('documents.inspectorDocumentDate') }}
          </dt>
          <dd class="mt-1 font-mono font-semibold text-on-surface">
            {{ formatDate(document.document_date || document.created_at, session.lang) }}
          </dd>
        </div>

        <div>
          <dt class="font-semibold uppercase tracking-wider text-[10px] text-on-surface-variant">
            {{ session.t('documents.inspectorFileFormat') }}
          </dt>
          <dd class="mt-1 font-mono font-semibold text-on-surface">
            PDF · {{ formatDocumentSize(document.size_bytes, session.lang) }}
          </dd>
        </div>

        <div>
          <dt class="font-semibold uppercase tracking-wider text-[10px] text-on-surface-variant">
            {{ session.t('documents.inspectorUploadedAt') }}
          </dt>
          <dd class="mt-1 font-mono text-on-surface-variant">
            {{ formatDateTime(document.created_at, session.lang) }}
          </dd>
        </div>
      </dl>

      <!-- Staff-only Uploader Badge -->
      <div
        v-if="isStaff && document.uploaded_by"
        class="flex flex-wrap items-center gap-2 text-xs text-on-surface-variant"
      >
        <span>{{ session.t('documents.uploadedByLabel') }}:</span>
        <AuthorBadge :badge="document.uploaded_by" :is-mine="document.mine" />
      </div>

      <!-- Download-only security notice (no inline PDF iframe per API contract) -->
      <div class="flex items-start gap-2.5 rounded-[var(--radius-control)] border border-outline-variant/40 bg-surface-container-low/50 px-3.5 py-2.5 text-xs text-on-surface-variant">
        <span class="material-symbols-outlined text-[16px] text-primary shrink-0 mt-0.5">
          verified_user
        </span>
        <p class="leading-relaxed">
          {{ session.t('documents.inspectorDownloadOnlyHint') }}
        </p>
      </div>

      <!-- Inline Per-Document Error -->
      <div
        v-if="actionError"
        role="alert"
        class="px-3 py-2 rounded-[var(--radius-control)] bg-error-container border border-error/25 text-xs text-on-error-container"
      >
        {{ actionError }}
      </div>

      <!-- Staff Inline Delete Confirmation -->
      <div
        v-if="confirmingDeleteId === document.id && document.can_delete"
        class="p-3 rounded-[var(--radius-control)] bg-error-container border border-error/30 flex flex-wrap items-center justify-between gap-2.5"
      >
        <span class="text-xs font-semibold text-on-error-container">
          {{ session.t('documents.confirmDeletePrompt') }}
        </span>
        <div class="flex items-center gap-2">
          <BaseButton
            variant="secondary"
            size="sm"
            :disabled="deletingId === document.id"
            @click="emit('cancel-delete')"
          >
            {{ session.t('documents.cancelBtn') }}
          </BaseButton>
          <BaseButton
            variant="danger"
            size="sm"
            :loading="deletingId === document.id"
            @click="emit('confirm-delete', document)"
          >
            {{
              deletingId === document.id
                ? session.t('documents.deletingBtn')
                : session.t('documents.confirmDeleteBtn')
            }}
          </BaseButton>
        </div>
      </div>

      <!-- Primary Actions -->
      <div class="flex flex-wrap items-center justify-between gap-3 pt-2 border-t border-outline-variant/35">
        <div v-if="document.can_edit || document.can_delete" class="flex flex-wrap items-center gap-2">
          <BaseButton
            v-if="document.can_edit"
            variant="secondary"
            size="sm"
            :disabled="Boolean(deletingId)"
            @click="emit('edit', document)"
          >
            <span class="material-symbols-outlined text-[15px]">edit</span>
            <span>{{ session.t('documents.editBtn') }}</span>
          </BaseButton>
          <BaseButton
            v-if="document.can_delete"
            variant="secondary"
            size="sm"
            :disabled="Boolean(deletingId)"
            @click="emit('request-delete', document.id)"
          >
            <span class="material-symbols-outlined text-[15px]">delete</span>
            <span>{{ session.t('documents.deleteBtn') }}</span>
          </BaseButton>
        </div>

        <BaseButton
          data-testid="inspector-download-btn"
          variant="primary"
          size="md"
          :loading="downloadingId === document.id"
          :disabled="Boolean(downloadingId && downloadingId !== document.id)"
          class="min-h-[44px] w-full sm:w-auto sm:ml-auto"
          @click="emit('download', document)"
        >
          <span class="material-symbols-outlined text-[18px]">download</span>
          <span>
            {{
              downloadingId === document.id
                ? session.t('documents.downloadingBtn')
                : session.t('documents.downloadBtn')
            }}
          </span>
        </BaseButton>
      </div>
    </div>
  </div>
</template>
