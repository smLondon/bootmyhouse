/**
 * Svelte action: hide the list's last items until the rest fit, and put
 * "+ n more" in its `li.more` (which the list positions itself).
 * Items are the list's `li.item` children. The first item always shows.
 * A list that wraps into columns (flex-flow: column wrap) overflows
 * sideways, which counts too.
 */
export function fit(ul: HTMLElement, _deps: unknown) {
  const run = () => {
    const items = Array.from(ul.querySelectorAll<HTMLElement>(':scope > li.item'));
    const more = ul.querySelector<HTMLElement>(':scope > li.more');
    const overflowing = () => ul.scrollHeight > ul.clientHeight + 1 || ul.scrollWidth > ul.clientWidth + 1;
    for (const li of items) li.style.display = '';
    if (more) more.style.display = 'none';
    if (!overflowing()) return;
    if (more) more.style.display = '';
    let hidden = 0;
    for (let i = items.length - 1; i > 0 && overflowing(); i--) {
      items[i].style.display = 'none';
      hidden++;
    }
    if (more) {
      more.textContent = `+ ${hidden} more`;
      if (!hidden) more.style.display = 'none'; // only the first item, and it's too long: nothing to count
    }
  };
  // Measure again whenever the layout settles or changes (fonts, photos, window size).
  const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(run);
  observer?.observe(ul);
  if (!observer) setTimeout(run, 1000);
  document.fonts?.ready.then(run);
  return { update: run, destroy: () => observer?.disconnect() };
}
