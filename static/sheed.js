function getQueryParams() {
    let params = new URLSearchParams(window.location.search);
    return {
        lat: params.get('lat') || '',
        lon: params.get('lon') || '',
        name: params.get('name') || ''
    };
}

function computeCompareDays() {
    const mode = document.getElementById('snowpack_compare').value;
    if (mode === 'off') return 0;
    if (mode === '1y') return 365;
    if (mode === '1m') return 30;
    if (mode === 'custom') {
        const dateStr = document.getElementById('snowpack_compare_date').value;
        if (!dateStr) return 0;
        const picked = new Date(dateStr + 'T00:00:00');
        const today = new Date();
        today.setHours(0, 0, 0, 0);
        const days = Math.round((today - picked) / (1000 * 60 * 60 * 24));
        return days > 0 ? days : 0;
    }
    return 0;
}

function parseCoords(s) {
    const m = s.match(/^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$/);
    if (!m) return null;
    const lat = parseFloat(m[1]);
    const lon = parseFloat(m[2]);
    if (lat < -90 || lat > 90 || lon < -180 || lon > 180) return null;
    return [lat, lon];
}

let mapState = null;

function syncUrlFromCoords(coordsValue) {
    const c = parseCoords(coordsValue);
    const url = new URL(window.location);
    if (c) {
        url.searchParams.set('lat', c[0].toFixed(6));
        url.searchParams.set('lon', c[1].toFixed(6));
    } else {
        url.searchParams.delete('lat');
        url.searchParams.delete('lon');
    }
    window.history.replaceState({}, '', url);
}

function setupMap() {
    const coordsInput = document.getElementById('coordinates');
    const initial = parseCoords(coordsInput.value) || [47.6062, -122.3321];
    const initialZoom = parseCoords(coordsInput.value) ? 12 : 6;

    const map = L.map('map').setView(initial, initialZoom);
    const tfKey = document.querySelector('meta[name="thunderforest-api-key"]').content;
    L.tileLayer(`https://{s}.tile.thunderforest.com/outdoors/{z}/{x}/{y}.png?apikey=${tfKey}`, {
        maxZoom: 22,
        attribution: 'Maps © <a href="https://www.thunderforest.com">Thunderforest</a>, Data © <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
    }).addTo(map);

    const marker = L.marker(initial, { draggable: true }).addTo(map);

    let updating = false;

    function writeInput(latlng) {
        updating = true;
        coordsInput.value = `${latlng.lat.toFixed(6)}, ${latlng.lng.toFixed(6)}`;
        updating = false;
        syncUrlFromCoords(coordsInput.value);
    }

    coordsInput.addEventListener('input', function () {
        syncUrlFromCoords(coordsInput.value);
        if (updating) return;
        const c = parseCoords(coordsInput.value);
        if (!c) return;
        marker.setLatLng(c);
        map.panTo(c);
    });

    marker.on('drag', function (e) { writeInput(e.latlng); });
    marker.on('dragend', function (e) { writeInput(e.latlng); });

    map.on('click', function (e) {
        marker.setLatLng(e.latlng);
        writeInput(e.latlng);
    });

    mapState = { map, marker, watershedLayer: null };
}

function clearWatershed() {
    if (mapState && mapState.watershedLayer) {
        mapState.map.removeLayer(mapState.watershedLayer);
        mapState.watershedLayer = null;
    }
}

async function showWatershed(geojsonPath) {
    if (!mapState) return;
    const url = `${location.origin}/${encodeURI(geojsonPath)}`;
    const resp = await fetch(url);
    if (!resp.ok) {
        console.error('Failed to load watershed geojson:', resp.status);
        return;
    }
    const data = await resp.json();
    clearWatershed();
    mapState.watershedLayer = L.geoJSON(data, {
        style: { color: '#0288D1', weight: 2, fillColor: '#0288D1', fillOpacity: 0.2 }
    }).addTo(mapState.map);
    mapState.map.fitBounds(mapState.watershedLayer.getBounds(), { padding: [10, 10] });
}

function setupRopewikiSearch() {
    const coordsInput = document.getElementById('coordinates');
    const suggestionsBox = document.getElementById('coords-suggestions');
    const ropewikiLink = document.getElementById('ropewiki-link');

    let debounceTimer = null;
    let latestSearchId = 0;
    let activeIndex = -1;
    let currentResults = [];

    function hideSuggestions() {
        suggestionsBox.hidden = true;
        suggestionsBox.innerHTML = '';
        activeIndex = -1;
        currentResults = [];
    }

    function clearRopewikiLink() {
        ropewikiLink.hidden = true;
        ropewikiLink.removeAttribute('href');
        ropewikiLink.textContent = '';
    }

    function renderSuggestions(results) {
        currentResults = results;
        activeIndex = results.length ? 0 : -1;
        suggestionsBox.innerHTML = '';
        if (!results.length) {
            const empty = document.createElement('div');
            empty.className = 'suggestion-empty';
            empty.textContent = 'No matches on Ropewiki';
            suggestionsBox.appendChild(empty);
        } else {
            results.forEach((item, i) => {
                const div = document.createElement('div');
                div.className = 'suggestion' + (i === activeIndex ? ' active' : '');
                div.textContent = item.title;
                div.addEventListener('mouseenter', () => setActive(i));
                div.addEventListener('mousedown', (e) => {
                    e.preventDefault();
                    selectSuggestion(i);
                });
                suggestionsBox.appendChild(div);
            });
        }
        suggestionsBox.hidden = false;
    }

    function setActive(i) {
        const nodes = suggestionsBox.querySelectorAll('.suggestion');
        nodes.forEach((n, idx) => n.classList.toggle('active', idx === i));
        activeIndex = i;
    }

    async function selectSuggestion(i) {
        const item = currentResults[i];
        if (!item) return;
        hideSuggestions();
        try {
            const resp = await fetch('/api/ropewiki/coords?title=' + encodeURIComponent(item.title));
            if (resp.status === 404) {
                suggestionsBox.innerHTML = '';
                const msg = document.createElement('div');
                msg.className = 'suggestion-empty';
                msg.textContent = 'No coordinates on Ropewiki for "' + item.title + '"';
                suggestionsBox.appendChild(msg);
                suggestionsBox.hidden = false;
                return;
            }
            if (!resp.ok) return;
            const data = await resp.json();
            coordsInput.value = `${data.lat.toFixed(6)}, ${data.lon.toFixed(6)}`;
            coordsInput.dispatchEvent(new Event('input', { bubbles: true }));
            syncUrlFromCoords(coordsInput.value);
            document.getElementById('name').value = item.title;
            if (mapState && mapState.map) {
                mapState.map.setView([data.lat, data.lon], 13);
            }
            ropewikiLink.href = item.url;
            ropewikiLink.textContent = 'View ' + item.title + ' on Ropewiki ↗';
            ropewikiLink.hidden = false;
        } catch (err) {
            console.error('Ropewiki coords fetch failed:', err);
        }
    }

    async function runSearch(q) {
        const id = ++latestSearchId;
        try {
            const resp = await fetch('/api/ropewiki/search?q=' + encodeURIComponent(q));
            if (id !== latestSearchId) return;
            if (!resp.ok) return;
            const data = await resp.json();
            if (id !== latestSearchId) return;
            renderSuggestions(data.results || []);
        } catch (err) {
            if (id !== latestSearchId) return;
            console.error('Ropewiki search failed:', err);
        }
    }

    coordsInput.addEventListener('input', function () {
        clearRopewikiLink();
        const value = coordsInput.value;
        if (parseCoords(value)) {
            hideSuggestions();
            return;
        }
        if (value.trim().length < 2) {
            hideSuggestions();
            return;
        }
        clearTimeout(debounceTimer);
        debounceTimer = setTimeout(() => runSearch(value.trim()), 250);
    });

    coordsInput.addEventListener('keydown', function (e) {
        if (suggestionsBox.hidden) return;
        if (e.key === 'ArrowDown') {
            e.preventDefault();
            if (currentResults.length) setActive((activeIndex + 1) % currentResults.length);
        } else if (e.key === 'ArrowUp') {
            e.preventDefault();
            if (currentResults.length) setActive((activeIndex - 1 + currentResults.length) % currentResults.length);
        } else if (e.key === 'Enter') {
            if (activeIndex >= 0 && currentResults.length) {
                e.preventDefault();
                selectSuggestion(activeIndex);
            }
        } else if (e.key === 'Escape') {
            hideSuggestions();
        }
    });

    document.addEventListener('click', function (e) {
        if (!suggestionsBox.contains(e.target) && e.target !== coordsInput) {
            hideSuggestions();
        }
    });
}


function setupWebSocket() {
    let ws;

    if (location.protocol === 'https:') {
        ws = new WebSocket(`wss://${location.host}/ws`);
    } else {
        ws = new WebSocket(`ws://${location.host}/ws`);
    }

    attachHandlers(ws);

    function attachHandlers(ws) {
        const logMessages = document.getElementById('logbox');

        ws.onopen = function () {
            console.log('WebSocket connection opened');
        };

        ws.onmessage = function (event) {
            console.log(event.data);

            if (event.data.startsWith("client_id:")) {
                const client_id = event.data.split(":")[1];
                document.getElementById('client_id').value = client_id;

            } else if (event.data.startsWith("log:")) {
                document.getElementById('logbox').style.display = 'block';
                const logMessage = document.createElement('div');
                const msg = event.data.split(":")[1];
                logMessage.textContent = msg;
                logMessages.appendChild(logMessage);
                logMessages.scrollTop = logMessages.scrollHeight;
            }
        };

        ws.onerror = function (error) {
            console.error('WebSocket error:', error);
        };

        ws.onclose = function () {
            console.log('WebSocket connection closed, retrying...');
            setTimeout(setupWebSocket, 1000);
        };
    }
}


window.onload = function () {
    let params = getQueryParams();
    let coordinates = (params.lat && params.lon) ? `${params.lat}, ${params.lon}` : '';
    document.getElementById('coordinates').value = coordinates;
    document.getElementById('name').value = params.name;

    // Initialize WebSocket connection
    setupWebSocket();

    // Initialize Leaflet coordinate picker
    setupMap();

    // Initialize Ropewiki canyon search typeahead
    setupRopewikiSearch();

    document.querySelector('form').onsubmit = function (e) {
        e.preventDefault();

        const submitButton = document.getElementById('submitbutton');
        const originalText = submitButton.innerHTML;

        // Show spinner and disable button
        submitButton.innerHTML = '<span class="spinner"></span>Calculating...';
        submitButton.disabled = true;

        const formData = new FormData(e.target);
        const data = {
            coordinates: formData.get('coordinates'),
            name: formData.get('name'),
            expand_factor: formData.get('expand_factor'),
            client_id: formData.get('client_id'),
            dem: formData.get('dem'),
            snap: formData.get('snap') ? 1 : 0,
            snowpack: formData.get('snowpack') ? 1 : 0,
            snowpack_layer: formData.get('snowpack_layer') || 'tc',
            snowpack_compare_days: computeCompareDays(),
            flow_report: formData.get('flow_report') ? 1 : 0,
            gauge_radius_km: formData.get('gauge_radius_km'),
            flow_exponent: formData.get('flow_exponent'),
            flow_days: formData.get('flow_days'),
        };

        fetch('/', {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json'
            },
            body: JSON.stringify(data)
        }).then(response => response.json())
            .then(data => {
                var responsebox = document.getElementById('responsebox');

                let sentinels = data['sentinels'] || [];
                const renderThumb = (s, labelSuffix = '') => `
                    <div>${s.date} (-${s.days_ago}d)${labelSuffix}</div>
                    <a target="_blank" href="${location.origin}/${encodeURI(s.path)}">
                        <img src="${location.origin}/${encodeURI(s.path)}" alt="${s.date}" style="max-width: 220px; max-height: 220px;">
                    </a>
                `;
                let sentinelHtml = sentinels.length === 0 ? '' : `
                    <br><b>Sentinel imagery:</b><br>
                    <div style="display: flex; flex-wrap: wrap; gap: 10px; padding: 10px 0;">
                        ${sentinels.map(s => `
                            <div class="sentinel-card${s.hasOwnProperty('comparison') ? ' paired' : ''}">
                                ${renderThumb(s)}
                                ${s.comparison ? `
                                    <div class="sentinel-prior-label">compared with</div>
                                    ${renderThumb(s.comparison)}
                                ` : (s.hasOwnProperty('comparison') ? `
                                    <div class="sentinel-prior-label sentinel-prior-missing">comparison unavailable</div>
                                ` : '')}
                            </div>
                        `).join('')}
                    </div>`;

                let kml_url = `${location.origin}/${data['kml']}`;
                let caltopo_url = `https://caltopo.com/map.html#ll=${data['lat']},${data['lon']}&z=13&b=mbt&kml=${kml_url}`;

                responsebox.innerHTML = `<b>Download:</b><br>
                    <a target="_blank" href="${location.origin}/${data['kml']}">
                    <img src="static/kml.png" width="60px" alt="kml" style="padding: 10px;"></a>
                        <a target="_blank" href="${location.origin}/${data['geojson']}">
                    <img src="static/geojson.png" width="60px"  style="padding: 10px;"alt="geojson"></a>
                    <br>
                    <a class="button-link" target="_blank" href="${caltopo_url}">Open in CalTopo</a>
                    ${sentinelHtml}
                    ${renderReport(data['report'], data['report_md'])}
                    `;
                responsebox.style.display = 'block';

                showWatershed(data['geojson']);
            })
            .catch(error => {
                console.error('Error:', error);
            })
            .finally(() => {
                // Restore button state
                submitButton.innerHTML = originalText;
                submitButton.disabled = false;
            });
    };

    document.getElementById('toggle-advanced').addEventListener('click', function (event) {
        event.preventDefault();
        var advancedSection = document.getElementById('advanced-section');
        if (advancedSection.classList.contains('expanded')) {
            advancedSection.classList.remove('expanded');
            this.textContent = 'More Options';
        } else {
            advancedSection.classList.add('expanded');
            this.textContent = 'Fewer Options';
        }
    });

    document.getElementById('submitbutton').addEventListener('click', function (event) {
        var responsebox = document.getElementById('responsebox');
        responsebox.innerHTML = "";
        responsebox.style.display = 'none';
        clearWatershed();
    });

    ['gauge_radius_km', 'flow_exponent'].forEach(id => {
        document.getElementById(id).addEventListener('input', e => {
            document.getElementById(id + '_value').textContent = e.target.value;
        });
    });

    // Update expand factor value display
    document.getElementById('expand_factor').addEventListener('input', function (event) {
        document.getElementById('expand_factor_value').textContent = event.target.value;
    });

    // Enable/disable the snowpack band dropdown and compare controls based on the snowpack checkbox
    document.getElementById('snowpack').addEventListener('change', function (event) {
        document.getElementById('snowpack_layer').disabled = !event.target.checked;
        const compare = document.getElementById('snowpack_compare');
        compare.disabled = !event.target.checked;
        if (!event.target.checked) {
            compare.value = 'off';
            compare.dispatchEvent(new Event('change'));
        }
    });

    // Show the date picker only when "Custom date…" is selected
    document.getElementById('snowpack_compare').addEventListener('change', function (event) {
        const dateInput = document.getElementById('snowpack_compare_date');
        const isCustom = event.target.value === 'custom';
        dateInput.hidden = !isCustom;
        dateInput.disabled = !isCustom;
        if (isCustom && !dateInput.value) {
            // Default to ~1 year ago so the picker doesn't open at today
            const d = new Date();
            d.setFullYear(d.getFullYear() - 1);
            dateInput.value = d.toISOString().slice(0, 10);
        }
    });



};


function escapeHtml(s) {
    return String(s ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
}

function renderReport(rep, mdPath) {
    if (!rep) return '';
    const f = rep.flow, c = rep.conditions, w = c.weather;
    const n = (v, unit) => (v === null || v === undefined) ? '–' : `${Math.round(v)} ${unit}`;
    const flags = c.flags.length ? c.flags.map(fl =>
        `<div class="flag flag-${escapeHtml(fl.level)}">${escapeHtml(fl.text)}</div>`).join('')
        : '<div class="flag flag-ok">No warnings from weather, alerts or snowpack.</div>';

    let flowHtml = '<p>No flow estimate.</p>';
    if (f.estimate_cfs !== null) {
        flowHtml = `
            <div class="flow-headline">${Math.round(f.estimate_cfs)} cfs
                <span class="flow-sub">range ${Math.round(f.range_cfs[0])}–${Math.round(f.range_cfs[1])} cfs ·
                ${escapeHtml(f.trend || 'trend unknown')} · confidence ${escapeHtml(f.confidence)}</span></div>
            <table class="report-table"><tr><th>Gauge</th><th>Drains</th><th>Away</th><th>Gauge flow</th><th>Scaled</th></tr>
            ${f.donors.map(d => `<tr>
                <td><a target="_blank" href="https://waterdata.usgs.gov/monitoring-location/USGS-${escapeHtml(d.usgs_id)}/">${escapeHtml(d.name)}</a></td>
                <td>${n(d.drain_area_km2, 'km²')}</td><td>${n(d.distance_km, 'km')}</td>
                <td>${n(d.gauge_cfs, 'cfs')}</td><td>${n(d.scaled_cfs, 'cfs')}</td></tr>`).join('')}
            </table>`;
        if (f.forecast.length) {
            flowHtml += `<div class="report-label">Forecast, daily max (${escapeHtml(f.forecast[0].source)}, scaled)</div>
                <div class="forecast-row">${f.forecast.map(p =>
                    `<div><span>${escapeHtml(p.date.slice(5))}</span><b>${Math.round(p.scaled_cfs)}</b></div>`).join('')}</div>`;
        }
        if (f.rain_forecast && f.rain_forecast.length) {
            flowHtml += `<div class="report-label">Rain-driven forecast (today's estimate run through the rain forecast)</div>
                <div class="forecast-row">${f.rain_forecast.map(p =>
                    `<div><span>${escapeHtml(p.date.slice(5))}</span><b>${Math.round(p.cfs)}</b><span>${Math.round(p.precip_mm)} mm</span></div>`).join('')}</div>`;
        }
    }
    if (f.rating) {
        const r = f.rating, pc = v => `${Math.round(v * 100)}%`;
        flowHtml += `<div class="flow-rating">Likely RopeWiki rating: <b>${escapeHtml(r.rating)}</b>
            <span class="flow-sub">from ${escapeHtml(r.from)}</span></div>
            <p class="report-note">Learned from ${escapeHtml(r.n_reports)} ${escapeHtml(r.canyon)} trip reports:
            ${r.ranges.map(escapeHtml).join('; ')}.
            ${r.loo_exact === null ? '' : `Tested on those reports one at a time: exact rating ${pc(r.loo_exact)},
            within one step ${pc(r.loo_within_one)} (always guessing the usual rating: ${pc(r.usual_rating_exact)}).`}</p>`;
    }
    flowHtml += f.notes.map(t => `<p class="report-note">${escapeHtml(t)}</p>`).join('');

    const snow = c.snowpack.map(s => `<li>${escapeHtml(s.name)} (${n(s.elevation_m, 'm')}): ${escapeHtml(s.swe_in)} in water
        ${s.swe_change_7d_in === null ? '' : `(${s.swe_change_7d_in > 0 ? '+' : ''}${escapeHtml(s.swe_change_7d_in)} in / 7 d)`}</li>`).join('');
    const sc = c.snow_cover;
    let snowCoverHtml = '';
    if (sc) {
        const pct = v => v === null || v === undefined ? '–' : `${Math.round(v * 100)}%`;
        const when = sc.observed_from === sc.observed_to ? sc.observed_to : `${sc.observed_from} to ${sc.observed_to}`;
        snowCoverHtml = `<div class="report-label">Satellite snow cover (Sentinel-2)</div>` + (sc.snow_fraction === null
            ? '<p>No clear satellite view of the catchment in the past month.</p>'
            : `<p><b>${pct(sc.snow_fraction)}</b> of the catchment, seen ${escapeHtml(when)}
                ${sc.clear_fraction < 0.95 ? ` (${Math.round(100 - sc.clear_fraction * 100)}% hidden by cloud)` : ''}
                ${sc.snowline_m !== null ? ` · snow line about ${Math.round(sc.snowline_m)} m` : ''}</p>
               ${sc.note ? `<p class="report-note">${escapeHtml(sc.note)}</p>` : ''}
               ${sc.bands.length ? `<table class="report-table"><tr><th>Elevation</th><th>Area</th><th>Snow</th></tr>
                 ${sc.bands.slice().reverse().map(b => `<tr><td>${Math.round(b.lo_m)}–${Math.round(b.hi_m)} m</td>
                   <td>${b.area_km2.toFixed(2)} km²</td><td>${pct(b.snow_fraction)}</td></tr>`).join('')}</table>` : ''}
               ${sc.image ? `<img class="snowcover-map" alt="snow cover map" src="${location.origin}/${encodeURI(sc.image)}">` : ''}`);
    }
    const fl = w.freezing_level_next_72h_m;
    const rw = c.ropewiki ? `<div class="report-label">RopeWiki: <a target="_blank" href="${escapeHtml(c.ropewiki.url)}">${escapeHtml(c.ropewiki.title)}</a></div>
        ${c.ropewiki.cfs_mentions.slice(0, 5).map(m => `<blockquote>${escapeHtml(m.context)}</blockquote>`).join('')}` : '';

    return `
        <div class="report">
            <h2>Flow report</h2>
            ${flowHtml}
            <h2>Condition report</h2>
            ${flags}
            <table class="report-table">
                <tr><th></th><th>Last 24 h</th><th>Last 72 h</th><th>Next 24 h</th><th>Next 72 h</th><th>Next 7 d</th></tr>
                <tr><td>Rain</td><td>${n(w.past_24h_precip_mm, 'mm')}</td><td>${n(w.past_72h_precip_mm, 'mm')}</td>
                    <td>${n(w.next_24h_precip_mm, 'mm')}</td><td>${n(w.next_72h_precip_mm, 'mm')}</td><td>${n(w.next_7d_precip_mm, 'mm')}</td></tr>
            </table>
            <p>Now ${n(w.temperature_c, '°C')} · snow on ground ${w.snow_depth_m === null ? '–' : escapeHtml(w.snow_depth_m) + ' m'}
               ${fl ? ` · freezing level next 72 h ${fl[0]}–${fl[1]} m` : ''}</p>
            ${snow ? `<div class="report-label">Snowpack (SNOTEL)</div><ul>${snow}</ul>` : ''}
            ${snowCoverHtml}
            ${rw}
            <p class="report-note">${escapeHtml(rep.disclaimer)}</p>
            ${mdPath ? `<a class="button-link" target="_blank" href="${location.origin}/${encodeURI(mdPath)}">Download report</a>` : ''}
        </div>`;
}
