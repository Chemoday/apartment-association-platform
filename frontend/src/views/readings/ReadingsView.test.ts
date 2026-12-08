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
} from '../../test/mountWithApp.js'

const Dummy = { template: '<div />' }

test('ReadingsView supports Master-Detail Split, Compact Table with 2-step anomaly, historical locked banner, and unmetered object empty state', async () => {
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
    const { default: ReadingsView } = await vite.ssrLoadModule(
      '/src/views/readings/ReadingsView.vue',
    )

    const postedBodies: Array<Record<string, any>> = []

    globalThis.fetch = async (url: string | URL | Request, init?: RequestInit) => {
      const urlStr = String(url)
      const method = (init?.method || 'GET').toUpperCase()

      if (urlStr.endsWith('/api/v1/meters/periods')) {
        return new Response(
          JSON.stringify({
            periods: [
              { period_code: '2026-11', status: 'OPEN_FOR_RESIDENTS', due_date: '2026-12-04' },
              { period_code: '2026-10', status: 'LOCKED', due_date: '2026-11-04' },
            ],
          }),
          { status: 200, headers: { 'content-type': 'application/json' } },
        )
      }

      if (urlStr.includes('/api/v1/meters/my-dashboard')) {
        const isLocked = urlStr.includes('period_code=2026-10')
        return new Response(
          JSON.stringify({
            period: isLocked
              ? { period_code: '2026-10', status: 'LOCKED', due_date: '2026-11-04' }
              : { period_code: '2026-11', status: 'OPEN_FOR_RESIDENTS', due_date: '2026-12-04' },
            apartments: [
              {
                apartment_id: 'apt-14',
                apartment_number: '14',
                apartment_kind: 'APARTMENT',
                can_submit_readings: true,
                meters: [
                  {
                    meter_id: 'm-kitchen',
                    resource_type: 'COLD_WATER',
                    serial_number: 'CW-101',
                    location_label: 'Kitchen',
                    unit: 'm3',
                    previous_value: '80.000',
                    needs_start: false,
                    previous_delta: '2.000',
                    average_delta: '2.100',
                    reading: {
                      reading_id: 'r-kitchen-10',
                      value: '82.000',
                      previous_value: '80.000',
                      consumption_delta: '2.000',
                      source: 'RESIDENT',
                      is_anomaly_confirmed: false,
                      previous_origin: 'SUBMITTED',
                    },
                    next_submission: isLocked
                      ? null
                      : {
                          period_code: '2026-11',
                          due_date: '2026-12-04',
                          final: false,
                          previous_value: '82.000',
                          needs_start: false,
                          average_delta: '2.100',
                          reading: {
                            reading_id: 'r-kitchen-11',
                            value: '84.100',
                            previous_value: '82.000',
                            consumption_delta: '2.100',
                            source: 'RESIDENT',
                            is_anomaly_confirmed: false,
                            previous_origin: 'SUBMITTED',
                          },
                        },
                  },
                  {
                    meter_id: 'm-bath',
                    resource_type: 'HOT_WATER',
                    serial_number: 'HW-202',
                    location_label: 'Bathroom',
                    unit: 'm3',
                    previous_value: '50.000',
                    needs_start: false,
                    previous_delta: '1.500',
                    average_delta: '1.600',
                    reading: {
                      reading_id: 'r-bath-10',
                      value: '51.500',
                      previous_value: '50.000',
                      consumption_delta: '1.500',
                      source: 'RESIDENT',
                      is_anomaly_confirmed: false,
                      previous_origin: 'SUBMITTED',
                    },
                    next_submission: isLocked
                      ? null
                      : {
                          period_code: '2026-11',
                          due_date: '2026-12-04',
                          final: false,
                          previous_value: '51.500',
                          needs_start: false,
                          average_delta: '1.600',
                          reading: null,
                        },
                  },
                ],
              },
              {
                apartment_id: 'park-1',
                apartment_number: 'P1',
                apartment_kind: 'PARKING',
                can_submit_readings: true,
                meters: [],
              },
            ],
          }),
          { status: 200, headers: { 'content-type': 'application/json' } },
        )
      }

      if (urlStr.includes('/api/v1/meters/apartments/apt-14/readings')) {
        return new Response(
          JSON.stringify({
            apartment_id: 'apt-14',
            apartment_number: '14',
            apartment_kind: 'APARTMENT',
            periods: [
              { period_code: '2026-11', status: 'OPEN_FOR_RESIDENTS', due_date: '2026-12-04' },
              { period_code: '2026-10', status: 'LOCKED', due_date: '2026-11-04' },
            ],
            meters: [
              {
                meter_id: 'm-bath',
                resource_type: 'HOT_WATER',
                serial_number: 'HW-202',
                location_label: 'Bathroom',
                unit: 'm3',
                is_active: true,
                readings: [
                  {
                    period_code: '2026-10',
                    reading_id: 'r-bath-10',
                    value: '51.500',
                    consumption_delta: '1.500',
                    source: 'RESIDENT',
                    is_anomaly_confirmed: false,
                    previous_origin: 'SUBMITTED',
                  },
                ],
              },
            ],
          }),
          { status: 200, headers: { 'content-type': 'application/json' } },
        )
      }

      if (urlStr.includes('/api/v1/meters/apartments/apt-14/consumption')) {
        return new Response(
          JSON.stringify({
            apartment_id: 'apt-14',
            apartment_number: '14',
            apartment_kind: 'APARTMENT',
            periods: [
              { period_code: '2026-10', status: 'LOCKED', due_date: '2026-11-04' },
              { period_code: '2026-11', status: 'OPEN_FOR_RESIDENTS', due_date: '2026-12-04' },
            ],
            resources: [
              {
                resource_type: 'COLD_WATER',
                unit: 'm3',
                months: [
                  { period_code: '2026-10', consumption_delta: '2.000', source: 'RESIDENT' },
                  { period_code: '2026-11', consumption_delta: '2.100', source: 'RESIDENT' },
                ],
              },
            ],
          }),
          { status: 200, headers: { 'content-type': 'application/json' } },
        )
      }

      if (urlStr.endsWith('/api/v1/meters/readings') && method === 'POST') {
        const body = JSON.parse(String(init?.body || '{}'))
        postedBodies.push(body)
        if (body.confirmation_level === 0) {
          return new Response(
            JSON.stringify({
              error_code: 'ANOMALY_CONFIRMATION_STEP_1',
              consumption_delta: '35.000',
              average_delta: '1.600',
              max_reasonable_delta: '20.000',
            }),
            { status: 409, headers: { 'content-type': 'application/json' } },
          )
        }
        if (body.confirmation_level === 1) {
          return new Response(
            JSON.stringify({
              error_code: 'ANOMALY_CONFIRMATION_STEP_2',
              consumption_delta: '35.000',
            }),
            { status: 409, headers: { 'content-type': 'application/json' } },
          )
        }
        return new Response(
          JSON.stringify({
            reading_id: 'r-bath-11',
            meter_id: body.meter_id,
            period_code: body.period_code,
            value: body.value,
            previous_value: '51.500',
            consumption_delta: '35.000',
            source: 'RESIDENT',
            is_anomaly_confirmed: true,
            previous_origin: 'SUBMITTED',
          }),
          { status: 200, headers: { 'content-type': 'application/json' } },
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
        { path: '/readings', name: 'readings', component: ReadingsView },
        { path: '/accounting', name: 'accounting', component: Dummy },
      ],
    })
    await router.push('/readings')
    await router.isReady()

    const session = useSessionStore(pinia)
    session.selectedApartmentId = 'apt-14'

    const app = createApp(defineComponent({ render: () => h(ReadingsView) }))
    app.use(pinia)
    app.use(router)
    app.mount(bodyNode)
    await flushUpdates()
    await flushUpdates()

    // 1. Default Master-Detail Split shows switcher, queue rows, and inline inspector history
    assert.ok(findByTestId(bodyNode, 'readings-view-mode-switcher'))
    const queueRows = findAll(bodyNode, (n) => n.props['data-testid'] === 'split-meter-row')
    assert.equal(queueRows.length, 2)
    const inspector = findByTestId(bodyNode, 'meter-inline-inspector')
    assert.ok(inspector)
    assert.match(collectText(inspector), /51\.500/)

    // Enter unsaved draft on active Bathroom meter, switch to Kitchen meter, and switch back -> draft preserved
    const splitInput = findByTestId(bodyNode, 'meter-current-input')
    assert.ok(splitInput)
    await splitInput.props.onInput({ target: { value: '53.000' } })
    await flushUpdates()
    await queueRows[0].props.onClick()
    await flushUpdates()
    await queueRows[1].props.onClick()
    await flushUpdates()
    const restoredSplitInput = findByTestId(bodyNode, 'meter-current-input')
    assert.ok(restoredSplitInput)
    assert.equal(restoredSplitInput.value, '53.000')

    // 2. Switch to Compact Overview Table and complete a 2-step anomaly submission
    const tableModeBtn = findByTestId(bodyNode, 'readings-mode-table')
    assert.ok(tableModeBtn)
    await tableModeBtn.props.onClick()
    await flushUpdates()

    assert.ok(findByTestId(bodyNode, 'readings-compact-table'))
    const tableInputs = findAll(bodyNode, (n) => n.props['data-testid'] === 'table-meter-input')
    assert.equal(tableInputs.length, 2)

    // Enter anomalous value in Bathroom Hot (second row)
    await tableInputs[1].props.onInput({ target: { value: '86.500' } })
    await flushUpdates()

    const saveBtns = findAll(bodyNode, (n) => n.props['data-testid'] === 'table-save-btn')
    await saveBtns[1].props.onClick()
    await flushUpdates()

    // Step 1 anomaly modal visible -> confirm
    let modalConfirm = findAll(
      bodyNode,
      (n) =>
        n.tag === 'button' &&
        (collectText(n).includes('Step 1/2') || collectText(n).includes('Yes, I am sure')) &&
        bNotDisabled(n),
    ).pop()
    assert.ok(modalConfirm, 'Expected anomaly step 1 confirm button')
    await modalConfirm.props.onClick()
    await flushUpdates()

    // Step 2 anomaly modal visible -> confirm
    modalConfirm = findAll(
      bodyNode,
      (n) =>
        n.tag === 'button' &&
        (collectText(n).includes('2/2') || collectText(n).includes('Confirm for Billing')) &&
        bNotDisabled(n),
    ).pop()
    assert.ok(modalConfirm, 'Expected anomaly step 2 confirm button')
    await modalConfirm.props.onClick()
    await flushUpdates()
    await flushUpdates()

    assert.deepEqual(
      postedBodies.map((b) => b.confirmation_level),
      [0, 1, 2],
    )
    assert.equal(postedBodies[2].value, '86.500')

    // 3. Switch period selector to locked 2026-10 -> shows historical read-only banner
    const periodSelect = findAll(bodyNode, (n) => n.props.id === 'readings-period-select')[0]
    assert.ok(periodSelect)
    await periodSelect.props['onUpdate:modelValue']('2026-10')
    await flushUpdates()
    await flushUpdates()

    assert.ok(findByTestId(bodyNode, 'readings-historical-banner'))

    // 4. Switch to unmetered Parking P1 -> renders empty state
    const parkingBtn = findAll(
      bodyNode,
      (n) => n.tag === 'button' && collectText(n).includes('P1'),
    )[0]
    assert.ok(parkingBtn)
    await parkingBtn.props.onClick()
    await flushUpdates()

    assert.ok(findByTestId(bodyNode, 'readings-object-no-meters'))

    app.unmount()
  } finally {
    globalThis.fetch = originalFetch
    ;(globalThis as any).window = originalWindow
    ;(globalThis as any).Document = originalDocument
    ;(globalThis as any).ShadowRoot = originalShadowRoot
    await vite.close()
  }
})

function bNotDisabled(n: any): boolean {
  return !n?.props?.disabled && typeof n?.props?.onClick === 'function'
}
