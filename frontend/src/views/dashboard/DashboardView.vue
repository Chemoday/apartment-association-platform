<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { RouterLink, useRouter } from 'vue-router'
import { asApiErrorLike } from '@/api/client.js'
import type {
  DashboardApartment,
  DashboardResponse,
  IssueSummary,
  PollSummary,
  PostView,
} from '@/api/schema.js'
import { useSessionStore } from '@/stores/session.js'
import { canAccessDocuments, canAccessIssues } from '@/router/access.js'
import { useRole } from '@/composables/useRole.js'
import { useChatState } from '@/composables/useChatState.js'
import { getMyDashboard } from '@/api/endpoints/meters.js'
import { listPosts } from '@/api/endpoints/communication.js'
import { listIssues } from '@/api/endpoints/issues.js'
import { listPolls } from '@/api/endpoints/governance.js'
import { buildDefaultEmergencyServices } from '@/mocks/emergencyServices.js'
import {
  formatCalendarDate,
  formatDate,
  formatMonthName,
  formatPeriodLabel,
} from '@/utils/dates.js'
import { isIssueOpen } from '@/utils/issues.js'
import {
  summarizeNextSubmissions,
  type NextSubmissionApartmentLike,
} from '@/utils/nextSubmission.js'
import { formatObjectLocation, objectName } from '@/utils/objectName.js'
import DashboardSetupCard from './components/DashboardSetupCard.vue'
import DashboardBuildingCard from './components/DashboardBuildingCard.vue'
import DashboardNoticeItem from './components/DashboardNoticeItem.vue'
import DashboardEmergencyServices from './components/DashboardEmergencyServices.vue'
import BaseSkeleton from '@/components/base/BaseSkeleton.vue'
import ErrorCard from '@/components/domain/ErrorCard.vue'

const router = useRouter()
const session = useSessionStore()
const {
  greetingName,
  isChairman,
  canViewMatrix,
  canManageMaintenance,
} = useRole()
const { canShowChat, recentCount, recentMinutes } = useChatState()

const dashboardData = ref<DashboardResponse | null>(null)
const officialNotices = ref<PostView[]>([])
const openIssues = ref<IssueSummary[]>([])
const openPolls = ref<PollSummary[]>([])
const pendingVotePolls = ref<PollSummary[]>([])
const loading = ref(true)
const loadError = ref<unknown>(null)

const canShowIssues = computed(() => canAccessIssues(session))
const canShowDocuments = computed(() => canAccessDocuments(session))
const demoEmergencyServices = computed(() =>
  session.isDemoMode ? buildDefaultEmergencyServices(session.t) : [],
)

let loadSeq = 0
let loadCtrl: AbortController | null = null
let isUnmounted = false

function abortInFlight() {
  if (loadCtrl) {
    try {
      loadCtrl.abort()
    } catch {
      /* ignore */
    }
    loadCtrl = null
  }
}

onBeforeUnmount(() => {
  isUnmounted = true
  abortInFlight()
})

function unwrapArray<T>(value: unknown, key: string): T[] {
  if (Array.isArray(value)) return value as T[]
  if (value && typeof value === 'object' && key in value) {
    const nested = (value as Record<string, unknown>)[key]
    if (Array.isArray(nested)) return nested as T[]
  }
  return []
}

function isAbortErr(err: unknown, signal?: AbortSignal): boolean {
  if (signal?.aborted) return true
  const apiErr = asApiErrorLike(err)
  return apiErr.name === 'AbortError' || apiErr.errorCode === 'REQUEST_ABORTED'
}

async function loadScreenData() {
  if (!session.actingUserId || isUnmounted) {
    abortInFlight()
    loadSeq += 1
    loading.value = false
    loadError.value = null
    return
  }
  const seq = ++loadSeq
  const startUser = session.actingUserId
  const startRev = session.sessionRevision
  abortInFlight()
  const ctrl = new AbortController()
  loadCtrl = ctrl

  loading.value = true
  loadError.value = null

  try {
    const [dashRes, noticesRes, issuesRes, pollsRes] = await Promise.all([
      getMyDashboard(null, { signal: ctrl.signal }),
      listPosts({ post_type: 'OFFICIAL_NOTICE', limit: 5 }, { signal: ctrl.signal }).catch(
        (err) => {
          if (isAbortErr(err, ctrl.signal)) throw err
          return [] as PostView[]
        },
      ),
      canAccessIssues(session)
        ? listIssues({ signal: ctrl.signal }).catch((err) => {
            if (isAbortErr(err, ctrl.signal)) throw err
            return [] as IssueSummary[]
          })
        : Promise.resolve([] as IssueSummary[]),
      listPolls({ signal: ctrl.signal }).catch((err) => {
        if (isAbortErr(err, ctrl.signal)) throw err
        return [] as PollSummary[]
      }),
    ])

    if (
      isUnmounted ||
      seq !== loadSeq ||
      session.actingUserId !== startUser ||
      session.sessionRevision !== startRev
    ) {
      return
    }

    dashboardData.value = dashRes
    officialNotices.value = Array.isArray(noticesRes) ? noticesRes.slice(0, 3) : []

    const rawIssues = unwrapArray<IssueSummary>(issuesRes, 'issues')
    openIssues.value = rawIssues.filter((i) => isIssueOpen(i.status))

    const rawPolls = unwrapArray<PollSummary>(pollsRes, 'polls')
    openPolls.value = rawPolls.filter((p) => p.status === 'OPEN')
    pendingVotePolls.value = openPolls.value.filter((p) => p.can_answer && !p.answered)
  } catch (err) {
    if (
      isUnmounted ||
      seq !== loadSeq ||
      session.actingUserId !== startUser ||
      session.sessionRevision !== startRev ||
      isAbortErr(err, ctrl.signal)
    ) {
      return
    }
    loadError.value = err
  } finally {
    if (!isUnmounted && seq === loadSeq) {
      loading.value = false
      if (loadCtrl === ctrl) loadCtrl = null
    }
  }
}

onMounted(loadScreenData)

watch(
  () => [session.actingUserId, session.sessionRevision],
  () => {
    dashboardData.value = null
    officialNotices.value = []
    openIssues.value = []
    openPolls.value = []
    pendingVotePolls.value = []
    loadError.value = null
    loadScreenData()
  },
)

const apartments = computed<DashboardApartment[]>(() => dashboardData.value?.apartments || [])
const period = computed(() => dashboardData.value?.period || null)

const submissionSummary = computed(() =>
  summarizeNextSubmissions(apartments.value as unknown as NextSubmissionApartmentLike[]),
)

const allMetersSubmitted = computed<boolean>(() => {
  if (!apartments.value.length || !submissionSummary.value.total) return false
  return submissionSummary.value.allSubmitted
})

// Submission CTA and "open until" headline only apply when caller has submit permission AND an active submission window
const hasSubmittableMeters = computed<boolean>(() =>
  apartments.value.some(
    (apt) => apt.can_submit_readings && (apt.meters || []).some((m) => m.next_submission !== null),
  ),
)

const targetPeriodCode = computed<string | null>(
  () => submissionSummary.value.activePeriodCode || period.value?.period_code || null,
)

const periodLabel = computed<string>(() =>
  targetPeriodCode.value ? formatPeriodLabel(targetPeriodCode.value, session.lang) : '',
)

const activeMonthLabel = computed<string>(() =>
  targetPeriodCode.value
    ? formatMonthName(targetPeriodCode.value, session.lang, { capitalize: false })
    : periodLabel.value,
)

const activeDueDateRaw = computed<string | null>(() => {
  for (const apt of apartments.value) {
    for (const meter of apt.meters || []) {
      if (meter.next_submission?.due_date && meter.next_submission.reading === null) {
        return meter.next_submission.due_date
      }
    }
  }
  return period.value?.due_date || null
})

const formattedDueDate = computed<string>(() => {
  if (!activeDueDateRaw.value) return ''
  const out = formatCalendarDate(activeDueDateRaw.value, session.lang)
  return out === '-' ? '' : out
})

const mastheadHeadline = computed<string>(() => {
  const month = activeMonthLabel.value || periodLabel.value
  if (apartments.value.length > 0 && submissionSummary.value.total > 0) {
    if (allMetersSubmitted.value) {
      return session.t('dashboard.editorial.headlineCalm', { month })
    }
    if (hasSubmittableMeters.value) {
      if (formattedDueDate.value) {
        return session.t('dashboard.editorial.headlineDueWithDate', {
          month,
          date: formattedDueDate.value,
        })
      }
      return session.t('dashboard.editorial.headlineDue', { month })
    }
    return session.t('dashboard.editorial.headlineReadOnlyOrClosed', { month })
  }
  if (canViewMatrix.value && apartments.value.length === 0) {
    return session.t('dashboard.editorial.headlineStaff', {
      building: session.buildingName || session.t('dashboard.portalBadge'),
    })
  }
  return session.t('dashboard.editorial.headlineCalmNoMeters')
})

const activeMembership = computed(() => session.activeMembership)

const activeApartmentMetrics = computed(() => {
  const aptId = activeMembership.value?.apartment_id
  const targetApt =
    (aptId ? apartments.value.find((a) => a.apartment_id === aptId) : null) ||
    apartments.value[0] ||
    null
  if (!targetApt) {
    return {
      total: 0,
      reported: 0,
      allSubmitted: false,
      canSubmit: false,
      hasOpenSubmission: false,
    }
  }
  const summary = summarizeNextSubmissions([targetApt as unknown as NextSubmissionApartmentLike])
  const hasOpenSubmission = (targetApt.meters || []).some((m) => m.next_submission !== null)
  return {
    total: summary.total,
    reported: summary.reported,
    allSubmitted: summary.allSubmitted,
    canSubmit: Boolean(targetApt.can_submit_readings),
    hasOpenSubmission,
  }
})

const hasAnsweredOpenPoll = computed<boolean>(() => openPolls.value.some((p) => Boolean(p.answered)))
const visibleAgendaPolls = computed(() => openPolls.value.slice(0, 3))
const visibleAgendaIssues = computed(() =>
  canShowIssues.value ? openIssues.value.slice(0, 3) : [],
)
const hasAnyAgendaContent = computed(
  () =>
    visibleAgendaPolls.value.length > 0 ||
    officialNotices.value.length > 0 ||
    visibleAgendaIssues.value.length > 0,
)
</script>

<template>
  <div class="w-full max-w-[1220px] mx-auto px-gutter py-space-lg">
    <!-- Building Setup Entry Card (signed-in Chairman only, while setup is OPEN, #076) -->
    <DashboardSetupCard />

    <!-- Editorial Masthead (Concept 2: Morning Newspaper) -->
    <header
      data-testid="dashboard-editorial-masthead"
      class="border-b border-outline-variant/50 pb-space-lg mb-space-lg flex flex-col md:flex-row md:items-end justify-between gap-space-md"
    >
      <div class="min-w-0 max-w-2xl space-y-1.5">
        <p class="font-label-md text-[11px] uppercase tracking-wider text-on-surface-variant font-bold">
          {{ session.buildingName || session.t('dashboard.portalBadge') }}
          <template v-if="periodLabel"> · {{ periodLabel }}</template>
          <template v-if="activeMembership">
            · {{ objectName(activeMembership.apartment_kind, activeMembership.apartment_number, session.t) }}
          </template>
        </p>

        <h1
          data-testid="dashboard-masthead-headline"
          class="font-serif font-semibold text-2xl sm:text-3xl text-on-surface tracking-tight leading-snug"
        >
          {{ mastheadHeadline }}
        </h1>

        <p class="text-xs text-on-surface-variant flex flex-wrap items-center gap-x-2 gap-y-1">
          <span>{{ session.t('dashboard.greeting', { name: greetingName }) }}</span>
          <template v-if="session.knownBuildingApartmentsCount !== null">
            <span aria-hidden="true">·</span>
            <span>
              {{ session.knownBuildingApartmentsCount }} {{ session.t('dashboard.apartmentsLabel') }}
              <template v-if="session.buildingEntrancesCount">
                ({{ session.buildingEntrancesCount }} {{ session.t('dashboard.entrancesLabel') }})
              </template>
            </span>
          </template>
        </p>
      </div>

      <div class="flex flex-wrap items-center gap-2 shrink-0">
        <template v-if="apartments.length > 0 && submissionSummary.total > 0">
          <template v-if="allMetersSubmitted">
            <span
              data-testid="dashboard-calm-badge"
              class="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-full bg-primary-fixed text-on-primary-fixed border border-primary/20 text-xs font-semibold"
            >
              <span class="material-symbols-outlined text-[16px]" aria-hidden="true">check_circle</span>
              <span>{{ session.t('dashboard.editorial.allSubmittedBadge') }}</span>
            </span>
            <button
              type="button"
              data-testid="dashboard-masthead-readings-btn"
              class="px-4 py-2 rounded-[var(--radius-control)] border border-outline-variant/60 bg-surface-container-lowest hover:bg-surface-container text-xs font-semibold text-on-surface transition-colors cursor-pointer inline-flex items-center gap-1.5"
              @click="router.push('/readings')"
            >
              <span>{{ session.t('dashboard.viewReadings') }}</span>
              <span class="material-symbols-outlined text-[15px]" aria-hidden="true">arrow_forward</span>
            </button>
          </template>
          <button
            v-else-if="hasSubmittableMeters"
            type="button"
            data-testid="dashboard-masthead-readings-btn"
            class="px-5 py-2.5 rounded-[var(--radius-control)] bg-primary text-on-primary hover:bg-primary-container text-xs font-semibold transition-colors shadow-xs cursor-pointer inline-flex items-center gap-1.5"
            @click="router.push('/readings')"
          >
            <span>{{ session.t('dashboard.editorial.submitReadingsCta') }}</span>
            <span class="material-symbols-outlined text-[16px]" aria-hidden="true">arrow_forward</span>
          </button>
          <button
            v-else
            type="button"
            data-testid="dashboard-masthead-readings-btn"
            class="px-4 py-2 rounded-[var(--radius-control)] border border-outline-variant/60 bg-surface-container-lowest hover:bg-surface-container text-xs font-semibold text-on-surface transition-colors cursor-pointer inline-flex items-center gap-1.5"
            @click="router.push('/readings')"
          >
            <span>{{ session.t('dashboard.viewReadings') }}</span>
            <span class="material-symbols-outlined text-[15px]" aria-hidden="true">arrow_forward</span>
          </button>
        </template>

        <button
          v-else-if="canViewMatrix"
          type="button"
          data-testid="dashboard-masthead-matrix-btn"
          class="px-5 py-2.5 rounded-[var(--radius-control)] bg-primary text-on-primary hover:bg-primary-container text-xs font-semibold transition-colors shadow-xs cursor-pointer inline-flex items-center gap-1.5"
          @click="router.push('/accounting')"
        >
          <span>{{ session.t('dashboard.openReadingsMatrix') }}</span>
          <span class="material-symbols-outlined text-[16px]" aria-hidden="true">arrow_forward</span>
        </button>
      </div>
    </header>

    <ErrorCard v-if="loadError" :error="loadError" class="mb-space-lg" @retry="loadScreenData" />

    <div v-else-if="loading" class="mb-space-lg">
      <BaseSkeleton :lines="6" />
    </div>

    <div v-else class="grid grid-cols-1 lg:grid-cols-12 gap-space-lg items-start">
      <!-- LEFT MAIN COLUMN: Editorial Agenda, Polls, Notices & Building Passport (7 cols) -->
      <div class="lg:col-span-7 flex flex-col gap-space-lg min-w-0">
        <section class="flex flex-col gap-space-sm">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <h2 class="font-label-md text-[11px] uppercase tracking-wider text-on-surface-variant font-bold">
              {{ session.t('dashboard.editorial.agendaHeading') }}
            </h2>
            <div class="flex items-center gap-3 text-xs font-semibold">
              <RouterLink
                v-if="canShowDocuments"
                data-testid="dashboard-agenda-documents-link"
                to="/documents"
                class="text-primary hover:underline"
              >
                {{ session.t('dashboard.editorial.allDocumentsLink') }}
              </RouterLink>
              <RouterLink to="/forum" class="text-primary hover:underline">
                {{ session.t('dashboard.viewAllForum') }}
              </RouterLink>
            </div>
          </div>

          <div
            data-testid="dashboard-editorial-feed"
            class="bg-surface-container-lowest rounded-[var(--radius-card)] border border-outline-variant/45 shadow-card px-space-lg py-space-md divide-y divide-outline-variant/40"
          >
            <!-- Open Polls integrated calmly into editorial agenda -->
            <article
              v-for="poll in visibleAgendaPolls"
              :key="`poll-${poll.id}`"
              :data-testid="`dashboard-agenda-poll-${poll.id}`"
              class="py-space-md first:pt-1 last:pb-1 space-y-1.5"
            >
              <div class="flex flex-wrap items-center justify-between gap-2 text-xs">
                <div class="flex flex-wrap items-center gap-2 text-on-surface-variant">
                  <span class="font-semibold text-primary">
                    {{ session.t('dashboard.editorial.pollKicker') }}
                  </span>
                  <template v-if="poll.closes_at">
                    <span aria-hidden="true">·</span>
                    <span>
                      {{ session.t('dashboard.editorial.pollUntil', { date: formatDate(poll.closes_at, session.lang) }) }}
                    </span>
                  </template>
                </div>
                <span
                  v-if="poll.can_answer && !poll.answered"
                  class="px-2 py-0.5 rounded-full bg-[var(--color-warning-container)] text-[var(--color-on-warning-container)] text-[11px] font-bold"
                >
                  {{ session.t('polls.pleaseAnswerBadge') }}
                </span>
                <span
                  v-else-if="poll.answered"
                  class="px-2 py-0.5 rounded-full bg-primary-fixed text-on-primary-fixed text-[11px] font-semibold"
                >
                  {{ session.t('dashboard.editorial.pollAnsweredShort') }}
                </span>
                <span
                  v-else
                  class="px-2 py-0.5 rounded-full bg-surface-container text-on-surface-variant text-[11px] font-semibold"
                >
                  {{ session.t('dashboard.editorial.pollViewOnlyBadge') }}
                </span>
              </div>

              <h3 class="text-base sm:text-lg font-bold text-on-surface leading-snug">
                <button
                  type="button"
                  class="text-left hover:text-primary transition-colors cursor-pointer"
                  @click="router.push({ name: 'poll-detail', params: { pollId: poll.id } })"
                >
                  {{ poll.title }}
                </button>
              </h3>

              <div class="flex flex-wrap items-center justify-between gap-2 pt-0.5">
                <p class="text-xs text-on-surface-variant">
                  <template v-if="poll.can_answer && !poll.answered">
                    {{ session.t('dashboard.editorial.pollActionNeeded') }}
                  </template>
                  <template v-else-if="poll.answered">
                    {{ session.t('dashboard.editorial.pollVotedDesc') }}
                  </template>
                  <template v-else>
                    {{ session.t('dashboard.editorial.pollViewOnlyDesc') }}
                  </template>
                </p>
                <button
                  type="button"
                  class="inline-flex items-center gap-1 text-xs font-semibold text-primary hover:underline cursor-pointer"
                  @click="router.push({ name: 'poll-detail', params: { pollId: poll.id } })"
                >
                  <span>{{ session.t('polls.openPollLink') }}</span>
                  <span class="material-symbols-outlined text-[14px]" aria-hidden="true">arrow_forward</span>
                </button>
              </div>
            </article>

            <!-- Official Notices -->
            <DashboardNoticeItem
              v-for="notice in officialNotices"
              :key="`notice-${notice.id}`"
              :notice="notice"
            />

            <!-- Active Issues (only rendered when access granted and count > 0) -->
            <div
              v-if="visibleAgendaIssues.length > 0"
              data-testid="dashboard-agenda-issues"
              class="py-space-md first:pt-1 last:pb-1 space-y-2"
            >
              <div class="flex items-center justify-between gap-2">
                <span class="text-xs font-semibold text-on-surface-variant">
                  {{ session.t('dashboard.editorial.activeIssuesHeading', { count: openIssues.length }) }}
                </span>
                <RouterLink
                  to="/issues"
                  class="text-xs font-semibold text-primary hover:underline"
                >
                  {{ session.t('dashboard.summary.viewIssues') }} →
                </RouterLink>
              </div>

              <div class="space-y-1.5">
                <button
                  v-for="iss in visibleAgendaIssues"
                  :key="iss.id"
                  type="button"
                  class="w-full px-3 py-2 rounded-[var(--radius-control)] bg-surface-container-low/70 hover:bg-surface-container text-left transition-colors flex items-center justify-between gap-2 cursor-pointer"
                  @click="router.push({ name: 'issue-detail', params: { issueId: iss.id } })"
                >
                  <div class="min-w-0">
                    <p class="text-xs font-semibold text-on-surface truncate">{{ iss.title }}</p>
                    <p class="text-[11px] text-on-surface-variant">
                      {{ session.t(`issues.categories.${iss.category}`) }} · {{ session.t(`issues.statuses.${iss.status}`) }}
                    </p>
                  </div>
                  <span class="material-symbols-outlined text-[16px] text-on-surface-variant shrink-0" aria-hidden="true">
                    chevron_right
                  </span>
                </button>
              </div>
            </div>

            <!-- Quiet Empty State -->
            <p
              v-if="!hasAnyAgendaContent"
              data-testid="dashboard-editorial-empty"
              class="py-space-lg text-sm text-on-surface-variant"
            >
              {{ session.t('dashboard.editorial.emptyAgenda') }}
            </p>
          </div>
        </section>

        <!-- Public Register Building Passport Entry Card (#034; visible when registry_facts accepted) -->
        <DashboardBuildingCard />
      </div>

      <!-- RIGHT SIDEBAR COLUMN: Apartment Summary + Emergency Services + Quick Navigation (5 cols) -->
      <aside class="lg:col-span-5 flex flex-col gap-space-lg min-w-0">
        <!-- Personal Unit Summary Card (Variant 2 Right Card) -->
        <section
          v-if="activeMembership"
          data-testid="dashboard-summary-card"
          class="bg-surface-container-lowest rounded-[var(--radius-card)] border border-outline-variant/45 shadow-card p-space-lg space-y-3"
        >
          <div class="flex flex-wrap items-start justify-between gap-2 pb-2 border-b border-outline-variant/35">
            <div class="min-w-0">
              <span class="font-label-md text-[11px] uppercase tracking-wider text-on-surface-variant font-bold block">
                {{ objectName(activeMembership.apartment_kind, activeMembership.apartment_number, session.t) }}
              </span>
              <span
                v-if="formatObjectLocation(activeMembership, session.t)"
                class="text-xs text-on-surface-variant"
              >
                {{ formatObjectLocation(activeMembership, session.t) }}
              </span>
            </div>
            <span class="px-2.5 py-0.5 rounded-full bg-surface-container text-on-surface text-[11px] font-semibold shrink-0">
              {{
                ['OWNER', 'TENANT', 'RESIDENT'].includes(activeMembership.relation_type)
                  ? session.t(`apartments.relation.${activeMembership.relation_type}`)
                  : activeMembership.relation_type
              }}
            </span>
          </div>

          <!-- Multi-object quick switch pills -->
          <div v-if="session.memberships.length > 1" class="flex flex-wrap gap-1.5 pb-1">
            <button
              v-for="m in session.memberships"
              :key="m.membership_id"
              type="button"
              :aria-pressed="m.apartment_id === activeMembership.apartment_id"
              class="px-2.5 py-1 rounded-full text-[11px] font-semibold border transition-colors cursor-pointer"
              :class="
                m.apartment_id === activeMembership.apartment_id
                  ? 'bg-primary text-on-primary border-primary'
                  : 'bg-surface-container-low text-on-surface-variant border-outline-variant/50 hover:text-on-surface'
              "
              @click="session.selectApartment(m.apartment_id)"
            >
              {{ objectName(m.apartment_kind, m.apartment_number, session.t) }}
            </button>
          </div>

          <div class="space-y-2.5 text-sm">
            <div class="flex items-center justify-between gap-2">
              <span class="text-on-surface-variant">{{ session.t('dashboard.editorial.metersLabel') }}</span>
              <RouterLink
                to="/readings"
                class="font-semibold hover:underline"
                :class="
                  activeApartmentMetrics.total > 0 &&
                  !activeApartmentMetrics.allSubmitted &&
                  activeApartmentMetrics.canSubmit &&
                  activeApartmentMetrics.hasOpenSubmission
                    ? 'text-[var(--color-warning)]'
                    : 'text-primary'
                "
              >
                <template v-if="activeApartmentMetrics.total === 0">
                  {{ session.t('dashboard.summary.noMetersForObject') }}
                </template>
                <template v-else-if="activeApartmentMetrics.allSubmitted">
                  {{ session.t('dashboard.editorial.metersAccepted') }}
                </template>
                <template v-else-if="!activeApartmentMetrics.canSubmit">
                  {{ session.t('dashboard.readOnly') }}
                </template>
                <template v-else-if="activeApartmentMetrics.hasOpenSubmission">
                  {{
                    session.t('dashboard.editorial.metersPendingRatio', {
                      reported: activeApartmentMetrics.reported,
                      total: activeApartmentMetrics.total,
                    })
                  }}
                </template>
                <template v-else>
                  {{ session.t('dashboard.viewReadings') }}
                </template>
              </RouterLink>
            </div>

            <div class="flex items-center justify-between gap-2">
              <span class="text-on-surface-variant">{{ session.t('dashboard.editorial.pollsLabel') }}</span>
              <RouterLink
                to="/polls"
                class="font-semibold hover:underline"
                :class="pendingVotePolls.length > 0 ? 'text-[var(--color-warning)]' : 'text-on-surface'"
              >
                <template v-if="pendingVotePolls.length > 0">
                  {{ session.t('dashboard.editorial.pollsPendingCount', { count: pendingVotePolls.length }) }}
                </template>
                <template v-else-if="hasAnsweredOpenPoll">
                  {{ session.t('dashboard.editorial.pollsVotedOrOpen') }}
                </template>
                <template v-else-if="openPolls.length > 0">
                  {{ session.t('dashboard.editorial.pollsOpenViewOnlyCount', { count: openPolls.length }) }}
                </template>
                <template v-else>
                  {{ session.t('dashboard.editorial.pollsNone') }}
                </template>
              </RouterLink>
            </div>

            <div v-if="formattedDueDate && hasSubmittableMeters" class="flex items-center justify-between gap-2">
              <span class="text-on-surface-variant">{{ session.t('dashboard.editorial.nextDateLabel') }}</span>
              <span class="font-semibold text-on-surface text-right">
                {{ session.t('dashboard.editorial.deadlineValue', { date: formattedDueDate }) }}
              </span>
            </div>
          </div>
        </section>

        <!-- Staff Operational Summary Card (for Board/Chairman/Accountant without personal apartment) -->
        <section
          v-else-if="canViewMatrix"
          data-testid="dashboard-staff-summary-card"
          class="bg-surface-container-lowest rounded-[var(--radius-card)] border border-outline-variant/45 shadow-card p-space-lg space-y-3"
        >
          <div class="pb-2 border-b border-outline-variant/35">
            <span class="font-label-md text-[11px] uppercase tracking-wider text-on-surface-variant font-bold block">
              {{ session.t('dashboard.editorial.staffSummaryTitle') }}
            </span>
          </div>

          <div class="space-y-2 text-sm">
            <div class="flex items-center justify-between gap-2">
              <span class="text-on-surface-variant">{{ session.t('dashboard.summary.activePeriod') }}</span>
              <RouterLink to="/accounting" class="font-semibold text-primary hover:underline">
                {{ periodLabel || '—' }}
              </RouterLink>
            </div>
            <div v-if="formattedDueDate" class="flex items-center justify-between gap-2">
              <span class="text-on-surface-variant">{{ session.t('dashboard.editorial.nextDateLabel') }}</span>
              <span class="font-semibold text-on-surface">
                {{ session.t('dashboard.editorial.deadlineValue', { date: formattedDueDate }) }}
              </span>
            </div>
            <div v-if="canShowIssues" class="flex items-center justify-between gap-2">
              <span class="text-on-surface-variant">{{ session.t('nav.issues') }}</span>
              <RouterLink to="/issues" class="font-semibold text-on-surface hover:underline">
                {{ openIssues.length }}
              </RouterLink>
            </div>
            <div class="flex items-center justify-between gap-2">
              <span class="text-on-surface-variant">{{ session.t('nav.polls') }}</span>
              <RouterLink to="/polls" class="font-semibold text-on-surface hover:underline">
                {{ openPolls.length }}
              </RouterLink>
            </div>
          </div>
        </section>

        <!-- Standalone Emergency & Duty Services Block (Concept 6 integrated into Variant 2) -->
        <DashboardEmergencyServices
          :services="demoEmergencyServices"
          :is-placeholder="session.isDemoMode"
          :can-manage="isChairman"
          :show-report-issue="canShowIssues"
        />

        <!-- Calm Navigation Action List (Concept 2 right-column buttons) -->
        <nav
          :aria-label="session.t('dashboard.editorial.quickLinksAria')"
          class="flex flex-col gap-2"
        >
          <button
            type="button"
            data-testid="dashboard-nav-forum"
            class="w-full px-space-md py-2.5 rounded-[var(--radius-control)] border border-outline-variant/55 bg-surface-container-lowest hover:bg-surface-container text-xs font-semibold text-on-surface transition-colors flex items-center justify-between gap-2 cursor-pointer"
            @click="router.push('/forum')"
          >
            <span>{{ session.t('dashboard.editorial.openForumBtn') }}</span>
            <span class="material-symbols-outlined text-[16px] text-on-surface-variant" aria-hidden="true">arrow_forward</span>
          </button>

          <button
            v-if="canShowChat"
            type="button"
            data-testid="dashboard-nav-chat"
            class="w-full px-space-md py-2.5 rounded-[var(--radius-control)] border border-outline-variant/55 bg-surface-container-lowest hover:bg-surface-container text-xs font-semibold text-on-surface transition-colors flex items-center justify-between gap-2 cursor-pointer"
            @click="router.push('/chat')"
          >
            <span class="flex items-center gap-2">
              <span
                class="w-2 h-2 rounded-full shrink-0"
                :class="recentCount > 0 ? 'bg-secondary' : 'bg-outline-variant'"
                aria-hidden="true"
              />
              <span>
                {{
                  recentCount > 0
                    ? session.t('chat.dashboardActiveLine', { count: recentCount, minutes: recentMinutes })
                    : session.t('chat.openChatBtn')
                }}
              </span>
            </span>
            <span class="material-symbols-outlined text-[16px] text-on-surface-variant" aria-hidden="true">arrow_forward</span>
          </button>

          <button
            v-if="canManageMaintenance"
            type="button"
            data-testid="dashboard-nav-maintenance"
            class="w-full px-space-md py-2.5 rounded-[var(--radius-control)] border border-outline-variant/55 bg-surface-container-lowest hover:bg-surface-container text-xs font-semibold text-on-surface transition-colors flex items-center justify-between gap-2 cursor-pointer"
            @click="router.push('/maintenance')"
          >
            <span>{{ session.t('nav.maintenance') }}</span>
            <span class="material-symbols-outlined text-[16px] text-on-surface-variant" aria-hidden="true">arrow_forward</span>
          </button>
        </nav>
      </aside>
    </div>
  </div>
</template>
