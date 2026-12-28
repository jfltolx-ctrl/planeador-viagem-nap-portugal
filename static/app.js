'use strict';
/* Planeador estático: cálculo no browser sobre JSON particionado por rede.
   Formatos gerados por build_static.py (ver docstring desse ficheiro). */
const $ = id => document.getElementById(id);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c =>
  ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const norm = s => String(s || '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
const fmt = s => s == null ? '' :
  String(Math.floor(s / 3600)).padStart(2, '0') + ':' + String(Math.floor(s % 3600 / 60)).padStart(2, '0');

let manifest = null, stops = null, stopNorm = null, grid = null;
const feedCache = new Map();      // feedId -> dados da rede
const depIndexCache = new Map();  // feedId|yyyymmdd -> Map(stopIdx -> [[dep,trip,pos],...])
let chosen = {from: null, to: null};

async function loadManifest() {
  if (!manifest) manifest = await (await fetch('data/manifest.json')).json();
  return manifest;
}
async function loadStops() {
  if (stops) return stops;
  const doc = await (await fetch('data/stops.json')).json();
  stops = doc.stops;
  stopNorm = stops.map(s => norm(s[2]));
  grid = new Map();
  stops.forEach((s, i) => {
    if (s[3] == null) return;
    const key = Math.floor(s[3] * 100) + ',' + Math.floor(s[4] * 100);
    if (!grid.has(key)) grid.set(key, []);
    grid.get(key).push(i);
  });
  return stops;
}
async function loadFeed(feedId) {
  if (!feedCache.has(feedId)) {
    const meta = manifest.feeds.find(f => f.id === feedId);
    feedCache.set(feedId, await (await fetch(meta.file)).json());
  }
  return feedCache.get(feedId);
}
function haversine(lat1, lon1, lat2, lon2) {
  const R = 6371000, p = Math.PI / 180;
  const h = Math.sin((lat2 - lat1) * p / 2) ** 2 +
    Math.cos(lat1 * p) * Math.cos(lat2 * p) * Math.sin((lon2 - lon1) * p / 2) ** 2;
  return 2 * R * Math.asin(Math.sqrt(h));
}
function nearbyStops(lat, lon, maxM) {
  const out = [], clat = Math.floor(lat * 100), clon = Math.floor(lon * 100);
  for (let a = clat - 1; a <= clat + 1; a++)
    for (let b = clon - 1; b <= clon + 1; b++)
      for (const i of grid.get(a + ',' + b) || []) {
        const s = stops[i], d = haversine(lat, lon, s[3], s[4]);
        if (d <= maxM) out.push({idx: i, dist: d});
      }
  return out.sort((x, y) => x.dist - y.dist);
}

function activeServices(feed, dateStr) {
  const ymd = dateStr.replaceAll('-', '');
  const wd = (new Date(dateStr + 'T12:00:00').getDay() + 6) % 7; // segunda=0
  const active = new Set();
  feed.services.forEach(([days, start, end], i) => {
    if (days[wd] === '1' && (!start || start <= ymd) && (!end || end >= ymd)) active.add(i);
  });
  for (const [svc, exc] of feed.exceptions[ymd] || [])
    exc === 1 ? active.add(svc) : active.delete(svc);
  return active;
}
function departureIndex(feedId, feed, dateStr) {
  const key = feedId + '|' + dateStr;
  if (depIndexCache.has(key)) return depIndexCache.get(key);
  const active = activeServices(feed, dateStr);
  const index = new Map();
  feed.trips.forEach((group, gi) => {
    if (!active.has(group[1])) return;
    const pattern = feed.patterns[group[0]];
    for (const base of group[4])
      pattern.forEach(([stopIdx, , depOff], pos) => {
        if (depOff == null || pos === pattern.length - 1) return;
        if (!index.has(stopIdx)) index.set(stopIdx, []);
        index.get(stopIdx).push([base + depOff, gi, pos, base]);
      });
  });
  for (const list of index.values()) list.sort((a, b) => a[0] - b[0]);
  depIndexCache.set(key, index);
  return index;
}
function legInfo(feedId, feed, group, base, fromPos, toPos, fromName, toName) {
  const pattern = feed.patterns[group[0]];
  const route = group[2] >= 0 ? feed.routes[group[2]] : ['', ''];
  return {feed: feedId, route: route[0] || route[1],
          headsign: feed.headsigns[group[3]] || '',
          from: fromName, to: toName,
          depart: base + (pattern[fromPos][2] ?? pattern[fromPos][1] ?? 0),
          arrive: base + (pattern[toPos][1] ?? pattern[toPos][2] ?? 0)};
}

function clusterName(name) {
  // "Odivelas (Metro) P4" e "Odivelas (Metro) P8" são cais da mesma estação
  return norm(name).replace(/\([^)]*\)/g, ' ').replace(/\bp\d+\b/g, ' ')
    .replace(/\s+/g, ' ').trim();
}
function stopCluster(stop) {
  // Plataformas/cais da mesma paragem: mesmo nome-base e rede, até 500 m.
  // Evita escolher uma estação-pai sem horários ou o cais errado.
  const name = clusterName(stop[2]);
  return stops.filter(s => s[0] === stop[0] && clusterName(s[2]) === name &&
    (s[3] == null || stop[3] == null || haversine(stop[3], stop[4], s[3], s[4]) <= 500));
}
async function plan(fromStop, toStop, dateStr, after) {
  const fromFeedId = manifest.feeds[fromStop[0]].id;
  const toFeedId = manifest.feeds[toStop[0]].id;
  const fromFeed = await loadFeed(fromFeedId);
  const fromIndex = departureIndex(fromFeedId, fromFeed, dateStr);
  const destLocal = new Set(stopCluster(toStop).map(s => s[5]));
  const departures = stopCluster(fromStop)
    .flatMap(s => fromIndex.get(s[5]) || [])
    .filter(d => d[0] >= after).sort((a, b) => a[0] - b[0]);
  const results = [], seen = new Set();
  const push = r => {
    const key = r.legs.map(l => l.feed + l.depart + l.from + l.to).join('|');
    if (!seen.has(key)) { seen.add(key); results.push(r); }
  };

  // Diretos
  for (const [dep, ti, pos, base] of departures.slice(0, 400)) {
    if (fromFeedId !== toFeedId) break;
    const trip = fromFeed.trips[ti], pattern = fromFeed.patterns[trip[0]];
    const hitPos = pattern.findIndex((p, i) => i > pos && destLocal.has(p[0]));
    if (hitPos > pos) {
      const leg = legInfo(fromFeedId, fromFeed, trip, base, pos, hitPos, fromStop[2], toStop[2]);
      push({depart: leg.depart, arrive: leg.arrive, transfers: 0, legs: [leg]});
      if (results.length >= 5) break;
    }
  }
  if (results.length >= 5) return results.sort((a, b) => a.arrive - b.arrive);

  // Um transbordo: recolher candidatos (paragem de saída, paragem próxima)
  const candidates = [];
  for (const [dep, ti, pos, base] of departures.slice(0, 80)) {
    const trip = fromFeed.trips[ti], pattern = fromFeed.patterns[trip[0]];
    for (let p = pos + 1; p < Math.min(pattern.length, pos + 61); p++) {
      const [stopIdx, arrOff] = pattern[p];
      if (arrOff == null) continue;
      const exitGlobal = stopGlobalIndex(fromStop[0], stopIdx);
      if (exitGlobal == null) continue;
      const exit = stops[exitGlobal];
      const arrive = base + arrOff;
      // Até 3 paragens próximas por rede (senão dezenas de cais da mesma
      // rede escondem a estação de metro/comboio ao lado)
      const perFeed = {}, nearList = [];
      for (const near of nearbyStops(exit[3], exit[4], 600)) {
        const fid = stops[near.idx][0];
        perFeed[fid] = (perFeed[fid] || 0) + 1;
        if (perFeed[fid] <= 3) nearList.push(near);
        if (nearList.length >= 24) break;
      }
      for (const near of nearList) {
        const walkSec = Math.round(near.dist / 1.2);
        candidates.push({trip, base, pos, exitPos: p, exit, nearStop: stops[near.idx],
                         walkM: Math.round(near.dist), ready: arrive + walkSec + 120,
                         arrive});
      }
    }
  }
  // Priorizar transbordos para a rede de destino (senão candidatos de redes
  // intermédias consomem o limite de avaliação antes da ligação útil)
  candidates.sort((a, b) =>
    (manifest.feeds[a.nearStop[0]].id === toFeedId ? 0 : 1) -
    (manifest.feeds[b.nearStop[0]].id === toFeedId ? 0 : 1) || a.ready - b.ready);
  // Limitar redes adicionais descarregadas (origem/destino sempre incluídas)
  const allowedFeeds = new Set([fromFeedId, toFeedId]);
  for (const cand of candidates) {
    const fid = manifest.feeds[cand.nearStop[0]].id;
    if (!allowedFeeds.has(fid) && allowedFeeds.size < 5) allowedFeeds.add(fid);
  }
  const feedData = {};
  for (const fid of allowedFeeds) feedData[fid] = await loadFeed(fid);

  let evaluated = 0;
  for (const cand of candidates) {
    if (evaluated++ > 2000 || results.length >= 12) break;
    const fid = manifest.feeds[cand.nearStop[0]].id;
    if (!allowedFeeds.has(fid)) continue;
    const feed = feedData[fid];
    const index = departureIndex(fid, feed, dateStr);
    const deps = (index.get(cand.nearStop[5]) || [])
      .filter(d => d[0] >= cand.ready && d[0] <= cand.ready + 3 * 3600).slice(0, 40);
    for (const [dep2, ti2, pos2, base2] of deps) {
      if (fid !== toFeedId) break;
      const trip2 = feed.trips[ti2], pattern2 = feed.patterns[trip2[0]];
      const hitPos = pattern2.findIndex((p, i) => i > pos2 && destLocal.has(p[0]));
      if (hitPos <= pos2) continue;
      const leg1 = legInfo(fromFeedId, fromFeed, cand.trip, cand.base, cand.pos, cand.exitPos,
                           fromStop[2], cand.exit[2]);
      const leg2 = legInfo(fid, feed, trip2, base2, pos2, hitPos, cand.nearStop[2], toStop[2]);
      leg2.walk_m = cand.walkM;
      push({depart: leg1.depart, arrive: leg2.arrive, transfers: 1, legs: [leg1, leg2]});
      break; // primeira ligação útil por candidato
    }
  }
  return results.sort((a, b) => a.arrive - b.arrive || a.depart - b.depart).slice(0, 5);
}
// Índice global a partir de (feedIdx, índice local): as paragens estão
// agrupadas por rede na ordem do manifest.
let feedOffsets = null;
function stopGlobalIndex(feedIdx, localIdx) {
  if (!feedOffsets) {
    feedOffsets = new Array(manifest.feeds.length).fill(null);
    stops.forEach((s, i) => { if (feedOffsets[s[0]] === null) feedOffsets[s[0]] = i - s[5]; });
  }
  const idx = feedOffsets[feedIdx] + localIdx;
  return stops[idx] && stops[idx][0] === feedIdx && stops[idx][5] === localIdx ? idx : null;
}

function autocomplete(input, sug, key) {
  let timer = null;
  input.addEventListener('input', () => {
    chosen[key] = null;
    clearTimeout(timer);
    if (input.value.length < 2) { sug.innerHTML = ''; return; }
    timer = setTimeout(async () => {
      await loadManifest(); await loadStops();
      const q = norm(input.value), hits = [];
      for (let i = 0; i < stops.length && hits.length < 200; i++)
        if (stopNorm[i].includes(q)) hits.push(i);
      hits.sort((a, b) => (stopNorm[a].startsWith(q) ? 0 : 1) - (stopNorm[b].startsWith(q) ? 0 : 1)
                          || (stops[b][6] || 0) - (stops[a][6] || 0)
                          || stops[a][2].length - stops[b][2].length);
      sug.innerHTML = '';
      hits.slice(0, 20).forEach(i => {
        const s = stops[i], b = document.createElement('button');
        b.textContent = `${s[2]} — ${manifest.feeds[s[0]].name}`;
        b.onclick = () => { chosen[key] = s; input.value = s[2]; sug.innerHTML = ''; };
        sug.appendChild(b);
      });
    }, 150);
  });
}
autocomplete($('from'), $('fromSug'), 'from');
autocomplete($('to'), $('toSug'), 'to');
$('date').value = new Date().toISOString().slice(0, 10);
$('go').onclick = async () => {
  if (!chosen.from || !chosen.to) {
    $('results').innerHTML = '<p>Escolha origem e destino das sugestões.</p>'; return;
  }
  $('results').innerHTML = '<p>A calcular no browser…</p>';
  try {
    await loadManifest(); await loadStops();
    const [h, m] = ($('time').value || '08:00').split(':').map(Number);
    const itineraries = await plan(chosen.from, chosen.to, $('date').value, h * 3600 + m * 60);
    $('results').innerHTML = itineraries.length ? itineraries.map(i =>
      `<div class="card"><strong>${fmt(i.depart)} → ${fmt(i.arrive)}</strong> (${i.transfers ? '1 transbordo' : 'direto'})` +
      i.legs.map(l => `<div>${fmt(l.depart)} ${esc(l.from)} → ${fmt(l.arrive)} ${esc(l.to)} · linha ${esc(l.route || '')} ${l.headsign ? '(' + esc(l.headsign) + ')' : ''} · ${esc(l.feed)}${l.walk_m ? ` · caminhada ${l.walk_m} m` : ''}</div>`).join('') + '</div>'
    ).join('') : '<p>Sem itinerários diretos ou com um transbordo nos dados integrados para essa data/hora. ' +
      'Verifique a validade dos feeds em «Cobertura e fontes».</p>';
  } catch (e) {
    $('results').innerHTML = '<p>Erro ao carregar dados: ' + esc(e.message) + '</p>';
  }
};

const COLORS = ['#1f77b4','#d62728','#2ca02c','#9467bd','#ff7f0e','#17becf','#8c564b','#e377c2','#7f7f7f','#bcbd22','#393b79','#637939','#8c6d31','#843c39'];
let cells = [], feedColor = {};
async function loadCoverage() {
  await loadManifest();
  $('buildInfo').textContent =
    `Dados gerados em ${manifest.generatedAt.slice(0, 10)}: ${manifest.totals.feeds} redes, ` +
    `${manifest.totals.stops} paragens, ${manifest.totals.catalogRecords} registos do catálogo NAP.`;
  const r = await (await fetch('data/coverage.json')).json();
  cells = r.cells;
  manifest.feeds.forEach((f, i) => {
    feedColor[f.id] = COLORS[i % COLORS.length];
    const o = document.createElement('option');
    o.value = f.id; o.textContent = f.name; $('feedFilter').appendChild(o);
  });
  $('feeds').innerHTML = manifest.feeds.map(f =>
    `<div class="card"><span style="color:${feedColor[f.id]}">●</span> <strong>${esc(f.name)}</strong> (${esc(f.mode)}) — ${esc(f.status)}` +
    `<br><small>${f.stops || 0} paragens · ${f.routes || 0} linhas · validade ${esc(f.feedStart || '?')} a ${esc(f.feedEnd || '?')} · última sincronização ${esc(f.lastSync || '—')}</small></div>`).join('');
  draw();
}
function draw() {
  const cv = $('map'), ctx = cv.getContext('2d'), filter = $('feedFilter').value;
  ctx.clearRect(0, 0, cv.width, cv.height);
  const lonMin = -31.5, lonMax = -6, latMin = 32, latMax = 42.3;
  const X = lon => (lon - lonMin) / (lonMax - lonMin) * cv.width;
  const Y = lat => cv.height - (lat - latMin) / (latMax - latMin) * cv.height;
  cells.filter(c => !filter || manifest.feeds[c[2]].id === filter).forEach(c => {
    ctx.fillStyle = feedColor[manifest.feeds[c[2]].id] || '#333'; ctx.globalAlpha = .75;
    ctx.beginPath(); ctx.arc(X(c[1]), Y(c[0]), Math.min(14, 2 + Math.sqrt(c[3])), 0, 7); ctx.fill();
  });
  ctx.globalAlpha = 1; ctx.fillStyle = '#333'; ctx.font = '13px system-ui';
  ctx.fillText('Açores', X(-28.5), Y(39.3));
  ctx.fillText('Madeira', X(-17.2), Y(33.1));
  ctx.fillText('Portugal continental', X(-9.6), Y(41.9));
}
$('feedFilter').onchange = draw;
$('map').onclick = e => {
  const r = $('map').getBoundingClientRect();
  const lon = -31.5 + (e.clientX - r.left) / r.width * 25.5;
  const lat = 42.3 - (e.clientY - r.top) / r.height * 10.3;
  const near = cells.filter(c => Math.abs(c[0] - lat) < .12 && Math.abs(c[1] - lon) < .12)
    .sort((a, b) => b[3] - a[3]).slice(0, 5);
  $('mapInfo').textContent = near.length
    ? near.map(c => `${manifest.feeds[c[2]].id}: ${c[3]} paragens`).join(' · ')
    : 'Sem cobertura integrada/catalogada nos dados usados nesta zona.';
};
loadCoverage();

let terrData = [];
async function loadTerritories() {
  const r = await (await fetch('data/territories.json')).json();
  terrData = r.entities; renderTerritories();
}
function renderTerritories() {
  const q = norm($('terrSearch').value), t = $('terrType').value;
  const rows = terrData.filter(e => (!t || e.type === t) && norm(e.name).includes(q));
  $('territories').innerHTML =
    '<table><tr><th align="left">Entidade</th><th>Paragens</th><th>Linhas</th><th>Redes</th><th>%</th><th>Paragens/100 km²</th></tr>' +
    rows.map(e => `<tr><td>${esc(e.name)} <small>(${esc(e.type)})</small>${e.label ? ` <small>— ${esc(e.label)}</small>` : ''}` +
      (e.subareas && e.subareas.length ? `<br><small>${e.subareas.map(sa => `${esc(sa.label)}: ${sa.stops}`).join(' · ')}</small>` : '') +
      `</td><td align="center">${e.stops}</td><td align="center">${e.routes}</td><td align="center">${e.networks}</td>` +
      `<td align="center">${e.sharePct}</td><td align="center">${e.densityPer100Km2 ?? '—'}</td></tr>`).join('') + '</table>';
}
$('terrSearch').oninput = renderTerritories;
$('terrType').onchange = renderTerritories;
loadTerritories();

async function loadInterop() {
  const r = await (await fetch('data/interoperability.json')).json();
  $('interop').innerHTML =
    `<div class="card"><strong>${r.catalogCount} registos</strong> do catálogo NAP · <strong>${r.integratedCount} redes integradas</strong>` +
    r.checks.map(ch => `<div><small>${esc(ch.label)}: ${ch.present}/${ch.total} — ${esc(ch.note)}</small></div>`).join('') +
    '<div><strong>Lacunas:</strong></div>' + r.gaps.map(g => `<div><small>· ${esc(g)}</small></div>`).join('') +
    '<div><strong>Campos GTFS (evidência NeTEx):</strong></div>' +
    r.fieldStats.map(f => `<div><small>${esc(f.label)}: ${f.present}/${f.total}</small></div>`).join('') + '</div>';
}
loadInterop();
