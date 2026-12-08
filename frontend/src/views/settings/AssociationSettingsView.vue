<script setup lang="ts">
import { ref, computed, watch, onMounted, onBeforeUnmount, nextTick } from 'vue'
import { useRoute } from 'vue-router'
import { asApiErrorLike } from '@/api/client.js'
import type { CategoryUsage, FileUsage, SettingView, SettingsUpdate } from '@/api/schema.js'
import { useSessionStore } from '@/stores/session.js'
import { useRole } from '@/composables/useRole.js'
import { getSettings, updateSettings } from '@/api/endpoints/settings.js'
import { refreshChatState } from '@/composables/useChatState.js'
import { refreshTranslationState } from '@/composables/useTranslation.js'
import { getFileUsage } from '@/api/endpoints/files.js'
import { localizeError } from '@/locales/index.js'
import { formatDateTime } from '@/utils/dates.js'
import {
  formatStorageBytes,
  clampUsedPercent,
  resolveStorageCategoryKey,
} from '@/utils/storage.js'
import {
  groupSettingsByPrefix,
  buildInitialDraftState,
  computeSettingsDiff,
  extractSettingFieldErrors,
  isDisablingChatSetting,
  type SettingDraftValue,
} from '@/utils/associationSettings.js'
import BaseModal from '@/components/base/BaseModal.vue'
import BaseConfirmDialog from '@/components/base/BaseConfirmDialog.vue'
import ErrorCard from '@/components/domain/ErrorCard.vue'
import BuildingRegisterCard from './components/BuildingRegisterCard.vue'
import { useUnsavedChangesGuard } from '@/composables/useUnsavedChangesGuard.js'

interface SettingFieldError {
  type: string
  message: string
}

interface BuildingRegisterCardHandle {
  scrollIntoViewIfHash?: () => void
  isDirty?: boolean
}

const route = useRoute()
const session = useSessionStore()
const { isChairman, canViewAssociationSettings } = useRole()

const settings = ref<SettingView[]>([])
const draftValues = ref<Record<string, SettingDraftValue>>({})
const draftResets = ref<Record<string, boolean>>({})
const loading = ref(false)
const saving = ref(false)
const loadError = ref<unknown>(null)
const saveErrorBanner = ref('')
const saveSuccessBanner = ref('')
const fieldErrorMap = ref<Record<string, SettingFieldError>>({})
const confirmDisableChatOpen = ref(false)
const pendingConfirmedDiff = ref<SettingsUpdate['values'] | null>(null)
const errorBannerRef = ref<HTMLElement | null>(null)

const storageUsage = ref<FileUsage | null>(null)
const storageLoading = ref(false)
const storageError = ref<unknown>(null)
const storageSectionRef = ref<HTMLElement | null>(null)
const registerCardRef = ref<BuildingRegisterCardHandle | null>(null)

let requestSeq = 0
let saveSeq = 0
let storageSeq = 0
let getAbortController: AbortController | null = null
let saveAbortController: AbortController | null = null
let storageAbortController: AbortController | null = null

const groupedSettings = computed(() => groupSettingsByPrefix(settings.value))

const pendingDiff = computed(() =>
  computeSettingsDiff(settings.value, draftValues.value, draftResets.value),
)

const hasPendingChanges = computed(() => Object.keys(pendingDiff.value).length > 0)

const isDisablingChatDraft = computed(() =>
  isDisablingChatSetting(settings.value, pendingDiff.value),
)

const {
  showLeaveModal: showUnsavedLeaveModal,
  confirmLeave: confirmUnsavedLeave,
  cancelLeave: cancelUnsavedLeave,
} = useUnsavedChangesGuard(
  () => (hasPendingChanges.value || Boolean(registerCardRef.value?.isDirty)) && !saving.value,
)

const storagePercent = computed(() => clampUsedPercent(storageUsage.value?.used_percent))

const storageBarColorClass = computed(() => {
  if (storagePercent.value >= 90) return 'bg-error'
  if (storagePercent.value >= 70) return 'bg-tertiary'
  return 'bg-primary'
})

const storageBadgeClass = computed(() => {
  if (storagePercent.value >= 90) return 'bg-error-container text-on-error-container'
  if (storagePercent.value >= 70) return 'bg-tertiary-container text-on-tertiary-container'
  return 'bg-primary-fixed/50 text-primary'
})

function resolveStorageCategoryLabel(categoryName: string): string {
  const known = resolveStorageCategoryKey(categoryName)
  if (known) {
    return session.t(`associationSettings.storage.categories.${known}`)
  }
  return String(categoryName || '')
}

function computeCategoryPercent(cat: CategoryUsage | null | undefined): number {
  const used = Number(cat?.used_bytes || 0)
  const limit = Number(cat?.limit_bytes || 0)
  if (!Number.isFinite(limit) || limit <= 0) return 0
  return clampUsedPercent(Math.floor((used * 100) / limit))
}

function resolveGroupTitle(prefix: string): string {
  const key = `associationSettings.groups.${prefix}`
  const translated = session.t(key)
  return translated === key ? prefix : translated
}

function resolveSettingLabel(settingKey: string): string {
  const key = `associationSettings.items.${settingKey}.label`
  const translated = session.t(key)
  return translated === key ? settingKey : translated
}

function resolveSettingHelp(settingKey: string): string {
  const key = `associationSettings.items.${settingKey}.help`
  const translated = session.t(key)
  return translated === key ? '' : translated
}

function formatDefaultDisplay(setting: SettingView): string {
  if (setting.type === 'BOOLEAN') {
    return setting.default
      ? session.t('associationSettings.booleanOn')
      : session.t('associationSettings.booleanOff')
  }
  return String(setting.default)
}

function isSettingModifiedInDraft(setting: SettingView): boolean {
  return Object.prototype.hasOwnProperty.call(pendingDiff.value, setting.key)
}

function canResetSetting(setting: SettingView): boolean {
  if (!isChairman.value) return false
  if (draftResets.value[setting.key]) return false
  return !setting.is_default || isSettingModifiedInDraft(setting)
}

function handleIntegerInput(setting: SettingView, event: Event) {
  if (!isChairman.value) return
  const raw = (event.target as HTMLInputElement | null)?.value ?? ''
  draftResets.value = { ...draftResets.value, [setting.key]: false }
  draftValues.value = { ...draftValues.value, [setting.key]: raw }
  clearFieldError(setting.key)
}

function handleBooleanToggle(setting: SettingView) {
  if (!isChairman.value) return
  const currentVal = Boolean(draftValues.value[setting.key])
  draftResets.value = { ...draftResets.value, [setting.key]: false }
  draftValues.value = { ...draftValues.value, [setting.key]: !currentVal }
  clearFieldError(setting.key)
}

function markResetToDefault(setting: SettingView) {
  if (!isChairman.value) return
  clearFieldError(setting.key)
  if (!setting.is_default) {
    draftResets.value = { ...draftResets.value, [setting.key]: true }
    draftValues.value = { ...draftValues.value, [setting.key]: setting.default }
  } else {
    draftResets.value = { ...draftResets.value, [setting.key]: false }
    draftValues.value = { ...draftValues.value, [setting.key]: setting.value }
  }
}

function undoResetToDefault(setting: SettingView) {
  if (!isChairman.value) return
  clearFieldError(setting.key)
  draftResets.value = { ...draftResets.value, [setting.key]: false }
  draftValues.value = { ...draftValues.value, [setting.key]: setting.value }
}

function clearFieldError(settingKey: string) {
  if (fieldErrorMap.value[settingKey]) {
    const next = { ...fieldErrorMap.value }
    delete next[settingKey]
    fieldErrorMap.value = next
  }
  saveErrorBanner.value = ''
  saveSuccessBanner.value = ''
}

function resolveFieldErrorMessage(setting: SettingView): string {
  const err = fieldErrorMap.value[setting.key]
  if (!err) return ''
  if (setting.type === 'INTEGER') {
    if (err.type.includes('not_in_range') && setting.minimum !== null && setting.maximum !== null) {
      return session.t('associationSettings.fieldOutOfRange', {
        min: setting.minimum,
        max: setting.maximum,
      })
    }
    return session.t('associationSettings.fieldInvalidInteger')
  }
  if (setting.type === 'BOOLEAN') {
    return session.t('associationSettings.fieldInvalidBoolean')
  }
  return session.t('associationSettings.fieldInvalidGeneric')
}

function applyLoadedSettings(loadedList: SettingView[] | null | undefined) {
  settings.value = Array.isArray(loadedList) ? loadedList : []
  const initial = buildInitialDraftState(settings.value)
  draftValues.value = initial.values
  draftResets.value = initial.resets
  fieldErrorMap.value = {}
  confirmDisableChatOpen.value = false
  pendingConfirmedDiff.value = null
}

function scrollToStorageHashIfNeeded() {
  if (route.hash === '#storage') {
    nextTick(() => {
      storageSectionRef.value?.scrollIntoView?.({ behavior: 'smooth', block: 'start' })
    })
  }
}

async function fetchStorageUsage() {
  if (storageAbortController) {
    storageAbortController.abort()
    storageAbortController = null
  }
  if (!canViewAssociationSettings.value) {
    storageUsage.value = null
    storageError.value = null
    storageLoading.value = false
    return
  }

  const seq = ++storageSeq
  const controller = new AbortController()
  storageAbortController = controller
  storageLoading.value = true
  storageError.value = null

  try {
    const res = await getFileUsage({ signal: controller.signal })
    if (seq !== storageSeq) return
    storageUsage.value = res
    scrollToStorageHashIfNeeded()
    nextTick(() => registerCardRef.value?.scrollIntoViewIfHash?.())
  } catch (err: unknown) {
    const apiErr = asApiErrorLike(err)
    if (seq !== storageSeq || apiErr.name === 'AbortError' || apiErr.errorCode === 'REQUEST_ABORTED') {
      return
    }
    storageError.value = err
  } finally {
    if (seq === storageSeq) {
      storageLoading.value = false
      if (storageAbortController === controller) {
        storageAbortController = null
      }
    }
  }
}

async function fetchSettings() {
  const seq = ++requestSeq
  ++saveSeq
  if (getAbortController) {
    getAbortController.abort()
    getAbortController = null
  }
  if (saveAbortController) {
    saveAbortController.abort()
    saveAbortController = null
  }

  saving.value = false
  confirmDisableChatOpen.value = false
  pendingConfirmedDiff.value = null
  fieldErrorMap.value = {}
  saveErrorBanner.value = ''
  saveSuccessBanner.value = ''

  if (!canViewAssociationSettings.value) {
    settings.value = []
    draftValues.value = {}
    draftResets.value = {}
    loadError.value = null
    loading.value = false
    return
  }

  const expectedUserId = session.activeUserId
  const controller = new AbortController()
  getAbortController = controller
  loading.value = true
  loadError.value = null

  try {
    const res = await getSettings({ signal: controller.signal })
    if (seq !== requestSeq || session.activeUserId !== expectedUserId) return
    applyLoadedSettings(res?.settings || [])
    nextTick(() => registerCardRef.value?.scrollIntoViewIfHash?.())
  } catch (err: unknown) {
    const apiErr = asApiErrorLike(err)
    if (
      seq !== requestSeq ||
      session.activeUserId !== expectedUserId ||
      apiErr.name === 'AbortError' ||
      apiErr.errorCode === 'REQUEST_ABORTED'
    ) {
      return
    }
    loadError.value = err
  } finally {
    if (seq === requestSeq) {
      loading.value = false
      if (getAbortController === controller) {
        getAbortController = null
      }
    }
  }
}

function discardChanges() {
  const initial = buildInitialDraftState(settings.value)
  draftValues.value = initial.values
  draftResets.value = initial.resets
  fieldErrorMap.value = {}
  saveErrorBanner.value = ''
  saveSuccessBanner.value = ''
  confirmDisableChatOpen.value = false
  pendingConfirmedDiff.value = null
}

async function executeSave(diff: SettingsUpdate['values']): Promise<boolean> {
  if (!isChairman.value || !canViewAssociationSettings.value || saving.value) return false
  if (!diff || Object.keys(diff).length === 0) return false

  if (saveAbortController) {
    saveAbortController.abort()
    saveAbortController = null
  }

  const mySaveSeq = ++saveSeq
  const myRequestSeq = requestSeq
  const expectedUserId = session.activeUserId
  const controller = new AbortController()
  saveAbortController = controller

  saving.value = true
  saveErrorBanner.value = ''
  saveSuccessBanner.value = ''
  fieldErrorMap.value = {}

  try {
    const res = await updateSettings({ values: diff }, { signal: controller.signal })
    if (
      mySaveSeq !== saveSeq ||
      myRequestSeq !== requestSeq ||
      session.activeUserId !== expectedUserId ||
      !isChairman.value ||
      !canViewAssociationSettings.value
    ) {
      return false
    }
    applyLoadedSettings(res?.settings || [])
    if (Object.prototype.hasOwnProperty.call(diff, 'chat.enabled')) {
      refreshChatState()
    }
    if (Object.prototype.hasOwnProperty.call(diff, 'translation.enabled')) {
      refreshTranslationState()
    }
    saveSuccessBanner.value = session.t('associationSettings.savedBanner')
    return true
  } catch (err: unknown) {
    const apiErr = asApiErrorLike(err)
    if (
      mySaveSeq !== saveSeq ||
      myRequestSeq !== requestSeq ||
      session.activeUserId !== expectedUserId ||
      !isChairman.value ||
      !canViewAssociationSettings.value ||
      apiErr.name === 'AbortError' ||
      apiErr.errorCode === 'REQUEST_ABORTED'
    ) {
      return false
    }
    if (apiErr.status === 422 || apiErr.errorCode === 'VALIDATION_ERROR') {
      fieldErrorMap.value = extractSettingFieldErrors(err)
      saveErrorBanner.value = session.t('associationSettings.validationBanner')
    } else {
      saveErrorBanner.value = localizeError(apiErr, {}, session.locale)
    }
    return false
  } finally {
    if (mySaveSeq === saveSeq) {
      saving.value = false
      if (saveAbortController === controller) {
        saveAbortController = null
      }
    }
  }
}

async function saveChanges() {
  if (!isChairman.value || !canViewAssociationSettings.value || saving.value) return
  const diff = pendingDiff.value
  if (Object.keys(diff).length === 0) return

  if (isDisablingChatSetting(settings.value, diff)) {
    pendingConfirmedDiff.value = { ...diff }
    confirmDisableChatOpen.value = true
    return
  }

  await executeSave(diff)
}

function cancelDisableChatConfirm() {
  if (saving.value) return
  confirmDisableChatOpen.value = false
  pendingConfirmedDiff.value = null
}

async function confirmDisableChatSave() {
  if (!isChairman.value || !canViewAssociationSettings.value || saving.value) return
  const diff = pendingConfirmedDiff.value || pendingDiff.value
  const ok = await executeSave(diff)
  if (!ok) {
    confirmDisableChatOpen.value = false
    pendingConfirmedDiff.value = null
    if (saveErrorBanner.value) {
      await nextTick()
      errorBannerRef.value?.scrollIntoView?.({ behavior: 'smooth', block: 'nearest' })
    }
  }
}

watch(
  [() => session.activeUserId, () => session.sessionRevision],
  () => {
    storageUsage.value = null
    storageError.value = null
    fetchSettings()
    fetchStorageUsage()
  },
)

watch(
  () => route.hash,
  (newHash) => {
    if (newHash === '#storage') {
      scrollToStorageHashIfNeeded()
    }
  },
)

onMounted(() => {
  fetchSettings()
  fetchStorageUsage()
  scrollToStorageHashIfNeeded()
})

onBeforeUnmount(() => {
  ++requestSeq
  ++saveSeq
  ++storageSeq
  if (getAbortController) {
    getAbortController.abort()
    getAbortController = null
  }
  if (saveAbortController) {
    saveAbortController.abort()
    saveAbortController = null
  }
  if (storageAbortController) {
    storageAbortController.abort()
    storageAbortController = null
  }
})
</script>

<template>
  <div class="w-full max-w-[1280px] mx-auto px-3 sm:px-gutter py-space-lg space-y-6">
    <!-- Page Header -->
    <header class="space-y-1.5">
      <p class="text-xs font-medium text-on-surface-variant tracking-wide">
        {{ session.t('associationSettings.kicker') }}
      </p>
      <h1 class="font-title-lg text-2xl sm:text-3xl font-bold text-on-surface tracking-tight">
        {{ session.t('associationSettings.title') }}
      </h1>
      <p class="font-body-md text-sm text-on-surface-variant max-w-2xl">
        {{ session.t('associationSettings.subtitle') }}
      </p>
    </header>

    <!-- Fail-Closed Role Guard -->
    <div
      v-if="!canViewAssociationSettings"
      data-testid="association-settings-forbidden"
      class="p-8 rounded-2xl bg-surface-container-lowest border border-surface-container text-center space-y-3"
      role="alert"
    >
      <div class="w-12 h-12 rounded-full bg-surface-container-high mx-auto flex items-center justify-center text-on-surface-variant">
        <span class="material-symbols-outlined text-[24px]" aria-hidden="true">lock</span>
      </div>
      <h2 class="font-bold text-base text-on-surface">
        {{ session.t('common.noAccessTitle') }}
      </h2>
      <p class="text-sm text-on-surface-variant max-w-md mx-auto">
        {{ session.t('associationSettings.forbiddenDesc') }}
      </p>
    </div>

    <template v-else>
      <!-- Board Read-Only Banner -->
      <div
        v-if="!isChairman"
        data-testid="association-settings-readonly-banner"
        class="bg-surface-container-low border border-surface-container rounded-xl px-4 py-3 flex items-start gap-3 text-sm text-on-surface-variant"
        role="status"
      >
        <span class="material-symbols-outlined text-[20px] text-primary shrink-0 mt-0.5">
          visibility
        </span>
        <p>{{ session.t('associationSettings.readOnlyNotice') }}</p>
      </div>

      <!-- Validation / Save Error Banner -->
      <div
        v-if="saveErrorBanner"
        ref="errorBannerRef"
        data-testid="association-settings-error-banner"
        class="bg-error-container/80 border border-error/30 text-on-error-container rounded-xl px-4 py-3 flex items-start gap-3 text-sm"
        role="alert"
      >
        <span class="material-symbols-outlined text-[20px] shrink-0 mt-0.5">error</span>
        <p class="font-medium">{{ saveErrorBanner }}</p>
      </div>

    <!-- Save Success Banner -->
    <div
      v-if="saveSuccessBanner"
      data-testid="association-settings-success-banner"
      class="bg-secondary-fixed/60 border border-secondary/30 text-on-secondary-fixed rounded-xl px-4 py-3 flex items-center gap-3 text-sm"
      role="status"
    >
      <span class="material-symbols-outlined text-[20px] shrink-0">check_circle</span>
      <p class="font-medium">{{ saveSuccessBanner }}</p>
    </div>

    <!-- Loading State -->
    <div
      v-if="loading"
      class="bg-surface-container-lowest border border-surface-container rounded-2xl p-6 space-y-4"
    >
      <div class="h-5 w-40 bg-surface-container animate-pulse rounded" />
      <div
        v-for="i in 3"
        :key="i"
        class="py-4 border-t border-surface-container flex items-center justify-between gap-4"
      >
        <div class="space-y-2 flex-1">
          <div class="h-4 w-64 bg-surface-container animate-pulse rounded" />
          <div class="h-3 w-96 max-w-full bg-surface-container animate-pulse rounded" />
        </div>
        <div class="h-9 w-24 bg-surface-container animate-pulse rounded-lg" />
      </div>
    </div>

    <!-- Load Error State -->
    <ErrorCard
      v-else-if="loadError"
      :error="loadError"
      @retry="fetchSettings"
    />

    <!-- Empty State -->
    <div
      v-else-if="groupedSettings.length === 0"
      class="bg-surface-container-lowest border border-surface-container rounded-2xl p-8 text-center text-sm text-on-surface-variant"
    >
      {{ session.t('associationSettings.empty') }}
    </div>

    <!-- Settings Form Grouped by Prefix -->
    <form v-else class="space-y-6" novalidate @submit.prevent="saveChanges">
      <section
        v-for="group in groupedSettings"
        :key="group.prefix"
        :data-testid="`settings-group-${group.prefix}`"
        class="bg-surface-container-lowest border border-surface-container rounded-2xl divide-y divide-surface-container"
      >
        <!-- Group Header -->
        <div class="px-5 py-4 flex items-center justify-between gap-4">
          <h2 class="font-title-md text-base font-semibold text-on-surface">
            {{ resolveGroupTitle(group.prefix) }}
          </h2>
          <span class="text-xs font-mono text-on-surface-variant">
            {{ group.prefix }}.*
          </span>
        </div>

        <!-- Settings Rows -->
        <div
          v-for="setting in group.settings"
          :key="setting.key"
          :data-testid="`setting-row-${setting.key}`"
          class="px-5 py-4 flex flex-col sm:flex-row sm:items-start justify-between gap-4 transition-colors"
          :class="fieldErrorMap[setting.key] ? 'bg-error-container/15' : ''"
        >
          <!-- Label, Help Text, Metadata & Reset Action -->
          <div class="space-y-1.5 flex-1 min-w-0">
            <div class="flex flex-wrap items-center gap-x-2 gap-y-1">
              <label
                :for="`setting-input-${setting.key}`"
                class="font-medium text-sm text-on-surface"
              >
                {{ resolveSettingLabel(setting.key) }}
              </label>

              <span
                v-if="draftResets[setting.key]"
                :data-testid="`setting-will-reset-${setting.key}`"
                class="text-xs text-primary font-medium"
              >
                · {{
                  session.t('associationSettings.willResetBadge', {
                    default: formatDefaultDisplay(setting),
                  })
                }}
              </span>
              <span
                v-else-if="setting.is_default && !isSettingModifiedInDraft(setting)"
                :data-testid="`setting-default-badge-${setting.key}`"
                class="text-xs text-on-surface-variant"
              >
                · {{ session.t('associationSettings.defaultBadge') }}
              </span>
              <span
                v-else-if="setting.updated_at && !isSettingModifiedInDraft(setting)"
                class="text-xs text-on-surface-variant tabular-nums"
              >
                · {{
                  session.t('associationSettings.updatedAtLabel', {
                    date: formatDateTime(setting.updated_at, session.locale),
                  })
                }}
              </span>
            </div>

            <p
              v-if="resolveSettingHelp(setting.key)"
              class="text-xs text-on-surface-variant leading-relaxed"
            >
              {{ resolveSettingHelp(setting.key) }}
            </p>

            <!-- Bounds / Default Hint & Reset Button -->
            <div class="flex flex-wrap items-center gap-x-3 gap-y-1 pt-0.5 text-xs text-on-surface-variant tabular-nums">
              <span v-if="setting.type === 'INTEGER' && setting.minimum !== null && setting.maximum !== null">
                {{
                  session.t('associationSettings.boundsHint', {
                    min: setting.minimum,
                    max: setting.maximum,
                    default: setting.default,
                  })
                }}
              </span>
              <span v-else-if="setting.type === 'BOOLEAN'">
                {{
                  session.t('associationSettings.booleanDefaultHint', {
                    default: formatDefaultDisplay(setting),
                  })
                }}
              </span>

              <button
                v-if="canResetSetting(setting)"
                type="button"
                :data-testid="`setting-reset-btn-${setting.key}`"
                class="text-xs font-medium text-primary hover:underline focus-visible:outline-2 focus-visible:outline-primary rounded whitespace-nowrap shrink-0"
                @click="markResetToDefault(setting)"
              >
                {{ session.t('associationSettings.resetToDefaultBtn') }}
              </button>

              <button
                v-else-if="isChairman && draftResets[setting.key]"
                type="button"
                :data-testid="`setting-undo-reset-btn-${setting.key}`"
                class="text-xs font-medium text-on-surface-variant hover:text-on-surface hover:underline focus-visible:outline-2 focus-visible:outline-primary rounded whitespace-nowrap shrink-0"
                @click="undoResetToDefault(setting)"
              >
                {{ session.t('associationSettings.undoResetBtn') }}
              </button>
            </div>

            <!-- Pending Chat Disable Warning -->
            <p
              v-if="setting.key === 'chat.enabled' && isDisablingChatDraft"
              data-testid="chat-disable-pending-warning"
              class="text-xs font-medium text-error pt-1 flex items-center gap-1.5"
              role="note"
            >
              <span class="material-symbols-outlined text-[15px] shrink-0" aria-hidden="true">warning</span>
              <span>{{ session.t('associationSettings.chatDisableConfirm.pendingInlineWarning') }}</span>
            </p>

            <!-- Per-Field Validation Error Message -->
            <p
              v-if="fieldErrorMap[setting.key]"
              :data-testid="`setting-error-${setting.key}`"
              class="text-xs font-medium text-error pt-1"
              role="alert"
            >
              {{ resolveFieldErrorMessage(setting) }}
            </p>
          </div>

          <!-- Control Column by Setting Type -->
          <div class="sm:w-44 flex sm:justify-end items-center shrink-0">
            <!-- INTEGER Control -->
            <div v-if="setting.type === 'INTEGER'" class="w-full sm:w-28">
              <input
                :id="`setting-input-${setting.key}`"
                :data-testid="`setting-control-${setting.key}`"
                type="number"
                step="1"
                :min="setting.minimum ?? undefined"
                :max="setting.maximum ?? undefined"
                :value="draftValues[setting.key]"
                :disabled="!isChairman || saving"
                :aria-invalid="Boolean(fieldErrorMap[setting.key])"
                class="w-full px-3 py-2 rounded-lg border text-sm font-mono tabular-nums text-right bg-surface-container-lowest text-on-surface transition-colors focus:outline-none focus:ring-2 focus:ring-primary disabled:opacity-60 disabled:bg-surface-container-low"
                :class="
                  fieldErrorMap[setting.key]
                    ? 'border-error focus:ring-error'
                    : 'border-outline-variant'
                "
                @input="handleIntegerInput(setting, $event)"
              />
            </div>

            <!-- BOOLEAN Control -->
            <div v-else-if="setting.type === 'BOOLEAN'" class="flex items-center gap-2.5">
              <button
                :id="`setting-input-${setting.key}`"
                :data-testid="`setting-control-${setting.key}`"
                type="button"
                role="switch"
                :aria-checked="Boolean(draftValues[setting.key])"
                :disabled="!isChairman || saving"
                class="relative inline-flex h-6 w-11 shrink-0 cursor-pointer rounded-full border-2 border-transparent transition-colors duration-150 ease-in-out focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary disabled:opacity-60 disabled:cursor-not-allowed"
                :class="
                  Boolean(draftValues[setting.key]) ? 'bg-primary' : 'bg-surface-container-highest'
                "
                @click="handleBooleanToggle(setting)"
              >
                <span
                  aria-hidden="true"
                  class="pointer-events-none inline-block h-5 w-5 transform rounded-full bg-white shadow-xs transition duration-150 ease-in-out"
                  :class="Boolean(draftValues[setting.key]) ? 'translate-x-5' : 'translate-x-0'"
                />
              </button>
              <span class="text-xs font-medium text-on-surface-variant min-w-[56px]">
                {{
                  Boolean(draftValues[setting.key])
                    ? session.t('associationSettings.booleanOn')
                    : session.t('associationSettings.booleanOff')
                }}
              </span>
            </div>
          </div>
        </div>
      </section>

      <!-- Chairman Action Bar (Sticky when unsaved changes exist) -->
      <div
        v-if="isChairman"
        class="transition-all"
        :class="
          hasPendingChanges
            ? 'sticky bottom-4 z-20 bg-surface-container-lowest/95 backdrop-blur-md border border-primary/30 shadow-lg rounded-2xl px-4 py-3 flex flex-wrap items-center justify-between gap-3'
            : 'flex flex-wrap items-center justify-end gap-3 pt-2'
        "
      >
        <div
          v-if="hasPendingChanges"
          class="flex items-center gap-2 text-xs font-semibold text-primary"
        >
          <span class="material-symbols-outlined text-[18px]">edit_note</span>
          <span>
            {{ Object.keys(pendingDiff).length }}
            {{ session.t('associationSettings.title').toLowerCase() }}
          </span>
        </div>

        <div class="flex flex-wrap items-center gap-3 ml-auto">
          <button
            v-if="hasPendingChanges"
            type="button"
            data-testid="association-settings-discard-btn"
            :disabled="saving"
            class="px-4 py-2 rounded-lg border border-outline-variant text-xs font-semibold text-on-surface-variant hover:bg-surface-container hover:text-on-surface transition-colors whitespace-nowrap shrink-0 disabled:opacity-50"
            @click="discardChanges"
          >
            {{ session.t('associationSettings.discardChangesBtn') }}
          </button>

          <button
            type="submit"
            data-testid="association-settings-save-btn"
            :disabled="!hasPendingChanges || saving"
            class="px-5 py-2.5 rounded-lg bg-primary text-on-primary text-xs font-semibold hover:bg-primary/90 transition-colors whitespace-nowrap shrink-0 disabled:opacity-50 disabled:cursor-not-allowed inline-flex items-center gap-1.5"
          >
            <span class="material-symbols-outlined text-[16px]">save</span>
            <span>
              {{
                saving
                  ? session.t('associationSettings.savingBtn')
                  : session.t('associationSettings.saveBtn')
              }}
            </span>
          </button>
        </div>
      </div>
    </form>

    <!-- Association Storage Block (#024 E11/F4: CHAIRMAN & BOARD) -->
    <section
      v-if="canViewAssociationSettings"
      id="storage"
      ref="storageSectionRef"
      data-testid="association-storage-section"
      class="bg-surface-container-lowest border border-surface-container rounded-2xl p-5 sm:p-6 space-y-5 scroll-mt-20"
    >
      <div class="flex flex-wrap items-start justify-between gap-3">
        <div class="space-y-1">
          <h2 class="font-title-md text-base font-semibold text-on-surface flex items-center gap-2">
            <span class="material-symbols-outlined text-[20px] text-primary" aria-hidden="true">
              hard_drive
            </span>
            <span>{{ session.t('associationSettings.storage.title') }}</span>
          </h2>
          <p class="text-xs text-on-surface-variant">
            {{ session.t('associationSettings.storage.subtitle') }}
          </p>
        </div>

        <span
          v-if="storageUsage && !storageLoading && !storageError"
          data-testid="storage-percent-badge"
          class="inline-flex items-center px-2.5 py-1 rounded-full text-xs font-mono font-semibold tabular-nums"
          :class="storageBadgeClass"
        >
          {{ storagePercent }}%
        </span>
      </div>

      <!-- Loading -->
      <div v-if="storageLoading" data-testid="storage-loading" class="space-y-3">
        <div class="h-3 w-full bg-surface-container animate-pulse rounded-full" />
        <div class="h-4 w-56 bg-surface-container animate-pulse rounded" />
        <div class="grid grid-cols-1 sm:grid-cols-2 gap-3 pt-1">
          <div class="h-14 bg-surface-container animate-pulse rounded-xl" />
          <div class="h-14 bg-surface-container animate-pulse rounded-xl" />
        </div>
      </div>

      <!-- Error -->
      <ErrorCard
        v-else-if="storageError"
        :error="storageError"
        @retry="fetchStorageUsage"
      />

      <!-- Loaded Usage -->
      <div v-else-if="storageUsage" class="space-y-5">
        <div class="space-y-2">
          <div
            role="progressbar"
            data-testid="storage-progress-bar"
            :aria-valuenow="storagePercent"
            aria-valuemin="0"
            aria-valuemax="100"
            :aria-label="session.t('associationSettings.storage.progressAria', { percent: storagePercent })"
            class="h-3 w-full rounded-full bg-surface-container overflow-hidden"
          >
            <div
              class="h-full rounded-full transition-all duration-300"
              :class="storageBarColorClass"
              :style="{ width: `${storagePercent}%` }"
            />
          </div>

          <p
            data-testid="storage-used-summary"
            class="text-xs font-medium text-on-surface-variant tabular-nums"
          >
            {{
              session.t('associationSettings.storage.usedOfTotal', {
                used: formatStorageBytes(storageUsage.used_bytes, session.lang),
                total: formatStorageBytes(storageUsage.quota_bytes, session.lang),
                percent: storagePercent,
              })
            }}
          </p>
        </div>

        <!-- Per-category breakdown -->
        <div v-if="Array.isArray(storageUsage.categories) && storageUsage.categories.length > 0" class="space-y-2.5">
          <h3 class="text-xs font-semibold uppercase tracking-wider text-on-surface-variant">
            {{ session.t('associationSettings.storage.categoriesTitle') }}
          </h3>

          <ul class="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <li
              v-for="cat in storageUsage.categories"
              :key="cat.category"
              :data-testid="`storage-category-${cat.category}`"
              class="rounded-xl border border-surface-container bg-surface-container-low/50 px-4 py-3 space-y-2"
            >
              <div class="flex items-center justify-between gap-2 text-xs">
                <span class="font-semibold text-on-surface">
                  {{ resolveStorageCategoryLabel(cat.category) }}
                </span>
                <span class="font-mono tabular-nums text-on-surface-variant whitespace-nowrap">
                  <template v-if="cat.limit_bytes && cat.limit_bytes > 0">
                    {{
                      session.t('associationSettings.storage.categoryUsage', {
                        used: formatStorageBytes(cat.used_bytes, session.lang),
                        limit: formatStorageBytes(cat.limit_bytes, session.lang),
                      })
                    }}
                  </template>
                  <template v-else>
                    {{ formatStorageBytes(cat.used_bytes, session.lang) }}
                  </template>
                </span>
              </div>
              <div class="h-1.5 w-full rounded-full bg-surface-container overflow-hidden">
                <div
                  class="h-full rounded-full bg-primary/80 transition-all duration-300"
                  :style="{ width: `${computeCategoryPercent(cat)}%` }"
                />
              </div>
            </li>
          </ul>
        </div>

        <!-- Pending Deletion Notice (only shown when pending_deletion_bytes > 0) -->
        <div
          v-if="Number(storageUsage.pending_deletion_bytes) > 0"
          data-testid="storage-pending-deletion"
          class="rounded-xl border border-surface-container bg-surface-container-low px-4 py-3 flex items-start gap-3 text-xs text-on-surface-variant"
          role="note"
        >
          <span class="material-symbols-outlined text-[18px] text-on-surface-variant shrink-0 mt-0.5" aria-hidden="true">
            auto_delete
          </span>
          <div class="space-y-0.5">
            <p class="font-medium text-on-surface">
              {{
                session.t('associationSettings.storage.pendingDeletion', {
                  size: formatStorageBytes(storageUsage.pending_deletion_bytes, session.lang),
                })
              }}
            </p>
            <p>{{ session.t('associationSettings.storage.pendingDeletionHint') }}</p>
          </div>
        </div>
      </div>
    </section>

    <!-- Building Register Management (#035 E12/X1-X2: CHAIRMAN & read-only BOARD) -->
    <BuildingRegisterCard ref="registerCardRef" />
    </template>

    <!-- Confirm Turning Off Building Chat -->
    <BaseModal
      :open="confirmDisableChatOpen"
      :title="session.t('associationSettings.chatDisableConfirm.title')"
      max-width="max-w-md"
      @close="cancelDisableChatConfirm"
    >
      <template #icon>
        <span class="material-symbols-outlined text-[22px] text-error shrink-0" aria-hidden="true">
          warning
        </span>
      </template>

      <div data-testid="chat-disable-confirm-modal" class="space-y-2.5 text-sm">
        <p class="font-semibold text-on-surface">
          {{ session.t('associationSettings.chatDisableConfirm.body') }}
        </p>
        <p class="text-xs text-on-surface-variant leading-relaxed">
          {{ session.t('associationSettings.chatDisableConfirm.hint') }}
        </p>
      </div>

      <template #footer>
        <button
          type="button"
          data-testid="chat-disable-cancel-btn"
          :disabled="saving"
          class="px-4 py-2 rounded-lg border border-outline-variant text-xs font-semibold text-on-surface-variant hover:bg-surface-container hover:text-on-surface transition-colors whitespace-nowrap shrink-0 disabled:opacity-50"
          @click="cancelDisableChatConfirm"
        >
          {{ session.t('associationSettings.chatDisableConfirm.cancelBtn') }}
        </button>
        <button
          type="button"
          data-testid="chat-disable-confirm-btn"
          :disabled="saving"
          class="px-4 py-2 rounded-lg bg-error text-on-error text-xs font-semibold hover:bg-error/90 transition-colors whitespace-nowrap shrink-0 disabled:opacity-50"
          @click="confirmDisableChatSave"
        >
          {{ session.t('associationSettings.chatDisableConfirm.confirmBtn') }}
        </button>
      </template>
    </BaseModal>

    <BaseConfirmDialog
      :open="showUnsavedLeaveModal"
      :title="session.t('common.unsavedChangesTitle')"
      :message="session.t('common.unsavedChangesBody')"
      :confirm-label="session.t('common.leavePage')"
      :cancel-label="session.t('common.stayOnPage')"
      @confirm="confirmUnsavedLeave"
      @cancel="cancelUnsavedLeave"
    />
  </div>
</template>
