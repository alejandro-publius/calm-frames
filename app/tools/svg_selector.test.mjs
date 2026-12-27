/** Host and Metro checks for the Amazon SVG selector. No network or rendering. */
import assert from 'node:assert/strict';
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { join } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';
import selectShapes from './svg_selector_fixture.js';

const app = fileURLToPath(new URL('../', import.meta.url));
const require = createRequire(import.meta.url);
const svg = createRequire(require.resolve('@amazon-devices/react-native-svg/lib/commonjs/css.js'));
const selector = createRequire(svg.resolve('css-select'));
const expected = {
  ordered: ['bow', 'lens', 'sign'],
  adjacent: ['lens'],
  nested: ['scene'],
  caseSensitive: [],
  roundTrip: ['lens'],
  first: 'bow',
  matches: true,
};

test('the SDK selector uses the local adapter and the audited registry utilities', () => {
  const lock = require('../package-lock.json').packages;
  const upstream = lock['node_modules/domutils-modern'];
  assert.equal(upstream.name, 'domutils');
  assert.equal(upstream.version, '4.1.2');
  assert.match(upstream.integrity, /^sha512-/);
  assert.equal(lock['node_modules/css-what'].version, '8.1.0');
  assert.equal(selector.resolve('css-what'), require.resolve('css-what'));
  assert.equal(svg.resolve('css-select'), require.resolve('css-select'));
  assert.equal(selector.resolve('domutils'), join(app, 'vendor/domutils-for-css-select/index.js'));
  const utils = selector('domutils');
  assert.equal(utils.getChildren, require('domutils-modern').getChildren);
  for (const guard of ['isTag', 'isText', 'isCDATA', 'isComment', 'isDocument', 'hasChildren']) {
    assert.equal(typeof utils[guard], 'function');
    assert.equal(utils[guard], selector('domhandler')[guard]);
  }
  assert.equal(utils.findOneChild((_, index) => index === 1, ['bow', 'lens']), 'lens');
  assert.equal(utils.findOneChild(() => false, []), undefined);
  assert.deepEqual(selectShapes(), expected);
});

test('installed SVG XML parser and custom selector apply styles to the right shapes', t => {
  // Only the native tag table and the network helper need replacements.
  for (const [name, exports] of [['./xmlTags', { tags: {} }], ['./utils/fetchData', {}]]) {
    const id = svg.resolve(name);
    const original = require.cache[id];
    require.cache[id] = { id, loaded: true, exports };
    t.after(() => {
      if (original) require.cache[id] = original;
      else delete require.cache[id];
    });
  }
  const { parse } = svg('./xml');
  const { inlineStyles } = svg('./css');
  let styles;
  parse('<svg><style>g .sea{fill:teal}g > #bow{stroke:gold}' +
    'path[role="mark"]{opacity:0.5}g + rect{fill:red}</style>' +
    '<g><path id="bow" class="sea" role="mark"/><circle class="sea"/><rect/></g><rect/></svg>',
  root => {
    inlineStyles(root);
    const [, group, sibling] = root.children;
    styles = [...group.children, sibling].map(node => node.style || {});
    return root;
  });
  assert.deepEqual(styles, [
    { stroke: 'gold', opacity: '0.5', fill: 'teal' }, { fill: 'teal' }, {}, { fill: 'red' },
  ]);
});

test('Kepler Metro runs the real selector and its default adapter', { timeout: 90000 }, async t => {
  const Metro = require('metro');
  mkdirSync(join(app, '.logs'), { recursive: true });
  const dir = mkdtempSync(join(app, '.logs/selector-metro-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const entry = join(dir, 'entry.js');
  writeFileSync(entry, "global.__SHAPES__ = require('../../tools/svg_selector_fixture')();");
  const config = await Metro.loadConfig({ config: join(app, 'metro.config.js'), cwd: app }, { maxWorkers: 1 });
  const { code } = await Metro.runBuild(config, {
    entry, platform: 'kepler', dev: false, minify: false, sourceMap: false,
  });
  const context = { console, setTimeout, clearTimeout, performance };
  context.global = context;
  vm.runInNewContext(code, context, { timeout: 5000 });
  assert.deepEqual(JSON.parse(JSON.stringify(context.__SHAPES__)), expected);
});
