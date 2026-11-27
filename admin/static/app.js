document.querySelectorAll('.generate').forEach((button) => {
  button.addEventListener('click', () => {
    const form = button.closest('form');
    // 21 random bytes become 28 Base64 characters (the generated maximum is 30).
    const bytes = new Uint8Array(21);
    crypto.getRandomValues(bytes);
    const password = btoa(String.fromCharCode(...bytes)).replaceAll('/', '_').replaceAll('+', '-');
    form.querySelector('.password').value = password;
    form.querySelector('.confirmation').value = password;
    form.querySelector('.password').type = 'text';
    form.querySelector('.confirmation').type = 'text';
  });
});

document.querySelectorAll('[data-confirm]').forEach((form) => {
  form.addEventListener('submit', (event) => {
    if (!confirm(form.dataset.confirm)) event.preventDefault();
  });
});

document.querySelectorAll('[data-role-form]').forEach((form) => {
  const role = form.querySelector('[data-role-select]');
  const sections = form.querySelectorAll('[data-channel-access]');
  if (!role || !sections.length) return;
  const syncRole = () => {
    sections.forEach((section) => {
      section.hidden = role.value !== 'messaging';
      section.querySelectorAll('input').forEach((input) => { input.disabled = section.hidden; });
    });
  };
  role.addEventListener('change', syncRole);
  syncRole();
});

const formatTime = (value) => {
  if (!value) return '—';
  const date = new Date(Number(value) * 1000);
  const seconds = Math.max(0, (Date.now() - date.getTime()) / 1000);
  if (seconds < 60) return 'ahora';
  if (seconds < 3600) return `hace ${Math.floor(seconds / 60)} min`;
  if (seconds < 86400) return `hace ${Math.floor(seconds / 3600)} h`;
  return date.toLocaleString('es-ES');
};

const enhanceTimes = (scope) => {
  scope.querySelectorAll('[data-time]').forEach((element) => {
    element.textContent = formatTime(element.dataset.time);
  });
  scope.querySelectorAll('[data-absolute-time]').forEach((element) => {
    const date = new Date(Number(element.dataset.absoluteTime) * 1000);
    if (!Number.isNaN(date.getTime())) {
      element.textContent = date.toLocaleString('es-ES', {dateStyle: 'medium', timeStyle: 'short'});
    }
  });
};
enhanceTimes(document);

const scrollToBottom = (element) => {
  element.scrollTop = element.scrollHeight;
};
document.querySelectorAll('[data-scroll-bottom]').forEach(scrollToBottom);

const groupsPage = document.querySelector('.groups-page');
if (groupsPage) {
  const syncGroupsViewport = () => {
    const height = window.visualViewport?.height || window.innerHeight;
    document.documentElement.style.setProperty('--groups-viewport-height', `${Math.round(height)}px`);
  };
  syncGroupsViewport();
  requestAnimationFrame(syncGroupsViewport);
  window.addEventListener('load', syncGroupsViewport);
  window.addEventListener('pageshow', syncGroupsViewport);
  window.addEventListener('resize', syncGroupsViewport, {passive: true});
  window.visualViewport?.addEventListener('resize', syncGroupsViewport, {passive: true});
  window.visualViewport?.addEventListener('scroll', syncGroupsViewport, {passive: true});

  // Autorefresco de la conversación cada 5 s mientras la página está visible.
  const REFRESH_MS = 5000;
  const stream = document.querySelector('.conversation-stream');
  const groupList = document.querySelector('.group-list');
  const headerCount = document.querySelector('.conversation-header span');
  let refreshing = false;
  let stopped = false;
  const stickToBottom = () => stream.scrollHeight - stream.scrollTop - stream.clientHeight < 80;

  const refreshConversation = async () => {
    if (stopped || refreshing || !stream || document.visibilityState !== 'visible') return;
    refreshing = true;
    try {
      const response = await fetch(window.location.href);
      if (response.redirected || !response.ok) {
        // La sesión ha caducado (o error): el siguiente clic mostrará el login.
        stopped = true;
        return;
      }
      const doc = new DOMParser().parseFromString(await response.text(), 'text/html');
      const nextStream = doc.querySelector('.conversation-stream');
      if (!nextStream) return;
      const keepBottom = stickToBottom();
      const scrollTop = stream.scrollTop;
      stream.replaceChildren(...nextStream.childNodes);
      if (keepBottom) scrollToBottom(stream);
      else stream.scrollTop = scrollTop;
      const nextList = doc.querySelector('.group-list');
      if (nextList && groupList) {
        groupList.replaceChildren(...nextList.childNodes);
        enhanceTimes(groupList);
      }
      if (headerCount) {
        const nextCount = doc.querySelector('.conversation-header span');
        if (nextCount) headerCount.textContent = nextCount.textContent;
      }
      enhanceTimes(stream);
    } catch {
      // Sin conexión o timeout: se reintenta en el siguiente ciclo.
    } finally {
      refreshing = false;
    }
  };
  setInterval(refreshConversation, REFRESH_MS);
  document.addEventListener('visibilitychange', refreshConversation);
}

document.querySelectorAll('select[data-auto-submit]').forEach((select) => {
  select.addEventListener('change', () => select.form?.requestSubmit());
});

const spanishCollator = new Intl.Collator('es', {numeric: true, sensitivity: 'base'});
document.querySelectorAll('[data-sortable-table]').forEach((table) => {
  const body = table.tBodies[0];
  const buttons = [...table.querySelectorAll('.table-sort')];
  let activeButton = buttons.find((button) => button.closest('th').getAttribute('aria-sort') !== 'none');
  let direction = activeButton?.closest('th').getAttribute('aria-sort') === 'ascending' ? 'ascending' : 'descending';

  buttons.forEach((button) => button.addEventListener('click', () => {
    const index = Number(button.dataset.sortIndex);
    const type = button.dataset.sortType;
    direction = button === activeButton && direction === 'ascending' ? 'descending' : 'ascending';
    activeButton = button;
    const rows = [...body.rows];
    rows.sort((rowA, rowB) => {
      const valueA = rowA.cells[index]?.dataset.sortValue ?? '';
      const valueB = rowB.cells[index]?.dataset.sortValue ?? '';
      if (valueA === '' && valueB === '') return 0;
      if (valueA === '') return 1;
      if (valueB === '') return -1;
      const comparison = type === 'number'
        ? Number(valueA) - Number(valueB)
        : spanishCollator.compare(valueA, valueB);
      return direction === 'ascending' ? comparison : -comparison;
    });
    rows.forEach((row) => body.appendChild(row));
    buttons.forEach((item) => {
      const selected = item === button;
      item.closest('th').setAttribute('aria-sort', selected ? direction : 'none');
      item.querySelector('span').textContent = selected ? (direction === 'ascending' ? '↑' : '↓') : '↕';
    });
  }));
});

const normalizeNodeSearch = (value) => value.normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
const nodeSearch = document.querySelector('#node-search');
const observedTable = document.querySelector('.observed-table');
const observedRows = () => Array.from(observedTable?.tBodies[0]?.rows ?? []);
const observedCountNote = document.querySelector('#observed-count');
let nodeSearchQuery = '';
const rowMatchesNodeSearch = (row) => {
  if (!nodeSearch || !nodeSearchQuery) return true;
  const haystack = normalizeNodeSearch(
    `${row.dataset.nodeId ?? ''} ${row.cells[0]?.textContent ?? ''} ${row.cells[6]?.textContent ?? ''}`
  );
  return haystack.includes(nodeSearchQuery);
};
const updateObservedCountNote = () => {
  if (!observedCountNote) return;
  const total = observedRows().length;
  const visible = observedRows().filter((row) => !row.hidden).length;
  observedCountNote.textContent = nodeSearchQuery
    ? `${visible} de ${total} nodos coinciden con la búsqueda.`
    : visible < total
      ? `${visible} de ${total} nodos visibles.`
      : `${total} nodos · desplázate dentro de la tabla para verlos todos.`;
};
const applyNodeSearch = () => {
  for (const row of observedRows()) {
    const matches = rowMatchesNodeSearch(row) && (!filterInitialized || nodeIsSelected(row.dataset.nodeId));
    row.hidden = !matches;
  }
  updateObservedCountNote();
};
nodeSearch?.addEventListener('input', () => {
  nodeSearchQuery = normalizeNodeSearch(nodeSearch.value.trim());
  applyNodeSearch();
});
nodeSearch?.addEventListener('keydown', (event) => {
  if (event.key === 'Escape' && nodeSearch.value) {
    nodeSearch.value = '';
    nodeSearchQuery = '';
    applyNodeSearch();
    nodeSearch.focus();
  }
});

if ('serviceWorker' in navigator) {
  window.addEventListener('load', () => navigator.serviceWorker.register('/service-worker.js').catch(() => {}));
}

let installPrompt;
const installButton = document.querySelector('#install-app');
window.addEventListener('beforeinstallprompt', (event) => {
  event.preventDefault();
  installPrompt = event;
  installButton.hidden = false;
});
installButton?.addEventListener('click', async () => {
  if (!installPrompt) return;
  await installPrompt.prompt();
  installPrompt = undefined;
  installButton.hidden = true;
});
window.addEventListener('appinstalled', () => {
  installPrompt = undefined;
  if (installButton) installButton.hidden = true;
});

const map = document.querySelector('#mesh-map');
const savedNodeFilter = localStorage.getItem('meshpulse-node-filter');
let savedNodes = [];
let filterInitialized = false;
try { if (savedNodeFilter !== null) { savedNodes = JSON.parse(savedNodeFilter); filterInitialized = Array.isArray(savedNodes); } } catch { localStorage.removeItem('meshpulse-node-filter'); }
let selectedNodes = new Set(savedNodes);
const nodeIsSelected = (nodeId) => !filterInitialized || selectedNodes.has(nodeId);
let leafletMap;

const renderMap = async () => {
  if (!map) return;
  if (leafletMap) {
    leafletMap.remove();
    leafletMap = undefined;
  }
  map.innerHTML = '<div class="map-empty">Cargando posiciones…</div>';
  try {
    if (!window.L) throw new Error('Leaflet no está disponible');
    const focusedNodeId = map.dataset.nodeId;
    let nodes;
    let positions;
    if (focusedNodeId) {
      const historyResponse = await fetch(`/api/nodes/${encodeURIComponent(focusedNodeId)}/history`);
      const history = await historyResponse.json();
      positions = history.positions.map((position) => ({...position, node_id: focusedNodeId}));
      const latitude = Number(map.dataset.latitude);
      const longitude = Number(map.dataset.longitude);
      if (map.dataset.latitude && map.dataset.longitude && Number.isFinite(latitude) && Number.isFinite(longitude)) {
        nodes = [{
          node_id: focusedNodeId,
          long_name: map.dataset.nodeName,
          latitude,
          longitude,
          position_time: Number(map.dataset.positionTime) || null,
        }];
      } else if (positions.length) {
        const latest = positions.at(-1);
        nodes = [{node_id: focusedNodeId, long_name: map.dataset.nodeName, ...latest, position_time: latest.received_at}];
      } else {
        nodes = [];
      }
    } else {
      const [nodeResponse, positionResponse] = await Promise.all([fetch('/api/nodes'), fetch('/api/positions')]);
      nodes = (await nodeResponse.json()).nodes.filter((node) => nodeIsSelected(node.node_id) && node.latitude !== null && node.longitude !== null);
      positions = (await positionResponse.json()).positions.filter((position) => nodeIsSelected(position.node_id));
    }
    if (!nodes.length) {
      map.innerHTML = `<div class="map-empty">${focusedNodeId ? 'Este nodo todavía no ha enviado ninguna posición.' : 'Todavía no se ha recibido ninguna posición.'}</div>`;
      return;
    }
    map.innerHTML = '';
    leafletMap = window.L.map(map, {attributionControl: false, scrollWheelZoom: true});
    window.L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
      maxZoom: 19,
      minZoom: 2,
    }).addTo(leafletMap);
    const grouped = Object.groupBy ? Object.groupBy(positions, (item) => item.node_id) : positions.reduce((result, item) => {
      (result[item.node_id] ||= []).push(item); return result;
    }, {});
    Object.values(grouped).forEach((route) => {
      if (route.length < 2) return;
      window.L.polyline(route.map((item) => [item.latitude, item.longitude]), {
        color: '#35e89a', weight: 3, opacity: .8,
      }).addTo(leafletMap);
    });
    nodes.forEach((node) => {
      const name = node.long_name || node.node_id;
      const marker = window.L.circleMarker([node.latitude, node.longitude], {
        radius: 9, color: '#07100d', weight: 3, fillColor: '#35e89a', fillOpacity: 1,
      }).addTo(leafletMap);
      marker.bindTooltip(name, {direction: 'top', offset: [0, -8], className: 'mesh-node-tooltip'});
      const popup = document.createElement('div');
      popup.className = 'mesh-map-popup';
      const title = document.createElement('strong');
      title.textContent = name;
      const identifier = document.createElement('small');
      identifier.textContent = `${node.node_id} · ${formatTime(node.position_time)}`;
      const coordinates = document.createElement('small');
      coordinates.textContent = `${Number(node.latitude).toFixed(5)}, ${Number(node.longitude).toFixed(5)}`;
      const link = document.createElement('a');
      link.href = `/network/nodes/${encodeURIComponent(node.node_id)}`;
      link.textContent = 'Abrir ficha del nodo →';
      popup.append(title, identifier, coordinates, link);
      marker.bindPopup(popup);
    });
    const all = positions.length ? positions : nodes;
    const bounds = window.L.latLngBounds(all.map((item) => [item.latitude, item.longitude]));
    leafletMap.fitBounds(bounds, {padding: [45, 45], maxZoom: 15});
  } catch (error) {
    if (leafletMap) {
      leafletMap.remove();
      leafletMap = undefined;
    }
    map.innerHTML = '<div class="map-empty">No se pudo cargar el mapa.</div>';
  }
};

document.querySelector('#refresh-map')?.addEventListener('click', renderMap);

const applyNodeFilter = () => {
  document.querySelectorAll('.observed-table tr[data-node-id]').forEach((row) => {
    row.hidden = !nodeIsSelected(row.dataset.nodeId) || !rowMatchesNodeSearch(row);
  });
  updateObservedCountNote();
  renderMap();
};

const setupNodeFilter = async () => {
  const filter = document.querySelector('#node-filter');
  if (!filter) { renderMap(); return; }
  const nodes = (await (await fetch('/api/nodes')).json()).nodes;
  if (!filterInitialized) {
    selectedNodes = new Set(nodes.map((node) => node.node_id));
    filterInitialized = true;
  }
  const menu = filter.querySelector('.filter-menu');
  const actions = document.createElement('div');
  actions.className = 'filter-actions';
  const choose = (label, values) => {
    const button = document.createElement('button');
    button.type = 'button'; button.textContent = label;
    button.addEventListener('click', () => {
      selectedNodes = new Set(values());
      localStorage.setItem('meshpulse-node-filter', JSON.stringify([...selectedNodes]));
      menu.querySelectorAll('input').forEach((input) => { input.checked = selectedNodes.has(input.value); });
      applyNodeFilter();
    });
    actions.appendChild(button);
  };
  choose('Todos', () => nodes.map((node) => node.node_id));
  choose('Ninguno', () => []);
  menu.appendChild(actions);
  nodes.forEach((node) => {
    const label = document.createElement('label');
    const input = document.createElement('input');
    input.type = 'checkbox'; input.value = node.node_id; input.checked = selectedNodes.has(node.node_id);
    const text = document.createElement('span');
    const name = document.createElement('strong'); name.textContent = node.long_name || node.node_id;
    const identifier = document.createElement('small'); identifier.textContent = node.node_id;
    text.append(name, identifier); label.append(input, text); menu.appendChild(label);
    input.addEventListener('change', () => {
      input.checked ? selectedNodes.add(input.value) : selectedNodes.delete(input.value);
      localStorage.setItem('meshpulse-node-filter', JSON.stringify([...selectedNodes]));
      applyNodeFilter();
    });
  });
  filter.querySelector('.filter-toggle').addEventListener('click', () => { menu.hidden = !menu.hidden; });
  localStorage.setItem('meshpulse-node-filter', JSON.stringify([...selectedNodes]));
  applyNodeFilter();
};

setupNodeFilter().catch(renderMap);

const drawHistoryChart = (canvas, datasets, restartTimes = []) => {
  if (!canvas) return;
  const empty = canvas.nextElementSibling;
  const visibleDatasets = datasets
    .map((dataset) => ({
      ...dataset,
      values: dataset.values.filter((item) => Number.isFinite(item.time) && Number.isFinite(item.value)),
    }))
    .filter((dataset) => dataset.values.length);
  if (!visibleDatasets.length) {
    canvas.style.display = 'none';
    if (empty) empty.hidden = false;
    return;
  }
  canvas.style.display = 'block';
  if (empty) empty.hidden = true;
  const ratio = window.devicePixelRatio || 1;
  const width = canvas.clientWidth;
  const height = 190;
  canvas.width = width * ratio;
  canvas.height = height * ratio;
  const context = canvas.getContext('2d');
  context.scale(ratio, ratio);
  const hasRightAxis = visibleDatasets.some((dataset) => dataset.axis === 'right');
  const padding = {left: 42, right: hasRightAxis ? 48 : 12, top: 34, bottom: 28};
  const allValues = visibleDatasets.flatMap((dataset) => dataset.values);
  const start = Math.min(...allValues.map((item) => item.time));
  const end = Math.max(...allValues.map((item) => item.time));
  const x = (time) => padding.left + (time - start) * (width - padding.left - padding.right) / Math.max(1, end - start);
  const rangeFor = (axis) => {
    const numbers = visibleDatasets
      .filter((dataset) => (dataset.axis || 'left') === axis)
      .flatMap((dataset) => dataset.values.map((item) => item.value));
    if (!numbers.length) return null;
    let minimum = Math.min(...numbers);
    let maximum = Math.max(...numbers);
    if (minimum === maximum) { minimum -= 1; maximum += 1; }
    return {minimum, maximum};
  };
  const leftRange = rangeFor('left');
  const rightRange = rangeFor('right');
  const primaryRange = leftRange || rightRange;
  const yFor = (value, axis) => {
    const range = (axis === 'right' ? rightRange : leftRange) || primaryRange;
    return padding.top + (range.maximum - value) * (height - padding.top - padding.bottom)
      / (range.maximum - range.minimum);
  };
  context.font = '11px system-ui';
  context.fillStyle = '#789b8b';
  context.strokeStyle = '#1b392e';
  context.lineWidth = 1;
  for (let line = 0; line < 3; line += 1) {
    const value = primaryRange.maximum - line * (primaryRange.maximum - primaryRange.minimum) / 2;
    const lineY = yFor(value, leftRange ? 'left' : 'right');
    context.beginPath(); context.moveTo(padding.left, lineY); context.lineTo(width - padding.right, lineY); context.stroke();
    const primaryDataset = visibleDatasets.find((dataset) => (dataset.axis || 'left') === (leftRange ? 'left' : 'right'));
    context.fillText(`${value.toFixed(1)}${primaryDataset?.suffix || ''}`, 0, lineY + 4);
    if (leftRange && rightRange) {
      const rightValue = rightRange.maximum - line * (rightRange.maximum - rightRange.minimum) / 2;
      context.fillText(
        `${rightValue.toFixed(2)}${visibleDatasets.find((dataset) => dataset.axis === 'right')?.suffix || ''}`,
        width - padding.right + 5, lineY + 4,
      );
    }
  }
  const visibleRestarts = restartTimes.filter((time) => time >= start && time <= end);
  context.save();
  context.strokeStyle = '#a43838';
  context.fillStyle = '#a43838';
  context.setLineDash([4, 4]);
  visibleRestarts.forEach((time) => {
    const markerX = x(time);
    context.beginPath(); context.moveTo(markerX, padding.top); context.lineTo(markerX, height - padding.bottom); context.stroke();
    context.beginPath(); context.moveTo(markerX - 4, padding.top); context.lineTo(markerX + 4, padding.top); context.lineTo(markerX, padding.top + 6); context.fill();
  });
  context.restore();
  visibleDatasets.forEach((dataset) => {
    context.strokeStyle = dataset.color;
    context.lineWidth = 2.5;
    context.beginPath();
    dataset.values.forEach((item, index) => index
      ? context.lineTo(x(item.time), yFor(item.value, dataset.axis || 'left'))
      : context.moveTo(x(item.time), yFor(item.value, dataset.axis || 'left')));
    context.stroke();
    dataset.values.forEach((item) => {
      context.beginPath(); context.arc(x(item.time), yFor(item.value, dataset.axis || 'left'), 3, 0, Math.PI * 2);
      context.fillStyle = dataset.color; context.fill();
    });
  });
  let legendX = padding.left;
  visibleDatasets.forEach((dataset) => {
    context.fillStyle = dataset.color;
    context.fillRect(legendX, 10, 12, 3);
    context.fillStyle = '#789b8b';
    context.fillText(dataset.label, legendX + 17, 15);
    legendX += 22 + context.measureText(dataset.label).width;
  });
  if (visibleRestarts.length) {
    context.fillStyle = '#a43838'; context.fillRect(legendX, 10, 12, 3);
    context.fillStyle = '#789b8b'; context.fillText('Reinicio', legendX + 17, 15);
  }
  context.fillStyle = '#789b8b';
  context.fillText(new Date(start * 1000).toLocaleDateString('es-ES'), padding.left, height - 7);
  const lastLabel = new Date(end * 1000).toLocaleDateString('es-ES');
  context.fillText(lastLabel, Math.max(padding.left, width - context.measureText(lastLabel).width - padding.right), height - 7);
};

const detail = document.querySelector('.node-detail');
if (detail) {
  const rangeControl = detail.querySelector('.history-range');
  const rangeButtons = [...(rangeControl?.querySelectorAll('[data-history-range]') || [])];
  const validRanges = new Set(rangeButtons.map((button) => button.dataset.historyRange));
  const chartDefinitions = [
    {
      series: 'battery', datasets: (history) => [
        {
          label: 'Batería', color: '#6e9f20', suffix: '%',
          values: history.telemetry.flatMap((item) => item.device_metrics?.battery_level === undefined
            ? [] : [{time: item.received_at, value: Number(item.device_metrics.battery_level)}]),
        },
        {
          label: 'Voltaje', color: '#db9c37', suffix: ' V', axis: 'right',
          values: history.telemetry.flatMap((item) => item.device_metrics?.voltage === undefined
            ? [] : [{time: item.received_at, value: Number(item.device_metrics.voltage)}]),
        },
      ],
    },
    {
      series: 'signal', datasets: (history) => [{
        label: 'SNR', color: '#35e89a', suffix: ' dB',
        values: history.signal.flatMap((item) => item.rx_snr === null
          ? [] : [{time: item.received_at, value: Number(item.rx_snr)}]),
      }],
    },
    {
      series: 'radio', datasets: (history) => [
        {
          label: 'Canal', color: '#35e89a', suffix: '%',
          values: history.telemetry.flatMap((item) => item.device_metrics?.channel_utilization === undefined
            ? [] : [{time: item.received_at, value: Number(item.device_metrics.channel_utilization)}]),
        },
        {
          label: 'Transmisión', color: '#7d5db0', suffix: '%',
          values: history.telemetry.flatMap((item) => item.device_metrics?.air_util_tx === undefined
            ? [] : [{time: item.received_at, value: Number(item.device_metrics.air_util_tx)}]),
        },
      ],
    },
  ];
  const restartTimes = (history) => {
    const uptime = history.telemetry.flatMap((item) => item.device_metrics?.uptime_seconds === undefined
      ? [] : [{time: Number(item.received_at), value: Number(item.device_metrics.uptime_seconds)}])
      .filter((item) => Number.isFinite(item.time) && Number.isFinite(item.value))
      .sort((left, right) => left.time - right.time);
    return uptime.flatMap((item, index) => index && item.value < uptime[index - 1].value ? [item.time] : []);
  };
  const renderHistory = async (range) => {
    rangeButtons.forEach((button) => { button.disabled = true; });
    try {
      const response = await fetch(`/api/nodes/${encodeURIComponent(detail.dataset.nodeId)}/history?range=${range}`);
      if (!response.ok) throw new Error(`History request failed: ${response.status}`);
      const history = await response.json();
      const restarts = restartTimes(history);
      chartDefinitions.forEach((definition) => {
        drawHistoryChart(
          detail.querySelector(`[data-series="${definition.series}"]`),
          definition.datasets(history), restarts,
        );
      });
      rangeButtons.forEach((button) => {
        const active = button.dataset.historyRange === range;
        button.classList.toggle('active', active);
        button.setAttribute('aria-pressed', String(active));
      });
      localStorage.setItem('meshpulse-history-range', range);
    } finally {
      rangeButtons.forEach((button) => { button.disabled = false; });
    }
  };
  rangeButtons.forEach((button) => button.addEventListener('click', () => renderHistory(button.dataset.historyRange)));
  const savedRange = localStorage.getItem('meshpulse-history-range');
  renderHistory(validRanges.has(savedRange) ? savedRange : '7d').catch(() => {});
}
const navigationGroups = [...document.querySelectorAll('.topnav .nav-group')];
navigationGroups.forEach((group) => group.addEventListener('toggle', () => {
  if (!group.open) return;
  navigationGroups.forEach((other) => { if (other !== group) other.open = false; });
}));
document.addEventListener('click', (event) => {
  if (event.target.closest('.topnav')) return;
  navigationGroups.forEach((group) => { group.open = false; });
});
