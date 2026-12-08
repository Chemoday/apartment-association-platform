<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { RouterLink, useRouter } from 'vue-router'
import { asApiErrorLike } from '@/api/client.js'
import type {
  AuthMethod,
  DeviceKind,
  PasswordRemove,
  PasswordUpdate,
  SessionView,
} from '@/api/schema.js'
import { useSessionStore } from '@/stores/session.js'
import {
  endAllSessions,
  endSession,
  getPasswordStatus,
  listSessions,
  removePassword,
  setPassword,
} from '@/api/endpoints/auth.js'
import { localizeError } from '@/locales/index.js'
import { removeThisBrowserPush } from '@/utils/webpush.js'
import { formatRelativeTime, formatShortDate } from '@/utils/dates.js'
import BaseConfirmDialog from '@/components/base/BaseConfirmDialog.vue'
import BaseSkeleton from '@/components/base/BaseSkeleton.vue'
import ErrorCard from '@/components/domain/ErrorCard.vue'
import SettingsShellTabs from './components/SettingsShellTabs.vue'

type PasswordFormMode = '' | 'set' | 'change' | 'remove'

const MIN_PASSWORD_LENGTH = 15

const router = useRouter()
const session = useSessionStore()

const sessions = ref<SessionView[]>([])
const loading = ref(false)
const loadError = ref<unknown>(null)
const busyId = ref('')
const showConfirmAllModal = ref(false)
const showConfirmCurrentModal = ref(false)
const endingAll = ref(false)
const demoPreviewSessions = ref(false)
const quickDemoSigningIn = ref(false)

const hasPassword = ref(false)
const passwordLoading = ref(false)
const passwordLoadError = ref<unknown>(null)
const passwordFormMode = ref<PasswordFormMode>('')
const newPassword = ref('')
const currentPassword = ref('')
const showNewPassword = ref(false)
const needsReauth = ref(false)
const passwordFieldError = ref('')
const currentPasswordError = ref('')
const passwordSaving = ref(false)
const passwordToast = ref('')

let isUnmounted = false
let toastTimerId: ReturnType<typeof setTimeout> | null = null
let passwordSeq = 0
let sessionsSeq = 0
let passwordCtrl: AbortController | null = null
let sessionsCtrl: AbortController | null = null

const normalizedNewPasswordLength = computed(() =>
  (newPassword.value || '').normalize('NFKC').length,
)

const currentRoleLabel = computed(() =>
  session.t(`buildingRole.${session.buildingRole || 'USER'}`),
)

function abortCtrl(ctrl: AbortController | null) {
  if (ctrl) {
    try {
      ctrl.abort()
    } catch {
      /* ignore */
    }
  }
}

function showPasswordToast(msg: string) {
  passwordToast.value = msg
  if (toastTimerId !== null) clearTimeout(toastTimerId)
  toastTimerId = setTimeout(() => {
    toastTimerId = null
    if (passwordToast.value === msg) {
      passwordToast.value = ''
    }
  }, 5000)
}

function seedDemoPreviewSessions() {
  const nowIso = new Date().toISOString()
  sessions.value = [
    {
      session_id: 'demo-session-1',
      device_kind: 'DESKTOP_BROWSER',
      auth_method: 'MAGIC_LINK',
      authenticated_at: nowIso,
      last_used_at: nowIso,
      current: true,
    },
    {
      session_id: 'demo-session-2',
      device_kind: 'MOBILE_BROWSER',
      auth_method: 'MAGIC_LINK',
      authenticated_at: '2026-10-28T18:30:00Z',
      last_used_at: '2026-10-30T11:20:00Z',
      current: false,
    },
  ]
}

async function loadPasswordStatus() {
  if (isUnmounted) return
  abortCtrl(passwordCtrl)
  passwordCtrl = null
  if (!session.isSignedIn) {
    hasPassword.value = false
    passwordFormMode.value = ''
    return
  }
  const seq = ++passwordSeq
  const ctrl = new AbortController()
  passwordCtrl = ctrl
  const startRev = session.sessionRevision

  passwordLoading.value = true
  passwordLoadError.value = null
  try {
    const res = await getPasswordStatus({ signal: ctrl.signal })
    if (isUnmounted || seq !== passwordSeq || session.sessionRevision !== startRev) return
    hasPassword.value = Boolean(res?.is_set)
  } catch (err: unknown) {
    if (isUnmounted || seq !== passwordSeq) return
    const apiErr = asApiErrorLike(err)
    if (apiErr.name === 'AbortError' || apiErr.errorCode === 'REQUEST_ABORTED') return
    passwordLoadError.value = err
  } finally {
    if (seq === passwordSeq) {
      passwordLoading.value = false
      if (passwordCtrl === ctrl) passwordCtrl = null
    }
  }
}

async function loadSessions() {
  if (isUnmounted) return
  abortCtrl(sessionsCtrl)
  sessionsCtrl = null
  if (!session.isSignedIn) {
    if (demoPreviewSessions.value) {
      seedDemoPreviewSessions()
    } else {
      sessions.value = []
    }
    return
  }
  const seq = ++sessionsSeq
  const ctrl = new AbortController()
  sessionsCtrl = ctrl
  const startRev = session.sessionRevision

  loading.value = true
  loadError.value = null
  try {
    const res = await listSessions({ signal: ctrl.signal })
    if (isUnmounted || seq !== sessionsSeq || session.sessionRevision !== startRev) return
    sessions.value = Array.isArray(res) ? res : []
  } catch (err: unknown) {
    if (isUnmounted || seq !== sessionsSeq) return
    const apiErr = asApiErrorLike(err)
    if (apiErr.name === 'AbortError' || apiErr.errorCode === 'REQUEST_ABORTED') return
    loadError.value = err
  } finally {
    if (seq === sessionsSeq) {
      loading.value = false
      if (sessionsCtrl === ctrl) sessionsCtrl = null
    }
  }
}

async function loadAllSecurityData() {
  await Promise.all([loadPasswordStatus(), loadSessions()])
}

function openPasswordForm(mode: PasswordFormMode) {
  passwordFormMode.value = mode
  newPassword.value = ''
  currentPassword.value = ''
  showNewPassword.value = false
  needsReauth.value = false
  passwordFieldError.value = ''
  currentPasswordError.value = ''
}

function cancelPasswordForm() {
  passwordFormMode.value = ''
  newPassword.value = ''
  currentPassword.value = ''
  showNewPassword.value = false
  needsReauth.value = false
  passwordFieldError.value = ''
  currentPasswordError.value = ''
}

async function handleSubmitSetOrChangePassword() {
  if (passwordSaving.value) return
  passwordFieldError.value = ''
  currentPasswordError.value = ''

  const normalized = (newPassword.value || '').normalize('NFKC')
  if (!normalized || normalized.length < MIN_PASSWORD_LENGTH) {
    passwordFieldError.value = session.t('errors.PASSWORD_TOO_WEAK_TOO_SHORT')
    return
  }
  if (normalized.length > 128) {
    passwordFieldError.value = session.t('errors.PASSWORD_TOO_WEAK_TOO_LONG')
    return
  }

  passwordSaving.value = true
  try {
    const body: PasswordUpdate = { new_password: newPassword.value }
    if (currentPassword.value) {
      body.current_password = currentPassword.value
    }
    await setPassword(body)
    hasPassword.value = true
    cancelPasswordForm()
    showPasswordToast(session.t('security.password.savedSessionsClosedToast'))
    await loadSessions()
  } catch (err: unknown) {
    const apiErr = asApiErrorLike(err)
    const code = apiErr.errorCode || apiErr.payload?.error_code
    if (apiErr.status === 422 && code === 'PASSWORD_TOO_WEAK') {
      passwordFieldError.value = localizeError(apiErr)
    } else if (apiErr.status === 403 && code === 'REAUTHENTICATION_REQUIRED') {
      if (needsReauth.value && currentPassword.value) {
        currentPasswordError.value = session.t('errors.REAUTHENTICATION_REQUIRED')
      }
      needsReauth.value = true
    } else if (apiErr.status === 429 || code === 'RATE_LIMITED') {
      const msg = localizeError(apiErr)
      if (needsReauth.value) {
        currentPasswordError.value = msg
      } else {
        passwordFieldError.value = msg
      }
    } else if (apiErr.status === 401 && code === 'INVALID_CREDENTIALS') {
      needsReauth.value = true
      currentPasswordError.value = session.t('auth.login.invalidCredentials')
    } else {
      passwordFieldError.value = localizeError(apiErr)
    }
  } finally {
    passwordSaving.value = false
  }
}

async function handleConfirmRemovePassword() {
  if (passwordSaving.value) return
  passwordFieldError.value = ''
  currentPasswordError.value = ''

  passwordSaving.value = true
  try {
    const body: PasswordRemove = {}
    if (currentPassword.value) {
      body.current_password = currentPassword.value
    }
    await removePassword(body)
    hasPassword.value = false
    cancelPasswordForm()
    showPasswordToast(session.t('security.password.removedSessionsClosedToast'))
    await loadSessions()
  } catch (err: unknown) {
    const apiErr = asApiErrorLike(err)
    const code = apiErr.errorCode || apiErr.payload?.error_code
    if (apiErr.status === 403 && code === 'REAUTHENTICATION_REQUIRED') {
      if (needsReauth.value && currentPassword.value) {
        currentPasswordError.value = session.t('errors.REAUTHENTICATION_REQUIRED')
      }
      needsReauth.value = true
    } else if (apiErr.status === 429 || code === 'RATE_LIMITED') {
      const msg = localizeError(apiErr)
      if (needsReauth.value) {
        currentPasswordError.value = msg
      } else {
        passwordFieldError.value = msg
      }
    } else if (apiErr.status === 401 && code === 'INVALID_CREDENTIALS') {
      needsReauth.value = true
      currentPasswordError.value = session.t('auth.login.invalidCredentials')
    } else {
      passwordFieldError.value = localizeError(apiErr)
    }
  } finally {
    passwordSaving.value = false
  }
}

async function handleQuickDemoSignIn() {
  if (quickDemoSigningIn.value) return
  quickDemoSigningIn.value = true
  try {
    await session.signInAsDemoRole()
  } finally {
    quickDemoSigningIn.value = false
  }
}

function getDeviceIcon(deviceKind: DeviceKind | string | null | undefined): string {
  if (deviceKind === 'DESKTOP_BROWSER') return 'computer'
  if (deviceKind === 'MOBILE_BROWSER') return 'smartphone'
  return 'devices'
}

function getDeviceLabel(deviceKind: DeviceKind | string | null | undefined): string {
  return session.t(`security.deviceKinds.${deviceKind || 'UNKNOWN'}`)
}

function getMethodLabel(authMethod: AuthMethod | string | null | undefined): string {
  return session.t(`security.authMethods.${authMethod || 'MAGIC_LINK'}`)
}

async function handleConfirmCurrentDeviceSignOut() {
  if (busyId.value) return
  if (!session.isSignedIn && demoPreviewSessions.value) {
    showConfirmCurrentModal.value = false
    demoPreviewSessions.value = false
    sessions.value = []
    return
  }
  const currentRow = sessions.value.find((s) => s.current)
  busyId.value = currentRow?.session_id || 'current'
  try {
    await session.signOut()
    showConfirmCurrentModal.value = false
    router.push({ name: 'welcome' })
  } finally {
    busyId.value = ''
  }
}

async function handleSignOutRow(row: SessionView) {
  if (busyId.value) return
  if (row.current) {
    showConfirmCurrentModal.value = true
    return
  }
  if (!session.isSignedIn && demoPreviewSessions.value) {
    sessions.value = sessions.value.filter((s) => s.session_id !== row.session_id)
    return
  }

  busyId.value = row.session_id
  try {
    await endSession(row.session_id)
    sessions.value = sessions.value.filter((s) => s.session_id !== row.session_id)
  } catch (err: unknown) {
    const apiErr = asApiErrorLike(err)
    if (apiErr.status === 404 || apiErr.errorCode === 'SESSION_NOT_FOUND') {
      await loadSessions()
    } else {
      loadError.value = err
    }
  } finally {
    busyId.value = ''
  }
}

async function handleConfirmSignOutEverywhere() {
  if (endingAll.value) return
  if (!session.isSignedIn && demoPreviewSessions.value) {
    showConfirmAllModal.value = false
    demoPreviewSessions.value = false
    sessions.value = []
    return
  }
  endingAll.value = true
  try {
    await removeThisBrowserPush().catch(() => {})
    await endAllSessions()
    showConfirmAllModal.value = false
    session.resetAfterSessionEnd()
    router.push({ name: 'welcome' })
  } catch (err: unknown) {
    showConfirmAllModal.value = false
    loadError.value = err
  } finally {
    endingAll.value = false
  }
}

function toggleDemoPreviewSessions() {
  demoPreviewSessions.value = !demoPreviewSessions.value
  loadSessions()
}

function goToLogin() {
  router.push({ name: 'login', query: { tab: 'link' } })
}

onMounted(loadAllSecurityData)

watch(
  () => [session.isSignedIn, session.sessionRevision],
  () => {
    loadAllSecurityData()
  },
)

onBeforeUnmount(() => {
  isUnmounted = true
  passwordSeq += 1
  sessionsSeq += 1
  abortCtrl(passwordCtrl)
  abortCtrl(sessionsCtrl)
  passwordCtrl = null
  sessionsCtrl = null
  if (toastTimerId !== null) {
    clearTimeout(toastTimerId)
    toastTimerId = null
  }
})
</script>

<template>
  <div class="w-full max-w-[960px] mx-auto px-3 sm:px-gutter py-space-lg space-y-6">
    <!-- Page Header -->
    <div class="flex flex-col gap-4">
      <div class="flex flex-col sm:flex-row sm:items-end justify-between gap-4">
        <div class="flex flex-col gap-1">
          <span class="font-label-md text-xs uppercase tracking-wider text-secondary font-semibold">
            {{ session.t('security.kicker') }}
          </span>
          <h1 class="font-headline-xl text-2xl sm:text-3xl font-bold text-on-surface tracking-tight">
            {{ session.t('security.title') }}
          </h1>
          <p class="text-sm text-on-surface-variant">
            {{ session.t('security.subtitle') }}
          </p>
        </div>

        <SettingsShellTabs />
      </div>

      <!-- Demo Preview Toggle for Active Sessions -->
      <button
        v-if="!session.isSignedIn && session.isDemoMode"
        type="button"
        class="min-h-[40px] self-start px-3.5 py-2 rounded-[var(--radius-control)] border text-xs font-semibold transition-colors inline-flex items-center gap-2 cursor-pointer"
        :class="
          demoPreviewSessions
            ? 'border-primary bg-primary-fixed/40 text-on-surface'
            : 'border-outline-variant/45 bg-surface-container-low text-on-surface hover:bg-surface-container'
        "
        @click="toggleDemoPreviewSessions"
      >
        <span class="px-1.5 py-0.5 rounded bg-tertiary-container text-on-tertiary-container text-[10px] font-bold uppercase">
          DEMO
        </span>
        <span>{{ session.t('security.demoPreviewToggle') }}</span>
      </button>
    </div>

    <!-- Password Toast / Banner -->
    <div
      v-if="passwordToast"
      class="rounded-[var(--radius-control)] bg-secondary-container text-on-secondary-container px-4 py-3 text-xs font-semibold flex items-center justify-between gap-3"
    >
      <div class="flex items-center gap-2">
        <span class="material-symbols-outlined text-[18px]" aria-hidden="true">check_circle</span>
        <span>{{ passwordToast }}</span>
      </div>
      <button
        type="button"
        class="text-xs underline cursor-pointer"
        @click="passwordToast = ''"
      >
        {{ session.t('common.dismiss') }}
      </button>
    </div>

    <!-- Guided Section 1: Password Card -->
    <section
      v-if="session.isSignedIn"
      id="security-password-slot"
      class="rounded-[var(--radius-card)] bg-surface-container-lowest border border-outline-variant/45 p-4 sm:p-6 shadow-card space-y-5"
    >
      <div class="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
        <div class="space-y-1">
          <div class="flex flex-wrap items-center gap-2">
            <h2 class="font-headline-md text-lg font-bold text-on-surface">
              {{ session.t('security.password.title') }}
            </h2>
            <span
              v-if="!passwordLoading"
              class="px-2 py-0.5 rounded text-[11px] font-semibold"
              :class="
                hasPassword
                  ? 'bg-secondary-container text-on-secondary-container'
                  : 'bg-surface-container text-on-surface-variant'
              "
            >
              {{
                hasPassword
                  ? session.t('security.password.statusSet')
                  : session.t('security.password.statusNotSet')
              }}
            </span>
          </div>
          <p class="text-xs text-on-surface-variant">
            {{ session.t('security.password.subtitle') }}
          </p>
        </div>

        <div v-if="!passwordFormMode && !passwordLoading" class="flex flex-wrap items-center gap-2 shrink-0">
          <button
            v-if="!hasPassword"
            type="button"
            data-testid="security-set-password-btn"
            class="min-h-[40px] px-4 py-2 rounded-[var(--radius-control)] bg-primary text-on-primary font-label-md text-xs font-semibold hover:brightness-95 transition-all cursor-pointer"
            @click="openPasswordForm('set')"
          >
            {{ session.t('security.password.setBtn') }}
          </button>
          <template v-else>
            <button
              type="button"
              class="min-h-[40px] px-4 py-2 rounded-[var(--radius-control)] bg-surface-container hover:bg-surface-container-high text-on-surface font-label-md text-xs font-semibold transition-colors cursor-pointer"
              @click="openPasswordForm('change')"
            >
              {{ session.t('security.password.changeBtn') }}
            </button>
            <button
              type="button"
              class="min-h-[40px] px-4 py-2 rounded-[var(--radius-control)] text-error hover:bg-error-container/30 font-label-md text-xs font-semibold transition-colors cursor-pointer"
              @click="openPasswordForm('remove')"
            >
              {{ session.t('security.password.removeBtn') }}
            </button>
          </template>
        </div>
      </div>

      <ErrorCard v-if="passwordLoadError" :error="passwordLoadError" @retry="loadPasswordStatus" />

      <!-- Set or Change Password Form -->
      <form
        v-if="passwordFormMode === 'set' || passwordFormMode === 'change'"
        class="pt-4 border-t border-outline-variant/35 space-y-4"
        novalidate
        @submit.prevent="handleSubmitSetOrChangePassword"
      >
        <div class="space-y-1.5">
          <div class="flex items-center justify-between gap-2">
            <label for="security-new-password" class="block font-label-md text-xs font-semibold text-on-surface">
              {{ session.t('security.password.newPasswordLabel') }}
            </label>
            <span
              data-testid="security-password-char-counter"
              class="font-mono text-[11px] font-semibold"
              :class="normalizedNewPasswordLength >= MIN_PASSWORD_LENGTH ? 'text-primary' : 'text-on-surface-variant'"
            >
              {{
                session.t('security.password.charCounter', {
                  count: normalizedNewPasswordLength,
                  min: MIN_PASSWORD_LENGTH,
                })
              }}
            </span>
          </div>

          <div class="flex items-center gap-2">
            <input
              id="security-new-password"
              v-model="newPassword"
              :type="showNewPassword ? 'text' : 'password'"
              autocomplete="new-password"
              minlength="15"
              maxlength="1024"
              data-testid="security-new-password-input"
              class="flex-1 min-h-[44px] px-3.5 py-2.5 rounded-[var(--radius-control)] bg-surface-container-low border border-outline-variant/60 text-sm text-on-surface focus:outline-none focus:border-primary"
              @input="passwordFieldError = ''"
            />
            <button
              type="button"
              data-testid="security-toggle-password-btn"
              class="min-h-[44px] px-3 rounded-[var(--radius-control)] border border-outline-variant/50 bg-surface-container-low hover:bg-surface-container text-xs font-semibold text-on-surface cursor-pointer shrink-0"
              @click="showNewPassword = !showNewPassword"
            >
              {{
                showNewPassword
                  ? session.t('security.password.hidePassword')
                  : session.t('security.password.showPassword')
              }}
            </button>
          </div>
          <p class="text-xs text-on-surface-variant">
            {{ session.t('security.password.hintMinLength') }}
          </p>
          <p v-if="passwordFieldError" class="text-xs font-medium text-error">
            {{ passwordFieldError }}
          </p>
        </div>

        <!-- Step-up Re-authentication (403 REAUTHENTICATION_REQUIRED) -->
        <div
          v-if="needsReauth"
          class="rounded-[var(--radius-control)] bg-surface-container-low border border-outline-variant/45 p-4 space-y-3"
        >
          <p class="text-xs text-on-surface font-medium">
            {{ session.t('security.password.reauthPrompt') }}
          </p>
          <div class="space-y-1.5">
            <label for="security-current-password" class="block font-label-md text-xs font-semibold text-on-surface">
              {{ session.t('security.password.currentPasswordLabel') }}
            </label>
            <input
              id="security-current-password"
              v-model="currentPassword"
              type="password"
              autocomplete="current-password"
              class="w-full min-h-[44px] px-3.5 py-2 rounded-[var(--radius-control)] bg-surface-container-lowest border border-outline-variant/60 text-sm text-on-surface focus:outline-none focus:border-primary"
              @input="currentPasswordError = ''"
            />
            <p v-if="currentPasswordError" class="text-xs font-medium text-error">
              {{ currentPasswordError }}
            </p>
          </div>
          <button
            type="button"
            class="text-xs font-semibold text-primary hover:underline cursor-pointer"
            @click="goToLogin"
          >
            {{ session.t('security.password.sendLinkInsteadBtn') }}
          </button>
        </div>

        <!-- Explicit upfront warning that saving closes other sessions -->
        <div
          data-testid="security-sessions-signout-warning"
          class="rounded-[var(--radius-control)] border border-[var(--color-warning-border)] bg-[var(--color-warning-container)] px-3.5 py-2.5 text-xs text-[var(--color-on-warning-container)] flex items-center gap-2"
        >
          <span class="material-symbols-outlined text-[16px] shrink-0" aria-hidden="true">info</span>
          <span>{{ session.t('security.password.sessionsSignOutWarning') }}</span>
        </div>

        <div class="flex items-center justify-end gap-2.5">
          <button
            type="button"
            :disabled="passwordSaving"
            class="min-h-[40px] px-4 py-2 rounded-[var(--radius-control)] bg-surface-container hover:bg-surface-container-high text-on-surface text-xs font-semibold transition-colors cursor-pointer"
            @click="cancelPasswordForm"
          >
            {{ session.t('common.cancel') }}
          </button>
          <button
            type="submit"
            :disabled="passwordSaving"
            class="min-h-[40px] px-4 py-2 rounded-[var(--radius-control)] bg-primary text-on-primary text-xs font-semibold hover:brightness-95 transition-all disabled:opacity-50 cursor-pointer"
          >
            {{ session.t('common.save') }}
          </button>
        </div>
      </form>

      <!-- Remove Password Confirmation -->
      <div
        v-else-if="passwordFormMode === 'remove'"
        class="pt-4 border-t border-outline-variant/35 space-y-4"
      >
        <p class="text-sm text-on-surface-variant">
          {{ session.t('security.password.removeConfirmText') }}
        </p>

        <p v-if="passwordFieldError" class="text-xs font-medium text-error">
          {{ passwordFieldError }}
        </p>

        <!-- Step-up Re-authentication for Remove Password -->
        <div
          v-if="needsReauth"
          class="rounded-[var(--radius-control)] bg-surface-container-low border border-outline-variant/45 p-4 space-y-3"
        >
          <p class="text-xs text-on-surface font-medium">
            {{ session.t('security.password.reauthPrompt') }}
          </p>
          <div class="space-y-1.5">
            <label for="security-remove-current-password" class="block font-label-md text-xs font-semibold text-on-surface">
              {{ session.t('security.password.currentPasswordLabel') }}
            </label>
            <input
              id="security-remove-current-password"
              v-model="currentPassword"
              type="password"
              autocomplete="current-password"
              class="w-full min-h-[44px] px-3.5 py-2 rounded-[var(--radius-control)] bg-surface-container-lowest border border-outline-variant/60 text-sm text-on-surface focus:outline-none focus:border-primary"
              @input="currentPasswordError = ''"
            />
            <p v-if="currentPasswordError" class="text-xs font-medium text-error">
              {{ currentPasswordError }}
            </p>
          </div>
          <button
            type="button"
            class="text-xs font-semibold text-primary hover:underline cursor-pointer"
            @click="goToLogin"
          >
            {{ session.t('security.password.sendLinkInsteadBtn') }}
          </button>
        </div>

        <div
          class="rounded-[var(--radius-control)] border border-[var(--color-warning-border)] bg-[var(--color-warning-container)] px-3.5 py-2.5 text-xs text-[var(--color-on-warning-container)] flex items-center gap-2"
        >
          <span class="material-symbols-outlined text-[16px] shrink-0" aria-hidden="true">info</span>
          <span>{{ session.t('security.password.sessionsSignOutWarning') }}</span>
        </div>

        <div class="flex items-center justify-end gap-2.5">
          <button
            type="button"
            :disabled="passwordSaving"
            class="min-h-[40px] px-4 py-2 rounded-[var(--radius-control)] bg-surface-container hover:bg-surface-container-high text-on-surface text-xs font-semibold transition-colors cursor-pointer"
            @click="cancelPasswordForm"
          >
            {{ session.t('common.cancel') }}
          </button>
          <button
            type="button"
            :disabled="passwordSaving"
            class="min-h-[40px] px-4 py-2 rounded-[var(--radius-control)] bg-error text-on-error text-xs font-semibold hover:opacity-95 transition-opacity disabled:opacity-50 cursor-pointer"
            @click="handleConfirmRemovePassword"
          >
            {{ session.t('security.password.removeBtn') }}
          </button>
        </div>
      </div>
    </section>

    <!-- Demo Mode Placeholder -->
    <div
      v-if="!session.isSignedIn && !demoPreviewSessions"
      class="rounded-[var(--radius-card)] bg-surface-container-lowest border border-outline-variant/45 p-6 sm:p-8 shadow-card flex flex-col sm:flex-row sm:items-center justify-between gap-4"
    >
      <div class="space-y-1">
        <h2 class="font-headline-md text-lg font-bold text-on-surface">
          {{ session.t('security.whereSignedInTitle') }}
        </h2>
        <p class="text-sm text-on-surface-variant">
          {{ session.t('security.demoPlaceholder') }}
        </p>
      </div>
      <div class="flex flex-wrap items-center gap-2.5 shrink-0">
        <button
          type="button"
          :disabled="quickDemoSigningIn"
          class="min-h-[40px] px-4 py-2.5 rounded-[var(--radius-control)] bg-secondary-container text-on-secondary-container font-label-md text-xs font-semibold hover:brightness-95 transition-all disabled:opacity-50 cursor-pointer"
          @click="handleQuickDemoSignIn"
        >
          {{ session.t('auth.demoQuickSignIn.btn', { role: currentRoleLabel }) }}
        </button>
        <button
          type="button"
          class="min-h-[40px] px-5 py-2.5 rounded-[var(--radius-control)] bg-primary text-on-primary font-label-lg text-sm font-semibold hover:brightness-95 transition-all whitespace-nowrap shrink-0 cursor-pointer"
          @click="goToLogin"
        >
          {{ session.t('auth.signInLink') }}
        </button>
      </div>
    </div>

    <!-- Guided Section 2: Active Sessions Card -->
    <section
      v-else
      class="rounded-[var(--radius-card)] bg-surface-container-lowest border border-outline-variant/45 p-4 sm:p-6 shadow-card space-y-6"
    >
      <div class="space-y-1">
        <h2 class="font-headline-md text-lg font-bold text-on-surface">
          {{ session.t('security.whereSignedInTitle') }}
        </h2>
        <p class="text-xs text-on-surface-variant">
          {{ session.t('security.whereSignedInSubtitle') }}
        </p>
      </div>

      <ErrorCard v-if="loadError" :error="loadError" @retry="loadSessions" />

      <div v-if="loading && !sessions.length" class="space-y-3">
        <BaseSkeleton class="h-16 w-full rounded-[var(--radius-control)]" />
        <BaseSkeleton class="h-16 w-full rounded-[var(--radius-control)]" />
      </div>

      <div v-else class="divide-y divide-outline-variant/35 border-t border-b border-outline-variant/35">
        <div
          v-for="row in sessions"
          :key="row.session_id"
          class="py-4 flex flex-col sm:flex-row sm:items-center justify-between gap-3"
        >
          <div class="flex items-start gap-3.5 min-w-0">
            <div class="w-10 h-10 rounded-[var(--radius-control)] bg-surface-container flex items-center justify-center text-on-surface shrink-0">
              <span class="material-symbols-outlined text-[20px]" aria-hidden="true">
                {{ getDeviceIcon(row.device_kind) }}
              </span>
            </div>

            <div class="space-y-0.5 min-w-0">
              <div class="flex flex-wrap items-center gap-2">
                <span class="font-label-lg text-sm font-semibold text-on-surface">
                  {{ getDeviceLabel(row.device_kind) }}
                </span>
                <span
                  v-if="row.current"
                  class="px-2 py-0.5 rounded bg-secondary-container text-on-secondary-container text-[11px] font-semibold"
                >
                  {{ session.t('security.thisDevice') }}
                </span>
              </div>
              <p class="text-xs text-on-surface-variant">
                {{
                  session.t('security.signedInWith', {
                    date: formatShortDate(row.authenticated_at, session.lang),
                    method: getMethodLabel(row.auth_method),
                  })
                }}
                <span aria-hidden="true"> · </span>
                <span class="font-mono tabular-nums">
                  {{
                    session.t('security.lastActive', {
                      time: formatRelativeTime(row.last_used_at, session.lang),
                    })
                  }}
                </span>
              </p>
            </div>
          </div>

          <button
            v-if="row.current"
            type="button"
            data-testid="security-signout-current-btn"
            :disabled="Boolean(busyId)"
            class="min-h-[40px] self-start sm:self-center px-3 py-1.5 rounded-[var(--radius-control)] border border-outline-variant/60 bg-surface-container-low hover:bg-surface-container text-xs font-semibold text-on-surface transition-colors disabled:opacity-50 whitespace-nowrap shrink-0 cursor-pointer"
            @click="handleSignOutRow(row)"
          >
            {{ session.t('security.signOutThisDeviceBtn') }}
          </button>
          <button
            v-else
            type="button"
            :data-testid="`security-signout-remote-${row.session_id}`"
            :disabled="busyId === row.session_id"
            class="min-h-[40px] self-start sm:self-center px-3 py-1.5 rounded-[var(--radius-control)] text-xs font-semibold text-error hover:bg-error-container/30 transition-colors disabled:opacity-50 whitespace-nowrap shrink-0 cursor-pointer"
            @click="handleSignOutRow(row)"
          >
            {{ session.t('security.signOutRemoteBtn') }}
          </button>
        </div>
      </div>

      <!-- Sign Out Everywhere + Clickable Notifications Cross-Link -->
      <div class="pt-2 space-y-3">
        <button
          type="button"
          data-testid="security-signout-everywhere-btn"
          class="min-h-[40px] px-4 py-2 rounded-[var(--radius-control)] border border-error text-error hover:bg-error-container/25 font-label-md text-xs font-semibold transition-colors cursor-pointer"
          @click="showConfirmAllModal = true"
        >
          {{ session.t('security.signOutEverywhereBtn') }}
        </button>

        <p class="text-xs text-on-surface-variant leading-relaxed">
          {{ session.t('security.linkedChatsNote') }}
          <RouterLink
            data-testid="security-notifications-crosslink"
            :to="{ name: 'settings-notifications' }"
            class="font-semibold text-primary underline hover:no-underline ml-1"
          >
            {{ session.t('security.linkedChatsLinkText') }}
          </RouterLink>.
        </p>
      </div>
    </section>

    <!-- Current-Device Sign-Out Confirmation -->
    <BaseConfirmDialog
      :open="showConfirmCurrentModal"
      :title="session.t('security.confirmCurrentDeviceTitle')"
      :message="session.t('security.confirmCurrentDeviceText')"
      :confirm-label="session.t('security.signOutThisDeviceBtn')"
      :cancel-label="session.t('common.cancel')"
      tone="primary"
      :busy="Boolean(busyId)"
      @confirm="handleConfirmCurrentDeviceSignOut"
      @cancel="showConfirmCurrentModal = false"
    />

    <!-- Confirmation Modal for Sign Out Everywhere via BaseConfirmDialog -->
    <BaseConfirmDialog
      :open="showConfirmAllModal"
      :title="session.t('security.confirmEverywhereTitle')"
      :message="session.t('security.confirmEverywhereText')"
      :confirm-label="session.t('security.signOutEverywhereBtn')"
      :cancel-label="session.t('common.cancel')"
      tone="danger"
      :busy="endingAll"
      @confirm="handleConfirmSignOutEverywhere"
      @cancel="showConfirmAllModal = false"
    />
  </div>
</template>
