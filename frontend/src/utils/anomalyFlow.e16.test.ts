import assert from 'node:assert/strict'
import test from 'node:test'
import { createAnomalyFlowState, transitionOnReadingError } from './anomalyFlow.js'
import { buildApartmentConsumptionResponse, computeConsumptionChartGeometry } from './consumption.js'

test('transitionOnReadingError handles ANOMALY_CONFIRMATION_STEP_1 with average_delta: null (#080)', () => {
  const initial = createAnomalyFlowState()
  const next = transitionOnReadingError(initial, {
    status: 409,
    errorCode: 'ANOMALY_CONFIRMATION_STEP_1',
    payload: {
      consumption_delta: '35.000',
      average_delta: null,
      max_reasonable_delta: '20.000',
    },
  })
  assert.ok(next.anomaly)
  assert.equal(next.anomaly.step, 1)
  assert.equal(next.anomaly.delta, '35.000')
  assert.equal(next.anomaly.average, null)
  assert.equal(next.anomaly.limit, '20.000')
})

test('short member consumption history does not pad empty months before the handover period (#080)', () => {
  const shortPeriods = [
    { period_code: '2026-12', status: 'OPEN', due_date: '2026-12-31' },
    { period_code: '2026-11', status: 'CLOSED', due_date: '2026-11-30' },
  ]
  const res = buildApartmentConsumptionResponse({
    apartmentId: 'apt-14',
    apartmentNumber: '14',
    apartmentKind: 'APARTMENT',
    periods: shortPeriods,
    meters: [
      {
        meter_id: 'm-cold',
        resource_type: 'COLD_WATER',
        unit: 'm3',
        readings: [
          { period_code: '2026-12', consumption_delta: '2.500', source: 'RESIDENT' },
          { period_code: '2026-11', consumption_delta: '0.000', source: 'RESIDENT' },
        ],
      },
    ],
    months: 12,
  })

  // Only the 2 visible periods are returned (chronological: 2026-11, 2026-12); never padded to 12
  assert.equal(res.periods.length, 2)
  assert.deepEqual(
    res.periods.map((p) => p.period_code),
    ['2026-11', '2026-12'],
  )
  const geom = computeConsumptionChartGeometry(res.resources[0].months, res.periods)
  assert.equal(geom.bars.length, 2)
})
