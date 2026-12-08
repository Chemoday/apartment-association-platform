import assert from 'node:assert/strict'
import test from 'node:test'
import { defineComponent, h } from 'vue'
import { createPinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import {
  createClientVueViteServer,
  createFakeDomHarness,
  createWindowSpy,
  DEMO_USER_IDS,
  type VTestNode,
} from '../../test/mountWithApp.js'

const Dummy = { template: '<div />' }

function setInputValue(node: VTestNode, value: string) {
  node.value = value
  if (typeof node.props['onUpdate:modelValue'] === 'function') {
    node.props['onUpdate:modelValue'](value)
  }
  if (typeof node.props.onInput === 'function') {
    node.props.onInput({ target: { value } })
  }
  node.dispatchEvent?.({ type: 'input', target: { value } })
}

test('ProfileView selects clicked apartment before /readings navigation and hides staff empty card for emptied USER accounts', async () => {
  const vite = await createClientVueViteServer()
  const { createApp, bodyNode, findByTestId, flushUpdates } = createFakeDomHarness()
  const originalFetch = globalThis.fetch
  const originalWindow = (globalThis as any).window
  const originalDocument = (globalThis as any).Document
  const originalShadowRoot = (globalThis as any).ShadowRoot
  const { windowObj } = createWindowSpy()
  ;(globalThis as any).window = windowObj
  ;(globalThis as any).Document = class FakeDocument {}
  ;(globalThis as any).ShadowRoot = class FakeShadowRoot {}

  try {
    const { setDemoUser, signedIn } = await vite.ssrLoadModule('/src/api/client.js')
    const { useSessionStore } = await vite.ssrLoadModule('/src/stores/session.js')
    const { default: ProfileView } = await vite.ssrLoadModule('/src/views/settings/ProfileView.vue')

    globalThis.fetch = async () =>
      new Response(JSON.stringify({}), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      })

    setDemoUser(DEMO_USER_IDS.USER)
    const pinia = createPinia()
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/settings/profile', name: 'settings-profile', component: ProfileView },
        { path: '/settings/notifications', name: 'settings-notifications', component: Dummy },
        { path: '/settings/security', name: 'settings-security', component: Dummy },
        { path: '/readings', name: 'readings', component: Dummy },
        { path: '/login', name: 'login', component: Dummy },
      ],
    })
    await router.push('/settings/profile')
    await router.isReady()

    const session = useSessionStore(pinia)
    session.lang = 'en'
    signedIn.value = false
    session.me = {
      user_id: DEMO_USER_IDS.USER,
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
          relation_type: 'OWNER',
          privacy_display_mode: 'INITIALS',
          since: '2024-06-01T00:00:00Z',
        },
        {
          membership_id: 'mem-p1',
          apartment_id: 'park-1',
          apartment_number: 'P1',
          apartment_kind: 'PARKING',
          relation_type: 'OWNER',
          privacy_display_mode: 'APARTMENT_ONLY',
          since: '2024-06-01T00:00:00Z',
        },
      ],
    } as any
    session.selectedApartmentId = 'apt-14'

    const app = createApp(defineComponent({ render: () => h(ProfileView) }))
    app.use(pinia)
    app.use(router)
    app.mount(bodyNode)
    await flushUpdates()

    const manageParkBtn = findByTestId(bodyNode, 'profile-manage-meters-park-1')
    assert.ok(manageParkBtn)
    await manageParkBtn.props.onClick()
    await flushUpdates()

    assert.equal(session.selectedApartmentId, 'park-1')
    assert.equal(router.currentRoute.value.path, '/readings')

    // Emptied USER state must NOT render Building staff account empty card
    await router.push('/settings/profile')
    session.me = {
      user_id: DEMO_USER_IDS.USER,
      building_id: 'b-1',
      building_role: 'USER',
      privacy_display_mode: 'INITIALS',
      locale: 'en',
      shared_access: false,
      account_close_due_at: '2026-12-22T10:00:00Z',
      memberships: [],
    } as any
    await flushUpdates()

    assert.equal(findByTestId(bodyNode, 'profile-staff-empty-card'), null)
    assert.equal(findByTestId(bodyNode, 'settings-shell-tabs'), null)

    app.unmount()
  } finally {
    globalThis.fetch = originalFetch
    ;(globalThis as any).window = originalWindow
    ;(globalThis as any).Document = originalDocument
    ;(globalThis as any).ShadowRoot = originalShadowRoot
    await vite.close()
  }
})

test('NotificationSettingsView enforces safeHttpUrl on Telegram link, aria-labels on mobile switches, sticky unsaved bar, and route-leave guard', async () => {
  const vite = await createClientVueViteServer()
  const { createApp, bodyNode, findAll, findByTestId, flushUpdates } = createFakeDomHarness()
  const originalFetch = globalThis.fetch
  const originalWindow = (globalThis as any).window
  const originalDocument = (globalThis as any).Document
  const originalShadowRoot = (globalThis as any).ShadowRoot
  const { windowObj } = createWindowSpy()
  ;(globalThis as any).window = windowObj
  ;(globalThis as any).Document = class FakeDocument {}
  ;(globalThis as any).ShadowRoot = class FakeShadowRoot {}

  try {
    const { setDemoUser, signedIn } = await vite.ssrLoadModule('/src/api/client.js')
    const { useSessionStore } = await vite.ssrLoadModule('/src/stores/session.js')
    const { default: NotificationSettingsView } = await vite.ssrLoadModule(
      '/src/views/settings/NotificationSettingsView.vue',
    )

    let returnedDeepLink = ['java', 'script:alert(1)'].join('')

    globalThis.fetch = async (url: string | URL | Request, init?: RequestInit) => {
      const urlStr = String(url)
      const method = (init?.method || 'GET').toUpperCase()

      if (urlStr.endsWith('/api/v1/notifications/preferences') && method === 'GET') {
        return new Response(
          JSON.stringify({
            channels: [
              { channel: 'in_app', available: true, reason: null },
              { channel: 'email', available: true, reason: null },
              { channel: 'telegram', available: false, reason: 'NOT_LINKED' },
              { channel: 'webpush', available: false, reason: 'DEMO_MODE' },
            ],
            preferences: [
              {
                event_type: 'EMERGENCY_PUBLISHED',
                channel: 'in_app',
                enabled: true,
                mandatory: true,
              },
              {
                event_type: 'READING_DEADLINE',
                channel: 'email',
                enabled: true,
                mandatory: false,
              },
            ],
          }),
          { status: 200, headers: { 'content-type': 'application/json' } },
        )
      }

      if (urlStr.endsWith('/api/v1/notifications/bindings') && method === 'GET') {
        return new Response(JSON.stringify([]), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        })
      }

      if (urlStr.endsWith('/api/v1/notifications/telegram/link-code') && method === 'POST') {
        return new Response(
          JSON.stringify({
            code: 'ABC12345',
            deep_link: returnedDeepLink,
            expires_at: new Date(Date.now() + 600_000).toISOString(),
          }),
          { status: 200, headers: { 'content-type': 'application/json' } },
        )
      }

      return new Response(JSON.stringify({}), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      })
    }

    setDemoUser(DEMO_USER_IDS.USER)
    const pinia = createPinia()
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/settings/notifications', name: 'settings-notifications', component: NotificationSettingsView },
        { path: '/settings/profile', name: 'settings-profile', component: Dummy },
        { path: '/settings/security', name: 'settings-security', component: Dummy },
      ],
    })
    await router.push('/settings/notifications')
    await router.isReady()

    const session = useSessionStore(pinia)
    session.lang = 'en'
    signedIn.value = true
    session.me = {
      user_id: DEMO_USER_IDS.USER,
      building_role: 'USER',
      memberships: [{ membership_id: 'mem-1', apartment_id: 'apt-1' }],
    } as any

    const app = createApp(defineComponent({ render: () => h(NotificationSettingsView) }))
    app.use(pinia)
    app.use(router)
    app.mount(bodyNode)
    await flushUpdates(4)

    // 1. Mobile switch has non-empty aria-label
    const mobileSwitch = findByTestId(bodyNode, 'matrix-switch-mobile-READING_DEADLINE-email')
    assert.ok(mobileSwitch)
    assert.ok(String(mobileSwitch.props['aria-label'] || '').length > 0)

    // 2. Unsafe javascript: telegram link is blocked (fails closed)
    const tgBtn = findByTestId(bodyNode, 'telegram-create-code-btn')
    assert.ok(tgBtn)
    await tgBtn.props.onClick()
    await flushUpdates(3)
    assert.equal(findByTestId(bodyNode, 'telegram-deep-link'), null)

    // Safe https: link renders anchor
    returnedDeepLink = 'https://t.me/korteriuhistu_bot?start=ABC12345'
    await tgBtn.props.onClick()
    await flushUpdates(3)
    const safeLink = findByTestId(bodyNode, 'telegram-deep-link')
    assert.ok(safeLink)
    assert.equal(safeLink.props.href, 'https://t.me/korteriuhistu_bot?start=ABC12345')

    // 3. Toggling preference activates sticky bar and triggers beforeunload prevention
    await mobileSwitch.props.onClick()
    await flushUpdates(2)
    assert.ok(findByTestId(bodyNode, 'notification-unsaved-sticky-bar'))

    let prevented = false
    const evt = {
      type: 'beforeunload',
      returnValue: undefined as unknown,
      preventDefault() {
        prevented = true
      },
    }
    windowObj.dispatchEvent(evt)
    assert.equal(prevented, true)

    // Verify aria-checked toggled
    const updatedSwitch = findAll(
      bodyNode,
      (n) => n.props['data-testid'] === 'matrix-switch-mobile-READING_DEADLINE-email',
    )[0]
    assert.equal(updatedSwitch.props['aria-checked'], false)

    app.unmount()
  } finally {
    globalThis.fetch = originalFetch
    ;(globalThis as any).window = originalWindow
    ;(globalThis as any).Document = originalDocument
    ;(globalThis as any).ShadowRoot = originalShadowRoot
    await vite.close()
  }
})

test('SecurityView provides passphrase show/hide toggle, live 15-char counter, session sign-out warning, and notifications link', async () => {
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
    const { setDemoUser, signedIn } = await vite.ssrLoadModule('/src/api/client.js')
    const { useSessionStore } = await vite.ssrLoadModule('/src/stores/session.js')
    const { default: SecurityView } = await vite.ssrLoadModule('/src/views/settings/SecurityView.vue')

    globalThis.fetch = async (url: string | URL | Request) => {
      const urlStr = String(url)
      if (urlStr.endsWith('/api/v1/auth/password/status')) {
        return new Response(JSON.stringify({ is_set: false }), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        })
      }
      if (urlStr.endsWith('/api/v1/auth/sessions')) {
        return new Response(
          JSON.stringify([
            {
              session_id: 's-1',
              device_kind: 'DESKTOP_BROWSER',
              auth_method: 'MAGIC_LINK',
              authenticated_at: '2026-12-01T10:00:00Z',
              last_used_at: '2026-12-08T04:00:00Z',
              current: true,
            },
          ]),
          { status: 200, headers: { 'content-type': 'application/json' } },
        )
      }
      return new Response(JSON.stringify({}), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      })
    }

    setDemoUser(DEMO_USER_IDS.USER)
    const pinia = createPinia()
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/settings/security', name: 'settings-security', component: SecurityView },
        { path: '/settings/notifications', name: 'settings-notifications', component: Dummy },
        { path: '/settings/profile', name: 'settings-profile', component: Dummy },
      ],
    })
    await router.push('/settings/security')
    await router.isReady()

    const session = useSessionStore(pinia)
    session.lang = 'en'
    signedIn.value = true
    session.me = {
      user_id: DEMO_USER_IDS.USER,
      building_role: 'USER',
      memberships: [{ membership_id: 'mem-1', apartment_id: 'apt-1' }],
    } as any

    const app = createApp(defineComponent({ render: () => h(SecurityView) }))
    app.use(pinia)
    app.use(router)
    app.mount(bodyNode)
    await flushUpdates(4)

    // 1. Notifications cross-link is present
    assert.ok(findByTestId(bodyNode, 'security-notifications-crosslink'))

    // 2. Open Set Password form -> check counter, show/hide toggle, and upfront sign-out warning
    const setBtn = findByTestId(bodyNode, 'security-set-password-btn')
    assert.ok(setBtn)
    await setBtn.props.onClick()
    await flushUpdates()

    const pwInput = findByTestId(bodyNode, 'security-new-password-input')!
    assert.equal(pwInput.props.type, 'password')
    setInputValue(pwInput, 'correct-horse-battery')
    await flushUpdates()

    const counter = findByTestId(bodyNode, 'security-password-char-counter')!
    assert.match(collectText(counter), /21 \/ 15/)

    const toggleBtn = findByTestId(bodyNode, 'security-toggle-password-btn')!
    await toggleBtn.props.onClick()
    await flushUpdates()
    assert.equal(findByTestId(bodyNode, 'security-new-password-input')!.props.type, 'text')
    assert.ok(findByTestId(bodyNode, 'security-sessions-signout-warning'))

    app.unmount()
  } finally {
    globalThis.fetch = originalFetch
    ;(globalThis as any).window = originalWindow
    ;(globalThis as any).Document = originalDocument
    ;(globalThis as any).ShadowRoot = originalShadowRoot
    await vite.close()
  }
})
