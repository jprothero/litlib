# Auto-exported by litlib from litlib.core._indent_js — do not edit by hand

from __future__ import annotations

import json

def _indent_js(pairs: list[list[str]]) -> str:
    """The JavaScript that indents open frames in a SolveIt page. `pairs` holds the element ids of each frame's `↳` and `↰`. Everything from one to the other moves 32px to the right, and as much again for every frame it is nested in."""
    js = '''
const state = window.litlibIndent = window.litlibIndent || {};
state.pairs = PAIRS;
const rowOf = (el) => {
  while (el && el.parentElement !== state.list) el = el.parentElement;
  return el;
};
const draw = () => {
  const found = state.pairs
    .map((ids) => ids.map((id) => document.getElementById(id)))
    .filter(([open, close]) => open && close && open.compareDocumentPosition(close) & Node.DOCUMENT_POSITION_FOLLOWING);
  if (found.length) {
    const [open, close] = found[0];
    let list = open.parentElement;
    while (!list.contains(close)) list = list.parentElement;
    if (list !== state.list) {
      state.observer?.disconnect();
      state.list = list;
      state.observer = new MutationObserver(draw);
      state.observer.observe(list, {childList: true});
    }
  }
  if (!state.list) return 0;
  const opens = found.map(([open]) => rowOf(open)), closes = found.map(([, close]) => rowOf(close));
  let depth = 0;
  for (const row of state.list.children) {
    depth += opens.filter((r) => r === row).length;
    if ((row.dataset.litlibDepth || '0') !== String(depth) || (depth && !row.style.marginLeft)) {
      row.style.marginLeft = row.style.width = '';
      delete row.dataset.litlibDepth;
      if (depth) {
        const by = 32 * depth, right = row.getBoundingClientRect().right;
        row.style.marginLeft = ((parseFloat(getComputedStyle(row).marginLeft) || 0) + by) + 'px';
        if (row.getBoundingClientRect().right > right + 1) row.style.width = 'calc(100% - ' + by + 'px)';
        row.dataset.litlibDepth = depth;
      }
    }
    depth -= closes.filter((r) => r === row).length;
  }
  if (!state.pairs.length) {
    state.observer?.disconnect();
    state.list = state.observer = null;
  }
  return found.length;
};
let tries = 45;
const go = () => {
  if (draw() < state.pairs.length && tries-- > 0) requestAnimationFrame(go);
};
go();
'''.replace('PAIRS', json.dumps(pairs))
    return js

__all__ = ['_indent_js']
