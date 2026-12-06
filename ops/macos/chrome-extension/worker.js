importScripts("bridge-config.js");
const alarm = "icarus-fixed-list";
const MINUTE = 60_000;
const BATCH_INTERVAL = 5000;
const MAX_TABS = 5;
const TREND_INTERVAL = 5 * MINUTE;
const MAX_PENDING = 8;
const BACKOFF_MINUTES = [5, 15, 45];
const PLATFORMS = {"www.reddit.com": "reddit", "x.com": "x"};
let active;
let redditLimit;

chrome.webRequest.onHeadersReceived.addListener(details => {
  if (details.statusCode !== 429 || details.tabId < 0) return;
  const now = Date.now();
  const header = details.responseHeaders?.find(item => item.name.toLowerCase() === "retry-after")?.value;
  const retryAt = /^\d+$/.test(header || "") ? now + Number(header) * 1000 : Date.parse(header);
  redditLimit = {at: now, retryAt: Math.max(redditLimit?.retryAt || 0, retryAt || 0)};
  chrome.storage.local.set({redditLimit}).catch(console.error);
}, {urls: ["https://www.reddit.com/*"], types: ["main_frame", "xmlhttprequest"]}, ["responseHeaders"]);

function syncRedditBackoff(state) {
  const limit = redditLimit;
  if (!limit || limit.at <= (state.redditLimitHandled || 0)) return false;
  if (!(state.nextScan.reddit > limit.at)) applyBackoff(state, "reddit", limit.at);
  state.nextScan.reddit = Math.max(state.nextScan.reddit || 0, limit.retryAt);
  state.redditLimitHandled = limit.at;
  return state.nextScan.reddit > Date.now();
}

function readPage() {
  const notice = [
    document.title,
    ...Array.from(document.querySelectorAll('main h1, main h2, main [role="alert"], body > h1, body > h2'))
      .filter(element => element.getBoundingClientRect().height)
      .slice(0, 12).map(element => element.innerText),
    ...(document.body?.innerText?.length < 500 ? [document.body.innerText] : []),
  ].join(" ");
  if (/\b429\b|too many requests|rate limit exceeded|you are being rate limited|blocked by network security|access denied|verify (you are|that you are) human|just a moment|security check/i.test(notice)) {
    return [{blocked: true}];
  }
  if (location.hostname === "www.reddit.com") {
    if (location.pathname.replace(/\/$/, "") === "/search") {
      const urls = Array.from(document.querySelectorAll('main a[href*="/comments/"]'))
        .filter(a => a.getBoundingClientRect().height && a.innerText.trim())
        .map(a => new URL(a.href))
        .filter(u => u.origin === location.origin && /^\/r\/\w+\/comments\/[a-z0-9]+(?:\/\w+)?\/?$/.test(u.pathname))
        .map(u => u.origin + u.pathname);
      return [...new Set(urls)].slice(0, 2).map(thread => ({thread}));
    }
    return Array.from(document.querySelectorAll("shreddit-comment")).flatMap(comment => {
      const text = comment.querySelector('[slot="comment"]')?.innerText?.trim();
      const path = comment.getAttribute("permalink");
      const timestamp = comment.querySelector("time")?.getAttribute("datetime");
      if (!comment.getBoundingClientRect().height || !text || !path || !timestamp ||
          /^(\[deleted\]|\[removed\])$/i.test(text) || /performed automatically/i.test(text) ||
          /^(automoderator|cricket-match)$/i.test(comment.getAttribute("author") || "")) return [];
      return [{platform: "reddit", url: new URL(path, location.origin).href,
        timestamp, threadTitle: document.querySelector("h1")?.innerText, text: text.slice(0, 4000), author: comment.getAttribute("author")}];
    }).slice(0, 80);
  }
  if (location.pathname.startsWith("/explore")) {
    const trends = Array.from(document.querySelectorAll('main [data-testid="trend"]'))
      .filter(node => node.getBoundingClientRect().height > 0)
      .flatMap(node => Array.from(node.innerText.matchAll(/#([\p{L}\p{N}_]{3,48})/gu), match => match[1]));
    return [...new Set(trends)].slice(0, 24).map(trend => ({trend}));
  }
  const match = location.pathname.match(/\/status\/(\d+)/);
  return Array.from(document.querySelectorAll('article[data-testid="tweet"]')).flatMap(post => {
    const text = post.querySelector('[data-testid="tweetText"]')?.innerText?.trim();
    const time = post.querySelector("time");
    const path = time?.closest("a")?.getAttribute("href");
    const id = path?.match(/^\/\w+\/status\/(\d+)$/)?.[1];
    if (!post.getBoundingClientRect().height || !text || !id || id === match?.[1]) return [];
    return [{platform: "x", url: new URL(path, location.origin).href,
      timestamp: new Date(Number((BigInt(id) >> 22n) + 1288834974657n)).toISOString(),
      text: text.slice(0, 4000), author: path.split("/")[1]}];
  }).slice(0, 80);
}

async function scanUrl(url) {
  const tab = await chrome.tabs.create({url, active: false});
  try {
    for (let i = 0; i < 12; i++) {
      await new Promise(resolve => setTimeout(resolve, 1200));
      try {
        const [{result}] = await chrome.scripting.executeScript({target: {tabId: tab.id}, func: readPage});
        if (result.length) return result;
      } catch {
        // Navigation, login redirects, and access restrictions can leave no readable document.
      }
    }
    return [];
  } finally {
    await chrome.tabs.remove(tab.id).catch(() => {});
  }
}

function run() {
  active ??= scanService().finally(() => { active = undefined; });
  return active;
}

chrome.alarms.onAlarm.addListener(event => {
  if (event.name === alarm) run().catch(console.error);
});
async function bridge(path, payload) {
  const response = await fetch("http://127.0.0.1:18746/" + path, {
    method: payload ? "POST" : "GET",
    credentials: "omit",
    headers: {"Authorization": "Bearer " + BRIDGE_TOKEN, "Content-Type": "application/json"},
    body: payload ? JSON.stringify(payload) : undefined,
    signal: AbortSignal.timeout(6000),
  });
  if (!response.ok) {
    const error = new Error("Icarus bridge returned " + response.status);
    error.status = response.status;
    throw error;
  }
  return response.json();
}

function chooseBatch(jobs, state, visited, now) {
  const batch = [];
  const capacity = Math.min(MAX_TABS, MAX_PENDING - state.outbox.length);
  for (let i = 0; i < capacity; i++) {
    const platforms = state.nextPlatform === "x" ? ["x", "reddit"] : ["reddit", "x"];
    const platform = platforms.find(site => !(state.nextScan[site] > now) &&
      (jobs.some(job => job.platform === site && !visited.has(job.url)) ||
       (site === "reddit" && state.threadQueue.some(job => !visited.has(job.url))) ||
       (site === "x" && now - state.trendScan >= TREND_INTERVAL)));
    if (!platform) break;

    let job;
    if (platform === "x" && now - state.trendScan >= TREND_INTERVAL) {
      state.trendScan = now;
      job = {url: "https://x.com/explore/tabs/trending", platform, explore: true};
    } else {
      const queueIndex = platform === "reddit" ? state.threadQueue.findIndex(item => !visited.has(item.url)) : -1;
      if (queueIndex !== -1) {
        [job] = state.threadQueue.splice(queueIndex, 1);
        job = {...job, platform};
      } else {
        const siteJobs = jobs.filter(item => item.platform === platform);
        const previous = siteJobs.findIndex(item => item.url === state.cursor[platform]?.url &&
          item.event === state.cursor[platform]?.event);
        for (let offset = 1; offset <= siteJobs.length; offset++) {
          const target = siteJobs[(previous + offset) % siteJobs.length];
          if (visited.has(target.url)) continue;
          job = target;
          state.cursor[platform] = target;
          break;
        }
      }
    }
    if (!job) break;
    visited.add(job.url);
    batch.push(job);
    state.nextPlatform = platform === "reddit" ? "x" : "reddit";
  }
  return batch;
}

function applyBackoff(state, platform, now) {
  const level = Math.min(state.blockLevel[platform] || 0, BACKOFF_MINUTES.length - 1);
  const minutes = BACKOFF_MINUTES[level];
  state.nextScan[platform] = now + minutes * MINUTE;
  state.blockLevel[platform] = Math.min(level + 1, BACKOFF_MINUTES.length - 1);
  return minutes;
}

async function flushCaptures(outbox) {
  let captured = 0;
  while (outbox.length) {
    try {
      await bridge("capture", outbox[0]);
    } catch (error) {
      if (error.status === 429 || !error.status || error.status >= 500) break;
      if (error.status !== 400) throw error;
      outbox.shift();
      await chrome.storage.local.set({outbox});
      continue;
    }
    captured += outbox.shift().rows.length;
    await chrome.storage.local.set({outbox});
  }
  return captured;
}

async function scanService() {
  const results = [];
  let captured = 0;
  const counts = {pages_opened: 0, pages_read: 0, pages_blocked: 0, reaction_candidates: 0, hashtags: 0};
  try {
    const saved = await chrome.storage.local.get(
      ["nextScan", "blockLevel", "cursor", "threadQueue", "outbox", "trends", "trendScan", "nextPlatform",
        "redditLimit", "redditLimitHandled"]);
    if (saved.redditLimit?.at > (redditLimit?.at || 0)) redditLimit = saved.redditLimit;
    delete saved.redditLimit;
    const state = Object.assign({
      nextScan: {}, blockLevel: {}, cursor: {}, threadQueue: [], outbox: [],
      trends: [], trendScan: 0, nextPlatform: "reddit",
    }, saved);
    if (!saved.blockLevel) {
      for (const [platform, deadline] of Object.entries(state.nextScan)) {
        if (deadline - Date.now() > MINUTE) applyBackoff(state, platform, Date.now());
      }
      await chrome.storage.local.set({nextScan: state.nextScan, blockLevel: state.blockLevel});
    }
    const trendQuery = new URLSearchParams();
    if (Date.now() - state.trendScan < 60 * MINUTE) {
      for (const trend of state.trends) trendQuery.append("tag", trend);
    }
    const jobs = (await bridge("targets?" + trendQuery)).flatMap(job => {
      const url = new URL(job.url);
      const platform = url.protocol === "https:" && PLATFORMS[url.hostname];
      return platform ? [{...job, platform}] : [];
    });
    const visited = new Set();
    const stopAt = Date.now() + 110_000;
    while (Date.now() < stopAt) {
      captured += await flushCaptures(state.outbox);
      if (syncRedditBackoff(state)) await chrome.storage.local.set(state);
      const batch = chooseBatch(jobs, state, visited, Date.now());
      if (!batch.length) break;
      await chrome.storage.local.set(state);
      const started = Date.now();
      counts.pages_opened += batch.length;
      const outcomes = await Promise.all(batch.map(async job => {
        try {
          return {job, rows: await scanUrl(job.url)};
        } catch (error) {
          return {job, rows: [], error: error.message};
        }
      }));
      const blocked = new Map();
      if (syncRedditBackoff(state)) {
        blocked.set("reddit", Math.ceil((state.nextScan.reddit - Date.now()) / MINUTE));
      }
      for (const {job, rows} of outcomes) {
        if (rows.some(row => row.blocked) && !blocked.has(job.platform)) {
          blocked.set(job.platform, applyBackoff(state, job.platform, Date.now()));
        }
      }
      for (const {job, rows, error} of outcomes) {
        const {event, url, platform, explore} = job;
        if (rows.some(row => row.blocked)) {
          counts.pages_blocked++;
          results.push({source: url, count: 0, error: `Site limit. Paused for ${blocked.get(platform)} min.`});
          continue;
        }
        if (error) {
          results.push({source: url, count: 0, error});
          continue;
        }
        if (rows.length) {
          counts.pages_read++;
          if (!blocked.has(platform)) state.blockLevel[platform] = 0;
        }
        if (explore) {
          state.trends = rows.filter(row => row.trend).map(row => row.trend);
          counts.hashtags += state.trends.length;
          results.push({source: url, count: state.trends.length});
          continue;
        }
        for (const {thread} of rows.filter(row => row.thread)) {
          if (state.threadQueue.length < 10 && !visited.has(thread) &&
              !state.threadQueue.some(entry => entry.event === event && entry.url === thread)) {
            state.threadQueue.push({event, url: thread});
          }
        }
        const reactions = rows.filter(row => row.url).slice(0, 50);
        counts.reaction_candidates += reactions.length;
        if (reactions.length) state.outbox.push({event, rows: reactions});
        results.push({source: url, count: reactions.length});
      }
      await chrome.storage.local.set(state);
      await chrome.storage.local.set({results, captured});
      const delay = BATCH_INTERVAL - (Date.now() - started);
      if (delay > 0) await new Promise(resolve => setTimeout(resolve, delay));
    }
    for (const [platform, deadline] of Object.entries(state.nextScan)) {
      if (deadline > Date.now()) {
        results.push({source: platform, count: 0, error: "Cooldown until " + new Date(deadline).toLocaleTimeString()});
      }
    }
    await chrome.storage.local.set({results, captured, lastRun: new Date().toISOString()});
    await bridge("scan", counts).catch(console.error);
  } catch (error) {
    await chrome.storage.local.set({results: [{source: "Icarus service", count: 0, error: error.message}]});
  }
}

async function schedule() {
  await chrome.alarms.create(alarm, {periodInMinutes: 0.5});
  run().catch(console.error);
}
chrome.runtime.onInstalled.addListener(schedule);
chrome.runtime.onStartup.addListener(schedule);
chrome.runtime.onMessage.addListener((message, sender, respond) => {
  if (sender.id !== chrome.runtime.id || message.type !== "run") return;
  run().catch(console.error);
  respond({ok: true});
});
