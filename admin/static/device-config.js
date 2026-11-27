(() => {
  const page = document.querySelector('[data-device-config]');
  if (!page) return;

  const form = page.querySelector('#device-config-form');
  const fixedFields = page.querySelector('.fixed-position-fields');
  const wifiFields = page.querySelector('.wifi-fields');
  const result = page.querySelector('.generator-result');
  let generatedYaml = '';
  let generatedFilename = 'meshpulse-node.yaml';
  let generatedCommands = '';
  const cannedMessages = 'Estoy bien|Recibido|Voy de camino|He llegado|Necesito ayuda|Llamame|Me retraso|Sin cobertura movil|Donde estas?|Me recibes?|Voy a casa|Estoy parado|Necesito recogida|Todo bien?|Espera ahi|Si|No|Vale';

  const value = (name) => form.elements[name].value.trim();
  const checked = (name) => form.elements[name].checked;
  const yamlString = (text) => JSON.stringify(String(text));
  const yamlBool = (state) => state ? 'true' : 'false';
  const shellQuote = (text) => `'${String(text).replaceAll("'", `'"'"'`)}'`;
  const safeFilename = (text) => (text.toLowerCase().normalize('NFD').replace(/[\u0300-\u036f]/g, '').replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '') || 'nodo');

  const updateVisibility = () => {
    const fixed = value('mobility') === 'fixed';
    fixedFields.hidden = !fixed;
    ['latitude', 'longitude'].forEach((name) => { form.elements[name].required = fixed; });
    wifiFields.hidden = value('internet') !== 'wifi';
    form.elements.wifi_ssid.required = value('internet') === 'wifi';
    const target = form.elements.connection_target;
    const serial = value('connection') === 'serial';
    if (!target.dataset.edited || target.value === '/dev/ttyUSB0' || /^192\.168\./.test(target.value)) {
      target.value = serial ? '/dev/ttyUSB0' : '192.168.1.100';
    }
  };

  ['mobility', 'internet', 'connection'].forEach((name) => form.elements[name].addEventListener('change', updateVisibility));
  form.elements.connection_target.addEventListener('input', () => { form.elements.connection_target.dataset.edited = 'true'; });
  updateVisibility();

  const selectedChannels = () => [...form.querySelectorAll('input[name="channels"]:checked')];

  const resolveChannelUrl = async () => {
    const selected = selectedChannels();
    if (!selected.length) return value('channel_url');
    const payload = new FormData();
    payload.append('csrf', value('csrf'));
    selected.forEach((input) => payload.append('channels', input.value));
    ['primary', 'uplinks', 'downlinks', 'positions', 'precise_positions'].forEach((name) => {
      form.querySelectorAll(`input[name="${name}"]:checked`).forEach((input) => payload.append(name, input.value));
    });
    const response = await fetch(form.dataset.channelUrlEndpoint, {
      method: 'POST', body: payload, credentials: 'same-origin', headers: {'Accept': 'application/json'},
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || 'No se pudo generar el enlace de canales.');
    return data.url;
  };

  const buildYaml = (channelUrl) => {
    const fixed = value('mobility') === 'fixed';
    const wifi = value('internet') === 'wifi';
    const gps = value('gps') === 'yes';
    const tls = value('broker_mode') === 'tls';
    const map = checked('map_reporting');
    const telemetry = checked('telemetry');
    const smart = checked('smart_position');
    const lines = [
      '# Perfil generado por MeshPulse',
      `owner: ${yamlString(value('long_name'))}`,
      `owner_short: ${yamlString(value('short_name'))}`,
    ];
    if (channelUrl) lines.push(`channel_url: ${yamlString(channelUrl)}`);
    if (fixed) {
      lines.push('location:', `  lat: ${Number(value('latitude'))}`, `  lon: ${Number(value('longitude'))}`, `  alt: ${Number(value('altitude') || 0)}`);
    }
    lines.push(
      'config:',
      '  device:',
      `    role: ${value('role')}`,
      '    nodeInfoBroadcastSecs: 86400',
      '  bluetooth:',
      `    enabled: ${yamlBool(!wifi)}`,
      '  network:',
      `    wifiEnabled: ${yamlBool(wifi)}`,
    );
    if (wifi) lines.push(`    wifiSsid: ${yamlString(value('wifi_ssid'))}`, `    wifiPsk: ${yamlString(value('wifi_password'))}`);
    lines.push(
      '  position:',
      `    fixedPosition: ${yamlBool(fixed)}`,
      `    gpsMode: ${gps && !fixed ? 'ENABLED' : 'NOT_PRESENT'}`,
      '    positionBroadcastSecs: 86400',
      `    positionBroadcastSmartEnabled: ${yamlBool(smart && !fixed)}`,
      '    broadcastSmartMinimumDistance: 500',
      '    broadcastSmartMinimumIntervalSecs: 300',
      '  lora:',
      '    configOkToMqtt: true',
      '    ignoreMqtt: false',
      'module_config:',
      '  mqtt:',
      '    enabled: true',
      `    address: ${yamlString(page.dataset.mqttDomain)}`,
      `    username: ${yamlString(value('mqtt_username'))}`,
      `    password: ${yamlString(value('mqtt_password'))}`,
      `    root: ${yamlString(page.dataset.mqttRoot)}`,
      '    encryptionEnabled: true',
      '    jsonEnabled: false',
      `    tlsEnabled: ${yamlBool(tls)}`,
      `    proxyToClientEnabled: ${yamlBool(!wifi)}`,
      `    mapReportingEnabled: ${yamlBool(map)}`,
      '    mapReportSettings:',
      '      publishIntervalSecs: 3600',
      `      positionPrecision: ${Number(value('map_precision'))}`,
      `      shouldReportLocation: ${yamlBool(map)}`,
      '  neighborInfo:',
      '    enabled: true',
      '    updateInterval: 14400',
      '    transmitOverLora: false',
      '  telemetry:',
      `    deviceTelemetryEnabled: ${yamlBool(telemetry)}`,
      '    deviceUpdateInterval: 86400',
      '',
    );
    return lines.join('\n');
  };

  const renderResult = (channelUrl) => {
    const fixed = value('mobility') === 'fixed';
    const wifi = value('internet') === 'wifi';
    const gps = value('gps') === 'yes';
    const connectionFlag = value('connection') === 'serial' ? '--port' : '--host';
    const target = value('connection_target');
    const prefix = `meshtastic ${connectionFlag} ${shellQuote(target)}`;
    generatedFilename = `meshpulse-${safeFilename(value('long_name'))}.yaml`;
    generatedYaml = buildYaml(channelUrl);
    generatedCommands = `${prefix} --configure ${shellQuote(generatedFilename)}\n${prefix} --set-canned-message ${shellQuote(cannedMessages)}\n${prefix} --reboot --wait-to-disconnect 20`;

    result.querySelector('.result-placeholder').hidden = true;
    result.querySelector('.result-content').hidden = false;
    result.querySelector('.result-name').textContent = value('long_name');
    const profileLabels = [
      value('role'), fixed ? 'FIJO' : 'MÓVIL', gps ? 'GPS' : 'SIN GPS', wifi ? 'WI-FI' : 'PROXY MÓVIL', value('broker_mode') === 'tls' ? 'TLS' : `MQTT ${page.dataset.mqttPort}`,
    ];
    profileLabels.push('VECINOS MQTT');
    result.querySelector('.profile-chips').replaceChildren(...profileLabels.map((label) => { const chip = document.createElement('span'); chip.textContent = label; return chip; }));
    result.querySelector('.install-command').textContent = generatedCommands;
    result.querySelector('.yaml-preview code').textContent = generatedYaml;
    const warning = result.querySelector('.profile-warning');
    const warnings = [];
    if (!fixed && !gps && wifi && checked('map_reporting')) warnings.push('Este nodo no tiene una fuente de posición: el mapa MQTT permanecerá vacío mientras no reciba ubicación desde un móvil.');
    if (checked('smart_position') && !fixed) warnings.push('La posición inteligente puede generar transmisiones LoRa adicionales cuando el nodo se mueve.');
    if (!channelUrl) warnings.push('El perfil no modifica los canales. Selecciónalos en el paso 04 o añade un enlace externo.');
    warning.textContent = warnings.join(' ');
    warning.hidden = warnings.length === 0;
  };

  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    if (!form.reportValidity()) return;
    const error = form.querySelector('[data-channel-error]');
    const submit = form.querySelector('[type="submit"]');
    error.hidden = true;
    submit.disabled = true;
    try {
      const channelUrl = await resolveChannelUrl();
      renderResult(channelUrl);
      if (window.innerWidth < 900) result.scrollIntoView({behavior: 'smooth', block: 'start'});
    } catch (failure) {
      error.textContent = failure.message;
      error.hidden = false;
      error.scrollIntoView({behavior: 'smooth', block: 'center'});
    } finally {
      submit.disabled = false;
    }
  });

  result.querySelector('.download-config').addEventListener('click', () => {
    const url = URL.createObjectURL(new Blob([generatedYaml], {type: 'application/yaml'}));
    const link = document.createElement('a');
    link.href = url; link.download = generatedFilename; link.click();
    URL.revokeObjectURL(url);
  });
  result.querySelector('.copy-command').addEventListener('click', async (event) => {
    await navigator.clipboard.writeText(generatedCommands);
    event.currentTarget.textContent = 'Copiado';
    setTimeout(() => { event.currentTarget.textContent = 'Copiar comandos'; }, 1500);
  });
  result.querySelector('.show-config').addEventListener('click', (event) => {
    const preview = result.querySelector('.yaml-preview');
    preview.hidden = !preview.hidden;
    event.currentTarget.textContent = preview.hidden ? 'Ver YAML' : 'Ocultar YAML';
  });
})();
