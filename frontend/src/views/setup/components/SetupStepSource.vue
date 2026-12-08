<script setup lang="ts">
import { ref } from 'vue'
import { useSessionStore } from '@/stores/session.js'
import type { ColumnInfo } from '@/api/schema.js'
import type { WizardSourceChoice } from '@/utils/setupWizard.js'

const props = defineProps<{
  source: WizardSourceChoice
  apartmentsCount: number
  registerEnabled: boolean
  registerHasBlock: boolean
  columns: ColumnInfo[]
  uploading: boolean
  downloadingTemplate: boolean
  uploadError: string
}>()

const emit = defineEmits<{
  (e: 'update:source', val: WizardSourceChoice): void
  (e: 'update:apartmentsCount', val: number): void
  (e: 'download-template'): void
  (e: 'upload-csv', file: File): void
}>()

const session = useSessionStore()
const fileInputRef = ref<HTMLInputElement | null>(null)

function selectSource(choice: WizardSourceChoice) {
  if (choice === 'REGISTER' && !props.registerHasBlock) return
  emit('update:source', choice)
}

function onCountInput(evt: Event) {
  const raw = Number((evt.target as HTMLInputElement).value)
  if (Number.isFinite(raw)) {
    emit('update:apartmentsCount', Math.max(1, Math.min(1000, Math.floor(raw))))
  }
}

function onFileChange(evt: Event) {
  const input = evt.target as HTMLInputElement
  const file = input.files?.[0]
  if (file) {
    emit('update:source', 'CSV')
    emit('upload-csv', file)
  }
  input.value = ''
}
</script>

<template>
  <div class="space-y-6">
    <div class="space-y-1">
      <h2 class="font-headline-md text-xl font-bold text-on-surface">
        {{ session.t('setup.step2.title') }}
      </h2>
      <p class="text-sm text-on-surface-variant">
        {{ session.t('setup.step2.subtitle') }}
      </p>
    </div>

    <div class="grid grid-cols-1 lg:grid-cols-3 gap-4">
      <!-- Option 1: From Register -->
      <button
        v-if="registerEnabled"
        type="button"
        data-testid="setup-source-register"
        :disabled="!registerHasBlock"
        class="text-left rounded-xl border p-5 transition-all flex flex-col justify-between gap-4"
        :class="[
          source === 'REGISTER'
            ? 'border-primary bg-primary-fixed/25 ring-2 ring-primary/25'
            : 'border-outline-variant/45 bg-surface-container-lowest hover:border-primary/50',
          !registerHasBlock ? 'opacity-60 cursor-not-allowed' : 'cursor-pointer',
        ]"
        @click="selectSource('REGISTER')"
      >
        <div class="space-y-2">
          <div class="flex items-center justify-between gap-2">
            <span class="w-10 h-10 rounded-lg bg-surface-container text-primary flex items-center justify-center">
              <span class="material-symbols-outlined text-[22px]" aria-hidden="true">account_balance</span>
            </span>
            <span
              class="w-5 h-5 rounded-full border-2 flex items-center justify-center"
              :class="source === 'REGISTER' ? 'border-primary bg-primary' : 'border-outline-variant'"
            >
              <span v-if="source === 'REGISTER'" class="w-2 h-2 rounded-full bg-on-primary" />
            </span>
          </div>
          <h3 class="font-title-sm text-base font-bold text-on-surface">
            {{ session.t('setup.step2.registerTitle') }}
          </h3>
          <p class="text-xs text-on-surface-variant leading-relaxed">
            {{
              registerHasBlock
                ? session.t('setup.step2.registerDesc')
                : session.t('setup.step2.registerDisabledHint')
            }}
          </p>
        </div>
      </button>

      <!-- Option 2: By Count -->
      <div
        data-testid="setup-source-count"
        role="button"
        tabindex="0"
        class="text-left rounded-xl border p-5 transition-all flex flex-col justify-between gap-4 cursor-pointer"
        :class="
          source === 'COUNT'
            ? 'border-primary bg-primary-fixed/25 ring-2 ring-primary/25'
            : 'border-outline-variant/45 bg-surface-container-lowest hover:border-primary/50'
        "
        @click="selectSource('COUNT')"
        @keydown.enter.prevent="selectSource('COUNT')"
      >
        <div class="space-y-2">
          <div class="flex items-center justify-between gap-2">
            <span class="w-10 h-10 rounded-lg bg-surface-container text-primary flex items-center justify-center">
              <span class="material-symbols-outlined text-[22px]" aria-hidden="true">pin</span>
            </span>
            <span
              class="w-5 h-5 rounded-full border-2 flex items-center justify-center"
              :class="source === 'COUNT' ? 'border-primary bg-primary' : 'border-outline-variant'"
            >
              <span v-if="source === 'COUNT'" class="w-2 h-2 rounded-full bg-on-primary" />
            </span>
          </div>
          <h3 class="font-title-sm text-base font-bold text-on-surface">
            {{ session.t('setup.step2.countTitle') }}
          </h3>
          <p class="text-xs text-on-surface-variant leading-relaxed">
            {{ session.t('setup.step2.countDesc') }}
          </p>
        </div>

        <div class="pt-2 space-y-1" @click.stop>
          <label for="setup-apartments-count" class="block text-xs font-semibold text-on-surface">
            {{ session.t('setup.step2.countLabel') }}
          </label>
          <input
            id="setup-apartments-count"
            data-testid="setup-apartments-count-input"
            type="number"
            min="1"
            max="1000"
            :value="apartmentsCount"
            class="w-full px-3 py-2 rounded-lg bg-surface-container-low border border-outline-variant/50 text-sm font-semibold text-on-surface focus:outline-none focus:border-primary"
            @focus="selectSource('COUNT')"
            @input="onCountInput"
          />
        </div>
      </div>

      <!-- Option 3: Upload CSV -->
      <div
        data-testid="setup-source-csv"
        role="button"
        tabindex="0"
        class="text-left rounded-xl border p-5 transition-all flex flex-col justify-between gap-4 cursor-pointer"
        :class="
          source === 'CSV'
            ? 'border-primary bg-primary-fixed/25 ring-2 ring-primary/25'
            : 'border-outline-variant/45 bg-surface-container-lowest hover:border-primary/50'
        "
        @click="selectSource('CSV')"
        @keydown.enter.prevent="selectSource('CSV')"
      >
        <div class="space-y-2">
          <div class="flex items-center justify-between gap-2">
            <span class="w-10 h-10 rounded-lg bg-surface-container text-primary flex items-center justify-center">
              <span class="material-symbols-outlined text-[22px]" aria-hidden="true">upload_file</span>
            </span>
            <span
              class="w-5 h-5 rounded-full border-2 flex items-center justify-center"
              :class="source === 'CSV' ? 'border-primary bg-primary' : 'border-outline-variant'"
            >
              <span v-if="source === 'CSV'" class="w-2 h-2 rounded-full bg-on-primary" />
            </span>
          </div>
          <h3 class="font-title-sm text-base font-bold text-on-surface">
            {{ session.t('setup.step2.csvTitle') }}
          </h3>
          <p class="text-xs text-on-surface-variant leading-relaxed">
            {{ session.t('setup.step2.csvDesc') }}
          </p>
        </div>

        <div class="flex flex-wrap gap-2 pt-2" @click.stop>
          <input
            ref="fileInputRef"
            type="file"
            accept=".csv,text/csv"
            class="hidden"
            @change="onFileChange"
          />
          <button
            type="button"
            data-testid="setup-upload-csv-btn"
            :disabled="uploading"
            class="px-3.5 py-2 rounded-lg bg-primary text-on-primary text-xs font-semibold hover:bg-primary-container transition-colors disabled:opacity-50 inline-flex items-center gap-1.5 cursor-pointer"
            @click="fileInputRef?.click()"
          >
            <span class="material-symbols-outlined text-[16px]" aria-hidden="true">upload</span>
            <span>{{ uploading ? session.t('setup.step2.uploading') : session.t('setup.step2.chooseFileBtn') }}</span>
          </button>
          <button
            type="button"
            data-testid="setup-download-template-btn"
            :disabled="downloadingTemplate"
            class="px-3.5 py-2 rounded-lg bg-surface-container hover:bg-surface-container-high text-on-surface text-xs font-semibold transition-colors disabled:opacity-50 inline-flex items-center gap-1.5 cursor-pointer"
            @click="$emit('download-template')"
          >
            <span class="material-symbols-outlined text-[16px]" aria-hidden="true">download</span>
            <span>{{ session.t('setup.step2.downloadTemplateBtn') }}</span>
          </button>
        </div>
      </div>
    </div>

    <!-- Upload Error -->
    <div
      v-if="uploadError"
      role="alert"
      data-testid="setup-upload-error"
      class="rounded-xl bg-error-container/30 border border-error/40 px-4 py-3 text-sm text-error font-medium flex items-start gap-2.5"
    >
      <span class="material-symbols-outlined text-[20px] shrink-0" aria-hidden="true">error</span>
      <span>{{ uploadError }}</span>
    </div>

    <!-- Spreadsheet Format Guide & 3-Row Example -->
    <div
      v-if="source === 'CSV'"
      class="rounded-xl bg-surface-container-lowest border border-outline-variant/40 p-5 space-y-4"
    >
      <div class="space-y-1">
        <h3 class="font-title-sm text-sm font-bold text-on-surface">
          {{ session.t('setup.step2.csvGuideTitle') }}
        </h3>
        <p class="text-xs text-on-surface-variant">
          {{ session.t('setup.step2.csvFormatHint') }}
        </p>
      </div>

      <div class="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-2">
        <div
          v-for="col in columns"
          :key="col.name"
          class="p-2.5 rounded-lg bg-surface-container-low border border-outline-variant/25 text-xs"
        >
          <div class="flex items-center gap-1.5">
            <code class="font-mono font-bold text-on-surface">{{ col.name }}</code>
            <span
              v-if="col.required"
              class="px-1.5 py-0.5 rounded bg-primary-fixed text-on-primary-fixed text-[10px] font-bold uppercase"
            >
              {{ session.t('setup.step2.requiredBadge') }}
            </span>
          </div>
          <p class="text-on-surface-variant mt-1">
            {{ session.t(`setup.columns.${col.name}`) }}
          </p>
        </div>
      </div>

      <div class="space-y-1.5">
        <span class="text-xs font-semibold text-on-surface">
          {{ session.t('setup.step2.exampleTitle') }}
        </span>
        <div class="overflow-x-auto rounded-lg border border-outline-variant/30 bg-surface-container-low p-3 font-mono text-[11px] text-on-surface leading-relaxed">
          <div>apartment;entrance;floor;area_m2;resource;unit;serial_number;location;initial_value;max_monthly_delta;kind</div>
          <div>14;1;4;45,36;COLD_WATER;m3;;Kitchen;;;APARTMENT</div>
          <div>14;1;4;45,36;HOT_WATER;m3;;Kitchen;;;APARTMENT</div>
          <div>1;;;;;;; ;; ;PARKING</div>
          <div>;;;;COLD_WATER;m3;;Main;;;</div>
        </div>
      </div>
    </div>
  </div>
</template>
