// Keep the actual ESM dependencies in the test. The SVG rendering mock skips them.
test('Jest transforms the installed SVG selector dependencies', () => {
  expect(typeof jest.requireActual('css-select').default).toBe('function');
  const selectShapes = require('../../tools/svg_selector_fixture');
  expect(selectShapes().ordered).toEqual(['bow', 'lens', 'sign']);
});
