<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { useSessionStore } from '@/stores/session.js'
import { asApiErrorLike } from '@/api/client.js'
import type { EndRequestView } from '@/api/schema.js'
import {
  cancelEndRequest,
  confirmEndRequest,
  listEndRequests,
  rejectEndRequest,
} from '@/api/endpoints/auth.js'
import { localizeError } from '@/locales/index.js'
import { formatDateTime, formatShortDate } from '@/utils/dates.js'
import ErrorCard from '@/components/domain/ErrorCard.vue'
import ProposeEndRequestModal from './components/ProposeEndRequestModal.vue'
import MembershipLogPanel from './components/MembershipLogPanel.vue'

type DecisionAction = 'confirm' | 'reject' | 'cancel'
type ChangesTab = 'pending' | 'log'

const session = useSessionStore()
const router = useRouter()

const activeTab = ref<ChangesTab>('pending')

const requests = ref<EndRequestView[]>([])
const total = ref(0)
const loading = ref(false)
const loadError = ref<unknown>(null)

const bannerMessage = ref('')
const actionError = ref('')
const proposeOpen = ref(false)

const pendingDecision = ref<{ action: DecisionAction; request: EndRequestView } | null>(null)
const decisionBusy = ref(false)

let listController: AbortController | null = null
let bannerTimer: ReturnType<typeof setTimeout> | null = null

function showBanner(msg: string) {
  bannerMessage.value = msg
  if (bannerTimer) {
    clearTimeout(bannerTimer)
    bannerTimer = null
  }
  bannerTimer = setTimeout(() => {
    bannerTimer = null
    if (bannerMessage.value === msg) {
      bannerMessage.value = ''
    }
  }, 5000)
}

async function loadPendingRequests() {
  if (!session.isSignedIn) {
    requests.value = []
    total.value = 0
    return
  }
  if (listController) listController.abort()
  const controller = new AbortController()
  listController = controller
  loading.value = true
  loadError.value = null
  try {
    const res = await listEndRequests({
      status: 'PENDING',
      limit: 50,
      offset: 0,
      signal: controller.signal,
    })
    if (listController !== controller) return
    requests.value = Array.isArray(res?.requests) ? res.requests : []
    total.value = typeof res?.total === 'number' ? res.total : requests.value.length
  } catch (err) {
    const apiErr = asApiErrorLike(err)
    if (apiErr.errorCode === 'REQUEST_ABORTED' || apiErr.name === 'AbortError') return
    loadError.value = err
  } finally {
    if (listController === controller) {
      loading.value = false
    }
  }
}

function openDecisionModal(action: DecisionAction, request: EndRequestView) {
  actionError.value = ''
  pendingDecision.value = { action, request }
}

function handleEscape(e: KeyboardEvent) {
  if (e.key === 'Escape' && pendingDecision.value && !decisionBusy.value) {
    pendingDecision.value = null
  }
}

async function executeDecision() {
  if (!pendingDecision.value || decisionBusy.value) return
  const { action, request } = pendingDecision.value
  decisionBusy.value = true
  actionError.value = ''
  try {
    if (action === 'confirm') {
      await confirmEndRequest(request.request_id)
      showBanner(
        session.t('people.changes.banners.confirmed', {
          subject: request.subject_label,
          object: request.apartment_label,
        }),
      )
    } else if (action === 'reject') {
      await rejectEndRequest(request.request_id)
      showBanner(
        session.t('people.changes.banners.rejected', {
          subject: request.subject_label,
          object: request.apartment_label,
        }),
      )
    } else {
      await cancelEndRequest(request.request_id)
      showBanner(
        session.t('people.changes.banners.cancelled', {
          subject: request.subject_label,
          object: request.apartment_label,
        }),
      )
    }
    pendingDecision.value = null
    await loadPendingRequests()
  } catch (err) {
    const apiErr = asApiErrorLike(err)
    const code = apiErr.errorCode || apiErr.payload?.error_code
    const fallbackPayload =
      code === 'NOT_CONFIRMABLE_YET' && request.self_confirmable_from
        ? {
            ...(apiErr.payload || {}),
            date: formatShortDate(request.self_confirmable_from, session.lang),
          }
        : apiErr.payload || {}
    actionError.value = localizeError(code || 'DEFAULT', fallbackPayload, session.lang)
    pendingDecision.value = null
    if (code === 'END_REQUEST_STALE' || code === 'END_REQUEST_NOT_FOUND' || apiErr.status === 404) {
      await loadPendingRequests()
    }
  } finally {
    decisionBusy.value = false
  }
}

async function handleProposed(created: EndRequestView) {
  proposeOpen.value = false
  showBanner(
    session.t('people.changes.banners.proposed', {
      subject: created.subject_label,
      object: created.apartment_label,
    }),
  )
  await loadPendingRequests()
}

function mailStateBadgeClass(state: string): string {
  if (state === 'SENT') return 'bg-secondary-container text-on-secondary-container'
  if (state === 'RETRYING' || state === 'NO_ADDRESS') return 'bg-amber-100 text-amber-900'
  return 'bg-surface-container text-on-surface-variant'
}

onMounted(() => {
  window.addEventListener('keydown', handleEscape)
  void loadPendingRequests()
})

onBeforeUnmount(() => {
  window.removeEventListener('keydown', handleEscape)
  if (listController) {
    listController.abort()
    listController = null
  }
  if (bannerTimer) {
    clearTimeout(bannerTimer)
    bannerTimer = null
  }
})

watch(
  () => [session.isSignedIn, session.sessionRevision],
  () => {
    void loadPendingRequests()
  },
)
</script>

<template>
  <div class="w-full max-w-[1280px] mx-auto px-gutter py-space-lg space-y-6">
    <!-- Header -->
    <div class="flex flex-col md:flex-row md:items-end justify-between gap-4">
      <div class="space-y-1">
        <span class="font-label-md text-xs uppercase tracking-wider text-secondary font-semibold">
          {{ session.t('people.changes.kicker') }}
        </span>
        <h1 class="font-headline-xl text-2xl sm:text-3xl font-bold text-on-surface tracking-tight">
          {{ session.t('people.changes.title') }}
        </h1>
        <p class="text-sm text-on-surface-variant">
          {{ session.t('people.changes.subtitle') }}
        </p>
      </div>

      <div v-if="session.isSignedIn" class="flex flex-wrap items-center gap-2.5 shrink-0">
        <button
          type="button"
          data-testid="open-propose-btn"
          class="px-4 py-2.5 rounded-lg bg-primary text-on-primary font-label-lg text-xs font-semibold hover:opacity-95 transition-opacity inline-flex items-center gap-1.5 cursor-pointer"
          @click="proposeOpen = true"
        >
          <span class="material-symbols-outlined text-[17px]" aria-hidden="true">person_remove</span>
          <span>{{ session.t('people.changes.proposeBtn') }}</span>
        </button>
      </div>
    </div>

    <!-- Sign-in prompt if not authenticated -->
    <div
      v-if="!session.isSignedIn"
      class="rounded-xl bg-surface-container-lowest border border-surface-container p-6 shadow-xs flex flex-col sm:flex-row sm:items-center justify-between gap-4"
    >
      <p class="text-sm text-on-surface-variant">
        {{ session.t('people.signInPlaceholderDesc') }}
      </p>
      <button
        type="button"
        class="px-5 py-2.5 rounded-lg bg-primary text-on-primary font-label-lg text-sm font-semibold hover:opacity-95 transition-opacity cursor-pointer"
        @click="router.push({ name: 'login' })"
      >
        {{ session.t('auth.signInLink') }}
      </button>
    </div>

    <template v-else>
      <ErrorCard v-if="loadError" :error="loadError" @retry="loadPendingRequests" />

      <!-- Success banner -->
      <div
        v-if="bannerMessage"
        class="rounded-xl bg-secondary-container/70 text-on-secondary-container px-4 py-3 text-xs font-semibold flex items-center justify-between gap-3"
        data-testid="changes-banner"
      >
        <div class="flex items-center gap-2">
          <span class="material-symbols-outlined text-[18px]" aria-hidden="true">check_circle</span>
          <span>{{ bannerMessage }}</span>
        </div>
        <button
          type="button"
          class="text-xs underline cursor-pointer"
          @click="bannerMessage = ''"
        >
          {{ session.t('common.dismiss') }}
        </button>
      </div>

      <!-- Action error banner -->
      <div
        v-if="actionError"
        class="rounded-xl bg-error-container/30 border border-error/40 text-error px-4 py-3 text-xs font-semibold flex items-center justify-between gap-3"
        data-testid="changes-action-error"
      >
        <div class="flex items-center gap-2">
          <span class="material-symbols-outlined text-[18px]" aria-hidden="true">error</span>
          <span>{{ actionError }}</span>
        </div>
        <button
          type="button"
          class="text-xs underline cursor-pointer"
          @click="actionError = ''"
        >
          {{ session.t('common.dismiss') }}
        </button>
      </div>

      <!-- Tabs: Pending Requests & Log -->
      <div class="flex items-center gap-2 border-b border-surface-container pb-3">
        <button
          type="button"
          data-testid="changes-tab-pending"
          class="px-4 py-2 rounded-lg font-label-lg text-xs font-bold transition-colors inline-flex items-center gap-2 cursor-pointer"
          :class="
            activeTab === 'pending'
              ? 'bg-primary text-on-primary'
              : 'bg-surface-container-low text-on-surface-variant hover:text-on-surface'
          "
          @click="activeTab = 'pending'"
        >
          <span>{{ session.t('people.changes.pendingTab') }} ({{ total }})</span>
        </button>
        <button
          type="button"
          data-testid="changes-tab-log"
          class="px-4 py-2 rounded-lg font-label-lg text-xs font-bold transition-colors inline-flex items-center gap-2 cursor-pointer"
          :class="
            activeTab === 'log'
              ? 'bg-primary text-on-primary'
              : 'bg-surface-container-low text-on-surface-variant hover:text-on-surface'
          "
          @click="activeTab = 'log'"
        >
          <span>{{ session.t('people.changes.logTab') }}</span>
        </button>
      </div>

      <!-- Pending Requests List -->
      <section
        v-if="activeTab === 'pending'"
        class="rounded-xl bg-surface-container-lowest border border-surface-container shadow-xs divide-y divide-surface-container"
      >
        <div class="px-5 py-3.5 flex items-center justify-between gap-3">
          <h2 class="font-headline-md text-sm font-bold text-on-surface">
            {{ session.t('people.changes.pendingTab') }} ({{ total }})
          </h2>
          <button
            type="button"
            :disabled="loading"
            class="px-3 py-1.5 rounded-lg bg-surface-container hover:bg-surface-container-high text-on-surface text-xs font-semibold transition-colors inline-flex items-center gap-1 cursor-pointer disabled:opacity-50"
            @click="loadPendingRequests"
          >
            <span class="material-symbols-outlined text-[15px]" aria-hidden="true">refresh</span>
            <span>{{ session.t('common.retry') }}</span>
          </button>
        </div>

        <div
          v-if="loading && requests.length === 0"
          class="p-6 text-center text-xs text-on-surface-variant"
        >
          {{ session.t('common.loading') }}
        </div>

        <div
          v-else-if="!loading && requests.length === 0"
          class="p-6 text-center text-xs text-on-surface-variant"
          data-testid="changes-empty"
        >
          {{ session.t('people.changes.emptyPending') }}
        </div>

        <div
          v-for="req in requests"
          :key="req.request_id"
          class="p-5 flex flex-col lg:flex-row lg:items-center justify-between gap-4"
          :data-testid="`end-request-${req.request_id}`"
        >
          <div class="space-y-2 min-w-0">
            <div class="flex flex-wrap items-center gap-2">
              <span class="px-2 py-0.5 rounded bg-surface-container-high text-on-surface text-xs font-bold">
                {{ req.apartment_label }}
              </span>
              <span class="font-headline-md text-sm font-bold text-on-surface">
                {{ req.subject_label }}
              </span>
              <span class="px-2 py-0.5 rounded bg-amber-100 text-amber-900 text-[11px] font-semibold">
                {{ session.t(`people.changes.reasons.${req.reason_code}`) }}
              </span>
            </div>

            <div class="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-on-surface-variant">
              <span>
                {{ session.t('people.changes.proposedBy', { name: req.proposed_by }) }}
              </span>
              <span aria-hidden="true">·</span>
              <span>
                {{
                  session.t('people.changes.proposedOn', {
                    date: formatDateTime(req.proposed_at, session.lang),
                  })
                }}
              </span>
            </div>

            <!-- E-mail delivery states in words -->
            <div class="flex flex-wrap items-center gap-2 text-[11px]">
              <span
                class="px-2 py-0.5 rounded font-medium"
                :class="mailStateBadgeClass(req.mails.proposed)"
                data-testid="mail-proposed-state"
              >
                {{ session.t('people.changes.mailProposedLabel') }}:
                {{ session.t(`people.changes.mailStates.${req.mails.proposed}`) }}
              </span>
              <span
                v-if="req.mails.confirmed !== 'NOT_DUE'"
                class="px-2 py-0.5 rounded font-medium"
                :class="mailStateBadgeClass(req.mails.confirmed)"
                data-testid="mail-confirmed-state"
              >
                {{ session.t('people.changes.mailConfirmedLabel') }}:
                {{ session.t(`people.changes.mailStates.${req.mails.confirmed}`) }}
              </span>
            </div>

            <!-- Board of one hint -->
            <p
              v-if="req.self_confirmable_from"
              class="text-xs font-medium text-secondary"
              data-testid="self-confirmable-hint"
            >
              {{
                session.t('people.changes.selfConfirmFrom', {
                  date: formatShortDate(req.self_confirmable_from, session.lang),
                })
              }}
            </p>
          </div>

          <!-- Action buttons strictly matching server flags -->
          <div class="flex flex-wrap items-center gap-2 self-start lg:self-center shrink-0">
            <button
              v-if="req.can_confirm"
              type="button"
              :data-testid="`confirm-request-${req.request_id}`"
              class="px-3.5 py-1.5 rounded-lg bg-error text-on-error text-xs font-semibold hover:opacity-95 transition-opacity cursor-pointer"
              @click="openDecisionModal('confirm', req)"
            >
              {{ session.t('people.changes.confirmBtn') }}
            </button>
            <button
              v-if="req.can_reject"
              type="button"
              :data-testid="`reject-request-${req.request_id}`"
              class="px-3.5 py-1.5 rounded-lg bg-surface-container hover:bg-surface-container-high text-on-surface text-xs font-semibold transition-colors cursor-pointer"
              @click="openDecisionModal('reject', req)"
            >
              {{ session.t('people.changes.rejectBtn') }}
            </button>
            <button
              v-if="req.can_cancel"
              type="button"
              :data-testid="`cancel-request-${req.request_id}`"
              class="px-3.5 py-1.5 rounded-lg text-error hover:bg-error-container/30 text-xs font-semibold transition-colors cursor-pointer"
              @click="openDecisionModal('cancel', req)"
            >
              {{ session.t('people.changes.cancelBtn') }}
            </button>
          </div>
        </div>
      </section>

      <MembershipLogPanel
        v-else-if="activeTab === 'log'"
        @banner="showBanner"
      />
    </template>

    <!-- Propose Modal -->
    <ProposeEndRequestModal
      :open="proposeOpen"
      @close="proposeOpen = false"
      @proposed="handleProposed"
    />

    <!-- Confirm / Reject / Cancel Modal -->
    <Teleport to="body">
      <div
        v-if="pendingDecision"
        class="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/55 backdrop-blur-xs"
        role="dialog"
        aria-modal="true"
        data-testid="decision-confirm-modal"
      >
        <div class="w-full max-w-md rounded-xl bg-surface-container-lowest border border-surface-container p-6 shadow-xl space-y-4">
          <h3 class="font-headline-md text-lg font-bold text-on-surface">
            {{
              pendingDecision.action === 'confirm'
                ? session.t('people.changes.confirmDialogTitle')
                : pendingDecision.action === 'reject'
                  ? session.t('people.changes.rejectDialogTitle')
                  : session.t('people.changes.cancelDialogTitle')
            }}
          </h3>
          <p class="text-sm text-on-surface-variant leading-relaxed">
            {{
              pendingDecision.action === 'confirm'
                ? session.t('people.changes.confirmDialogDesc', {
                    subject: pendingDecision.request.subject_label,
                    object: pendingDecision.request.apartment_label,
                  })
                : pendingDecision.action === 'reject'
                  ? session.t('people.changes.rejectDialogDesc', {
                      subject: pendingDecision.request.subject_label,
                      object: pendingDecision.request.apartment_label,
                    })
                  : session.t('people.changes.cancelDialogDesc', {
                      subject: pendingDecision.request.subject_label,
                      object: pendingDecision.request.apartment_label,
                    })
            }}
          </p>
          <div class="flex items-center justify-end gap-2.5 pt-2">
            <button
              type="button"
              :disabled="decisionBusy"
              class="px-4 py-2 rounded-lg bg-surface-container hover:bg-surface-container-high text-on-surface text-xs font-semibold transition-colors cursor-pointer"
              @click="pendingDecision = null"
            >
              {{ session.t('common.cancel') }}
            </button>
            <button
              type="button"
              :disabled="decisionBusy"
              data-testid="decision-execute-btn"
              class="px-4 py-2 rounded-lg text-xs font-semibold hover:opacity-95 transition-opacity disabled:opacity-50 cursor-pointer"
              :class="
                pendingDecision.action === 'confirm'
                  ? 'bg-error text-on-error'
                  : 'bg-primary text-on-primary'
              "
              @click="executeDecision"
            >
              {{
                pendingDecision.action === 'confirm'
                  ? session.t('people.changes.confirmBtn')
                  : pendingDecision.action === 'reject'
                    ? session.t('people.changes.rejectBtn')
                    : session.t('people.changes.cancelBtn')
              }}
            </button>
          </div>
        </div>
      </div>
    </Teleport>
  </div>
</template>
