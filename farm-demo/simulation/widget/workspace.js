/* Native dashboard widget. ThingsBoard's HttpClient supplies the current JWT. */
self.onInit = function () {
  const ctx = self.ctx;
  const root = ctx.$container[0].querySelector('.fw-sim');
  const find = selector => root.querySelector(selector);
  const content = find('[data-content]');
  const dialog = find('[data-reset-dialog]');
  const base = '/api/farm-simulation';
  const page = ctx.settings.page || 'default';
  const requests = new Set();
  const dirty = new Set();
  let stopped = false;
  let pending = false;
  let available = false;
  let version = 0;
  let state;
  let archive = '';
  let eventFilter = 'all';
  let history;
  let timer;
  const summary = {
    devices: ['Thiết bị', 'Theo dõi trạng thái bơm tưới, van điều tiết và quạt thông gió.'],
    automation: ['Tự động hóa', 'Các điều kiện và quyết định được xác nhận bởi bộ điều khiển.'],
    history: ['Lịch sử thời tiết', 'Xem xu hướng môi trường và trạng thái đồng bộ của từng bản ghi.'],
    alerts: ['Cảnh báo & hoạt động', 'Các thay đổi điều kiện, quyết định điều khiển và thao tác trong phiên hiện tại.'],
    scenarios: ['Kịch bản vận hành', 'Thiết lập điều kiện môi trường và theo dõi phản hồi của hệ thống.'],
  };
  const fields = [
    ['temperature', 'Nhiệt độ ngoài trời', '°C'], ['humidity', 'Độ ẩm không khí', '%'],
    ['wind', 'Tốc độ gió', 'm/s'], ['rain_rate', 'Cường độ mưa', 'mm/h'],
    ['soil', 'Độ ẩm đất', '%'], ['tank', 'Mực nước bồn', '%'],
    ['indoor', 'Nhiệt độ nhà màng', '°C'], ['indoor_humidity', 'Độ ẩm nhà màng', '%'],
    ['pressure', 'Áp suất', 'hPa'], ['direction', 'Hướng gió', '°'],
  ];
  const switches = {
    auto_env: 'Tự biến động thời tiết', auto: 'Điều khiển tự động',
    manual_stop: 'Tạm dừng tưới thủ công', lora: 'Đường truyền LoRaWAN', lte: 'Đường truyền 4G',
  };
  const names = {IDLE: 'Chờ nhu cầu', RUNNING: 'Đang tưới', PAUSED: 'Tạm dừng',
    RECOVERING: 'Chờ phục hồi', LOCKED: 'Khóa an toàn'};
  const kinds = {system: 'Vận hành', state: 'Trạng thái', irrigation: 'Tưới', ventilation: 'Thông gió',
    fault: 'Lỗi thiết bị', alert: 'Cảnh báo', network: 'Kết nối', sensor: 'Chất lượng mẫu'};
  const delivery = {STATION: 'Chờ tại trạm', EDGE: 'Chờ tại Edge', SYNCED: 'Đã xác minh'};
  const descriptions = {
    normal: 'Về điều kiện ban đầu, giữ nguyên phiên và bộ đếm.',
    wind: 'Kiểm tra ngừng tưới khi gió mạnh.',
    rain: 'Kiểm tra mưa liên tục và tích lũy.',
    heat: 'Tăng nhu cầu thông gió nhà màng.',
    dry: 'Tạo nhu cầu tưới với nguồn nước đủ.',
    combined: 'Quan sát nhiều điều kiện chặn cùng lúc.',
    recover: 'Đưa gió, mưa và nhiệt về mức an toàn; không xóa lỗi hay mưa tích lũy.',
  };
  const escape = value => String(value ?? '—').replace(/[&<>"']/g,
    char => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[char]));
  // A running service may still return messages from before the dashboard update.
  const operatorText = text => String(text).replace(/mô phỏng/giu, 'demo');
  const number = (value, digits = 1) => typeof value === 'number' && Number.isFinite(value)
    ? value.toLocaleString('vi-VN', {maximumFractionDigits: digits, minimumFractionDigits: digits}) : '—';
  const clock = seconds => [Math.floor(seconds / 3600), Math.floor(seconds / 60) % 60, seconds % 60]
    .map(value => String(value).padStart(2, '0')).join(':');
  const time = stamp => new Date(stamp).toLocaleString('vi-VN', {dateStyle: 'short', timeStyle: 'medium'});
  const badge = (text, color = '') => `<span class="fw-badge ${color}">${escape(text)}</span>`;
  const irrigationBadge = s => badge(names[s.state], {
    LOCKED: 'fw-red', PAUSED: 'fw-amber', RECOVERING: 'fw-amber', IDLE: 'fw-neutral',
  }[s.state] || '');
  const intro = () => `<div class="fw-intro"><span class="fw-eyebrow">TRẠM THỜI TIẾT / KHU CANH TÁC 01</span>
    <h1 id="fw-page-title">${summary[page][0]}</h1><p>${summary[page][1]}</p></div>`;
  const button = (label, action, color = 'fw-secondary') =>
    `<button type="button" class="fw-button ${color}" data-action="${action}">${label}</button>`;
  const jump = (label, target) =>
    `<button type="button" class="fw-button fw-secondary" data-page="${target}">${label}</button>`;

  function replaceContent(html) {
    const focused = root.ownerDocument.activeElement;
    let selector;
    if (content.contains(focused)) {
      if (focused.dataset.page) selector = `[data-page="${focused.dataset.page}"]`;
      if (focused.matches('[data-device-link]')) selector = '[data-device-link]';
    }
    content.innerHTML = html;
    if (selector) content.querySelector(selector)?.focus({preventScroll: true});
  }

  function connection(s) {
    if (!s.lora && !s.lte) return 'LoRaWAN và 4G đang gián đoạn';
    if (!s.lora) return 'LoRaWAN đang gián đoạn';
    if (!s.lte) return '4G đang gián đoạn';
    if (s.cloud.error) return 'ThingsBoard đang thử lại';
    if (s.counts.EDGE || s.cloud.prior_pending || !s.cloud.last_verified) return 'Đang đồng bộ ThingsBoard';
    return 'ThingsBoard đã xác minh';
  }

  function queue(s) {
    return `<article class="fw-card" data-sync>
      <div class="fw-row"><h2>Đường truyền dữ liệu</h2>${badge('TRẠM → EDGE → THINGSBOARD', 'fw-neutral')}</div>
      <p>${escape(connection(s))}</p>
      <div class="fw-queue">
        <div><strong class="fw-number" data-stage="STATION">${s.counts.STATION || 0}</strong><small>Chờ tại trạm</small></div>
        <div><strong class="fw-number" data-stage="EDGE">${s.counts.EDGE || 0}</strong><small>Chờ tại Edge</small></div>
        <div><strong class="fw-number" data-stage="SYNCED">${s.counts.SYNCED || 0}</strong><small>Đã xác minh</small></div>
      </div>
      <p class="fw-footnote">${s.cloud.error ? escape(s.cloud.error) : s.cloud.last_verified
        ? `Xác minh gần nhất: ${escape(time(s.cloud.last_verified))}` : 'Chưa nhận xác nhận từ lịch sử ThingsBoard.'}
        ${s.cloud.prior_pending ? ` · ${s.cloud.prior_pending} bản ghi từ phiên trước đang chờ.` : ''}</p></article>`;
  }

  function device(key, label, value, reason, status) {
    return `<div class="fw-device" data-device="${key}">
      <div class="fw-row"><h3>${label} ${status}</h3><strong class="fw-number">${value}%</strong></div>
      <p>${escape(reason)}</p><div class="fw-track" aria-hidden="true"><div style="width:${value}%"></div></div></div>`;
  }

  function devices(s) {
    return `<article class="fw-card"><div class="fw-row"><h2>Thiết bị chấp hành</h2>
      ${s.auto ? badge('Tự động') : badge('Tắt tự động', 'fw-neutral')}</div>
      ${device('pump', 'Máy bơm tưới', s.pump, s.reason, irrigationBadge(s))}
      ${device('valve', 'Van điều tiết', s.valve, `Lưu lượng: ${number(s.flow)} L/phút`,
        badge(s.valve ? 'Đang mở' : 'Đã đóng', s.valve ? '' : 'fw-neutral'))}
      ${device('fan', 'Quạt thông gió', s.fan, s.fan_reason, s.fan_lock ? badge('Khóa an toàn', 'fw-red')
        : badge(s.fan ? 'Đang chạy' : 'Đã dừng', s.fan ? '' : 'fw-neutral'))}
      <p>Tổng lượng nước đã tưới: <strong>${number(s.water, 2)} L</strong></p></article>`;
  }

  function safety(s) {
    const messages = [s.lock, ...s.blockers, s.fan_lock ? 'Quạt đang khóa; cần kiểm tra thiết bị.' : null,
      s.fault !== 'none' ? `Kịch bản lỗi: ${s.config.faults[s.fault]}` : null].filter(Boolean);
    return `<article class="fw-card" data-safety><div class="fw-row"><h2>Điều kiện vận hành</h2>${irrigationBadge(s)}</div>
      <p>${escape(s.reason)}${s.state === 'RECOVERING' && s.recovery_remaining
        ? ` · Còn ít nhất ${s.recovery_remaining} giây theo đồng hồ phiên` : ''}.</p>
      ${messages.length ? `<ul class="fw-list">${messages.map(value => `<li>${escape(value)}</li>`).join('')}</ul>` : ''}
      <p>Đất: <strong>${s.demand ? 'Còn nhu cầu tưới' : 'Chưa xác nhận nhu cầu'}</strong>
      · Tự động: <strong>${s.auto ? 'Bật' : 'Tắt'}</strong></p></article>`;
  }

  function events(s, limit) {
    const selected = s.events.filter(event => eventFilter === 'all' || (eventFilter === 'warnings'
      ? ['alert', 'fault', 'sensor'].includes(event.kind) : ['irrigation', 'ventilation', 'state'].includes(event.kind)));
    if (!selected.length) return '<p>Chưa có sự kiện phù hợp.</p>';
    return `<ol class="fw-events">${selected.slice(0, limit).map(event => `
      <li class="fw-event" data-kind="${escape(event.kind)}"><i aria-hidden="true"></i><div>
        <small><span class="fw-clock">${clock(event.t)}</span> · ${escape(kinds[event.kind])}</small>
        <p>${escape(operatorText(event.message))}</p></div></li>`).join('')}</ol>`;
  }

  function metric(label, value, unit, note = '', valid = true, digits = 1) {
    return `<article class="fw-card fw-metric"><span>${label}</span>
      <strong class="fw-number">${valid ? `${number(value, digits)} ${unit}` : '—'}</strong>
      <small>${valid ? escape(note) : 'Mẫu không hợp lệ'}</small></article>`;
  }

  function dashboard(s) {
    const e = s.env;
    return `<div class="fw-hero">
      <div><span class="fw-eyebrow">KHU CANH TÁC 01 / TRẠM THỜI TIẾT</span>
      <h1 id="fw-page-title">Tổng quan trang trại</h1><p>${escape(s.reason)}</p>
      <div class="fw-actions">${irrigationBadge(s)}${jump('Mở kịch bản', 'scenarios')}</div>
      <p class="fw-hero-outputs">Bơm <strong>${s.pump}%</strong> · Van <strong>${s.valve}%</strong> · Quạt <strong>${s.fan}%</strong></p></div>
      <div class="fw-weather"><small>NHIỆT ĐỘ NGOÀI TRỜI</small><strong class="fw-number">${number(e.temperature)}°</strong>
      <small>Độ ẩm ${number(e.humidity, 0)}%</small></div>
      </div>
      <div class="fw-row fw-section"><h2>Môi trường tại trạm</h2><span class="fw-footnote fw-subtle">Cập nhật trực tiếp</span></div>
      <div class="fw-metrics">
      ${metric('Tốc độ gió', e.wind, 'm/s', `Hướng ${number(e.direction, 0)}°`, s.valid.wind)}
      ${metric('Mưa trong 10 phút', s.rain10, 'mm', `${number(e.rain_rate, 0)} mm/h hiện tại`, true, 2)}
      ${metric('Độ ẩm đất', e.soil, '%', s.demand ? 'Còn nhu cầu nước' : 'Theo dõi nhu cầu', s.valid.soil)}
      ${metric('Mực nước bồn', e.tank, '%', 'Nguồn nước tưới')}
      ${metric('Nhiệt nhà màng', e.indoor, '°C', 'Nhiệt độ trong nhà màng', s.valid.indoor)}
      ${metric('Ẩm nhà màng', e.indoor_humidity, '%', 'Độ ẩm trong nhà màng')}
      ${metric('Áp suất', e.pressure, 'hPa', 'Áp suất khí quyển', true, 0)}
      ${metric('Tổng mưa phiên', s.rain_total, 'mm', 'Tích lũy trong phiên', true, 2)}
      </div>
      <div class="fw-panels"><div class="fw-stack">${devices(s)}${safety(s)}</div>
      <div class="fw-stack">${queue(s)}<article class="fw-card"><h2>Hoạt động gần đây</h2>${events(s, 5)}
      ${jump('Xem cảnh báo & hoạt động', 'alerts')}</article></div></div>`;
  }

  function automation(s) {
    const r = s.config.rules;
    const rules = [
      ['Nhu cầu tưới', `Đất ≤${r.soil_on}% trong ${r.dry_confirm} giây để bắt đầu; ≥${r.soil_off}% trong ${r.wet_confirm} giây để kết thúc.`,
        s.demand ? 'Có nhu cầu' : 'Chưa có nhu cầu'],
      ['Gió', `Trung bình ${r.wind_samples} mẫu ≥${r.wind_on} m/s sẽ chặn tưới. Xóa cảnh báo khi dưới ${r.wind_off} m/s trong ${r.safe_confirm} giây.`,
        s.wind_alarm ? 'Đang chặn' : 'Đang theo dõi'],
      ['Mưa', `Chặn tưới khi tích lũy ≥${r.rain_on} mm trong 10 phút hoặc cường độ ≥${r.rain_rate} mm/h trong ${r.rain_confirm} giây. Báo động tích lũy chỉ hết sau ${r.safe_confirm} giây dưới ${r.rain_off} mm và gần như tạnh.`,
        s.rain_alarm || s.sustained_rain ? 'Đang chặn' : 'Đang theo dõi'],
      ['Nguồn nước và lỗi', `Tạm dừng dưới ${r.tank_min}%; khóa ở mức ≤${r.tank_critical}%, khi bơm lỗi hoặc sau ${r.invalid_limit} mẫu lỗi gió/đất liên tiếp. Lỗi quạt khóa riêng.`,
        s.lock || s.fan_lock ? 'Đang khóa' : 'Không khóa'],
      ['Tự phục hồi', `Còn nhu cầu, không có điều kiện chặn và đủ ${r.safe_confirm} giây an toàn. Bơm chờ ít nhất ${r.cooldown} giây từ lần tắt; khóa nghiêm trọng cần xác nhận thủ công.`,
        names[s.state]],
      ['Thông gió', `Cấp 0/30/50/75/100% theo ngưỡng 28/30/33/35 °C, vùng trễ ${r.fan_hysteresis} °C, xác nhận cấp trong ${r.fan_confirm} giây. Độ ẩm trong/ngoài có thể tăng cấp.`,
        `${s.fan}%`],
    ];
    return `${intro()}<div class="fw-panels"><article class="fw-card"><h2>Quy tắc điều khiển</h2>
      ${rules.map(([title, description, status]) => `<div class="fw-rule"><div class="fw-row">
        <h3>${title}</h3>${badge(status, 'fw-neutral')}</div><p>${description}</p></div>`).join('')}
      </article><div class="fw-stack">${safety(s)}<article class="fw-card"><h2>Quyết định gần đây</h2>${events(s, 8)}</article></div></div>`;
  }

  function controlField([key, label, unit], s) {
    const [min, max] = s.config.ranges[key];
    return `<div class="fw-field"><div class="fw-row"><label for="fw-${key}">${label}</label>
      <div><input id="fw-${key}" data-number="${key}" type="number" min="${min}" max="${max}" step="any"
      required aria-label="${label} (${unit})"> <small>${unit}</small></div></div>
      <input data-range="${key}" type="range" min="${min}" max="${max}" step="0.1" aria-label="Điều chỉnh ${label.toLowerCase()}"></div>`;
  }

  function lab(s) {
    const toggle = key => `<div class="fw-row fw-switch"><label for="fw-${key}">${switches[key]}</label>
      <input id="fw-${key}" data-switch="${key}" type="checkbox"></div>`;
    return `${intro()}<div class="fw-panels"><fieldset class="fw-control-set fw-stack" data-controls aria-label="Điều khiển kịch bản">
      <article class="fw-card"><div class="fw-row"><h2>Kịch bản nhanh</h2><div class="fw-actions">
      <label for="fw-speed">Tốc độ phiên</label><select id="fw-speed" data-speed>
      ${s.config.speeds.map(speed => `<option value="${speed}">${speed}×</option>`).join('')}</select>
      ${button('Phiên mới', 'reset')}</div></div>
      <div class="fw-actions">${Object.entries(s.config.presets).map(([key, label]) =>
        `<button type="button" class="fw-button fw-secondary fw-preset" data-preset="${key}" title="${escape(descriptions[key])}">${escape(label)}</button>`
      ).join('')}</div><p data-preset-note>Chọn một kịch bản để áp dụng vào phiên đang chạy.</p></article>
      <article class="fw-card"><h2>Thông số môi trường</h2>
      <p>Chọn giá trị đầu vào để thử kịch bản mới. Mực nước và độ ẩm đất tiếp tục thay đổi theo chu kỳ tưới.</p>
      <form data-values-form><div class="fw-controls">${fields.map(field => controlField(field, s)).join('')}</div>
        <div class="fw-actions"><button type="submit" class="fw-button" data-apply>Áp dụng thông số</button>
        ${button('Hủy chỉnh sửa', 'discard')}</div></form></article>
      <article class="fw-card"><h2>Cảm biến, thiết bị & điều khiển</h2>
      ${toggle('auto_env')}${toggle('auto')}${toggle('manual_stop')}
      <div class="fw-row fw-switch"><label for="fw-fault">Kịch bản lỗi</label><select id="fw-fault" data-fault>
        ${Object.entries(s.config.faults).map(([key, label]) => `<option value="${key}">${escape(label)}</option>`).join('')}</select></div>
      <div class="fw-actions fw-section">${button('Chèn một mẫu gió nhiễu', 'noise')}
        ${button('Xác nhận kiểm tra an toàn', 'unlock')}</div>
      <p data-ack-note></p></article>
      <article class="fw-card"><h2>Kịch bản mạng</h2>
      <p>Thử gián đoạn từng đường truyền và theo dõi hàng đợi tại trạm hoặc Edge.</p>
      ${toggle('lora')}${toggle('lte')}</article></fieldset>
      <div class="fw-stack fw-now" data-lab-status></div></div>`;
  }

  function updateLab(s) {
    for (const [key] of fields) {
      const input = find(`[data-number="${key}"]`);
      const slider = find(`[data-range="${key}"]`);
      if (!dirty.has(key) && root.ownerDocument.activeElement !== input && root.ownerDocument.activeElement !== slider) {
        input.value = slider.value = s.env[key];
      }
    }
    for (const key of Object.keys(switches)) find(`[data-switch="${key}"]`).checked = s[key];
    find('[data-fault]').value = s.fault;
    find('[data-speed]').value = s.speed;
    for (const element of root.querySelectorAll('[data-preset]')) {
      element.setAttribute('aria-pressed', String(element.dataset.preset === s.preset));
    }
    find('[data-preset-note]').textContent = s.preset ? descriptions[s.preset]
      : 'Chọn một kịch bản để áp dụng vào phiên đang chạy.';
    find('[data-ack-note]').textContent = s.lock || s.fan_lock
      ? s.can_unlock ? 'Đủ điều kiện xác nhận. Thiết bị chỉ hoạt động lại khi có nhu cầu.'
        : `Gỡ lỗi và giữ điều kiện an toàn: ${s.healthy}/${s.config.rules.safe_confirm} giây xác nhận.`
      : 'Xác nhận thủ công chỉ áp dụng khi có khóa an toàn nghiêm trọng.';
    find('[data-lab-status]').innerHTML = `${safety(s)}${devices(s)}${queue(s)}
      <article class="fw-card"><h2>Hoạt động trực tiếp</h2>${events(s, 4)}</article>`;
    labControls();
  }

  function labControls() {
    if (page !== 'scenarios' || !find('[data-controls]')) return;
    find('[data-controls]').disabled = pending || !available;
    find('[data-apply]').disabled = !dirty.size;
    find('[data-action="discard"]').disabled = !dirty.size;
    find('[data-action="unlock"]').disabled = !state.can_unlock;
  }

  function historyShell() {
    return `${intro()}<article class="fw-card"><div class="fw-row"><label for="fw-archive">Phiên vận hành</label>
      <select id="fw-archive" data-archive><option value="">Phiên đang chạy</option></select></div>
      <p class="fw-footnote">Tối đa 160 bản ghi mới nhất, lấy mẫu mỗi phút theo đồng hồ phiên và khi có sự kiện.</p>
      </article><div data-history></div>`;
  }

  function chart(rows, title, unit, series, fixed) {
    const values = rows.flatMap(row => series.map(([, , get]) => get(row))).filter(Number.isFinite);
    if (!values.length) return `<article class="fw-card"><h2>${title}</h2><p>Chưa có dữ liệu hợp lệ.</p></article>`;
    const low = fixed?.[0] ?? Math.floor(Math.min(...values) - 1);
    const high = fixed?.[1] ?? Math.ceil(Math.max(...values) + 1);
    const start = rows[0].t;
    const end = rows.at(-1).t;
    const x = row => 43 + (row.t - start) / Math.max(1, end - start) * 463;
    const y = value => 132 - (value - low) / (high - low) * 115;
    const grid = Array.from({length: 5}, (_, i) => {
      const value = low + (high - low) * i / 4;
      const lineY = y(value);
      return `<line x1="43" y1="${lineY}" x2="506" y2="${lineY}" stroke="#dbe7df" stroke-dasharray="3 4"/>
        <text x="38" y="${lineY + 4}" text-anchor="end">${number(value, 0)}</text>`;
    }).join('');
    const traces = series.map(([, color, get]) => {
      let prev = null;
      return rows.map(row => {
        const value = get(row);
        if (!Number.isFinite(value)) {
          prev = null;
          return '';
        }
        const point = [x(row), y(value)];
        const line = prev ? `<line x1="${prev[0]}" y1="${prev[1]}" x2="${point[0]}" y2="${point[1]}" stroke="${color}" stroke-width="2.2"/>` : '';
        prev = point;
        return `${line}<circle cx="${point[0]}" cy="${point[1]}" r="2" fill="${color}"/>`;
      }).join('');
    }).join('');
    return `<article class="fw-card"><h2>${title} <span class="fw-footnote fw-subtle">(${unit})</span></h2>
      <svg class="fw-chart" viewBox="0 0 525 156" role="img" aria-label="${title}" fill="#50675d" font-size="10">
      ${grid}${traces}<text x="43" y="150">${clock(start)}</text>
      <text x="506" y="150" text-anchor="end">${clock(end)}</text></svg>
      <div class="fw-legend">${series.map(([label, color]) =>
        `<span><i class="fw-key" style="background:${color}"></i>${label}</span>`).join('')}</div></article>`;
  }

  function showHistory(data) {
    history = data;
    const select = find('[data-archive]');
    const options = `<option value="">Phiên đang chạy</option>${data.sessions.filter(session => session.id !== data.active)
      .map(session => `<option value="${escape(session.id)}">${escape(time(session.started))} · ${escape(session.id.slice(0, 6))}</option>`).join('')}`;
    if (select.dataset.options !== options) {
      select.innerHTML = options;
      select.dataset.options = options;
    }
    select.value = archive;
    const rows = data.records;
    const stage = key => badge(delivery[key], key === 'SYNCED' ? '' : 'fw-amber');
    find('[data-history]').innerHTML = `<div class="fw-panels fw-equal">
      ${chart(rows, 'Nhiệt độ', '°C', [['Ngoài trời', '#187157', row => row.env.temperature],
        ['Nhà màng', '#ac601b', row => row.valid.indoor ? row.env.indoor : null]])}
      ${chart(rows, 'Độ ẩm và công suất thiết bị', '%', [['Đất', '#187157', row => row.valid.soil ? row.env.soil : null],
        ['Bơm', '#27699f', row => row.pump], ['Quạt', '#ac601b', row => row.fan]], [0, 100])}</div>
      <article class="fw-card fw-section"><h2>Bản ghi gốc <span class="fw-subtle fw-footnote">· ${rows.length} bản ghi</span></h2>
      <div class="fw-table" tabindex="0" aria-label="Bảng lịch sử có thể cuộn"><table><thead><tr>
        ${['Thời gian phiên', 'Nhiệt (°C)', 'Gió (m/s)', 'Mưa 10p (mm)', 'Đất (%)', 'Bơm (%)', 'Quạt (%)', 'Đồng bộ']
        .map(label => `<th scope="col">${label}</th>`).join('')}</tr></thead><tbody>
      ${[...rows].reverse().map(row => `<tr><td>${clock(row.t)}</td><td>${number(row.env.temperature)}</td>
        <td>${row.valid.wind ? number(row.env.wind) : '—'}</td><td>${number(row.rain10, 2)}</td>
        <td>${row.valid.soil ? number(row.env.soil) : '—'}</td><td>${row.pump}</td><td>${row.fan}</td>
        <td>${stage(row.stage)}</td></tr>`).join('')}</tbody></table></div></article>`;
  }

  function render(s) {
    const newSession = state && s.session !== state.session;
    state = s;
    available = true;
    if (newSession) dirty.clear();
    find('[data-connection]').textContent = connection(s);
    find('[data-live]').classList.toggle('fw-warn', !s.lora || !s.lte || Boolean(s.cloud.error));
    find('[data-time]').textContent = `${clock(s.t)} · ${s.speed}×${s.awaiting_sample ? ' · Chờ mẫu' : ''}`;
    find('[data-session]').textContent = `Phiên ${s.session.slice(0, 6).toUpperCase()} ·`;
    if (page === 'default') {
      replaceContent(dashboard(s));
    } else if (page === 'scenarios') {
      if (!find('[data-controls]')) content.innerHTML = lab(s);
      updateLab(s);
    } else if (page === 'devices') {
      replaceContent(`${intro()}<div class="fw-panels">${devices(s)}<div class="fw-stack">${safety(s)}${queue(s)}
        <article class="fw-card"><h2>Trạm thời tiết · Khu 01</h2>
        <p>Bơm, van và quạt là các đầu ra ảo dùng chung bản ghi của trạm.</p>
        <div class="fw-actions fw-section">${jump('Mở kịch bản', 'scenarios')}
        <a class="fw-button fw-secondary" data-device-link href="/entities/devices/all/${encodeURIComponent(s.cloud.device_id)}">Mở thiết bị ThingsBoard</a>
        </div></article></div></div>`);
    } else if (page === 'automation') {
      content.innerHTML = automation(s);
    } else if (page === 'alerts') {
      if (!find('[data-event-filter]')) content.innerHTML = `${intro()}<div class="fw-panels">
        <article class="fw-card"><div class="fw-row"><h2>Nhật ký phiên</h2>
        <label>Lọc <select data-event-filter><option value="all">Tất cả</option><option value="warnings">Cảnh báo và lỗi</option>
        <option value="outputs">Quyết định điều khiển</option></select></label></div><div data-events></div></article>
        <div class="fw-stack" data-alert-status></div></div>`;
      find('[data-events]').innerHTML = events(s, 100);
      find('[data-alert-status]').innerHTML = safety(s) + queue(s);
    } else if (!find('[data-archive]')) {
      content.innerHTML = historyShell();
    }
  }

  function request(method, path, body) {
    return new Promise((resolve, reject) => {
      const request$ = method === 'GET' ? ctx.http.get(base + path) : ctx.http.post(base + path, body);
      const sub = request$.subscribe({next: resolve, error: reject});
      requests.add(sub);
      sub.add(() => requests.delete(sub));
    });
  }

  function message(text, error = false) {
    const target = find('[data-message]');
    target.hidden = !text;
    target.textContent = text ? operatorText(text) : '';
    target.dataset.error = error;
  }

  async function refresh() {
    if (stopped) return;
    const reading = version;
    try {
      if (!pending) {
        const snapshot = await request('GET', '/state');
        if (!stopped && !pending && version === reading) {
          const recovered = !available;
          render(snapshot);
          if (recovered) message('');
          if (page === 'history') {
            const session = archive;
            const result = await request('GET', `/history${session ? '?session=' + encodeURIComponent(session) : ''}`);
            if (!stopped && session === archive && JSON.stringify(result) !== JSON.stringify(history)) showHistory(result);
          }
        }
      }
    } catch {
      if (!stopped && !pending && version === reading) {
        available = false;
        find('[data-connection]').textContent = 'Mất kết nối FarmWeather';
        find('[data-live]').classList.add('fw-warn');
        message(state ? 'Không thể cập nhật. Dữ liệu đang hiển thị là lần đọc trước.'
          : 'Chưa tải được trạng thái trạm. Kiểm tra quyền truy cập và kết nối FarmWeather.', true);
        labControls();
      }
    } finally {
      if (!stopped) timer = setTimeout(refresh, page === 'history' ? 2000 : 1000);
    }
  }

  async function control(changes, completed, clearDraft = false) {
    if (!available || pending || stopped) return;
    pending = true;
    version++;
    labControls();
    message('Đang gửi đến bộ điều khiển…');
    try {
      const next = await request('POST', '/control', {session: state.session, changes});
      if (stopped) return;
      if (clearDraft) dirty.clear();
      render(next);
      message(completed);
    } catch (error) {
      if (stopped) return;
      updateLab(state);
      message(error.error?.error || 'Không thể gửi điều khiển; kiểm tra kết nối.', true);
    } finally {
      pending = false;
      if (!stopped) labControls();
    }
  }

  find(`.fw-nav [data-page="${page}"]`).setAttribute('aria-current', 'page');
  root.onclick = event => {
    const target = event.target.closest('button');
    if (!target) return;
    const {page: destination, preset, action} = target.dataset;
    if (destination && destination !== page) ctx.stateController.openState(destination, {});
    if (preset) control({preset}, `Đã áp dụng: ${state.config.presets[preset]}.`, true);
    if (action === 'reset') dialog.showModal();
    if (action === 'noise') control({noise: true}, 'Đã lên lịch chèn một mẫu gió nhiễu.');
    if (action === 'unlock') control({unlock: true}, 'Đã xác nhận kiểm tra an toàn.');
    if (action === 'discard') {
      dirty.clear();
      updateLab(state);
      message('Đã hủy chỉnh sửa chưa áp dụng.');
    }
  };
  dialog.onclose = () => {
    if (dialog.returnValue === 'reset') control({reset: true}, 'Đã bắt đầu phiên mới.', true);
    dialog.returnValue = '';
  };
  root.oninput = event => {
    const {range, number: numeric} = event.target.dataset;
    if (range || numeric) {
      const key = range || numeric;
      dirty.add(key);
      const peer = find(`[data-${range ? 'number' : 'range'}="${key}"]`);
      if (event.target.value !== '') peer.value = event.target.value;
      labControls();
    }
  };
  root.onchange = event => {
    const element = event.target;
    if (element.matches('[data-archive]')) {
      archive = element.value;
      find('[data-history]').innerHTML = '<p class="fw-empty">Đang tải lịch sử phiên…</p>';
      history = null;
    } else if (element.matches('[data-event-filter]')) {
      eventFilter = element.value;
      find('[data-events]').innerHTML = events(state, 100);
    } else if (element.dataset.switch) {
      control({[element.dataset.switch]: element.checked}, 'Đã cập nhật chế độ vận hành.');
    } else if (element.matches('[data-speed]')) {
      control({speed: Number(element.value)}, 'Đã cập nhật tốc độ phiên.');
    } else if (element.matches('[data-fault]')) {
      control({fault: element.value}, 'Đã cập nhật kịch bản lỗi.');
    }
  };
  root.onsubmit = event => {
    if (!event.target.matches('[data-values-form]')) return;
    event.preventDefault();
    if (!dirty.size) return;
    const values = Object.fromEntries([...dirty].map(key => [key, find(`[data-number="${key}"]`).valueAsNumber]));
    control({values}, 'Đã áp dụng thông số. Bộ điều khiển đang lấy mẫu.', true);
  };
  self.cleanup = () => {
    stopped = true;
    clearTimeout(timer);
    for (const sub of requests) sub.unsubscribe();
    requests.clear();
    if (dialog.open) dialog.close();
  };
  refresh();
};

self.onDestroy = function () {
  if (self.cleanup) self.cleanup();
};
