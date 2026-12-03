importScripts("bridge-config.js");
const alarm = "icarus-fixed-list";
const MINUTE = 60_000;
const SITE_INTERVAL_MINUTES = 1;
const SITE_INTERVAL = SITE_INTERVAL_MINUTES * MINUTE;
const BLOCK_INTERVAL = 60 * MINUTE;
const PLATFORMS = {"www.reddit.com": "reddit", "x.com": "x"};
let active;

function readPage() {
  const notice = [
    document.title,
    ...Array.from(document.querySelectorAll('main h1, main h2, main [role="alert"], body > h1, body > h2'))
      .filter(element => element.getBoundingClientRect().height)
      .slice(0, 12).map(element => element.innerText),
  ].join(" ");
  if (/too many requests|rate limit exceeded|you are being rate limited|blocked by network security|access denied|verify (you are|that you are) human|just a moment|security check/i.test(notice)) {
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

function selectTarget(jobs, platform, cursor) {
  const candidates = jobs.filter(job => PLATFORMS[new URL(job.url).hostname] === platform);
  const index = candidates.findIndex(job => job.url === cursor?.url && job.event === cursor?.event);
  return candidates[(index + 1) % candidates.length];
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
  const scanCounts = {pages_opened: 0, pages_read: 0, pages_blocked: 0, reaction_candidates: 0, hashtags: 0};
  try {
    const {nextScan = {}, cursor = {}, threadQueue = [], outbox = [], trends = [], trendScan = 0} =
      await chrome.storage.local.get(["nextScan", "cursor", "threadQueue", "outbox", "trends", "trendScan"]);
    captured += await flushCaptures(outbox);
    const trendQuery = new URLSearchParams();
    if (Date.now() - trendScan < 60 * MINUTE) {
      for (const trend of trends) trendQuery.append("tag", trend);
    }
    const jobs = await bridge("targets?" + trendQuery);
    for (const platform of ["reddit", "x"]) {
      if (nextScan[platform] > Date.now()) {
        results.push({source: platform, count: 0, error: "Cooldown until " + new Date(nextScan[platform]).toLocaleTimeString()});
        continue;
      }
      if (outbox.length >= 8) break;
      const queued = platform === "reddit" ? threadQueue.shift() : undefined;
      const explore = platform === "x" && Date.now() - trendScan >= 15 * MINUTE;
      const job = explore ? {url: "https://x.com/explore/tabs/trending"} :
        queued || selectTarget(jobs, platform, cursor[platform]);
      if (!job) continue;
      const {event, url} = job;
      nextScan[platform] = Date.now() + SITE_INTERVAL;
      if (!queued && !explore) cursor[platform] = job;
      await chrome.storage.local.set({nextScan, cursor, threadQueue});
      try {
        if (explore) await chrome.storage.local.set({trendScan: Date.now()});
        scanCounts.pages_opened++;
        const rows = await scanUrl(url);
        if (rows.length) scanCounts.pages_read++;
        if (rows.some(row => row.blocked)) {
          scanCounts.pages_blocked++;
          scanCounts.pages_read--;
          nextScan[platform] = Date.now() + BLOCK_INTERVAL;
          await chrome.storage.local.set({nextScan});
          results.push({source: url, count: 0, error: "Site access limited. Paused for one hour."});
          continue;
        }
        if (explore) {
          const tags = rows.filter(row => row.trend).map(row => row.trend);
          scanCounts.hashtags += tags.length;
          await chrome.storage.local.set({trends: tags});
          results.push({source: url, count: tags.length});
          continue;
        }
        for (const {thread} of rows.filter(row => row.thread)) {
          if (threadQueue.length < 10 && !threadQueue.some(entry => entry.event === event && entry.url === thread)) {
            threadQueue.push({event, url: thread});
          }
        }
        const reactions = rows.filter(row => row.url).slice(0, 50);
        scanCounts.reaction_candidates += reactions.length;
        if (reactions.length) outbox.push({event, rows: reactions});
        await chrome.storage.local.set({outbox, threadQueue});
        captured += await flushCaptures(outbox);
        results.push({source: url, count: reactions.length});
      } catch (error) {
        results.push({source: url, count: 0, error: error.message});
      }
    }
    await chrome.storage.local.set({results, captured, lastRun: new Date().toISOString()});
    await bridge("scan", scanCounts).catch(console.error);
  } catch (error) {
    await chrome.storage.local.set({results: [{source: "Icarus service", count: 0, error: error.message}]});
  }
}

async function schedule() {
  await chrome.alarms.create(alarm, {periodInMinutes: SITE_INTERVAL_MINUTES});
  run().catch(console.error);
}
chrome.runtime.onInstalled.addListener(schedule);
chrome.runtime.onStartup.addListener(schedule);
chrome.runtime.onMessage.addListener((message, sender, respond) => {
  if (sender.id !== chrome.runtime.id || message.type !== "run") return;
  run().catch(console.error);
  respond({ok: true});
});
