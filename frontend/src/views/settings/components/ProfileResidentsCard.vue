<script setup lang="ts">
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { asApiErrorLike } from '@/api/client.js'
import type { InvitationView, MembershipView, ResidentView } from '@/api/schema.js'
import { useSessionStore } from '@/stores/session.js'
import { useRole } from '@/composables/useRole.js'
import {
  createInvitation,
  deleteInvitation,
  getResidents,
  removeTenant,
  replaceTenant,
  resendInvitation,
} from '@/api/endpoints/invitations.js'
import { localizeError } from '@/locales/index.js'
import { formatShortDate } from '@/utils/dates.js'
import { objectName } from '@/utils/objectName.js'
import BaseConfirmDialog from '@/components/base/BaseConfirmDialog.vue'
import BaseModal from '@/components/base/BaseModal.vue'
import ErrorCard from '@/components/domain/ErrorCard.vue'

interface ApartmentResidentsData {
  apartment_id?: string
  apartment_number?: string
  residents: ResidentView[]
  pending_invitations: InvitationView[]
}

interface ResidentModalState {
  membership: MembershipView
  resident: ResidentView
}

const MAX_TENANT_SLOTS = 3

const props = defineProps<{
  ownedMemberships: MembershipView[]
}>()

const router = useRouter()
const session = useSessionStore()
const { buildingRole } = useRole()

const currentRoleLabel = computed(() =>
  session.t(`buildingRole.${buildingRole.value || 'USER'}`),
)

const residentsByApt = reactive<Record<string, ApartmentResidentsData>>({})
const loadingByApt = reactive<Record<string, boolean>>({})
const errorByApt = reactive<Record<string, unknown>>({})
const residentsBanner = ref('')
const quickDemoSigningIn = ref(false)

let isUnmounted = false
let bannerTimerId: ReturnType<typeof setTimeout> | null = null
const aptLoadControllers = new Map<string, AbortController>()

function abortAptController(aptId: string) {
  const ctrl = aptLoadControllers.get(aptId)
  if (ctrl) {
    try {
      ctrl.abort()
    } catch {
      /* ignore */
    }
    aptLoadControllers.delete(aptId)
  }
}

function abortAllAptControllers() {
  for (const aptId of Array.from(aptLoadControllers.keys())) {
    abortAptController(aptId)
  }
}

function showResidentsBanner(msg: string) {
  residentsBanner.value = msg
  if (bannerTimerId !== null) clearTimeout(bannerTimerId)
  bannerTimerId = setTimeout(() => {
    bannerTimerId = null
    if (residentsBanner.value === msg) {
      residentsBanner.value = ''
    }
  }, 4500)
}

function getApartmentData(aptId: string): ApartmentResidentsData {
  return (
    residentsByApt[aptId] || {
      residents: [],
      pending_invitations: [],
    }
  )
}

function getUsedTenantSlots(aptId: string): number {
  const data = getApartmentData(aptId)
  const activeTenants = data.residents.filter((r) => r.relation_type === 'TENANT').length
  const pending = data.pending_invitations.filter(
    (inv) => !inv.status || inv.status === 'PENDING' || inv.status === 'EXPIRED',
  ).length
  return Math.min(MAX_TENANT_SLOTS, activeTenants + pending)
}

function localizedRelationLabel(rel: string | null | undefined): string {
  if (!rel) return ''
  const key = `apartments.relation.${rel}`
  const translated = session.t(key)
  return translated && translated !== key ? translated : rel
}

function getDaysUntilExpiry(isoString: string | null | undefined): number {
  if (!isoString) return 7
  const diffMs = new Date(isoString).getTime() - Date.now()
  return Math.max(1, Math.ceil(diffMs / 86_400_000))
}

async function loadApartmentResidents(membership: MembershipView) {
  if (!membership || !session.isSignedIn || isUnmounted) return
  const aptId = membership.apartment_id
  abortAptController(aptId)
  const ctrl = new AbortController()
  aptLoadControllers.set(aptId, ctrl)
  const startRev = session.sessionRevision

  loadingByApt[aptId] = true
  errorByApt[aptId] = null
  try {
    const res = await getResidents(aptId, { signal: ctrl.signal })
    if (isUnmounted || session.sessionRevision !== startRev) return
    residentsByApt[aptId] = {
      apartment_id: aptId,
      apartment_number: membership.apartment_number,
      residents: Array.isArray(res?.residents) ? res.residents : [],
      pending_invitations: Array.isArray(res?.pending_invitations) ? res.pending_invitations : [],
    }
  } catch (err: unknown) {
    if (isUnmounted || session.sessionRevision !== startRev) return
    const apiErr = asApiErrorLike(err)
    if (apiErr.name === 'AbortError' || apiErr.errorCode === 'REQUEST_ABORTED') return
    errorByApt[aptId] = err
  } finally {
    if (aptLoadControllers.get(aptId) === ctrl) {
      aptLoadControllers.delete(aptId)
      loadingByApt[aptId] = false
    }
  }
}

async function loadAllOwnedResidents() {
  if (!session.isSignedIn || isUnmounted) return
  await Promise.all(props.ownedMemberships.map((m) => loadApartmentResidents(m)))
}

watch(
  () => [session.isSignedIn, session.sessionRevision, props.ownedMemberships.length],
  () => {
    abortAllAptControllers()
    if (session.isSignedIn) {
      loadAllOwnedResidents()
    }
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  isUnmounted = true
  abortAllAptControllers()
  if (bannerTimerId !== null) {
    clearTimeout(bannerTimerId)
    bannerTimerId = null
  }
})

async function handleQuickDemoSignIn() {
  if (quickDemoSigningIn.value) return
  quickDemoSigningIn.value = true
  try {
    await session.signInAsDemoRole()
  } finally {
    quickDemoSigningIn.value = false
  }
}

const inviteModalApt = ref<MembershipView | null>(null)
const inviteInput = ref('')
const inviteModalError = ref('')
const inviteBusy = ref(false)

const replaceModalState = ref<ResidentModalState | null>(null)
const replaceInput = ref('')
const replaceModalError = ref('')
const replaceBusy = ref(false)

const removeModalState = ref<ResidentModalState | null>(null)
const removeBusy = ref(false)

function openInviteModal(membership: MembershipView) {
  inviteModalApt.value = membership
  inviteInput.value = ''
  inviteModalError.value = ''
}

async function submitInviteTenant() {
  if (!inviteModalApt.value || inviteBusy.value) return
  const membership = inviteModalApt.value
  const trimmed = inviteInput.value.trim()

  if (!trimmed || !trimmed.includes('@')) {
    inviteModalError.value = session.t('profile.residents.invalidContact')
    return
  }

  inviteBusy.value = true
  inviteModalError.value = ''
  try {
    await createInvitation({
      kind: 'TENANT',
      email: trimmed,
      apartment_id: membership.apartment_id,
    })
    inviteModalApt.value = null
    inviteInput.value = ''
    showResidentsBanner(session.t('profile.residents.invitationSentBanner'))
    await loadApartmentResidents(membership)
  } catch (err: unknown) {
    const apiErr = asApiErrorLike(err)
    const code = apiErr.errorCode || apiErr.payload?.error_code
    if (apiErr.status === 404 || code === 'APARTMENT_NOT_FOUND') {
      inviteModalApt.value = null
      showResidentsBanner(session.t('profile.residents.alreadyChangedReloaded'))
      await loadApartmentResidents(membership)
    } else {
      inviteModalError.value = localizeError(apiErr)
    }
  } finally {
    inviteBusy.value = false
  }
}

async function handleResendInvite(membership: MembershipView, inv: InvitationView) {
  try {
    await resendInvitation(inv.invitation_id)
    showResidentsBanner(session.t('profile.residents.invitationResentBanner'))
    await loadApartmentResidents(membership)
  } catch (err: unknown) {
    showResidentsBanner(localizeError(asApiErrorLike(err)))
    await loadApartmentResidents(membership)
  }
}

async function handleCancelInvite(membership: MembershipView, invId: string) {
  try {
    await deleteInvitation(invId)
    showResidentsBanner(session.t('profile.residents.invitationCancelledBanner'))
    await loadApartmentResidents(membership)
  } catch (err: unknown) {
    const apiErr = asApiErrorLike(err)
    const code = apiErr.errorCode || apiErr.payload?.error_code
    if (apiErr.status === 404 || code === 'INVITATION_NOT_FOUND') {
      showResidentsBanner(session.t('profile.residents.alreadyChangedReloaded'))
    } else {
      showResidentsBanner(localizeError(apiErr))
    }
    await loadApartmentResidents(membership)
  }
}

function openReplaceModal(membership: MembershipView, resident: ResidentView) {
  replaceModalState.value = { membership, resident }
  replaceInput.value = ''
  replaceModalError.value = ''
}

async function submitReplaceTenant() {
  if (!replaceModalState.value || replaceBusy.value) return
  const trimmed = replaceInput.value.trim()
  if (!trimmed || !trimmed.includes('@')) {
    replaceModalError.value = session.t('profile.residents.invalidContact')
    return
  }
  const { membership, resident } = replaceModalState.value
  replaceBusy.value = true
  replaceModalError.value = ''
  try {
    await replaceTenant(membership.apartment_id, resident.user_id, {
      email: trimmed,
    })
    replaceModalState.value = null
    replaceInput.value = ''
    showResidentsBanner(session.t('profile.residents.tenantReplacedBanner'))
    await loadApartmentResidents(membership)
  } catch (err: unknown) {
    const apiErr = asApiErrorLike(err)
    const code = apiErr.errorCode || apiErr.payload?.error_code
    if (
      apiErr.status === 404 ||
      code === 'MEMBERSHIP_NOT_FOUND' ||
      code === 'APARTMENT_NOT_FOUND'
    ) {
      replaceModalState.value = null
      showResidentsBanner(session.t('profile.residents.alreadyChangedReloaded'))
      await loadApartmentResidents(membership)
    } else {
      replaceModalError.value = localizeError(apiErr)
    }
  } finally {
    replaceBusy.value = false
  }
}

function openRemoveModal(membership: MembershipView, resident: ResidentView) {
  removeModalState.value = { membership, resident }
}

async function confirmRemoveTenant() {
  if (!removeModalState.value || removeBusy.value) return
  const { membership, resident } = removeModalState.value
  removeBusy.value = true
  try {
    await removeTenant(membership.apartment_id, resident.user_id)
    removeModalState.value = null
    showResidentsBanner(session.t('profile.residents.tenantRemovedBanner'))
    await loadApartmentResidents(membership)
  } catch (err: unknown) {
    removeModalState.value = null
    const apiErr = asApiErrorLike(err)
    const code = apiErr.errorCode || apiErr.payload?.error_code
    if (
      apiErr.status === 404 ||
      code === 'MEMBERSHIP_NOT_FOUND' ||
      code === 'APARTMENT_NOT_FOUND'
    ) {
      showResidentsBanner(session.t('profile.residents.alreadyChangedReloaded'))
    } else {
      showResidentsBanner(localizeError(apiErr))
    }
    await loadApartmentResidents(membership)
  } finally {
    removeBusy.value = false
  }
}
</script>

<template>
  <!-- Card 4: My Residents & Tenant Invitations (Owner only) -->
  <section
    v-if="ownedMemberships.length > 0"
    class="rounded-[var(--radius-card)] bg-surface-container-lowest border border-outline-variant/45 p-4 sm:p-6 shadow-card space-y-5"
  >
    <div class="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
      <div class="space-y-1">
        <h2 class="font-headline-md text-lg font-bold text-on-surface">
          {{ session.t('profile.residents.title') }}
        </h2>
        <p class="text-xs text-on-surface-variant">
          {{ session.t('profile.residents.subtitle') }}
        </p>
      </div>
      <span class="text-xs text-on-surface-variant font-medium">
        {{ session.t('profile.residents.limitNote') }}
      </span>
    </div>

    <!-- Feedback Banner -->
    <div
      v-if="residentsBanner"
      class="rounded-[var(--radius-control)] bg-secondary-container text-on-secondary-container px-4 py-3 text-xs font-semibold flex items-center justify-between gap-3"
    >
      <div class="flex items-center gap-2">
        <span class="material-symbols-outlined text-[18px]" aria-hidden="true">check_circle</span>
        <span>{{ residentsBanner }}</span>
      </div>
      <button
        type="button"
        class="text-xs underline cursor-pointer"
        @click="residentsBanner = ''"
      >
        {{ session.t('common.dismiss') }}
      </button>
    </div>

    <!-- Sign-in Required Placeholder when browsing in Demo Mode without Bearer token -->
    <div
      v-if="!session.isSignedIn"
      class="rounded-[var(--radius-card)] bg-surface-container-low border border-outline-variant/45 p-5 flex flex-col sm:flex-row sm:items-center justify-between gap-4"
    >
      <div class="space-y-1">
        <h3 class="font-label-lg text-sm font-bold text-on-surface">
          {{ session.t('profile.residents.signInPlaceholderTitle') }}
        </h3>
        <p class="text-xs text-on-surface-variant">
          {{ session.t('profile.residents.signInPlaceholderDesc') }}
        </p>
      </div>
      <div class="flex flex-wrap items-center gap-2 shrink-0">
        <button
          type="button"
          :disabled="quickDemoSigningIn"
          class="min-h-[40px] px-4 py-2 rounded-[var(--radius-control)] bg-secondary-container text-on-secondary-container font-label-md text-xs font-semibold hover:brightness-95 transition-all disabled:opacity-50 cursor-pointer"
          @click="handleQuickDemoSignIn"
        >
          {{ session.t('auth.demoQuickSignIn.btn', { role: currentRoleLabel }) }}
        </button>
        <button
          type="button"
          class="min-h-[40px] px-4 py-2 rounded-[var(--radius-control)] bg-primary text-on-primary font-label-md text-xs font-semibold hover:brightness-95 transition-all cursor-pointer"
          @click="router.push({ name: 'login' })"
        >
          {{ session.t('auth.signInLink') }}
        </button>
      </div>
    </div>

    <!-- Signed-in Apartment Resident Lists -->
    <template v-else>
      <div
        v-for="m in ownedMemberships"
        :key="`residents-${m.membership_id}`"
        class="rounded-[var(--radius-card)] border border-outline-variant/45 p-4 sm:p-5 space-y-5 bg-surface-container-low/30"
      >
        <div class="flex flex-col sm:flex-row sm:items-center justify-between gap-3 pb-3 border-b border-outline-variant/35">
          <div class="flex flex-wrap items-center gap-2.5">
            <h3 class="font-headline-md text-base font-bold text-on-surface">
              {{ objectName(m.apartment_kind, m.apartment_number, session.t) }}
            </h3>
            <span
              data-testid="residents-slots-used-badge"
              class="px-2 py-0.5 rounded bg-surface-container-high text-on-surface-variant font-mono text-[11px] font-semibold"
            >
              {{
                session.t('profile.residents.slotsUsed', {
                  used: getUsedTenantSlots(m.apartment_id),
                  max: MAX_TENANT_SLOTS,
                })
              }}
            </span>
          </div>

          <button
            type="button"
            data-testid="residents-invite-tenant-btn"
            :disabled="getUsedTenantSlots(m.apartment_id) >= MAX_TENANT_SLOTS"
            :title="
              getUsedTenantSlots(m.apartment_id) >= MAX_TENANT_SLOTS
                ? session.t('profile.residents.limitReachedError')
                : ''
            "
            class="min-h-[40px] px-4 py-2 rounded-[var(--radius-control)] bg-primary text-on-primary text-xs font-semibold hover:brightness-95 transition-all inline-flex items-center gap-1.5 self-start sm:self-center cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
            @click="openInviteModal(m)"
          >
            <span class="material-symbols-outlined text-[16px]" aria-hidden="true">person_add</span>
            <span>{{ session.t('profile.residents.inviteTenantBtn') }}</span>
          </button>
        </div>

        <ErrorCard
          v-if="errorByApt[m.apartment_id]"
          :error="errorByApt[m.apartment_id]"
          @retry="loadApartmentResidents(m)"
        />

        <!-- Active Residents List -->
        <div class="divide-y divide-outline-variant/35">
          <div
            v-for="res in getApartmentData(m.apartment_id).residents"
            :key="res.membership_id"
            class="py-3 flex flex-col sm:flex-row sm:items-center justify-between gap-3"
          >
            <div class="flex items-center gap-3">
              <div class="w-9 h-9 rounded-[var(--radius-control)] bg-surface-container flex items-center justify-center text-on-surface shrink-0">
                <span class="material-symbols-outlined text-[18px]" aria-hidden="true">
                  {{ res.relation_type === 'OWNER' ? 'verified_user' : 'person' }}
                </span>
              </div>
              <div class="space-y-0.5">
                <div class="flex flex-wrap items-center gap-2">
                  <span class="font-label-lg text-sm font-semibold text-on-surface">
                    {{ res.display_label }}
                  </span>
                  <span
                    class="px-2 py-0.5 rounded text-[10px] font-bold uppercase"
                    :class="
                      res.relation_type === 'OWNER'
                        ? 'bg-primary text-on-primary'
                        : 'bg-surface-container-high text-on-surface'
                    "
                  >
                    {{ localizedRelationLabel(res.relation_type) }}
                  </span>
                </div>
                <p class="text-xs text-on-surface-variant">
                  {{
                    session.t('profile.residents.sinceDate', {
                      date: formatShortDate(res.since, session.lang),
                    })
                  }}
                  <template v-if="res.invited_email">
                    <span aria-hidden="true"> · </span>
                    <span class="font-mono">{{ res.invited_email }}</span>
                  </template>
                </p>
              </div>
            </div>

            <div v-if="res.relation_type === 'TENANT'" class="flex items-center gap-2 self-start sm:self-center">
              <button
                type="button"
                class="min-h-[40px] px-3 py-1.5 rounded-[var(--radius-control)] bg-surface-container hover:bg-surface-container-high text-on-surface text-xs font-semibold transition-colors cursor-pointer"
                @click="openReplaceModal(m, res)"
              >
                {{ session.t('profile.residents.replaceBtn') }}
              </button>
              <button
                type="button"
                class="min-h-[40px] px-3 py-1.5 rounded-[var(--radius-control)] text-error hover:bg-error-container/30 text-xs font-semibold transition-colors cursor-pointer"
                @click="openRemoveModal(m, res)"
              >
                {{ session.t('profile.residents.removeBtn') }}
              </button>
            </div>
          </div>
        </div>

        <!-- Pending Invitations Section -->
        <div
          v-if="getApartmentData(m.apartment_id).pending_invitations.length > 0"
          class="pt-3 border-t border-outline-variant/35 space-y-2.5"
        >
          <h4 class="font-label-md text-xs font-bold uppercase tracking-wider text-on-surface-variant">
            {{ session.t('profile.residents.pendingTitle') }}
          </h4>
          <div class="divide-y divide-outline-variant/35">
            <div
              v-for="inv in getApartmentData(m.apartment_id).pending_invitations"
              :key="inv.invitation_id"
              class="py-2.5 flex flex-col sm:flex-row sm:items-center justify-between gap-2"
            >
              <div class="flex flex-wrap items-center gap-2.5">
                <span class="material-symbols-outlined text-[18px] text-on-surface-variant" aria-hidden="true">
                  schedule_send
                </span>
                <span class="font-mono text-xs font-semibold text-on-surface">
                  {{ inv.email }}
                </span>
                <span
                  v-if="inv.status && inv.status !== 'PENDING'"
                  class="px-2 py-0.5 rounded bg-surface-container text-on-surface-variant text-[10px] font-semibold"
                >
                  {{ session.t(`people.invitationStatuses.${inv.status}`) }}
                </span>
                <span
                  v-else
                  class="text-xs text-on-surface-variant"
                >
                  ·
                  {{
                    session.t('profile.residents.expiresInDays', {
                      days: getDaysUntilExpiry(inv.expires_at),
                    })
                  }}
                </span>
              </div>

              <div class="flex items-center gap-2 self-start sm:self-center">
                <button
                  v-if="!inv.status || inv.status === 'PENDING' || inv.status === 'EXPIRED'"
                  type="button"
                  class="min-h-[40px] px-3 py-1 rounded-[var(--radius-control)] text-xs font-semibold text-primary hover:bg-surface-container transition-colors cursor-pointer"
                  @click="handleResendInvite(m, inv)"
                >
                  {{ session.t('profile.residents.resendBtn') }}
                </button>
                <button
                  type="button"
                  class="min-h-[40px] px-3 py-1 rounded-[var(--radius-control)] text-xs font-semibold text-error hover:bg-error-container/30 transition-colors cursor-pointer"
                  @click="handleCancelInvite(m, inv.invitation_id)"
                >
                  {{ session.t('common.cancel') }}
                </button>
              </div>
            </div>
          </div>
        </div>
      </div>
    </template>

    <!-- Modal: Invite a Tenant via BaseModal -->
    <BaseModal
      :open="Boolean(inviteModalApt)"
      :title="
        inviteModalApt
          ? session.t('profile.residents.inviteObjectModalTitle', {
              object: objectName(
                inviteModalApt.apartment_kind,
                inviteModalApt.apartment_number,
                session.t,
              ),
            })
          : ''
      "
      max-width="max-w-md"
      @close="!inviteBusy && (inviteModalApt = null)"
    >
      <div class="space-y-4">
        <p class="text-xs text-on-surface-variant leading-relaxed">
          {{ session.t('profile.residents.inviteModalDesc') }}
        </p>
        <div class="space-y-1.5">
          <label for="tenant-invite-contact" class="block font-label-md text-xs font-semibold text-on-surface">
            {{ session.t('auth.login.emailLabel') }}
          </label>
          <input
            id="tenant-invite-contact"
            v-model="inviteInput"
            type="email"
            autocomplete="off"
            :placeholder="session.t('profile.residents.contactPlaceholder')"
            class="w-full min-h-[44px] px-3.5 py-2.5 rounded-[var(--radius-control)] bg-surface-container-low border border-outline-variant/60 text-sm text-on-surface focus:outline-none focus:border-primary"
            @keyup.enter="submitInviteTenant"
          />
          <p v-if="inviteModalError" class="text-xs text-error">
            {{ inviteModalError }}
          </p>
        </div>
      </div>

      <template #footer>
        <button
          type="button"
          :disabled="inviteBusy"
          class="min-h-[40px] px-4 py-2 rounded-[var(--radius-control)] bg-surface-container hover:bg-surface-container-high text-on-surface text-xs font-semibold transition-colors cursor-pointer"
          @click="inviteModalApt = null"
        >
          {{ session.t('common.cancel') }}
        </button>
        <button
          type="button"
          :disabled="inviteBusy"
          class="min-h-[40px] px-4 py-2 rounded-[var(--radius-control)] bg-primary text-on-primary text-xs font-semibold hover:brightness-95 transition-all disabled:opacity-50 cursor-pointer"
          @click="submitInviteTenant"
        >
          {{ session.t('profile.residents.sendInviteBtn') }}
        </button>
      </template>
    </BaseModal>

    <!-- Modal: Replace Tenant via BaseModal -->
    <BaseModal
      :open="Boolean(replaceModalState)"
      :title="session.t('profile.residents.replaceModalTitle')"
      max-width="max-w-md"
      @close="!replaceBusy && (replaceModalState = null)"
    >
      <div v-if="replaceModalState" class="space-y-4">
        <p class="text-xs text-on-surface-variant leading-relaxed">
          {{
            session.t('profile.residents.replaceModalDesc', {
              label: replaceModalState.resident.display_label,
            })
          }}
        </p>

        <div class="space-y-1.5">
          <label for="tenant-replace-contact" class="block font-label-md text-xs font-semibold text-on-surface">
            {{ session.t('auth.login.emailLabel') }}
          </label>
          <input
            id="tenant-replace-contact"
            v-model="replaceInput"
            type="email"
            autocomplete="off"
            :placeholder="session.t('profile.residents.contactPlaceholder')"
            class="w-full min-h-[44px] px-3.5 py-2.5 rounded-[var(--radius-control)] bg-surface-container-low border border-outline-variant/60 text-sm text-on-surface focus:outline-none focus:border-primary"
            @keyup.enter="submitReplaceTenant"
          />
          <p v-if="replaceModalError" class="text-xs text-error">
            {{ replaceModalError }}
          </p>
        </div>
      </div>

      <template #footer>
        <button
          type="button"
          :disabled="replaceBusy"
          class="min-h-[40px] px-4 py-2 rounded-[var(--radius-control)] bg-surface-container hover:bg-surface-container-high text-on-surface text-xs font-semibold transition-colors cursor-pointer"
          @click="replaceModalState = null"
        >
          {{ session.t('common.cancel') }}
        </button>
        <button
          type="button"
          :disabled="replaceBusy"
          class="min-h-[40px] px-4 py-2 rounded-[var(--radius-control)] bg-primary text-on-primary text-xs font-semibold hover:brightness-95 transition-all disabled:opacity-50 cursor-pointer"
          @click="submitReplaceTenant"
        >
          {{ session.t('profile.residents.replaceBtn') }}
        </button>
      </template>
    </BaseModal>

    <!-- Modal: Remove Tenant Confirmation via BaseConfirmDialog -->
    <BaseConfirmDialog
      :open="Boolean(removeModalState)"
      :title="session.t('profile.residents.removeModalTitle')"
      :message="
        removeModalState
          ? session.t('profile.residents.removeModalDesc', {
              label: removeModalState.resident.display_label,
            })
          : ''
      "
      :confirm-label="session.t('profile.residents.removeBtn')"
      :cancel-label="session.t('common.cancel')"
      tone="danger"
      :busy="removeBusy"
      @confirm="confirmRemoveTenant"
      @cancel="removeModalState = null"
    />
  </section>
</template>
