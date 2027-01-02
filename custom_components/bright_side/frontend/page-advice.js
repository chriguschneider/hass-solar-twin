// What `bright_side/energy` suggests for the battery (ADR-0016), in words. Only
// there in the mode "suggest". It is a suggestion: nothing is switched, and
// there is no humour beside it.

import { clockIn } from './format.js';
import { dateIn } from './page-day.js';
import { comparedOf } from './page-energy-model.js';
import { moneyOf, sentences } from './page-energy.js';
import { html } from './picture.js';

const KEYS = { keep: 'adviceKeep', sell: 'adviceSell', charge: 'adviceCharge' };

// Where the prices to come are from; with fixed ones there is nothing to say.
const NOTES = { known: 'adviceNoteKnown', past: 'adviceNotePast', mixed: 'adviceNoteMixed' };

/** "between 18:00 and 20:00", with "tomorrow" where it is. */
function spanOf({ hass, words }, today, start, end) {
  const zone = hass.config?.time_zone;
  const [from, to] = [start, end].map((iso) => clockIn(hass, Date.parse(iso)));
  const starts = dateIn(Date.parse(start), zone);
  // A stretch that ends at midnight still belongs to the day before.
  const ends = dateIn(Date.parse(end) - 1, zone);
  const key = starts !== today ? 'spanTomorrow' : ends !== today ? 'spanOver' : 'spanToday';
  return words(key, { from, to });
}

/** About how much, as somebody would say it: 3 kWh, 1.5 kWh, 0.4 kWh. */
const about = (number, wh) => {
  const kwh = wh / 1000;
  return `${number(kwh, kwh >= 2 || Number.isInteger(Math.round(kwh * 10) / 10) ? 0 : 1)}\u00a0kWh`;
};

/**
 * { said, note }: the sentences of the suggestion and the line under them, '' for
 * none. Null where nothing is suggested: in the mode "show", without a battery,
 * and once a stretch is over, until the next answer.
 */
export function adviceOf(page, answer, time = Date.now()) {
  const { words, number, hass } = page;
  const advice = answer?.suggestion;
  if (!advice) return null;
  if (advice.state === 'unknown') return { said: words(`adviceMissing_${advice.missing}`), note: '' };
  const note = words(NOTES[advice.prices] ?? 'adviceNote');
  if (advice.state === 'leave') return { said: words('adviceLeave'), note };
  if (advice.stretches.some((s) => Date.parse(s.end) <= time)) return null;
  const today = dateIn(time, hass.config?.time_zone);
  const what = advice.stretches.map((s) => words(KEYS[s.action], {
    energy: about(number, s.energy), span: spanOf(page, today, s.start, s.end),
  }));
  const brings = words(what.length > 1 ? 'adviceBringsBoth' : 'adviceBrings', { value: moneyOf(page, answer.currency, advice.gain) });
  return { said: sentences(...what, brings), note, suggests: true };
}

// From fewer days nothing is said about how the suggestion did.
const COMPARED_DAYS = 5;

/**
 * How following the suggestion would have done over `dates`, in one or two
 * sentences, with the days that could not be compared behind them. Null in the
 * mode "show".
 */
export function comparedNote(page, answer, dates) {
  const { words, number } = page;
  if (!answer?.compared) return null;
  const { days, more, less, total, lacking } = comparedOf(dates, answer.compared);
  const said = [];
  if (days < COMPARED_DAYS) said.push(words('comparedFew', { count: number(days), needed: number(COMPARED_DAYS) }));
  else {
    said.push(words('comparedBoth', { more: number(more), less: number(less), count: number(days) }));
    // Less than a hundredth of the currency is no amount to name.
    const same = Math.abs(total) < 0.005;
    said.push(same ? words('comparedSame')
      : words(total > 0 ? 'comparedMore' : 'comparedLess', { value: moneyOf(page, answer.currency, Math.abs(total)) }));
  }
  if (lacking) said.push(words('comparedLacking', { count: number(lacking) }));
  return said.join(' ');
}

/** The suggestion under the chart of the battery. */
export const adviceNodes = (advice) => (advice ? [
  html('p', { className: 'note-line', textContent: advice.said }),
  advice.note ? html('p', { className: 'small muted', textContent: advice.note }) : null,
].filter(Boolean) : []);
