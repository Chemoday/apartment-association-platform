<script setup lang="ts">
import { computed } from 'vue'
import { useSessionStore } from '@/stores/session.js'
import AppIcon from '@/components/base/AppIcon.vue'
import type { EntityTranslationController } from '@/composables/useTranslation.js'

const props = withDefaults(
  defineProps<{
    controller: EntityTranslationController
    variant?: 'default' | 'compact'
  }>(),
  {
    variant: 'default',
  },
)

const session = useSessionStore()

const isVisible = computed<boolean>(() => props.controller.canTranslate.value)
const isLoading = computed<boolean>(() => props.controller.loading.value)
const isShowingTranslated = computed<boolean>(() => props.controller.showingTranslated.value)
const isSameLanguage = computed<boolean>(() => props.controller.sameLanguage.value)
const errorText = computed<string>(() => props.controller.errorMessage.value)
const canRetry = computed<boolean>(() => props.controller.canRetry.value)

const buttonClasses = computed<string>(() => {
  if (props.variant === 'compact') {
    return 'inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-[11px] font-semibold text-on-surface-variant hover:text-primary hover:bg-surface-container transition-colors cursor-pointer disabled:opacity-60 disabled:cursor-not-allowed'
  }
  return 'inline-flex items-center gap-1.5 rounded-md px-2 py-1 text-xs font-semibold text-on-surface-variant hover:text-primary bg-surface-container-low hover:bg-surface-container border border-outline-variant/40 transition-colors cursor-pointer disabled:opacity-60 disabled:cursor-not-allowed'
})

const markClasses = 'text-[11px] font-medium text-on-surface-variant'
const errorClasses = 'text-xs font-medium text-error'

function onTranslateClick(event: MouseEvent): void {
  event.stopPropagation()
  props.controller.translate()
}

function onShowOriginalClick(event: MouseEvent): void {
  event.stopPropagation()
  props.controller.showOriginal()
}
</script>

<template>
  <div
    v-if="isVisible"
    class="inline-flex flex-wrap items-center gap-2 print:hidden"
    data-testid="translate-control"
    @click.stop
  >
    <template v-if="isShowingTranslated">
      <span
        class="inline-flex items-center gap-1"
        :class="markClasses"
        data-testid="machine-translation-mark"
      >
        <AppIcon name="translate" :size="13" />
        {{ session.t('translation.machineTranslation') }}
      </span>
      <button
        type="button"
        :class="buttonClasses"
        data-testid="show-original-btn"
        @click="onShowOriginalClick"
      >
        {{ session.t('translation.showOriginal') }}
      </button>
    </template>

    <template v-else>
      <button
        type="button"
        :class="buttonClasses"
        :disabled="isLoading"
        :aria-busy="isLoading ? 'true' : 'false'"
        data-testid="translate-btn"
        @click="onTranslateClick"
      >
        <AppIcon
          :name="isLoading ? 'sync' : 'translate'"
          :size="13"
          :class="isLoading ? 'animate-spin' : ''"
        />
        {{ isLoading ? session.t('translation.translating') : session.t('translation.translate') }}
      </button>

      <span
        v-if="isSameLanguage"
        :class="markClasses"
        role="status"
        data-testid="same-language-note"
      >
        {{ session.t('translation.alreadyInYourLanguage') }}
      </span>

      <span
        v-if="errorText"
        :class="errorClasses"
        role="alert"
        data-testid="translation-error"
      >
        {{ errorText }}
      </span>

      <button
        v-if="canRetry && !isLoading"
        type="button"
        :class="buttonClasses"
        data-testid="translation-retry-btn"
        @click="onTranslateClick"
      >
        {{ session.t('translation.tryAgain') }}
      </button>
    </template>
  </div>
</template>
