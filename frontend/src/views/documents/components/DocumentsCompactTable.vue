<script setup lang="ts">
import { useSessionStore } from '@/stores/session.js'
import type { DocumentCategory, DocumentView } from '@/api/schema.js'
import { formatDocumentSize, resolveDocumentCategoryKey } from '@/utils/documents.js'
import { formatDate } from '@/utils/dates.js'
import DocumentInlineInspector from './DocumentInlineInspector.vue'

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
    documents: DocumentView[]
    isStaff?: boolean
    downloadingId?: string
    confirmingDeleteId?: string
    deletingId?: string
    expandedId?: string
    actionErrors?: Record<string, string>
  }>(),
  {
    isStaff: false,
    downloadingId: '',
    confirmingDeleteId: '',
    deletingId: '',
    expandedId: '',
    actionErrors: () => ({}),
  },
)

const emit = defineEmits<{
  (e: 'download', doc: DocumentView): void
  (e: 'edit', doc: DocumentView): void
  (e: 'request-delete', docId: string): void
  (e: 'cancel-delete'): void
  (e: 'confirm-delete', doc: DocumentView): void
  (e: 'toggle-expand', docId: string): void
}>()

const session = useSessionStore()

function categoryIcon(category: string | undefined) {
  return CATEGORY_ICONS[resolveDocumentCategoryKey(category)] || 'description'
}

function localizedCategory(category: string | undefined) {
  return session.t(`documents.categories.${resolveDocumentCategoryKey(category)}`)
}
</script>

<template>
  <div
    data-testid="documents-compact-table"
    class="rounded-[var(--radius-card)] border border-outline-variant/45 bg-surface-container-lowest shadow-card overflow-hidden"
  >
    <div class="overflow-x-auto">
      <table class="w-full text-left border-collapse text-xs">
        <thead>
          <tr class="border-b border-outline-variant/45 bg-surface-container-low/70 text-[11px] font-bold uppercase tracking-wider text-on-surface-variant">
            <th class="py-2.5 px-3">{{ session.t('documents.tableColTitle') }}</th>
            <th class="py-2.5 px-3">{{ session.t('documents.tableColCategory') }}</th>
            <th class="py-2.5 px-3 whitespace-nowrap">{{ session.t('documents.tableColDate') }}</th>
            <th class="py-2.5 px-3 whitespace-nowrap">{{ session.t('documents.tableColSize') }}</th>
            <th class="py-2.5 px-3 text-right whitespace-nowrap">{{ session.t('documents.tableColActions') }}</th>
          </tr>
        </thead>
        <tbody class="divide-y divide-outline-variant/35">
          <template v-for="doc in documents" :key="doc.id">
            <tr
              :data-testid="`table-doc-row-${doc.id}`"
              class="hover:bg-surface-container-low/50 transition-colors"
            >
              <td class="py-2.5 px-3 align-middle max-w-[360px]">
                <div class="flex items-center gap-2.5 min-w-0">
                  <span class="w-8 h-8 rounded-[var(--radius-control)] bg-surface-container-low border border-outline-variant/40 text-primary inline-flex items-center justify-center shrink-0">
                    <span class="material-symbols-outlined text-[16px]">
                      {{ categoryIcon(doc.category) }}
                    </span>
                  </span>
                  <div class="min-w-0">
                    <p class="font-semibold text-on-surface line-clamp-2 break-words">
                      {{ doc.title }}
                    </p>
                    <p
                      v-if="actionErrors[doc.id]"
                      role="alert"
                      class="mt-0.5 text-[11px] font-medium text-error"
                    >
                      {{ actionErrors[doc.id] }}
                    </p>
                  </div>
                </div>
              </td>

              <td class="py-2.5 px-3 align-middle text-on-surface-variant whitespace-nowrap">
                {{ localizedCategory(doc.category) }}
              </td>

              <td class="py-2.5 px-3 align-middle font-mono text-on-surface-variant whitespace-nowrap">
                {{ formatDate(doc.document_date || doc.created_at, session.lang) }}
              </td>

              <td class="py-2.5 px-3 align-middle font-mono tabular-nums text-on-surface-variant whitespace-nowrap">
                PDF · {{ formatDocumentSize(doc.size_bytes, session.lang) }}
              </td>

              <td class="py-2.5 px-3 align-middle text-right whitespace-nowrap">
                <div class="inline-flex items-center gap-1.5">
                  <button
                    type="button"
                    :data-testid="`table-doc-download-${doc.id}`"
                    :disabled="Boolean(downloadingId)"
                    class="h-8 px-2.5 rounded-[var(--radius-control)] bg-primary text-on-primary hover:bg-primary-container font-semibold inline-flex items-center gap-1 cursor-pointer disabled:opacity-50 transition-colors"
                    @click="emit('download', doc)"
                  >
                    <span class="material-symbols-outlined text-[15px]">download</span>
                    <span>
                      {{
                        downloadingId === doc.id
                          ? session.t('documents.downloadingBtn')
                          : session.t('documents.downloadBtn')
                      }}
                    </span>
                  </button>

                  <button
                    type="button"
                    :data-testid="`table-doc-expand-${doc.id}`"
                    class="h-8 px-2.5 rounded-[var(--radius-control)] border border-outline-variant/60 bg-surface-container-lowest text-on-surface hover:bg-surface-container-low font-semibold cursor-pointer transition-colors"
                    @click="emit('toggle-expand', doc.id)"
                  >
                    {{
                      expandedId === doc.id
                        ? session.t('documents.tableCollapse')
                        : session.t('documents.tableExpand')
                    }}
                  </button>
                </div>
              </td>
            </tr>

            <tr v-if="expandedId === doc.id" class="bg-surface-container-low/45">
              <td colspan="5" class="p-4">
                <DocumentInlineInspector
                  :document="doc"
                  :is-staff="isStaff"
                  :downloading-id="downloadingId"
                  :confirming-delete-id="confirmingDeleteId"
                  :deleting-id="deletingId"
                  :action-error="actionErrors[doc.id] || ''"
                  @download="emit('download', $event)"
                  @edit="emit('edit', $event)"
                  @request-delete="emit('request-delete', $event)"
                  @cancel-delete="emit('cancel-delete')"
                  @confirm-delete="emit('confirm-delete', $event)"
                />
              </td>
            </tr>
          </template>
        </tbody>
      </table>
    </div>
  </div>
</template>
