<script lang="ts">
  import type { ScreenProps } from '..';
  import { clock, relativeAge } from '../../lib/clock.svelte';

  interface Item {
    title: string;
    summary: string;
    published: number | null;
    image: string | null;
    thumb: string | null;
  }
  interface Feed {
    title: string;
    items: Item[];
  }
  interface NewsData {
    feeds: Record<string, Feed>;
  }

  let { data, options }: ScreenProps<NewsData> = $props();

  // One feed (`feed: news`), or several side by side (`feeds: [news, sport]`).
  const ids = $derived<string[]>(options.feeds ?? [options.feed ?? 'news']);
  const feeds = $derived(ids.map((id) => data!.feeds[id]).filter((f): f is Feed => !!f && f.items.length > 0));
  const single = $derived(feeds.length <= 1);
  const shown = $derived(
    (single && feeds.length === 0 ? Object.values(data!.feeds).slice(0, 1) : feeds).map((feed) => {
      // Lead with the first story that has a picture.
      const hero = feed.items.find((i) => i.image) ?? feed.items[0];
      const count = options.count ?? (single ? 5 : 3);
      return { feed, hero, rest: feed.items.filter((i) => i !== hero).slice(0, count) };
    }),
  );
</script>

{#if shown.length && shown[0].hero}
  <div class="news" class:pair={!single}>
    {#each shown as { feed, hero, rest }}
      <div class="col">
        <article class="hero panel">
          {#if hero.image}<img src={hero.image} alt="" />{/if}
          <div class="shade"></div>
          <div class="copy">
            <div class="label">{feed.title}</div>
            <h1>{hero.title}</h1>
            {#if single}<p>{hero.summary}</p>{/if}
            {#if hero.published}<div class="age">{relativeAge(hero.published, clock.now)}</div>{/if}
          </div>
        </article>

        <ol class="list">
          {#each rest as item}
            <li class="panel">
              {#if item.thumb}<img src={item.thumb} alt="" />{:else}<div class="noimg"></div>{/if}
              <div>
                <h2>{item.title}</h2>
                {#if item.published}<div class="age">{relativeAge(item.published, clock.now)}</div>{/if}
              </div>
            </li>
          {/each}
        </ol>
      </div>
    {/each}
  </div>
{:else}
  <p class="label">No stories</p>
{/if}

<style>
  .news {
    height: 100%;
    display: grid;
    gap: 1.6rem;
  }
  /* One feed: the big story on the left, the list beside it. */
  .news:not(.pair) .col {
    display: grid;
    grid-template-columns: 1.45fr 1fr;
    gap: 1.6rem;
    min-height: 0;
  }
  /* Two feeds: a column each, the big story over its list. */
  .news.pair {
    grid-template-columns: 1fr 1fr;
  }
  .news.pair .col {
    display: grid;
    grid-template-rows: 1fr 1.1fr;
    gap: 1.2rem;
    min-height: 0;
  }
  .news.pair h1 {
    font-size: 2.4rem;
    margin-bottom: 0.4rem;
  }
  .news.pair .copy {
    padding: 1.8rem 2rem;
  }
  .news.pair h2 {
    font-size: 1.45rem;
  }
  .news.pair .list li {
    padding: 0.8rem;
  }
  .news.pair .list img,
  .news.pair .noimg {
    width: 9rem;
    height: 5.0625rem;
  }

  .hero {
    position: relative;
    overflow: hidden;
    display: flex;
    align-items: flex-end;
  }
  .hero img {
    position: absolute;
    top: 0; /* not inset: 0 (Chromium 87+; the TVs run 68 and 79) */
    right: 0;
    bottom: 0;
    left: 0;
    width: 100%;
    height: 100%;
    object-fit: cover;
  }
  .shade {
    position: absolute;
    top: 0; /* not inset: 0 (Chromium 87+; the TVs run 68 and 79) */
    right: 0;
    bottom: 0;
    left: 0;
    background: linear-gradient(to top, rgba(8, 11, 18, 0.96) 15%, rgba(8, 11, 18, 0.6) 45%, transparent 75%);
  }
  .copy {
    position: relative;
    padding: 2.4rem 2.8rem;
  }
  .copy .label {
    color: var(--ink-2);
  }
  h1 {
    font-size: 3.4rem;
    line-height: 1.12;
    font-weight: 700;
    letter-spacing: -0.01em;
    margin: 0.6rem 0 0.8rem;
  }
  .copy p {
    font-size: 1.7rem;
    line-height: 1.4;
    color: var(--ink-2);
    margin: 0;
    display: -webkit-box;
    -webkit-line-clamp: 3;
    line-clamp: 3;
    -webkit-box-orient: vertical;
    overflow: hidden;
  }

  .list {
    list-style: none;
    margin: 0;
    padding: 0;
    display: grid;
    grid-auto-rows: 1fr;
    gap: 1.2rem;
    min-height: 0;
  }
  .list li {
    display: flex;
    align-items: center;
    gap: 1.4rem;
    padding: 1rem;
    min-height: 0;
    overflow: hidden;
  }
  .list img,
  .noimg {
    width: 11rem;
    height: 6.1875rem; /* 16:9, without aspect-ratio (Chromium 88+; the TVs run 68 and 79) */
    object-fit: cover;
    border-radius: 0.6rem;
    flex: none;
    background: var(--bg-raised);
  }
  h2 {
    font-size: 1.6rem;
    font-weight: 600;
    line-height: 1.25;
    margin: 0 0 0.3rem;
    display: -webkit-box;
    -webkit-line-clamp: 2;
    line-clamp: 2;
    -webkit-box-orient: vertical;
    overflow: hidden;
  }
  .age {
    font-size: 1.2rem;
    color: var(--ink-3);
  }
  .copy .age {
    margin-top: 1rem;
  }
</style>
