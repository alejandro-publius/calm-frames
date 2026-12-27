# DOM utilities for the SVG selector

Amazon React Native SVG uses `css-select@5.2.2`. This selector still accepts
Amazon's custom adapter and uses `domutils.isTag` in its own default adapter.
The current utilities no longer export the tag guard. Replacing the library
alone can give a clean audit and a selector that throws on a simple path.

The app scopes this local package to that version of `css-select`. It delegates
to the registry release `domutils@4.1.2` under the alias `domutils-modern`. The
peer `domhandler@5.0.3` supplies the same six guards used by the older selector.
`findOneChild` uses the original array search semantics. No parser is copied.
The lockfile and CycloneDX inventory keep separate names for the local package
and its upstream dependency.

From `app/`, run `node --test tools/svg_selector.test.mjs` on the SDK's
Node 22.14 or later, then `npx jest --coverage=false selectorCompatibility`.
The checks cover host resolution, SVG style application and a Kepler Metro
bundle. They do not run a device. Review the actual shipped modules and
include applicable upstream license notices when packaging. Remove this
adapter when the SDK's selector supports the current libraries directly.
