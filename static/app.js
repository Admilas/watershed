'use strict';

// ------------------------------------------------------------ helpers

const $ = id => document.getElementById(id);

function esc(v) {
    return String(v ?? '').replace(/[&<>"']/g, c =>
        ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

function num(v, unit = '', digits = 0) {
    if (v === null || v === undefined || Number.isNaN(v)) return '–';
    return `${Number(v).toFixed(digits)}${unit ? ' ' + unit : ''}`;
}

function parsePoint(text) {
    const m = /^\s*(-?\d+(?:\.\d+)?)\s*[, ]\s*(-?\d+(?:\.\d+)?)\s*$/.exec(text || '');
    if (!m) return null;
    const lat = +m[1], lon = +m[2];
    if (Math.abs(lat) > 90 || Math.abs(lon) > 180) return null;
    return [lat, lon];
}

// ------------------------------------------------------------ map

const DEFAULT_VIEW = [[47.5, -121.6], 8];
let map, pin, catchmentLayer;

function setupMap() {
    map = L.map('map').setView(...DEFAULT_VIEW);
    L.tileLayer('https://basemap.nationalmap.gov/arcgis/rest/services/USGSTopo/MapServer/tile/{z}/{y}/{x}', {
        maxZoom: 16,
        attribution: 'Basemap: <a href="https://www.usgs.gov/programs/national-geospatial-program/national-map">USGS The National Map</a>',
    }).addTo(map);
    map.on('click', e => setPoint(e.latlng.lat, e.latlng.lng, { pan: false }));
}

function setPoint(lat, lon, { pan = true, fromInput = false } = {}) {
    const ll = [lat, lon];
    if (!pin) {
        pin = L.marker(ll, { draggable: true }).addTo(map);
        pin.on('dragend', () => {
            const p = pin.getLatLng();
            setPoint(p.lat, p.lng, { pan: false });
        });
    } else {
        pin.setLatLng(ll);
    }
    if (!fromInput) $('point').value = `${lat.toFixed(6)}, ${lon.toFixed(6)}`;
    if (pan) map.setView(ll, Math.max(map.getZoom(), 12));
    const url = new URL(location);
    url.searchParams.set('lat', lat.toFixed(6));
    url.searchParams.set('lon', lon.toFixed(6));
    history.replaceState(null, '', url);
}

function showCatchment(geojson) {
    if (catchmentLayer) map.removeLayer(catchmentLayer);
    catchmentLayer = L.geoJSON(geojson, {
        style: { color: '#0277bd', weight: 2, fillColor: '#29b6f6', fillOpacity: 0.2 },
    }).addTo(map);
    map.fitBounds(catchmentLayer.getBounds(), { padding: [16, 16] });
}

// ------------------------------------------------------------ RopeWiki typeahead

let ropewikiTitle = null;

function setupTypeahead() {
    const input = $('point'), list = $('suggestions');
    let items = [], active = -1, timer = null, seq = 0;

    const hide = () => { list.hidden = true; active = -1; };

    function render() {
        list.innerHTML = items.map((it, i) =>
            `<li role="option" data-i="${i}" class="${i === active ? 'active' : ''}">${esc(it.title)}</li>`).join('');
        list.hidden = items.length === 0;
    }

    async function choose(i) {
        const it = items[i];
        hide();
        if (!it) return;
        input.value = it.title;
        try {
            const r = await fetch('/api/ropewiki/coords?title=' + encodeURIComponent(it.title));
            const d = await r.json();
            if (!r.ok) throw new Error(d.error || r.status);
            ropewikiTitle = it.title;
            if (!$('name').value) $('name').value = it.title;
            setPoint(d.lat, d.lon);
            $('picked').innerHTML = `RopeWiki: <a href="${esc(it.url)}" target="_blank" rel="noopener">${esc(it.title)}</a>`;
            $('picked').hidden = false;
        } catch (e) {
            $('picked').textContent = `Couldn't get coordinates for ${it.title} from RopeWiki (${e.message}). Enter lat, lon instead.`;
            $('picked').hidden = false;
        }
    }

    input.addEventListener('input', () => {
        const pt = parsePoint(input.value);
        if (pt) {
            hide();
            ropewikiTitle = null;
            $('picked').hidden = true;
            setPoint(pt[0], pt[1], { fromInput: true });
            return;
        }
        clearTimeout(timer);
        const q = input.value.trim();
        if (q.length < 2) { items = []; render(); return; }
        timer = setTimeout(async () => {
            const mine = ++seq;
            try {
                const r = await fetch('/api/ropewiki/search?q=' + encodeURIComponent(q));
                const d = await r.json();
                if (mine !== seq) return;
                items = d.results || [];
                active = -1;
                render();
            } catch { /* RopeWiki unreachable: coordinates still work */ }
        }, 250);
    });

    input.addEventListener('keydown', e => {
        if (list.hidden) return;
        if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
            e.preventDefault();
            active = (active + (e.key === 'ArrowDown' ? 1 : items.length - 1)) % items.length;
            render();
        } else if (e.key === 'Enter' && active >= 0) {
            e.preventDefault();
            choose(active);
        } else if (e.key === 'Escape') {
            hide();
        }
    });
    list.addEventListener('mousedown', e => {
        const li = e.target.closest('li');
        if (li) { e.preventDefault(); choose(+li.dataset.i); }
    });
    input.addEventListener('blur', () => setTimeout(hide, 150));
}

// ------------------------------------------------------------ run

function logLine(text, cls = '') {
    const li = document.createElement('li');
    li.textContent = text;
    if (cls) li.className = cls;
    $('log').appendChild(li);
    $('log').hidden = false;
    $('log').scrollTop = $('log').scrollHeight;
}

async function submit(e) {
    e.preventDefault();
    const pt = parsePoint($('point').value) || (pin && [pin.getLatLng().lat, pin.getLatLng().lng]);
    if (!pt) {
        logLine('Enter coordinates as "lat, lon", pick a RopeWiki canyon, or click the map.', 'error');
        return;
    }
    const body = {
        lat: pt[0], lon: pt[1],
        name: $('name').value.trim(),
        ropewiki_title: ropewikiTitle,
        dem: $('dem').value,
        snap: $('snap').checked,
        expand: +$('expand').value,
        flow: $('flow').checked,
        gauge_radius_km: +$('gauge_radius_km').value,
        exponent: +$('exponent').value,
        days: +$('days').value,
        snow_box: $('snow_box').checked,
        snow_area_mi2: +$('snow_area_mi2').value,
        snow_date: $('snow_date').value || null,
        geology: $('geology').checked,
    };
    const url = new URL(location);
    if (body.name) url.searchParams.set('name', body.name); else url.searchParams.delete('name');
    history.replaceState(null, '', url);

    $('go').disabled = true;
    $('go').textContent = 'Working…';
    $('log').innerHTML = '';
    $('result').hidden = true;

    try {
        const resp = await fetch('/api/run', {
            method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
        });
        if (!resp.ok) {
            const d = await resp.json().catch(() => ({}));
            throw new Error(d.error || `server returned ${resp.status}`);
        }
        const reader = resp.body.getReader(), dec = new TextDecoder();
        let buf = '';
        for (;;) {
            const { value, done } = await reader.read();
            if (done) break;
            buf += dec.decode(value, { stream: true });
            let nl;
            while ((nl = buf.indexOf('\n')) >= 0) {
                const line = buf.slice(0, nl).trim();
                buf = buf.slice(nl + 1);
                if (!line) continue;
                const msg = JSON.parse(line);
                if (msg.log) logLine(msg.log);
                if (msg.error) logLine(msg.error, 'error');
                if (msg.result) showResult(msg.result);
            }
        }
    } catch (err) {
        logLine(`Failed: ${err.message}`, 'error');
    } finally {
        $('go').disabled = false;
        $('go').textContent = 'Get report';
    }
}

// ------------------------------------------------------------ result

function showResult(res) {
    showCatchment(res.geojson);
    const c = res.catchment, f = res.files;
    const abs = p => new URL(p, location.origin).href;
    const caltopo = `https://caltopo.com/map.html#ll=${res.lat},${res.lon}&z=13&kml=${encodeURIComponent(abs(f.kml))}`;
    const km2 = c.area_km2, mi2 = km2 / 2.58999;

    $('result').innerHTML = `
        <h2>${esc(res.name)}</h2>
        <div class="stats">
            <div><b>${num(km2, 'km²', 2)}</b><span>${num(mi2, 'mi²', 2)} catchment</span></div>
            <div><b>${num(c.elev_min_m, 'm')} – ${num(c.elev_max_m, 'm')}</b><span>elevation, mean ${num(c.elev_mean_m, 'm')}</span></div>
            <div><b>${esc(c.dataset)}</b><span>${c.snapped ? 'snapped to stream' : 'point as given'}</span></div>
        </div>
        ${c.clipped ? '<div class="flag flag-warning">The catchment reaches the edge of the elevation data, so it may be cut off and the area too small.</div>' : ''}
        <p class="downloads">
            <a class="button" href="${esc(f.kml)}" download>KML</a>
            <a class="button" href="${esc(f.geojson)}" download>GeoJSON</a>
            ${f.report_md ? `<a class="button" href="${esc(f.report_md)}" target="_blank">Report (Markdown)</a>` : ''}
            <a class="button secondary" href="${esc(caltopo)}" target="_blank" rel="noopener"
               title="CalTopo loads the KML from this server, so it only works when the server is reachable from the internet">Open in CalTopo</a>
        </p>
        ${res.geology ? renderGeology(res.geology) : ''}
        ${res.snow_box ? renderSnowBox(res.snow_box) : ''}
        ${res.report ? renderReport(res.report) : ''}`;
    $('result').hidden = false;
}

function renderFlow(f) {
    if (f.estimate_cfs === null || f.estimate_cfs === undefined) {
        return `<p>No flow estimate.</p>${f.notes.map(t => `<p class="note">${esc(t)}</p>`).join('')}`;
    }
    let html = `
        <div class="headline">${num(f.estimate_cfs, 'cfs')}
            <span>range ${num(f.range_cfs[0])}–${num(f.range_cfs[1], 'cfs')} · ${esc(f.trend || 'trend unknown')}
            · confidence ${esc(f.confidence)}${f.typical_error_pct ? ` (typically ±${esc(f.typical_error_pct)}%)` : ''}</span>
        </div>
        <table><tr><th>Gauge</th><th>Drains</th><th>Away</th><th>Gauge flow</th><th>Scaled</th></tr>
        ${f.donors.map(d => `<tr>
            <td><a href="https://waterdata.usgs.gov/monitoring-location/USGS-${encodeURIComponent(d.usgs_id)}/" target="_blank" rel="noopener">${esc(d.name)}</a></td>
            <td>${num(d.drain_area_km2, 'km²')}</td><td>${num(d.distance_km, 'km')}</td>
            <td>${num(d.gauge_cfs, 'cfs')}</td><td>${num(d.scaled_cfs, 'cfs')}</td></tr>`).join('')}
        </table>`;
    if (f.forecast && f.forecast.length) {
        html += `<h4>Gauge forecast, daily max (${esc(f.forecast[0].source)}, scaled)</h4>
            <div class="days">${f.forecast.map(p => `<div><span>${esc(p.date.slice(5))}</span><b>${num(p.scaled_cfs)}</b></div>`).join('')}</div>`;
    }
    if (f.rain_forecast && f.rain_forecast.length) {
        html += `<h4>Rain-driven forecast</h4>
            <div class="days">${f.rain_forecast.map(p => `<div><span>${esc(p.date.slice(5))}</span><b>${num(p.cfs)}</b><span>${num(p.precip_mm, 'mm')}</span></div>`).join('')}</div>`;
    }
    if (f.rating) {
        const r = f.rating, pc = v => `${Math.round(v * 100)}%`;
        html += `<div class="rating">Likely RopeWiki rating: <b>${esc(r.rating)}</b> <span>from ${esc(r.from)}</span></div>
            <p class="note">Learned from ${esc(r.n_reports)} ${esc(r.canyon)} trip reports: ${r.ranges.map(esc).join('; ')}.
            ${r.loo_exact === null || r.loo_exact === undefined ? '' : `Tested on those reports one at a time: exact ${pc(r.loo_exact)},
            within one step ${pc(r.loo_within_one)} (always guessing the usual rating: ${pc(r.usual_rating_exact)}).`}</p>`;
    }
    return html + f.notes.map(t => `<p class="note">${esc(t)}</p>`).join('');
}

function renderGeology(g) {
    const pct = v => `${Math.round(v * 100)}%`;
    const unit = u => {
        const lith = u.lithology && u.lithology.toLowerCase() !== u.name.toLowerCase() ? `: ${esc(u.lithology)}` : '';
        const extra = [u.rock_class, u.age].filter(Boolean).map(esc).join(', ');
        return `${esc(u.name)}${lith}${extra ? ` <span class="note">(${extra})</span>` : ''}`;
    };
    let html = '<h3>Rock type</h3>';
    if (!g.ok) {
        return html + `<p>Rock type isn't available here${g.errors && g.errors.length ? ` (${esc(g.errors.join('; '))})` : ''}.</p>`;
    }
    html += g.canyon
        ? `<p><b>At the canyon:</b> ${unit(g.canyon)}${g.canyon.source ? ` <span class="note">· map: ${esc(g.canyon.source)}</span>` : ''}</p>`
        : '<p><b>At the canyon:</b> no map data.</p>';
    const cm = g.catchment;
    if (cm && cm.ok) {
        html += `<p><b>Catchment:</b> ${Object.entries(cm.classes).map(([c, s]) => `${pct(s)} ${esc(c)}`).join(', ')}</p>
            <table><tr><th>Share</th><th>Unit</th><th>Class</th><th>Age</th></tr>
            ${cm.units.map(u => `<tr><td>${pct(u.share)}</td>
                <td>${esc(u.name)}${u.lithology && u.lithology.toLowerCase() !== u.name.toLowerCase() ? `<br><span class="note">${esc(u.lithology)}</span>` : ''}</td>
                <td>${esc(u.rock_class || '')}</td><td>${esc(u.age || '')}</td></tr>`).join('')}</table>`;
    } else if (cm) {
        html += `<p><b>Catchment:</b> not available (${esc(cm.error || 'no data')}).</p>`;
    }
    return html + `<p class="note">${esc(g.source)} (macrostrat.org), from state, provincial and national geologic maps.</p>`;
}

function renderSnowBox(sb) {
    const pct = v => (v === null || v === undefined) ? '–' : `${Math.round(v * 100)}%`;
    let html = `<h3>Snow around the canyon</h3>
        <p class="note">Sentinel-2, ${esc(sb.area_mi2)} sq mi square centred on the point, clear looks closest to ${esc(sb.date)}.</p>`;
    if (sb.snow_fraction === null || sb.snow_fraction === undefined) {
        return html + `<p>No clear satellite view within 15 days of ${esc(sb.date)}.</p>`;
    }
    const when = sb.observed_from === sb.observed_to ? sb.observed_to : `${sb.observed_from} to ${sb.observed_to}`;
    html += `<div class="headline">${pct(sb.snow_fraction)} snow
        <span>${num(sb.snow_area_km2 / 2.58999, 'sq mi', 1)} of the ${esc(sb.area_mi2)} sq mi seen, imaged ${esc(when)}
        ${sb.clear_fraction < 0.95 ? ` · ${Math.round(100 - sb.clear_fraction * 100)}% hidden by cloud` : ''}
        ${sb.snowline_m != null ? ` · snow line about ${num(sb.snowline_m, 'm')} (${num(sb.snowline_m * 3.28084, 'ft')})` : ''}</span></div>`;
    if (sb.bands && sb.bands.length) {
        html += `<table><tr><th>Elevation</th><th>Area</th><th>Snow</th></tr>
            ${sb.bands.slice().reverse().map(b => `<tr><td>${num(b.lo_m)}–${num(b.hi_m, 'm')}</td>
              <td>${num(b.area_km2 / 2.58999, 'sq mi', 2)}</td><td>${pct(b.snow_fraction)}</td></tr>`).join('')}</table>`;
    }
    if (sb.note) html += `<p class="note">${esc(sb.note)}</p>`;
    if (sb.image) html += `<img class="snowmap" alt="snow map" src="${esc(sb.image)}">`;
    return html;
}

function renderSnowCover(sc) {
    if (!sc) return '';
    const pct = v => (v === null || v === undefined) ? '–' : `${Math.round(v * 100)}%`;
    if (sc.snow_fraction === null || sc.snow_fraction === undefined) {
        return '<h4>Satellite snow cover</h4><p>No clear satellite view of the catchment recently.</p>';
    }
    const when = sc.observed_from === sc.observed_to ? sc.observed_to : `${sc.observed_from} to ${sc.observed_to}`;
    return `<h4>Satellite snow cover (Sentinel-2)</h4>
        <p><b>${pct(sc.snow_fraction)}</b> of the catchment, seen ${esc(when)}${sc.snowline_m != null ? ` · snow line about ${num(sc.snowline_m, 'm')}` : ''}</p>
        ${sc.note ? `<p class="note">${esc(sc.note)}</p>` : ''}
        ${sc.image ? `<img class="snowmap" alt="snow cover map" src="${esc(sc.image)}">` : ''}`;
}

function renderReport(rep) {
    const f = rep.flow, c = rep.conditions, w = c.weather;
    const flags = c.flags.length
        ? c.flags.map(x => `<div class="flag flag-${esc(x.level)}">${esc(x.text)}</div>`).join('')
        : '<div class="flag flag-ok">No warnings from weather, alerts or snowpack.</div>';
    const fl = w.freezing_level_next_72h_m;
    const snotel = c.snowpack.map(s => `<li>${esc(s.name)} (${num(s.elevation_m, 'm')}): ${esc(s.swe_in)} in of water
        ${s.swe_change_7d_in === null ? '' : `(${s.swe_change_7d_in > 0 ? '+' : ''}${esc(s.swe_change_7d_in)} in in 7 days)`}</li>`).join('');
    const rw = c.ropewiki ? `<h4>RopeWiki: <a href="${esc(c.ropewiki.url)}" target="_blank" rel="noopener">${esc(c.ropewiki.title)}</a></h4>
        ${c.ropewiki.cfs_mentions.slice(0, 5).map(m => `<blockquote>${esc(m.context)}</blockquote>`).join('')}` : '';
    return `
        <h3>Flow</h3>
        ${renderFlow(f)}
        <h3>Conditions</h3>
        ${flags}
        <table>
            <tr><th>Rain</th><th>Last 24 h</th><th>Last 72 h</th><th>Next 24 h</th><th>Next 72 h</th><th>Next 7 d</th></tr>
            <tr><td>mm</td><td>${num(w.past_24h_precip_mm)}</td><td>${num(w.past_72h_precip_mm)}</td>
                <td>${num(w.next_24h_precip_mm)}</td><td>${num(w.next_72h_precip_mm)}</td><td>${num(w.next_7d_precip_mm)}</td></tr>
        </table>
        <p>Now ${num(w.temperature_c, '°C', 1)} · snow on the ground ${w.snow_depth_m === null ? '–' : esc(w.snow_depth_m) + ' m'}
           ${fl ? ` · freezing level next 72 h ${esc(fl[0])}–${esc(fl[1])} m` : ''}</p>
        ${snotel ? `<h4>Snowpack (SNOTEL)</h4><ul>${snotel}</ul>` : ''}
        ${renderSnowCover(c.snow_cover)}
        ${rw}
        <p class="note">${esc(rep.disclaimer)}</p>`;
}

// ------------------------------------------------------------ start

window.addEventListener('DOMContentLoaded', () => {
    setupMap();
    setupTypeahead();
    $('run-form').addEventListener('submit', submit);
    for (const [id, out] of [['expand', 'expand-out'], ['gauge_radius_km', 'radius-out'], ['exponent', 'exponent-out'], ['snow_area_mi2', 'snow-area-out']]) {
        $(id).addEventListener('input', () => { $(out).textContent = $(id).value; });
    }
    $('snow_date').max = new Date().toISOString().slice(0, 10);
    const q = new URLSearchParams(location.search);
    if (q.get('name')) $('name').value = q.get('name');
    const pt = parsePoint(`${q.get('lat')},${q.get('lon')}`);
    if (pt) setPoint(pt[0], pt[1]);
});
