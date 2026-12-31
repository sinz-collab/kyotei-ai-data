// Build a lightweight daily score snapshot from immutable public source data.
// The pinned site script is the canonical scoring implementation; keep its ref
// in sync when scoring rules (not rendering) change.
import { execFileSync } from 'node:child_process';
import vm from 'node:vm';
import { setTimeout as sleep } from 'node:timers/promises';

const repo = process.env.GITHUB_REPOSITORY || 'sinz-collab/kyotei-ai-data';
const token = process.env.GH_TOKEN;
const branch = 'scores-public';
const path = 'data/scores/latest.json';
const rulesRef = '5dac3a7d64b2e74edb9aa6e82b8b38c0adc58858';
const sourceRef = execFileSync('git', ['rev-parse', 'HEAD'], { encoding: 'utf8' }).trim();
const rawBase = 'https://raw.githubusercontent.com/' + repo + '/' + sourceRef + '/data/';
const apiUrl = 'https://api.github.com/repos/' + repo + '/contents/' + path;
const apiHeaders = { Authorization: 'Bearer ' + token, Accept: 'application/vnd.github+json',
  'X-GitHub-Api-Version': '2022-11-28' };
async function get(url, options = {}, allowMissing = false) {
  let last;
  for (let attempt = 0; attempt < 3; attempt++) {
    try {
      const r = await fetch(url, { ...options, signal: AbortSignal.timeout(30000) });
      if (r.status === 404 && allowMissing) return null;
      if (!r.ok) throw new Error('HTTP ' + r.status + ' ' + url);
      return r;
    } catch (error) {
      last = error;
      if (attempt < 2) await sleep(500 * (attempt + 1));
    }
  }
  throw last;
}
async function rawJson(relative, optional = false) {
  const r = await get(rawBase + relative, {}, optional);
  return r ? r.json() : null;
}
function jstToday() {
  return new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Tokyo', year: 'numeric', month: '2-digit', day: '2-digit' }).format(new Date());
}
function signature(venue, date) {
  const paths = [...new Set([venue.dataPath, venue.latestPath].filter(Boolean))].map(p => 'data/' + p);
  for (let i = 1; i <= 12; i++) paths.push('data/live/' + date + '/' + venue.slug + '/' + String(i).padStart(2,'0') + '/result.json');
  return execFileSync('git', ['ls-tree', '-r', 'HEAD', '--', ...paths], { encoding: 'utf8' }).trim();
}
async function main() {
  if (!token) throw new Error('GH_TOKEN required');
  const manifest = await rawJson('manifest.json');
  const date = jstToday();
  if (manifest.date !== date) { console.log('Waiting for today’s manifest:', manifest.date); return; }
  const previousResponse = await get(apiUrl + '?ref=' + branch, { headers: apiHeaders }, true);
  const previousFile = previousResponse ? await previousResponse.json() : null;
  let previous = null;
  if (previousFile) {
    // Request raw content through the download URL if the contents API omitted it.
    const raw = previousFile.content ? Buffer.from(previousFile.content,'base64').toString('utf8') :
      await (await get(previousFile.download_url)).text();
    previous = JSON.parse(raw);
  }
  const rules = await (await get('https://raw.githubusercontent.com/sinz-collab/kyotei-ai-site/' + rulesRef + '/scores.js')).text();
  const context = vm.createContext({
    Intl, Date, console,
    fetchJson: p => rawJson(p),
    fetchLiveJson: p => rawJson('live/' + p, true),
  });
  vm.runInContext(rules, context, { filename: 'canonical-scores.js', timeout: 1000 });
  const venues = (manifest.venues || []).filter(v => v.open && v.date === date);
  const output = [];
  // Bounded concurrency; only venues whose published payload/result blobs changed
  // are read and recalculated.
  for (let i = 0; i < venues.length; i += 3) {
    output.push(...await Promise.all(venues.slice(i, i+3).map(async venue => {
      const key = signature(venue, date);
      const old = previous?.date === date && previous?.rulesRef === rulesRef &&
        previous.venues?.find(v => v.venue.slug === venue.slug);
      if (old && old.signature === key && !old.failed) return { ...old, venue: { slug: venue.slug, name: venue.name } };
      const computed = await context.loadScoresVenue(venue, date);
      // An unavailable source is not a new result. Do not overwrite a valid snapshot.
      if (computed.failed) throw new Error('Incomplete score input: ' + venue.slug);
      if (computed.rows.length !== 12) throw new Error('Invalid score rows: ' + venue.slug);
      return { venue: { slug: venue.slug, name: venue.name }, rows: computed.rows, failed: false, signature: key };
    })));
  }
  const snapshot = { version: 1, date, updatedAt: new Date().toISOString(), sourceRef, rulesRef, venues: output };
  // Strip source signatures from the browser payload? Keep blob keys for incremental
  // reuse. Their total size is small relative to the daily venue JSONs.
  const content = JSON.stringify(snapshot);
  if (content.length > 500000) throw new Error('Score snapshot unexpectedly large');
  const response = await get(apiUrl, { method: 'PUT', headers: { ...apiHeaders, 'Content-Type': 'application/json' },
    body: JSON.stringify({ message: 'Update score snapshot ' + date, content: Buffer.from(content).toString('base64'),
      branch, ...(previousFile ? { sha: previousFile.sha } : {}) }) });
  const published = await response.json();
  console.log('Published', output.length, 'venues,', Buffer.byteLength(content), 'bytes:', published.commit?.sha);
}
main().catch(error => { console.error(error); process.exitCode = 1; });
