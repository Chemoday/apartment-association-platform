<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue'
import { useRouter } from 'vue-router'
import { asApiErrorLike } from '@/api/client.js'
import type { DisplayMode, Locale, MembershipView, OwnEndReason } from '@/api/schema.js'
import { endOwnMembership, passwordLogin, requestMagicLink } from '@/api/endpoints/auth.js'
import { isEmptiedAccount } from '@/router/access.js'
import { useSessionStore } from '@/stores/session.js'
import { useRole } from '@/composables/useRole.js'
import { localizeError } from '@/locales/index.js'
import { formatShortDate } from '@/utils/dates.js'
import {
  formatBadgeObjectToken,
  formatObjectLocation,
  objectName,
  objectShortName,
} from '@/utils/objectName.js'
import BaseModal from '@/components/base/BaseModal.vue'
import ErrorCard from '@/components/domain/ErrorCard.vue'
import SettingsShellTabs from './components/SettingsShellTabs.vue'
import ProfileResidentsCard from './components/ProfileResidentsCard.vue'

const router = useRouter()
const session = useSessionStore()
const {
  buildingRole,
  canViewMatrix,
  canManagePeriods,
  canPublishOfficial,
  greetingName,
} = useRole()

const privacySavingId = ref('')
const privacySavedId = ref('')
const privacyError = ref<unknown>(null)

const localeSaving = ref(false)
const localeSaved = ref(false)
const localeError = ref('')

const memberships = computed(() => session.memberships || [])
const activeMembership = computed(() => session.activeMembership)
const emptiedAccount = computed(() => isEmptiedAccount(session))

const ownedMemberships = computed(() =>
  memberships.value.filter((m) => m.relation_type === 'OWNER'),
)

// E16 #079: "I no longer have this object" (own end + step-up re-authentication)
const OWN_END_REASONS: readonly OwnEndReason[] = ['SALE', 'REPRESENTATIVE_CHANGE', 'OTHER']
const ownEndTarget = ref<MembershipView | null>(null)
const ownEndReason = ref<OwnEndReason>('SALE')
const ownEndBusy = ref(false)
const ownEndError = ref('')
const ownEndBanner = ref('')
const ownEndNeedsReauth = ref(false)
const reauthEmail = ref('')
const reauthPassword = ref('')
const reauthLinkSent = ref(false)

const ownEndWillCloseAccount = computed(
  () => memberships.value.length <= 1 && buildingRole.value === 'USER',
)

function openOwnEndModal(membership: MembershipView) {
  ownEndTarget.value = membership
  ownEndReason.value = 'SALE'
  ownEndError.value = ''
  ownEndNeedsReauth.value = false
  reauthEmail.value = ''
  reauthPassword.value = ''
  reauthLinkSent.value = false
}

function closeOwnEndModal() {
  if (ownEndBusy.value) return
  ownEndTarget.value = null
  ownEndNeedsReauth.value = false
  reauthPassword.value = ''
}

async function performOwnEnd(membership: MembershipView) {
  const res = await endOwnMembership(membership.membership_id, ownEndReason.value)
  const objLabel = objectName(membership.apartment_kind, membership.apartment_number, session.t)
  ownEndTarget.value = null
  ownEndNeedsReauth.value = false
  reauthPassword.value = ''
  if (res?.account_closed) {
    await session.signOut()
    await router.replace({ name: 'login' })
    return
  }
  ownEndBanner.value = session.t('profile.ownEnd.successBanner', { object: objLabel })
  await session.loadMe()
}

async function submitOwnEnd() {
  if (!ownEndTarget.value || ownEndBusy.value) return
  const target = ownEndTarget.value
  ownEndBusy.value = true
  ownEndError.value = ''
  try {
    await performOwnEnd(target)
  } catch (err: unknown) {
    const apiErr = asApiErrorLike(err)
    const code = apiErr.errorCode || apiErr.payload?.error_code
    if (apiErr.status === 403 && code === 'REAUTHENTICATION_REQUIRED') {
      ownEndNeedsReauth.value = true
      ownEndError.value = ''
    } else {
      ownEndError.value = localizeError(apiErr)
    }
  } finally {
    ownEndBusy.value = false
  }
}

async function submitReauthAndEnd() {
  if (!ownEndTarget.value || ownEndBusy.value) return
  const trimmedEmail = reauthEmail.value.trim()
  if (!trimmedEmail || !reauthPassword.value) {
    ownEndError.value = session.t('auth.login.invalidEmail')
    return
  }
  const target = ownEndTarget.value
  ownEndBusy.value = true
  ownEndError.value = ''
  try {
    const sessionResp = await passwordLogin({
      email: trimmedEmail,
      password: reauthPassword.value,
    })
    reauthPassword.value = ''
    await session.completeSignIn(sessionResp)
    await performOwnEnd(target)
  } catch (err: unknown) {
    ownEndError.value = localizeError(asApiErrorLike(err))
  } finally {
    ownEndBusy.value = false
  }
}

async function sendReauthMagicLink() {
  const trimmedEmail = reauthEmail.value.trim()
  if (!trimmedEmail || !trimmedEmail.includes('@') || ownEndBusy.value) {
    ownEndError.value = session.t('auth.login.invalidEmail')
    return
  }
  ownEndBusy.value = true
  ownEndError.value = ''
  try {
    await requestMagicLink(trimmedEmail)
    reauthLinkSent.value = true
  } catch (err: unknown) {
    ownEndError.value = localizeError(asApiErrorLike(err))
  } finally {
    ownEndBusy.value = false
  }
}

let privacyTimerId: ReturnType<typeof setTimeout> | null = null
let localeTimerId: ReturnType<typeof setTimeout> | null = null

onBeforeUnmount(() => {
  if (privacyTimerId !== null) {
    clearTimeout(privacyTimerId)
    privacyTimerId = null
  }
  if (localeTimerId !== null) {
    clearTimeout(localeTimerId)
    localeTimerId = null
  }
})

const privacyModes: DisplayMode[] = ['APARTMENT_ONLY', 'INITIALS', 'FULL_NAME']

const uiLanguageLabels: Record<string, string> = {
  en: 'English (EN)',
  et: 'Eesti (ET)',
  ru: 'Русский (RU)',
}

function localizedRelationLabel(rel: string | null | undefined): string {
  if (!rel) return ''
  const key = `apartments.relation.${rel}`
  const translated = session.t(key)
  return translated && translated !== key ? translated : rel
}

function objectBadgeText(membership: MembershipView | null | undefined): string {
  if (!membership) return ''
  if ((membership.apartment_kind || 'APARTMENT') === 'APARTMENT') {
    return membership.apartment_number
  }
  return formatBadgeObjectToken(membership.apartment_kind, membership.apartment_number)
}

function computeInitialsFromName(name: string): string {
  const parts = String(name || '')
    .trim()
    .split(/\s+/)
    .filter(Boolean)
  if (!parts.length) return ''
  return parts.map((p) => `${p[0].toUpperCase()}.`).join(' ')
}

function getSimulatedBadgePreview(
  membership: MembershipView | null | undefined,
  mode: DisplayMode,
): string {
  if (!membership) return ''
  const aptPrefix = session.t('profile.privacy.previewApartmentTokenFallback')
  const token = formatBadgeObjectToken(
    membership.apartment_kind,
    membership.apartment_number,
    aptPrefix,
  )
  if (membership.privacy_display_mode === mode && membership.preview_badge?.display_label) {
    return membership.preview_badge.display_label
  }
  if (mode === 'APARTMENT_ONLY') {
    return token
  }
  const realLabel = String(greetingName.value || '').trim()
  if (mode === 'INITIALS') {
    const initials = computeInitialsFromName(realLabel) || session.t('profile.privacy.previewInitialsFallback')
    return `${initials} (${token})`
  }
  const fullName = realLabel || session.t('profile.privacy.previewResidentFallback')
  return `${fullName} (${token})`
}

async function handleManageObjectMeters(membership: MembershipView) {
  await session.selectApartment(membership.apartment_id)
  await router.push('/readings')
}

async function handleSelectPrivacyMode(
  membership: MembershipView | null | undefined,
  mode: DisplayMode,
) {
  if (!membership || privacySavingId.value || membership.privacy_display_mode === mode) return
  privacySavingId.value = membership.membership_id
  privacySavedId.value = ''
  privacyError.value = null
  try {
    await session.changePrivacyMode(membership.membership_id, mode)
    privacySavedId.value = membership.membership_id
    if (privacyTimerId !== null) clearTimeout(privacyTimerId)
    privacyTimerId = setTimeout(() => {
      privacyTimerId = null
      if (privacySavedId.value === membership.membership_id) {
        privacySavedId.value = ''
      }
    }, 2500)
  } catch (err: unknown) {
    privacyError.value = err
  } finally {
    privacySavingId.value = ''
  }
}

async function handleNotificationLocaleChange(event: Event) {
  const raw = (event.target as HTMLSelectElement | null)?.value ?? ''
  const targetLocale: Locale | null = raw === '' ? null : (raw as Locale)
  localeSaving.value = true
  localeSaved.value = false
  localeError.value = ''
  try {
    await session.changeNotificationLocale(targetLocale)
    localeSaved.value = true
    if (localeTimerId !== null) clearTimeout(localeTimerId)
    localeTimerId = setTimeout(() => {
      localeTimerId = null
      localeSaved.value = false
    }, 2500)
  } catch (err: unknown) {
    localeError.value = localizeError(asApiErrorLike(err))
  } finally {
    localeSaving.value = false
  }
}
</script>

<template>
  <div class="w-full max-w-[960px] mx-auto px-3 sm:px-gutter py-space-lg space-y-6">
    <!-- Page Header -->
    <div class="flex flex-col sm:flex-row sm:items-end justify-between gap-4">
      <div class="flex flex-col gap-1">
        <span class="font-label-md text-xs uppercase tracking-wider text-secondary font-semibold">
          {{ session.t('profile.kicker') }}
        </span>
        <h1 class="font-headline-xl text-2xl sm:text-3xl font-bold text-on-surface tracking-tight">
          {{ session.t('profile.title') }}
        </h1>
        <p class="text-sm text-on-surface-variant">
          {{ session.t('profile.subtitle') }}
        </p>
      </div>

      <!-- Unified Account Settings Navigation Shell (hidden for emptied accounts) -->
      <SettingsShellTabs v-if="!emptiedAccount" />
    </div>

    <div
      v-if="ownEndBanner"
      class="rounded-xl bg-secondary-container/70 text-on-secondary-container px-4 py-3 text-xs font-semibold flex items-center justify-between gap-3"
      data-testid="own-end-banner"
    >
      <span>{{ ownEndBanner }}</span>
      <button
        type="button"
        class="text-xs underline cursor-pointer"
        @click="ownEndBanner = ''"
      >
        {{ session.t('common.dismiss') }}
      </button>
    </div>

    <ErrorCard v-if="privacyError" :error="privacyError" @retry="privacyError = null" />

    <!-- Card 1: Identity, Building Association & Role Summary -->
    <section class="rounded-[var(--radius-card)] bg-surface-container-lowest border border-outline-variant/45 p-4 sm:p-6 shadow-card">
      <div class="flex flex-col md:flex-row md:items-center justify-between gap-5 pb-5 border-b border-outline-variant/35">
        <div class="flex items-start gap-4">
          <div class="w-12 h-12 rounded-[var(--radius-card)] bg-primary text-on-primary flex items-center justify-center font-headline-md text-lg font-bold shrink-0 shadow-xs">
            {{ activeMembership ? objectBadgeText(activeMembership) : buildingRole.slice(0, 2) }}
          </div>
          <div class="space-y-1">
            <div class="flex flex-wrap items-center gap-2">
              <h2 class="font-headline-md text-lg font-bold text-on-surface">
                {{ greetingName }}
              </h2>
              <span class="px-2 py-0.5 rounded bg-primary text-on-primary text-[11px] font-bold tracking-wider uppercase">
                {{ activeMembership?.preview_badge?.role_badge || buildingRole }}
              </span>
              <span
                class="px-2 py-0.5 rounded text-[11px] font-semibold"
                :class="
                  session.isSignedIn
                    ? 'bg-secondary-container text-on-secondary-container'
                    : 'bg-tertiary-container text-on-tertiary-container'
                "
              >
                {{
                  session.isSignedIn
                    ? session.t('profile.identity.signedInMode')
                    : session.t('profile.identity.demoMode')
                }}
              </span>
            </div>
            <p class="text-xs text-on-surface-variant">
              {{ session.t(`buildingRole.${buildingRole}`) }}
              <template v-if="session.buildingName"> · {{ session.buildingName }}</template>
              <template v-if="session.buildingAddress"> ({{ session.buildingAddress }})</template>
            </p>
          </div>
        </div>

        <!-- Forum AuthorBadge Live Preview -->
        <div class="flex flex-col sm:items-end gap-1 bg-surface-container-low px-4 py-3 rounded-lg border border-surface-container">
          <span class="text-[11px] font-semibold uppercase tracking-wider text-on-surface-variant">
            {{ session.t('profile.identity.publicBadgeLabel') }}
          </span>
          <div class="flex items-center gap-2">
            <span class="material-symbols-outlined text-[16px] text-secondary" aria-hidden="true">
              verified_user
            </span>
            <span class="font-label-lg text-sm font-bold text-on-surface">
              {{ activeMembership?.preview_badge?.display_label || greetingName }}
            </span>
            <span class="px-1.5 py-0.5 rounded bg-surface-container-highest text-on-surface text-[10px] font-bold uppercase">
              {{ activeMembership?.preview_badge?.role_badge || buildingRole }}
            </span>
          </div>
        </div>
      </div>

      <!-- Association & Role Capabilities Strip -->
      <div class="grid grid-cols-1 sm:grid-cols-3 gap-4 pt-5">
        <div v-if="session.buildingName || session.buildingRegistryCode" class="flex flex-col gap-0.5">
          <span class="text-xs text-on-surface-variant">
            {{ session.t('profile.identity.associationLabel') }}
          </span>
          <span class="font-label-lg text-sm font-semibold text-on-surface">
            {{ session.buildingName }}
            <template v-if="session.buildingRegistryCode">
              ({{ session.t('common.reg') }} {{ session.buildingRegistryCode }})
            </template>
          </span>
        </div>

        <div class="flex flex-col gap-0.5">
          <span class="text-xs text-on-surface-variant">
            {{ session.t('profile.identity.buildingRoleLabel') }}
          </span>
          <span class="font-label-lg text-sm font-semibold text-on-surface">
            {{ session.t(`buildingRole.${buildingRole}`) }}
          </span>
        </div>

        <div class="flex flex-col gap-0.5">
          <span class="text-xs text-on-surface-variant">
            {{ session.t('profile.identity.boardAccessLabel') }}
          </span>
          <div class="flex flex-wrap items-center gap-1.5 pt-0.5">
            <span
              v-if="canViewMatrix"
              class="px-2 py-0.5 rounded bg-secondary-container/70 text-on-secondary-container text-[11px] font-semibold"
            >
              {{ session.t('profile.identity.capMatrix') }}
            </span>
            <span
              v-if="canManagePeriods"
              class="px-2 py-0.5 rounded bg-secondary-container/70 text-on-secondary-container text-[11px] font-semibold"
            >
              {{ session.t('profile.identity.capPeriods') }}
            </span>
            <span
              v-if="canPublishOfficial"
              class="px-2 py-0.5 rounded bg-secondary-container/70 text-on-secondary-container text-[11px] font-semibold"
            >
              {{ session.t('profile.identity.capNotices') }}
            </span>
            <span
              v-if="!canViewMatrix && !canManagePeriods && !canPublishOfficial"
              class="text-xs text-on-surface-variant font-medium"
            >
              {{ session.t('profile.identity.capResidentStandard') }}
            </span>
          </div>
        </div>
      </div>
    </section>

    <!-- Card 2: My Apartments & Access Rights (from GET /api/v1/property/me memberships) -->
    <section
      v-if="!emptiedAccount"
      class="rounded-[var(--radius-card)] bg-surface-container-lowest border border-outline-variant/45 p-4 sm:p-6 shadow-card space-y-5"
    >
      <div class="flex flex-col sm:flex-row sm:items-center justify-between gap-2">
        <div class="space-y-0.5">
          <h2 class="font-headline-md text-lg font-bold text-on-surface">
            {{ session.t('profile.apartments.title') }}
          </h2>
          <p class="text-xs text-on-surface-variant">
            {{ session.t('profile.apartments.subtitle') }}
          </p>
        </div>
        <span
          v-if="memberships.length > 0"
          class="self-start sm:self-center px-2.5 py-1 rounded-full bg-surface-container text-on-surface font-label-md text-xs font-semibold"
        >
          {{ session.t('profile.apartments.countBadge', { count: memberships.length }) }}
        </span>
      </div>

      <!-- Empty State for Staff without Apartments (e.g. Accountant) -->
      <div
        v-if="memberships.length === 0"
        data-testid="profile-staff-empty-card"
        class="rounded-[var(--radius-control)] bg-surface-container-low p-5 border border-outline-variant/45 flex items-start gap-3.5"
      >
        <span class="material-symbols-outlined text-[22px] text-secondary shrink-0 mt-0.5" aria-hidden="true">
          badge
        </span>
        <div class="space-y-1">
          <h3 class="font-label-lg text-sm font-bold text-on-surface">
            {{ session.t('profile.apartments.staffEmptyTitle') }}
          </h3>
          <p class="text-xs text-on-surface-variant leading-relaxed">
            {{ session.t('profile.apartments.staffEmptyText') }}
          </p>
        </div>
      </div>

      <!-- Apartment Membership Cards -->
      <div v-else class="grid grid-cols-1 gap-5">
        <div
          v-for="m in memberships"
          :key="m.membership_id"
          class="rounded-[var(--radius-card)] border p-4 sm:p-5 transition-colors space-y-5"
          :class="
            activeMembership?.membership_id === m.membership_id
              ? 'border-primary/45 bg-surface-container-low/40'
              : 'border-outline-variant/45 bg-surface-container-lowest'
          "
        >
          <!-- Apartment Header -->
          <div class="flex flex-col sm:flex-row sm:items-center justify-between gap-3 pb-4 border-b border-outline-variant/35">
            <div class="flex items-center gap-3">
              <div class="w-10 h-10 rounded-full bg-primary text-on-primary flex items-center justify-center font-label-lg text-sm font-bold shrink-0">
                {{ objectBadgeText(m) }}
              </div>
              <div>
                <div class="flex flex-wrap items-center gap-2">
                  <h3 class="font-headline-md text-base font-bold text-on-surface">
                    {{ objectName(m.apartment_kind, m.apartment_number, session.t) }}
                  </h3>
                  <span class="px-2 py-0.5 rounded-full bg-surface-container-high text-on-surface text-[11px] font-bold uppercase">
                    {{ localizedRelationLabel(m.relation_type) }}
                  </span>
                  <span
                    v-if="activeMembership?.membership_id === m.membership_id && memberships.length > 1"
                    class="px-2 py-0.5 rounded bg-secondary-container text-on-secondary-container text-[11px] font-semibold"
                  >
                    {{ session.t('profile.apartments.activeChip') }}
                  </span>
                </div>
                <p
                  v-if="formatObjectLocation(m, session.t) || m.since"
                  class="text-xs text-on-surface-variant"
                >
                  <template v-if="formatObjectLocation(m, session.t)">
                    {{ formatObjectLocation(m, session.t) }}
                  </template>
                  <template v-if="formatObjectLocation(m, session.t) && m.since">
                    <span aria-hidden="true"> · </span>
                  </template>
                  <template v-if="m.since">
                    <span>
                      {{
                        session.t('profile.apartments.memberSince', {
                          date: formatShortDate(m.since, session.lang),
                        })
                      }}
                    </span>
                  </template>
                </p>
              </div>
            </div>

            <div class="flex flex-wrap items-center gap-2">
              <button
                v-if="memberships.length > 1 && activeMembership?.membership_id !== m.membership_id"
                type="button"
                class="min-h-[40px] px-3 py-1.5 rounded-[var(--radius-control)] bg-surface-container hover:bg-surface-container-high text-on-surface text-xs font-semibold transition-colors cursor-pointer"
                @click="session.selectApartment(m.apartment_id)"
              >
                {{ session.t('profile.apartments.setActiveBtn') }}
              </button>
              <button
                type="button"
                :data-testid="`profile-manage-meters-${m.apartment_id}`"
                class="min-h-[40px] px-3 py-1.5 rounded-[var(--radius-control)] bg-primary text-on-primary hover:brightness-95 text-xs font-semibold transition-all inline-flex items-center gap-1 cursor-pointer"
                @click="handleManageObjectMeters(m)"
              >
                <span class="material-symbols-outlined text-[15px]" aria-hidden="true">speed</span>
                <span>
                  {{
                    session.t('dashboard.manageObjectMeters', {
                      object: objectShortName(m.apartment_kind, m.apartment_number, session.t),
                    })
                  }}
                </span>
              </button>
            </div>
          </div>

          <!-- Permissions Row -->
          <div class="grid grid-cols-1 sm:grid-cols-3 gap-3">
            <div class="p-3 rounded-lg bg-surface-container-low flex items-center justify-between">
              <span class="text-xs text-on-surface-variant">
                {{ session.t('profile.apartments.permReadings') }}
              </span>
              <span
                class="inline-flex items-center gap-1 text-xs font-semibold"
                :class="m.can_submit_readings ? 'text-secondary' : 'text-on-surface-variant'"
              >
                <span class="material-symbols-outlined text-[15px]" aria-hidden="true">
                  {{ m.can_submit_readings ? 'check_circle' : 'lock' }}
                </span>
                {{ m.can_submit_readings ? session.t('dashboard.authorized') : session.t('dashboard.readOnly') }}
              </span>
            </div>

            <div class="p-3 rounded-lg bg-surface-container-low flex items-center justify-between">
              <span class="text-xs text-on-surface-variant">
                {{ session.t('profile.apartments.permBills') }}
              </span>
              <span
                class="inline-flex items-center gap-1 text-xs font-semibold"
                :class="m.can_view_bills ? 'text-secondary' : 'text-on-surface-variant'"
              >
                <span class="material-symbols-outlined text-[15px]" aria-hidden="true">
                  {{ m.can_view_bills ? 'check_circle' : 'lock' }}
                </span>
                {{ m.can_view_bills ? session.t('dashboard.authorized') : session.t('dashboard.no') }}
              </span>
            </div>

            <div class="p-3 rounded-lg bg-surface-container-low flex items-center justify-between">
              <span class="text-xs text-on-surface-variant">
                {{ session.t('profile.apartments.permVote') }}
              </span>
              <span
                class="inline-flex items-center gap-1 text-xs font-semibold"
                :class="m.can_vote ? 'text-secondary' : 'text-on-surface-variant'"
              >
                <span class="material-symbols-outlined text-[15px]" aria-hidden="true">
                  {{ m.can_vote ? 'how_to_vote' : 'block' }}
                </span>
                {{ m.can_vote ? session.t('dashboard.yesOwner') : session.t('dashboard.no') }}
              </span>
            </div>
          </div>

          <!-- Neighbour Visibility Radio Cards (PATCH /property/memberships/{id}/privacy) -->
          <div class="space-y-2.5 pt-1">
            <div class="flex items-center justify-between">
              <div>
                <h4 class="font-label-lg text-xs font-bold uppercase tracking-wider text-on-surface">
                  {{ session.t('profile.privacy.title') }}
                </h4>
                <p class="text-xs text-on-surface-variant">
                  {{ session.t('profile.privacy.subtitle') }}
                </p>
              </div>
              <span
                v-if="privacySavedId === m.membership_id"
                class="text-xs font-semibold text-primary inline-flex items-center gap-1"
              >
                <span class="material-symbols-outlined text-[15px]" aria-hidden="true">check</span>
                {{ session.t('notificationSettings.language.saved') }}
              </span>
            </div>

            <div class="grid grid-cols-1 sm:grid-cols-3 gap-2.5">
              <button
                v-for="mode in privacyModes"
                :key="mode"
                type="button"
                :disabled="privacySavingId === m.membership_id"
                class="p-3.5 rounded-[var(--radius-control)] border text-left transition-all flex flex-col justify-between gap-2 cursor-pointer"
                :class="
                  m.privacy_display_mode === mode
                    ? 'border-primary bg-primary-fixed/35 shadow-2xs'
                    : 'border-outline-variant/45 bg-surface-container-lowest hover:bg-surface-container-low'
                "
                @click="handleSelectPrivacyMode(m, mode)"
              >
                <div class="flex items-center justify-between gap-2">
                  <span class="font-label-lg text-xs font-bold text-on-surface">
                    {{ session.t(`privacy.${mode}`) }}
                  </span>
                  <span
                    class="material-symbols-outlined text-[17px]"
                    :class="m.privacy_display_mode === mode ? 'text-primary' : 'text-on-surface-variant/40'"
                    aria-hidden="true"
                  >
                    {{ m.privacy_display_mode === mode ? 'radio_button_checked' : 'radio_button_unchecked' }}
                  </span>
                </div>
                <p class="text-[11px] text-on-surface-variant leading-snug">
                  {{ session.t(`profile.privacy.descriptions.${mode}`) }}
                </p>
                <div class="pt-1 border-t border-outline-variant/35 flex items-center justify-between text-[11px]">
                  <span class="text-on-surface-variant">{{ session.t('common.preview') }}:</span>
                  <span class="font-semibold text-on-surface truncate max-w-[130px]">
                    {{ getSimulatedBadgePreview(m, mode) }}
                  </span>
                </div>
              </button>
            </div>

            <!-- Subtle Separated Own-End Action (#079) -->
            <div class="pt-3 border-t border-outline-variant/35 flex justify-end">
              <button
                type="button"
                :data-testid="`own-end-btn-${m.membership_id}`"
                class="min-h-[40px] px-3 py-1.5 rounded-[var(--radius-control)] text-error hover:bg-error-container/30 text-xs font-semibold transition-colors cursor-pointer"
                @click="openOwnEndModal(m)"
              >
                {{ session.t('profile.ownEnd.btn') }}
              </button>
            </div>
          </div>
        </div>
      </div>
    </section>

    <!-- Card 3: Language & Communication Preferences (UI Language + PATCH /property/me/locale) -->
    <section class="rounded-[var(--radius-card)] bg-surface-container-lowest border border-outline-variant/45 p-4 sm:p-6 shadow-card space-y-5">
      <div class="space-y-0.5">
        <h2 class="font-headline-md text-lg font-bold text-on-surface">
          {{ session.t('profile.preferences.title') }}
        </h2>
        <p class="text-xs text-on-surface-variant">
          {{ session.t('profile.preferences.subtitle') }}
        </p>
      </div>

      <div class="grid grid-cols-1 md:grid-cols-2 gap-5 pt-1">
        <!-- Interface Language (Header / Local Switcher) -->
        <div class="p-4 rounded-[var(--radius-card)] bg-surface-container-low border border-outline-variant/40 flex flex-col justify-between gap-3">
          <div class="space-y-1">
            <label class="font-label-lg text-sm font-bold text-on-surface block">
              {{ session.t('profile.preferences.uiLanguageLabel') }}
            </label>
            <p class="text-xs text-on-surface-variant">
              {{ session.t('profile.preferences.uiLanguageHint') }}
            </p>
          </div>
          <div class="flex flex-wrap items-center gap-2">
            <button
              v-for="loc in session.supportedLocales"
              :key="loc.code"
              type="button"
              class="min-h-[40px] px-4 py-2 rounded-[var(--radius-control)] text-xs font-semibold transition-colors cursor-pointer"
              :class="
                session.lang === loc.code
                  ? 'bg-primary text-on-primary'
                  : 'bg-surface-container-lowest text-on-surface hover:bg-surface-container border border-outline-variant/40'
              "
              @click="session.setLang(loc.code)"
            >
              {{ uiLanguageLabels[loc.code] || loc.label || loc.code.toUpperCase() }}
            </button>
          </div>
        </div>

        <!-- Notification Message Language (PATCH /property/me/locale) -->
        <div class="p-4 rounded-[var(--radius-card)] bg-surface-container-low border border-outline-variant/40 flex flex-col justify-between gap-3">
          <div class="space-y-1">
            <div class="flex items-center justify-between gap-2">
              <label for="profile-notification-locale" class="font-label-lg text-sm font-bold text-on-surface">
                {{ session.t('notificationSettings.language.title') }}
              </label>
              <span
                v-if="localeSaved"
                class="text-xs font-semibold text-primary inline-flex items-center gap-1"
              >
                <span class="material-symbols-outlined text-[15px]" aria-hidden="true">check</span>
                {{ session.t('notificationSettings.language.saved') }}
              </span>
            </div>
            <p class="text-xs text-on-surface-variant">
              {{ session.t('notificationSettings.language.description') }}
            </p>
          </div>

          <div class="space-y-1.5">
            <select
              id="profile-notification-locale"
              :value="session.me?.locale ?? ''"
              :disabled="localeSaving"
              class="w-full min-h-[40px] px-3.5 py-2 rounded-[var(--radius-control)] bg-surface-container-lowest border border-outline-variant/60 text-sm text-on-surface focus:outline-none focus:border-primary"
              @change="handleNotificationLocaleChange"
            >
              <option value="">{{ session.t('notificationSettings.language.buildingDefault') }}</option>
              <option value="et">{{ session.t('notificationSettings.language.et') }}</option>
              <option value="ru">{{ session.t('notificationSettings.language.ru') }}</option>
              <option value="en">{{ session.t('notificationSettings.language.en') }}</option>
            </select>
            <p v-if="localeError" class="text-xs text-error">
              {{ localeError }}
            </p>
          </div>
        </div>
      </div>
    </section>

    <!-- Card 4: My Residents & Tenant Invitations (Task A4 — Owner only) -->
    <ProfileResidentsCard v-if="!emptiedAccount" :owned-memberships="ownedMemberships" />

    <!-- Modal (E16 #079): "I no longer have this object" + Step-up Re-authentication via BaseModal -->
    <BaseModal
      :open="Boolean(ownEndTarget)"
      :title="
        ownEndTarget
          ? ownEndNeedsReauth
            ? session.t('profile.ownEnd.reauthTitle')
            : session.t('profile.ownEnd.modalTitle', {
                object: objectName(
                  ownEndTarget.apartment_kind,
                  ownEndTarget.apartment_number,
                  session.t,
                ),
              })
          : ''
      "
      max-width="max-w-md"
      @close="!ownEndBusy && closeOwnEndModal()"
    >
      <div v-if="ownEndTarget" data-testid="own-end-modal" class="space-y-4">
        <template v-if="!ownEndNeedsReauth">
          <p class="text-xs text-on-surface-variant leading-relaxed">
            {{
              session.t('profile.ownEnd.modalDesc', {
                object: objectName(
                  ownEndTarget.apartment_kind,
                  ownEndTarget.apartment_number,
                  session.t,
                ),
              })
            }}
          </p>

          <div
            v-if="ownEndWillCloseAccount"
            class="rounded-[var(--radius-control)] bg-error-container border border-error/40 p-3 text-xs font-semibold text-on-error-container"
            data-testid="own-end-close-warning"
          >
            {{ session.t('profile.ownEnd.lastMembershipWarning') }}
          </div>

          <div class="space-y-1.5">
            <label
              for="own-end-reason"
              class="block font-label-md text-xs font-semibold text-on-surface"
            >
              {{ session.t('profile.ownEnd.reasonLabel') }}
            </label>
            <select
              id="own-end-reason"
              v-model="ownEndReason"
              :disabled="ownEndBusy"
              data-testid="own-end-reason-select"
              class="w-full min-h-[44px] px-3 py-2.5 rounded-[var(--radius-control)] bg-surface-container-low border border-outline-variant/50 text-sm text-on-surface focus:outline-none focus:border-primary"
            >
              <option v-for="code in OWN_END_REASONS" :key="code" :value="code">
                {{ session.t(`people.changes.reasons.${code}`) }}
              </option>
            </select>
          </div>

          <p v-if="ownEndError" class="text-xs font-medium text-error" data-testid="own-end-error">
            {{ ownEndError }}
          </p>

          <div class="flex items-center justify-end gap-2.5 pt-2">
            <button
              type="button"
              :disabled="ownEndBusy"
              class="min-h-[40px] px-4 py-2 rounded-[var(--radius-control)] bg-surface-container hover:bg-surface-container-high text-on-surface text-xs font-semibold cursor-pointer"
              @click="closeOwnEndModal"
            >
              {{ session.t('common.cancel') }}
            </button>
            <button
              type="button"
              :disabled="ownEndBusy"
              data-testid="own-end-confirm-btn"
              class="min-h-[40px] px-4 py-2 rounded-[var(--radius-control)] bg-error text-on-error text-xs font-semibold hover:opacity-95 disabled:opacity-50 cursor-pointer"
              @click="submitOwnEnd"
            >
              {{ session.t('profile.ownEnd.confirmBtn') }}
            </button>
          </div>
        </template>

        <!-- Step-up Re-authentication step (403 REAUTHENTICATION_REQUIRED) -->
        <template v-else>
          <p class="text-xs text-on-surface-variant leading-relaxed">
            {{ session.t('profile.ownEnd.reauthDesc') }}
          </p>

          <div class="space-y-3" data-testid="own-end-reauth-form">
            <div class="space-y-1">
              <label for="reauth-email" class="block text-xs font-semibold text-on-surface">
                {{ session.t('auth.login.emailLabel') }}
              </label>
              <input
                id="reauth-email"
                v-model="reauthEmail"
                type="email"
                autocomplete="email"
                data-testid="reauth-email-input"
                class="w-full min-h-[44px] px-3 py-2 rounded-[var(--radius-control)] bg-surface-container-low border border-outline-variant/50 text-sm text-on-surface focus:outline-none focus:border-primary"
              />
            </div>
            <div class="space-y-1">
              <label for="reauth-password" class="block text-xs font-semibold text-on-surface">
                {{ session.t('auth.login.passwordLabel') }}
              </label>
              <input
                id="reauth-password"
                v-model="reauthPassword"
                type="password"
                autocomplete="current-password"
                data-testid="reauth-password-input"
                class="w-full min-h-[44px] px-3 py-2 rounded-[var(--radius-control)] bg-surface-container-low border border-outline-variant/50 text-sm text-on-surface focus:outline-none focus:border-primary"
              />
            </div>

            <p v-if="reauthLinkSent" class="text-xs font-medium text-primary">
              {{ session.t('profile.ownEnd.reauthLinkSent') }}
            </p>
            <p v-if="ownEndError" class="text-xs font-medium text-error" data-testid="own-end-error">
              {{ ownEndError }}
            </p>
          </div>

          <div class="flex flex-wrap items-center justify-between gap-2 pt-2">
            <button
              type="button"
              :disabled="ownEndBusy"
              class="min-h-[40px] text-xs font-semibold text-primary hover:underline cursor-pointer"
              @click="sendReauthMagicLink"
            >
              {{ session.t('profile.ownEnd.reauthLinkBtn') }}
            </button>
            <div class="flex items-center gap-2">
              <button
                type="button"
                :disabled="ownEndBusy"
                class="min-h-[40px] px-3.5 py-2 rounded-[var(--radius-control)] bg-surface-container hover:bg-surface-container-high text-on-surface text-xs font-semibold cursor-pointer"
                @click="closeOwnEndModal"
              >
                {{ session.t('common.cancel') }}
              </button>
              <button
                type="button"
                :disabled="ownEndBusy"
                data-testid="reauth-submit-btn"
                class="min-h-[40px] px-4 py-2 rounded-[var(--radius-control)] bg-error text-on-error text-xs font-semibold hover:opacity-95 disabled:opacity-50 cursor-pointer"
                @click="submitReauthAndEnd"
              >
                {{ session.t('profile.ownEnd.reauthPasswordBtn') }}
              </button>
            </div>
          </div>
        </template>
      </div>
    </BaseModal>
  </div>
</template>
