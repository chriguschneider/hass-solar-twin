// The tab Energy: where the power of the house comes from, what it used, the
// battery, the prices and the money, for a day, a week, a month or a year. It
// only reads `bright_side/energy` (ADR-0015); nothing is calculated that the
// answer does not carry, and no action is called.
//
// A box without its sensors is not there. Of past days only the sums are kept.

import { clockIn, energyUnit, languageOf } from './format.js';
import { mark } from './icons.js';
import { adviceNodes, adviceOf, comparedNote } from './page-advice.js';
import { before } from './page-calendar.js';
import { dateIn } from './page-day.js';
import {
  aboutUsual, againstUsual, broughtOf, dayHours, daysOf, disagreed, disagrees, hasPrices, hintOf, isKnown, lasts, meanOf, paidState, partsOf, pricesBetween, shareOf,
  sumsOf, takesLong, wholeDay,
} from './page-energy-model.js';
import { amountOf, Course, PagedView } from './page-paged.js';
import { box, keep } from './page-parts.js';
import { dayRange } from './page-periods.js';
import { html, quipped } from './picture.js';

const HOUR = 3_600_000;
const BOXES = ['share', 'consumption', 'battery', 'prices', 'money'];
const PARTS = [['sun', 'sun', 'partSun'], ['battery', 'battery', 'partBattery'], ['grid', 'grid', 'partGrid']];
const PERCENT = { unit: '%', digits: 0, of: (value) => value ?? null };

const noon = (date) => Date.parse(`${date}T12:00:00Z`);
const kwh = (wh) => (isKnown(wh) ? wh / 1000 : null);
// The last 30 days and every year stand beside the time before.
const compares = (period) => period.kind === 'year' || (period.kind === 'month' && period.offset === 0);

/** What is said, as sentences one after the other. */
export const sentences = (...said) => said.filter(Boolean)
  .map((s, i) => (i ? s.charAt(0).toUpperCase() + s.slice(1) : s)).join('. ').replace(/\.?$/, '.');

/** An amount of money in `currency`; `fine` for a price. */
export function moneyOf({ hass, number }, currency, value, fine = false) {
  if (!isKnown(value)) return '–';
  const language = languageOf(hass);
  try {
    const plain = new Intl.NumberFormat(language, { style: 'currency', currency });
    const digits = plain.resolvedOptions().maximumFractionDigits;
    if (!fine) return plain.format(value);
    return new Intl.NumberFormat(language, { style: 'currency', currency, minimumFractionDigits: digits, maximumFractionDigits: digits + 2 })
      .format(value);
  } catch {
    return [number(value, 2), currency].filter(Boolean).join('\u00a0');
  }
}

/** A time, with "tomorrow" before it when it is not `today`. */
export function whenOf({ hass, clock, words }, today, iso) {
  const time = Date.parse(iso);
  const zone = hass.config?.time_zone;
  // The outlook ends with tomorrow: its last moment is already the day after.
  const afterTomorrow = dayRange(dateIn(dayRange(today, zone).to + 12 * HOUR, zone), zone).to;
  if (time >= afterTomorrow) return words('endOfTomorrow');
  return dateIn(time, zone) === today ? clock(time) : words('tomorrowAt', { time: clock(time) });
}

/** What the house used beside a usual day, as `againstUsual` has it; '' without it. */
export function versusUsual({ hass, clock, words, number }, compared, today) {
  if (!compared) return '';
  const day = new Intl.DateTimeFormat(languageOf(hass), { weekday: 'long', timeZone: 'UTC' }).format(noon(today));
  const said = { day, time: clock(compared.until) };
  if (aboutUsual(compared)) return words('aboutUsual', said);
  const difference = compared.used - compared.usual;
  return words(difference < 0 ? 'lessThanUsual' : 'moreThanUsual', { ...said, value: amountOf(number, Math.abs(difference) / 1000) });
}

/** The key of the sentence about what the plant brought. */
export function broughtKey(set, soFar) {
  const key = set.buy && set.sell ? 'brought' : set.sell ? 'earnedOnly' : 'savedOnly';
  return soFar ? `${key}SoFar` : key;
}

/** The names of the parts of the answer, as sentences list them. */
export const namesOf = (page, parts) =>
  new Intl.ListFormat(languageOf(page.hass)).format(parts.map((part) => page.words(`energy_${part}`)));

export class EnergyTab extends PagedView {
  constructor(page) {
    super(page);
    this.offline = html('div');
    this.now = html('div', { className: 'stack notes' });
    this.courses = {};
    this.foots = {};
    for (const name of BOXES) {
      const course = new Course(page, `energy-${name}`);
      this.foots[name] = html('div');
      course.root.className = `box course energy-${name}`;
      if (name === 'battery') {
        this.advice = html('div');
        course.root.append(this.advice);
      }
      course.root.append(this.foots[name]);
      this.courses[name] = course;
    }
    this.boxes = html('div', { className: 'energy-boxes' }, ...BOXES.map((name) => this.courses[name].root));
    this.hint = html('div', { className: 'stack notes energy-hint' });
    this.root = html('div', { className: 'stack' }, this.bar, this.offline, this.now, this.note, this.instead, this.boxes, this.hint);
  }

  go(kind, offset) {
    for (const course of Object.values(this.courses)) course.picked = null;
    super.go(kind, offset);
  }

  async read(period, today) {
    const end = period.end < today ? period.end : today;
    // One question for the period and the time it is compared with.
    const start = compares(period) ? before(period).start : period.start;
    const energy = await this.page.askEnergy(start, end);
    return { answer: { first: energy.period.first }, energy };
  }

  // --- Words -------------------------------------------------------------------

  /** An amount of money in the currency of Home Assistant; `fine` for a price. */
  money(value, fine = false) {
    return moneyOf(this.page, this.data?.energy?.currency, value, fine);
  }

  energyOf(wh) {
    return isKnown(wh) ? this.amount(wh / 1000) : '–';
  }

  percent(share) {
    return isKnown(share) ? `${this.page.number(Math.round(share * 100))}\u00a0%` : '–';
  }

  when(iso) {
    return whenOf(this.page, this.today, iso);
  }

  // --- Drawing -------------------------------------------------------------------

  show() {
    const { period, today, key } = this.chosen();
    this.period.show(period, this.nameOf(period));
    const failed = this.missed?.key === key;
    // After an error the period read before stays, under its own name.
    const data = this.data?.key === key || failed ? this.data : null;
    const view = data?.period ?? null;
    const energy = data?.energy ?? null;
    this.showOffline();
    this.showNotes(period, key);
    keep(this.instead, [failed, key, view?.start, Boolean(view)], () => [
      failed ? this.failed(period, today, key, view) : null,
      view || failed ? null : this.shapes(),
    ]);

    const live = Boolean(view) && view.kind === 'day' && view.start === today;
    this.showNow(live ? energy : null);
    this.boxes.hidden = !view;
    this.showHint(energy);
    this.showAdvice(live ? energy : null);
    if (!view) return;
    const there = view.kind !== 'day' ? this.showPeriod(view, energy, today) : live ? this.showToday(energy, today) : this.showPast(view, energy, today);
    for (const name of BOXES) this.courses[name].root.hidden = !there.includes(name);
  }

  showOffline() {
    const { words, lost, clock } = this.page;
    keep(this.offline, lost, () => (lost ? [html('section', { className: 'status unknown', attributes: { role: 'status' } }, mark('unknown'),
      html('div', {}, html('h2', { textContent: words('offlineTitle', { time: clock(lost) }) }), html('p', { textContent: words('offlineText') })))] : []));
  }

  /** What is suggested for the battery, only beside today. */
  showAdvice(energy) {
    const advice = energy ? adviceOf(this.page, energy) : null;
    keep(this.advice, advice, () => adviceNodes(advice));
  }

  /** What is set up and says nothing right now, or has not for a while. */
  showNow(energy) {
    const { words } = this.page;
    const lines = energy ? [
      energy.missing.length ? words('energyMissing', { parts: namesOf(this.page, energy.missing) }) : null,
      energy.late.length ? words('energyLate', { parts: namesOf(this.page, energy.late) }) : null,
    ].filter(Boolean) : [];
    this.now.hidden = !lines.length;
    keep(this.now, lines, () => lines.map((textContent) => html('p', { className: 'note small' }, mark('notice'), html('span', { textContent }))));
  }

  /** Why there is nothing further back, and what has no past at all. */
  showNotes(period, key) {
    const { words } = this.page;
    const energy = this.data?.key === key ? this.data.energy : null;
    const without = energy?.statistics.missing ?? [];
    const lines = energy ? [
      !period.back && this.first ? words('firstStored', { date: this.date(this.first, { day: 'numeric', month: 'long' }) }) : null,
      !this.first && period.kind !== 'day' ? words('nothingYet') : null,
      energy.statistics.available === false ? words('noStatistics') : null,
      without.length ? words('energyNoStatistics', { parts: namesOf(this.page, without) }) : null,
    ].filter(Boolean) : [];
    this.note.hidden = !lines.length;
    keep(this.note, lines, () => lines.map((textContent) => html('p', { className: 'muted small', textContent })));
  }

  /** One line for administrators: what would add something. */
  showHint(energy) {
    const { words, admin, go, plantId } = this.page;
    const hint = admin && energy ? hintOf(energy.set) : null;
    this.hint.hidden = !hint;
    keep(this.hint, [hint, plantId], () => (hint ? [html('p', { className: 'muted small' }, html('span', { textContent: `${words(hint)} ` }),
      go(this.page.address('setup', plantId, 'energy'), words('energySetup'), 'energy-hint'))] : []));
  }

  /** What stands below the chart of a box: rows of a name and a value, and sentences. */
  foot(name, rows = [], notes = [], said = null) {
    keep(this.foots[name], [rows, notes, said], () => [
      rows.length ? html('dl', {}, ...rows.map(([term, value, quip]) =>
        html('div', {}, html('dt', { textContent: term }), quipped(html('dd', { textContent: value }), quip)))) : null,
      ...notes.filter(Boolean).map((textContent) => html('p', { className: 'small muted note-line', textContent })),
    ]);
  }

  /** A box with its chart, or with a number alone. */
  course(name, { title, value, text, total = null, items = [], series = {}, unit = null, ...more }) {
    this.courses[name].show({
      title, items, series, unit, beside: false, numbers: false, label: `${title}. ${this.page.words('energyLabel')}`,
      summary: { total, value, text }, empty: this.page.words('noValuesHere'), ...more,
    });
  }

  /** The series of a sum of sun, battery and grid. */
  parts() {
    return PARTS.map(([, tone, name]) => ({ tone, name: this.page.words(name) }));
  }

  /** The values of the parts in words. */
  saysParts(parts, set) {
    const { words } = this.page;
    const there = { sun: true, battery: set.battery || set.percent, grid: set.grid };
    return PARTS.filter(([key]) => there[key]).map(([key, , name]) => `${words(name)} ${this.energyOf(parts[key])}`).join(', ');
  }

  rowsOfParts(parts, set) {
    const { words } = this.page;
    const there = { sun: true, battery: set.battery || set.percent, grid: set.grid };
    return PARTS.filter(([key]) => there[key]).map(([key, , name]) => [words(name), this.energyOf(parts[key])]);
  }

  /** The hours of today as the answer has them. */
  hoursOf(energy, today) {
    const zone = this.page.hass.config?.time_zone;
    const span = dayRange(today, zone);
    const now = Date.now();
    const { today: was, expected, known } = energy;
    return { ...span, now, hours: dayHours({ ...span, today: was, expected, known, now }, energy.set) };
  }

  /** Today, by the hour; returns which boxes there are. */
  showToday(energy, today) {
    const { words, clock, hass, number, quips } = this.page;
    const { set, now: present } = energy;
    const { hours, from, to, now } = this.hoursOf(energy, today);
    const sums = energy.today?.sums ?? null;
    const place = Math.round(((now - from) / HOUR) * 12) / 12;
    const marker = place > 0 && place < (to - from) / HOUR ? place : null;
    const title = (name) => `${words(name)} · ${words('periodToday')}`;
    const label = (h) => clockIn(hass, h.time, true);
    const there = [];

    if (set.house) {
      there.push('share');
      const day = wholeDay(energy.today?.sums, hours, set);
      const share = shareOf(day);
      const items = hours.map((h) => {
        const stack = PARTS.map(([key]) => h.parts[key]);
        const drawn = stack.some(isKnown);
        return {
          key: h.time, label: label(h), name: h.ahead ? `${clock(h.time)}, ${words('expected')}` : clock(h.time),
          parts: stack, value: drawn ? kwh(h.parts.house) : null, missing: h.missing,
          says: [clock(h.time), h.ahead && drawn ? words('expected') : null,
            drawn ? this.saysParts(h.parts, set) : words(h.missing ? 'noData' : h.ahead ? 'notYet' : 'unknown')],
        };
      }).map((i) => ({ ...i, parts: i.parts.map(kwh) }));
      this.course('share', {
        title: title('shareTitle'), value: this.percent(share),
        text: words(share === null ? 'shareUnknown' : day.expected ? 'homeMadeExpected' : 'homeMadeSoFar'),
        total: share === null ? null : share, items, now: marker,
        series: { parts: this.parts(), expected: { name: words('paleExpected') } },
      });
      this.foot('share', [], [
        energy.today ? null : words('noDay'),
        disagrees(sums, set) ? words('disagree') : null,
      ]);

      there.push('consumption');
      const weekday = this.format({ weekday: 'long' }).format(noon(today));
      const used = sums?.house ?? null;
      const versus = versusUsual(this.page, againstUsual(hours, now), today);
      const usual = energy.expected?.usual.today;
      const usualLine = hours.some((h) => isKnown(h.usual));
      this.course('consumption', {
        title: title('consumptionTitle'), value: this.energyOf(used), text: sentences(words('usedSoFar'), versus),
        total: kwh(used), now: marker,
        items: hours.map((h) => ({
          key: h.time, label: label(h), name: clock(h.time), value: kwh(h.house), before: h.ahead ? kwh(h.expected) : null,
          missing: h.missing,
          says: [clock(h.time), words(h.house !== null ? 'measured' : h.expected !== null ? 'expected' : h.missing ? 'noData' : 'notYet'),
            isKnown(h.usual) ? words('usually', { value: this.energyOf(h.usual) }) : null],
        })),
        series: { full: { name: words('measured'), tone: 'other' }, pale: { name: words('expected'), tone: 'other' } },
        line: usualLine ? { values: hours.map((h) => kwh(h.usual)), name: words('usualDay', { day: weekday }), tone: 'text' } : null,
      });
      this.foot('consumption', [], [
        !usual || !(usual.weekdays || usual.recent) ? words('usualUnknown')
          : words(usual.weekdays ? 'usualRests' : 'usualRecent', { weekdays: number(usual.weekdays), recent: number(usual.recent) }),
      ]);
    }

    if (set.battery || set.percent) {
      there.push('battery');
      if (set.percent) this.charge(energy, hours, { marker, title: title('batteryTitle'), label, quips, present, now });
      else {
        this.course('battery', { title: title('batteryTitle'), value: this.energyOf(sums?.discharged), text: words('fromBatterySoFar') });
        this.foot('battery', [[words('intoBattery'), this.energyOf(sums?.charged)]]);
      }
    }

    if (hasPrices(set)) {
      there.push('prices');
      this.prices(energy, hours, { marker, title: title('pricesTitle'), label, today });
      there.push('money');
      const brought = broughtOf(sums, set);
      this.course('money', { title: title('moneyTitle'), value: this.money(brought), text: words(broughtKey(set, true)) });
      this.foot('money', [...this.rowsOfMoney(sums, set), ...this.rowsOfPlant(energy, today)], this.notesOfPlant(energy));
    }
    return there;
  }

  /** The charge by the hour, the reserve as a line, and what is ahead. */
  charge(energy, hours, { marker, title, label, quips, present, now }) {
    const { words, clock, number } = this.page;
    const { expected, set } = energy;
    const written = (value) => (isKnown(value) ? `${number(value)}\u00a0%` : '–');
    const reserve = present.reserve;
    const said = [];
    if (expected?.until) {
      const soon = (iso) => Date.parse(iso) <= now + 60_000;
      said.push(!expected.full_at ? words('notFull', { time: this.when(expected.until) })
        : soon(expected.full_at) ? words('fullNow') : words('fullAt', { time: this.when(expected.full_at) }));
      said.push(!expected.empty_at ? words('lastsBeyond', { time: this.when(expected.until) })
        : soon(expected.empty_at) ? words('emptyNow') : words('lastsUntil', { time: this.when(expected.empty_at) }));
    }
    const drawn = hours.some((h) => isKnown(h.percent) || isKnown(h.percentExpected));
    this.course('battery', {
      title, value: written(present.percent), text: said.length ? sentences(...said) : words('chargeNow'),
      // Beside the sentence, never in place of it.
      quip: quips && !energy.suggestion && lasts(expected, present) ? words('quipAlive') : null,
      total: drawn ? present.percent ?? 0 : null, unit: PERCENT, top: 100, now: marker,
      items: drawn ? hours.map((h) => ({
        key: h.time, label: label(h), name: clock(h.time), value: h.percent, before: h.percentExpected,
        missing: h.missing,
        says: [clock(h.time), words(isKnown(h.percent) ? 'measured' : isKnown(h.percentExpected) ? 'expected' : h.missing ? 'noData' : 'notYet')],
      })) : [],
      series: { full: { name: words('measured'), tone: 'battery' }, pale: { name: words('expected'), tone: 'battery' } },
      threshold: reserve > 0 ? { value: reserve, name: words('reserveKey', { value: number(reserve) }), text: '' } : null,
    });
    this.foot('battery', [], [expected && !expected.until && set.capacity && set.house ? words('noOutlook') : null]);
  }

  /** Prices by the hour when one of them comes from a sensor, otherwise a sentence. */
  prices(energy, hours, { marker, title, label, today }) {
    const { words, clock } = this.page;
    const { set, now: present } = energy;
    const sentence = [
      set.buy ? words('buyingCosts', { value: this.money(present.buy, true) }) : null,
      set.sell ? words('sellingBrings', { value: this.money(present.sell, true) }) : null,
    ].filter(Boolean).join(' ');
    if (set.buy !== 'sensor' && set.sell !== 'sensor') {
      this.course('prices', { title: words('pricesTitle'), value: '', text: '' });
      this.courses.prices.stat.hidden = true;
      this.foot('prices', [], [sentence]);
      return;
    }
    this.courses.prices.stat.hidden = false;
    const main = set.sell ? 'sell' : 'buy';
    const drawn = hours.some((h) => isKnown(h.buy) || isKnown(h.sell));
    const priced = (h) => [
      set.sell && isKnown(h.sell) ? words('sellingBrings', { value: this.money(h.sell, true) }) : null,
      set.buy && isKnown(h.buy) ? words('buyingCosts', { value: this.money(h.buy, true) }) : null,
    ];
    this.course('prices', {
      title, value: this.money(present[main], true),
      text: sentences(words(main === 'sell' ? 'sellNow' : 'buyNow'),
        main === 'sell' && set.buy ? words('buyingCosts', { value: this.money(present.buy, true) }).replace(/\.$/, '') : null),
      total: drawn ? 0 : null,
      unit: { unit: energy.currency, digits: 2, of: (value) => value ?? null },
      beside: Boolean(set.buy && set.sell), now: marker,
      items: drawn ? hours.map((h) => {
        // A price to come is one a sensor names: pale, and said to be known.
        const ahead = h.ahead && (isKnown(h.buy) || isKnown(h.sell));
        const said = ahead ? words('known') : h.ahead ? words('notYet') : null;
        return {
          key: h.time, label: label(h), name: ahead ? `${clock(h.time)}, ${said}` : clock(h.time), ahead,
          value: set.sell ? h.sell : h.buy, before: set.sell && set.buy ? h.buy : null,
          shown: this.money(h[main], true), says: [clock(h.time), said, ...priced(h)],
        };
      }) : [],
      // The second price is no weaker than the first: it is not pale.
      series: {
        ...(set.sell && set.buy
          ? { full: { name: words('selling'), tone: 'sun' }, pale: { name: words('buying'), tone: 'grid', faded: false } }
          : { full: { name: words(set.sell ? 'selling' : 'buying'), tone: set.sell ? 'sun' : 'grid' } }),
        expected: { name: words('paleKnown') },
      },
    });
    this.foot('prices', [], this.tomorrowPrices(energy, today));
  }

  /** What the sensors name of tomorrow, a sentence for each price that differs. */
  tomorrowPrices(energy, today) {
    const { words, clock, hass } = this.page;
    const { set, known } = energy;
    const zone = hass.config?.time_zone;
    const { from, to } = dayRange(dateIn(dayRange(today, zone).to + 12 * HOUR, zone), zone);
    const said = [];
    let hours = null;
    for (const name of ['buy', 'sell']) {
      const found = set[name] === 'sensor' ? pricesBetween(known, name, from, to) : null;
      if (!found) continue;
      const { low, high, same, whole } = found;
      // Both often move together: then once is enough.
      const when = [low.time, high.time, same, whole].join();
      if (when === hours) continue;
      hours = when;
      const key = `${name}Tomorrow${same ? 'Same' : ''}${whole ? '' : 'Part'}`;
      said.push(words(key, { low: clock(low.time), high: clock(high.time), value: this.money(low.value, true) }));
    }
    if (said.length) return said;
    return [words(known?.length ? 'tomorrowNotKnown' : 'noPricesAhead')];
  }

  rowsOfMoney(sums, set) {
    const { words } = this.page;
    return [
      set.sell ? [words('earned'), this.money(sums?.earned)] : null,
      set.buy ? [words('saved_'), this.money(sums?.saved)] : null,
      set.buy ? [words('paidGrid'), this.money(sums?.cost)] : null,
    ].filter(Boolean);
  }

  /** What the plant still owes and about when it is paid off; as of now, whatever period is shown. */
  rowsOfPlant(energy, today) {
    const { words, quips } = this.page;
    if (!energy.paid_off) return [];
    const paid = paidState(energy.paid_off);
    const rows = [[words('plantCost'), this.money(energy.paid_off.cost)]];
    if (paid.state === 'early') return [...rows, [words('broughtAll'), this.money(paid.brought)]];
    rows.push([words('stillOwed'), this.money(paid.owes)]);
    if (paid.state === 'paid') rows.push([words('paidOff'), words('paidOffNow')]);
    else if (paid.state === 'date') {
      const when = this.format({ month: 'long', year: 'numeric' }).format(noon(paid.about));
      rows.push([words('paidOff'), words('aboutDate', { date: when }), quips && takesLong(paid.about, today) ? words('quipLongRun') : null]);
    }
    return rows;
  }

  notesOfPlant(energy) {
    const paid = energy.paid_off;
    if (!paid) return [];
    const { words, number } = this.page;
    const { state } = paidState(paid);
    return [
      state === 'early' ? words('paidEarly', { count: number(paid.days) }) : null,
      state === 'open' ? words('paidOpen') : null,
      state !== 'early' && paid.estimated > 0 ? words('paidEstimated', { value: this.money(paid.estimated) }) : null,
    ];
  }

  /** The sentence about days from hourly means, when one of `dates` is such a day. */
  roughNote(energy, dates) {
    const days = daysOf(energy);
    return dates.some((date) => days.get(date)?.rough) ? this.page.words('roughDays') : null;
  }

  /** A day that is over: sums and the share, no hours. */
  showPast(view, energy, today) {
    const { words } = this.page;
    const { set } = energy;
    const day = daysOf(energy).get(view.start) ?? null;
    const title = (name) => `${words(name)} · ${this.nameOf(view)}`;
    const rough = this.roughNote(energy, [view.start]);
    const there = [];
    const add = (name, value, text) => {
      this.course(name, { title: title(`${name}Title`), value, text });
      there.push(name);
    };
    if (set.house) {
      const parts = partsOf(day, set);
      const share = day ? shareOf(parts) : null;
      add('share', this.percent(share), words(!day ? 'nothingOfDay' : share === null ? 'shareUnknown' : 'homeMade'));
      this.foot('share', day ? this.rowsOfParts(parts, set) : [], [words('pastDay'), disagrees(day, set) ? words('disagree') : null, rough]);
      add('consumption', this.energyOf(day?.house), words(isKnown(day?.house) ? 'used' : 'nothingOfDay'));
      this.foot('consumption');
    }
    if (set.battery) {
      add('battery', this.energyOf(day?.discharged), words(isKnown(day?.discharged) ? 'fromBattery' : 'nothingOfDay'));
      this.foot('battery', [[words('intoBattery'), this.energyOf(day?.charged)]], set.house ? [] : [words('pastDay'), rough]);
    }
    if (hasPrices(set)) {
      const brought = broughtOf(day, set);
      add('money', this.money(brought), words(isKnown(brought) ? broughtKey(set, false) : 'nothingOfDay'));
      this.foot('money', [...this.rowsOfMoney(day, set), ...this.rowsOfPlant(energy, today)], this.notesOfPlant(energy));
    }
    return there;
  }

  // --- Week, month and year ---------------------------------------------------

  /** One column per day, or per month of a year as the average of its full days. */
  columns(view, days, today, set, value) {
    const { words } = this.page;
    if (view.kind !== 'year') {
      return view.days.map((date) => ({
        key: date,
        label: this.format(view.kind === 'week' ? { weekday: 'short' } : { day: 'numeric' }).format(noon(date)),
        name: this.date(date), day: days.get(date) ?? null, sum: sumsOf([date], days, set),
        value: value(days.get(date) ?? {}), missing: !isKnown(value(days.get(date) ?? {})) && date < today,
        said: date === today ? words('soFarOnly') : date > today ? words('notYet') : null,
      }));
    }
    return [...new Set(view.days.map((d) => d.slice(0, 7)))].map((month) => {
      const dates = view.days.filter((d) => d.startsWith(month));
      const full = meanOf(dates, days, today, value);
      const first = noon(`${month}-01`);
      return {
        key: month, label: this.format({ month: 'short' }).format(first), name: this.format({ month: 'long', year: 'numeric' }).format(first),
        dates, value: full.mean, missing: full.mean === null && dates.some((d) => d < today),
        said: full.mean !== null ? words('perDay') : dates.some((d) => d < today) ? words('noData') : words('noFullDay'),
      };
    });
  }

  /** "9.8 kWh in the 30 days before", or nothing where a period is not compared. */
  compared(view, days, today, value, write) {
    if (!compares(view)) return null;
    const { words } = this.page;
    const earlier = before(view).days;
    const { mean, days: count } = meanOf(earlier, days, today, value);
    const span = view.kind === 'month' ? 'before30' : view.offset ? 'beforeYear' : 'before12';
    if (mean === null) return words(`${span}None`);
    return words(count === earlier.length ? span : `${span}Part`, { value: write(mean), count, all: earlier.length });
  }

  showPeriod(view, energy, today) {
    const { words } = this.page;
    const { set } = energy;
    const days = daysOf(energy);
    const year = view.kind === 'year';
    const sums = sumsOf(view.days, days, set);
    const soFar = view.days.includes(today);
    const title = (name) => `${words(name)} ${words(year ? 'byMonth' : 'byDay')} · ${this.nameOf(view)}`;
    const current = year ? (view.offset ? null : today.slice(0, 7)) : today;
    const rough = this.roughNote(energy, view.days);
    const there = [];
    const perDay = (wh) => `${this.energyOf(wh)} ${words('perDay')}`;
    const chart = (name, more) => {
      this.course(name, { current, ...more });
      there.push(name);
    };

    if (set.house) {
      const share = shareOf(sums.parts);
      const items = this.columns(view, days, today, set, (d) => d.house ?? null).map((c) => {
        // A month is the average of its days that know where the power came from.
        const parts = year
          ? Object.fromEntries(['house', 'sun', 'battery', 'grid'].map((key) => [key,
            meanOf(c.dates, days, today, (d) => (shareOf(partsOf(d, set)) === null ? null : partsOf(d, set)[key])).mean]))
          : c.sum.parts;
        const drawn = isKnown(parts.house);
        return {
          key: c.key, label: c.label, name: c.name, parts: PARTS.map(([key]) => kwh(parts[key])), value: kwh(parts.house),
          missing: c.missing, says: [c.name, drawn ? c.said : words(c.missing ? 'noData' : c.said === words('notYet') ? 'notYet' : 'unknown'),
            drawn ? this.saysParts(parts, set) : null],
        };
      });
      const earlier = compares(view) ? sumsOf(before(view).days.filter((d) => d < today), days, set) : null;
      chart('share', {
        title: title('shareTitle'), value: this.percent(share),
        text: sentences(
          words(share === null ? 'shareUnknown' : soFar ? 'homeMadeSoFar' : 'homeMade'),
          earlier && shareOf(earlier.parts) !== null
            ? words(view.kind === 'month' ? 'before30' : view.offset ? 'beforeYear' : 'before12', { value: this.percent(shareOf(earlier.parts)) }) : null),
        total: share, items, series: { parts: this.parts() },
      });
      this.foot('share', [], [disagreed(view.days, days, set) ? words('disagree') : null, rough]);

      const used = (d) => d.house ?? null;
      const mean = meanOf(view.days, days, today, used).mean;
      chart('consumption', {
        title: title('consumptionTitle'), value: this.energyOf(sums.house),
        text: sentences(words(soFar ? 'usedSoFar' : 'used'), compares(view) && mean !== null ? perDay(mean) : null,
          this.compared(view, days, today, used, perDay)),
        total: kwh(sums.house),
        items: this.columns(view, days, today, set, used).map((c) => ({
          key: c.key, label: c.label, name: c.name, value: kwh(c.value), missing: c.missing, says: [c.name, c.said],
        })),
        series: { full: { name: words('measured'), tone: 'other' } },
      });
      this.foot('consumption');
    }

    if (set.battery) {
      const out = (d) => d.discharged ?? null;
      chart('battery', {
        title: title('fromBatteryTitle'), value: this.energyOf(sums.discharged),
        text: words(soFar ? 'fromBatterySoFar' : 'fromBattery'), total: kwh(sums.discharged),
        items: this.columns(view, days, today, set, out).map((c) => ({
          key: c.key, label: c.label, name: c.name, value: kwh(c.value), missing: c.missing, says: [c.name, c.said],
        })),
        series: { full: { name: words('partBattery'), tone: 'battery' } },
      });
      this.foot('battery', [[words('intoBattery'), this.energyOf(sums.charged)]],
        [comparedNote(this.page, energy, view.days), set.house ? null : rough]);
    }

    if (hasPrices(set)) {
      const brought = (d) => broughtOf(d, set);
      const items = this.columns(view, days, today, set, brought);
      // A year stands beside the year before, month by month.
      const last = year ? items.map((c) => meanOf(before({ kind: 'year', start: c.dates[0], end: c.dates.at(-1), days: c.dates }).days, days, today, brought).mean) : [];
      const beside = last.some(isKnown);
      chart('money', {
        title: title('moneyTitle'), value: this.money(sums.brought),
        text: sentences(words(broughtKey(set, soFar)),
          this.compared(view, days, today, brought, (v) => `${this.money(v)} ${words('perDay')}`)),
        total: sums.brought, unit: { unit: energy.currency, digits: year ? 1 : 2, of: (value) => value ?? null }, beside,
        items: items.map((c, i) => ({
          key: c.key, label: c.label, name: c.name, value: c.value, before: beside ? last[i] : null, missing: c.missing,
          shown: this.money(c.value),
          says: [c.name, c.said, beside && isKnown(last[i]) ? words('yearEarlier', { value: this.money(last[i]) }) : null],
        })),
        series: { full: { name: words('broughtKey'), tone: 'sun' }, ...(beside ? { pale: { name: words('yearBeforeKey'), tone: 'grid', faded: false } } : {}) },
      });
      // Older days come without what they cost: say what the sum is of.
      const known = view.days.filter((date) => isKnown(brought(days.get(date)))).length;
      const priceless = view.days.some((date) => days.has(date) && !isKnown(brought(days.get(date))));
      this.foot('money', [...this.rowsOfMoney(sums, set), ...this.rowsOfPlant(energy, today)],
        [known && priceless ? words('moneyOfDays', { count: this.page.number(known) }) : null, ...this.notesOfPlant(energy)]);
    }
    return there;
  }
}
