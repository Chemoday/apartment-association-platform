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
import { createAuthGuard, isEmptiedAccount } from '../../router/access.js'

const Dummy = { template: '<div />' }

test('isEmptiedAccount and createAuthGuard redirect emptied accounts to settings-profile only (#079)', async () => {
  const emptiedSession = {
    authMode: 'signed_in',
    buildingRole: 'USER',
    me: {
      building_role: 'USER',
      account_close_due_at: '2026-12-18T10:00:00Z',
      memberships: [],
    },
    memberships: [],
  }
  assert.equal(isEmptiedAccount(emptiedSession), true)
  assert.equal(
    isEmptiedAccount({
      ...emptiedSession,
      me: { ...emptiedSession.me, account_close_due_at: null },
    }),
    false,
  )

  const guard = createAuthGuard(() => emptiedSession)
  const resDashboard = await guard({
    name: 'dashboard',
    path: '/dashboard',
    meta: { roles: ['USER'] },
  })
  assert.deepEqual(resDashboard, { name: 'settings-profile', replace: true })

  const resProfile = await guard({
    name: 'settings-profile',
    path: '/settings/profile',
    meta: { roles: ['USER'] },
  })
  assert.equal(resProfile, true)
})

test('ProfileView own-end warns on last membership and completes step-up re-authentication on 403 REAUTHENTICATION_REQUIRED (#079)', async () => {
  const vite = await createClientVueViteServer()
  const { createApp, bodyNode, collectText, findByTestId, flushUpdates } = createFakeDomHarness()
  const originalFetch = globalThis.fetch
  const originalWindow = (globalThis as any).window
  const originalDocument = (globalThis as any).Document
  const originalShadowRoot = (globalThis as any).ShadowRoot
  const { windowObj } = createWindowSpy()
  ;(globalThis as any).window = windowObj
  ;(globalThis as any).Document = class FakeDocument {}
  ;(globalThis as any).ShadowRoot = class FakeShadowRoot {}

  try {
    const { clearSession, setDemoUser, signedIn } = await vite.ssrLoadModule('/src/api/client.js')
    const { useSessionStore } = await vite.ssrLoadModule('/src/stores/session.js')
    const { default: ProfileView } = await vite.ssrLoadModule('/src/views/settings/ProfileView.vue')

    let endAttempts = 0
    let reauthed = false
    const endBodies: Array<Record<string, unknown>> = []

    globalThis.fetch = async (url: string | URL | Request, init?: RequestInit) => {
      const urlStr = String(url)
      const method = (init?.method || 'GET').toUpperCase()

      if (urlStr.endsWith('/api/v1/auth/me/memberships/mem-14/end') && method === 'POST') {
        endAttempts += 1
        const body = JSON.parse(String(init?.body || '{}'))
        endBodies.push(body)
        if (!reauthed) {
          return new Response(
            JSON.stringify({
              error_code: 'REAUTHENTICATION_REQUIRED',
              message: 'Fresh sign-in required.',
              trace_id: 't-reauth',
            }),
            { status: 403, headers: { 'content-type': 'application/json' } },
          )
        }
        return new Response(JSON.stringify({ account_closed: false }), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        })
      }

      if (urlStr.endsWith('/api/v1/auth/password/login') && method === 'POST') {
        reauthed = true
        return new Response(
          JSON.stringify({
            access_token: 'fresh-jwt',
            token_type: 'Bearer',
            expires_in: 900,
            session_id: 'sess-fresh',
          }),
          { status: 200, headers: { 'content-type': 'application/json' } },
        )
      }

      if (urlStr.endsWith('/api/v1/property/me') && method === 'GET') {
        return new Response(
          JSON.stringify({
            user_id: 'u-1',
            building_id: 'b-1',
            building_role: 'USER',
            privacy_display_mode: 'INITIALS',
            locale: 'en',
            shared_access: true,
            account_close_due_at: null,
            memberships: [],
          }),
          { status: 200, headers: { 'content-type': 'application/json' } },
        )
      }

      return new Response(JSON.stringify({}), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      })
    }

    setDemoUser('u-1')
    const pinia = createPinia()
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/settings/profile', name: 'settings-profile', component: ProfileView },
        { path: '/settings/notifications', name: 'settings-notifications', component: Dummy },
        { path: '/settings/security', name: 'settings-security', component: Dummy },
        { path: '/settings/association', name: 'settings-association', component: Dummy },
        { path: '/login', name: 'login', component: Dummy },
        { path: '/readings', name: 'readings', component: Dummy },
      ],
    })
    await router.push('/settings/profile')
    await router.isReady()

    const app = createApp(defineComponent({ render: () => h(ProfileView) }))
    app.use(pinia)
    app.use(router)
    const session = useSessionStore(pinia)
    session.lang = 'en'
    signedIn.value = true
    session.me = {
      user_id: 'u-1',
      building_id: 'b-1',
      building_role: 'USER',
      privacy_display_mode: 'INITIALS',
      locale: 'en',
      shared_access: true,
      account_close_due_at: null,
      memberships: [
        {
          membership_id: 'mem-14',
          apartment_id: 'apt-14',
          apartment_number: '14',
          apartment_kind: 'APARTMENT',
          entrance: 1,
          floor: 3,
          area_m2: '54.0',
          relation_type: 'OWNER',
          privacy_display_mode: 'INITIALS',
          since: '2022-01-01T00:00:00Z',
          preview_badge: { display_label: 'I. P. (Apt. 14)', role_badge: null },
        },
      ],
    }

    app.mount(bodyNode as any)
    await flushUpdates(6)

    const byId = (id: string) => findByTestId(bodyNode, id)

    // 1. Open own-end modal and verify last-membership warning
    const ownEndBtn = byId('own-end-btn-mem-14')!
    assert.ok(ownEndBtn)
    await ownEndBtn.props.onClick()
    await flushUpdates(3)

    const warning = byId('own-end-close-warning')
    assert.ok(warning, 'Warning must be displayed when ending the last membership for USER')
    assert.match(collectText(warning!), /Your account will be closed\./)

    // 2. First attempt triggers 403 REAUTHENTICATION_REQUIRED -> shows reauth form
    await byId('own-end-confirm-btn')?.props.onClick()
    await flushUpdates(6)
    assert.equal(endAttempts, 1)
    assert.ok(byId('own-end-reauth-form'))

    // 3. Submit password re-auth -> automatically retries endOwnMembership
    const emailInput = byId('reauth-email-input')!
    emailInput.props['onUpdate:modelValue']?.('owner@example.com')
    emailInput.props.onInput?.({ target: { value: 'owner@example.com' } })
    const pwInput = byId('reauth-password-input')!
    pwInput.props['onUpdate:modelValue']?.('secret-pass')
    pwInput.props.onInput?.({ target: { value: 'secret-pass' } })
    await flushUpdates(2)

    await byId('reauth-submit-btn')?.props.onClick()
    await flushUpdates(8)

    assert.equal(reauthed, true)
    assert.equal(endAttempts, 2)
    assert.deepEqual(endBodies[1], { reason_code: 'SALE' })
    assert.equal(byId('own-end-modal'), null)

    clearSession()
    app.unmount()
  } finally {
    globalThis.fetch = originalFetch
    ;(globalThis as any).window = originalWindow
    ;(globalThis as any).Document = originalDocument
    ;(globalThis as any).ShadowRoot = originalShadowRoot
    await vite.close()
  }
})
