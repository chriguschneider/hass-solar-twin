// The tab Energy, in Node: what it works out from `bright_side/energy`, which
// boxes there are for which sensors, and when the tab is there at all.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { BrightSidePage, placeOf } from '../custom_components/bright_side/frontend/bright-side-page.js';
import { comparedNote } from '../custom_components/bright_side/frontend/page-advice.js';
import { EnergyTab } from '../custom_components/bright_side/frontend/page-energy.js';
import {
  againstUsual, dayHours, disagreed, disagrees, hasEnergy, hintOf, lasts, paidState, partsOf, shareOf, takesLong, wholeDay,
} from '../custom_components/bright_side/frontend/page-energy-model.js';
import { EnergyArea, energyRows, groupsOf } from '../custom_components/bright_side/frontend/page-energy-setup.js';
import { dayRange } from '../custom_components/bright_side/frontend/page-periods.js';
import { AREAS } from '../custom_components/bright_side/frontend/page-setup.js';
import { pageTextFor } from '../custom_components/bright_side/frontend/page-text.js';
import { fakeDom, FakeElement } from './fake_dom.js';

const HOUR = 3_600_000;
const DAY = 24 * HOUR;
const TODAY = '2026-06-13';
const START = Date.parse(`${TODAY}T00:00:00Z`);
const NOW = START + 14 * HOUR + 20 * 60_000;
const words = pageTextFor('en');

const NOTHING = {
  house: null, grid: false, battery: false, percent: false, capacity: false, reserve: false, buy: null, sell: null,
  plant_cost: false, plant_since: null,
};
const FULL = {
  house: 'sensor', grid: true, battery: true, percent: true, capacity: true, reserve: true, buy: 'number', sell: 'sensor',
  plant_cost: true, plant_since: '2025-04-01',
};
const SETS = {
  full: FULL,
  'without a battery': { ...NOTHING, house: 'sensor', grid: true, buy: 'number', sell: 'number' },
  'without money': { ...FULL, buy: null, sell: null, plant_cost: false, plant_since: null },
  'the grid alone': { ...NOTHING, house: 'calculated', grid: true },
  'the house alone': { ...NOTHING, house: 'sensor' },
  'the charge alone': { ...NOTHING, percent: true },
};

const FLOW = { sun: 1000, house: 800, imported: 100, exported: 200, charged: 150, discharged: 50, from_sun: 650, from_battery: 50, from_grid: 100 };
const MONEY = { cost: 0.03, earned: 0.02, saved: 0.2 };
const iso = (time) => new Date(time).toISOString();
const addDays = (date, n) => iso(Date.parse(date) + n * DAY).slice(0, 10);

const today = (count = 15) => ({
  hours: Array.from({ length: count }, (_, i) => ({ start: iso(START + i * HOUR), ...FLOW, percent: 40 + i, buy: 0.3, sell: 0.08 })),
  sums: { ...Object.fromEntries(Object.entries(FLOW).map(([k, v]) => [k, v * count])), cost: 0.45, earned: 0.3, saved: 3 },
});
const expected = (more) => ({
  hours: Array.from({ length: 48 }, (_, i) => ({
    start: iso(START + i * HOUR), sun: 500, house: 900, percent: i >= 14 ? 60 : null, imported: i >= 14 ? 300 : null, exported: i >= 14 ? 0 : null,
  })),
  usual: { today: { weekdays: 5, recent: 7 }, tomorrow: { weekdays: 5, recent: 7 } },
  full_at: iso(START + 16 * HOUR), empty_at: null, until: iso(START + 2 * DAY), left_over: { today: 1, tomorrow: 2 },
  ...more,
});
/** An answer of `bright_side/energy` for a period, with every day before today stored. */
function answer(set, { start = TODAY, end = TODAY } = {}, more = {}) {
  const days = [];
  for (let day = start; day <= end; day = addDays(day, 1)) {
    if (day < TODAY) days.push({ day, ...FLOW, ...MONEY });
  }
  if (start <= TODAY && TODAY <= end) days.push({ day: TODAY, ...FLOW, ...MONEY });
  return {
    set, missing: [], late: [], statistics: { available: true, missing: [] }, currency: 'CHF',
    now: { ...FLOW, percent: set.percent ? 64 : null, capacity: 10_000, reserve: 15, buy: 0.3, sell: 0.08 },
    today: today(), expected: set.house ? expected() : null, period: { first: '2025-01-01', days, sums: {} },
    paid_off: set.plant_cost ? { cost: 10_000, brought: 1000, days: 400, estimated: 0, share: 0.1, about: '2040-05-01' } : null,
    ...more,
  };
}

beforeEach(() => {
  fakeDom(vi);
  vi.useFakeTimers();
  vi.setSystemTime(NOW);
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

/** The tab with the sensors of `set`; `more` changes the answer, `with` the page. */
async function shown(set = FULL, { more = {}, fail = false, ...given } = {}) {
  const calls = [];
  const page = {
    words, admin: true, quips: false, round: 1, plantId: null, lost: null,
    number: (v, digits = 0) => (v === null || v === undefined ? '–' : v.toFixed(digits)),
    clock: (t) => iso(t).slice(11, 16),
    address: (tab, plantId, area) => ['/bright-side', tab, area].filter(Boolean).join('/'),
    go: (path, textContent) => Object.assign(new FakeElement('a'), { href: path, textContent }),
    insight: { cells: [] },
    hass: {
      config: { time_zone: 'UTC' }, locale: { language: 'en' }, callService: vi.fn(),
      callWS: vi.fn(async (message) => {
        calls.push(message);
        if (page.fail) throw new Error('broken');
        return answer(set, message, more);
      }),
    },
    fail, ...given,
  };
  page.askEnergy = (start, end) => page.hass.callWS({ type: 'bright_side/energy', start, end });
  const tab = new EnergyTab(page);
  const settle = () => vi.advanceTimersByTimeAsync(0);
  tab.update();
  await settle();
  const go = async (kind, offset) => {
    tab.go(kind, offset);
    await settle();
  };
  const there = () => (tab.boxes.hidden ? [] : Object.entries(tab.courses).filter(([, c]) => !c.root.hidden).map(([name]) => name));
  return { tab, page, calls, go, there, said: (name) => tab.courses[name].root.said };
}

describe('what the answer says', () => {
  it('has a tab with the first sensor for energy', () => {
    expect([hasEnergy(undefined), hasEnergy(NOTHING), hasEnergy({ ...NOTHING, buy: 'sensor', plant_cost: true })]).toEqual([false, false, false]);
    for (const set of Object.values(SETS)) expect(hasEnergy(set)).toBe(true);
  });

  it('names one thing to set up next, and no battery to a house without one', () => {
    expect(Object.values(SETS).map(hintOf)).toEqual([null, null, 'hintPrice', 'hintPrice', 'hintGrid', 'hintHouse']);
    expect(hintOf({ ...NOTHING, grid: true, percent: true })).toBe('hintBatteryPower');
    expect(hintOf({ ...FULL, percent: false })).toBe('hintPercent');
    expect(hintOf({ ...FULL, capacity: false })).toBe('hintCapacity');
  });

  it('never makes a share out of what is not known', () => {
    const parts = (set, flow) => shareOf(partsOf({ ...FLOW, ...flow }, set));
    expect(parts(FULL)).toBeCloseTo(0.875);
    expect(parts(FULL, { from_battery: null })).toBeNull();
    expect(parts(SETS['without a battery'], { from_battery: null })).toBeCloseTo(0.8125);
    expect(parts(FULL, { house: 0 })).toBeNull();
    expect(parts(FULL, { from_sun: null })).toBeNull();
    expect(shareOf(partsOf(null, FULL))).toBeNull();
    expect(parts(FULL, { from_sun: 900 })).toBe(1);
  });

  it('says when the sensors do not fit together', () => {
    expect(disagrees(FLOW, FULL)).toBe(false);
    expect(disagrees({ ...FLOW, house: 3000 }, FULL)).toBe(true);
    // Without a sensor for the grid the rest is from there, and no disagreement.
    expect(disagrees({ ...FLOW, house: 3000, from_grid: null }, { ...FULL, grid: false })).toBe(false);
    expect(disagrees({ ...FLOW, exported: 3000 }, FULL)).toBe(true);
    expect(disagrees(null, FULL)).toBe(false);
    // Before the sensor of the grid only the house was known.
    const days = new Map([['2026-01-01', { house: 9000 }], ['2026-01-02', FLOW]]);
    expect(disagreed([...days.keys()], days, FULL)).toBe(false);
    days.set('2026-01-03', { ...FLOW, house: 3000 });
    expect(disagreed([...days.keys()], days, FULL)).toBe(true);
    expect(disagreed(['2026-01-01'], days, FULL)).toBe(false);
  });

  it.each([
    ['2027-03-28', 23], ['2027-10-31', 25], ['2027-06-20', 24],
  ])('has every hour of %s', (date, count) => {
    const span = dayRange(date, 'Europe/London');
    const hours = dayHours({ ...span, today: null, expected: null, now: span.to }, FULL);
    expect(hours).toHaveLength(count);
    expect(hours.every((h) => !h.missing && h.house === null)).toBe(true);
  });

  it('keeps what was measured apart from what is expected, and gaps from 0', () => {
    const measured = today(15);
    measured.hours.splice(3, 1);
    const hours = dayHours({ from: START, to: START + DAY, today: measured, expected: expected(), now: NOW }, FULL);
    expect(hours[3]).toMatchObject({ house: null, missing: true });
    expect(hours[14]).toMatchObject({ ahead: false, house: 800, expected: null });
    expect(hours[15]).toMatchObject({ ahead: true, house: null, expected: 900, parts: { sun: 500, battery: 100, grid: 300 } });
    const day = wholeDay(measured.sums, hours, FULL);
    expect(day).toMatchObject({ expected: true, house: measured.sums.house + 9 * 900, sun: measured.sums.from_sun + 9 * 500 });
    expect(againstUsual(hours, NOW)).toEqual({ used: 13 * 800, usual: 13 * 900, until: START + 14 * HOUR });
  });

  it('puts all that is left on the grid without a battery', () => {
    const [hour] = dayHours({ from: START + 20 * HOUR, to: START + 21 * HOUR, today: null, expected: expected(), now: NOW }, SETS['without a battery']);
    expect(hour.parts).toEqual({ house: 900, sun: 500, battery: 0, grid: 400 });
  });

  it('tells how far the plant is, only as far as it is known', () => {
    const paid = { cost: 10_000, brought: 1000, days: 400, estimated: 0, share: 0.1, about: '2040-05-01' };
    expect(paidState(paid)).toMatchObject({ state: 'date', owes: 9000 });
    expect(paidState({ ...paid, share: 1.2 })).toMatchObject({ state: 'paid', owes: 0 });
    expect(paidState({ ...paid, about: null }).state).toBe('open');
    expect(paidState({ ...paid, share: null })).toMatchObject({ state: 'early', owes: null });
    expect([takesLong('2040-05-01', TODAY), takesLong('2030-05-01', TODAY), takesLong(null, TODAY)]).toEqual([true, false, false]);
    expect(lasts(expected(), { percent: 60, reserve: 15 })).toBe(true);
    expect(lasts(expected({ empty_at: iso(NOW) }), { percent: 60, reserve: 15 })).toBe(false);
    expect(lasts(expected(), { percent: 15, reserve: 15 })).toBe(false);
  });
});

describe('the boxes of today', () => {
  it.each([
    ['full', ['share', 'consumption', 'battery', 'prices', 'money']],
    ['without a battery', ['share', 'consumption', 'prices', 'money']],
    ['without money', ['share', 'consumption', 'battery']],
    ['the grid alone', ['share', 'consumption']],
    ['the house alone', ['share', 'consumption']],
    ['the charge alone', ['battery']],
  ])('are those with sensors: %s', async (name, boxes) => {
    const { there, tab } = await shown(SETS[name]);
    expect(there()).toEqual(boxes);
    // Never more than one line about what is missing.
    expect(tab.hint.children.length).toBeLessThanOrEqual(1);
  });

  it('say the hint to administrators only', async () => {
    expect((await shown(SETS['the grid alone'])).tab.hint.said).toContain(words('hintPrice'));
    expect((await shown(SETS['the grid alone'], { admin: false })).tab.hint.hidden).toBe(true);
  });

  it('say what the house, the battery and the money are', async () => {
    const { said } = await shown();
    expect(said('share')).toContain(words('homeMadeExpected'));
    expect(said('share')).toContain(words('paleExpected'));
    expect(said('consumption')).toContain('less than on a usual Saturday until 14:00');
    expect(said('consumption')).toContain('Usual Saturday');
    expect(said('battery')).toContain('64\u00a0%');
    expect(said('battery')).toContain('Full at 16:00. Lasts at least until the end of tomorrow.');
    expect(said('battery')).toContain('Reserve 15\u00a0%');
    expect(said('prices')).toContain('Buying a kWh costs CHF\u00a00.30');
    expect(said('money')).toContain('CHF\u00a09,000.00');
    expect(said('money')).toContain('about May 2040');
  });

  it('write prices that are fixed numbers as a sentence', async () => {
    const { said, tab } = await shown(SETS['without a battery']);
    expect(said('prices')).toContain('Feeding in a kWh brings CHF\u00a00.08.');
    expect(tab.courses.prices.chart.children).toHaveLength(0);
  });

  it('put the references beside a statement, and leave them out without humour', async () => {
    const plain = await shown();
    expect(plain.said('battery')).not.toContain(words('quipAlive'));
    expect(plain.said('money')).not.toContain(words('quipLongRun'));
    const funny = await shown(FULL, { quips: true });
    expect(funny.said('battery')).toContain(words('quipAlive'));
    expect(funny.said('battery')).toContain('Full at');
    expect(funny.said('money')).toContain(words('quipLongRun'));
  });

  it('say once what does not fit, is silent or has no past', async () => {
    const wrong = today();
    wrong.sums.house *= 3;
    const { tab, said } = await shown(FULL, { more: { today: wrong, missing: ['grid'], late: ['battery'], statistics: { available: true, missing: ['house'] } } });
    expect(said('share')).toContain(words('disagree'));
    expect(said('consumption')).not.toContain(words('disagree'));
    expect(tab.now.said).toContain('No value right now: grid.');
    expect(tab.now.said).toContain('15 minutes: battery.');
    expect(tab.note.said).toContain('so no past: house.');
  });

  it('show nothing as 0 while the recorder is not there', async () => {
    const { tab, said } = await shown(FULL, { more: { today: null, expected: null, statistics: { available: false, missing: [] } } });
    expect(tab.note.said).toContain(words('noStatistics'));
    expect(said('share')).toContain(words('shareUnknown'));
    expect(tab.courses.share.value.textContent).toBe('–');
    expect(tab.courses.consumption.value.textContent).toBe('–');
    expect(tab.courses.money.value.textContent).toBe('–');
  });

  it('say that the connection is lost', async () => {
    const { tab } = await shown(FULL, { lost: NOW - HOUR });
    expect(tab.offline.said).toContain(words('offlineText'));
  });

  it('say why a period could not be read, and try again', async () => {
    vi.spyOn(console, 'warn').mockImplementation(() => {});
    const { tab, page } = await shown(FULL, { fail: true });
    expect(tab.instead.said).toContain(words('noDayWhy'));
    expect(tab.boxes.hidden).toBe(true);
    page.fail = false;
    page.round++;
    tab.update();
    await vi.advanceTimersByTimeAsync(0);
    expect(tab.boxes.hidden).toBe(false);
    vi.restoreAllMocks();
  });

  it('only read: no action is called and nothing is logged', async () => {
    const log = ['log', 'info', 'warn', 'error', 'debug'].map((name) => vi.spyOn(console, name));
    const { page, calls, go } = await shown();
    for (const kind of ['week', 'month', 'year']) await go(kind, 0);
    await go('day', -2);
    expect([...new Set(calls.map((c) => c.type))]).toEqual(['bright_side/energy']);
    expect(page.hass.callService).not.toHaveBeenCalled();
    for (const spy of log) expect(spy).not.toHaveBeenCalled();
    vi.restoreAllMocks();
  });
});

describe('the other periods', () => {
  it('show a past day as sums, without hours and without prices', async () => {
    const { go, there, said, tab } = await shown();
    await go('day', -1);
    expect(there()).toEqual(['share', 'consumption', 'battery', 'money']);
    expect(said('share')).toContain(words('pastDay'));
    expect(said('share')).toContain('Grid 100\u00a0Wh');
    expect(tab.courses.share.chart.children).toHaveLength(0);
  });

  it('say of a day without anything that nothing is stored', async () => {
    const { go, tab } = await shown(FULL, { more: { period: { first: '2025-01-01', days: [], sums: {} } } });
    await go('day', -1);
    expect(tab.courses.share.value.textContent).toBe('–');
    expect(tab.courses.share.text.textContent).toBe(words('nothingOfDay'));
    expect(tab.courses.consumption.value.textContent).toBe('–');
  });

  it('go no further than today', async () => {
    const { go, tab } = await shown();
    await go('day', 1);
    expect(tab.offset).toBe(0);
  });

  it('say of how many days the money is known, when it is not all', async () => {
    const old = { day: '2026-06-08', ...FLOW, cost: null, earned: null, saved: null };
    const days = [old, { day: '2026-06-12', ...FLOW, ...MONEY }, { day: '2026-06-13', ...FLOW, ...MONEY }];
    const note = words('moneyOfDays', { count: '2' });
    const some = await shown(FULL, { more: { period: { first: '2025-01-01', days, sums: {} } } });
    await some.go('month', 0);
    expect(some.said('money')).toContain(note);
    const all = await shown(FULL, { more: { period: { first: '2025-01-01', days: days.slice(1), sums: {} } } });
    await all.go('month', 0);
    expect(all.said('money')).not.toContain(note);
  });

  it('say once that days from hourly means are too small', async () => {
    const days = [{ day: '2026-06-08', ...FLOW, ...MONEY, rough: true }, { day: '2026-06-12', ...FLOW, ...MONEY }];
    const { go, said } = await shown(FULL, { more: { period: { first: '2025-01-01', days, sums: {} } } });
    for (const [kind, offset] of [['week', 0], ['month', 0], ['year', 0], ['day', -5]]) {
      await go(kind, offset);
      expect(said('share').split(words('roughDays'))).toHaveLength(2);
    }
    // Neither a day without such a value, nor the days a period is compared with.
    await go('day', -1);
    expect(said('share')).not.toContain(words('roughDays'));
    await go('week', -1);
    expect(said('share')).not.toContain(words('roughDays'));
  });

  it('ask once for a period and the time before it', async () => {
    const { go, calls, said, there } = await shown();
    await go('week', -1);
    expect(calls.at(-1)).toMatchObject({ start: '2026-06-01', end: '2026-06-07' });
    await go('month', 0);
    expect(calls.at(-1)).toMatchObject({ start: '2026-04-15', end: TODAY });
    expect(there()).toEqual(['share', 'consumption', 'battery', 'money']);
    expect(said('consumption')).toContain('800\u00a0Wh per day. 800\u00a0Wh per day in the 30 days before');
    await go('year', 0);
    expect(calls.at(-1)).toMatchObject({ start: '2024-07-01', end: TODAY });
    expect(said('share')).toContain('per day, by month');
    expect(said('money')).toContain(words('yearBeforeKey'));
  });

  it('count a day without values as nothing, not as 0', async () => {
    const days = [{ day: '2026-06-08', ...Object.fromEntries(Object.keys({ ...FLOW, ...MONEY }).map((k) => [k, null])) }];
    const { go, tab } = await shown(FULL, { more: { period: { first: '2025-01-01', days, sums: {} } } });
    await go('week', 0);
    expect(tab.courses.consumption.value.textContent).toBe('–');
    expect(tab.courses.money.value.textContent).toBe('–');
    expect(tab.courses.share.value.textContent).toBe('–');
  });

  it('go on without a history, and say so', async () => {
    const { go, tab } = await shown(FULL, { more: { period: { first: null, days: [], sums: {} } } });
    await go('week', 0);
    expect(tab.note.said).toContain(words('nothingYet'));
  });
});

describe('the tab', () => {
  const pageWith = (energy, tab = 'today') => Object.assign(new BrightSidePage(), {
    _hass: { user: { is_admin: true } }, nav: new FakeElement('div'), main: new FakeElement('main'), words, tab, energy, facades: true,
  });
  const tabs = (energy, tab) => {
    const page = pageWith(energy, tab);
    page.showTabs();
    return page.nav.children.map((link) => link.children.at(-1).textContent);
  };

  it('comes between Solar and Weather, with the first sensor for energy', () => {
    expect(tabs({ set: FULL })).toEqual(['Today', 'Solar', 'Energy', 'Weather', 'Setup']);
    for (const energy of [undefined, null, { set: NOTHING }]) expect(tabs(energy)).toEqual(['Today', 'Solar', 'Weather', 'Setup']);
  });

  it('has an address', () => {
    expect(placeOf('/energy', false)).toEqual({ tab: 'energy', area: null, plantId: null });
    expect(placeOf('/energy/abc', false)).toEqual({ tab: 'energy', area: null, plantId: 'abc' });
    expect(placeOf('/setup/energy', true)).toEqual({ tab: 'setup', area: 'energy', plantId: null });
  });

  it('is no failure of the page with an integration without the command', async () => {
    vi.spyOn(console, 'warn').mockImplementation(() => {});
    const page = Object.assign(new BrightSidePage(), {
      words, showPlants: () => {}, update: () => {},
      _hass: {
        config: { time_zone: 'UTC' },
        callWS: async ({ type }) => {
          if (type === 'bright_side/energy') throw Object.assign(new Error('Unknown command.'), { code: 'unknown_command' });
          return type === 'bright_side/page' ? { plants: [] } : {};
        },
      },
    });
    await page.refresh();
    expect([page.energy, page.failed]).toEqual([null, null]);
    expect(console.warn).not.toHaveBeenCalled();
    vi.restoreAllMocks();
  });
});

describe('the area Energy of the setup', () => {
  const page = (energy) => ({
    words, number: (v) => String(v), hass: { locale: { language: 'en' } }, energy, failed: null, admin: false,
    go: (path, textContent) => Object.assign(new FakeElement('a'), { href: path, textContent }),
  });
  const filled = (energy) => {
    const area = new EnergyArea(page(energy));
    area.update();
    return area.root.said;
  };

  it('stands before History', () => {
    expect(Object.keys(AREAS).slice(-2)).toEqual(['energy', 'history']);
    expect(groupsOf(FULL)).toEqual(['house', 'grid', 'battery', 'prices']);
    expect(groupsOf(NOTHING)).toEqual([]);
  });

  it('says what is set, what is silent and what keeps no statistics', () => {
    const energy = { ...answer(FULL), missing: ['grid'], late: ['percent'], statistics: { available: true, missing: ['house'] } };
    expect(Object.fromEntries(energyRows(page(energy), energy))).toMatchObject({
      House: 'sensor, no statistics', Grid: 'set, no value right now', 'Battery charge': 'set, not reported for 15\u00a0min',
      Reserve: '15\u00a0%', 'Buying price': 'fixed number', 'Feed-in price': 'sensor', 'Running since': 'April 1, 2025',
    });
    expect(filled(energy)).toContain(words('openSettings'));
    const none = answer(NOTHING, {}, { now: { reserve: null } });
    expect(energyRows(page(none), none).every(([, value]) => value === 'not set')).toBe(true);
  });

  it('says that an integration without the command needs a restart', () => {
    expect(filled(null)).toContain(words('needsRestart'));
  });
});

describe('the suggestion on the tab Energy', () => {
  const advice = { state: 'suggest', missing: null, gain: 1.2, stretches: [
    { action: 'sell', start: iso(START + 18 * HOUR), end: iso(START + 20 * HOUR), energy: 3000 }] };

  it('stands in the box of the battery, without a quip', async () => {
    const { tab } = await shown(FULL, { quips: true, more: { suggestion: advice } });
    const text = (e) => [e.textContent ?? '', ...(e.children ?? []).map((c) => (typeof c === 'string' ? c : text(c)))].join(' ');
    const said = text(tab.courses.battery.root);
    expect(said).toContain('Sell about 3');
    expect(said).toContain('switches nothing');
    expect(said).not.toContain(words('quipAlive'));
  });
});

describe('how the suggestion did', () => {
  const SUGGESTING = { ...FULL, battery_mode: 'suggest' };
  const dates = ['2026-06-08', '2026-06-09', '2026-06-10', '2026-06-11', '2026-06-12'];
  const of = (...gains) => gains.map((gain, i) => ({ day: dates[i], gain }));
  const page = { words, number: (v) => String(v), hass: { locale: { language: 'en' } } };
  const said = (compared, language = 'en') => comparedNote(
    { ...page, words: pageTextFor(language), hass: { locale: { language } } }, { compared, currency: 'CHF' }, dates);

  it('counts the days from the fifth one on, and before that how many there are', () => {
    expect(said(of())).toBe('Compared days so far: 0 of 5.');
    expect(said(of(1, -1, 0, 2))).toBe('Compared days so far: 4 of 5.');
    expect(said(of(null, 1))).toBe('Compared days so far: 1 of 5. Days that could not be compared: 1.');
  });

  it('says it when the suggestion wins, loses and does not matter', () => {
    const start = 'Following the suggestion would have brought more on';
    expect(said(of(0.8, 0.5, -0.1, 0, 0))).toBe(`${start} 2 and less on 1 of 5 compared days. In all about CHF\u00a01.20 more.`);
    expect(said(of(-0.59, -0.5, 0.09, 0, 0))).toBe(`${start} 1 and less on 2 of 5 compared days. In all about CHF\u00a01.00 less.`);
    expect(said(of(0, 0, 0, 0, 0))).toBe(`${start} 0 and less on 0 of 5 compared days. In all about the same.`);
    expect(said(of(0.5, -0.5, 0, 0, 0))).toContain('about the same');
  });

  it('says it in German', () => {
    expect(said(of(1, -2, 0, 0, 0), 'de'))
      .toMatch(/^Mit dem Vorschlag wäre an 1 von 5 verglichenen Tagen mehr herausgekommen, an 1 weniger\. Insgesamt etwa 1[.,]00.*weniger\.$/);
  });

  it('counts the days of the period only, and nothing in the mode "show"', () => {
    expect(comparedNote(page, { compared: [{ day: '2026-05-01', gain: 1 }], currency: 'CHF' }, dates)).toBe('Compared days so far: 0 of 5.');
    expect(comparedNote(page, { currency: 'CHF' }, dates)).toBeNull();
  });

  it('stands in the box of the battery by week, month and year, not by day', async () => {
    const note = 'Compared days so far: 1 of 5.';
    const { go, said: at } = await shown(SUGGESTING, { more: { compared: [{ day: '2026-06-12', gain: 1 }] } });
    expect(at('battery')).not.toContain(note);
    for (const [kind, offset] of [['week', 0], ['month', 0], ['year', 0]]) {
      await go(kind, offset);
      expect(at('battery')).toContain(note);
    }
    await go('day', -1);
    expect(at('battery')).not.toContain(note);
  });
});

describe('prices that are known ahead', () => {
  const SPOT = { ...FULL, buy: 'sensor', sell: 'number' };
  /** Hours from 15:00 today; the price of tomorrow is lowest at 03:00, highest at 18:00. */
  const known = (hours) => Array.from({ length: hours }, (_, i) => {
    const clock = (15 + i) % 24;
    return { start: iso(START + (15 + i) * HOUR), buy: clock === 3 ? 0.1 : clock === 18 ? 0.5 : 0.3, sell: 0.08 };
  });
  const foot = (tab) => tab.foots.prices.said;

  it('stand in the hours to come, not in those that are over', () => {
    const hours = dayHours({ from: START, to: START + DAY, today: today(), expected: null, known: known(9), now: NOW }, SPOT);
    expect(hours[14].buy).toBe(0.3);
    expect(hours[15]).toMatchObject({ ahead: true, buy: 0.3, sell: 0.08 });
    expect(dayHours({ from: START, to: START + DAY, today: today(), now: NOW }, SPOT)[15].buy).toBeNull();
  });

  it('are drawn pale and named', async () => {
    const { said } = await shown(SPOT, { more: { known: known(9) } });
    expect(said('prices')).toContain('Pale: known');
    expect(said('prices')).toContain('15:00, known');
    expect((await shown(SPOT, { more: { known: [] } })).said('prices')).not.toContain('Pale: known');
  });

  it('say of tomorrow what is known', async () => {
    const sentence = async (given) => foot((await shown(SPOT, { more: { known: given } })).tab);
    expect(await sentence(known(9 + 24))).toContain('Tomorrow: cheapest to buy at 03:00, dearest at 18:00.');
    expect(await sentence(known(9 + 20))).toContain('Tomorrow, as far as known: cheapest to buy at 03:00, dearest at 18:00.');
    expect(await sentence(known(33).map((h) => ({ ...h, buy: 0.3 })))).toContain('Tomorrow buying a kWh costs CHF\u00a00.30 all day.');
    expect(await sentence(known(9))).toContain('The prices of tomorrow are not known yet.');
    expect(await sentence([])).toContain('No prices to come are known.');
  });

  it('speak of feeding in when only that comes from a sensor, and of both when they differ', async () => {
    const values = known(33).map((h) => ({ ...h, sell: h.buy }));
    const only = await shown({ ...FULL, buy: 'number', sell: 'sensor' }, { more: { known: values } });
    expect(foot(only.tab)).toContain('Tomorrow: feeding in brings most at 18:00, least at 03:00.');
    const both = await shown({ ...FULL, buy: 'sensor', sell: 'sensor' }, { more: { known: values } });
    expect(foot(both.tab)).not.toContain('feeding in');
  });
});
