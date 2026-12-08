<script setup lang="ts">
import { ref } from 'vue'
import { RouterLink } from 'vue-router'
import { useSessionStore } from '@/stores/session.js'
import type { PollStatus, PollSummary, PollView } from '@/api/schema.js'
import { formatPollDateTime } from '@/utils/pollValidation.js'
import { formatTargetScopeLabel } from '@/utils/objectName.js'
import PollInlineInspector from './PollInlineInspector.vue'

const props = defineProps<{
  polls: PollSummary[]
  expandedId?: string
}>()

const emit = defineEmits<{
  (e: 'toggle-expand', pollId: string): void
  (e: 'ballot-saved', poll: PollView): void
  (e: 'poll-reloaded', poll: PollView): void
}>()

const session = useSessionStore()
const inspectorRef = ref<
  InstanceType<typeof PollInlineInspector>[] | InstanceType<typeof PollInlineInspector> | null
>(null)

defineExpose({
  hasUnsavedChanges: () => {
    const inst = inspectorRef.value
    if (Array.isArray(inst)) {
      return inst.some((item) => Boolean(item?.hasUnsavedChanges?.()))
    }
    return Boolean(inst?.hasUnsavedChanges?.())
  },
})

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
</script>

<template>
  <div
    data-testid="polls-compact-table"
    class="rounded-[var(--radius-card)] border border-outline-variant/45 bg-surface-container-lowest shadow-card overflow-hidden"
  >
    <div class="overflow-x-auto">
      <table class="w-full text-left border-collapse text-xs">
        <thead>
          <tr class="border-b border-outline-variant/45 bg-surface-container-low/70 text-[11px] font-bold uppercase tracking-wider text-on-surface-variant">
            <th class="py-2.5 px-3">{{ session.t('polls.tableColStatus') }}</th>
            <th class="py-2.5 px-3">{{ session.t('polls.tableColTitle') }}</th>
            <th class="py-2.5 px-3">{{ session.t('polls.tableColEligibility') }}</th>
            <th class="py-2.5 px-3 whitespace-nowrap">{{ session.t('polls.tableColDeadline') }}</th>
            <th class="py-2.5 px-3 whitespace-nowrap">{{ session.t('polls.tableColMyStatus') }}</th>
            <th class="py-2.5 px-3 text-right whitespace-nowrap">{{ session.t('polls.tableColActions') }}</th>
          </tr>
        </thead>
        <tbody class="divide-y divide-outline-variant/35">
          <template v-for="poll in props.polls" :key="poll.id">
            <tr
              :data-testid="`table-poll-row-${poll.id}`"
              class="hover:bg-surface-container-low/50 transition-colors"
            >
              <td class="py-2.5 px-3 align-middle whitespace-nowrap">
                <span
                  class="inline-flex items-center rounded border px-2 py-0.5 text-[11px] font-semibold"
                  :class="statusBadgeClass(poll.status)"
                >
                  {{ session.t(`polls.status.${poll.status}`) }}
                </span>
              </td>

              <td class="py-2.5 px-3 align-middle max-w-[340px]">
                <RouterLink
                  :to="
                    poll.status === 'CLOSED' && poll.results_available
                      ? { name: 'poll-results', params: { pollId: poll.id } }
                      : { name: 'poll-detail', params: { pollId: poll.id } }
                  "
                  class="font-semibold text-on-surface hover:text-primary hover:underline block line-clamp-2"
                >
                  {{ poll.title }}
                </RouterLink>
                <span class="text-[11px] text-on-surface-variant">
                  {{ formatTargetScopeLabel(poll, session.t) }}
                </span>
              </td>

              <td class="py-2.5 px-3 align-middle text-on-surface-variant whitespace-nowrap">
                <div>{{ session.t(`polls.eligibility.${poll.eligibility}`) }}</div>
                <div class="text-[11px] opacity-80">{{ session.t(`polls.unit.${poll.unit}`) }}</div>
              </td>

              <td class="py-2.5 px-3 align-middle font-mono text-on-surface-variant whitespace-nowrap">
                {{
                  formatPollDateTime(
                    poll.status === 'CLOSED'
                      ? poll.closed_at || poll.closes_at
                      : poll.status === 'CANCELLED'
                        ? poll.cancelled_at || poll.closes_at
                        : poll.closes_at,
                    session.lang,
                  )
                }}
              </td>

              <td class="py-2.5 px-3 align-middle whitespace-nowrap">
                <span
                  v-if="poll.can_answer && !poll.answered"
                  class="inline-flex items-center gap-1 rounded border border-[var(--color-warning-border)] bg-[var(--color-warning-container)] px-2 py-0.5 text-[11px] font-semibold text-[var(--color-on-warning-container)]"
                >
                  {{ session.t('polls.pleaseAnswerBadge') }}
                </span>
                <span
                  v-else-if="poll.answered && poll.status !== 'CANCELLED'"
                  class="inline-flex items-center gap-1 rounded bg-secondary-container px-2 py-0.5 text-[11px] font-semibold text-on-secondary-container"
                >
                  {{
                    poll.unit === 'APARTMENT'
                      ? session.t('polls.yourApartmentAnsweredBadge')
                      : session.t('polls.youAnsweredBadge')
                  }}
                </span>
                <span v-else class="text-on-surface-variant">—</span>
              </td>

              <td class="py-2.5 px-3 align-middle text-right whitespace-nowrap">
                <div class="inline-flex items-center gap-1.5">
                  <RouterLink
                    v-if="poll.results_available"
                    :to="{ name: 'poll-results', params: { pollId: poll.id } }"
                    data-testid="poll-results-link"
                    class="h-8 px-2.5 rounded-[var(--radius-control)] bg-secondary-container text-on-secondary-container hover:brightness-95 font-semibold inline-flex items-center gap-1"
                  >
                    <span class="material-symbols-outlined text-[15px]">bar_chart</span>
                    <span>{{ session.t('polls.tableViewResults') }}</span>
                  </RouterLink>

                  <button
                    type="button"
                    :data-testid="`table-poll-expand-${poll.id}`"
                    class="h-8 px-2.5 rounded-[var(--radius-control)] border border-outline-variant/60 bg-surface-container-lowest text-on-surface hover:bg-surface-container-low font-semibold cursor-pointer"
                    @click="emit('toggle-expand', poll.id)"
                  >
                    {{
                      expandedId === poll.id
                        ? session.t('polls.tableCollapse')
                        : session.t('polls.tableExpand')
                    }}
                  </button>
                </div>
              </td>
            </tr>

            <tr v-if="expandedId === poll.id" class="bg-surface-container-low/45">
              <td colspan="6" class="p-4">
                <PollInlineInspector
                  ref="inspectorRef"
                  :poll-id="poll.id"
                  @ballot-saved="emit('ballot-saved', $event)"
                  @poll-reloaded="emit('poll-reloaded', $event)"
                />
              </td>
            </tr>
          </template>
        </tbody>
      </table>
    </div>
  </div>
</template>
