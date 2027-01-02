// How a tile card draws its box: with the code of the tab Today, from what its
// feed read. The colours are those of the theme, as on the other card.

import { BOX_STYLE, LIST_STYLE, NOW_STYLE, ROW_STYLE, STAT_STYLE, TEXT_STYLE, TILE_STYLE } from './box-style.js';
import { COLORS, isDark } from './colors.js';
import { energyOf, isUp, numberOf, sunDay } from './day.js';
import { clockIn, numberIn } from './format.js';
import { freshenNow } from './fresh.js';
import { icon } from './icons.js';
import { button, failure, FRAME_STYLE, keep, LOOK, shapes } from './look.js';
import { outlookOf } from './outlook.js';
import { BARS_STYLE } from './page-bars.js';
import { DayChart, fillDayBox, isChosen } from './page-day.js';
import { hasEnergy, hasPrices } from './page-energy-model.js';
import { SETTINGS } from './page-parts.js';
import { pageTextFor } from './page-text.js';
import { facadeTile, nowBox, tileContent, tileLink, tilesOf } from './page-today-energy.js';
import { html } from './picture.js';
import { KINDS } from './tile-config.js';
import { cellsOf, deliveredOf, isOver } from './values.js';

const PANEL = 'bright-side';
// Older than this, what flowed is not what flows now.
const STALE = 15 * 60_000;
const TABS = { energy: 'tabEnergy', weather: 'tabWeather', solar: 'tabSolar' };
// What a box cannot be drawn without, by kind, and the key of the sentence about it.
const NEEDS = {
  now: [hasEnergy, 'needNow'],
  consumption: [(set) => set.house, 'needHouse'],
  sources: [(set) => set.house, 'needHouse'],
  battery: [(set) => set.battery || set.percent, 'needBattery'],
  money: [hasPrices, 'needPrice'],
};

export const TILE_STYLE_SHEET = `
  /* As high as the cell where a section gives rows; as high as the content otherwise. */
  :host { display: block; height: 100%; }
  ha-card { position: relative; display: flex; flex-direction: column; overflow: hidden; box-sizing: border-box; height: 100%; color: var(--primary-text-color);
    -webkit-tap-highlight-color: transparent; font-size: 15px; line-height: 1.4;${COLORS} }
${FRAME_STYLE}
  ${LOOK}
  ${BARS_STYLE}
  [hidden] { display: none !important; }
${TEXT_STYLE}
${BOX_STYLE}
${ROW_STYLE}
${LIST_STYLE}
${STAT_STYLE}
${NOW_STYLE}
${TILE_STYLE}
  /* The card is the box. */
  .box { border: 0; border-radius: 0; background: none; overflow-wrap: anywhere; }
  /* What does not fit into the rows is scrolled to, inside the card. */
  .body { container-type: inline-size; flex: 1 1 auto; min-height: 0; overflow: hidden auto; }
  .body > div { height: 100%; }
  /* Also what holds the link of a title in place while the box is scrolled. */
  .body .box { position: relative; min-height: 100%; }
  .stale { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 16px; padding: 12px 16px;
    background: color-mix(in srgb, var(--bs-notice) 20%, var(--ha-card-background, var(--card-background-color, #fff))); }
  .stale span { flex: 1 1 180px; font-size: 13px; }
  .stale .button span { flex: none; font-size: 15px; }
  .since { padding: 0 16px 12px; }
  .message p + a { display: inline-block; margin-top: 8px; color: var(--bs-act-text); }
  a.tile:focus-visible { outline-offset: -2px; border-radius: var(--ha-card-border-radius, 12px); }
  ha-card.bubble a.tile:focus-visible { border-radius: var(--bs-corner, 32px); }
  /* A box with a chart to touch: its title is the link, and covers the rest. */
  .box h2 a { display: flex; align-items: center; justify-content: space-between; gap: 8px; color: inherit; text-decoration: none; }
  .box h2 a::after { content: ''; position: absolute; inset: 0; border-radius: inherit; }
  .box h2 a .symbol { flex: none; color: var(--secondary-text-color); }
  .box h2 a:focus-visible { outline: none; }
  .box h2 a:focus-visible::after { outline: 2px solid var(--bs-act-text); outline-offset: -2px; border-radius: var(--ha-card-border-radius, 12px); }
  @media (hover: hover) { .box h2 a:hover::after { background: color-mix(in srgb, var(--primary-text-color) 4%, transparent); } }
  .day-chart, .box .failure { position: relative; z-index: 1; }
  .day-chart .stat { pointer-events: none; }
  ha-card.bubble .box { padding: 20px; }

  /* Little room: leave out rather than squeeze. */
  @container (max-width: 239px) {
    .box, ha-card.bubble .box { padding: 12px; }
    .day-chart > div { display: none; }
    .tile .number, .stat .number, .flow .number { font-size: 24px; }
    .row { flex-wrap: wrap; gap: 0 8px; }
    .row > .symbol { display: none; }
    .row > .value:last-child { flex-basis: 100%; padding-inline-start: 18px; text-align: start; }
    dl > div { flex-wrap: wrap; gap: 0 8px; }
    .failure { padding: 8px; }
  }
  @container (max-width: 149px) {
    .box, ha-card.bubble .box { padding: 10px 8px; }
    .tile .pic, .top .symbol, .box h2 a .symbol, .flow .symbol, .split, .box .row, dl, .tile > .small, .box > .small, .stat .say, .failure i.mark { display: none; }
    h2, .tile .top strong { font-size: 13px; font-weight: 600; hyphens: auto; }
    .tile .number, .stat .number, .flow .number { font-size: clamp(14px, 17cqi, 22px); line-height: 1.25; }
    .tile .number small { display: block; }
    .box { hyphens: auto; }
    .flow .say, .message { font-size: 13px; }
    .failure .button { padding: 4px 10px; }
  }
  /* Two of twelve columns. */
  @container (max-width: 99px) {
    .box, ha-card.bubble .box { padding: 10px 6px; }
    /* The longest title, in one piece where the browser has no hyphens for it. */
    h2, .tile .top strong { font-size: clamp(10px, 13cqi, 12px); }
    .tile .number, .stat .number, .flow .number { font-size: 13px; }
    .tile .number small, .flow .say, .message p { font-size: 12px; }
  }
`;

/**
 * The page keeps a number and its unit on one line. A card can be so narrow
 * that both do not fit: there they may stand one below the other, which is
 * better than a break in the middle of either.
 */
export function letWrap(node) {
  if (node.nodeType === 3) {
    if (node.nodeValue.includes('\u00a0')) node.nodeValue = node.nodeValue.replaceAll('\u00a0', ' ');
    return;
  }
  for (const child of node.childNodes ?? []) letWrap(child);
}

/** Another place inside Home Assistant, without loading everything anew. */
function follow(path) {
  return (event) => {
    if (event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    history.pushState(null, '', path);
    window.dispatchEvent(new CustomEvent('location-changed', { detail: { replace: false } }));
  };
}

/** What the drawing code of the page asks its page for, as far as the boxes of a card need it. */
export function contextOf(card, feed, language) {
  const { hass } = card;
  const words = pageTextFor(language);
  const id = card._config.entry_id;
  const page = {
    hass,
    words,
    number: (value, digits) => numberIn(hass, value, digits),
    clock: (time) => clockIn(hass, time),
    info: feed.data.page,
    evening: feed.data.evening,
    card: { retry: () => card.retry() },
    // Null where the page is not in the sidebar: then nothing leads anywhere.
    address: (tab, area = null) => (hass.panels?.[PANEL] ? ['', PANEL, tab, area, id && encodeURIComponent(id)].filter((p) => p !== null && p !== undefined).join('/') : null),
    go: (path, textContent, focus, className = '') => {
      const link = html('a', { href: path, textContent, className });
      if (focus) link.dataset.focus = focus;
      link.addEventListener('click', follow(path));
      return link;
    },
  };
  return page;
}

/** What the card of the house knows as `insight`, as far as facades and the day need it. */
export function insightOf(hass, feed, now = Date.now()) {
  const { layout: plant, forecast } = feed.data;
  const cells = cellsOf(plant);
  const day = feed.data.day && now < feed.data.day.end ? feed.data.day : null;
  const { latitude, longitude } = hass.config ?? {};
  const placed = Number.isFinite(latitude) && Number.isFinite(longitude);
  const sun = day && placed ? sunDay(now, day.start, day.end, latitude, longitude) : null;
  const up = sun?.up ?? (!placed || isUp(now, latitude, longitude));
  const over = isOver({ day, sun, up, time: now });
  const state = (entity) => (entity ? numberOf(hass.states[entity]) : null);
  return {
    plant,
    cells,
    day,
    sun,
    outlook: forecast ? outlookOf(forecast) : null,
    // The day of yesterday is no answer about today.
    settled: Boolean(day) || Boolean(feed.errors.day),
    values: {
      time: now,
      up,
      over,
      delivered: deliveredOf(new Map(cells.map((c) => [c.key, energyOf(day, c.power)])), { day, up, over }),
      tomorrow: state(plant.forecast?.tomorrow),
      direct: new Map(plant.facades.map((f) => [f.id, f.irradiance ? state(f.irradiance) : undefined])),
    },
  };
}

/** The entities whose change is drawn at once. */
function watchedBy(show, plant) {
  if (!plant) return [];
  const forecast = Object.values(plant.forecast ?? {});
  if (show === 'day') return forecast.filter(Boolean);
  if (show === 'facades') return [...plant.facades.flatMap((f) => [f.shade, f.irradiance]), ...forecast].filter(Boolean);
  return [];
}

function build(card) {
  const root = card.shadowRoot ?? card.attachShadow({ mode: 'open' });
  const frame = html('ha-card', { className: card._config.look ?? 'home-assistant' });
  // Home Assistant fades a card into the colours of a new theme.
  frame.addEventListener('transitionend', (event) => {
    if (event.target === frame && event.propertyName === 'background-color') card._render();
  });
  const parts = {
    frame,
    stale: html('div', { className: 'stale', hidden: true, attributes: { role: 'status' } }),
    host: html('div'),
    since: html('p', { className: 'small muted since', hidden: true, attributes: { role: 'status' } }),
    chart: new DayChart('today'),
  };
  frame.append(parts.stale, html('div', { className: 'body' }, parts.host), parts.since);
  root.replaceChildren(html('style', { textContent: TILE_STYLE_SHEET }), frame);
  return parts;
}

/** A box that has only something to say: its title, and one sentence or what is coming. */
const said = (title, ...children) => html('section', { className: 'box message' }, html('h2', { textContent: title }), ...children);

/** What stands in the card: { key, build }, `key` saying when it has to be built anew. */
function contentOf(card, feed, page) {
  const { words } = page;
  const { hass } = card;
  const { show, name } = card._config;
  const kind = KINDS[show];
  const title = name ?? words(kind.title);
  const admin = Boolean(hass.user?.is_admin);
  const loading = () => ({ key: 'loading', build: () => [said(title, shapes(words, ['60%', '32px'], ['100%', '40px']))] });
  const failed = (error) => {
    const why = ['not_found', 'unknown_command'].includes(error?.code) ? words('missing')
      : hass.connected === false ? words('offline') : String(error?.message ?? error);
    return { key: ['failed', why], build: () => [said(title, failure(words, { what: words('tileNotShown'), why, retry: () => card.retry() }))] };
  };
  // One sentence about what to set; who may not set it is only told what is not there.
  const needs = (key, path = SETTINGS) => ({
    key: ['needs', key],
    build: () => [said(title,
      html('p', { textContent: words(admin ? key : `${key}Ask`) }),
      admin ? page.go(path, words('openSettings'), 'settings') : null)],
  });

  const { layout: plant } = feed.data;
  if (!plant) return feed.errors.layout ? failed(feed.errors.layout) : loading();

  if (kind.reads.includes('energy')) {
    const got = feed.data.energy;
    const answer = got?.answer;
    const fresh = answer?.set && got.day === new Intl.DateTimeFormat('en-CA', {
      timeZone: hass.config?.time_zone, year: 'numeric', month: '2-digit', day: '2-digit',
    }).format(Date.now()) && (show !== 'now' || Date.now() - got.time < STALE);
    const [met, sentence] = NEEDS[show];
    if (answer?.set && !met(answer.set)) return needs(sentence);
    if (!fresh) return feed.errors.energy ? failed(feed.errors.energy) : loading();
    const href = page.address(kind.tab);
    if (show === 'now') {
      const drawn = nowBox(page, answer);
      return { key: [drawn.data, href], build: () => [linked(page, drawn.draw(title), href, kind, title)] };
    }
    const found = tilesOf(page, answer).find((t) => t.key === (kind.tile ?? show));
    return tiled(page, { ...found, title }, href);
  }

  if (show === 'facades' && !plant.facades.length) return needs('needFacade');
  if (show === 'day' && !plant.surfaces.length) return needs('needSurface');
  if (feed.data.page === undefined && !feed.errors.page) return loading();
  page.insight = insightOf(hass, feed);
  if (show === 'facades') {
    if (!page.insight.settled) return loading();
    return tiled(page, { ...facadeTile(page), title }, page.address(kind.tab));
  }
  const href = page.address(kind.tab, isChosen(page) ? 'forecast' : null);
  return { day: { href, title } };
}

/** A tile: a link to its tab, or only a box where there is no page. */
function tiled(page, tile, href) {
  return {
    key: [tile, href],
    build: () => {
      if (href) return [tileLink({ ...page, address: () => href }, tile)];
      return [html('section', { className: 'box tile' }, ...tileContent(page, tile, false))];
    },
  };
}

/** Make the title of `box` the link to the tab. */
function linked(page, box, href, kind, title) {
  if (!href) return box;
  const head = box.firstChild;
  const link = page.go(href, '', 'tile-link');
  link.setAttribute('aria-label', page.words('opensTab', { title, tab: page.words(TABS[kind.tab]) }));
  link.append(html('span', { textContent: title }), icon('more'));
  head.textContent = '';
  head.replaceChildren(link);
  return box;
}

export function draw(card, feed, language) {
  card._built ??= build(card);
  const { frame, host, stale, since, chart } = card._built;
  const page = contextOf(card, feed, language);
  const { words } = page;
  // For the hyphens of a narrow card.
  frame.lang = language ?? '';
  card._watched = watchedBy(card._config.show, feed.data.layout);
  if (globalThis.getComputedStyle) {
    frame.classList.toggle('dark', isDark(getComputedStyle(frame).backgroundColor, card.hass.themes?.darkMode));
  }

  stale.hidden = !card.stale;
  keep(stale, card.stale ?? null, () => (card.stale
    ? [html('span', { textContent: words(card.stale) }), button({ text: words('reload'), run: () => freshenNow(feed.data.layout.frontend) })]
    : []));
  const lost = card.hass.connected === false && (card._lost ??= Date.now());
  since.hidden = !lost;
  since.textContent = lost ? words('offlineTitle', { time: page.clock(lost) }) : '';

  const content = contentOf(card, feed, page);
  if (content.day) {
    const { href, title } = content.day;
    fillDayBox(page, chart, host, title);
    const box = host.firstChild;
    if (box && !box.linked) {
      box.linked = true;
      linked(page, box, href, KINDS.day, title);
    }
  } else {
    keep(host, content.key, content.build);
  }
  for (const node of host.querySelectorAll?.('.number, .say') ?? []) letWrap(node);
}
