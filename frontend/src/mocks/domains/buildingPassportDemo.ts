/**
 * Demo Estonian `ee/1` building register fixtures for `src/server/apiMiddleware.ts` and tests.
 */

import type { EEBuildingFacts, RegistryCandidateView } from '../../api/schema.js'

/**
 * Build invented Estonian `ee/1` demo register facts for KÜ Sõpruse 12 (`building_code: '100000001'`).
 * Never uses real resident/apartment membership data.
 */
export function createDemoEeBuildingFacts(
  fetchedAt: string = '2026-11-15T09:00:00Z',
): EEBuildingFacts {
  return {
    country_code: 'EE',
    schema: 'ee/1',
    source: {
      register: 'EHR',
      building_code: '100000001',
      fetched_at: fetchedAt,
      attribution: 'Ehitisregister',
    },
    building: {
      first_use_year: 1978,
      purpose: { code: '11222', label_et: 'Muu kolme või enama korteriga elamu' },
      state: { code: 'K', label_et: 'Kasutusel' },
      ownership: { code: 'ERA', label_et: 'Eraomand' },
      construction_started_on: '1976-04-12',
      floors_max: 5,
      floors_min: -1,
      lifts: 0,
      rooms: 18,
      non_residential_units: 1,
      closed_net_area_m2: '642.5',
      heated_area_m2: '512.0',
      common_area_m2: '98.5',
      auxiliary_area_m2: '32.0',
      footprint_m2: '218.4',
      volume_m3: '1920.0',
      height_m: '16.5',
    },
    units: [
      {
        number: '1',
        kind: 'APARTMENT',
        area_m2: '48.5',
        heated_area_m2: '48.5',
        rooms: 2,
        toilets: 1,
        entrance_floor: 1,
      },
      {
        number: '2',
        kind: 'APARTMENT',
        area_m2: '54.3',
        heated_area_m2: '54.3',
        rooms: 2,
        toilets: 1,
        entrance_floor: 1,
      },
      {
        number: '5',
        kind: 'APARTMENT',
        area_m2: '62.1',
        heated_area_m2: '62.1',
        rooms: 3,
        toilets: 1,
        entrance_floor: 2,
      },
      {
        number: '9',
        kind: 'APARTMENT',
        area_m2: '52.0',
        heated_area_m2: '52.0',
        rooms: 2,
        toilets: 1,
        entrance_floor: 3,
      },
      {
        number: '14',
        kind: 'APARTMENT',
        area_m2: '54.3',
        heated_area_m2: '54.3',
        rooms: 2,
        toilets: 1,
        entrance_floor: 4,
      },
      {
        number: '15',
        kind: 'APARTMENT',
        area_m2: '58.0',
        heated_area_m2: '58.0',
        rooms: 3,
        toilets: 1,
        entrance_floor: 4,
      },
      {
        number: 'A1',
        kind: 'NON_RESIDENTIAL',
        area_m2: '32.0',
        heated_area_m2: '32.0',
        rooms: 1,
        toilets: 1,
        entrance_floor: 1,
      },
      {
        number: null,
        kind: 'COMMON',
        area_m2: '98.5',
        heated_area_m2: null,
        rooms: null,
        toilets: null,
        entrance_floor: null,
      },
    ],
    energy_certificates: [
      {
        energy_class: 'C',
        document_number: '2411552/001',
        document_kind: { code: 'KEK', label_et: 'Olemasoleva hoone energiamärgis' },
        state: { code: 'KEHTIV', label_et: 'Kehtiv' },
        issued_on: '2024-03-18',
        valid_until: '2034-03-18',
        value: 142,
        value_type: 'ETA',
      },
    ],
    technical: [
      {
        group: { code: 'VUNDAMENT', label_et: 'Vundamendi liik' },
        value: { code: 'VAIVUNDAMENT', label_et: 'Madalvundament (betoonplokk)' },
      },
      {
        group: { code: 'VALISSEIN', label_et: 'Välisseina materjal' },
        value: { code: 'RAUDBETOON_PANEEL', label_et: 'Monteeritav raudbetoonpaneel' },
      },
      {
        group: { code: 'KATUS', label_et: 'Katusekatte materjal' },
        value: { code: 'RULLMATERJAL', label_et: 'Bituumenrullmaterjal' },
      },
      {
        group: { code: 'KYTE', label_et: 'Soojusvarustuse liik' },
        value: { code: 'KAUGKYTE', label_et: 'Kaugküte' },
      },
    ],
    cadastral_units: [{ code: '78407:701:0421' }],
  }
}

/**
 * Build invented public register candidate search results for demo / tests.
 */
export function createDemoRegistryCandidates(): RegistryCandidateView[] {
  return [
    {
      code: '100000001',
      address: 'Harju maakond, Tallinn, Kristiine linnaosa, Sõpruse pst 12',
      kind_label: 'EHITISHOONE',
    },
    {
      code: '100000002',
      address: 'Harju maakond, Tallinn, Kristiine linnaosa, Sõpruse pst 12/2',
      kind_label: 'ABIHOONE',
    },
    {
      code: '100000003',
      address: 'Harju maakond, Tallinn, Kristiine linnaosa, Sõpruse pst 14',
      kind_label: 'EHITISHOONE',
    },
  ]
}

/**
 * Build invented Estonian `ee/1` facts for a known demo building code (`100000001`, `100000002`, `100000003`).
 * Returns `null` when the code does not exist in demo register data.
 */
export function createDemoEeBuildingFactsForCode(
  code: string | null | undefined,
  fetchedAt: string = '2026-11-15T10:00:00Z',
): EEBuildingFacts | null {
  const normalized = typeof code === 'string' ? code.trim() : ''
  if (normalized === '100000001') {
    return createDemoEeBuildingFacts(fetchedAt)
  }
  if (normalized === '100000002') {
    return {
      country_code: 'EE',
      schema: 'ee/1',
      source: {
        register: 'EHR',
        building_code: '100000002',
        fetched_at: fetchedAt,
        attribution: 'Ehitisregister',
      },
      building: {
        first_use_year: 1984,
        purpose: { code: '11221', label_et: 'Kahe korteriga elamu' },
        state: { code: 'K', label_et: 'Kasutusel' },
        ownership: { code: 'ERA', label_et: 'Eraomand' },
        construction_started_on: '1983-06-01',
        floors_max: 2,
        floors_min: 0,
        lifts: 0,
        rooms: 6,
        non_residential_units: 0,
        closed_net_area_m2: '148.20',
        heated_area_m2: '124.0',
        common_area_m2: '24.20',
        auxiliary_area_m2: '18.0',
        footprint_m2: '82.5',
        volume_m3: '410.0',
        height_m: '7.2',
      },
      units: [
        {
          number: '1',
          kind: 'APARTMENT',
          area_m2: '62.0',
          heated_area_m2: '62.0',
          rooms: 3,
          toilets: 1,
          entrance_floor: 1,
        },
        {
          number: '2',
          kind: 'APARTMENT',
          area_m2: '62.0',
          heated_area_m2: '62.0',
          rooms: 3,
          toilets: 1,
          entrance_floor: 2,
        },
      ],
      energy_certificates: [],
      technical: [
        {
          group: { code: 'VUNDAMENT', label_et: 'Vundamendi liik' },
          value: { code: 'MADALVUNDAMENT', label_et: 'Madalvundament' },
        },
      ],
      cadastral_units: [{ code: '78407:701:0422' }],
    }
  }
  if (normalized === '100000003') {
    const base = createDemoEeBuildingFacts(fetchedAt)
    base.source.building_code = '100000003'
    base.building.first_use_year = 1991
    base.building.floors_max = 6
    base.cadastral_units = [{ code: '78407:701:0423' }]
    return base
  }
  return null
}
