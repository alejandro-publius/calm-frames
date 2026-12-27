/** Signed numbers only. No media, network, or production key. */
import { verifyFlashMap } from '../../src/calmframes/flashMap';
import { DEFAULT_SETTINGS } from '../../src/calmframes/household';
import { lookupMap } from '../../src/calmframes/mapRegistry';
import { checkTitle, kidModeTitles } from '../../src/calmframes/titleStatus';
import {
  SCENE_KEY,
  SCENE_NOW,
  SCENE_SHA,
  sceneMap,
  signSceneMap,
} from './sceneHoldFixtures';

const source = sceneMap();
const options = {
  publicKeyBase64: SCENE_KEY,
  expectedSha256: SCENE_SHA,
  nowMs: SCENE_NOW,
};

// Deliberately disjoint findings make either omitted profile observable.
function fixture(name: string | undefined, index: number) {
  return signSceneMap({
    ...source,
    profile: { ...source.profile, name },
    segments: [source.segments[index]],
    summary: { hidden_ms: 2000 },
    scene_holds: undefined,
  });
}

const wcag = fixture('wcag', 0);
const broadcast = fixture('broadcast', 1);
const title = { id: 'fixture', title: 'Fixture', uri: 'fixture', sha256: SCENE_SHA };

it.each(['broadcast', 'extra-cautious'] as const)(
  'requires both signed profiles before listing a title under %s',
  (preset) => {
    const settings = { ...DEFAULT_SETTINGS, preset };
    const check = (first: string, second: string) =>
      checkTitle(
        { ...title, maps: { wcag: first, broadcast: second } },
        { ...options, settings },
      );
    const good = check(wcag, broadcast);
    expect(good.status).toBe('verified');
    expect(good.verifiedProfiles).toEqual(['wcag', 'broadcast']);
    expect(good.segments.map(segment => segment.startMs)).toEqual([5000, 15000]);

    // All these texts already passed authentication under the same key and hash.
    const wrong = [check(wcag, wcag), check(broadcast, broadcast), check(broadcast, wcag)];
    expect(kidModeTitles([good, ...wrong]).map(entry => entry.status)).toEqual([
      'verified',
    ]);
    for (const entry of wrong) {
      expect(entry).toMatchObject({
        status: 'failed',
        rejection: 'wrong-profile',
        segments: [],
      });
    }
    expect(wrong[0].verifiedProfiles).toEqual(['wcag']);
    expect(wrong[1].verifiedProfiles).toEqual([]);
  },
);

it.each([undefined, '', 'WCAG', 'unrecognized'])(
  'refuses a signed map with unsupported profile %s',
  (profile) => {
    expect(verifyFlashMap(fixture(profile, 0), options)).toMatchObject({
      ok: false,
      reason: 'wrong-profile',
    });
  },
);

it('checks the requested profile even when the registry lists the exact map', async () => {
  const registryUrl = 'https://example.invalid/index.json';
  const entry = {
    created_utc: source.created_utc,
    path: 'map.json',
    signature: JSON.parse(wcag).signature.value,
  };
  const registry = signSceneMap({
    version: 1,
    created_utc: source.created_utc,
    files: { [SCENE_SHA]: { maps: { wcag: entry, broadcast: entry } } },
  });
  const lookup = (profile: string) => lookupMap({
    ...options,
    registryUrl,
    profile,
    fetchText: async url => url === registryUrl ? registry : wcag,
  });
  expect(await lookup('wcag')).toMatchObject({ ok: true });
  expect(await lookup('broadcast')).toMatchObject({
    ok: false,
    reason: 'map-refused',
    mapRejection: 'wrong-profile',
  });
});
