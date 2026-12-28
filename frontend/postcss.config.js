/**
 * Old TV browsers (Chromium before 84, e.g. LG webOS 5 and 6) ignore `gap`
 * on flex layouts, so everything runs together. For each flex rule with a
 * gap, this adds a fallback rule spacing the children with margins instead.
 * It only applies under html.no-flex-gap, which index.html sets after testing
 * the browser, so current browsers are unaffected.
 */
const ICONS = ['svg', 'img', 'span.dot', 'span.sw'];
const flexGapFallback = {
  postcssPlugin: 'flex-gap-fallback',
  Rule(rule) {
    if (rule.flexGapDone || rule.parent?.type === 'atrule' && /keyframes/.test(rule.parent.name)) return;
    const decl = {};
    rule.each((d) => {
      if (d.type === 'decl') decl[d.prop] = d.value;
    });
    if (!/flex/.test(decl.display ?? '')) return;
    const [rowGap, colGap] = (decl.gap ?? '').split(/\s+(?![^(]*\))/);
    const column = /^column/.test(decl['flex-direction'] ?? '');
    // Spacing along the main axis: between rows in a column, between items in a row.
    const space = column ? (decl['row-gap'] ?? rowGap) : (decl['column-gap'] ?? colGap ?? rowGap);
    if (!space || /^0(\w+)?$/.test(space)) return;

    const file = rule.source?.input?.file ?? '';
    // Svelte styles pass through twice: before compiling (handled here, with
    // :global so Svelte keeps the rule) and again once compiled (skipped).
    if (file.includes('?svelte')) return;
    const svelte = file.includes('.svelte');
    const selector = rule.selectors
      .map((s) =>
        svelte
          // Icons, dots and crests too: one followed by plain text is the "last" element.
          ? `:global(html.no-flex-gap) ${s} > :global(*:not(:last-child)), ${ICONS.map((i) => `:global(html.no-flex-gap) ${s} > :global(${i})`).join(', ')}`
          : `html.no-flex-gap ${s} > *:not(:last-child), ${ICONS.map((i) => `html.no-flex-gap ${s} > ${i}`).join(', ')}`,
      )
      .join(',\n');
    const fallback = rule.clone({ selector, nodes: [] });
    // After each child rather than before, so an icon followed by text is spaced too.
    fallback.append({ prop: column ? 'margin-bottom' : 'margin-right', value: space });
    fallback.flexGapDone = true;
    rule.after(fallback);
  },
};

/**
 * Svelte scopes nested selectors with :where(.svelte-abc), which browsers
 * before Chromium 88 (LG webOS up to 22) don't understand, so they drop those
 * rules entirely. This adds a copy of each such rule with plain classes,
 * applied only under html.no-where (set by index.html on those browsers).
 */
const whereFallback = {
  postcssPlugin: 'where-fallback',
  Rule(rule) {
    const file = rule.source?.input?.file ?? '';
    if (rule.whereDone || !file.includes('?svelte') || !rule.selector.includes(':where(')) return;
    const selector = rule.selectors
      .map((s) => s.replace(/:where\((\.svelte-[\w-]+)\)/g, '$1'))
      .map((s) => (s.startsWith('html.') ? s.replace(/^html/, 'html.no-where') : `html.no-where ${s}`))
      .join(',\n');
    const copy = rule.clone({ selector });
    copy.whereDone = true;
    rule.after(copy);
  },
};

/**
 * Safari 10 (the kiosk iPad 4, iOS 10.3) has grid but only knows its spacing by
 * the old names (grid-gap), and has no place-items. This puts the older
 * equivalents before each; browsers that know the new ones use those. (It has no
 * place-content either, but the build folds that back, so use align-content.)
 * (The build keeps both only because vite.config.ts's cssTarget names ios10.3.)
 */
const OLD_NAMES = {
  gap: ['grid-gap'],
  'row-gap': ['grid-row-gap'],
  'column-gap': ['grid-column-gap'],
  'place-items': ['align-items', 'justify-items'],
};
const gridFallback = {
  postcssPlugin: 'grid-fallback',
  Declaration(d) {
    const names = OLD_NAMES[d.prop];
    if (!names || d.gridDone) return;
    d.gridDone = true;
    if (d.prev()?.prop === names[names.length - 1]) return; // Svelte styles pass through twice
    const values = d.value.split(/\s+(?![^(]*\))/);
    names.forEach((prop, i) => d.before({ prop, value: names.length > 1 ? (values[i] ?? values[0]) : d.value }));
  },
};

export default { plugins: [flexGapFallback, whereFallback, gridFallback] };
