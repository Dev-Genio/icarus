import React, { useEffect, useId, useMemo, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { geoDistance } from 'd3-geo';
import EventMap, { tone } from './globe';
import Icon from './icons';
import LaunchAlert from './launch-alert';
import { Language, LANGUAGES, initialLanguage, useDisplayLanguage, useLanguage } from './language';
import { CookieNotice, PrivacyPolicy, useCookieSettings } from './privacy';
import './styles.css';

const PERSON = {
  affected_participant: 'Affected participants',
  industry_professional: 'Industry professionals',
  journalist: 'Journalists',
  public_official: 'Public officials',
  researcher: 'Researchers',
  member_of_public: 'Members of the public',
  unknown: 'Unknown role',
};
const PLATFORM = {
  bluesky: 'Bluesky', hacker_news: 'Hacker News', lemmy: 'Lemmy / Beehaw', piefed: 'PieFed',
  mastodon: 'Mastodon', lobsters: 'Lobsters', bogleheads: 'Bogleheads', discourse: 'Discourse forums', reddit: 'Reddit', x: 'X',
};
const SIMULATED = 'simulated';
const SENTIMENTS = ['positive', 'neutral', 'negative'];
const TIME_RANGES = [['6', 'Last 6 hours'], ['24', 'Last 24 hours'], ['72', 'Last 3 days'], ['168', 'Last 7 days']];
const RANGE_LABELS = Object.fromEntries(TIME_RANGES);
const EMPTY_EVENTS = [];
const POLL_INTERVAL = 10_000;
const REQUEST_TTL = 20_000;
const eventPath = id => `/events/${encodeURIComponent(id)}`;
const routeEvent = () => window.location.pathname.match(/^\/events\/([a-z0-9-]{1,80})\/?$/)?.[1] || null;
const number = new Intl.NumberFormat();
const capitalize = value => value[0].toUpperCase() + value.slice(1);
const postDate = value => new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeZone: 'UTC' }).format(new Date(value));
const time = value => new Intl.DateTimeFormat(undefined, { hour: '2-digit', minute: '2-digit' }).format(new Date(value));
const hasMapLocation = event => Number.isFinite(event.lat) && Number.isFinite(event.lon);
const isMappable = event => event.total > 0 && hasMapLocation(event);
const topicsFor = event => event.topics ?? [event.category];

function coverageCenter(events) {
  const points = events.map(event => [event.lon, event.lat]);
  const candidates = [...new Map(points.map(point => [point.join(','), point])).values()];
  let center;
  let coverage = -1;
  for (const candidate of candidates) {
    const visible = points.filter(point => geoDistance(candidate, point) < Math.PI / 2 - .12).length;
    if (visible > coverage) {
      center = candidate;
      coverage = visible;
    }
  }
  return center ? { lon: center[0], lat: center[1] } : null;
}

function percentages(counts, total, keys = SENTIMENTS) {
  if (!total) return {};
  const shares = keys.map(key => ({ key, exact: 100 * counts[key] / total }));
  const rounded = Object.fromEntries(shares.map(({ key, exact }) => [key, Math.floor(exact)]));
  const remainder = 100 - Object.values(rounded).reduce((sum, value) => sum + value, 0);
  shares.sort((a, b) => (b.exact - rounded[b.key]) - (a.exact - rounded[a.key]));
  for (const { key } of shares.slice(0, remainder)) rounded[key] += 1;
  return rounded;
}

function external(url) {
  try {
    const parsed = new URL(url);
    return ['https:', 'http:'].includes(parsed.protocol) ? parsed.href : null;
  } catch {
    return null;
  }
}

async function get(path, signal) {
  const response = await fetch(path, { signal, cache: 'no-store' });
  if (!response.ok) throw new Error('The dashboard API could not be reached.');
  return response.json();
}

function usePoll(path, revision) {
  const [result, setResult] = useState({ path: null, revision: null, data: null, error: false });
  useEffect(() => {
    if (!path) return undefined;
    let active = true;
    let timer;
    let controller;
    async function poll() {
      const started = performance.now();
      controller = new AbortController();
      const expiration = setTimeout(() => controller.abort(), REQUEST_TTL);
      try {
        const data = await get(path, controller.signal);
        if (active) setResult({ path, revision, data, error: false });
      } catch {
        if (active) setResult(previous => ({
          path, revision, data: previous.path === path ? previous.data : null, error: true,
        }));
      } finally {
        clearTimeout(expiration);
        if (active) timer = setTimeout(poll, Math.max(0, POLL_INTERVAL - (performance.now() - started)));
      }
    }
    poll();
    return () => {
      active = false;
      clearTimeout(timer);
      controller?.abort();
    };
  }, [path, revision]);
  return result.path === path && path
    ? { ...result, loading: result.revision !== revision }
    : { data: null, error: false, loading: Boolean(path) };
}

function Filter({ icon, label, value, onChange, options, analytics }) {
  const { t } = useLanguage();
  return <label className="filter">
    {icon && <Icon name={icon} size={17}/>}<span className="visually-hidden">{t(label)}</span>
    <select aria-label={t(label)} data-analytics={analytics} value={value} onChange={e => onChange(e.target.value)}>
      {options.map(([key, text]) => <option key={key} value={key}>{t(text)}</option>)}
    </select>
  </label>;
}

function HorizontalScroll({as: View = 'div', className, railClass = '', label, children}) {
  const {t} = useLanguage();
  const rail = useRef(null);
  const viewport = useRef(null);
  const id = useId();
  const [edges, setEdges] = useState({overflow: false, left: false, right: false});

  useEffect(() => {
    const element = viewport.current;
    function measure() {
      const overflow = element.scrollWidth > rail.current.clientWidth + 1;
      const left = overflow && element.scrollLeft > 1;
      const right = overflow && element.scrollWidth - element.clientWidth - element.scrollLeft > 1;
      setEdges(previous => previous.overflow === overflow && previous.left === left && previous.right === right
        ? previous : {overflow, left, right});
    }
    const observer = new ResizeObserver(measure);
    observer.observe(rail.current);
    observer.observe(element);
    for (const child of element.children) observer.observe(child);
    element.addEventListener('scroll', measure, {passive: true});
    measure();
    return () => {
      observer.disconnect();
      element.removeEventListener('scroll', measure);
    };
  }, [children]);

  function move(direction) {
    const element = viewport.current;
    element.scrollBy({left: direction * Math.max(80, element.clientWidth * .72),
      behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth'});
  }

  return <div ref={rail} className={`scroll-rail ${railClass} ${edges.overflow ? 'has-scroll' : ''}`}>
    {edges.overflow && <button type="button" className="scroll-arrow scroll-arrow-left" aria-label={t('Scroll left')}
      aria-controls={id} disabled={!edges.left} onClick={() => move(-1)}><Icon name="chevron" size={17}/></button>}
    <View ref={viewport} id={id} className={`scroll-viewport ${className}`} aria-label={label}>{children}</View>
    {edges.overflow && <button type="button" className="scroll-arrow scroll-arrow-right" aria-label={t('Scroll right')}
      aria-controls={id} disabled={!edges.right} onClick={() => move(1)}><Icon name="chevron" size={17}/></button>}
  </div>;
}

function SentimentBar({ counts, total, pending = 0, shares = percentages(counts, total) }) {
  const { t } = useLanguage();
  return <div className="sentiment-bar" aria-label={total ? SENTIMENTS.map(
    key => `${t(capitalize(key))} ${shares[key]}%`).join(', ') : pending ? t('Awaiting review') : t('No reactions')}>
    {total > 0 && SENTIMENTS.filter(key => counts[key] > 0).map(key => <span key={key} className={key} style={{ flexGrow: counts[key] }}/>)}
  </div>;
}

function KeywordTags({ tags }) {
  return <div className="keyword-tags">{tags?.map(tag => <span key={tag}>{tag}</span>)}</div>;
}

function DiscoveryPanelHeader({id, icon, title, detail, action}) {
  return <div className="discovery-panel-head">
    <div className="section-title"><span className="section-emblem"><Icon name={icon} size={20}/></span>
      <div><h2 id={id}>{title}</h2>{detail && <p>{detail}</p>}</div>
    </div>
    {action}
  </div>;
}

function RegionalTrends({ rows, region, selected, selectedRegion, selectTrend, loading, topic, hours }) {
  const { t } = useLanguage();
  return <section className="regional-trends" aria-labelledby="regional-trends-heading" aria-busy={loading}>
    <DiscoveryPanelHeader id="regional-trends-heading" icon="laurel"
      title={topic ? `${t('Search Trends')} · ${t(topic)}` : t(region === 'WW' ? 'Worldwide search trends' : 'Regional search trends')}
      detail={<><a href={`https://trends.google.com/trending${region === 'WW' ? '' : `?geo=${encodeURIComponent(region)}`}`}
        target="_blank" rel="noreferrer">Google Trends</a> · {t(RANGE_LABELS[hours])}</>}
      action={selected && <button className="clear-trend" type="button" onClick={() => selectTrend(region, '')}>{t('Clear keyword filter')}</button>}/>
    {rows.length ? <HorizontalScroll as="nav" className="discovery-choices" label={t('Search Trends')}>
      {rows.map(row => {
        const active = selected === row.keyword && selectedRegion === row.region;
        return <button key={`${row.region}:${row.keyword}`} type="button" aria-pressed={active}
          onClick={() => selectTrend(active ? region : row.region, active ? '' : row.keyword)}>
          <strong>{row.label}</strong><small>{region === 'WW' && `${row.region_name} · `}{row.volume ? t('{n} searches', { n: row.volume }) : t('Volume unavailable')}</small>
        </button>;
      })}
    </HorizontalScroll> : loading ? <p className="small-empty" role="status">{t('Loading regional trends…')}</p>
      : <p className="small-empty">{topic ? t('No recent {topic} trends linked to news in this region.', { topic: t(topic) }) : t('No recent trends available for this region.')}</p>}
  </section>;
}

function KeywordInterest({ event, selectTrend, selectTag }) {
  const { t, formatDate } = useLanguage();
  return <div className="detail-content overview">
    <div className="breakdown-title"><h3>{t('Article keywords')}</h3></div>
    <KeywordTags tags={event.keywords}/>
    <div className="breakdown-title interest-heading"><h3>{t('Recent search interest')}</h3><span>Google Trends</span></div>
    {event.keyword_interest?.length ? <ul className="keyword-interest">{event.keyword_interest.map(row => (
      <li key={`${row.region}-${row.keyword}`}>
        <div><button type="button" onClick={() => selectTrend(row.region, row.keyword)}>{row.label}</button>
          <strong>{row.volume ? t('{n} searches', { n: row.volume }) : t('Volume unavailable')}</strong></div>
        <small>{row.region_name} · Since {formatDate.format(new Date(row.started_at))}</small>
        <small>Observed {formatDate.format(new Date(row.observed_at))}
          {row.previous_volume && row.previous_at && ` · Previously ${row.previous_volume} at ${time(row.previous_at)}`}</small>
      </li>
    ))}</ul> : <p className="small-empty">{t('No regional trend matched this story in the selected time range.')}</p>}
    {event.tags?.length > 0 && <section className="story-tags" aria-labelledby="story-tags-heading">
      <div className="breakdown-title"><h3 id="story-tags-heading">{t('Related story tags')}</h3></div>
      <nav className="topic-nav" aria-labelledby="story-tags-heading">
        {event.tags.map(tag => <button type="button" key={tag} onClick={() => selectTag(tag)}>{tag}</button>)}
      </nav>
    </section>}
  </div>;
}

function emotionLabel(emotion, t) {
  return t(emotion === 'unclear' ? 'No clear emotion' : capitalize(emotion));
}

function EmotionBreakdown({ counts = {}, total }) {
  const { t } = useLanguage();
  const headingId = useId();
  const rows = Object.entries(counts).sort(([key, count], [otherKey, otherCount]) =>
    Number(key === 'unclear') - Number(otherKey === 'unclear') || otherCount - count || key.localeCompare(otherKey));
  const labeled = rows.reduce((sum, [, count]) => sum + count, 0);
  const shares = percentages(counts, labeled, rows.map(([key]) => key));
  return <section className="emotion-breakdown" aria-labelledby={headingId}>
    <div className="breakdown-title"><h3 id={headingId}>{t('Emotion breakdown')}</h3>
      {total > 0 && <span>{t('{n} of {total} reactions labeled', { n: number.format(labeled), total: number.format(total) })}</span>}
    </div>
    {rows.map(([key, count]) => <div className="sentiment-row emotion-row" key={key}>
      <span>{emotionLabel(key, t)}</span><span>{number.format(count)}</span><strong>{shares[key]}%</strong>
    </div>)}
    {!labeled && <p className="small-empty">{t(total ? 'Emotion review pending.' : 'No reactions to analyze.')}</p>}
  </section>;
}

function StoryTagExplorer({event, rows, loading, error, selected, onSelect}) {
  const {t} = useLanguage();
  const groups = new Map();
  for (const row of rows ?? []) for (const hashtag of row.hashtags ?? []) {
    const key = hashtag.toLowerCase();
    const group = groups.get(key) ?? {label: hashtag, rows: []};
    group.rows.push(row);
    groups.set(key, group);
  }
  const choices = [...groups].sort((a, b) => b[1].rows.length - a[1].rows.length || a[0].localeCompare(b[0]));
  const terms = [...new Set([...(event.tags ?? []), ...(event.keywords ?? [])])];
  const storyTerm = selected?.kind === 'keyword' && terms.includes(selected.key) ? selected.key : null;
  const chosen = selected?.kind === 'hashtag' ? groups.get(selected.key) : null;
  const matches = storyTerm ? (rows ?? []) : chosen?.rows ?? [];
  const emotionCounts = Object.create(null);
  for (const row of matches) if (row.emotion) emotionCounts[row.emotion] = (emotionCounts[row.emotion] ?? 0) + 1;
  return <div className="detail-content overview tag-explorer">
    {error && <p className="small-empty">{t('Reactions could not be loaded.')}</p>}
    {loading && rows === null && <p className="small-empty" role="status">{t('Loading reactions…')}</p>}
    <div className="breakdown-title"><h3>{t('Hashtags in reactions')}</h3><span>{number.format(rows?.length ?? 0)} {t('reactions')}</span></div>
    {choices.length ? <nav className="topic-nav" aria-label={t('Hashtags in reactions')}>
      {choices.map(([key, group]) => <button type="button" key={key} aria-pressed={chosen === group}
        onClick={() => onSelect({kind: 'hashtag', key})}>#{group.label} · {number.format(group.rows.length)}</button>)}
    </nav> : rows !== null && !error && <p className="small-empty">{t('No hashtags in these reactions.')}</p>}
    {!!terms.length && <><div className="breakdown-title"><h3>{t('Story keywords')}</h3></div>
      <nav className="topic-nav" aria-label={t('Story keywords')}>
        {terms.map(term => <button type="button" key={term} aria-pressed={term === storyTerm}
          onClick={() => onSelect({kind: 'keyword', key: term})}>{term}</button>)}
      </nav></>}
    {(chosen || storyTerm) && <>
      <p className="small-empty">{storyTerm
        ? t('Story keywords group reactions by story context.')
        : t('Hashtags match the text of each reaction.')}{' '}{t('Emotions describe the whole reaction.')}</p>
      <EmotionBreakdown counts={emotionCounts} total={matches.length}/>
      <ul className="report-list tag-reaction-list">
        {matches.slice(0, 30).map((row, index) => {
          const href = external(row.url);
          return <li key={`${row.posted_at}-${index}`}>
            <p>{row.reaction}</p>
            <span>{href ? <a href={href} target="_blank" rel="noreferrer">{PLATFORM[row.platform] ?? row.platform}</a> : (PLATFORM[row.platform] ?? row.platform)}
              {row.emotion && ` · ${emotionLabel(row.emotion, t)}`}</span>
            <nav className="topic-nav" aria-label={t('Hashtags in reactions')}>
              {(row.hashtags ?? []).map(tag => <button type="button" key={tag}
                onClick={() => onSelect({kind: 'hashtag', key: tag.toLowerCase()})}>#{tag}</button>)}
            </nav>
          </li>;
        })}
      </ul>
    </>}
    {!!rows?.length && <p className="small-empty">{t('This view uses up to 200 recent reactions in the current filters.')}</p>}
  </div>;
}

function EventDetail({ event, person, query, revision, simulation, missing, loading, selectTrend, selectTag }) {
  const { t, formatDate } = useLanguage();
  const [tab, setTab] = useState('overview');
  const [selectedExploreTag, setSelectedExploreTag] = useState(null);
  const panel = useRef(null);
  const eventId = event?.id;
  const emptyMessage = simulation ? 'No simulated reactions match these filters.' : t('No collected public reactions match these filters.');
  const feedPath = (tab === 'reactions' || tab === 'hashtags') && eventId
    ? `/api/events/${encodeURIComponent(eventId)}/reactions?${query}&limit=${tab === 'hashtags' ? 200 : 60}` : null;
  const { data: feedData, error, loading: loadingFeed } = usePoll(feedPath, revision);
  const feed = feedData?.reactions ?? null;

  function openTab(nextTab) {
    const sidebar = panel.current;
    const headingHeight = sidebar.firstElementChild.offsetHeight;
    if (sidebar.scrollTop > headingHeight) sidebar.scrollTop = headingHeight;
    setTab(nextTab);
  }

  if (!event) return <aside className="panel event-detail empty-detail" aria-busy={loading}>
    <span className="empty-icon"><Icon name="pin" size={23}/></span>
    <h2>{t('Event details')}</h2>
    {loading ? <p role="status">{t('Loading event details…')}</p>
      : <p>{missing ? 'This event link could not be found.' : t('Select an event on the globe or in the list.')}</p>}
  </aside>;

  const href = external(event.url);
  const scored = event.total - (event.pending || 0);
  const shares = percentages(event.counts, scored);
  return <aside ref={panel} className="panel event-detail" aria-label={t('Event details')}
    aria-busy={loading || loadingFeed} tabIndex={0}>
    <div className="detail-content">
      <div className="detail-kicker"><span className="eyebrow">{t('SELECTED EVENT')}</span>
        <div className="event-topics">{topicsFor(event).map(topic => <span className="category" key={topic}>{t(topic)}</span>)}</div>
      </div>
      <h2>{event.display_title ?? event.title}</h2>
      <div className="event-location"><Icon name="pin" size={15}/>{event.location || t('Location unavailable')}</div>
      <div className="event-date"><Icon name="hourglass" size={14}/><time dateTime={event.occurred_at}>
        {event.time_basis === 'first_seen' && `${t('First seen')} `}{formatDate.format(new Date(event.occurred_at))}
      </time><a href={eventPath(event.id)}>{t('Event link')}</a></div>
    </div>
    <HorizontalScroll className="tabs" railClass="event-tab-rail" label={t('Event details')}>
      <button type="button" data-analytics="story_tab" className={tab === 'overview' ? 'active' : ''} aria-pressed={tab === 'overview'} onClick={() => openTab('overview')}><Icon name="theatreMask" size={15}/>{t('Sentiment')}</button>
      <button type="button" data-analytics="story_tab" className={tab === 'reactions' ? 'active' : ''} aria-pressed={tab === 'reactions'} onClick={() => openTab('reactions')}><Icon name="amphitheatre" size={15}/>{t('Reactions')}</button>
      <button type="button" data-analytics="story_tab" className={tab === 'keywords' ? 'active' : ''} aria-pressed={tab === 'keywords'} onClick={() => openTab('keywords')}><Icon name="seal" size={15}/>{t('Keywords')}</button>
      <button type="button" data-analytics="story_tab" className={tab === 'hashtags' ? 'active' : ''} aria-pressed={tab === 'hashtags'} onClick={() => openTab('hashtags')}><Icon name="seal" size={15}/>{t('Hashtags')}</button>
      <button type="button" data-analytics="story_tab" className={tab === 'sources' ? 'active' : ''} aria-pressed={tab === 'sources'} onClick={() => openTab('sources')}><Icon name="papyrus" size={15}/>{t('Sources')}</button>
    </HorizontalScroll>
    {tab === 'overview' ? <div className="detail-content overview">
      <div className="breakdown-title"><h3>{t('Reaction sentiment')}</h3><span>{t(person ? PERSON[person] : 'All people')}</span></div>
      <SentimentBar counts={event.counts} total={scored} pending={event.pending} shares={shares}/>
      <div className="sentiment-rows">
        {SENTIMENTS.map(key => <div className="sentiment-row" key={key}>
          <span className={`sentiment-name ${key}`}>{t(capitalize(key))}</span>
          <span>{number.format(event.counts[key])}</span><strong>{scored ? `${shares[key]}%` : '—'}</strong>
        </div>)}
      </div>
      {event.total === 0 && <p className="small-empty">{emptyMessage}</p>}
      {event.pending > 0 && <p className="small-empty">{number.format(event.pending)} awaiting sentiment review</p>}
      {!!Object.keys(event.stances || {}).length && <div className="source-breakdown">
        <h3>{t('Stance on the event')}</h3>
        {['supports', 'opposes', 'mixed', 'unclear'].map(stance => <div className="source-count" key={stance}>
          <span>{t(capitalize(stance))}</span><strong>{number.format(event.stances[stance] || 0)}</strong>
        </div>)}
      </div>}
      <EmotionBreakdown counts={event.emotions} total={event.total}/>
      <div className="detail-footer">
        <span><Icon name="amphitheatre" size={16}/>{number.format(event.total)} reactions</span>
        {href ? <a data-analytics="publisher_link" href={href} target="_blank" rel="noreferrer">{event.publisher}</a> : <span>{event.publisher}</span>}
      </div>
    </div> : tab === 'hashtags' ? <StoryTagExplorer event={event} rows={feed} loading={loadingFeed} error={error}
      selected={selectedExploreTag?.event === eventId ? selectedExploreTag : null}
      onSelect={tag => setSelectedExploreTag({...tag, event: eventId})}/>
      : tab === 'keywords' ? <KeywordInterest event={event} selectTrend={selectTrend} selectTag={selectTag}/> : tab === 'sources' ? <div className="detail-content overview">
      <div className="breakdown-title"><h3>{t('Reporting')}</h3>
        {event.report_count > 1 && <span>{number.format(event.report_count)} {t('reports')}</span>}
      </div>
      {event.reports?.length ? <ul className="report-list">
        {event.reports.map(report => <li key={report.url}>
          <a data-analytics="publisher_link" href={external(report.url)} target="_blank" rel="noreferrer">{report.display_title ?? report.title}</a>
          <span>{report.publisher} · <time dateTime={report.reported_at}>{report.time_basis === 'first_seen' && `${t('First seen')} `}{formatDate.format(new Date(report.reported_at))}</time></span>
          <KeywordTags tags={report.keywords}/>
        </li>)}
      </ul> : <p>{event.publisher}</p>}
      {event.discussion_links?.length > 0 && <div className="source-breakdown">
        <h3>{t('Public discussions')}</h3>
        <ul className="report-list">{event.discussion_links.map(link => <li key={link.url}>
          <a data-analytics="reaction_source" href={external(link.url)} target="_blank" rel="noreferrer">{link.title}</a>
          <span>{PLATFORM[link.platform]}</span>
        </li>)}</ul>
      </div>}
      <div className="source-breakdown">
        <h3>{t('Reaction sources')}</h3>
        {Object.entries(event.platforms).sort((a, b) => b[1] - a[1]).map(([platform, value]) =>
          <div className="source-count" key={platform}><span>{platform === SIMULATED ? 'Simulated' : PLATFORM[platform]}</span><strong>{number.format(value)}</strong></div>)}
        {!event.total && <p className="small-empty">{emptyMessage}</p>}
      </div>
    </div> : <div className="detail-content reaction-panel">
      {error && <p className="small-empty">Reactions could not be loaded.</p>}
      {loadingFeed && feed === null && <p className="small-empty" role="status">{t('Loading reactions…')}</p>}
      {!error && feed?.length === 0 && <p className="small-empty">{emptyMessage}</p>}
      {feed?.map((row, index) => {
        const context = row.decision_context;
        const pending = row.analysis_pending ?? false;
        const speaker = context ? [
          context.nationality !== 'unknown' && `${t('Self-reported nationality')} · ${context.nationality}`,
          context.residence_country !== 'unknown' && `${t('Self-reported residence')} · ${context.residence_country}`,
          context.political_leaning !== 'unknown' && `${t('Self-described politics')} · ${t(capitalize(context.political_leaning))}`,
        ].filter(Boolean) : [];
        return <article className="reaction" key={`${row.posted_at}-${index}`}>
        <div><span className="reaction-labels">
          <span className={`sentiment-name ${pending ? '' : row.sentiment}`}>{pending ? t('Awaiting review') : t(capitalize(row.sentiment))}</span>
          {row.emotion && <span className="emotion-chip">{emotionLabel(row.emotion, t)}{row.emotion_method === 'explicit' && ` · ${t('Self-reported')}`}</span>}
        </span><time dateTime={row.posted_at}>{row.analysis_method === 'curated_sample' ? postDate(row.posted_at) : time(row.posted_at)}</time></div>
        <p>{row.reaction}</p>
        {!!row.hashtags?.length && <nav className="topic-nav reaction-hashtags" aria-label={t('Hashtags in reactions')}>
          {row.hashtags.map(tag => <button type="button" key={tag} onClick={() => {
            setSelectedExploreTag({kind: 'hashtag', key: tag.toLowerCase(), event: eventId});
            openTab('hashtags');
          }}>#{tag}</button>)}
        </nav>}
        {context && <p className="sentiment-context">
          {context.stance_version === 2 && <><strong>{t('Stance on event')}</strong> · {t(capitalize(context.stance))}<br/></>}
          {(context.source_post_stance || context.stance_target === 'source_post') && <>
            <strong>{t('Stance on source post')}</strong> · {t(capitalize(context.source_post_stance || context.stance))}<br/>
          </>}
          {t(context.source_post_stance || context.stance_target === 'source_post' ? 'Source post tone' : 'News coverage tone')} · {t(capitalize(context.post_sentiment))}
        </p>}
        {speaker.length > 0 && <p className="sentiment-context">{speaker.join(' · ')}</p>}
        <footer>
          {external(row.url) ? <a data-analytics="reaction_source" href={external(row.url)} target="_blank" rel="noreferrer">{PLATFORM[row.platform]}</a> : <span>{row.simulated ? 'Simulated reaction' : PLATFORM[row.platform]}</span>}
          <span>{row.author_name && `${row.author_name} · `}{row.analysis_method === 'curated_sample' && `${t('Curated sample')} · `}{PERSON[row.person_category]}</span>
        </footer>
      </article>; })}
    </div>}
  </aside>;
}

function RenewedDiscussion({ revision }) {
  const { t, formatDate } = useLanguage();
  const { data } = usePoll('/api/renewed-discussion', revision);
  if (!data?.stories?.length) return null;
  return <section className="panel renewed-discussion" aria-labelledby="renewed-discussion-heading">
    <div className="section-heading"><div className="section-title">
      <span className="section-emblem"><Icon name="amphitheatre" size={20}/></span>
      <div><h2 id="renewed-discussion-heading">{t('Discussion picking up again')}</h2>
        <p>{t('Older stories with a surge in reactions over the past 3 hours.')}</p></div>
    </div></div>
    <ul>{data.stories.map(story => <li key={story.id}>
      <a href={eventPath(story.id)}>{story.title}</a>
      <small>{t('{n} recent reactions', { n: number.format(story.recent_count) })} · {t('Story date')}{' '}
        <time dateTime={story.occurred_at}>{formatDate.format(new Date(story.occurred_at))}</time>
        {story.hashtag && <> · #{story.hashtag}</>}
        {story.trend && <> · {story.trend}</>}
      </small>
    </li>)}</ul>
  </section>;
}

function EventList({ filters, selected, onSelect, searching, waitingForSearch, revision, tag, selectTag }) {
  const { t, formatDate } = useLanguage();
  const [country, setCountry] = useState('known');
  const [reactions, setReactions] = useState('with');
  const [pageSize, setPageSize] = useState('10');
  const [pagination, setPagination] = useState({ key: '', page: 1 });
  const list = useRef(null);
  const filterKey = useMemo(() => {
    const params = new URLSearchParams(filters);
    params.set('country', country);
    params.set('story_reactions', reactions);
    params.set('page_size', pageSize);
    return params.toString();
  }, [filters, country, reactions, pageSize]);
  const page = pagination.key === filterKey ? pagination.page : 1;
  const { data, loading, error } = usePoll(waitingForSearch ? null : `/api/stories?${filterKey}&page=${page}`, revision);
  const [lastPage, setLastPage] = useState(null);
  useEffect(() => { if (data) setLastPage({ data, key: filterKey }); }, [data, filterKey]);
  const current = data || (lastPage?.key === filterKey ? lastPage.data : null);
  const fetching = loading || waitingForSearch;
  const events = waitingForSearch ? EMPTY_EVENTS : current?.events ?? EMPTY_EVENTS;
  const offset = current ? (current.page - 1) * current.page_size : 0;
  const rowRange = t('Showing {first}–{last} of {total}', {
    first: number.format(events.length ? offset + 1 : 0),
    last: number.format(events.length ? offset + events.length : 0),
    total: number.format(current?.total ?? 0),
  });
  const countries = [...((data || lastPage?.data)?.countries ?? [])];
  if (!['known', 'all', 'unknown'].includes(country) && !countries.includes(country)) countries.push(country);
  countries.sort((a, b) => a.localeCompare(b));
  const tags = (data || lastPage?.data)?.tags ?? [];

  function goToPage(nextPage) {
    setPagination({ key: filterKey, page: nextPage });
    list.current.scrollIntoView({ block: 'start' });
  }

  return <section ref={list} className="panel event-list" aria-labelledby="events-heading" aria-busy={fetching}>
    <div className="section-heading"><div className="section-title">
      <span className="section-emblem"><Icon name="papyrus" size={20}/></span>
      <div><h2 id="events-heading">{t(searching ? 'Search results' : 'Latest events')}</h2><p>{t('Sorted by latest coverage.')}</p></div>
    </div>
      <div className="event-list-page-size">
        <span className="list-count" aria-live="polite">{waitingForSearch || (loading && !current) ? t('Updating…') : rowRange}</span>
        <Filter label="Rows per page" value={pageSize} onChange={setPageSize}
          options={['10', '20', '50'].map(size => [size, t('{n} rows', { n: number.format(size) })])}/>
      </div>
    </div>
    <div className="event-list-filters">
      <Filter icon="globe" label="Country" value={country} onChange={setCountry} options={[
        ['known', 'Any known country'], ['all', 'All locations'], ['unknown', 'Country unavailable'],
        ...countries.map(name => [name, name]),
      ]}/>
      <Filter icon="amphitheatre" label="Reactions" value={reactions} onChange={setReactions} options={[
        ['with', 'With reactions'], ['all', 'All reaction counts'], ['without', 'Without reactions'],
      ]}/>
      {(tags.length > 0 || tag) && <Filter icon="seal" label="Story tag" value={tag} onChange={selectTag}
        options={[[ '', 'All tags' ], ...[...new Set(tag ? [tag, ...tags] : tags)].map(value => [value, value])]}/>}
    </div>
    {events.length ? <HorizontalScroll className="table-scroll" railClass="story-table-rail" label={t('Stories')}><table>
      <thead><tr><th scope="col">{t('Event')}</th><th scope="col">{t('Location')}</th><th scope="col" aria-sort="descending">{t('Latest coverage')}</th><th scope="col">{t('Sentiment')}</th><th scope="col">{t('Reactions')}</th></tr></thead>
      <tbody>{events.map(event => <tr className={event.id === selected ? 'selected-row' : ''} key={event.id} data-event-id={event.id}>
        <th scope="row"><button type="button" data-analytics="story_list" aria-current={event.id === selected ? 'true' : undefined} onClick={() => onSelect(event, true)}>
          <span className={`event-dot ${tone(event)}`}/><span>{event.display_title ?? event.title}{event.report_count > 1 && <small className="story-reports">{number.format(event.report_count)} {t('reports')}</small>}</span><Icon name="chevron" size={15}/>
        </button></th>
        <td>{event.location || t('Location unavailable')}</td><td><time dateTime={event.latest_report_at || event.occurred_at}>{event.time_basis === 'first_seen' && event.latest_report_at === event.occurred_at && `${t('First seen')} `}{formatDate.format(new Date(event.latest_report_at || event.occurred_at))}</time></td><td><SentimentBar counts={event.counts} total={event.total - (event.pending || 0)} pending={event.pending}/></td>
        <td>{number.format(event.total)}</td>
      </tr>)}</tbody>
    </table></HorizontalScroll> : fetching ? <p className="small-empty list-empty" role="status">{t('Loading events…')}</p>
      : <p className="small-empty list-empty">{error ? t('Connection interrupted') : t('No events match these list filters.')}</p>}
    {current?.pages > 1 && <nav className="event-pagination" aria-label={t('Story pages')}>
      <button type="button" onClick={() => goToPage(current.page - 1)}
        disabled={fetching || current.page <= 1}>{t('Previous')}</button>
      <span aria-live="polite">{t('Page {current} of {total}', {
        current: number.format(current.page), total: number.format(current.pages),
      })}</span>
      <button type="button" onClick={() => goToPage(current.page + 1)}
        disabled={fetching || current.page >= current.pages}>{t('Next')}</button>
    </nav>}
  </section>;
}

const COLLECTOR_STATES = { connected: 'Connected', degraded: 'Degraded', disconnected: 'Disconnected' };
const publicationDate = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' });

function SourceDialog({ sources, mode, simulation, error, fetching, updatedAt, collector, onRefresh, dialog }) {
  const { t } = useLanguage();
  const status = error ? t('Connection interrupted') : fetching ? t('Updating…')
    : updatedAt ? t('Updated {time}', { time: time(updatedAt) }) : t('Connecting…');
  return <dialog ref={dialog} className="panel source-dialog" aria-labelledby="source-title">
    <div className="section-heading"><h2 id="source-title">{t('Platform Status')}</h2>
      <form method="dialog"><button type="submit" className="icon-button" aria-label="Close"><Icon name="close"/></button></form>
    </div>
    <div className="source-dialog-content" tabIndex={0} role="region" aria-label={t('Source status')}>
      <div className="status-update">
        <span role="status">{status}</span>
        <button type="button" className="icon-button" onClick={onRefresh}
          aria-label={t('Refresh dashboard')} title={t('Refresh dashboard')}><Icon name="refresh" size={17}/></button>
      </div>
      {simulation && <p className="simulation-description">Publisher headlines are live. Reactions are generated examples for testing.</p>}
      {mode === 'demo' ? <p>Sample events and reactions are fictional. Live sources are configured in the Python collector.</p> :
        !collector && !sources.length ? <p>The collector has yet to report source status.</p> :
        <ul>
          {collector && <li className="collector-health">
            <div><strong>{t('Mac mini collector')}</strong>
              <span>{t('Last Seen: {time}', {
                time: collector.last_write ? publicationDate.format(new Date(collector.last_write)) : '—',
              })}</span></div>
            <span className={`source-state ${collector.state}`}>{t(COLLECTOR_STATES[collector.state])}</span>
          </li>}
          {sources.map(source => <li key={source.source}><div><strong>{source.source}</strong><span>{source.detail}</span></div>
            <span className={`source-state ${source.state}`}>{capitalize(source.state)}</span></li>)}
        </ul>}
    </div>
  </dialog>;
}

const WORLD_TREND_FOCUS = {lat: 18, lon: 5};
const DEFAULT_TOPICS = ['Politics', 'Influencers', 'Military & War', 'Pop Culture', 'Markets', 'Technology',
  'Climate', 'Society', 'Sports', 'Earthquakes', 'Other'];
const DISCOVERY_MODES = [['news', 'News'], ['trends', 'Search Trends'], ['hashtags', 'Hash Tags']];

function initialDiscoveryMode() {
  const mode = new URLSearchParams(window.location.search).get('view');
  return DISCOVERY_MODES.some(([id]) => id === mode) ? mode : 'news';
}

function ReactionSummary({counts = {}, emotions = {}, total, pending = 0}) {
  const {t} = useLanguage();
  const reviewed = Object.fromEntries(SENTIMENTS.map(label => [label, counts[label] ?? 0]));
  const scored = SENTIMENTS.reduce((sum, label) => sum + reviewed[label], 0);
  const shares = percentages(reviewed, scored);
  const rows = Object.entries(emotions).sort(([key, count], [otherKey, otherCount]) =>
    Number(key === 'unclear') - Number(otherKey === 'unclear') || otherCount - count || key.localeCompare(otherKey));
  const labeled = rows.reduce((sum, [, count]) => sum + count, 0);
  const emotionShares = percentages(emotions, labeled, rows.map(([key]) => key));
  return <div className="discovery-reaction-summary">
    <div className="breakdown-title"><h4>{t('Sentiment')}</h4>
      <span>{number.format(scored)} / {number.format(total)} {t('reviewed')}</span></div>
    <SentimentBar counts={reviewed} total={scored} pending={pending} shares={shares}/>
    <div className="discovery-sentiment">
      {SENTIMENTS.map(label => <div key={label}>
        <span className={`sentiment-name ${label}`}>{t(capitalize(label))}</span>
        <strong>{scored ? `${shares[label]}%` : '—'}</strong>
        {scored > 0 && <small>{number.format(reviewed[label])}</small>}
      </div>)}
    </div>
    <div className="breakdown-title"><h4>{t('Emotions')}</h4>
      <span>{t('{n} of {total} reactions labeled', {n: number.format(labeled), total: number.format(total)})}</span></div>
    {rows.length ? <ul className="discovery-emotions">
      {rows.map(([key, count]) => <li key={key}>
        <span>{emotionLabel(key, t)}</span>
        <progress value={count} max={labeled} aria-label={`${emotionLabel(key, t)} ${emotionShares[key]}%`}/>
        <strong>{emotionShares[key]}%</strong><small>{number.format(count)}</small>
      </li>)}
    </ul> : <p className="small-empty">{t(total ? 'Emotion review pending.' : 'No reactions to analyze.')}</p>}
  </div>;
}

function LinkedHeadlines({stories}) {
  const {t} = useLanguage();
  const [openId, setOpenId] = useState(null);
  const [visible, setVisible] = useState(5);
  const ranked = useMemo(() => [...stories].sort((a, b) => b.total - a.total), [stories]);
  const activeId = openId ?? ranked[0]?.id;
  const prefix = useId();
  return <section className="trend-stories" aria-labelledby={`${prefix}-heading`}>
    <div className="breakdown-title">
      <h3 id={`${prefix}-heading`}>{t('Linked headlines')}</h3>
      <span>{number.format(stories.length)} {t('stories')}</span>
    </div>
    {!stories.length && <p className="small-empty">{t('No linked headlines match the current filters.')}</p>}
    <ul className="trend-headlines">
      {ranked.slice(0, visible).map(story => {
        const expanded = activeId === story.id;
        const breakdownId = `${prefix}-${story.id}`;
        return <li key={story.id}>
          <button className="trend-headline" type="button" aria-expanded={expanded} aria-controls={breakdownId}
            onClick={() => setOpenId(expanded ? '' : story.id)}>
            <span className="trend-headline-text">
              <strong>{story.display_title ?? story.title}</strong>
              <small>{story.publisher}</small>
            </span>
            <span className="trend-headline-meta">
              <span>{number.format(story.total)} {t(story.storyTotalPending ? 'hashtag matches' : 'reactions')}</span>
              <span className="trend-expand" aria-hidden="true">{expanded ? '−' : '+'}</span>
            </span>
          </button>
          <div id={breakdownId} className="trend-headline-breakdown" hidden={!expanded}>
            {expanded && <>
              {story.storyTotalPending ? <p className="small-empty">{t('Full story breakdown is unavailable.')}</p>
                : story.total > 0 ? <>
                  {story.hashtagTotal != null && <p className="hashtag-story-scope">{t('All reactions to this story')} · {t('{n} hashtag matches', {n: number.format(story.hashtagTotal)})}</p>}
                  <ReactionSummary counts={story.counts} emotions={story.emotions} total={story.total} pending={story.pending}/>
                </> : <p className="small-empty">{t('No collected public reactions match these filters.')}</p>}
              {!!story.reactions?.length && <section className="linked-story-reactions">
                <div className="breakdown-title"><h4>{t('Matching posts and comments')}</h4>
                  {story.reactions.length < (story.hashtagTotal ?? story.total) && <span>{t('Latest {n}', {n: number.format(story.reactions.length)})}</span>}
                </div>
                <ul className="report-list">
                  {story.reactions.map((row, index) => {
                    const url = external(row.url);
                    const source = PLATFORM[row.platform] ?? row.platform;
                    return <li key={`${row.posted_at}-${index}`}>
                      <p>{row.reaction}</p>
                      <span>{url ? <a href={url} target="_blank" rel="noreferrer">{source}</a> : source}
                        {row.emotion && ` · ${emotionLabel(row.emotion, t)}`}</span>
                    </li>;
                  })}
                </ul>
              </section>}
              <a href={eventPath(story.id)}>{t('Open story')}</a>
            </>}
          </div>
        </li>;
      })}
    </ul>
    {visible < stories.length && <button className="discovery-more" type="button"
      onClick={() => setVisible(count => count + 5)}>{t('Show more headlines')}</button>}
  </section>;
}

function PublicHashtags({data, loading, error, hours, region, onRegion, onTag, events, loadingStories}) {
  const {t} = useLanguage();
  const storyById = new Map((events ?? []).map(story => [story.id, story]));
  const linkedHeadlines = (data?.linked_stories ?? []).map(link => {
    const story = storyById.get(link.id);
    return story
      ? {...story, hashtagTotal: link.total, reactions: link.reactions}
      : {...link, hashtagTotal: link.total, storyTotalPending: true};
  });
  return <section className="panel discovery-panel public-hashtags" aria-labelledby="hashtag-mode-heading">
    <DiscoveryPanelHeader id="hashtag-mode-heading" icon="seal" title={t('Hash Tags')}
      detail={`${t('Public reactions')} · ${t(RANGE_LABELS[hours])}`}/>
    {loading && !data && <p role="status" className="small-empty">{t('Loading hashtags…')}</p>}
    {error && <p className="small-empty">{t('Hashtags could not be loaded.')}</p>}
    {data && !data.tags.length && <p className="small-empty">{t('No hashtags match this search and time range.')}</p>}
    {data?.tags.length > 0 && <HorizontalScroll as="nav" className="discovery-choices" label={t('Hash Tags')}>
      {data.tags.map(item => <button type="button" key={item.id} aria-pressed={item.id === data.selected?.id}
        onClick={() => onTag(item.id === data.selected?.id ? '' : item.id)}><strong>#{item.label}</strong><small>{number.format(item.reaction_count)} {t('reactions')}</small></button>)}
    </HorizontalScroll>}
    {data?.selected && <div className="hashtag-mode-grid">
      <section aria-label={t('Emotion breakdown')}>
        <h3>#{data.selected.label}</h3>
        {!!data.selected.regions?.length && <nav className="topic-nav" aria-label={t('Linked story regions')}>
          {data.selected.regions.map(([name, count]) => <button type="button" key={name}
            aria-pressed={name === region} onClick={() => onRegion(name === region ? '' : name)}>{name} · {number.format(count)} {t('reactions')}</button>)}
        </nav>}
        <p className="small-empty">{t('All reactions across linked stories, counted once.')} {' '}
          {t('{n} explicit hashtag matches', {n: number.format(data.selected.count)})}</p>
        {data.linked_story_reactions && <ReactionSummary {...data.linked_story_reactions}/>}
      </section>
      {loadingStories ? <p className="small-empty" role="status">{t('Loading linked story breakdowns…')}</p>
        : <LinkedHeadlines key={`${region}:${data.selected.id}`} stories={linkedHeadlines}/>}
    </div>}
    {data?.sampled && <p className="small-empty">{t('Showing hashtags from the latest 10,000 reactions in this time range.')}</p>}
  </section>;
}

function App({ openCookies, rememberLanguage, cookieNoticeOpen }) {
  const [hours, setHours] = useState('168');
  const [discoveryMode, setDiscoveryMode] = useState(initialDiscoveryMode);
  const [hashtagInput, setHashtagInput] = useState('');
  const [hashtagQuery, setHashtagQuery] = useState('');
  const [selectedHashtag, setSelectedHashtag] = useState('');
  const [hashtagRegion, setHashtagRegion] = useState('');
  const isHashtagMode = discoveryMode === 'hashtags';
  useEffect(() => {
    const timer = setTimeout(() => setHashtagQuery(hashtagInput.trim()), 225);
    return () => clearTimeout(timer);
  }, [hashtagInput]);
  const [darkMode, setDarkMode] = useState(() => document.documentElement.dataset.theme === 'dark');
  const [filtersOpen, setFiltersOpen] = useState(false);
  const [mapView, setMapView] = useState('globe');
  const [mapSentiment, setMapSentiment] = useState('');
  const [language, setLanguage] = useState(initialLanguage);
  const [platform, setPlatform] = useState('');
  const [person, setPerson] = useState('');
  const [reactionMode, setReactionMode] = useState('real');
  const [selection, setSelection] = useState(routeEvent);
  const [listSelection, setListSelection] = useState(null);
  const [linkedEvent, setLinkedEvent] = useState(routeEvent);
  const [region, setRegion] = useState(() => initialDiscoveryMode() === 'trends' ? 'WW' : 'IN');
  const [trend, setTrend] = useState('');
  const [trendRegion, setTrendRegion] = useState('');
  const [topic, setTopic] = useState('');
  const [tag, setTag] = useState('');
  const [searchInput, setSearchInput] = useState('');
  const [search, setSearch] = useState('');
  const [focus, setFocus] = useState(null);
  const [revision, setRevision] = useState(0);
  const dialog = useRef(null);
  const launchAlert = useRef(null);
  const mapPanel = useRef(null);
  const detail = useRef(null);
  const hashtagsParams = new URLSearchParams({hours, autoselect: '0', ...(hashtagQuery && {q: hashtagQuery}),
    ...(selectedHashtag && {tag: selectedHashtag}), ...(hashtagRegion && {tag_region: hashtagRegion}), ...(topic && {topic})});
  const hashtagFeed = usePoll(isHashtagMode ? `/api/hashtags?${hashtagsParams}` : null, revision);
  const scope = isHashtagMode ? hashtagFeed.data?.story_ids?.join(',') : '';
  const filters = useMemo(() => new URLSearchParams({ hours, reactions: isHashtagMode ? 'real' : reactionMode, lang: language,
    ...(!isHashtagMode && platform && { platform }), ...(!isHashtagMode && person && { person }),
    ...(!isHashtagMode && search && { q: search }), region, ...(!isHashtagMode && trend && { trend, trend_region: trendRegion || region }),
    ...(topic && { topic }), ...(!isHashtagMode && tag && { tag }), ...(scope && {story_ids: scope}),
  }).toString(), [hours, platform, person, reactionMode, language, search, region, trend, trendRegion, topic, tag, scope, isHashtagMode]);
  const query = useMemo(() => {
    const params = new URLSearchParams(filters);
    if (linkedEvent) params.set('event', linkedEvent);
    if (!search && !trend && !tag) params.set('coverage', 'reacted');
    return params.toString();
  }, [filters, linkedEvent, search, trend, tag]);
  const { data: snapshot, error, loading } = usePoll(isHashtagMode && !scope ? null : `/api/dashboard?${query}`, revision);
  const [previousSnapshot, setPreviousSnapshot] = useState(null);
  useEffect(() => { if (snapshot) setPreviousSnapshot({ language, data: snapshot }); }, [language, snapshot]);
  const data = snapshot || (previousSnapshot?.language === language ? previousSnapshot.data : null);
  const searching = isHashtagMode || Boolean(searchInput.trim() || trend || tag);
  const waitingForSearch = isHashtagMode ? hashtagInput.trim() !== hashtagQuery : searchInput.trim() !== search;
  const fetching = loading || waitingForSearch;
  const resultData = waitingForSearch ? null : searching ? snapshot : data;
  const allEvents = resultData?.events ?? EMPTY_EVENTS;
  const events = useMemo(() => topic ? allEvents.filter(event => topicsFor(event).includes(topic)) : allEvents, [topic, allEvents]);
  const currentMarkers = useMemo(() => snapshot && !waitingForSearch ? events.filter(isMappable) : null,
    [snapshot, waitingForSearch, events]);
  const [previousMarkers, setPreviousMarkers] = useState(null);
  useEffect(() => { if (currentMarkers) setPreviousMarkers({ language, events: currentMarkers }); }, [language, currentMarkers]);
  const mapEvents = currentMarkers ?? (previousMarkers?.language === language ? previousMarkers.events : EMPTY_EVENTS);
  const hashtagMarkers = (hashtagFeed.data?.markers ?? []).map(marker => ({
    ...marker, id: JSON.stringify([marker.tag, marker.region]), markerLabel: marker.title, location: marker.region, total: marker.count, pending: marker.count,
  }));
  const trendMarkers = (data?.regional_trends ?? [])
    .filter(row => row.lat != null && row.lon != null && (region === 'WW' || row.region === region))
    .map(row => ({...row, id: `${row.region}:${row.keyword}`, title: row.label,
      markerLabel: row.label, total: 1, pending: 1}));
  const visibleMapEvents = discoveryMode === 'trends' ? trendMarkers : isHashtagMode ? hashtagMarkers :
    mapSentiment ? mapEvents.filter(event => tone(event) === mapSentiment) : mapEvents;
  const mapSelection = discoveryMode === 'trends' ? (trend ? `${trendRegion || region}:${trend}` : '') : isHashtagMode ?
    (hashtagMarkers.find(item => item.tag === hashtagFeed.data?.selected?.id && (!hashtagRegion || item.region === hashtagRegion))?.id ?? '') : null;
  const defaultEvent = events.find(event => isMappable(event) && (!mapSentiment || tone(event) === mapSentiment))
    || events.find(event => event.total > 0) || events[0];
  const selectedId = linkedEvent ? snapshot?.selected_event_id || linkedEvent : selection;
  const selectedFromList = listSelection?.filters === filters && listSelection.event.id === selectedId
    ? listSelection.event : null;
  const selected = events.find(event => event.id === selectedId) || selectedFromList || (linkedEvent || (discoveryMode === 'trends' && !trend) ? undefined : defaultEvent);
  const selectedLocation = visibleMapEvents.find(event => event.id === (mapSelection ?? selectedId));
  const selectedTitle = selected?.display_title ?? selected?.title;
  useEffect(() => {
    if (selectedId && selectedTitle) document.title = `${selectedTitle} | Icarus`;
    else if (!selectedId) document.title = 'Icarus | Global Public Reactions';
  }, [selectedId, selectedTitle]);
  const localization = useDisplayLanguage(language);
  const { t } = localization;
  useEffect(() => {
    function restoreRoute() {
      const id = routeEvent();
      const mode = initialDiscoveryMode();
      setDiscoveryMode(mode);
      if (mode === 'trends') setRegion('WW');
      setLinkedEvent(id);
      setSelection(id);
      setListSelection(null);
      setTopic('');
      setTrend('');
      setTag('');
      setFocus(null);
    }
    window.addEventListener('popstate', restoreRoute);
    return () => window.removeEventListener('popstate', restoreRoute);
  }, []);
  const [initialFocus, setInitialFocus] = useState(null);
  useEffect(() => {
    if (!initialFocus && mapEvents.length) setInitialFocus(coverageCenter(mapEvents));
  }, [initialFocus, mapEvents]);
  const mapAnchor = mapEvents.find(event => event.id === selected?.id) || mapEvents[0];
  const defaultLat = mapAnchor?.lat;
  const defaultLon = mapAnchor?.lon;
  const centeredSearch = useRef('');
  useEffect(() => {
    const filter = trend ? `${region}:${trend}:${search}` : search;
    if (filter && filter !== centeredSearch.current && defaultLat != null) {
      setFocus({ lat: defaultLat, lon: defaultLon });
      centeredSearch.current = filter;
    }
  }, [defaultLat, defaultLon, region, trend, search]);
  useEffect(() => {
    const timer = setTimeout(() => setSearch(searchInput.trim()), 250);
    return () => clearTimeout(timer);
  }, [searchInput]);
  const scopedTotal = isHashtagMode ? hashtagFeed.data?.linked_story_reactions?.total : trend ? snapshot?.trend_reactions?.total : null;
  const total = (isHashtagMode && selectedHashtag) || trend ? scopedTotal :
    events.reduce((count, event) => count + event.total, 0);
  const demo = data?.mode === 'demo';
  const simulation = data?.reaction_mode === SIMULATED;
  const platformOptions = demo ? Object.entries(PLATFORM).filter(([key]) => key === 'reddit' || key === 'x') : Object.entries(PLATFORM);

  function select(event, fromList) {
    setSelection(event.id);
    setListSelection(fromList ? { event, filters } : null);
    if (linkedEvent && linkedEvent !== event.id) setLinkedEvent(null);
    const path = eventPath(event.id);
    if (window.location.pathname !== path) window.history.pushState(null, '', path + (discoveryMode === 'news' ? '' : `?view=${discoveryMode}`));
    if (mapEvents.some(marker => marker.id === event.id)) setFocus({ lat: event.lat, lon: event.lon });
    if (fromList) {
      const target = hasMapLocation(event) ? mapPanel : detail;
      target.current.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    }
  }

  function changeTopic(value) {
    setTopic(value);
    setTrend('');
    setSelection(null);
    setLinkedEvent(null);
    if (isHashtagMode) setSelectedHashtag('');
    if (window.location.pathname !== '/') window.history.pushState(null, '', discoveryMode === 'news' ? '/' : `/?view=${discoveryMode}`);
    const point = snapshot?.events.find(event => (!value || topicsFor(event).includes(value)) && isMappable(event));
    setFocus(point ? { lat: point.lat, lon: point.lon } : null);
  }

  function changeSearch(value) {
    setSearchInput(value);
    setTag('');
    setSelection(null);
    setLinkedEvent(null);
    setFocus(null);
    centeredSearch.current = '';
    if (window.location.pathname !== '/') window.history.replaceState(null, '', '/');
  }

  function selectTag(value) {
    changeSearch('');
    setTrend('');
    setTopic('');
    setTag(value);
  }

  function selectTrend(nextRegion, keyword) {
    if (!(discoveryMode === 'trends' && region === 'WW' && keyword)) setRegion(nextRegion);
    setTrend(keyword);
    setTrendRegion(keyword ? nextRegion : '');
    centeredSearch.current = '';
    setSelection(null);
    setLinkedEvent(null);
    setFocus(null);
    if (window.location.pathname !== '/') window.history.replaceState(null, '', discoveryMode === 'trends' ? '/?view=trends' : '/');
  }

  function changeDiscoveryMode(value) {
    setDiscoveryMode(value);
    if (value !== 'news') setTopic('');
    if (value === 'trends' && discoveryMode !== 'trends') {
      setRegion('WW');
      setTrend('');
      setTrendRegion('');
      setSelection(null);
      setLinkedEvent(null);
    }
    if (value === 'hashtags' && discoveryMode !== 'hashtags') {
      setSelectedHashtag('');
      setSelection(null);
      setLinkedEvent(null);
      setListSelection(null);
      setFocus(null);
    }
    if (value === 'news' && trend) setTrend('');
    const url = new URL(window.location.href);
    if (value === 'news') url.searchParams.delete('view');
    else url.searchParams.set('view', value);
    window.history.replaceState(window.history.state, '', url);
  }

  function chooseHashtag(nextTag, nextRegion = hashtagRegion) {
    setSelectedHashtag(nextTag);
    setHashtagRegion(nextRegion);
    setLinkedEvent(null);
    setSelection(null);
    setListSelection(null);
    if (window.location.pathname !== '/') window.history.replaceState(null, '', '/?view=hashtags');
  }

  function selectDiscoveryMarker(marker) {
    if (isHashtagMode) {
      setFocus({lat: marker.lat, lon: marker.lon});
      chooseHashtag(marker.tag, marker.region);
    } else if (discoveryMode === 'trends') {
      selectTrend(marker.region, marker.keyword);
      setFocus({lat: marker.lat, lon: marker.lon});
    } else select(marker);
  }

  function toggleTheme() {
    const nextTheme = darkMode ? 'light' : 'dark';
    document.documentElement.dataset.theme = nextTheme;
    setDarkMode(nextTheme === 'dark');
    try {
      localStorage.setItem('icarus-theme', nextTheme);
    } catch {
      // Keep the selected theme for this page when storage is unavailable.
    }
  }

  function changeLanguage(value) {
    setLanguage(value);
    rememberLanguage(value);
  }

  return <Language.Provider value={localization}>
    <main className="workspace">
      <div className="page-heading">
        <div className="masthead-plate" aria-hidden="true">
          <span className="olympus-seal"><Icon name="olympusFlame" size={32}/></span>
        </div>
        <div className="page-title">
          <h1><a href="/">Icarus<span className="wordmark-seal"><Icon name="wingSun" size={48}/></span></a></h1>
          <button className="early-access-label" type="button" aria-haspopup="dialog"
            onClick={() => launchAlert.current.showModal()}>{t('Early Access')}</button>
          <p>{simulation ? 'Live headlines with simulated reactions for testing.' : t('Explore world events and see how people are reacting.')}</p>
        </div>
        <div className="metrics">
          <div className="metric"><Icon name="papyrus" size={18}/><div><strong>{data ? number.format(events.filter(event => event.total > 0).length) : '—'}</strong><span>{t('Stories with reactions')}</span></div></div>
          <div className="metric"><Icon name="amphitheatre" size={18}/><div><strong>{data && total != null ? number.format(total) : '—'}</strong><span>{t(simulation ? 'Simulated reactions' : demo ? 'Sample reactions' : 'Public reactions')}</span></div></div>
          <div className="metric visitor-metric">
            <Icon name="busts" size={18}/>
            <div>
              <strong>{data?.visitors ? number.format(data.visitors.today) : '—'}</strong>
              <span>{t('Visitors today')}</span>
            </div>
          </div>
        </div>
      </div>
      <HorizontalScroll as="nav" className="topic-nav discovery-modes" label={t('Discovery views')}>
        {DISCOVERY_MODES.map(([value, label]) => <button type="button" key={value}
          aria-pressed={discoveryMode === value} onClick={() => changeDiscoveryMode(value)}>{t(label)}</button>)}
      </HorizontalScroll>
      <div className="discovery-search">
        <div className="search-tools">
          <label className="event-search">
            <Icon name="search" size={19}/>
            <span className="visually-hidden">{t(isHashtagMode ? 'Find a hashtag' : 'Search events')}</span>
            <input type="search" value={isHashtagMode ? hashtagInput : searchInput} maxLength={isHashtagMode ? 64 : 160}
              placeholder={t(isHashtagMode ? 'Find a hashtag' : 'Search events')}
              onChange={event => {
                if (isHashtagMode) { setHashtagInput(event.target.value); chooseHashtag(''); }
                else changeSearch(event.target.value);
              }}/>
          </label>
          {discoveryMode === 'trends' && <Filter icon="globe" label="Trend region" value={region}
            onChange={value => selectTrend(value, '')} options={[[ 'WW', 'Worldwide' ], ...Object.entries(data?.trend_regions ?? {IN: 'India'})]}/>}
          {isHashtagMode && <Filter icon="globe" label="Hashtag region" value={hashtagRegion}
            onChange={value => chooseHashtag(selectedHashtag, value)}
            options={[[ '', 'All regions' ], ...[...new Set([...(hashtagFeed.data?.regions ?? []), ...(hashtagRegion ? [hashtagRegion] : [])])].map(name => [name, name])]}/>}
          <Filter icon="hourglass" label="Time range" analytics="time_range" value={hours} onChange={setHours} options={TIME_RANGES}/>
          {discoveryMode !== 'hashtags' && <button className="filter-jump" type="button" data-analytics="view_filters"  aria-controls="view-controls" aria-expanded={filtersOpen}
            onClick={() => setFiltersOpen(open => !open)}>
            <Icon name="clayTablets" size={16}/>{t(filtersOpen ? 'Hide filters' : 'View filters')}
          </button>}
          <button className="theme-toggle" type="button" data-analytics="theme" onClick={toggleTheme}
            aria-label={t(darkMode ? 'Light mode' : 'Dark mode')} title={t(darkMode ? 'Light mode' : 'Dark mode')}>
            <Icon name={darkMode ? 'sun' : 'moon'} size={18}/>
          </button>
        </div>
      </div>
      <div className="map-topic-strip">
        <HorizontalScroll as="nav" className="topic-nav map-topic-nav" label={t('Topics')}>
          <button type="button" data-analytics="topic_filter" aria-pressed={!topic} onClick={() => changeTopic('')}>{t('All topics')}</button>
          {(data?.topics ?? DEFAULT_TOPICS).map(value => <button type="button" key={value} data-analytics="topic_filter" aria-pressed={topic === value}
            onClick={() => changeTopic(value)}>{t(value)}</button>)}
        </HorizontalScroll>
      </div>
      {isHashtagMode && <PublicHashtags {...hashtagFeed} hours={hours} region={hashtagRegion}
        events={snapshot?.events} loadingStories={Boolean(scope && loading && !snapshot)}
        onRegion={value => chooseHashtag(selectedHashtag, value)}
        onTag={value => chooseHashtag(value)}/>}
      {discoveryMode === 'trends' && <div className="panel discovery-panel trend-mode">
        {!demo ? <RegionalTrends rows={data?.regional_trends ?? []}
          region={region} selected={trend} selectedRegion={trendRegion || region}
          selectTrend={selectTrend} loading={loading} topic={topic} hours={hours}/>
          : <p className="small-empty">{t('Search trends are available with live data.')}</p>}
        {trend && snapshot?.trend_reactions && <div className="trend-reaction-panel">
          <section>
            <h3 className="discovery-column-heading">{t('Reactions across linked stories')}</h3>
            <ReactionSummary {...snapshot.trend_reactions}/>
          </section>
          <LinkedHeadlines key={`${trendRegion || region}:${trend}`} stories={snapshot.events ?? []}/>
        </div>}
      </div>}
      <section className="view-controls" id="view-controls" aria-label={t('View filters')} hidden={!filtersOpen}>
        <div className="control-section scope-section">
          <div className="control-heading"><Icon name="clayTablets" size={17}/><h2>{t('View filters')}</h2></div>
          <div className="filters">
            {data?.simulation_available && <Filter icon="amphitheatre" label="Reaction data" value={reactionMode}
              onChange={value => { setReactionMode(value); setPlatform(''); }}
              options={[[ 'real', 'Real reactions' ], [ SIMULATED, 'Simulated reactions' ]]}/>}
            {!simulation && <Filter icon="temple" label="Platform" value={platform} onChange={setPlatform}
              options={[[ '', 'All platforms' ], ...platformOptions]}/>}
            <Filter icon="busts" label="Person type" value={person} onChange={setPerson}
              options={[[ '', 'All people' ], ...Object.entries(PERSON)]}/>
          </div>
        </div>
      </section>
      <div className="workspace-grid">
        <section className="panel map-panel" aria-label={t(mapView === 'flat' ? 'Event map' : 'Event globe')}
          aria-busy={fetching} ref={mapPanel}>
          <div className="map-header-controls">
              <div className="map-view-switch" role="group" aria-label={t('Map view')}>
                <button type="button" data-analytics="map_view" aria-pressed={mapView === 'globe'} onClick={() => setMapView('globe')}>
                  <Icon name="armillary" size={15}/>{t('Globe')}
                </button>
                <button type="button" data-analytics="map_view" aria-pressed={mapView === 'flat'} onClick={() => setMapView('flat')}>
                  <Icon name="chart" size={15}/>{t('Flat map')}
                </button>
              </div>
              <div className="map-count" aria-live="polite">
                {fetching && !visibleMapEvents.length
                  ? <><span aria-hidden="true"/>{t('Loading map…')}</>
                  : <><span/>{t('{n} on map', { n: visibleMapEvents.length })}
                    {fetching ? ` · ${t('Updating…')}` : error ? ` · ${t('Connection interrupted')}` : ''}</>}
              </div>
          </div>
          <EventMap key={discoveryMode} markerMode={discoveryMode} view={mapView} t={t} events={visibleMapEvents}
            focus={(discoveryMode === 'trends' && (selectedLocation || data?.trend_location || (region === 'WW' && WORLD_TREND_FOCUS))) || (isHashtagMode && selectedLocation) || focus || initialFocus}
            sentiment={discoveryMode === 'news' ? mapSentiment : ''} onSentimentChange={setMapSentiment}
            showUnrated={mapSentiment === 'unrated' || mapEvents.some(event => tone(event) === 'unrated')}
            selectedLocation={selectedLocation} selected={mapSelection ?? selected?.id} onSelect={selectDiscoveryMarker}/>
        </section>
        <div ref={detail} className="event-column">
          {isHashtagMode && !scope ? <aside className="panel event-detail empty-detail">
            <span className="empty-icon"><Icon name="seal" size={23}/></span>
            <h2>{t('Linked headlines')}</h2>
            <p>{t('Choose a hashtag from the list or map.')}</p>
          </aside> : <EventDetail key={selected?.id} event={selected} person={isHashtagMode ? '' : person} query={filters} revision={revision}
            simulation={simulation || demo} missing={Boolean(linkedEvent && snapshot && !selected)}
            loading={fetching} selectTrend={selectTrend} selectTag={selectTag}/>}
        </div>
      </div>
      {discoveryMode === 'news' && !searching && !simulation && !demo && <RenewedDiscussion revision={revision}/>}
      {(!isHashtagMode || scope) && <EventList filters={filters} selected={selected?.id} onSelect={select} searching={searching}
        waitingForSearch={waitingForSearch} revision={revision} tag={tag} selectTag={selectTag}/>}
    </main>
    <footer className="workspace-footer">
      <div className="footer-heading">
        <div className="footer-identity">
          <a href="/" className="footer-brand">Icarus</a>
          <span className="visitor-lifetime">{t('Lifetime visitors: {n}', { n: data?.visitors ? number.format(data.visitors.lifetime) : '—' })}</span>
        </div>
        <button type="button" data-analytics="platform_status" className={`mode-chip ${demo || simulation ? 'demo' : ''}`}
          data-state={error ? 'error' : !data ? 'waiting' : demo || simulation ? 'demo' : 'live'}
          onClick={() => dialog.current.showModal()}>
          <span className="status-dot" aria-hidden="true"/><span>{t('Platform Status')}</span>
        </button>
      </div>
      <nav className="footer-navigation" aria-label={t('Footer')}>
        <div className="footer-links">
          <a href="/privacy" data-analytics="privacy_policy">{t('Privacy policy')}</a>
          <button type="button" onClick={openCookies}>{t('Cookie settings')}</button>
        </div>
        <Filter icon="globe" label="Footer language" analytics="language" value={language} onChange={changeLanguage} options={LANGUAGES}/>
      </nav>
    </footer>
    <SourceDialog dialog={dialog} simulation={simulation} error={error} fetching={fetching}
      updatedAt={data?.as_of} collector={data?.collector} onRefresh={() => setRevision(id => id + 1)}
      mode={data?.mode} sources={data?.sources || []}/>
    <LaunchAlert dialog={launchAlert} blocked={cookieNoticeOpen}/>
  </Language.Provider>;
}

function Site() {
  const cookies = useCookieSettings();
  return <>
    {location.pathname.replace(/\/$/, '') === '/privacy'
      ? <PrivacyPolicy openCookies={cookies.openCookies}/>
      : <App openCookies={cookies.openCookies} rememberLanguage={cookies.rememberLanguage} cookieNoticeOpen={cookies.noticeOpen}/>}
    {cookies.noticeOpen && <CookieNotice {...cookies}/>}
  </>;
}

createRoot(document.getElementById('root')).render(<Site/>);
