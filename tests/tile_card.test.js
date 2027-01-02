// The boxes of Today as cards for a dashboard: what they refuse, how they share
// their questions, what they draw, and their editor, in Node.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { BrightSideTileCardEditor } from '../custom_components/bright_side/frontend/bright-side-tile-card-editor.js';
import { BrightSideTileCard, loadView, registerTileCard } from '../custom_components/bright_side/frontend/bright-side-tile-card.js';
import { PLANT_CHANGED } from '../custom_components/bright_side/frontend/changes.js';
import { KINDS, validateTileConfig } from '../custom_components/bright_side/frontend/tile-config.js';
import { letWrap } from '../custom_components/bright_side/frontend/tile-view.js';
import { fakeDom, FakeElement } from './fake_dom.js';

const MINUTE = 60_000;
const NOW = Date.parse('2026-06-13T14:20:00Z');
const SET = {
  house: 'sensor', grid: true, battery: true, percent: true, capacity: true, reserve: true, buy: 'number', sell: 'number',
  plant_cost: false, plant_since: null,
};
const NOTHING = { ...SET, house: null, grid: false, battery: false, percent: false, capacity: false, reserve: false, buy: null, sell: null };
const FLOW = { sun: 1000, house: 800, imported: 100, exported: 200, charged: 150, discharged: 50, from_sun: 650, from_battery: 50, from_grid: 100 };

const energy = (set = SET) => ({
  set, missing: [], late: [], statistics: { available: true, missing: [] }, currency: 'CHF',
  now: { ...FLOW, percent: 64, capacity: 10_000, reserve: 15, buy: 0.3, sell: 0.08 },
  today: {
    hours: [{ start: '2026-06-13T00:00:00.000Z', ...FLOW, percent: 40, buy: 0.3, sell: 0.08 }],
    sums: { ...FLOW, cost: 0.4, earned: 0.3, saved: 3 },
  },
  expected: null, period: { first: null, days: [], sums: {} }, paid_off: null,
});

const PLANT = {
  entry_id: 'demo', frontend: 'abc', arrangement: {},
  surfaces: [{ id: 'roof', name: 'Roof', azimuth: 180, tilt: 30, peak_power: 800, power: 'sensor.roof', panels: [] }],
  facades: [{ id: 'south', name: 'South wall', azimuth: 180, tilt: 90, irradiance: 'sensor.south', shade: 'binary_sensor.south' }],
  forecast: {},
};

/** A Home Assistant that counts what it is asked. */
function house({ set = SET, plant = PLANT, admin = true, page = true, plants = [{ entry_id: 'demo', title: 'Home' }] } = {}) {
  const ready = [];
  const asked = [];
  const answers = {
    'bright_side/layout': () => plant,
    'bright_side/energy': () => energy(set),
    'bright_side/page': () => ({ forecast: null, entities: {}, season: { now: 'summer', by: 'calendar' } }),
    'bright_side/history': () => ({ hours: { forecast: null } }),
    'recorder/statistics_during_period': () => ({}),
    'history/history_during_period': () => ({}),
    'config_entries/get': () => plants,
  };
  const hass = {
    states: { 'binary_sensor.south': { state: 'off', attributes: {} }, 'sensor.south': { state: '100', attributes: {} } },
    language: 'en', locale: { language: 'en' }, themes: {}, connected: true, user: { is_admin: admin },
    config: { latitude: 51.5, longitude: 0, time_zone: 'UTC' },
    panels: page ? { 'bright-side': {} } : {},
    connection: {
      addEventListener: (_, run) => ready.push(run),
      subscribeMessage: async () => () => {},
    },
    callWS: async ({ type }) => {
      asked.push(type);
      return structuredClone(answers[type]());
    },
  };
  return { hass, asked, count: (type) => asked.filter((t) => t === type).length, reconnect: () => ready.forEach((run) => run()) };
}

const cards = [];
function cardFor(hass, config) {
  const card = new BrightSideTileCard();
  card.isConnected = true;
  card.attachShadow = () => (card.shadowRoot = new FakeElement('root'));
  card.setConfig({ type: 'custom:bright-side-tile-card', show: 'now', ...config });
  card.hass = hass;
  cards.push(card);
  return card;
}

const all = (element) => [element, ...element.children.flatMap((c) => (c instanceof FakeElement ? all(c) : []))];
const links = (card) => all(card.shadowRoot).filter((e) => e.localName === 'a');
const said = (card) => all(card.shadowRoot).filter((e) => e.localName !== 'style').map((e) => e.textContent).filter(Boolean).join(' ');
const settle = () => vi.advanceTimersByTimeAsync(10);

let window;
const documented = new EventTarget();
beforeEach(async () => {
  window = fakeDom(vi);
  documented.hidden = false;
  Object.assign(documented, {
    createElement: (name) => new FakeElement(name),
    createElementNS: (_, name) => new FakeElement(name),
  });
  vi.stubGlobal('document', documented);
  vi.useFakeTimers();
  vi.setSystemTime(NOW);
  await loadView();
});
afterEach(() => {
  cards.splice(0).forEach((card) => card.disconnectedCallback());
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe('the configuration', () => {
  it('says what is wrong, and what is allowed', () => {
    const kinds = 'now, consumption, sources, battery, facades, money, day';
    expect(() => validateTileConfig(null)).toThrow('no configuration');
    expect(() => validateTileConfig({})).toThrow(`"show" is missing, set it to one of: ${kinds}`);
    expect(() => validateTileConfig({ show: 'roof' })).toThrow(`"show" must be one of: ${kinds}`);
    expect(() => validateTileConfig({ show: 'now', look: 'round' })).toThrow('"look" must be one of: home-assistant, bubble');
    expect(() => validateTileConfig({ show: 'now', name: 3 })).toThrow('"name" must be a text');
    expect(validateTileConfig({ show: 'day', name: null, entry_id: '' })).toEqual({ show: 'day' });
  });

  it('lets a number and its unit stand one below the other where there is no room', () => {
    const text = (nodeValue) => ({ nodeType: 3, nodeValue });
    const number = { nodeType: 1, childNodes: [{ nodeType: 1, childNodes: [text('28.0\u00a0kWh')] }, text('CHF\u00a00.03')] };
    letWrap(number);
    expect(number.childNodes[0].childNodes[0].nodeValue).toBe('28.0 kWh');
    expect(number.childNodes[1].nodeValue).toBe('CHF 0.03');
  });

  it('is offered in the picker with a preview, and fits into sections', () => {
    const defined = new Map();
    vi.stubGlobal('customElements', { get: (tag) => defined.get(tag), define: (tag, element) => defined.set(tag, element) });
    vi.stubGlobal('customCards', []);
    registerTileCard();
    registerTileCard();
    expect([...defined.keys()]).toEqual(['bright-side-tile-card']);
    expect(globalThis.customCards).toMatchObject([{ type: 'bright-side-tile-card', preview: true }]);
    expect(BrightSideTileCard.getStubConfig()).toEqual({ show: 'now' });
    for (const show of Object.keys(KINDS)) {
      const card = new BrightSideTileCard();
      card.setConfig({ show });
      expect(card.getCardSize()).toBeGreaterThan(0);
      expect(card.getGridOptions()).toEqual({ columns: show === 'day' ? 12 : 6, min_columns: 3, min_rows: KINDS[show].minRows });
      expect(KINDS[show].minRows).toBeGreaterThanOrEqual(2);
    }
  });
});

describe('the questions', () => {
  it('are asked once for all cards, once a minute, and not while nobody looks', async () => {
    const { hass, count, reconnect } = house();
    const five = ['now', 'consumption', 'sources', 'battery', 'money'].map((show) => cardFor(hass, { show }));
    await settle();
    expect([count('bright_side/layout'), count('bright_side/energy')]).toEqual([1, 1]);
    await vi.advanceTimersByTimeAsync(3 * MINUTE);
    expect(count('bright_side/energy')).toBe(4);

    documented.hidden = true;
    documented.dispatchEvent(new Event('visibilitychange'));
    await vi.advanceTimersByTimeAsync(10 * MINUTE);
    expect(count('bright_side/energy')).toBe(4);
    documented.hidden = false;
    documented.dispatchEvent(new Event('visibilitychange'));
    await settle();
    expect(count('bright_side/energy')).toBe(5);

    // The connection was gone: everything is asked again, once.
    reconnect();
    window.dispatchEvent(new Event(PLANT_CHANGED));
    await settle();
    expect(count('bright_side/energy')).toBeGreaterThan(5);

    five.forEach((card) => card.disconnectedCallback());
    const before = count('bright_side/energy');
    await vi.advanceTimersByTimeAsync(10 * MINUTE);
    window.dispatchEvent(new Event(PLANT_CHANGED));
    await settle();
    expect(count('bright_side/energy')).toBe(before);
  });

  it('are only those of the cards that are there', async () => {
    const { hass, asked } = house();
    cardFor(hass, { show: 'money' });
    await settle();
    expect(asked.sort()).toEqual(['bright_side/energy', 'bright_side/layout']);
  });
});

describe('what stands on a card', () => {
  it.each([
    ['now', 'Now', '/bright-side/energy'],
    ['consumption', 'Consumption', '/bright-side/energy'],
    ['sources', 'Where the power comes from', '/bright-side/energy'],
    ['battery', 'Battery', '/bright-side/energy'],
    ['money', 'Money', '/bright-side/energy'],
    ['facades', 'Facades', '/bright-side/weather'],
    ['day', 'The day', '/bright-side/solar'],
  ])('%s: the box of the page, which leads to its tab', async (show, title, href) => {
    const card = cardFor(house().hass, { show });
    await settle();
    expect(said(card)).toContain(title);
    expect(links(card).map((a) => a.href)).toEqual([href]);
  });

  it.each(Object.keys(KINDS))('%s leads nowhere without the page in the sidebar', async (show) => {
    const card = cardFor(house({ page: false }).hass, { show, name: 'Mine' });
    await settle();
    expect(said(card)).toContain('Mine');
    expect(links(card)).toEqual([]);
  });

  it('names the plant in the address when one is chosen', async () => {
    const card = cardFor(house().hass, { show: 'money', entry_id: 'demo' });
    await settle();
    expect(links(card)[0].href).toBe('/bright-side/energy/demo');
  });

  it.each([
    ['now', 'Set the power of the house, the grid or the battery', 'There is no sensor for house, grid or battery yet.'],
    ['consumption', 'Set the power of the house or of the grid', 'There is no sensor for what the house uses yet.'],
    ['sources', 'Set the power of the house or of the grid', 'There is no sensor for what the house uses yet.'],
    ['battery', 'Set the charge or the power of the battery', 'There is no sensor for a battery yet.'],
    ['money', 'Set a price per kWh', 'No price is set yet.'],
    ['facades', 'Add a facade', 'No facade is set up yet.'],
  ])('%s says what to set, and to others only what is not there', async (show, admin, other) => {
    const bare = { set: NOTHING, plant: { ...PLANT, facades: [] } };
    const mine = cardFor(house(bare).hass, { show });
    await settle();
    expect(said(mine)).toContain(admin);
    expect(links(mine).map((a) => a.href)).toEqual(['/config/integrations/integration/bright_side']);

    const theirs = cardFor(house({ ...bare, admin: false }).hass, { show });
    await settle();
    expect(said(theirs)).toContain(other);
    expect(links(theirs)).toEqual([]);
  });
});

describe('the editor', () => {
  async function editorFor(config, plants) {
    const editor = new BrightSideTileCardEditor();
    editor.attachShadow = () => (editor.shadowRoot = new FakeElement('root'));
    editor.createForm = () => new FakeElement('ha-form');
    const sent = [];
    editor.dispatchEvent = (event) => sent.push(event.detail.config);
    editor.setConfig(config);
    editor.hass = house({ plants }).hass;
    await settle();
    return { editor, sent, form: (area) => editor._parts[area].form };
  }

  it('offers the plant only where there is more than one', async () => {
    const one = await editorFor({ show: 'now' }, [{ entry_id: 'a', title: 'Home' }]);
    expect(one.form('What').schema.map((f) => f.name)).toEqual(['show']);
    // Nothing to clear: one of them is always in force.
    expect([...one.form('What').schema, ...one.form('Look').schema].filter((f) => f.required).map((f) => f.name)).toEqual(['show', 'look']);
    const two = await editorFor({ show: 'now' }, [{ entry_id: 'a', title: 'Home' }, { entry_id: 'b', title: 'Barn' }]);
    expect(two.form('What').schema.map((f) => f.name)).toEqual(['show', 'entry_id']);
    expect(two.editor._parts.What.said.textContent).toBe('Now, first plant');
  });

  it('writes only what differs from a new card, and asks before it sets back', async () => {
    const { editor, sent, form } = await editorFor({ type: 'x', show: 'now', grid_options: { columns: 3 } }, []);
    form('Look').dispatchEvent(new CustomEvent('value-changed', { detail: { value: { name: 'Roof', look: 'bubble' } } }));
    expect(sent.at(-1)).toEqual({ type: 'x', show: 'now', grid_options: { columns: 3 }, name: 'Roof', look: 'bubble' });
    expect(editor._parts.Look.said.textContent).toBe('Bubble (round and filled), title “Roof”');
    form('Look').dispatchEvent(new CustomEvent('value-changed', { detail: { value: { name: '', look: 'home-assistant' } } }));
    expect(sent.at(-1)).toEqual({ type: 'x', show: 'now', grid_options: { columns: 3 } });
    form('What').dispatchEvent(new CustomEvent('value-changed', { detail: { value: { show: 'day' } } }));
    expect(sent.at(-1).show).toBe('day');
  });
});
