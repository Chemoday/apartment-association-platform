<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useSessionStore } from '@/stores/session.js'
import { asApiErrorLike } from '@/api/client.js'
import type {
  ApartmentSummary,
  CorrectionView,
  EndReason,
  EndRequestView,
  MembershipLogEntryView,
} from '@/api/schema.js'
import {
  confirmLogCorrection,
  createLogCorrection,
  listEndRequests,
  listMembershipLog,
  listPendingCorrections,
  rejectLogCorrection,
  restoreMembership,
} from '@/api/endpoints/auth.js'
import { listApartments } from '@/api/endpoints/property.js'
import { localizeError } from '@/locales/index.js'
import { formatDateTime } from '@/utils/dates.js'
import { objectName } from '@/utils/objectName.js'
import ErrorCard from '@/components/domain/ErrorCard.vue'

const emit = defineEmits<{
  banner: [message: string]
}>()

const session = useSessionStore()

const END_REASONS: readonly EndReason[] = [
  'SALE',
  'DEATH',
  'REPRESENTATIVE_CHANGE',
  'WRONG_PERSON',
  'OTHER',
]
const PAGE_SIZE = 25
const FOURTEEN_DAYS_MS = 14 * 86400 * 1000

const apartments = ref<ApartmentSummary[]>([])
const filterApartmentId = ref('')
const offset = ref(0)

const entries = ref<MembershipLogEntryView[]>([])
const total = ref(0)
const pendingCorrections = ref<CorrectionView[]>([])
const confirmedRequestsById = ref<Record<string, EndRequestView>>({})

const loading = ref(false)
const loadError = ref<unknown>(null)
const actionError = ref('')

// Restore modal state
const restoreTarget = ref<{ entry: MembershipLogEntryView; membershipId: string } | null>(null)
const restoreBusy = ref(false)

// Correct reason modal state
const correctTarget = ref<MembershipLogEntryView | null>(null)
const correctReason = ref<EndReason>('SALE')
const correctBusy = ref(false)

// Pending correction action busy id
const busyCorrectionId = ref('')

let logController: AbortController | null = null
let aptController: AbortController | null = null

const restoredRequestIds = computed<Set<string>>(() => {
  const set = new Set<string>()
  for (const e of entries.value) {
    if (e.action === 'RESTORED' && e.end_request_id) {
      set.add(e.end_request_id)
    }
  }
  return set
})

const pageRange = computed(() => {
  if (total.value === 0) return { from: 0, to: 0 }
  const from = offset.value + 1
  const to = Math.min(offset.value + entries.value.length, total.value)
  return { from, to }
})

const hasPrev = computed(() => offset.value > 0)
const hasNext = computed(() => offset.value + PAGE_SIZE < total.value)

function getRestorableMembershipId(entry: MembershipLogEntryView): string | null {
  if (entry.action !== 'END_CONFIRMED') return null
  if (!entry.end_request_id) return null
  if (restoredRequestIds.value.has(entry.end_request_id)) return null
  const createdMs = Date.parse(entry.created_at)
  if (!Number.isFinite(createdMs) || Date.now() - createdMs >= FOURTEEN_DAYS_MS) return null
  const req = confirmedRequestsById.value[entry.end_request_id]
  if (!req || req.status === 'RESTORED') return null
  return req.membership_id
}

function isEndRow(entry: MembershipLogEntryView): boolean {
  return entry.action === 'END_CONFIRMED' || entry.action === 'ENDED'
}

async function loadApartmentsFilter() {
  if (aptController) aptController.abort()
  const controller = new AbortController()
  aptController = controller
  try {
    const res = await listApartments({ signal: controller.signal })
    if (aptController !== controller) return
    apartments.value = Array.isArray(res?.apartments) ? res.apartments : []
  } catch (err) {
    const apiErr = asApiErrorLike(err)
    if (apiErr.errorCode === 'REQUEST_ABORTED' || apiErr.name === 'AbortError') return
  }
}

async function loadLogData() {
  if (!session.isSignedIn) {
    entries.value = []
    total.value = 0
    pendingCorrections.value = []
    return
  }
  if (logController) logController.abort()
  const controller = new AbortController()
  logController = controller
  loading.value = true
  loadError.value = null
  try {
    const [logRes, corrRes, confirmedRes] = await Promise.all([
      listMembershipLog({
        apartment_id: filterApartmentId.value || undefined,
        limit: PAGE_SIZE,
        offset: offset.value,
        signal: controller.signal,
      }),
      listPendingCorrections({ status: 'PENDING', signal: controller.signal }).catch(() => ({
        corrections: [],
      })),
      listEndRequests({ status: 'CONFIRMED', limit: 100, offset: 0, signal: controller.signal }).catch(
        () => ({ requests: [], total: 0 }),
      ),
    ])
    if (logController !== controller) return
    entries.value = Array.isArray(logRes?.entries) ? logRes.entries : []
    total.value = typeof logRes?.total === 'number' ? logRes.total : entries.value.length
    pendingCorrections.value = Array.isArray(corrRes?.corrections) ? corrRes.corrections : []
    const byId: Record<string, EndRequestView> = {}
    for (const r of confirmedRes?.requests || []) {
      byId[r.request_id] = r
    }
    confirmedRequestsById.value = byId
  } catch (err) {
    const apiErr = asApiErrorLike(err)
    if (apiErr.errorCode === 'REQUEST_ABORTED' || apiErr.name === 'AbortError') return
    loadError.value = err
  } finally {
    if (logController === controller) {
      loading.value = false
    }
  }
}

function openRestoreModal(entry: MembershipLogEntryView) {
  const membershipId = getRestorableMembershipId(entry)
  if (!membershipId) return
  actionError.value = ''
  restoreTarget.value = { entry, membershipId }
}

async function confirmRestore() {
  if (!restoreTarget.value || restoreBusy.value) return
  const { entry, membershipId } = restoreTarget.value
  restoreBusy.value = true
  actionError.value = ''
  try {
    await restoreMembership(membershipId)
    restoreTarget.value = null
    emit(
      'banner',
      session.t('people.changes.log.restoredBanner', {
        subject: entry.subject_label,
        object: entry.apartment_label || '',
      }),
    )
    await loadLogData()
  } catch (err) {
    restoreTarget.value = null
    actionError.value = localizeError(asApiErrorLike(err))
    await loadLogData()
  } finally {
    restoreBusy.value = false
  }
}

function openCorrectModal(entry: MembershipLogEntryView) {
  actionError.value = ''
  correctTarget.value = entry
  correctReason.value = entry.reason_code || 'SALE'
}

async function submitCorrection() {
  if (!correctTarget.value || correctBusy.value) return
  const target = correctTarget.value
  correctBusy.value = true
  actionError.value = ''
  try {
    const res = await createLogCorrection(target.log_id, correctReason.value)
    correctTarget.value = null
    if (res?.status === 'PENDING') {
      emit('banner', session.t('people.changes.log.correctedPendingBanner'))
    } else {
      emit('banner', session.t('people.changes.log.correctedAppliedBanner'))
    }
    await loadLogData()
  } catch (err) {
    correctTarget.value = null
    actionError.value = localizeError(asApiErrorLike(err))
  } finally {
    correctBusy.value = false
  }
}

async function handlePendingCorrection(corr: CorrectionView, decision: 'confirm' | 'reject') {
  if (!corr.correction_id || busyCorrectionId.value) return
  busyCorrectionId.value = corr.correction_id
  actionError.value = ''
  try {
    if (decision === 'confirm') {
      await confirmLogCorrection(corr.correction_id)
      emit('banner', session.t('people.changes.log.correctionConfirmedBanner'))
    } else {
      await rejectLogCorrection(corr.correction_id)
      emit('banner', session.t('people.changes.log.correctionRejectedBanner'))
    }
    await loadLogData()
  } catch (err) {
    const apiErr = asApiErrorLike(err)
    actionError.value = localizeError(apiErr)
    const code = apiErr.errorCode || apiErr.payload?.error_code
    if (code === 'END_REQUEST_STALE' || apiErr.status === 404) {
      await loadLogData()
    }
  } finally {
    busyCorrectionId.value = ''
  }
}

function handleKeydown(e: KeyboardEvent) {
  if (e.key !== 'Escape') return
  if (restoreTarget.value && !restoreBusy.value) restoreTarget.value = null
  if (correctTarget.value && !correctBusy.value) correctTarget.value = null
}

function goPrevPage() {
  if (!hasPrev.value) return
  offset.value = Math.max(0, offset.value - PAGE_SIZE)
  void loadLogData()
}

function goNextPage() {
  if (!hasNext.value) return
  offset.value += PAGE_SIZE
  void loadLogData()
}

watch(filterApartmentId, () => {
  offset.value = 0
  void loadLogData()
})

watch(
  () => [session.isSignedIn, session.sessionRevision],
  () => {
    void loadLogData()
  },
)

onMounted(() => {
  window.addEventListener('keydown', handleKeydown)
  void loadApartmentsFilter()
  void loadLogData()
})

onBeforeUnmount(() => {
  window.removeEventListener('keydown', handleKeydown)
  if (logController) {
    logController.abort()
    logController = null
  }
  if (aptController) {
    aptController.abort()
    aptController = null
  }
})
</script>

<template>
  <div class="space-y-4" data-testid="membership-log-panel">
    <ErrorCard v-if="loadError" :error="loadError" @retry="loadLogData" />

    <div
      v-if="actionError"
      class="rounded-xl bg-error-container/30 border border-error/40 text-error px-4 py-3 text-xs font-semibold flex items-center justify-between gap-3"
      data-testid="log-action-error"
    >
      <span>{{ actionError }}</span>
      <button
        type="button"
        class="text-xs underline cursor-pointer"
        @click="actionError = ''"
      >
        {{ session.t('common.dismiss') }}
      </button>
    </div>

    <!-- Pending Corrections (after account erasure, requires second board member) -->
    <section
      v-if="pendingCorrections.length > 0"
      class="rounded-xl bg-amber-50/70 border border-amber-300/70 p-4 space-y-3"
      data-testid="pending-corrections-section"
    >
      <h3 class="font-headline-md text-xs font-bold uppercase tracking-wider text-amber-950">
        {{ session.t('people.changes.log.pendingCorrectionsTitle') }} ({{ pendingCorrections.length }})
      </h3>
      <div class="space-y-2">
        <div
          v-for="corr in pendingCorrections"
          :key="corr.correction_id || corr.log_id"
          class="p-3 rounded-lg bg-surface-container-lowest border border-surface-container flex flex-col sm:flex-row sm:items-center justify-between gap-2"
          :data-testid="`pending-correction-${corr.correction_id}`"
        >
          <div class="text-xs space-y-0.5">
            <span class="font-semibold text-on-surface">
              {{ session.t(`people.changes.reasons.${corr.reason_code}`) }}
            </span>
            <span class="text-on-surface-variant ml-2 font-mono text-[11px]">
              #{{ corr.log_id.slice(0, 8) }}
            </span>
          </div>
          <div class="flex items-center gap-2 shrink-0">
            <button
              type="button"
              :disabled="busyCorrectionId === corr.correction_id"
              :data-testid="`confirm-correction-${corr.correction_id}`"
              class="px-3 py-1 rounded-lg bg-primary text-on-primary text-xs font-semibold hover:opacity-95 disabled:opacity-50 cursor-pointer"
              @click="handlePendingCorrection(corr, 'confirm')"
            >
              {{ session.t('people.changes.log.correctionConfirmBtn') }}
            </button>
            <button
              type="button"
              :disabled="busyCorrectionId === corr.correction_id"
              :data-testid="`reject-correction-${corr.correction_id}`"
              class="px-3 py-1 rounded-lg bg-surface-container hover:bg-surface-container-high text-on-surface text-xs font-semibold disabled:opacity-50 cursor-pointer"
              @click="handlePendingCorrection(corr, 'reject')"
            >
              {{ session.t('people.changes.log.correctionRejectBtn') }}
            </button>
          </div>
        </div>
      </div>
    </section>

    <!-- Log List & Filter -->
    <section class="rounded-xl bg-surface-container-lowest border border-surface-container shadow-xs divide-y divide-surface-container">
      <div class="px-5 py-3.5 flex flex-col sm:flex-row sm:items-center justify-between gap-3">
        <div class="flex items-center gap-3">
          <select
            v-model="filterApartmentId"
            data-testid="log-object-filter"
            class="px-3 py-1.5 rounded-lg bg-surface-container-low border border-outline-variant/50 text-xs text-on-surface focus:outline-none focus:border-primary"
          >
            <option value="">
              {{ session.t('people.changes.log.filterAllObjects') }}
            </option>
            <option
              v-for="apt in apartments"
              :key="apt.apartment_id"
              :value="apt.apartment_id"
            >
              {{ objectName(apt.apartment_kind, apt.apartment_number, session.t) }}
            </option>
          </select>
          <span v-if="total > 0" class="text-xs text-on-surface-variant">
            {{
              session.t('people.changes.log.pageInfo', {
                from: pageRange.from,
                to: pageRange.to,
                total,
              })
            }}
          </span>
        </div>

        <div class="flex items-center gap-2">
          <button
            type="button"
            :disabled="!hasPrev || loading"
            data-testid="log-prev-btn"
            class="px-3 py-1.5 rounded-lg bg-surface-container hover:bg-surface-container-high text-on-surface text-xs font-semibold disabled:opacity-40 cursor-pointer"
            @click="goPrevPage"
          >
            {{ session.t('people.changes.log.prevPage') }}
          </button>
          <button
            type="button"
            :disabled="!hasNext || loading"
            data-testid="log-next-btn"
            class="px-3 py-1.5 rounded-lg bg-surface-container hover:bg-surface-container-high text-on-surface text-xs font-semibold disabled:opacity-40 cursor-pointer"
            @click="goNextPage"
          >
            {{ session.t('people.changes.log.nextPage') }}
          </button>
        </div>
      </div>

      <div
        v-if="loading && entries.length === 0"
        class="p-6 text-center text-xs text-on-surface-variant"
      >
        {{ session.t('common.loading') }}
      </div>

      <div
        v-else-if="!loading && entries.length === 0"
        class="p-6 text-center text-xs text-on-surface-variant"
        data-testid="log-empty"
      >
        {{ session.t('people.changes.log.empty') }}
      </div>

      <div
        v-for="entry in entries"
        :key="entry.log_id"
        class="p-4 sm:px-5 flex flex-col lg:flex-row lg:items-center justify-between gap-3"
        :data-testid="`log-entry-${entry.log_id}`"
      >
        <div class="space-y-1 min-w-0">
          <div class="flex flex-wrap items-center gap-2">
            <span class="px-2 py-0.5 rounded bg-surface-container-high text-on-surface text-[11px] font-bold">
              {{ session.t(`people.changes.logActions.${entry.action}`) }}
            </span>
            <span
              v-if="entry.apartment_label"
              class="text-xs font-semibold text-on-surface"
            >
              {{ entry.apartment_label }}
            </span>
            <span class="text-xs text-on-surface-variant">
              {{ entry.subject_label }}
            </span>
            <span
              v-if="entry.reason_code"
              class="px-2 py-0.5 rounded bg-amber-100 text-amber-900 text-[11px] font-semibold"
            >
              {{ session.t(`people.changes.reasons.${entry.reason_code}`) }}
            </span>
            <span
              v-if="entry.building_role"
              class="px-2 py-0.5 rounded bg-secondary-container text-on-secondary-container text-[11px] font-semibold"
            >
              {{ session.t(`buildingRole.${entry.building_role}`) }}
            </span>
            <span
              v-if="entry.corrects_log_id"
              class="text-[11px] text-secondary font-medium"
            >
              · {{ session.t('people.changes.log.correctsRef') }}
            </span>
          </div>

          <div class="flex flex-wrap items-center gap-2 text-[11px] text-on-surface-variant">
            <span>
              {{ entry.actor || session.t('people.changes.log.systemActor') }}
            </span>
            <span
              v-if="entry.actor_is_party"
              class="px-1.5 py-0.5 rounded bg-amber-100 text-amber-900 text-[10px] font-bold"
            >
              {{ session.t('people.changes.log.actorIsPartyTag') }}
            </span>
            <span aria-hidden="true">·</span>
            <span>{{ formatDateTime(entry.created_at, session.lang) }}</span>
          </div>
        </div>

        <div class="flex flex-wrap items-center gap-2 shrink-0">
          <button
            v-if="getRestorableMembershipId(entry)"
            type="button"
            :data-testid="`restore-entry-${entry.log_id}`"
            class="px-3 py-1.5 rounded-lg bg-secondary-container text-on-secondary-container text-xs font-semibold hover:opacity-95 cursor-pointer"
            @click="openRestoreModal(entry)"
          >
            {{ session.t('people.changes.log.restoreBtn') }}
          </button>
          <button
            v-if="isEndRow(entry)"
            type="button"
            :data-testid="`correct-entry-${entry.log_id}`"
            class="px-3 py-1.5 rounded-lg bg-surface-container hover:bg-surface-container-high text-on-surface text-xs font-semibold cursor-pointer"
            @click="openCorrectModal(entry)"
          >
            {{ session.t('people.changes.log.correctBtn') }}
          </button>
        </div>
      </div>
    </section>

    <!-- Restore Confirm Modal -->
    <Teleport to="body">
      <div
        v-if="restoreTarget"
        class="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/55 backdrop-blur-xs"
        role="dialog"
        aria-modal="true"
        data-testid="restore-confirm-modal"
      >
        <div class="w-full max-w-md rounded-xl bg-surface-container-lowest border border-surface-container p-6 shadow-xl space-y-4">
          <h3 class="font-headline-md text-lg font-bold text-on-surface">
            {{ session.t('people.changes.log.restoreConfirmTitle') }}
          </h3>
          <p class="text-sm text-on-surface-variant leading-relaxed">
            {{
              session.t('people.changes.log.restoreConfirmDesc', {
                subject: restoreTarget.entry.subject_label,
                object: restoreTarget.entry.apartment_label || '',
              })
            }}
          </p>
          <div class="flex items-center justify-end gap-2.5 pt-2">
            <button
              type="button"
              :disabled="restoreBusy"
              class="px-4 py-2 rounded-lg bg-surface-container hover:bg-surface-container-high text-on-surface text-xs font-semibold cursor-pointer"
              @click="restoreTarget = null"
            >
              {{ session.t('common.cancel') }}
            </button>
            <button
              type="button"
              :disabled="restoreBusy"
              data-testid="restore-execute-btn"
              class="px-4 py-2 rounded-lg bg-primary text-on-primary text-xs font-semibold hover:opacity-95 disabled:opacity-50 cursor-pointer"
              @click="confirmRestore"
            >
              {{ session.t('people.changes.log.restoreBtn') }}
            </button>
          </div>
        </div>
      </div>
    </Teleport>

    <!-- Correct Reason Modal -->
    <Teleport to="body">
      <div
        v-if="correctTarget"
        class="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/55 backdrop-blur-xs"
        role="dialog"
        aria-modal="true"
        data-testid="correct-reason-modal"
      >
        <div class="w-full max-w-md rounded-xl bg-surface-container-lowest border border-surface-container p-6 shadow-xl space-y-4">
          <h3 class="font-headline-md text-lg font-bold text-on-surface">
            {{ session.t('people.changes.log.correctModalTitle') }}
          </h3>
          <p class="text-xs text-on-surface-variant leading-relaxed">
            {{
              session.t('people.changes.log.correctModalDesc', {
                subject: correctTarget.subject_label,
                object: correctTarget.apartment_label || '',
              })
            }}
          </p>
          <select
            v-model="correctReason"
            :disabled="correctBusy"
            data-testid="correct-reason-select"
            class="w-full px-3 py-2.5 rounded-lg bg-surface-container-low border border-outline-variant/50 text-sm text-on-surface focus:outline-none focus:border-primary"
          >
            <option v-for="code in END_REASONS" :key="code" :value="code">
              {{ session.t(`people.changes.reasons.${code}`) }}
            </option>
          </select>
          <div class="flex items-center justify-end gap-2.5 pt-2">
            <button
              type="button"
              :disabled="correctBusy"
              class="px-4 py-2 rounded-lg bg-surface-container hover:bg-surface-container-high text-on-surface text-xs font-semibold cursor-pointer"
              @click="correctTarget = null"
            >
              {{ session.t('common.cancel') }}
            </button>
            <button
              type="button"
              :disabled="correctBusy"
              data-testid="correct-execute-btn"
              class="px-4 py-2 rounded-lg bg-primary text-on-primary text-xs font-semibold hover:opacity-95 disabled:opacity-50 cursor-pointer"
              @click="submitCorrection"
            >
              {{ session.t('people.changes.log.correctSubmitBtn') }}
            </button>
          </div>
        </div>
      </div>
    </Teleport>
  </div>
</template>
