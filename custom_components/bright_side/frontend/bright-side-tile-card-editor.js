// The visual editor of the tile card: what it shows, and how it looks.

import { AREA_STYLE, areaPart } from './areas.js';
import { languageOf } from './format.js';
import { icon } from './icons.js';
import { button, LOOK } from './look.js';
import { pageTextFor } from './page-text.js';
import { html } from './picture.js';
import { KINDS, TILE_EDITOR_TAG, validateTileConfig } from './tile-config.js';

const HELP = 'https://github.com/chriguschneider/hass-bright-side#single-boxes';
// The areas in the order all cards of this family have: [name, icon, fields].
const AREAS = [['What', 'house', ['show', 'entry_id']], ['Look', 'look', ['name', 'look']]];
const LABELS = { show: 'tileShow', entry_id: 'tilePlant', name: 'tileName', look: 'tileLook' };

const STYLE = `
  :host { display: block; color: var(--primary-text-color); font-size: 15px; line-height: 1.4;
    --bs-soft: rgba(127, 127, 127, 0.15); --bs-soft-strong: rgba(127, 127, 127, 0.25);
    --bs-act: var(--primary-color); --bs-on-act: var(--text-primary-color, #fff); --bs-act-text: var(--primary-color); --bs-danger: #c62828; }
  ${LOOK}
  [hidden] { display: none !important; }
  strong { font-weight: 600; }
${AREA_STYLE}
`;

const Base = globalThis.HTMLElement ?? class {};

export class BrightSideTileCardEditor extends Base {
  // The loaded plants, [] until they are known.
  plants = [];
  createForm = () => document.createElement('ha-form');

  setConfig(config) {
    this._config = validateTileConfig(config);
    this._render();
  }

  set hass(hass) {
    const first = !this._hass;
    const language = !first && languageOf(this._hass) !== languageOf(hass);
    this._hass = hass;
    if (language) this._parts = null;
    if (first) this._readPlants();
    if (first || language) this._render();
    else for (const part of Object.values(this._parts ?? {})) part.form.hass = hass;
  }

  async _readPlants() {
    try {
      this.plants = await this._hass.callWS({ type: 'config_entries/get', domain: 'bright_side' });
      this._render();
    } catch (error) {
      // Then no plant can be chosen here, and one that is set stays.
      console.warn(`${TILE_EDITOR_TAG}: no plants`, error);
    }
  }

  /** The fields of an area; the plant only where there is more than one to choose from. */
  _schema(fields) {
    const words = this._words;
    const select = (options) => ({ select: { mode: 'dropdown', options } });
    const selectors = {
      show: select(Object.entries(KINDS).map(([value, { title }]) => ({ value, label: words(title) }))),
      entry_id: { config_entry: { integration: 'bright_side' } },
      name: { text: {} },
      look: select([{ value: 'home-assistant', label: words('lookHomeAssistant') }, { value: 'bubble', label: words('lookBubble') }]),
    };
    // Always one of them is in force, so there is nothing to clear.
    const required = (name) => name === 'show' || name === 'look';
    return fields.filter((name) => name !== 'entry_id' || this.plants.length > 1)
      .map((name) => ({ name, selector: selectors[name], ...(required(name) ? { required: true } : {}) }));
  }

  _build() {
    const words = (this._words = pageTextFor(languageOf(this._hass)));
    const root = this.shadowRoot ?? this.attachShadow({ mode: 'open' });
    this._parts = Object.fromEntries(AREAS.map(([name, symbol]) => {
      const form = this.createForm();
      form.computeLabel = (field) => words(LABELS[field.name]);
      form.addEventListener('value-changed', (event) => {
        event.stopPropagation();
        this._change(event.detail.value);
      });
      return [name, { form, ...areaPart({ name, symbol, title: words(`area${name}`), open: name === 'What', children: [form] }) }];
    }));
    const reset = button({
      text: words('resetCard'), className: 'plain',
      sure: { question: words('resetAsk'), text: words('tileResetThen'), no: words('resetNo'), yes: words('resetYes') },
      run: () => {
        const { name, look, entry_id: plant, ...rest } = this._config;
        this._save(rest);
      },
    });
    root.replaceChildren(html('style', { textContent: STYLE }), ...Object.values(this._parts).map((part) => part.root),
      html('div', { className: 'buttons foot' },
        html('a', { className: 'button plain', href: HELP, target: '_blank', rel: 'noreferrer' }, icon('help'), html('span', { textContent: words('help') })),
        reset));
  }

  _render() {
    if (!this._config || !this._hass) return;
    if (!this._parts) this._build();
    const words = this._words;
    const { show, name, look, entry_id: plant } = this._config;
    const data = { show, entry_id: plant, name: name ?? '', look: look ?? 'home-assistant' };
    for (const [area, , fields] of AREAS) {
      const { form, said } = this._parts[area];
      form.hass = this._hass;
      const schema = this._schema(fields);
      if (JSON.stringify(schema) !== JSON.stringify(form.schema)) form.schema = schema;
      form.data = Object.fromEntries(schema.map((field) => [field.name, data[field.name]]));
      if (area === 'What') {
        const chosen = this.plants.find((p) => p.entry_id === plant)?.title ?? words(plant ? 'tileSayOther' : 'tileSayFirst');
        said.textContent = [words(KINDS[show].title), this.plants.length > 1 ? chosen : null].filter(Boolean).join(', ');
      } else {
        said.textContent = [words(data.look === 'bubble' ? 'lookBubble' : 'lookHomeAssistant'),
          name ? words('sayTitle', { value: name }) : words('sayNoTitle')].join(', ');
      }
    }
  }

  /** What one of the forms says; what is as a new card has it is not written. */
  _change(values) {
    const config = { ...this._config, ...values };
    for (const key of ['name', 'entry_id']) if (!config[key]) delete config[key];
    if (config.look === 'home-assistant') delete config.look;
    // A choice that was taken back is no change.
    if (!config.show) return;
    this._save(config);
  }

  _save(config) {
    this._config = config;
    this._render();
    this.dispatchEvent(new CustomEvent('config-changed', { bubbles: true, composed: true, detail: { config } }));
  }
}

if (globalThis.customElements && !globalThis.customElements.get(TILE_EDITOR_TAG)) {
  globalThis.customElements.define(TILE_EDITOR_TAG, BrightSideTileCardEditor);
}
