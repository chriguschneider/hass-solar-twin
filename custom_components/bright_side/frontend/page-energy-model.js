// What the tab Energy shows, worked out from the answer of `bright_side/energy`
// (ADR-0015). Pure. Energies are in Wh as they come; a value that is not known
// is null, and never 0.

const HOUR = 3_600_000;
// Statistics are written a little late: only after this is an hour missing.
const LATE = 600_000;
// Sensors that differ by more than this share, and by more than this energy, do
// not fit together. A choice, not measured: a battery loses some on the way.
const UNEXPLAINED = 0.1;
const LEAST = 300;
// A day this close to the usual one is about like it.
const ABOUT_SHARE = 0.05;
const ABOUT_WH = 100;
// A plant that is paid off later than this takes a long time.
const LONG_YEARS = 10;

export const isKnown = (value) => value !== null && value !== undefined && Number.isFinite(value);

const add = (values) => {
  const known = values.filter(isKnown);
  return known.length ? known.reduce((a, b) => a + b, 0) : null;
};

/** Whether there is a sensor for energy, and with it the tab. */
export const hasEnergy = (set) => Boolean(set && (set.house || set.grid || set.battery || set.percent));

/** Whether anything about money can be said. */
export const hasPrices = (set) => Boolean(set.buy || set.sell);

/**
 * The one thing to set up next so that something more appears: the key of the
 * sentence, or null. A house without a battery is not asked for one.
 */
export function hintOf(set) {
  if (!set.house) return set.grid ? 'hintBatteryPower' : 'hintHouse';
  if (!set.grid) return 'hintGrid';
  if (!hasPrices(set)) return 'hintPrice';
  if (set.battery && !set.percent) return 'hintPercent';
  if (set.percent && !set.capacity) return 'hintCapacity';
  return null;
}

/**
 * Where the house got its power from: { sun, battery, grid, house }. A part is 0
 * where there is no such thing, null while it is not known.
 */
export function partsOf(flow, set) {
  const without = (there, value) => (there || set.percent ? (value ?? null) : (value ?? 0));
  return {
    house: flow?.house ?? null,
    sun: flow?.from_sun ?? null,
    battery: flow ? without(set.battery, flow.from_battery) : null,
    grid: flow?.from_grid ?? null,
  };
}

/** The share that is home-made, 0 to 1; null while it is not known. */
export function shareOf({ house, sun, battery }) {
  if (!isKnown(house) || house <= 0 || !isKnown(sun) || !isKnown(battery)) return null;
  return Math.min(1, Math.max(0, (sun + battery) / house));
}

/** Whether the sensors of a time do not fit together. */
export function disagrees(flow, set) {
  if (!flow) return false;
  const battery = set.battery || set.percent;
  const { house, sun, battery: stored, grid } = partsOf(flow, set);
  if ([house, sun, stored, grid].every(isKnown) && house - sun - stored - grid > Math.max(house * UNEXPLAINED, LEAST)) return true;
  const into = [flow.sun, flow.imported, battery ? flow.discharged : 0];
  const out = [flow.exported, battery ? flow.charged : 0];
  if (![...into, ...out].every(isKnown)) return false;
  const left = add(out);
  return left - add(into) > Math.max(left * UNEXPLAINED, LEAST);
}

/**
 * The local day from `from` to `to`, hour by hour: 23, 24 or 25 of them.
 * `today` and `expected` are those of the answer. An hour that has begun holds
 * what was measured, one to come what is expected and the prices that are
 * `known`. `missing` is an hour that is over without any value.
 */
export function dayHours({ from, to, today, expected, known, now = Date.now() }, set) {
  const byStart = (hours) => new Map((hours ?? []).map((h) => [Date.parse(h.start), h]));
  const measured = byStart(today?.hours);
  const coming = byStart(expected?.hours);
  const priced = byStart(known);
  return Array.from({ length: Math.ceil((to - from) / HOUR) }, (_, i) => {
    const time = from + i * HOUR;
    const was = measured.get(time);
    const will = coming.get(time);
    const ahead = time > now;
    let parts = { sun: null, battery: null, grid: null, house: null };
    if (!ahead) parts = partsOf(was, set);
    else if (isKnown(will?.sun) && isKnown(will?.house) && isKnown(will?.imported)) {
      const sun = Math.min(will.sun, will.house);
      // Without a battery all the rest comes from the grid.
      const grid = set.battery || set.percent ? Math.min(will.imported, will.house - sun) : will.house - sun;
      // Without a sensor for the grid nothing is said to come from it, as for what was.
      parts = { house: will.house, sun, battery: will.house - sun - grid, grid: set.grid ? grid : null };
    }
    return {
      time,
      ahead,
      parts,
      house: ahead ? null : (was?.house ?? null),
      expected: ahead ? (will?.house ?? null) : null,
      usual: will?.house ?? null,
      percent: ahead ? null : (was?.percent ?? null),
      percentExpected: ahead ? (will?.percent ?? null) : null,
      buy: (ahead ? priced.get(time)?.buy : was?.buy) ?? null,
      sell: (ahead ? priced.get(time)?.sell : was?.sell) ?? null,
      missing: Boolean(today) && !was && time + HOUR <= now - LATE,
    };
  });
}

/** The parts of a day with what is expected until midnight added to what was. */
export function wholeDay(flow, hours, set) {
  const sums = partsOf(flow, set);
  const ahead = hours.filter((h) => h.ahead && isKnown(h.parts.house));
  if (!ahead.length) return { ...sums, expected: false };
  const plus = (key) => (isKnown(sums[key]) ? sums[key] + add(ahead.map((h) => h.parts[key])) : null);
  return { house: plus('house'), sun: plus('sun'), battery: plus('battery'), grid: plus('grid'), expected: true };
}

/**
 * What the house used over the hours that are over, beside what it usually uses
 * then: { used, usual, until }, null without an hour that has both.
 */
export function againstUsual(hours, now = Date.now()) {
  const over = hours.filter((h) => h.time + HOUR <= now && isKnown(h.house) && isKnown(h.usual));
  if (!over.length) return null;
  return { used: add(over.map((h) => h.house)), usual: add(over.map((h) => h.usual)), until: over.at(-1).time + HOUR };
}

/** Whether `againstUsual` is no difference worth naming. */
export const aboutUsual = ({ used, usual }) =>
  Math.abs(used - usual) < ABOUT_WH || Math.abs(used - usual) < usual * ABOUT_SHARE;

/**
 * What is known of the prices of one direction from `from` to `to`:
 * { low, high, same, whole }, `low` and `high` as { time, value }, `whole` when
 * no hour is missing. Null without any.
 */
export function pricesBetween(known, name, from, to) {
  const found = (known ?? []).map((h) => ({ time: Date.parse(h.start), value: h[name] }))
    .filter((h) => h.time >= from && h.time < to && isKnown(h.value));
  if (!found.length) return null;
  const low = found.reduce((a, b) => (b.value < a.value ? b : a));
  const high = found.reduce((a, b) => (b.value > a.value ? b : a));
  return { low, high, same: low.value === high.value, whole: found.length === Math.ceil((to - from) / HOUR) };
}

/** What the plant brought: earned and saved, of those that are known. */
export const broughtOf = (day, set) => add([set.sell ? day?.earned : null, set.buy ? day?.saved : null]);

/** The days of an answer by their date. */
export const daysOf = (answer) => new Map((answer?.period?.days ?? []).map((d) => [d.day, d]));

const NAMES = ['house', 'imported', 'exported', 'charged', 'discharged', 'from_sun', 'from_battery', 'from_grid', 'sun', 'cost', 'earned', 'saved'];

/**
 * The sums over `dates`, each over the days that know it. The parts of the house
 * are summed over the same days, so that their share means something.
 */
export function sumsOf(dates, days, set) {
  const found = dates.map((d) => days.get(d)).filter(Boolean);
  const sums = Object.fromEntries(NAMES.map((name) => [name, add(found.map((d) => d[name]))]));
  const shared = found.filter((d) => shareOf(partsOf(d, set)) !== null).map((d) => partsOf(d, set));
  const of = (key) => add(shared.map((p) => p[key]));
  return {
    ...sums,
    parts: { house: of('house'), sun: of('sun'), battery: of('battery'), grid: of('grid') },
    brought: add(found.map((d) => broughtOf(d, set))),
    found: found.length,
  };
}

/**
 * Whether the sensors disagree over `dates`, by the days that know where the
 * power came from: a sensor may be younger than the one of the house.
 */
export function disagreed(dates, days, set) {
  const known = dates.filter((d) => days.has(d) && shareOf(partsOf(days.get(d), set)) !== null);
  return known.length > 0 && disagrees(sumsOf(known, days, set), set);
}

/**
 * The average per day of the full days before `today` that know a value:
 * { mean, days, sum }.
 */
export function meanOf(dates, days, today, value) {
  const known = dates.filter((d) => d < today && days.has(d)).map((d) => value(days.get(d))).filter(isKnown);
  const sum = add(known);
  return { sum, days: known.length, mean: sum === null ? null : sum / known.length };
}

/**
 * How far the plant is: { state, owes, brought, share, about }. `state` is
 * 'paid', 'date' with `about`, 'open' when no day can be named, or 'early' when
 * not enough is known.
 */
export function paidState(paid) {
  const { cost, brought, share, about } = paid;
  if (share === null) return { state: 'early', owes: null, brought, share, about: null };
  const owes = Math.max(0, cost * (1 - share));
  return { state: share >= 1 ? 'paid' : about ? 'date' : 'open', owes, brought, share, about };
}

/** Whether it takes long until the plant is paid off. */
export const takesLong = (about, today) => Boolean(about) && Number(about.slice(0, 4)) - Number(today.slice(0, 4)) >= LONG_YEARS;

/** Whether the battery outlasts what can be seen ahead. */
export const lasts = (expected, now) =>
  Boolean(expected?.until && !expected.empty_at && isKnown(now?.percent) && now.percent > (now.reserve ?? 0));

/**
 * What `compared` of an answer says about `dates`: { days, more, less, total,
 * lacking }. `days` were compared, on `more` of them the suggestion would have
 * brought more and on `less` less; `lacking` could not be compared.
 */
export function comparedOf(dates, compared) {
  const within = new Set(dates);
  const found = (compared ?? []).filter((d) => within.has(d.day));
  const gains = found.map((d) => d.gain).filter(isKnown);
  return {
    days: gains.length,
    more: gains.filter((g) => g > 0).length,
    less: gains.filter((g) => g < 0).length,
    total: add(gains) ?? 0,
    lacking: found.length - gains.length,
  };
}
