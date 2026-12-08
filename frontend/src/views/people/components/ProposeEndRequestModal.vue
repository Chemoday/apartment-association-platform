<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useSessionStore } from '@/stores/session.js'
import { asApiErrorLike } from '@/api/client.js'
import type {
  ApartmentSummary,
  EndReason,
  EndRequestView,
  ObjectMemberView,
} from '@/api/schema.js'
import { listApartmentMemberships, proposeEndRequest } from '@/api/endpoints/auth.js'
import { listApartments } from '@/api/endpoints/property.js'
import { localizeError } from '@/locales/index.js'
import { formatShortDate } from '@/utils/dates.js'
import { objectName } from '@/utils/objectName.js'

export interface PreselectedOwnerMembership {
  membershipId: string
  objectLabel: string
  subjectLabel: string
  defaultReason?: EndReason
}

const props = withDefaults(
  defineProps<{
    open: boolean
    preselected?: PreselectedOwnerMembership | null
  }>(),
  {
    preselected: null,
  },
)

const emit = defineEmits<{
  close: []
  proposed: [request: EndRequestView]
}>()

const session = useSessionStore()

const END_REASONS: readonly EndReason[] = [
  'SALE',
  'DEATH',
  'REPRESENTATIVE_CHANGE',
  'WRONG_PERSON',
  'OTHER',
]

const apartments = ref<ApartmentSummary[]>([])
const apartmentsLoading = ref(false)
const apartmentsError = ref('')

const selectedApartmentId = ref('')
const members = ref<ObjectMemberView[]>([])
const membersLoading = ref(false)
const membersError = ref('')

const selectedMembershipId = ref('')
const selectedReason = ref<EndReason>('SALE')
const submitting = ref(false)
const submitError = ref('')

let apartmentsController: AbortController | null = null
let membersController: AbortController | null = null

const isPreselectedMode = computed(() => Boolean(props.preselected?.membershipId))

const canSubmit = computed(() => {
  if (submitting.value) return false
  if (isPreselectedMode.value) return Boolean(props.preselected?.membershipId)
  return Boolean(selectedMembershipId.value)
})

function abortInFlight() {
  if (apartmentsController) {
    apartmentsController.abort()
    apartmentsController = null
  }
  if (membersController) {
    membersController.abort()
    membersController = null
  }
}

async function loadApartmentsList() {
  if (apartmentsController) apartmentsController.abort()
  const controller = new AbortController()
  apartmentsController = controller
  apartmentsLoading.value = true
  apartmentsError.value = ''
  try {
    const res = await listApartments({ signal: controller.signal })
    if (apartmentsController !== controller) return
    apartments.value = Array.isArray(res?.apartments) ? res.apartments : []
  } catch (err) {
    const apiErr = asApiErrorLike(err)
    if (apiErr.errorCode === 'REQUEST_ABORTED' || apiErr.name === 'AbortError') return
    apartmentsError.value = localizeError(apiErr)
  } finally {
    if (apartmentsController === controller) {
      apartmentsLoading.value = false
    }
  }
}

async function loadMembersForApartment(apartmentId: string) {
  if (membersController) membersController.abort()
  members.value = []
  selectedMembershipId.value = ''
  membersError.value = ''
  submitError.value = ''
  if (!apartmentId) return

  const controller = new AbortController()
  membersController = controller
  membersLoading.value = true
  try {
    const res = await listApartmentMemberships(apartmentId, { signal: controller.signal })
    if (membersController !== controller) return
    members.value = Array.isArray(res?.memberships) ? res.memberships : []
  } catch (err) {
    const apiErr = asApiErrorLike(err)
    if (apiErr.errorCode === 'REQUEST_ABORTED' || apiErr.name === 'AbortError') return
    membersError.value = localizeError(apiErr)
  } finally {
    if (membersController === controller) {
      membersLoading.value = false
    }
  }
}

function handleKeydown(e: KeyboardEvent) {
  if (e.key === 'Escape' && props.open && !submitting.value) {
    emit('close')
  }
}

watch(
  () => props.open,
  (isOpen) => {
    if (isOpen) {
      submitError.value = ''
      membersError.value = ''
      apartmentsError.value = ''
      selectedReason.value = props.preselected?.defaultReason || 'SALE'
      selectedApartmentId.value = ''
      selectedMembershipId.value = props.preselected?.membershipId || ''
      members.value = []
      window.addEventListener('keydown', handleKeydown)
      if (!props.preselected) {
        void loadApartmentsList()
      }
    } else {
      window.removeEventListener('keydown', handleKeydown)
      abortInFlight()
    }
  },
  { immediate: true },
)

watch(selectedApartmentId, (nextId) => {
  if (!props.open || isPreselectedMode.value) return
  void loadMembersForApartment(nextId)
})

onBeforeUnmount(() => {
  window.removeEventListener('keydown', handleKeydown)
  abortInFlight()
})

async function handleSubmit() {
  const membershipId = isPreselectedMode.value
    ? props.preselected?.membershipId || ''
    : selectedMembershipId.value
  if (!membershipId || submitting.value) return

  submitting.value = true
  submitError.value = ''
  try {
    const created = await proposeEndRequest(membershipId, selectedReason.value)
    emit('proposed', created)
  } catch (err) {
    submitError.value = localizeError(asApiErrorLike(err))
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <Teleport to="body">
    <div
      v-if="open"
      class="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/55 backdrop-blur-xs"
      role="dialog"
      aria-modal="true"
      data-testid="propose-end-request-modal"
    >
      <div
        class="w-full max-w-lg max-h-[90vh] overflow-y-auto rounded-xl bg-surface-container-lowest border border-surface-container p-6 shadow-xl space-y-4"
      >
        <div class="space-y-1">
          <h3 class="font-headline-md text-lg font-bold text-on-surface">
            {{ session.t('people.changes.proposeModal.title') }}
          </h3>
          <p class="text-xs text-on-surface-variant leading-relaxed">
            {{ session.t('people.changes.proposeModal.subtitle') }}
          </p>
        </div>

        <!-- Preselected target summary (when opened from PeopleView) -->
        <div
          v-if="isPreselectedMode && preselected"
          class="rounded-lg bg-surface-container-low border border-surface-container p-3.5 space-y-1 text-xs"
        >
          <div class="font-semibold text-on-surface">
            {{ preselected.subjectLabel }}
          </div>
          <div class="text-on-surface-variant">
            {{ preselected.objectLabel }}
          </div>
        </div>

        <!-- Object & member selection (when opened from Changes of people) -->
        <template v-else>
          <div class="space-y-1.5">
            <label
              for="propose-end-object"
              class="block font-label-md text-xs font-semibold text-on-surface"
            >
              {{ session.t('people.changes.proposeModal.objectLabel') }}
            </label>
            <select
              id="propose-end-object"
              v-model="selectedApartmentId"
              :disabled="apartmentsLoading || submitting"
              data-testid="propose-object-select"
              class="w-full px-3 py-2.5 rounded-lg bg-surface-container-low border border-outline-variant/50 text-sm text-on-surface focus:outline-none focus:border-primary"
            >
              <option value="">
                {{ session.t('people.changes.proposeModal.objectPlaceholder') }}
              </option>
              <option
                v-for="apt in apartments"
                :key="apt.apartment_id"
                :value="apt.apartment_id"
              >
                {{ objectName(apt.apartment_kind, apt.apartment_number, session.t) }}
              </option>
            </select>
            <p v-if="apartmentsError" class="text-xs font-medium text-error">
              {{ apartmentsError }}
            </p>
          </div>

          <div v-if="selectedApartmentId" class="space-y-2">
            <div class="font-label-md text-xs font-semibold text-on-surface">
              {{ session.t('people.changes.proposeModal.membersLabel') }}
            </div>

            <div
              v-if="membersLoading"
              class="p-3 rounded-lg bg-surface-container-low text-xs text-on-surface-variant"
            >
              {{ session.t('common.loading') }}
            </div>

            <p
              v-else-if="membersError"
              class="p-3 rounded-lg bg-error-container/25 border border-error/30 text-xs font-medium text-error"
              data-testid="propose-members-error"
            >
              {{ membersError }}
            </p>

            <p
              v-else-if="members.length === 0"
              class="p-3 rounded-lg bg-surface-container-low text-xs text-on-surface-variant"
            >
              {{ session.t('people.changes.proposeModal.noMembers') }}
            </p>

            <div v-else class="space-y-2">
              <p class="text-xs text-on-surface-variant">
                {{ session.t('people.changes.proposeModal.selectOwnerHint') }}
              </p>
              <div
                v-for="mem in members"
                :key="mem.membership_id"
                class="p-3 rounded-lg border flex flex-col sm:flex-row sm:items-center justify-between gap-2"
                :class="
                  selectedMembershipId === mem.membership_id
                    ? 'border-primary bg-primary-fixed/20'
                    : 'border-surface-container bg-surface-container-low'
                "
                :data-testid="`propose-member-${mem.membership_id}`"
              >
                <div class="space-y-0.5 min-w-0">
                  <div class="flex flex-wrap items-center gap-1.5">
                    <span class="text-xs font-semibold text-on-surface">
                      {{ mem.display_label }}
                    </span>
                    <span class="px-1.5 py-0.5 rounded bg-surface-container-high text-[10px] font-bold uppercase text-secondary">
                      {{ mem.relation_type }}
                    </span>
                  </div>
                  <div class="text-[11px] text-on-surface-variant">
                    {{
                      session.t('profile.residents.sinceDate', {
                        date: formatShortDate(mem.since, session.lang),
                      })
                    }}
                  </div>
                </div>

                <div class="shrink-0">
                  <span
                    v-if="mem.relation_type === 'OWNER' && mem.pending_request_id"
                    class="inline-block px-2 py-1 rounded bg-amber-100 text-amber-900 text-[11px] font-semibold"
                    data-testid="member-pending-badge"
                  >
                    {{ session.t('people.changes.proposeModal.pendingBadge') }}
                  </span>
                  <button
                    v-else-if="mem.relation_type === 'OWNER'"
                    type="button"
                    class="px-3 py-1.5 rounded-lg text-xs font-semibold transition-colors cursor-pointer"
                    :class="
                      selectedMembershipId === mem.membership_id
                        ? 'bg-primary text-on-primary'
                        : 'bg-surface-container hover:bg-surface-container-high text-on-surface'
                    "
                    :data-testid="`select-owner-${mem.membership_id}`"
                    @click="
                      selectedMembershipId = mem.membership_id;
                      submitError = '';
                    "
                  >
                    {{ session.t('people.changes.proposeOwnerAccessBtn') }}
                  </button>
                  <span
                    v-else
                    class="text-[11px] text-on-surface-variant"
                  >
                    {{ session.t('people.changes.proposeModal.directEndHint') }}
                  </span>
                </div>
              </div>
            </div>
          </div>
        </template>

        <!-- Reason selector (codes only, never free text) -->
        <div class="space-y-1.5">
          <label
            for="propose-end-reason"
            class="block font-label-md text-xs font-semibold text-on-surface"
          >
            {{ session.t('people.changes.proposeModal.reasonLabel') }}
          </label>
          <select
            id="propose-end-reason"
            v-model="selectedReason"
            :disabled="submitting"
            data-testid="propose-reason-select"
            class="w-full px-3 py-2.5 rounded-lg bg-surface-container-low border border-outline-variant/50 text-sm text-on-surface focus:outline-none focus:border-primary"
          >
            <option v-for="code in END_REASONS" :key="code" :value="code">
              {{ session.t(`people.changes.reasons.${code}`) }}
            </option>
          </select>
        </div>

        <p
          v-if="submitError"
          class="text-xs font-medium text-error"
          data-testid="propose-submit-error"
        >
          {{ submitError }}
        </p>

        <div class="flex items-center justify-end gap-2.5 pt-2">
          <button
            type="button"
            :disabled="submitting"
            class="px-4 py-2 rounded-lg bg-surface-container hover:bg-surface-container-high text-on-surface text-xs font-semibold transition-colors cursor-pointer"
            @click="emit('close')"
          >
            {{ session.t('common.cancel') }}
          </button>
          <button
            type="button"
            :disabled="!canSubmit"
            data-testid="propose-submit-btn"
            class="px-4 py-2 rounded-lg bg-primary text-on-primary text-xs font-semibold hover:opacity-95 transition-opacity disabled:opacity-50 cursor-pointer"
            @click="handleSubmit"
          >
            {{ session.t('people.changes.proposeModal.submitBtn') }}
          </button>
        </div>
      </div>
    </div>
  </Teleport>
</template>
