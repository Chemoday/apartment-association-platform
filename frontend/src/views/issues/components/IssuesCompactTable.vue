<script setup lang="ts">
import { RouterLink } from 'vue-router'
import { useSessionStore } from '@/stores/session.js'
import type { IssueStatus, IssueSummary, IssueView } from '@/api/schema.js'
import { formatDate as formatTallinnDate } from '@/utils/dates.js'
import IssueInlineInspector from './IssueInlineInspector.vue'

defineProps<{
  issues: IssueSummary[]
  followingId?: string
  expandedId?: string
}>()

const emit = defineEmits<{
  follow: [issue: IssueSummary, event?: Event]
  'toggle-expand': [issueId: string]
  edit: [issue: IssueView]
  updated: [issue: IssueView]
  'select-issue': [issueId: string]
}>()

const session = useSessionStore()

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
</script>

<template>
  <div
    data-testid="issues-compact-table"
    class="bg-surface-container-lowest rounded-[var(--radius-card)] border border-outline-variant/45 shadow-card overflow-hidden"
  >
    <div class="overflow-x-auto">
      <table class="w-full border-collapse text-left">
        <thead>
          <tr class="bg-surface-container-low border-b border-outline-variant/45 text-[11px] uppercase tracking-wider font-semibold text-on-surface-variant">
            <th class="py-2.5 px-3 whitespace-nowrap">{{ session.t('issues.tableColStatus') }}</th>
            <th class="py-2.5 px-3 whitespace-nowrap">{{ session.t('issues.tableColIssue') }}</th>
            <th class="py-2.5 px-3 whitespace-nowrap">{{ session.t('issues.tableColCategory') }}</th>
            <th class="py-2.5 px-3 whitespace-nowrap">{{ session.t('issues.tableColLocation') }}</th>
            <th class="py-2.5 px-3 whitespace-nowrap">{{ session.t('issues.tableColFollowers') }}</th>
            <th class="py-2.5 px-3 whitespace-nowrap">{{ session.t('issues.tableColPhotos') }}</th>
            <th class="py-2.5 px-3 whitespace-nowrap">{{ session.t('issues.tableColDate') }}</th>
            <th class="py-2.5 px-3 whitespace-nowrap text-right">{{ session.t('issues.tableColActions') }}</th>
          </tr>
        </thead>

        <tbody class="divide-y divide-outline-variant/30 text-xs">
          <template v-for="issue in issues" :key="issue.id">
            <tr class="hover:bg-surface-container-low/45 transition-colors">
              <td class="py-2.5 px-3 align-middle whitespace-nowrap">
                <div class="inline-flex items-center gap-1.5">
                  <span
                    class="inline-flex items-center rounded-md border px-2 py-0.5 font-semibold"
                    :class="statusBadgeClass(issue.status)"
                  >
                    {{ session.t(`issues.statuses.${issue.status}`) }}
                  </span>
                  <span
                    v-if="issue.urgent"
                    class="inline-flex items-center rounded bg-error-container px-1.5 py-0.5 text-[10px] font-bold text-on-error-container"
                  >
                    {{ session.t('issues.urgentBadge') }}
                  </span>
                </div>
              </td>

              <td class="py-2.5 px-3 align-middle max-w-[320px]">
                <RouterLink
                  :to="{ name: 'issue-detail', params: { issueId: issue.id } }"
                  class="font-semibold text-on-surface hover:text-primary hover:underline block line-clamp-2"
                >
                  {{ issue.title }}
                </RouterLink>
                <span v-if="issue.i_reported" class="text-[11px] font-semibold text-primary">
                  {{ session.t('issues.reportedByYou') }}
                </span>
              </td>

              <td class="py-2.5 px-3 align-middle text-on-surface-variant whitespace-nowrap">
                {{ session.t(`issues.categories.${issue.category}`) }}
              </td>

              <td class="py-2.5 px-3 align-middle text-on-surface-variant max-w-[200px] truncate">
                {{ formatLocation(issue) }}
              </td>

              <td class="py-2.5 px-3 align-middle font-mono tabular-nums font-semibold text-on-surface whitespace-nowrap">
                {{ issue.followers }}
              </td>

              <td class="py-2.5 px-3 align-middle font-mono tabular-nums text-on-surface-variant whitespace-nowrap">
                {{ issue.photos?.length || 0 }}
              </td>

              <td class="py-2.5 px-3 align-middle text-on-surface-variant whitespace-nowrap">
                {{ formatDate(issue.ended_at || issue.updated_at || issue.created_at) }}
              </td>

              <td class="py-2.5 px-3 align-middle text-right whitespace-nowrap">
                <div class="inline-flex items-center gap-1.5">
                  <button
                    v-if="issue.can_follow"
                    type="button"
                    :data-testid="`table-issue-follow-${issue.id}`"
                    :disabled="followingId === issue.id"
                    class="h-8 px-2.5 rounded-[var(--radius-control)] border border-outline-variant/60 bg-surface-container-low text-on-surface hover:bg-surface-container font-semibold cursor-pointer disabled:opacity-50"
                    @click="emit('follow', issue, $event)"
                  >
                    {{ session.t('issues.followShort') }}
                  </button>
                  <span
                    v-else-if="issue.i_follow"
                    class="px-2 py-1 rounded-[var(--radius-control)] bg-primary-fixed text-on-primary-fixed font-semibold text-[11px]"
                  >
                    {{ session.t('issues.youFollowBadge') }}
                  </span>

                  <button
                    type="button"
                    :data-testid="`table-issue-expand-${issue.id}`"
                    class="h-8 px-2.5 rounded-[var(--radius-control)] border border-outline-variant/60 bg-surface-container-lowest text-on-surface hover:bg-surface-container-low font-semibold cursor-pointer"
                    @click="emit('toggle-expand', issue.id)"
                  >
                    {{
                      expandedId === issue.id
                        ? session.t('issues.tableCollapse')
                        : session.t('issues.tableExpand')
                    }}
                  </button>
                </div>
              </td>
            </tr>

            <tr v-if="expandedId === issue.id" class="bg-surface-container-low/45">
              <td colspan="8" class="p-4">
                <IssueInlineInspector
                  :issue-id="issue.id"
                  @updated="emit('updated', $event)"
                  @edit="emit('edit', $event)"
                  @select-issue="emit('select-issue', $event)"
                />
              </td>
            </tr>
          </template>
        </tbody>
      </table>
    </div>
  </div>
</template>
