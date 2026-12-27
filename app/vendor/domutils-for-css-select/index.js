'use strict';

// css-select 5 uses DomUtils as its default adapter. Version 4 no longer
// re-exports the DOM model's guards. Use the same domhandler as the selector.
const { isTag, isCDATA, isText, isComment, isDocument, hasChildren } = require('domhandler');

module.exports = {
  ...require('domutils-modern'),
  isTag,
  isCDATA,
  isText,
  isComment,
  isDocument,
  hasChildren,
  findOneChild: (test, nodes) => nodes.find(test),
};
