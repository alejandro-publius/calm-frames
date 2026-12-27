/** Host package resolution and normal version checks. No native code or player. */
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { join } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

const app = fileURLToPath(new URL('../', import.meta.url));
const consumer = name => createRequire(join(app, 'node_modules', name, 'package.json'));
const cli = consumer('@amazon-devices/kepler-cli-platform');
const reanimated = consumer('@amazon-devices/react-native-reanimated');
const worklets = consumer('@amazon-devices/react-native-worklets');
const extractor = consumer('@microsoft/api-extractor');
const rushstack = consumer('@rushstack/node-core-library');

test('five consumers resolve the reviewed SemVer while Babel retains its own major', () => {
  for (const load of [cli, reanimated, worklets, extractor, rushstack]) {
    assert.equal(load('semver/package.json').version, '7.8.6', load('./package.json').name);
  }
  assert.match(consumer('@babel/core')('semver/package.json').version, /^6\./);
});

test('Kepler resolves the app range, orders partial versions and rejects unsupported bundles', () => {
  const config = cli('./dist/common/rnVersionConfig.js');
  const range = createRequire(import.meta.url)('../package.json').dependencies['@amazon-devices/react-native-kepler'];
  assert.deepEqual(config.resolveHermesVersionsFromKeplerRange(range), ['0.83']);
  assert.deepEqual(config.sortRNVersions(['0.83', '0.9', '0.72']), ['0.9', '0.72', '0.83']);
  assert.throws(() => config.resolveHermesVersionsFromKeplerRange('^1.0.0'), /No system bundle/);
  assert.equal(cli('./dist/common/bundleUtils.js').BundleUtils.validateRnCLIVersion(app), true);
});

test('Reanimated checks the installed Worklets version against its compatibility table', () => {
  const validate = reanimated('./scripts/validate-worklets-version.js');
  assert.equal(validate(reanimated('./package.json').version).ok, true);
  assert.equal(validate('4.1.0').ok, false);
});

test('API Extractor uses the highest minimum TypeScript version for TSDoc metadata', () => {
  const { PackageMetadataManager } = extractor('./lib/analyzer/PackageMetadataManager.js');
  const { PackageJsonLookup } = rushstack('./lib/index.js');
  const pkg = new PackageJsonLookup().tryLoadNodePackageJsonFor(join(app, 'package.json'));
  assert.equal(pkg.name, 'calm-frames-app');
  const path = PackageMetadataManager.resolveTsdocMetadataPath(app, {
    typesVersions: { '^5.0.0': { '.': ['ts5/index.d.ts'] }, '>=4.9.0': { '*': ['ts4/*'] } },
  });
  assert.equal(path, join(app, 'ts5', 'tsdoc-metadata.json'));
});
