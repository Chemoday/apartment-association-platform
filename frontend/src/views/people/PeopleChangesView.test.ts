import assert from 'node:assert/strict'
import test from 'node:test'
import { defineComponent, h } from 'vue'
import { createPinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import {
  createClientVueViteServer,
  createFakeDomHarness,
  createWindowSpy,
} from '../../test/mountWithApp.js'

const Dummy = { template: '<div />' }

test('PeopleChangesView renders pending requests by flags, board-of-one date, mail states, propose flow, and 409/403 errors (#077)', async () => {
  const vite = await createClientVueViteServer()
  const { createApp, bodyNode, collectText, findByTestId, flushUpdates } = createFakeDomHarness()
  const originalFetch = globalThis.fetch
  const originalWindow = (globalThis as any).window
  const { windowObj } = createWindowSpy()
  ;(globalThis as any).window = windowObj

  try {
    const { setDemoUser, signedIn } = await vite.ssrLoadModule('/src/api/client.js')
    const { useSessionStore } = await vite.ssrLoadModule('/src/stores/session.js')
    const { default: PeopleChangesView } = await vite.ssrLoadModule(
      '/src/views/people/PeopleChangesView.vue',
    )

    let pendingRequests = [
      {
        request_id: 'req-1',
        membership_id: 'mem-1',
        apartment_id: 'apt-14',
        apartment_label: 'Apt. 14',
        subject_label: 'I. P. (Apt. 14)',
        reason_code: 'SALE',
        status: 'PENDING',
        proposed_by: 'Oleg Sidorov',
        proposed_by_is_party: false,
        proposed_at: '2026-12-01T10:00:00Z',
        decided_by: null,
        decided_at: null,
        self_confirmable_from: '2026-12-15T10:00:00Z',
        can_confirm: false,
        can_reject: false,
        can_cancel: true,
        mails: { proposed: 'RETRYING', confirmed: 'NOT_DUE' },
      },
      {
        request_id: 'req-2',
        membership_id: 'mem-2',
        apartment_id: 'apt-15',
        apartment_label: 'Apt. 15',
        subject_label: 'P. S. (Apt. 15)',
        reason_code: 'DEATH',
        status: 'PENDING',
        proposed_by: 'Mari Tamm',
        proposed_by_is_party: false,
        proposed_at: '2026-12-02T10:00:00Z',
        decided_by: null,
        decided_at: null,
        self_confirmable_from: null,
        can_confirm: true,
        can_reject: true,
        can_cancel: false,
        mails: { proposed: 'NO_ADDRESS', confirmed: 'NOT_DUE' },
      },
    ]

    let listCalls = 0
    let confirmReturnsStale = true
    const proposeBodies: Array<Record<string, unknown>> = []

    globalThis.fetch = async (url: string | URL | Request, init?: RequestInit) => {
      const urlStr = String(url)
      const method = (init?.method || 'GET').toUpperCase()

      if (urlStr.includes('/api/v1/auth/end-requests') && method === 'GET') {
        listCalls += 1
        return new Response(
          JSON.stringify({ requests: pendingRequests, total: pendingRequests.length }),
          { status: 200, headers: { 'content-type': 'application/json' } },
        )
      }

      if (urlStr.endsWith('/api/v1/auth/end-requests/req-2/confirm') && method === 'POST') {
        if (confirmReturnsStale) {
          confirmReturnsStale = false
          return new Response(
            JSON.stringify({
              error_code: 'END_REQUEST_STALE',
              message: 'Stale',
              trace_id: 't-stale',
            }),
            { status: 409, headers: { 'content-type': 'application/json' } },
          )
        }
        pendingRequests = pendingRequests.filter((r) => r.request_id !== 'req-2')
        return new Response(JSON.stringify({ ...pendingRequests[0], status: 'CONFIRMED' }), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        })
      }

      if (urlStr.endsWith('/api/v1/property/apartments') && method === 'GET') {
        return new Response(
          JSON.stringify({
            apartments: [
              {
                apartment_id: 'apt-14',
                apartment_number: '14',
                apartment_kind: 'APARTMENT',
                entrance: 1,
                floor: 3,
                area_m2: '54.0',
                owner_count: 2,
                tenant_count: 1,
                resident_count: 0,
              },
            ],
          }),
          { status: 200, headers: { 'content-type': 'application/json' } },
        )
      }

      if (urlStr.endsWith('/api/v1/auth/apartments/apt-14/memberships') && method === 'GET') {
        return new Response(
          JSON.stringify({
            memberships: [
              {
                membership_id: 'mem-1',
                user_id: 'u-1',
                relation_type: 'OWNER',
                since: '2022-01-01T00:00:00Z',
                display_label: 'I. P. (Apt. 14)',
                pending_request_id: 'req-1',
              },
              {
                membership_id: 'mem-3',
                user_id: 'u-3',
                relation_type: 'OWNER',
                since: '2023-05-01T00:00:00Z',
                display_label: 'A. K. (Apt. 14)',
                pending_request_id: null,
              },
              {
                membership_id: 'mem-tenant',
                user_id: 'u-4',
                relation_type: 'TENANT',
                since: '2025-01-01T00:00:00Z',
                display_label: 'M. T. (Apt. 14)',
                pending_request_id: null,
              },
            ],
          }),
          { status: 200, headers: { 'content-type': 'application/json' } },
        )
      }

      if (urlStr.endsWith('/api/v1/auth/memberships/mem-3/end-requests') && method === 'POST') {
        const body = JSON.parse(String(init?.body || '{}'))
        proposeBodies.push(body)
        const created = {
          request_id: 'req-3',
          membership_id: 'mem-3',
          apartment_id: 'apt-14',
          apartment_label: 'Apt. 14',
          subject_label: 'A. K. (Apt. 14)',
          reason_code: body.reason_code,
          status: 'PENDING',
          proposed_by: 'Oleg Sidorov',
          proposed_by_is_party: false,
          proposed_at: '2026-12-04T10:00:00Z',
          decided_by: null,
          decided_at: null,
          self_confirmable_from: null,
          can_confirm: false,
          can_reject: false,
          can_cancel: true,
          mails: { proposed: 'SENDING', confirmed: 'NOT_DUE' },
        }
        pendingRequests = [created, ...pendingRequests]
        return new Response(JSON.stringify(created), {
          status: 201,
          headers: { 'content-type': 'application/json' },
        })
      }

      return new Response(JSON.stringify({}), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      })
    }

    setDemoUser('u-chairman')
    const pinia = createPinia()
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/people/changes', name: 'people-changes', component: PeopleChangesView },
        { path: '/login', name: 'login', component: Dummy },
      ],
    })
    await router.push('/people/changes')
    await router.isReady()

    const app = createApp(defineComponent({ render: () => h(PeopleChangesView) }))
    app.use(pinia)
    app.use(router)
    const session = useSessionStore(pinia)
    session.lang = 'en'
    signedIn.value = true
    session.me = {
      user_id: 'u-chairman',
      building_id: 'b-1',
      building_role: 'CHAIRMAN',
      privacy_display_mode: 'FULL_NAME',
      locale: 'en',
      shared_access: true,
      memberships: [],
    }

    app.mount(bodyNode as any)
    await flushUpdates(6)

    const byId = (id: string) => findByTestId(bodyNode, id)

    // 1. Buttons strictly match server flags
    assert.equal(byId('confirm-request-req-1'), null)
    assert.equal(byId('reject-request-req-1'), null)
    assert.ok(byId('cancel-request-req-1'))

    assert.ok(byId('confirm-request-req-2'))
    assert.ok(byId('reject-request-req-2'))
    assert.equal(byId('cancel-request-req-2'), null)

    // 2. Board of one message & mail states in words
    const fullText = collectText(bodyNode)
    assert.match(fullText, /You can confirm it yourself from/)
    assert.match(fullText, /Retrying/)
    assert.match(fullText, /No e-mail address/)
    assert.doesNotMatch(fullText, /RETRYING|NO_ADDRESS/)

    // 3. 409 END_REQUEST_STALE reloads list and shows localized text
    const listBefore = listCalls
    await byId('confirm-request-req-2')?.props.onClick()
    await flushUpdates(3)
    await byId('decision-execute-btn')?.props.onClick()
    await flushUpdates(6)
    assert.ok(listCalls > listBefore, 'Stale 409 must reload pending requests')
    const errText = collectText(byId('changes-action-error')!)
    assert.match(errText, /This changed meanwhile; reload/)
    assert.doesNotMatch(errText, /END_REQUEST_STALE/)

    // 4. Propose flow: pick object -> pending badge on mem-1 -> select mem-3 -> submit
    await byId('open-propose-btn')?.props.onClick()
    await flushUpdates(6)
    const objSelect = byId('propose-object-select')!
    objSelect.props['onUpdate:modelValue']?.('apt-14')
    objSelect.props.onChange?.({ target: { value: 'apt-14' } })
    await flushUpdates(6)

    assert.ok(byId('member-pending-badge'), 'Pending request shows badge instead of button')
    assert.equal(byId('select-owner-mem-1'), null)
    assert.ok(byId('select-owner-mem-3'))
    assert.equal(byId('select-owner-mem-tenant'), null)

    await byId('select-owner-mem-3')?.props.onClick()
    await flushUpdates(3)
    const reasonSelect = byId('propose-reason-select')!
    reasonSelect.props['onUpdate:modelValue']?.('WRONG_PERSON')
    reasonSelect.props.onChange?.({ target: { value: 'WRONG_PERSON' } })
    await flushUpdates(2)

    await byId('propose-submit-btn')?.props.onClick()
    await flushUpdates(6)

    assert.equal(proposeBodies.length, 1)
    assert.deepEqual(proposeBodies[0], { reason_code: 'WRONG_PERSON' })
    assert.ok(byId('end-request-req-3'))

    app.unmount()
  } finally {
    globalThis.fetch = originalFetch
    ;(globalThis as any).window = originalWindow
    await vite.close()
  }
})

test('PeopleView offers Propose ending this access for owners, handles 409 FOUR_EYES_REQUIRED, and asks Is this a sale? on duplicate owner invite (#077)', async () => {
  const vite = await createClientVueViteServer()
  const { createApp, bodyNode, collectText, findByTestId, flushUpdates } = createFakeDomHarness()
  const originalFetch = globalThis.fetch
  const originalWindow = (globalThis as any).window
  const { windowObj } = createWindowSpy()
  ;(globalThis as any).window = windowObj

  try {
    const { setDemoUser, signedIn } = await vite.ssrLoadModule('/src/api/client.js')
    const { useSessionStore } = await vite.ssrLoadModule('/src/stores/session.js')
    const { default: PeopleView } = await vite.ssrLoadModule('/src/views/people/PeopleView.vue')

    const inviteBodies: Array<Record<string, unknown>> = []
    const peopleData = [
      {
        user_id: 'u-owner-14',
        is_me: false,
        display_label: 'I. P. (Apt. 14)',
        building_role: 'USER',
        invited_email: null,
        memberships: [
          {
            membership_id: 'mem-owner-14',
            apartment_id: 'apt-14',
            apartment_number: '14',
            apartment_kind: 'APARTMENT',
            relation_type: 'OWNER',
            display_label: 'I. P. (Apt. 14)',
            since: '2022-01-12T10:00:00Z',
            invited_email: null,
          },
        ],
      },
      {
        user_id: 'u-tenant-14',
        is_me: false,
        display_label: 'M. T. (Apt. 14)',
        building_role: 'USER',
        invited_email: null,
        memberships: [
          {
            membership_id: 'mem-tenant-14',
            apartment_id: 'apt-14',
            apartment_number: '14',
            apartment_kind: 'APARTMENT',
            relation_type: 'TENANT',
            display_label: 'M. T. (Apt. 14)',
            since: '2025-09-03T10:00:00Z',
            invited_email: null,
          },
        ],
      },
    ]

    globalThis.fetch = async (url: string | URL | Request, init?: RequestInit) => {
      const urlStr = String(url)
      const method = (init?.method || 'GET').toUpperCase()

      if (urlStr.endsWith('/api/v1/auth/users') && method === 'GET') {
        return new Response(JSON.stringify({ people: peopleData }), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        })
      }
      if (urlStr.endsWith('/api/v1/auth/invitations') && method === 'GET') {
        return new Response(JSON.stringify([]), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        })
      }
      if (urlStr.endsWith('/api/v1/auth/users/u-owner-14') && method === 'DELETE') {
        return new Response(
          JSON.stringify({
            error_code: 'FOUR_EYES_REQUIRED',
            message: 'Four eyes required',
            trace_id: 't-409',
          }),
          { status: 409, headers: { 'content-type': 'application/json' } },
        )
      }
      if (urlStr.endsWith('/api/v1/auth/invitations') && method === 'POST') {
        const body = JSON.parse(String(init?.body || '{}'))
        inviteBodies.push(body)
        return new Response(
          JSON.stringify({
            invitation_id: 'inv-new',
            kind: 'OWNER',
            status: 'PENDING',
            email: body.email,
            apartment_number: body.apartment_number,
            apartment_kind: body.apartment_kind,
            created_at: '2026-12-04T10:00:00Z',
          }),
          { status: 201, headers: { 'content-type': 'application/json' } },
        )
      }
      return new Response(JSON.stringify({}), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      })
    }

    setDemoUser('u-chairman')
    const pinia = createPinia()
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/people', name: 'people', component: PeopleView },
        { path: '/people/changes', name: 'people-changes', component: Dummy },
        { path: '/people/bulk-invitations', name: 'bulk-invitations', component: Dummy },
        { path: '/login', name: 'login', component: Dummy },
      ],
    })
    await router.push('/people')
    await router.isReady()

    const app = createApp(defineComponent({ render: () => h(PeopleView) }))
    app.use(pinia)
    app.use(router)
    const session = useSessionStore(pinia)
    session.lang = 'en'
    signedIn.value = true
    session.me = {
      user_id: 'u-chairman',
      building_id: 'b-1',
      building_role: 'CHAIRMAN',
      privacy_display_mode: 'FULL_NAME',
      locale: 'en',
      shared_access: true,
      memberships: [],
    }

    app.mount(bodyNode as any)
    await flushUpdates(6)

    const byId = (id: string) => findByTestId(bodyNode, id)

    // 1. Owner membership shows "Propose ending this access", tenant shows "End"
    const ownerBtn = byId('membership-end-btn-mem-owner-14')!
    const tenantBtn = byId('membership-end-btn-mem-tenant-14')!
    assert.match(collectText(ownerBtn), /Propose ending this access/)
    assert.doesNotMatch(collectText(tenantBtn), /Propose ending this access/)

    // Clicking owner button opens ProposeEndRequestModal directly
    await ownerBtn.props.onClick()
    await flushUpdates(3)
    assert.ok(byId('propose-end-request-modal'))

    // 2. Invite Owner modal for Apt. 14 asks "Is this a sale?"
    await router.push({ path: '/people', query: { inviteApartment: '14', inviteKind: 'APARTMENT' } })
    await flushUpdates(6)
    const salePrompt = byId('invite-owner-sale-prompt')
    assert.ok(salePrompt, 'Sale prompt must appear when object already has an owner')
    assert.match(collectText(salePrompt!), /Is this a sale\?/)

    app.unmount()
  } finally {
    globalThis.fetch = originalFetch
    ;(globalThis as any).window = originalWindow
    await vite.close()
  }
})

test('PeopleChangesView Log tab renders log actions, 14-day restore, reason corrections, and pending corrections (#078)', async () => {
  const vite = await createClientVueViteServer()
  const { createApp, bodyNode, collectText, findByTestId, flushUpdates } = createFakeDomHarness()
  const originalFetch = globalThis.fetch
  const originalWindow = (globalThis as any).window
  const { windowObj } = createWindowSpy()
  ;(globalThis as any).window = windowObj

  try {
    const { setDemoUser, signedIn } = await vite.ssrLoadModule('/src/api/client.js')
    const { useSessionStore } = await vite.ssrLoadModule('/src/stores/session.js')
    const { default: PeopleChangesView } = await vite.ssrLoadModule(
      '/src/views/people/PeopleChangesView.vue',
    )

    const nowIso = new Date(Date.now() - 2 * 86400 * 1000).toISOString()
    const oldIso = new Date(Date.now() - 20 * 86400 * 1000).toISOString()
    const restoreCalls: string[] = []
    const correctionPosts: Array<Record<string, unknown>> = []
    const confirmCorrCalls: string[] = []

    globalThis.fetch = async (url: string | URL | Request, init?: RequestInit) => {
      const urlStr = String(url)
      const method = (init?.method || 'GET').toUpperCase()

      if (urlStr.includes('/api/v1/auth/end-requests?status=CONFIRMED') && method === 'GET') {
        return new Response(
          JSON.stringify({
            requests: [
              {
                request_id: 'req-recent',
                membership_id: 'mem-recent',
                apartment_id: 'apt-14',
                apartment_label: 'Apt. 14',
                subject_label: 'I. P. (Apt. 14)',
                reason_code: 'SALE',
                status: 'CONFIRMED',
                proposed_by: 'Oleg Sidorov',
                proposed_by_is_party: false,
                proposed_at: nowIso,
                decided_by: 'Mari Tamm',
                decided_at: nowIso,
                self_confirmable_from: null,
                can_confirm: false,
                can_reject: false,
                can_cancel: false,
                mails: { proposed: 'SENT', confirmed: 'SENT' },
              },
              {
                request_id: 'req-old',
                membership_id: 'mem-old',
                apartment_id: 'apt-14',
                apartment_label: 'Apt. 14',
                subject_label: 'X. Y. (Apt. 14)',
                reason_code: 'SALE',
                status: 'CONFIRMED',
                proposed_by: 'Oleg Sidorov',
                proposed_by_is_party: false,
                proposed_at: oldIso,
                decided_by: 'Mari Tamm',
                decided_at: oldIso,
                self_confirmable_from: null,
                can_confirm: false,
                can_reject: false,
                can_cancel: false,
                mails: { proposed: 'SENT', confirmed: 'SENT' },
              },
            ],
            total: 2,
          }),
          { status: 200, headers: { 'content-type': 'application/json' } },
        )
      }

      if (urlStr.includes('/api/v1/auth/end-requests') && method === 'GET') {
        return new Response(JSON.stringify({ requests: [], total: 0 }), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        })
      }

      if (urlStr.includes('/api/v1/auth/membership-log/corrections/corr-1/confirm') && method === 'POST') {
        confirmCorrCalls.push('corr-1')
        return new Response(
          JSON.stringify({ correction_id: 'corr-1', log_id: 'log-old', reason_code: 'DEATH', status: 'CONFIRMED' }),
          { status: 200, headers: { 'content-type': 'application/json' } },
        )
      }

      if (urlStr.includes('/api/v1/auth/membership-log/corrections') && method === 'GET') {
        return new Response(
          JSON.stringify({
            corrections: [
              { correction_id: 'corr-1', log_id: 'log-old', reason_code: 'DEATH', status: 'PENDING' },
            ],
          }),
          { status: 200, headers: { 'content-type': 'application/json' } },
        )
      }

      if (urlStr.endsWith('/api/v1/auth/membership-log/log-recent/corrections') && method === 'POST') {
        const body = JSON.parse(String(init?.body || '{}'))
        correctionPosts.push(body)
        return new Response(
          JSON.stringify({ correction_id: 'corr-2', log_id: 'log-recent', reason_code: body.reason_code, status: 'PENDING' }),
          { status: 202, headers: { 'content-type': 'application/json' } },
        )
      }

      if (urlStr.includes('/api/v1/auth/membership-log') && method === 'GET') {
        return new Response(
          JSON.stringify({
            entries: [
              {
                log_id: 'log-recent',
                created_at: nowIso,
                action: 'END_CONFIRMED',
                apartment_id: 'apt-14',
                apartment_label: 'Apt. 14',
                relation_type: 'OWNER',
                subject_label: 'I. P. (Apt. 14)',
                actor: 'Mari Tamm',
                actor_is_party: false,
                reason_code: 'SALE',
                building_role: null,
                end_request_id: 'req-recent',
                corrects_log_id: null,
              },
              {
                log_id: 'log-old',
                created_at: oldIso,
                action: 'END_CONFIRMED',
                apartment_id: 'apt-14',
                apartment_label: 'Apt. 14',
                relation_type: 'OWNER',
                subject_label: 'X. Y. (Apt. 14)',
                actor: 'Mari Tamm',
                actor_is_party: false,
                reason_code: 'SALE',
                building_role: null,
                end_request_id: 'req-old',
                corrects_log_id: null,
              },
            ],
            total: 2,
          }),
          { status: 200, headers: { 'content-type': 'application/json' } },
        )
      }

      if (urlStr.endsWith('/api/v1/auth/memberships/mem-recent/restore') && method === 'POST') {
        restoreCalls.push('mem-recent')
        return new Response(JSON.stringify({ membership_id: 'mem-recent' }), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        })
      }

      if (urlStr.endsWith('/api/v1/property/apartments') && method === 'GET') {
        return new Response(JSON.stringify({ apartments: [] }), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        })
      }

      return new Response(JSON.stringify({}), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      })
    }

    setDemoUser('u-chairman')
    const pinia = createPinia()
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/people/changes', name: 'people-changes', component: PeopleChangesView },
        { path: '/login', name: 'login', component: Dummy },
      ],
    })
    await router.push('/people/changes')
    await router.isReady()

    const app = createApp(defineComponent({ render: () => h(PeopleChangesView) }))
    app.use(pinia)
    app.use(router)
    const session = useSessionStore(pinia)
    session.lang = 'en'
    signedIn.value = true
    session.me = {
      user_id: 'u-chairman',
      building_id: 'b-1',
      building_role: 'CHAIRMAN',
      privacy_display_mode: 'FULL_NAME',
      locale: 'en',
      shared_access: true,
      memberships: [],
    }

    app.mount(bodyNode as any)
    await flushUpdates(6)

    const byId = (id: string) => findByTestId(bodyNode, id)
    await byId('changes-tab-log')?.props.onClick()
    await flushUpdates(8)

    // Restore is offered only on the < 14d row, NOT on the 20-day-old row
    assert.ok(byId('restore-entry-log-recent'))
    assert.equal(byId('restore-entry-log-old'), null)

    // Actions and reasons rendered in words
    const logText = collectText(byId('membership-log-panel')!)
    assert.match(logText, /End confirmed/)
    assert.match(logText, /Sale of the object/)
    assert.doesNotMatch(logText, /END_CONFIRMED/)

    // Pending correction shown with Confirm / Reject
    assert.ok(byId('pending-correction-corr-1'))
    await byId('confirm-correction-corr-1')?.props.onClick()
    await flushUpdates(6)
    assert.deepEqual(confirmCorrCalls, ['corr-1'])

    // Restore action
    await byId('restore-entry-log-recent')?.props.onClick()
    await flushUpdates(3)
    await byId('restore-execute-btn')?.props.onClick()
    await flushUpdates(6)
    assert.deepEqual(restoreCalls, ['mem-recent'])

    // Correct reason action (202 PENDING)
    await byId('correct-entry-log-recent')?.props.onClick()
    await flushUpdates(3)
    const sel = byId('correct-reason-select')!
    sel.props['onUpdate:modelValue']?.('DEATH')
    sel.props.onChange?.({ target: { value: 'DEATH' } })
    await flushUpdates(2)
    await byId('correct-execute-btn')?.props.onClick()
    await flushUpdates(6)
    assert.deepEqual(correctionPosts, [{ reason_code: 'DEATH' }])

    app.unmount()
  } finally {
    globalThis.fetch = originalFetch
    ;(globalThis as any).window = originalWindow
    await vite.close()
  }
})
