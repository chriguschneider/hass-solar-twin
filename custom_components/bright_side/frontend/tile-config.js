// The configuration of `custom:bright-side-tile-card`: one box of Today as a
// card for a dashboard. Pure.

export const TILE_TAG = 'bright-side-tile-card';
export const TILE_EDITOR_TAG = 'bright-side-tile-card-editor';

/**
 * What `show` can be: the tab of the page a tap leads to, the title of the box,
 * what it reads besides the plant, how high it is in a masonry view, and the
 * fewest rows of a section in which its title and its number are still there.
 */
export const KINDS = {
  now: { tab: 'energy', title: 'nowTitle', reads: ['energy'], size: 4, minRows: 3 },
  consumption: { tab: 'energy', title: 'consumptionTitle', reads: ['energy'], size: 3, minRows: 2 },
  sources: { tab: 'energy', title: 'shareTitle', reads: ['energy'], size: 3, minRows: 2, tile: 'share' },
  battery: { tab: 'energy', title: 'batteryTitle', reads: ['energy'], size: 3, minRows: 2 },
  facades: { tab: 'weather', title: 'facadesTitle', reads: ['page', 'forecast', 'day'], size: 4, minRows: 2 },
  money: { tab: 'energy', title: 'moneyTitle', reads: ['energy'], size: 3, minRows: 2 },
  day: { tab: 'solar', title: 'dayTitle', reads: ['page', 'day', 'evening'], size: 6, minRows: 3 },
};

const LOOKS = ['home-assistant', 'bubble'];

/** Refuse what cannot be drawn, with a message that helps. */
export function validateTileConfig(config) {
  const fail = (what) => {
    throw new Error(`${TILE_TAG}: ${what}`);
  };
  if (!config || typeof config !== 'object' || Array.isArray(config)) fail('no configuration');
  // A key without a value is what is left when somebody deletes what stood there.
  const given = Object.fromEntries(Object.entries(config).filter(([, value]) => value !== null && value !== ''));
  const kinds = Object.keys(KINDS).join(', ');
  if (given.show === undefined) fail(`"show" is missing, set it to one of: ${kinds}`);
  if (!Object.hasOwn(KINDS, given.show)) fail(`"show" must be one of: ${kinds}`);
  if (given.look !== undefined && !LOOKS.includes(given.look)) fail(`"look" must be one of: ${LOOKS.join(', ')}`);
  for (const key of ['name', 'entry_id']) {
    if (given[key] !== undefined && typeof given[key] !== 'string') fail(`"${key}" must be a text`);
  }
  return given;
}
