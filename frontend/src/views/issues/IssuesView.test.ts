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

function setCheckboxValue(node: VTestNode, checked: boolean) {
  ;(node as any).checked = checked
  if (typeof node.props['onUpdate:modelValue'] === 'function') {
    node.props['onUpdate:modelValue'](checked)
  }
  if (typeof node.props.onChange === 'function') {
    node.props.onChange({ target: { checked } })
  }
  node.dispatchEvent?.({ type: 'change', target: { checked } })
}

function makeIssueSummary(overrides: Record<string, any> = {}) {
  return {
    id: 'iss-1',
    title: 'Stairwell 1 ground floor light flickering',
    category: 'LIGHTING',
    entrance: 1,
    place: '1st floor vestibule',
    status: 'REPORTED',
    urgent: false,
    followers: 4,
    i_follow: false,
    can_follow: true,
    i_reported: false,
    photos: [],
    created_at: '2026-11-28T09:15:00+02:00',
    updated_at: '2026-11-29T10:00:00+02:00',
    ended_at: null,
    ...overrides,
  }
}

function makeIssueView(summary: ReturnType<typeof makeIssueSummary>, overrides: Record<string, any> = {}) {
  return {
    ...summary,
    description: 'Light turns off intermittently every evening around 19:00.',
    author_label: 'Resident, Ent. 1',
    public_note: null,
    contractor_info: null,
    planned_date: null,
    duplicate_of_id: null,
    duplicate_of_title: null,
    timeline: [
      {
        action: 'REPORTED',
        status: 'REPORTED',
        at: '2026-11-28T09:15:00+02:00',
      },
    ],
    can_unfollow: summary.i_follow && !summary.i_reported,
    can_edit: summary.i_reported && summary.status === 'REPORTED',
    can_withdraw: summary.i_reported && summary.status === 'REPORTED',
    can_add_photo: summary.i_reported,
    photos_delete_at: null,
    ...overrides,
  }
}

test('IssuesView supports Master-Detail Split, Compact Table expand/+1, zero-result filter reset, and IssueFormModal validation/urgent/Escape flows', async () => {
  const vite = await createClientVueViteServer()
  const {
    createApp,
    bodyNode,
    collectText,
    findAll,
    findByTestId,
    flushUpdates,
  } = createFakeDomHarness()
  const originalFetch = globalThis.fetch
  const originalWindow = (globalThis as any).window
  const originalDocument = (globalThis as any).Document
  const originalShadowRoot = (globalThis as any).ShadowRoot
  const { windowObj } = createWindowSpy()
  ;(globalThis as any).window = windowObj
  ;(globalThis as any).Document = class FakeDocument {}
  ;(globalThis as any).ShadowRoot = class FakeShadowRoot {}

  try {
    const { setDemoUser } = await vite.ssrLoadModule('/src/api/client.js')
    const { useSessionStore } = await vite.ssrLoadModule('/src/stores/session.js')
    const { default: IssuesView } = await vite.ssrLoadModule(
      '/src/views/issues/IssuesView.vue',
    )

    const issue1 = makeIssueSummary({
      id: 'iss-1',
      title: 'Stairwell 1 light out',
      followers: 4,
      can_follow: true,
      i_follow: false,
    })
    const issue2 = makeIssueSummary({
      id: 'iss-2',
      title: 'Yard gate squeaking loudly',
      category: 'YARD',
      entrance: null,
      place: 'South gate',
      status: 'IN_PROGRESS',
      followers: 7,
      can_follow: false,
      i_follow: true,
    })

    let currentIssues = [issue1, issue2]
    let createAttempt = 0
    const followCalls: string[] = []

    globalThis.fetch = async (url: string | URL | Request, init?: RequestInit) => {
      const urlStr = String(url)
      const method = (init?.method || 'GET').toUpperCase()

      if (urlStr.endsWith('/api/v1/issues/form') && method === 'GET') {
        return new Response(
          JSON.stringify({
            urgent_enabled: true,
            uploads_enabled: true,
            apartment_ids: ['apt-14'],
            entrances: [1, 2],
          }),
          { status: 200, headers: { 'content-type': 'application/json' } },
        )
      }

      if (/\/api\/v1\/issues\/([^/]+)\/follow$/.test(urlStr) && method === 'PUT') {
        const match = urlStr.match(/\/api\/v1\/issues\/([^/]+)\/follow$/)
        const issueId = match?.[1] || ''
        followCalls.push(issueId)
        currentIssues = currentIssues.map((item) =>
          item.id === issueId
            ? { ...item, followers: item.followers + 1, i_follow: true, can_follow: false }
            : item,
        )
        const updated = currentIssues.find((i) => i.id === issueId) || issue1
        return new Response(JSON.stringify(makeIssueView(updated)), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        })
      }

      if (/\/api\/v1\/issues\/([^/?]+)$/.test(urlStr) && method === 'GET') {
        const match = urlStr.match(/\/api\/v1\/issues\/([^/?]+)$/)
        const issueId = match?.[1] || ''
        const found = currentIssues.find((i) => i.id === issueId)
        if (!found) {
          return new Response(JSON.stringify({ error_code: 'ISSUE_NOT_FOUND' }), {
            status: 404,
            headers: { 'content-type': 'application/json' },
          })
        }
        return new Response(JSON.stringify(makeIssueView(found)), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        })
      }

      if (urlStr.includes('/api/v1/issues') && method === 'GET') {
        return new Response(JSON.stringify(currentIssues), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        })
      }

      if (urlStr.endsWith('/api/v1/issues') && method === 'POST') {
        createAttempt += 1
        if (createAttempt === 1) {
          return new Response(
            JSON.stringify({
              error_code: 'VALIDATION_ERROR',
              errors: [{ loc: ['body', 'title'], message: 'TITLE_TOO_LONG', type: 'value_error' }],
            }),
            { status: 422, headers: { 'content-type': 'application/json' } },
          )
        }
        return new Response(
          JSON.stringify({
            error_code: 'RATE_LIMITED',
            retry_after_seconds: 1800,
          }),
          { status: 429, headers: { 'content-type': 'application/json' } },
        )
      }

      return new Response(JSON.stringify({}), {
        status: 404,
        headers: { 'content-type': 'application/json' },
      })
    }

    setDemoUser(DEMO_USER_IDS.USER)
    const pinia = createPinia()
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/', name: 'dashboard', component: Dummy },
        { path: '/issues', name: 'issues', component: IssuesView },
        { path: '/issues/:issueId', name: 'issue-detail', component: Dummy },
        { path: '/building', name: 'building', component: Dummy },
        { path: '/messages', name: 'messages', component: Dummy },
      ],
    })
    await router.push('/issues')
    await router.isReady()

    const session = useSessionStore(pinia)
    session.selectedApartmentId = 'apt-14'

    const app = createApp(defineComponent({ render: () => h(IssuesView) }))
    app.use(pinia)
    app.use(router)
    app.mount(bodyNode)
    await flushUpdates()
    await flushUpdates()

    // 1. Master-Detail Split renders switcher, queue rows, and loads first issue into inspector
    assert.ok(findByTestId(bodyNode, 'issues-view-mode-switcher'))
    assert.ok(findByTestId(bodyNode, 'issues-mode-split'))
    const splitRows = findAll(bodyNode, (n) => n.props['data-testid'] === 'issues-split-row')
    assert.equal(splitRows.length, 2)
    const inspector = findByTestId(bodyNode, 'issue-inline-inspector')
    assert.ok(inspector, 'Expected IssueInlineInspector in split mode')
    assert.match(collectText(inspector), /Stairwell 1 light out/)

    // 2. Switch to Compact Overview Table, expand row, and click +1 follow
    const tableModeBtn = findByTestId(bodyNode, 'issues-mode-table')
    assert.ok(tableModeBtn)
    await tableModeBtn.props.onClick()
    await flushUpdates()

    assert.ok(findByTestId(bodyNode, 'issues-compact-table'))
    const followBtn = findByTestId(bodyNode, 'table-issue-follow-iss-1')
    assert.ok(followBtn)
    await followBtn.props.onClick({ stopPropagation() {} })
    await flushUpdates()
    assert.deepEqual(followCalls, ['iss-1'])

    const expandBtn = findByTestId(bodyNode, 'table-issue-expand-iss-2')
    assert.ok(expandBtn)
    await expandBtn.props.onClick()
    await flushUpdates()
    await flushUpdates()
    const expandedInspector = findByTestId(bodyNode, 'issue-inline-inspector')
    assert.ok(expandedInspector)
    assert.match(collectText(expandedInspector), /Yard gate squeaking loudly/)

    // 3. Zero-results search shows empty state & clear filters button restores issues
    const searchInput = findByTestId(bodyNode, 'issues-search-input')
    assert.ok(searchInput)
    setInputValue(searchInput, 'nonexistent-query-xyz')
    await flushUpdates()

    assert.ok(findByTestId(bodyNode, 'issues-empty-state'))
    const resetBtn = findByTestId(bodyNode, 'issues-reset-filters-btn')
    assert.ok(resetBtn)
    await resetBtn.props.onClick()
    await flushUpdates()

    assert.equal(findByTestId(bodyNode, 'issues-empty-state'), null)
    assert.ok(findByTestId(bodyNode, 'issues-compact-table'))

    // 4. Open Report Issue Modal: check Urgent 112 disclaimer, 422 field error, 429 banner, and Escape close
    const reportBtn = findByTestId(bodyNode, 'report-issue-button')
    assert.ok(reportBtn)
    await reportBtn.props.onClick()
    await flushUpdates()
    await flushUpdates()

    const urgentCheckbox = findByTestId(bodyNode, 'issue-urgent-checkbox')
    assert.ok(urgentCheckbox, 'Expected urgent checkbox when urgent_enabled=true')
    assert.equal(findByTestId(bodyNode, 'issue-urgent-disclaimer'), null)
    setCheckboxValue(urgentCheckbox, true)
    await flushUpdates()
    const urgentDisclaimer = findByTestId(bodyNode, 'issue-urgent-disclaimer')
    assert.ok(urgentDisclaimer, 'Expected urgent emergency 112 disclaimer')
    assert.match(collectText(urgentDisclaimer), /112/)

    // Submit valid client draft so backend returns 422 field error for title
    const titleInput = findByTestId(bodyNode, 'issue-title-input')
    const descInput = findByTestId(bodyNode, 'issue-description-input')
    assert.ok(titleInput && descInput)
    setInputValue(titleInput, 'Broken stair lamp on 1st floor')
    setInputValue(descInput, 'The lamp near the mailbox has stopped working completely.')
    await flushUpdates()

    const formEl = findAll(bodyNode, (n) => n.tag === 'form' && typeof n.props.onSubmit === 'function')[0]
    assert.ok(formEl)
    await formEl.props.onSubmit({ preventDefault() {} })
    await flushUpdates()

    assert.ok(findByTestId(bodyNode, 'issue-title-error'), 'Expected backend 422 mapped to title error')

    // Edit title slightly and submit again -> backend returns 429 RATE_LIMITED banner
    setInputValue(titleInput, 'Broken stair lamp on first floor')
    await flushUpdates()
    await formEl.props.onSubmit({ preventDefault() {} })
    await flushUpdates()

    const formErrorBanner = findByTestId(bodyNode, 'issue-form-error')
    assert.ok(formErrorBanner, 'Expected 429 rate-limit error banner')

    // Press Escape -> with dirty draft, inline discard confirmation appears (modal stays open safely)
    windowObj.dispatchEvent({ type: 'keydown', key: 'Escape', preventDefault() {} })
    await flushUpdates()
    const discardConfirm = findByTestId(bodyNode, 'issue-discard-confirm')
    assert.ok(discardConfirm, 'Expected unsaved draft confirmation on Escape')
    const confirmCloseBtn = findByTestId(bodyNode, 'issue-discard-confirm-btn')
    assert.ok(confirmCloseBtn)
    await confirmCloseBtn.props.onClick()
    await flushUpdates()
    assert.equal(findByTestId(bodyNode, 'issue-title-input'), null)

    app.unmount()
  } finally {
    globalThis.fetch = originalFetch
    ;(globalThis as any).window = originalWindow
    ;(globalThis as any).Document = originalDocument
    ;(globalThis as any).ShadowRoot = originalShadowRoot
    await vite.close()
  }
})
