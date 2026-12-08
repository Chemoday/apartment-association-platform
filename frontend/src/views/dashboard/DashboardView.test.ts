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

function makeRouter(initialPath = '/') {
  return createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', name: 'dashboard', component: Dummy },
      { path: '/readings', name: 'readings', component: Dummy },
      { path: '/accounting', name: 'accounting', component: Dummy },
      { path: '/documents', name: 'documents', component: Dummy },
      { path: '/forum', name: 'forum', component: Dummy },
      { path: '/forum/:postId', name: 'forum-detail', component: Dummy },
      { path: '/polls', name: 'polls', component: Dummy },
      { path: '/polls/:pollId', name: 'poll-detail', component: Dummy },
      { path: '/issues', name: 'issues', component: Dummy },
      { path: '/issues/:issueId', name: 'issue-detail', component: Dummy },
      { path: '/maintenance', name: 'maintenance', component: Dummy },
      { path: '/building', name: 'building', component: Dummy },
    ],
  })
}

function makeDashboardPayload({
  allSubmitted,
  canSubmit = true,
  hasNextSubmission = true,
}: {
  allSubmitted: boolean
  canSubmit?: boolean
  hasNextSubmission?: boolean
}) {
  return {
    period: { period_code: '2026-11', status: 'OPEN', due_date: '2026-11-28' },
    apartments: [
      {
        apartment_id: 'apt-14',
        apartment_number: '14',
        apartment_kind: 'APARTMENT',
        can_submit_readings: canSubmit,
        meters: [
          {
            meter_id: 'm-cold',
            resource_type: 'COLD_WATER',
            serial_number: 'CW-14',
            location_label: 'Kitchen',
            unit: 'm3',
            previous_value: '100.000',
            needs_start: false,
            previous_delta: '2.500',
            average_delta: '2.400',
            reading: allSubmitted
              ? {
                  reading_id: 'r-1',
                  value: '102.500',
                  previous_value: '100.000',
                  consumption_delta: '2.500',
                  source: 'RESIDENT',
                  is_anomaly_confirmed: false,
                  previous_origin: 'SUBMITTED',
                }
              : null,
            next_submission: hasNextSubmission
              ? {
                  period_code: '2026-11',
                  due_date: '2026-11-28',
                  final: false,
                  previous_value: '100.000',
                  needs_start: false,
                  average_delta: '2.400',
                  reading: allSubmitted
                    ? {
                        reading_id: 'r-1',
                        value: '102.500',
                        previous_value: '100.000',
                        consumption_delta: '2.500',
                        source: 'RESIDENT',
                        is_anomaly_confirmed: false,
                        previous_origin: 'SUBMITTED',
                      }
                    : null,
                }
              : null,
          },
        ],
      },
    ],
  }
}

test('DashboardView renders Morning Newspaper layout (pending, read-only/closed, calm), polls, notices, and Demo Emergency Services', async () => {
  const vite = await createClientVueViteServer()
  const { createApp, bodyNode, collectText, findAll, findByTestId, flushUpdates } =
    createFakeDomHarness()
  const originalFetch = globalThis.fetch
  const originalWindow = (globalThis as any).window
  const originalDocument = (globalThis as any).Document
  const originalShadowRoot = (globalThis as any).ShadowRoot
  const { windowObj } = createWindowSpy()
  ;(globalThis as any).window = windowObj
  ;(globalThis as any).Document = class FakeDocument {}
  ;(globalThis as any).ShadowRoot = class FakeShadowRoot {}

  let app: any = null
  try {
    const { setDemoUser } = await vite.ssrLoadModule('/src/api/client.js')
    const { useSessionStore } = await vite.ssrLoadModule('/src/stores/session.js')
    const { default: DashboardView } = await vite.ssrLoadModule(
      '/src/views/dashboard/DashboardView.vue',
    )

    let dashScenario: 'pending' | 'readonly_closed' | 'calm' = 'pending'

    globalThis.fetch = (async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString()

      if (url.includes('/meters/my-dashboard')) {
        const payload =
          dashScenario === 'calm'
            ? makeDashboardPayload({ allSubmitted: true })
            : dashScenario === 'readonly_closed'
              ? makeDashboardPayload({
                  allSubmitted: false,
                  canSubmit: false,
                  hasNextSubmission: false,
                })
              : makeDashboardPayload({ allSubmitted: false })
        return new Response(JSON.stringify(payload), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        })
      }
      if (url.includes('post_type=OFFICIAL_NOTICE')) {
        return new Response(
          JSON.stringify([
            {
              id: 'notice-1',
              post_type: 'OFFICIAL_NOTICE',
              origin: 'CHAIRMAN',
              category: 'ANNOUNCEMENTS',
              title: 'Chimney inspection 4 Dec',
              body: 'Sweep visits stairwell 1 between 10:00 and 13:00.',
              comments_enabled: false,
              target_scope: 'ALL_BUILDING',
              created_at: '2026-11-24T09:00:00Z',
              edited_at: null,
              hidden_at: null,
              is_mine: false,
              author_badge: { display_label: 'Chairman', role_badge: 'CHAIRMAN' },
            },
          ]),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        )
      }
      if (url.includes('/governance/polls')) {
        return new Response(
          JSON.stringify([
            {
              id: 'poll-1',
              kind: 'INFORMATIVE',
              title: 'Motion sensors in stairwell 2',
              description: 'Choose preferred option.',
              status: 'OPEN',
              target_scope: 'ALL_BUILDING',
              eligibility: 'RESIDENTS',
              unit: 'APARTMENT',
              closes_at: '2026-11-30T21:59:59Z',
              created_at: '2026-11-20T09:00:00Z',
              results_available: false,
              can_answer: true,
              answered: dashScenario === 'calm',
            },
          ]),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        )
      }
      return new Response(JSON.stringify([]), { status: 200 })
    }) as typeof fetch

    const pinia = createPinia()
    const router = makeRouter()
    await router.push('/')
    await router.isReady()
    setDemoUser(DEMO_USER_IDS.USER)

    const session = useSessionStore(pinia)
    // Populated demoUsers sets isDemoMode === true
    session.demoUsers = [
      {
        user_id: DEMO_USER_IDS.USER,
        label: 'Owner Apt 14',
        building_role: 'USER',
        apartment_number: '14',
        relation_type: 'OWNER',
      },
    ]
    session.me = {
      user_id: DEMO_USER_IDS.USER,
      building_id: 'b-1',
      building_role: 'USER',
      privacy_display_mode: 'APARTMENT_ONLY',
      locale: 'en',
      shared_access: true,
      memberships: [
        {
          membership_id: 'mem-14',
          apartment_id: 'apt-14',
          apartment_number: '14',
          apartment_kind: 'APARTMENT',
          entrance: 1,
          floor: 3,
          relation_type: 'OWNER',
          can_submit_readings: true,
          can_view_bills: true,
          can_vote: true,
          privacy_display_mode: 'APARTMENT_ONLY',
          since: '2026-01-01T00:00:00Z',
          preview_badge: { display_label: 'Apt. 14', role_badge: 'OWNER' },
        },
      ],
    } as any
    session.building = {
      building_id: 'b-1',
      name: 'KÜ Sõpruse 12',
      registry_code: '80012345',
      address: 'Sõpruse pst 12, Tallinn',
      heated_area_m2: '329.20',
      apartment_count: 6,
      entrance_count: 2,
    } as any

    const Root = defineComponent({
      setup() {
        return () => h(DashboardView)
      },
    })
    app = createApp(Root)
    app.use(pinia)
    app.use(router)
    app.mount(bodyNode as any)
    await flushUpdates(10)

    // 1. Editorial Masthead renders pending readings headline + primary CTA + Documents link
    const headline = findByTestId(bodyNode, 'dashboard-masthead-headline')
    assert.ok(headline)
    assert.ok(collectText(headline).includes('readings open'))
    const readingsBtn = findByTestId(bodyNode, 'dashboard-masthead-readings-btn')
    assert.ok(readingsBtn)
    assert.ok(collectText(readingsBtn).includes('Submit readings'))
    assert.ok(findByTestId(bodyNode, 'dashboard-agenda-documents-link'))

    // 2. Editorial feed renders open poll + official notice
    const pollCard = findByTestId(bodyNode, 'dashboard-agenda-poll-poll-1')
    assert.ok(pollCard)
    assert.ok(collectText(pollCard).includes('Motion sensors in stairwell 2'))
    const noticeCard = findByTestId(bodyNode, 'dashboard-editorial-notice')
    assert.ok(noticeCard)
    assert.ok(collectText(noticeCard).includes('Chimney inspection 4 Dec'))

    // 3. Summary card shows unit + Pending (0/1)
    const summaryCard = findByTestId(bodyNode, 'dashboard-summary-card')
    assert.ok(summaryCard)
    assert.ok(collectText(summaryCard).includes('Pending (0/1)'))

    // 4. Demo Emergency Services renders 4 demo contacts + strict tel: links + report issue CTA
    const emergencyCard = findByTestId(bodyNode, 'dashboard-emergency-services')
    assert.ok(emergencyCard)
    assert.ok(findByTestId(emergencyCard, 'emergency-services-placeholder-badge'))
    assert.ok(findByTestId(emergencyCard, 'emergency-report-issue-btn'))
    const telLinks = findAll(
      emergencyCard,
      (node: VTestNode) => node.tag === 'a' && typeof node.props.href === 'string',
    )
    assert.equal(telLinks.length, 4)
    assert.ok(telLinks.every((a: VTestNode) => String(a.props.href).startsWith('tel:+372')))
    assert.equal(findByTestId(emergencyCard, 'emergency-chairman-hint'), null)

    // 5. Read-only / closed submission window MUST NOT show "readings open" or primary "Submit readings" CTA
    dashScenario = 'readonly_closed'
    session.sessionRevision += 1
    await flushUpdates(10)
    assert.ok(collectText(findByTestId(bodyNode, 'dashboard-masthead-headline')!).includes('view-only'))
    assert.ok(collectText(findByTestId(bodyNode, 'dashboard-masthead-readings-btn')!).includes('View Readings'))
    assert.ok(collectText(findByTestId(bodyNode, 'dashboard-summary-card')!).includes('Read-only'))

    // 6. Calm transition (allSubmitted = true, poll answered = true)
    dashScenario = 'calm'
    session.sessionRevision += 1
    await flushUpdates(10)

    assert.ok(findByTestId(bodyNode, 'dashboard-calm-badge'))
    assert.ok(collectText(findByTestId(bodyNode, 'dashboard-masthead-headline')!).includes('calm'))
    assert.ok(collectText(findByTestId(bodyNode, 'dashboard-agenda-poll-poll-1')!).includes('Voted'))
  } finally {
    app?.unmount?.()
    globalThis.fetch = originalFetch
    ;(globalThis as any).window = originalWindow
    ;(globalThis as any).Document = originalDocument
    ;(globalThis as any).ShadowRoot = originalShadowRoot
    await vite.close()
  }
})

test('DashboardView isolates !shared_access, avoids fake phones in production (#075), handles view-only polls, me===null, 500 retry, and AbortController', async () => {
  const vite = await createClientVueViteServer()
  const { createApp, bodyNode, collectText, findAll, findByTestId, flushUpdates } =
    createFakeDomHarness()
  const originalFetch = globalThis.fetch
  const originalWindow = (globalThis as any).window
  const originalDocument = (globalThis as any).Document
  const originalShadowRoot = (globalThis as any).ShadowRoot
  const { windowObj } = createWindowSpy()
  ;(globalThis as any).window = windowObj
  ;(globalThis as any).Document = class FakeDocument {}
  ;(globalThis as any).ShadowRoot = class FakeShadowRoot {}

  let app: any = null
  try {
    const { setDemoUser } = await vite.ssrLoadModule('/src/api/client.js')
    const { useSessionStore } = await vite.ssrLoadModule('/src/stores/session.js')
    const { default: DashboardView } = await vite.ssrLoadModule(
      '/src/views/dashboard/DashboardView.vue',
    )

    let mode: 'ok' | 'fail500' | 'slow' = 'ok'
    let issuesFetchCount = 0
    let abortCount = 0

    globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString()
      init?.signal?.addEventListener('abort', () => {
        abortCount += 1
      })

      if (url.includes('/meters/my-dashboard')) {
        if (mode === 'fail500') {
          return new Response(
            JSON.stringify({ error_code: 'INTERNAL_ERROR', message: 'Temporary failure' }),
            { status: 500, headers: { 'Content-Type': 'application/json' } },
          )
        }
        if (mode === 'slow') {
          return new Promise<Response>((_resolve, reject) => {
            init?.signal?.addEventListener('abort', () => {
              reject(new DOMException('Aborted', 'AbortError'))
            })
          })
        }
        return new Response(
          JSON.stringify({
            period: { period_code: '2026-11', status: 'OPEN', due_date: '2026-11-28' },
            apartments: [],
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        )
      }
      if (url.includes('/governance/polls')) {
        return new Response(
          JSON.stringify([
            {
              id: 'poll-owners-only',
              kind: 'FORMAL_DECISION',
              title: 'Owners reserve fund decision',
              description: 'Owners only.',
              status: 'OPEN',
              target_scope: 'ALL_BUILDING',
              eligibility: 'OWNERS',
              unit: 'APARTMENT',
              closes_at: '2026-11-30T21:59:59Z',
              created_at: '2026-11-20T09:00:00Z',
              results_available: false,
              can_answer: false,
              answered: false,
            },
          ]),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        )
      }
      if (url.includes('/issues')) {
        issuesFetchCount += 1
        return new Response(JSON.stringify([]), { status: 200 })
      }
      return new Response(JSON.stringify([]), { status: 200 })
    }) as typeof fetch

    const pinia = createPinia()
    const router = makeRouter()
    await router.push('/')
    await router.isReady()

    // Non-demo installation (demoUsers === []) + Parking tenant without shared_access
    setDemoUser(DEMO_USER_IDS.TENANT)
    const session = useSessionStore(pinia)
    session.demoUsers = []
    session.me = {
      user_id: DEMO_USER_IDS.TENANT,
      building_id: 'b-1',
      building_role: 'USER',
      privacy_display_mode: 'APARTMENT_ONLY',
      locale: 'en',
      shared_access: false,
      memberships: [
        {
          membership_id: 'mem-p7',
          apartment_id: 'apt-p7',
          apartment_number: 'P-07',
          apartment_kind: 'PARKING',
          entrance: null,
          floor: null,
          relation_type: 'TENANT',
          can_submit_readings: true,
          can_view_bills: true,
          can_vote: false,
          privacy_display_mode: 'APARTMENT_ONLY',
          since: '2026-01-01T00:00:00Z',
          preview_badge: { display_label: 'P-07', role_badge: 'TENANT' },
        },
      ],
    } as any

    const Root = defineComponent({
      setup() {
        return () => h(DashboardView)
      },
    })
    app = createApp(Root)
    app.use(pinia)
    app.use(router)
    app.mount(bodyNode as any)
    await flushUpdates(10)

    // 1. Fail-closed on 200 OK DOM for !shared_access parking tenant
    assert.equal(issuesFetchCount, 0)
    assert.equal(findByTestId(bodyNode, 'emergency-report-issue-btn'), null)
    assert.equal(findByTestId(bodyNode, 'dashboard-agenda-issues'), null)
    assert.equal(findByTestId(bodyNode, 'dashboard-agenda-documents-link'), null)

    // 2. #075: Zero made-up emergency phone numbers/tel: links when isDemoMode === false
    const prodEmergency = findByTestId(bodyNode, 'dashboard-emergency-services')
    assert.ok(prodEmergency)
    assert.ok(findByTestId(prodEmergency, 'emergency-services-empty'))
    assert.equal(findByTestId(prodEmergency, 'emergency-services-placeholder-badge'), null)
    assert.equal(
      findAll(prodEmergency, (n: VTestNode) => n.tag === 'a').length,
      0,
    )

    // 3. Ineligible poll (can_answer: false, answered: false) MUST show "View only", NOT "Voted"
    const ownersPoll = findByTestId(bodyNode, 'dashboard-agenda-poll-poll-owners-only')
    assert.ok(ownersPoll)
    const pollText = collectText(ownersPoll)
    assert.ok(pollText.includes('View only'))
    assert.equal(pollText.includes('Voted'), false)
    assert.ok(collectText(findByTestId(bodyNode, 'dashboard-summary-card')!).includes('view only'))

    // 4. Missing session (me === null) fails closed across privileged UI
    session.me = null
    session.sessionRevision += 1
    await flushUpdates(10)
    assert.equal(issuesFetchCount, 0)
    assert.equal(findByTestId(bodyNode, 'dashboard-staff-summary-card'), null)
    assert.equal(findByTestId(bodyNode, 'emergency-report-issue-btn'), null)

    // 5. 500 error triggers ErrorCard, Retry starts slow fetch, switching user aborts it cleanly
    mode = 'fail500'
    session.sessionRevision += 1
    await flushUpdates(10)
    assert.equal(findByTestId(bodyNode, 'dashboard-editorial-feed'), null)
    assert.ok(findAll(bodyNode, (n) => n.props.role === 'alert').length > 0)

    mode = 'slow'
    const retryBtn = findAll(bodyNode, (n) => n.tag === 'button').find((b) =>
      collectText(b).toLowerCase().includes('try again'),
    )
    assert.ok(retryBtn)
    retryBtn.props.onClick?.()
    await flushUpdates(2)

    mode = 'ok'
    setDemoUser(DEMO_USER_IDS.CHAIRMAN)
    session.me = {
      user_id: DEMO_USER_IDS.CHAIRMAN,
      building_id: 'b-1',
      building_role: 'CHAIRMAN',
      privacy_display_mode: 'FULL_NAME',
      locale: 'en',
      shared_access: true,
      memberships: [],
    } as any
    session.sessionRevision += 1
    await flushUpdates(10)

    assert.ok(abortCount >= 1, 'Expected slow request to be aborted on user switch')
    assert.ok(findByTestId(bodyNode, 'dashboard-staff-summary-card'))
    assert.ok(findByTestId(bodyNode, 'dashboard-masthead-matrix-btn'))
    assert.ok(findByTestId(bodyNode, 'emergency-chairman-hint'))
    assert.ok(findByTestId(bodyNode, 'emergency-report-issue-btn'))
    assert.ok(issuesFetchCount >= 1)
  } finally {
    app?.unmount?.()
    globalThis.fetch = originalFetch
    ;(globalThis as any).window = originalWindow
    ;(globalThis as any).Document = originalDocument
    ;(globalThis as any).ShadowRoot = originalShadowRoot
    await vite.close()
  }
})

test('DashboardEmergencyServices omits tel: hyperlink on unsafe phone strings and defaults showReportIssue to false', async () => {
  const vite = await createClientVueViteServer()
  const { createApp, bodyNode, findAll, findByTestId, flushUpdates } = createFakeDomHarness()
  const originalWindow = (globalThis as any).window
  const originalDocument = (globalThis as any).Document
  const originalShadowRoot = (globalThis as any).ShadowRoot
  const { windowObj } = createWindowSpy()
  ;(globalThis as any).window = windowObj
  ;(globalThis as any).Document = class FakeDocument {}
  ;(globalThis as any).ShadowRoot = class FakeShadowRoot {}

  try {
    const { default: DashboardEmergencyServices } = await vite.ssrLoadModule(
      '/src/views/dashboard/components/DashboardEmergencyServices.vue',
    )
    const pinia = createPinia()
    const router = makeRouter()
    await router.push('/')
    await router.isReady()

    const Root = defineComponent({
      setup() {
        return () =>
          h(DashboardEmergencyServices, {
            services: [
              {
                id: 'unsafe-1',
                role: 'PLUMBER',
                service_name: 'Unsafe Service',
                phone: ['javascript', ':alert(1)'].join(''),
                hours: '08:00-18:00',
                is_24h: false,
                sort_order: 1,
              },
              {
                id: 'valid-1',
                role: 'EMERGENCY_DISPATCH',
                service_name: 'Valid Dispatch',
                phone: '+3726001122',
                hours: '24/7',
                is_24h: true,
                sort_order: 2,
              },
            ],
            isPlaceholder: false,
          })
      },
    })
    const app = createApp(Root)
    app.use(pinia)
    app.use(router)
    app.mount(bodyNode as any)
    await flushUpdates(4)

    // Default showReportIssue MUST fail closed to false
    assert.equal(findByTestId(bodyNode, 'emergency-report-issue-btn'), null)
    // Only the valid E.164 service produces a tel: anchor
    const links = findAll(bodyNode, (n: VTestNode) => n.tag === 'a')
    assert.equal(links.length, 1)
    assert.equal(links[0].props.href, 'tel:+3726001122')

    app.unmount()
  } finally {
    ;(globalThis as any).window = originalWindow
    ;(globalThis as any).Document = originalDocument
    ;(globalThis as any).ShadowRoot = originalShadowRoot
    await vite.close()
  }
})
