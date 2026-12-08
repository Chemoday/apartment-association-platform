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

test('PollsView supports Master-Detail Split voting (multi-error + save), dirty switch guard, closed Results default with Your vote highlight, Compact Table, and search reset', async () => {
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
    const { default: PollsView } = await vite.ssrLoadModule(
      '/src/views/polls/PollsView.vue',
    )

    const openPollDetail: any = {
      id: 'poll-open-1',
      kind: 'INFORMATIVE',
      title: 'Spring courtyard clean-up Saturday',
      description: 'Pick the Saturday that works best and add tools you can bring.',
      status: 'OPEN',
      target_scope: 'ALL_BUILDING',
      eligibility: 'RESIDENTS',
      unit: 'APARTMENT',
      closes_at: '2026-12-20T21:59:59Z',
      opened_at: '2026-12-01T09:00:00Z',
      closed_at: null,
      cancelled_at: null,
      created_at: '2026-12-01T08:00:00Z',
      results_available: false,
      can_answer: true,
      answerable_apartment_ids: ['apt-14'],
      questions: [
        {
          id: 'q-1',
          position: 1,
          text: 'Which Saturday suits you?',
          answer_mode: 'SINGLE_CHOICE',
          value_type: 'DATE',
          required: true,
          options: [
            { id: 'opt-1', position: 1, value: '2026-12-12' },
            { id: 'opt-2', position: 2, value: '2026-12-19' },
          ],
        },
        {
          id: 'q-2',
          position: 2,
          text: 'How many rakes or shovels can you bring?',
          answer_mode: 'OWN_VALUE',
          value_type: 'NUMBER',
          required: true,
          min_value: '0',
          max_value: '10',
          options: [],
        },
      ],
      my_ballots: [],
    }

    const closedPollDetail: any = {
      id: 'poll-closed-2',
      kind: 'INFORMATIVE',
      title: 'Bicycle shed paint color',
      description: 'Final decision poll for the new courtyard shed.',
      status: 'CLOSED',
      target_scope: 'ALL_BUILDING',
      eligibility: 'RESIDENTS',
      unit: 'APARTMENT',
      closes_at: '2026-11-20T21:59:59Z',
      opened_at: '2026-11-01T09:00:00Z',
      closed_at: '2026-11-20T22:00:00Z',
      cancelled_at: null,
      created_at: '2026-11-01T08:00:00Z',
      results_available: true,
      can_answer: false,
      answerable_apartment_ids: ['apt-14'],
      questions: [
        {
          id: 'q-c1',
          position: 1,
          text: 'Preferred timber stain?',
          answer_mode: 'SINGLE_CHOICE',
          value_type: 'TEXT',
          required: true,
          options: [
            { id: 'opt-c1', position: 1, value: 'Warm Nordic Oak' },
            { id: 'opt-c2', position: 2, value: 'Charcoal Pine' },
          ],
        },
      ],
      my_ballots: [
        {
          apartment_id: 'apt-14',
          answers: [{ question_id: 'q-c1', option_ids: ['opt-c1'], value: null }],
          updated_at: '2026-11-10T11:00:00Z',
        },
      ],
    }

    const pollSummaries = [
      {
        ...openPollDetail,
        answered: false,
      },
      {
        ...closedPollDetail,
        answered: true,
      },
    ]

    const submittedPayloads: any[] = []

    globalThis.fetch = async (url: string | URL | Request, init?: RequestInit) => {
      const urlStr = String(url)
      const method = (init?.method || 'GET').toUpperCase()

      if (/\/api\/v1\/governance\/polls\/([^/]+)\/results$/.test(urlStr)) {
        return new Response(
          JSON.stringify({
            poll_id: 'poll-closed-2',
            status: 'CLOSED',
            unit: 'APARTMENT',
            participation: { answered: 12, electorate: 16 },
            questions: [
              {
                question_id: 'q-c1',
                answered: 12,
                options: [
                  { option_id: 'opt-c1', count: 9 },
                  { option_id: 'opt-c2', count: 3 },
                ],
                number: null,
                dates: null,
                texts: null,
              },
            ],
          }),
          { status: 200, headers: { 'content-type': 'application/json' } },
        )
      }

      if (/\/api\/v1\/governance\/polls\/([^/]+)\/ballot$/.test(urlStr) && method === 'PUT') {
        const body = JSON.parse(String(init?.body || '{}'))
        submittedPayloads.push(body)
        openPollDetail.my_ballots = [
          {
            apartment_id: 'apt-14',
            answers: body.answers,
            updated_at: '2026-12-08T04:00:00Z',
          },
        ]
        pollSummaries[0].answered = true
        return new Response(JSON.stringify(openPollDetail), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        })
      }

      if (/\/api\/v1\/governance\/polls\/([^/?]+)$/.test(urlStr) && method === 'GET') {
        const match = urlStr.match(/\/api\/v1\/governance\/polls\/([^/?]+)$/)
        const id = match?.[1]
        const target = id === 'poll-open-1' ? openPollDetail : id === 'poll-closed-2' ? closedPollDetail : null
        if (!target) {
          return new Response(JSON.stringify({ error_code: 'POLL_NOT_FOUND' }), {
            status: 404,
            headers: { 'content-type': 'application/json' },
          })
        }
        return new Response(JSON.stringify(target), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        })
      }

      if (urlStr.includes('/api/v1/governance/polls') && method === 'GET') {
        return new Response(JSON.stringify(pollSummaries), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        })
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
        { path: '/polls', name: 'polls', component: PollsView },
        { path: '/polls/:pollId', name: 'poll-detail', component: Dummy },
        { path: '/polls/:pollId/results', name: 'poll-results', component: Dummy },
      ],
    })
    await router.push('/polls')
    await router.isReady()

    const session = useSessionStore(pinia)
    session.me = {
      user_id: DEMO_USER_IDS.USER,
      building_role: 'USER',
      shared_access: true,
      apartments: [],
    } as any

    const app = createApp(defineComponent({ render: () => h(PollsView) }))
    app.use(pinia)
    app.use(router)
    app.mount(bodyNode)
    await flushUpdates()
    await flushUpdates()

    // 1. Master-Detail Split renders switcher, 2 rows, and open poll inspector
    assert.ok(findByTestId(bodyNode, 'polls-view-mode-switcher'))
    assert.ok(findByTestId(bodyNode, 'polls-mode-split'))
    const splitRows = findAll(bodyNode, (n) => n.props['data-testid'] === 'polls-split-row')
    assert.equal(splitRows.length, 2)
    assert.ok(findByTestId(bodyNode, 'poll-ballot-form'))

    // 2. Submitting empty ballot reveals ALL invalid required questions at once (q-1 and q-2)
    const formEl = findAll(bodyNode, (n) => n.tag === 'form' && typeof n.props.onSubmit === 'function')[0]
    assert.ok(formEl)
    await formEl.props.onSubmit({ preventDefault() {} })
    await flushUpdates()
    assert.ok(findByTestId(bodyNode, 'poll-question-error-q-1'))
    assert.ok(findByTestId(bodyNode, 'poll-question-error-q-2'))

    // Answer both questions and submit
    const radios = findAll(bodyNode, (n) => n.tag === 'input' && n.props.type === 'radio')
    assert.ok(radios.length >= 1)
    await radios[0].props.onChange()
    const numInput = findAll(bodyNode, (n) => n.tag === 'input' && n.props.inputmode === 'decimal')[0]
    assert.ok(numInput)
    setInputValue(numInput, '2')
    await flushUpdates()

    await formEl.props.onSubmit({ preventDefault() {} })
    await flushUpdates()
    await flushUpdates()

    assert.equal(submittedPayloads.length, 1)
    assert.ok(findByTestId(bodyNode, 'poll-saved-banner'))
    assert.ok(findByTestId(bodyNode, 'poll-my-ballots-section'))

    // 3. Make an unsaved edit and try switching to Closed poll -> dirty switch guard activates
    setInputValue(numInput, '3')
    await flushUpdates()
    await splitRows[1].props.onClick()
    await flushUpdates()

    assert.ok(findByTestId(bodyNode, 'polls-unsaved-switch-banner'))
    const confirmSwitchBtn = findByTestId(bodyNode, 'polls-confirm-switch-btn')
    assert.ok(confirmSwitchBtn)
    await confirmSwitchBtn.props.onClick()
    await flushUpdates()
    await flushUpdates()

    // Closed poll defaults directly to Results tab, with Your vote badge and progressbar roles
    const resultsSection = findByTestId(bodyNode, 'poll-results-section')
    assert.ok(resultsSection, 'Expected Closed poll to default to Results tab')
    assert.ok(findByTestId(bodyNode, 'poll-result-my-vote-opt-c1'))
    const progressBars = findAll(bodyNode, (n) => n.props.role === 'progressbar')
    assert.ok(progressBars.length >= 2)
    assert.match(collectText(resultsSection), /Warm Nordic Oak/)

    // 4. Switch to Compact Table mode, expand a poll, and test search zero-results + reset
    const tableModeBtn = findByTestId(bodyNode, 'polls-mode-table')
    assert.ok(tableModeBtn)
    await tableModeBtn.props.onClick()
    await flushUpdates()

    assert.ok(findByTestId(bodyNode, 'polls-compact-table'))
    const expandBtn = findByTestId(bodyNode, 'table-poll-expand-poll-open-1')
    assert.ok(expandBtn)
    await expandBtn.props.onClick()
    await flushUpdates()
    await flushUpdates()
    assert.ok(findByTestId(bodyNode, 'poll-inline-inspector'))

    // Verify Compact Table unsaved-ballot guard activates when collapsing dirty expanded row
    const tableNumInput = findAll(bodyNode, (n) => n.tag === 'input' && n.props.inputmode === 'decimal')[0]
    assert.ok(tableNumInput)
    setInputValue(tableNumInput, '4')
    await flushUpdates()
    await expandBtn.props.onClick()
    await flushUpdates()
    assert.ok(findByTestId(bodyNode, 'polls-unsaved-switch-banner'))
    const confirmTableCollapse = findByTestId(bodyNode, 'polls-confirm-switch-btn')
    assert.ok(confirmTableCollapse)
    await confirmTableCollapse.props.onClick()
    await flushUpdates()

    const searchInput = findByTestId(bodyNode, 'polls-search-input')
    assert.ok(searchInput)
    setInputValue(searchInput, 'unmatched-poll-xyz')
    await flushUpdates()
    assert.ok(findByTestId(bodyNode, 'polls-empty-state'))

    const resetBtn = findByTestId(bodyNode, 'polls-reset-filters-btn')
    assert.ok(resetBtn)
    await resetBtn.props.onClick()
    await flushUpdates()
    assert.equal(findByTestId(bodyNode, 'polls-empty-state'), null)
    assert.ok(findByTestId(bodyNode, 'polls-compact-table'))

    app.unmount()
  } finally {
    globalThis.fetch = originalFetch
    ;(globalThis as any).window = originalWindow
    ;(globalThis as any).Document = originalDocument
    ;(globalThis as any).ShadowRoot = originalShadowRoot
    await vite.close()
  }
})
