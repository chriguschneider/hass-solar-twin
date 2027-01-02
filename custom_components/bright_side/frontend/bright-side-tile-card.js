// `custom:bright-side-tile-card`: one box of the tab Today as a card for a
// dashboard. It is loaded with the card on every dashboard, so it is small: how
// a box is drawn (tile-view.js) is fetched when the first one is shown.

import { languageOf } from './format.js';
import { freshen, watchHands } from './fresh.js';
import { KINDS, TILE_EDITOR_TAG, TILE_TAG, validateTileConfig } from './tile-config.js';
import { feedFor } from './tile-feed.js';

// The address of the page; it is there while the sidebar has it.
export const PAGE_PANEL = 'bright-side';

// The drawing, once it is there.
let view = null;
export const loadView = async () => (view ??= await import('./tile-view.js'));

const Base = globalThis.HTMLElement ?? class {};

export class BrightSideTileCard extends Base {
  // Set by Home Assistant while the dashboard around it is being edited.
  preview = false;
  stale = null;
  _feed = null;

  static getStubConfig() {
    return { show: 'now' };
  }

  static async getConfigElement() {
    await import('./bright-side-tile-card-editor.js');
    return document.createElement(TILE_EDITOR_TAG);
  }

  setConfig(config) {
    this._config = validateTileConfig(config);
    this._built = null;
    this._leave();
    this._join();
  }

  set hass(hass) {
    const before = this._hass;
    this._hass = hass;
    if (this._feed) this._feed.hass = hass;
    if (!before) return void this._join();
    if (hass.connected !== false) this._lost = null;
    else this._lost ??= Date.now();
    // Called on every state change in the house.
    const structure = before.locale !== hass.locale || before.language !== hass.language
      || Boolean(before.panels?.[PAGE_PANEL]) !== Boolean(hass.panels?.[PAGE_PANEL]) || before.user?.is_admin !== hass.user?.is_admin;
    if (structure) this._built = null;
    if (structure || before.connected !== hass.connected || this._watched?.some((id) => before.states[id] !== hass.states[id])) this._render();
    // The colours of a new theme are there only after this.
    else if (before.themes !== hass.themes) requestAnimationFrame(() => this._render());
  }

  get hass() {
    return this._hass;
  }

  connectedCallback() {
    watchHands();
    this._join();
  }

  disconnectedCallback() {
    this._leave();
  }

  getCardSize() {
    return KINDS[this._config?.show]?.size ?? 3;
  }

  getGridOptions() {
    // In fewer than three columns the words of the titles do not fit.
    return { columns: this._config?.show === 'day' ? 12 : 6, min_columns: 3, min_rows: KINDS[this._config?.show]?.minRows ?? 2 };
  }

  /** What is asked for this card, besides the plant. */
  get reads() {
    return KINDS[this._config.show].reads;
  }

  /** Read anew because somebody asks for it. */
  retry() {
    return this._feed?.reread();
  }

  /** Something that was asked for has come, or not. */
  fed() {
    const served = this._feed.data.layout?.frontend;
    if (this.isConnected) {
      const said = freshen(served, { busy: this.preview });
      this.stale = said && { updated: 'staleUpdated', stuck: 'staleStuck' }[said];
    }
    this._render();
  }

  _join() {
    if (this._feed || !this._config || !this._hass || !this.isConnected) return;
    this._feed = feedFor(this._hass, this._config.entry_id);
    this._feed.join(this);
    this._render();
    if (!view) {
      loadView().then(() => this._render(), (error) => console.warn(`${TILE_TAG}: not loaded`, error));
    }
  }

  _leave() {
    this._feed?.leave(this);
    this._feed = null;
  }

  _render() {
    if (!view || !this._feed) return;
    view.draw(this, this._feed, languageOf(this._hass));
  }
}

/** Define the element and offer it in the picker, once per window. */
export function registerTileCard() {
  if (!globalThis.customElements || globalThis.customElements.get(TILE_TAG)) return;
  globalThis.customElements.define(TILE_TAG, BrightSideTileCard);
  globalThis.customCards = globalThis.customCards || [];
  globalThis.customCards.push({
    type: TILE_TAG,
    name: 'Bright Side tile',
    description: 'One box of the Bright Side page: power now, consumption, sources, battery, facades, money or the day.',
    preview: true,
    documentationURL: 'https://github.com/chriguschneider/hass-bright-side#single-boxes',
  });
}
