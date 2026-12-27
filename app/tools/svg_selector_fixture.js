// Run the default selector on the same small XML tree in Node, Jest and Metro.
const { Element } = require('domhandler');
const { appendChild } = require('domutils');
const { compile, selectAll, selectOne } = require('css-select');
const { parse, stringify } = require('css-what');

module.exports = function selectShapes() {
  const root = new Element('svg', {});
  const group = new Element('g', { id: 'scene' });
  const path = new Element('path', { id: 'bow', class: 'sea', role: 'mark' });
  appendChild(root, group);
  appendChild(group, path);
  appendChild(group, new Element('circle', { id: 'lens', class: 'sea' }));
  appendChild(root, new Element('rect', { id: 'sign' }));

  const opts = { xmlMode: true };
  const ids = query => selectAll(query, root, opts).map(node => node.attribs.id);
  return {
    ordered: ids('g > .sea, #bow, g + rect'),
    adjacent: ids('path[role="MARK" i] + circle'),
    nested: ids('g:has(> path.sea)'),
    caseSensitive: ids('PATH'),
    roundTrip: ids(stringify(parse('g > :nth-child(2)'))),
    first: selectOne('.sea', root, opts).attribs.id,
    matches: compile('path:not(.light)', opts)(path),
  };
};
