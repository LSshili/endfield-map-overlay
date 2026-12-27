/* 终末地资源地图 - 前端 */
(() => {
  'use strict';
  const $ = (s) => document.querySelector(s);
  const hasApi = () => window.pywebview && window.pywebview.api;

  const TYPE_COLORS = {
    aurylene: '#b47cff', crate_i: '#8fd16a', crate_ii: '#4aa3ff', crate_iii: '#f2c94c',
    cratesurprise: '#ff7ad9', cratelocked: '#ff6b4a', talosite: '#4de0d0', delta_bot: '#ffa94d',
    protocol_dl: '#7fd1ff', archive: '#c9b28f',
  };
  const CAT_HUES = {
    'poi/collection': 45, 'poi/exploration': 190, 'poi/combat': 0, 'resource/natural': 110,
    'resource/valuable': 160, 'general/facility': 210, 'enemy/mob': 350, 'enemy/boss': 15,
    'npc/npc': 280, 'files/archives': 35,
  };
  const PRESET = ['aurylene', 'crate_i', 'crate_ii', 'crate_iii', 'cratesurprise', 'cratelocked'];

  let DB = null;
  let state = {
    region: 'Valley_4', enabled: null, collected: {}, hideCollected: false, satellite: false,
    panel: true, onTop: true, opacity: 1, views: {}, collapsed: {},
  };
  let map, tileLayer, markerLayer, renderer;
  let destination = '', inGame = false;
  const markerById = new Map();

  // ------------------------------------------------------------ 存储
  let saveTimer = null, revision = 0;
  async function loadState() {
    let saved = {};
    try {
      if (hasApi()) saved = (await window.pywebview.api.load_user()) || {};
      else saved = JSON.parse(localStorage.getItem('efmap') || '{}');
    } catch (e) { console.warn(e); }
    Object.assign(state, saved.app || {});
    state._window = saved.window;
  }
  async function flushState() {
    clearTimeout(saveTimer);
    saveTimer = null;
    const { _window, ...app } = state;
    if (map) app.views[state.region] = [map.getCenter().lat, map.getCenter().lng, map.getZoom()];
    if (hasApi()) await window.pywebview.api.save_app(app, revision);
    else localStorage.setItem('efmap', JSON.stringify({ app }));
  }
  function saveState() {
    clearTimeout(saveTimer);
    saveTimer = setTimeout(flushState, 250);
  }

  // ------------------------------------------------------------ 颜色
  function colorOf(typeKey) {
    if (TYPE_COLORS[typeKey]) return TYPE_COLORS[typeKey];
    const t = DB.types[typeKey];
    let h = CAT_HUES[t.cat] ?? 0, n = 0;
    for (const c of typeKey) n = (n * 31 + c.charCodeAt(0)) >>> 0;
    h = (h + (n % 40) - 20 + 360) % 360;
    return `hsl(${h}, 70%, ${55 + (n % 15)}%)`;
  }
  const isBig = (k) => PRESET.includes(k);

  // ------------------------------------------------------------ 地图
  function initMap() {
    renderer = L.canvas({ padding: 0.3 });
    map = L.map('map', {
      crs: L.CRS.Simple, minZoom: 0, maxZoom: 5, zoomSnap: 0.25, zoomDelta: 0.5,
      wheelPxPerZoomLevel: 90, attributionControl: false, zoomControl: false, preferCanvas: true, renderer,
    });
    L.control.zoom({ position: 'bottomright' }).addTo(map);
    markerLayer = L.layerGroup().addTo(map);
    map.on('moveend zoomend', saveState);
    map.on('popupopen', (e) => {
      const el = e.popup.getElement();
      const btn = el.querySelector('.pop-btn');
      if (btn) btn.onclick = () => { toggleCollected(btn.dataset.id); map.closePopup(); };
      const nav = el.querySelector('.nav-btn');
      if (nav) nav.onclick = async () => {
        await flushState();
        await window.pywebview.api.navigate(nav.dataset.id);
        onNativeState(await window.pywebview.api.get_native_state(revision));
      };
      const gallery = el.querySelector('.scene');
      if (gallery) openGallery(gallery, btn.dataset.id, el.querySelector('.pop-title').textContent);
    });
  }

  function setRegion(region, keepView) {
    state.region = region;
    const r = DB.regions[region];
    if (tileLayer) map.removeLayer(tileLayer);
    const src = state.satellite ? `satellite/${region}/light` : `clips/${region}`;
    tileLayer = L.tileLayer(`/tiles/${src}/{z}/{x}_{y}.webp`, {
      tileSize: 200, maxNativeZoom: r.maxNativeZoom, maxZoom: 5, minZoom: 0,
      noWrap: true, keepBuffer: 4, errorTileUrl: '',
    }).addTo(map);
    tileLayer.bringToBack();
    if (!keepView) {
      const v = state.views[region];
      if (v) map.setView([v[0], v[1]], v[2], { animate: false });
      else map.setView(r.center, r.zoom, { animate: false });
    }
    renderTypes();
    renderMarkers();
    saveState();
  }

  function markerStyle(m) {
    const done = !!state.collected[m[0]];
    const big = isBig(m[3]);
    return {
      renderer, radius: big ? 6.5 : 4.5, weight: big ? 2 : 1,
      color: done ? '#222' : '#111', fillColor: done ? '#666' : colorOf(m[3]),
      fillOpacity: done ? 0.45 : 0.95, opacity: done ? 0.4 : 0.9,
    };
  }

  function renderMarkers() {
    markerLayer.clearLayers();
    markerById.clear();
    const en = state.enabled;
    const list = DB.markers.filter((m) => m[4] === state.region && en[m[3]] &&
      !(state.hideCollected && state.collected[m[0]]));
    // 重点类型画在上层
    list.sort((a, b) => isBig(a[3]) - isBig(b[3]));
    for (const m of list) {
      const cm = L.circleMarker([m[1], m[2]], markerStyle(m));
      cm.bindTooltip(DB.types[m[3]].name, { direction: 'top', offset: [0, -6] });
      cm.bindPopup(() => popupHtml(m), { closeButton: false });
      cm.on('contextmenu', (e) => { L.DomEvent.stop(e); toggleCollected(m[0]); });
      cm.addTo(markerLayer);
      markerById.set(m[0], [cm, m]);
    }
    updateProgress();
  }

  function popupHtml(m) {
    const t = DB.types[m[3]];
    const cat = DB.categories.find((c) => c.key === t.cat);
    const done = !!state.collected[m[0]];
    return `<div class="pop-title">${t.name}</div>
      <div class="muted">${cat ? cat.name : ''} · ${DB.regions[m[4]].name}</div>
      <div>地图坐标　X ${m[2].toFixed(2)}　Y ${(-m[1]).toFixed(2)}</div>
      <div class="muted small">ID ${m[0]}</div>
      <div class="scene">
        <button class="scene-zoom" title="放大实景图" hidden><img alt="点位实景图"></button>
        <div class="scene-controls">
          <span role="status">正在加载实景图…</span>
          <button class="scene-next" hidden>下一张 ›</button>
        </div>
      </div>
      <button class="pop-btn ${done ? '' : 'on'}" data-id="${m[0]}">${done ? '取消已收集' : '✔ 标记已收集'}</button>
      <button class="nav-btn" data-id="${m[0]}" ${inGame ? '' : 'hidden'}>${destination === m[0] ? '停止导航' : '导航到这里'}</button>`;
  }

  function openGallery(box, mid, name) {
    const status = box.querySelector('[role=status]');
    const zoom = box.querySelector('.scene-zoom');
    const next = box.querySelector('.scene-next');
    const img = zoom.querySelector('img');
    const viewer = $('#photo-view');
    const large = $('#photo-large');
    const largeNext = $('#photo-next');
    let url, timer, total = 0, closed = false;
    function showStatus(text) {
      status.textContent = text;
      $('#photo-title').textContent = name + '　' + text;
    }
    const cleanup = () => {
      closed = true;
      clearTimeout(timer);
      if (url) URL.revokeObjectURL(url);
      if (viewer.open) viewer.close();
      large.removeAttribute('src');
      largeNext.onclick = null;
    };
    map.once('popupclose', cleanup);
    zoom.onclick = () => {
      large.src = img.src;
      viewer.showModal();
    };
    large.onclick = () => viewer.close();
    async function load(page) {
      next.hidden = largeNext.hidden = true;
      showStatus('正在加载实景图…');
      try {
        const res = await fetch(`/scene/${mid}/${page}`, { headers: { 'X-Map-Scene': '1' } });
        if (closed || !box.isConnected) return;
        const state = res.headers.get('X-Scene-State');
        if (state === 'loading') {
          timer = setTimeout(() => load(page), 280);
          return;
        }
        if (state === 'missing' && !url) {
          showStatus('此点位暂无实景图');
          box.classList.add('empty');
          return;
        }
        if (state !== 'ready') throw Error('photo unavailable');
        const blob = await res.blob();
        if (closed || !box.isConnected) return;
        if (url) URL.revokeObjectURL(url);
        img.src = url = URL.createObjectURL(blob);
        if (viewer.open) large.src = url;
        zoom.hidden = false;
        total = +res.headers.get('X-Scene-Count');
        const i = +res.headers.get('X-Scene-Page');
        const source = res.headers.get('X-Scene-Source') === 'gs' ? '游民星空' : 'EndfieldTools';
        showStatus(source + ' · ' + (i + 1) + ' / ' + total);
      } catch {
        if (closed) return;
        showStatus(url ? '第 ' + (page + 1) + ' 张暂不可用' : '实景图加载失败，请稍后重试');
        if (!url) box.classList.add('empty');
      }
      next.hidden = largeNext.hidden = total <= 1;
      next.onclick = largeNext.onclick = () => load((page + 1) % total);
    }
    load(0);
  }

  function toggleCollected(id) {
    if (state.collected[id]) delete state.collected[id];
    else state.collected[id] = 1;
    const e = markerById.get(id);
    if (e) {
      if (state.hideCollected && state.collected[id]) { markerLayer.removeLayer(e[0]); markerById.delete(id); }
      else e[0].setStyle(markerStyle(e[1]));
    }
    updateProgress();
    updateTypeCounts();
    saveState();
  }

  // ------------------------------------------------------------ 侧栏
  let regionCounts = {};
  function computeRegionCounts() {
    regionCounts = {};
    for (const m of DB.markers) {
      if (m[4] !== state.region) continue;
      const c = regionCounts[m[3]] || (regionCounts[m[3]] = [0, 0]);
      c[1]++;
      if (state.collected[m[0]]) c[0]++;
    }
  }

  function renderTypes() {
    computeRegionCounts();
    const q = $('#search').value.trim().toLowerCase().replace('宝箱', '储藏箱');
    const box = $('#types');
    box.innerHTML = '';
    for (const cat of DB.categories) {
      const keys = Object.keys(DB.types)
        .filter((k) => DB.types[k].cat === cat.key && regionCounts[k])
        .filter((k) => !q || DB.types[k].name.toLowerCase().includes(q) || k.includes(q))
        .sort((a, b) => (isBig(b) - isBig(a)) || regionCounts[b][1] - regionCounts[a][1]);
      if (!keys.length) continue;
      const el = document.createElement('div');
      el.className = 'cat' + (state.collapsed[cat.key] && !q ? ' collapsed' : '');
      el.innerHTML = `<div class="cat-head"><span class="arrow">▾</span>${cat.name}
        <button class="all">全选</button></div><div class="cat-body"></div>`;
      const body = el.querySelector('.cat-body');
      el.querySelector('.cat-head').onclick = (e) => {
        if (e.target.classList.contains('all')) return;
        state.collapsed[cat.key] = !state.collapsed[cat.key];
        el.classList.toggle('collapsed');
        saveState();
      };
      el.querySelector('.all').onclick = () => {
        const allOn = keys.every((k) => state.enabled[k]);
        keys.forEach((k) => (state.enabled[k] = !allOn));
        renderTypes(); renderMarkers(); saveState();
      };
      for (const k of keys) {
        const row = document.createElement('div');
        row.className = 'type' + (state.enabled[k] ? '' : ' off');
        row.dataset.key = k;
        row.innerHTML = `<span class="dot" style="background:${colorOf(k)}"></span>
          <span class="name">${DB.types[k].name}</span><span class="cnt"></span>`;
        row.onclick = () => {
          state.enabled[k] = !state.enabled[k];
          row.classList.toggle('off', !state.enabled[k]);
          renderMarkers(); saveState();
        };
        body.appendChild(row);
      }
      box.appendChild(el);
    }
    updateTypeCounts();
  }

  function updateTypeCounts() {
    computeRegionCounts();
    document.querySelectorAll('.type').forEach((row) => {
      const c = regionCounts[row.dataset.key] || [0, 0];
      row.querySelector('.cnt').textContent = `${c[0]}/${c[1]}`;
    });
  }

  function updateProgress() {
    let done = 0, total = 0;
    for (const m of DB.markers) {
      if (m[4] !== state.region || !state.enabled[m[3]]) continue;
      total++;
      if (state.collected[m[0]]) done++;
    }
    $('#progress').textContent = total ? `已收集 ${done}/${total}` : '';
  }

  // ------------------------------------------------------------ 窗口控制
  window.onNativeState = (s) => {
    if (Math.abs(state.opacity - s.opacity) > 0.01) {
      state.opacity = s.opacity; $('#opacity').value = s.opacity; saveState();
    }
    $('#btn-through').classList.toggle('on', s.clickThrough);
    $('#through-tip').hidden = !s.clickThrough;
    $('#game-enabled').checked = s.overlay;
    inGame = s.overlay;
    destination = s.destination;
    $('#stop-nav').hidden = !destination;
    $('#stop-nav').textContent = '停止导航 · ' + s.destinationName;
    const nav = document.querySelector('.nav-btn');
    if (nav) {
      nav.hidden = !inGame;
      nav.textContent = nav.dataset.id === destination ? '停止导航' : '导航到这里';
    }
    $('#tracking').textContent = s.overlay ? s.tracking : '游戏内标记已关闭';
    $('#overlay').classList.toggle('active', s.overlay);
    $('#last-match').hidden = !s.lastMatch || !s.overlay;
    $('#last-match').textContent = '上次对齐 ' + s.lastMatch;
    $('#unbind').hidden = !s.bound;
    $('#failed-keys').hidden = !s.failedKeys.length;
    $('#failed-keys').textContent = '快捷键已被占用 Ctrl+Alt+' + s.failedKeys.join(' / ');
    if (s.revision > revision) {
      revision = s.revision;
      state.collected = s.collected;
      updateTypeCounts();
      renderMarkers();
    }
  };

  function bindUi() {
    const sel = $('#region');
    for (const [k, r] of Object.entries(DB.regions)) sel.add(new Option(r.name, k));
    sel.value = state.region;
    sel.onchange = () => setRegion(sel.value);

    $('#search').oninput = renderTypes;
    $('#hide-collected').checked = state.hideCollected;
    $('#hide-collected').onchange = (e) => { state.hideCollected = e.target.checked; renderMarkers(); saveState(); };
    $('#satellite').checked = state.satellite;
    $('#satellite').onchange = (e) => { state.satellite = e.target.checked; setRegion(state.region, true); };
    $('#btn-chests').onclick = () => {
      for (const k in state.enabled) state.enabled[k] = k.startsWith('crate');
      renderTypes(); renderMarkers(); saveState();
    };
    $('#btn-preset').onclick = () => {
      for (const k in state.enabled) state.enabled[k] = PRESET.includes(k);
      renderTypes(); renderMarkers(); saveState();
    };
    $('#btn-none').onclick = () => {
      for (const k in state.enabled) state.enabled[k] = false;
      renderTypes(); renderMarkers(); saveState();
    };

    const panel = $('#panel');
    panel.classList.toggle('hidden', !state.panel);
    $('#btn-panel').classList.toggle('on', state.panel);
    $('#btn-panel').onclick = () => {
      state.panel = !state.panel;
      panel.classList.toggle('hidden', !state.panel);
      $('#btn-panel').classList.toggle('on', state.panel);
      map.invalidateSize(); saveState();
    };

    $('#btn-export').onclick = () => {
      const blob = new Blob([JSON.stringify({ collected: Object.keys(state.collected) }, null, 1)], { type: 'application/json' });
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = 'endfield-progress.json';
      a.click();
    };
    $('#btn-import').onclick = () => $('#file-import').click();
    $('#file-import').onchange = async (e) => {
      const f = e.target.files[0];
      if (!f) return;
      try {
        const d = JSON.parse(await f.text());
        (d.collected || []).forEach((id) => (state.collected[String(id)] = 1));
        renderTypes(); renderMarkers(); saveState();
        alert(`已导入 ${(d.collected || []).length} 条进度`);
      } catch (err) { alert('导入失败：' + err.message); }
      e.target.value = '';
    };
    $('#src-link').onclick = (e) => { e.preventDefault(); alert(DB.source); };

    // 原生窗口相关
    $('#btn-pin').classList.toggle('on', state.onTop);
    $('#btn-pin').onclick = async () => {
      state.onTop = !state.onTop;
      $('#btn-pin').classList.toggle('on', state.onTop);
      if (hasApi()) await window.pywebview.api.set_on_top(state.onTop);
      saveState();
    };
    $('#opacity').value = state.opacity;
    $('#opacity').oninput = (e) => {
      state.opacity = +e.target.value;
      if (hasApi()) window.pywebview.api.set_opacity(state.opacity);
      saveState();
    };
    $('#btn-through').onclick = () => {
      if (!hasApi()) return alert('鼠标穿透仅在桌面版中可用');
      if (confirm('开启鼠标穿透后窗口将无法点击，按 Ctrl+Alt+T 可恢复。确定开启？'))
        window.pywebview.api.set_click_through(true);
    };
    $('#btn-min').onclick = () => hasApi() && window.pywebview.api.minimize();
    $('#btn-close').onclick = async () => {
      await flushState();
      if (hasApi()) window.pywebview.api.close();
      else window.close();
    };

    // 右下角调整大小
    const grip = $('#grip');
    grip.onmousedown = async (e) => {
      if (!hasApi()) return;
      e.preventDefault();
      const [w0, h0] = await window.pywebview.api.get_size();
      const x0 = e.screenX, y0 = e.screenY;
      let pending = false;
      const move = (ev) => {
        if (pending) return;
        pending = true;
        const dpr = window.devicePixelRatio || 1;
        window.pywebview.api.resize(w0 + (ev.screenX - x0) * dpr, h0 + (ev.screenY - y0) * dpr)
          .finally(() => (pending = false));
      };
      const up = () => { removeEventListener('mousemove', move); removeEventListener('mouseup', up); map.invalidateSize(); };
      addEventListener('mousemove', move);
      addEventListener('mouseup', up);
    };
    addEventListener('resize', () => map && map.invalidateSize());
  }

  // ------------------------------------------------------------ 启动
  async function boot() {
    DB = await (await fetch('data/markers.json')).json();
    await loadState();
    if (!state.enabled) {
      state.enabled = {};
      for (const [k, t] of Object.entries(DB.types)) state.enabled[k] = !!t.on;
    }
    for (const k of Object.keys(DB.types)) if (!(k in state.enabled)) state.enabled[k] = false;
    if (!DB.regions[state.region]) state.region = Object.keys(DB.regions)[0];
    state.views = state.views || {};
    state.collapsed = state.collapsed || {};
    initMap();
    bindUi();
    setRegion(state.region);
    if (hasApi()) {
      const api = window.pywebview.api;
      await api.set_on_top(state.onTop);
      if (state.opacity < 1) await api.set_opacity(state.opacity);
      const ctx = document.createElement('canvas').getContext('2d');
      const colors = {};
      for (const k in DB.types) {
        ctx.fillStyle = colorOf(k);
        colors[k] = ctx.fillStyle;
      }
      await api.set_palette(colors);
      const sync = async () => onNativeState(await api.get_native_state(revision));
      $('#overlay').hidden = false;
      $('#game-enabled').onchange = async e => {
        await api.set_overlay(e.target.checked);
        await sync();
      };
      $('#guide-open').onclick = () => $('#guide').showModal();
      $('#unbind').onclick = async () => { await api.unbind(); await sync(); };
      $('#stop-nav').onclick = async () => { await api.navigate(null); await sync(); };
      addEventListener('blur', () => { if (saveTimer) flushState(); });
      addEventListener('focus', sync);
      await sync();
      setInterval(sync, 650);
    }
  }

  let booted = false;
  const start = () => { if (!booted) { booted = true; boot().catch((e) => { console.error(e); alert('启动失败：' + e.message); }); } };
  window.addEventListener('pywebviewready', start);
  const isDesktop = new URLSearchParams(location.search).has('desktop');
  if (hasApi()) start();
  else if (!isDesktop) setTimeout(start, 100); // 普通浏览器预览模式
})();
