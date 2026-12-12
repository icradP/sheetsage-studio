import { bindLibrary } from './materials.js';

const state = {
  jobId: null,
  leadSheet: null,
  arranged: null,
  tileBridge: null,
  hasAudio: false,
  yue2Renders: [],
  config: null,
  styles: [],
  demos: [],
  selectedStyle: 'star_tile',
  gait: 'run',
  compare: null,
  settings: null,
  playing: false,
  playStartCtxTime: 0,
  playOffsetBeat: 0,
  rafId: null,
  audioCtx: null,
  scheduledNodes: [],
  schedulerTimer: null,
  scheduledUpToBeat: 0,
  setupPollTimer: null,
  yue2PollTimer: null,
  activeRenderId: null,
};

const el = id => document.getElementById(id);

function showToast(msg, ms = 2800) {
  const t = el('toast');
  t.textContent = msg;
  t.classList.remove('hidden');
  clearTimeout(showToast._timer);
  showToast._timer = setTimeout(() => t.classList.add('hidden'), ms);
}

async function api(url, opts = {}) {
  const res = await fetch(url, opts);
  if (!res.ok) {
    let detail = `请求失败 (${res.status})`;
    try {
      const body = await res.json();
      if (body?.detail) detail = body.detail;
    } catch {}
    throw new Error(detail);
  }
  return res.json();
}

// --- Orchestration & Config Status ---

function renderOrchestrationStatus(ss2, y2, cfg = null) {
  if (cfg) {
    state.config = cfg;
    populateConfigForm(cfg);
  }

  const ss2Ready = ss2.deps_installed && ss2.weights_cached;
  const dot = el('engineDot');
  dot.className = 'dot' + (ss2Ready || y2?.ready ? ' ready' : '');

  if (ss2.isolated) {
    el('engineSummaryText').textContent = 'SheetSage2 就绪 · CUDA';
  } else if (ss2.setup?.running) {
    el('engineSummaryText').textContent = `配置 SheetSage2 (${ss2.setup.step})...`;
  } else if (ss2Ready) {
    const gpuTag = ss2.gpu_name ? `${ss2.gpu_name}` : String(ss2.device).toUpperCase();
    el('engineSummaryText').textContent = `模型就绪 · ${gpuTag}`;
  } else {
    el('engineSummaryText').textContent = `模型编排设置 · ${y2?.ready ? 'YuE2 就绪' : '待配置 5070 Ti'}`;
  }

  const list = el('engineDetailList');
  list.innerHTML = '';
  const items = [
    `模型路径：${ss2.model_id}`,
    `硬件检测：${ss2.gpu_name ? `${ss2.gpu_name}${ss2.vram_gb ? ` (${ss2.vram_gb} GB VRAM)` : ''}` : ss2.device}`,
    `依赖与权重：PyTorch ${ss2.deps_installed ? '已就绪' : '未安装'} · 权重 ${ss2.weights_cached ? '已缓存' : '未缓存'}`,
    `FFmpeg：${ss2.ffmpeg_available ? ss2.ffmpeg_path : '未检测到'}`,
  ];
  for (const txt of items) {
    const li = document.createElement('li');
    li.textContent = txt;
    list.appendChild(li);
  }

  if (y2) {
    el('runYue2Btn').disabled = !y2.ready || Boolean(state.yue2PollTimer);
    el('runYue2Btn').textContent = y2.ready ? '发送至本地 YuE2 渲染风格音频' : '配置 YuE2 后可渲染音频';
    el('yue2StatusLine').textContent = `当前状态：${y2.detail}`;
    el('yue2BackendBadge').textContent = `${y2.backend}${y2.ready ? ' · 已就绪' : ' · 待配置'}`;
  }

  const logsBox = el('engineLogs');
  if (ss2.setup?.logs?.length) {
    logsBox.classList.remove('hidden');
    logsBox.textContent = ss2.setup.logs.join('\n');
    logsBox.scrollTop = logsBox.scrollHeight;
  }

  el('installEngineBtn').disabled = Boolean(ss2.setup?.running || ss2.isolated);
  el('installEngineBtn').textContent = ss2.isolated ? '已接入本机独立环境' : '安装并预下载 SheetSage2';
  if (ss2.setup?.running && !state.setupPollTimer) {
    state.setupPollTimer = setInterval(refreshOrchestrationStatus, 2000);
  } else if (!ss2.setup?.running && state.setupPollTimer) {
    clearInterval(state.setupPollTimer);
    state.setupPollTimer = null;
  }
}

function populateConfigForm(cfg) {
  el('cfgSs2Path').value = cfg.sheetsage2_model_path || '';
  el('cfgSs2Device').value = cfg.sheetsage2_device || 'auto';
  el('cfgSs2Dtype').value = cfg.sheetsage2_dtype || 'auto';
  el('cfgAutoUnload').checked = cfg.auto_unload_between_stages !== false;
  el('cfgYue2Backend').value = cfg.yue2_backend || 'cli_command';
  el('cfgYue2Model').value = cfg.yue2_model_path || 'm-a-p/YuE2-3B';
  el('cfgYue2Python').value = cfg.yue2_python || '';
  el('cfgYue2Workdir').value = cfg.yue2_workdir || cfg.yue2_repo_dir || '';
  el('cfgYue2CmdOrUrl').value = cfg.yue2_backend === 'http_api' ? (cfg.yue2_api_url || '') : (cfg.yue2_cmd_template || '');
}

async function refreshOrchestrationStatus() {
  try {
    const res = await api('/api/orchestration/status');
    renderOrchestrationStatus(res.sheetsage2, res.yue2);
  } catch {
    el('engineSummaryText').textContent = '服务连接异常';
  }
}

// --- Styles, Demos & Job Bundle ---

function renderStyleCards() {
  const grid = el('styleGrid');
  grid.innerHTML = '';
  for (const s of state.styles) {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'style-card' + (s.id === state.selectedStyle ? ' active' : '');
    const title = document.createElement('strong');
    title.textContent = s.label;
    const desc = document.createElement('span');
    desc.textContent = s.desc;
    btn.append(title, desc);
    btn.addEventListener('click', () => {
      if (state.selectedStyle === s.id) return;
      state.selectedStyle = s.id;
      renderStyleCards();
      if (state.jobId) requestArrange();
    });
    grid.appendChild(btn);
  }
}

function renderDemoButtons(activeId = null) {
  const wrap = el('demoList');
  wrap.innerHTML = '';
  for (const d of state.demos) {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'demo-btn' + (d.id === activeId ? ' active' : '');
    const st = document.createElement('strong');
    st.textContent = d.title;
    const sub = document.createElement('span');
    sub.textContent = d.badge;
    btn.append(st, sub);
    btn.addEventListener('click', async () => {
      stopPlayback();
      try {
        btn.disabled = true;
        const bundle = await api(`/api/demos/${encodeURIComponent(d.id)}?style=${encodeURIComponent(state.selectedStyle)}&gait=${state.gait}`, {
          method: 'POST',
        });
        renderDemoButtons(d.id);
        applyJobBundle(bundle, true);
        showToast(`已载入示例：${d.title}`);
      } catch (err) {
        showToast(err.message);
      } finally {
        btn.disabled = false;
      }
    });
    wrap.appendChild(btn);
  }
}

function syncSuggestedPrompt(force = false) {
  const prompt = el('yue2PromptBox');
  if (!force && prompt.value !== prompt.dataset.suggested) return;
  const words = el('yue2LyricsBox').value.replace(/\[[^\]\n]*\]/g, '').trim();
  let text = state.tileBridge?.yue2_cover_pack?.style_prompt || '';
  if (words) {
    text = text.replace(/\bsolo\s+/ig, '') + ', expressive lead singing with piano accompaniment, preserve the vocal melody';
  }
  prompt.value = prompt.dataset.suggested = text;
}

function renderContour(arr) {
  const info = arr.tile_info;
  el('contourPanel').classList.toggle('hidden', !info);
  el('transposeSelect').options[0].text = info ? '自动选择白键调' : '保持原调 (0)';
  el('transposeSelect').querySelector('[value="auto_white"]').hidden = Boolean(info);
  el('transposeSelect').querySelector('[value="keep"]').hidden = !info;
  if (!info && el('transposeSelect').value === 'keep') el('transposeSelect').value = '0';
  if (!info) return;
  document.querySelectorAll('[data-gait]').forEach(btn => {
    btn.setAttribute('aria-pressed', String(info.gait === btn.dataset.gait));
  });
  const change = key => info.before[key] + ' → ' + info.after[key];
  const metrics = [
    ['走向反转', change('reversed')], ['大跳', change('leaps')],
    ['重复动机一致', info.motifs ? info.consistent + ' / ' + info.motifs : '—'],
    ['主旋律 / 伴奏', arr.rh_note_count + ' / ' + arr.lh_note_count],
  ];
  el('contourMetrics').replaceChildren(...metrics.map(([label, value]) => {
    const item = document.createElement('span');
    const figure = document.createElement('b');
    figure.textContent = value;
    item.append(label, figure);
    return item;
  }));
  const detail = [
    '每拍约 ' + (info.cells_per_beat / 4).toFixed(2) + ' 砖',
    '直线踩住约 ' + info.contact_ms + ' 毫秒，另留 ' + info.release_ms + ' 毫秒收音',
    '移调后改动 ' + info.after.altered + ' 个音名，' + info.after.flattened + ' 处起伏变为同音',
  ];
  if (info.merged) detail.push('同一格合并 ' + info.merged + ' 个旋律音');
  if (info.dense) detail.push(info.dense + ' 处旋律间距不足半砖，排路线时可能需要放慢');
  el('contourDetail').textContent = detail.join(' · ');
  const audit = info.protection;
  const down = audit?.status === 'down';
  const interval = audit?.status === 'interval';
  el('downVariants').hidden = !down && !interval;
  document.querySelector('[data-compare="strict"]').hidden = !down;
  document.querySelector('[data-export="strict.mid"]').hidden = !down;
  el('variantInfo').textContent = (down?'保轮廓版允许黑键，必要时可超出 C4–C5。':'') +
    '等距移调保留原音程。送到星砖的是八个白键版。';
  const shift = info.shift > 0 ? '+' + info.shift : String(info.shift ?? 0);
  const summary = [info.source_key + ' → ' + info.target_key, '整体 ' + shift + ' 半音'];
  if (interval) {
    summary.push('保留原音程 '+audit.intervals+'/'+audit.edges,
      '直接保留 '+audit.literal+' 句，整句移八度 '+audit.moved+' 句',
      audit.reviewed ? 'YuE2 处理 '+audit.reviewed+' 个候选音，实际调整 '+audit.changes.length+' 音（第 '+
        audit.local_bars.map(b=>b+arr.start_bar-1).join('、')+' 小节）' : '乐句已适配，无需调用 YuE2');
  } else if (down) {
    const bars = [...new Set(audit.flattened.map(n=>n.bar+arr.start_bar-1))];
    summary.push('YuE2 比较 ' + audit.alternatives.length + ' 版，覆盖 ' + audit.reviewed + ' 音',
      '保轮廓版超出 C4–C5 共 ' + audit.strict_outside + ' 音',
      '八音砖版 ' + info.after.reversed + ' 处反向，' + audit.flattened.length + ' 处转同音' +
        (bars.length?'（第 '+bars.join('、')+' 小节）':''));
  } else if (audit?.status === 'exact') summary.push('主旋律整体移入八音，逐音改写 0 处');
  else if (audit) {
    summary.push('保护 ' + audit.anchors + ' 个关键音');
    if (audit.status === 'reviewed') summary.push('YuE2 复核 ' + audit.reviewed + ' 处，采纳 ' + audit.changes.length + ' 处');
    else if (audit.status === 'no_conflicts') summary.push('无需调用 YuE2');
    else if (audit.eligible) summary.push(audit.eligible + ' 处短音可选用 YuE2 复核');
  }
  el('tileDecision').textContent = summary.join(' · ');
  document.querySelector('[data-compare="baseline"]').hidden = down || !audit?.changes.length;
  document.querySelectorAll('[data-compare]').forEach(btn => { btn.disabled = !arr.rh_note_count; });
}

function applyJobBundle(bundle, resetControls = false, lyrics = null) {
  stopPlayback();
  const newSong = state.jobId !== bundle.job_id;
  if (newSong) {
    el('yue2LyricsBox').value = lyrics || '[Instrumental]';
    if (state.jobId) history.replaceState(null, '', location.pathname);
  }
  state.jobId = bundle.job_id;
  state.leadSheet = bundle.lead_sheet;
  state.arranged = bundle.arranged;
  state.tileBridge = bundle.tile_bridge;
  state.hasAudio = Boolean(bundle.has_audio);
  state.yue2Renders = bundle.yue2_renders || [];
  state.playOffsetBeat = 0;

  const ls = state.leadSheet;
  const arr = state.arranged;
  const settings = bundle.settings || {};
  state.gait = settings.gait || 'run';
  state.settings = {
    tile_mode: settings.tile_mode || 'protect',
    style: arr.style, melody_source: arr.melody_source, start_bar: arr.start_bar,
    end_bar: arr.end_bar, transpose: settings.transpose ?? 0, bpm: arr.bpm, gait: state.gait,
  };
  el('tileMode').value = state.settings.tile_mode;
  if (state.selectedStyle !== arr.style) {
    state.selectedStyle = arr.style;
    renderStyleCards();
  }
  renderContour(arr);
  el('openTiles').disabled = !arr.notes.length;
  el('tileInfo').textContent = '第 ' + arr.start_bar + '–' + arr.end_bar + ' 小节 · ' + arr.bpm +
    ' BPM · ' + (arr.style === 'star_tile' ? '旋律和伴奏已适配八音' : '发送时转为八音谱');
  el('currentTrack').textContent = [ls.title, ls.engine_used, arr.bpm + ' BPM', ls.total_bars + ' 小节'].join(' · ');

  el('statKey').textContent = `${ls.key} → ${arr.key}`;
  el('statMeter').textContent = `${ls.beats_per_bar}/${ls.beat_unit}`;
  el('statBpm').textContent = `${arr.bpm}`;
  el('statBars').textContent = `${ls.total_bars} 小节`;
  el('statEngine').textContent = `来源：${ls.engine_used}`;

  const allWarnings = [...(ls.warnings || []), ...(arr.warnings || [])];
  const wBox = el('warningBox');
  if (allWarnings.length) {
    wBox.textContent = allWarnings.join(' ');
    wBox.classList.remove('hidden');
  } else {
    wBox.classList.add('hidden');
  }

  if (resetControls) {
    el('startBarInput').max = ls.total_bars;
    el('endBarInput').max = ls.total_bars;
    el('startBarInput').value = arr.start_bar;
    el('endBarInput').value = arr.end_bar;
    el('bpmInput').value = arr.bpm;
    el('transposeSelect').value = String(settings.transpose ?? 0);
    el('melodySourceSelect').value = arr.melody_source;
    el('abcEditorBox').value = ls.raw_abc || '';
  }

  el('yue2SliceRangeText').textContent = `${arr.start_bar}–${arr.end_bar}`;
  el('arrangeSummaryBadge').textContent = `${arr.style_label} · 第 ${arr.start_bar}–${arr.end_bar} 小节 · 右手 ${arr.rh_note_count} / 左手 ${arr.lh_note_count}`;

  renderSectionChips(ls, arr.start_bar, arr.end_bar);

  const origWrap = el('origAudioWrap');
  const audioEl = el('origAudioEl');
  if (state.hasAudio) {
    origWrap.classList.remove('hidden');
    const targetSrc = `/api/jobs/${encodeURIComponent(state.jobId)}/audio`;
    if (audioEl.getAttribute('data-src') !== targetSrc) {
      audioEl.src = targetSrc;
      audioEl.setAttribute('data-src', targetSrc);
    }
  } else {
    origWrap.classList.add('hidden');
    el('playOrigCheck').checked = false;
    audioEl.removeAttribute('src');
    audioEl.removeAttribute('data-src');
  }

  el('jianpuMelodyBox').value = state.tileBridge.jianpu_melody || '';
  el('chordTrackBox').value = state.tileBridge.chord_track || '';
  el('jianpuBackingBox').value = state.tileBridge.accompaniment_jianpu || '';
  syncSuggestedPrompt(newSong);
  el('yue2AbcBox').value = state.tileBridge.yue2_cover_pack?.melody_abc || '';

  renderYuE2List(state.yue2Renders);
  drawPianoRoll(0);
  updateTimeReadout(0);
}

function renderSectionChips(ls, activeStart, activeEnd) {
  const wrap = el('sectionChips');
  wrap.innerHTML = '';

  const makeChip = (label, sBar, eBar) => {
    const btn = document.createElement('button');
    btn.type = 'button';
    const isAct = activeStart === sBar && activeEnd === eBar;
    btn.className = 'chip' + (isAct ? ' active' : '');
    btn.textContent = label;
    btn.addEventListener('click', () => {
      el('startBarInput').value = sBar;
      el('endBarInput').value = eBar;
      requestArrange();
    });
    wrap.appendChild(btn);
  };

  makeChip(`全曲 (1–${ls.total_bars})`, 1, ls.total_bars);
  for (const sec of ls.sections || []) {
    makeChip(`${sec.label} (${sec.start_bar}–${sec.end_bar})`, sec.start_bar, sec.end_bar);
  }
}

function arrangementParams() {
  const trRaw = el('transposeSelect').value;
  const transpose = ['auto_white','keep'].includes(trRaw) ? trRaw : Number(trRaw);
  return {
    style: state.selectedStyle,
    melody_source: el('melodySourceSelect').value,
    tile_mode: el('tileMode').value,
    gait: state.gait,
    start_bar: Math.max(1, Number(el('startBarInput').value) || 1),
    end_bar: Math.max(1, Number(el('endBarInput').value) || 1),
    transpose,
    bpm: Math.max(30, Math.min(260, Number(el('bpmInput').value) || 100)),
  };
}

let arrangeRequest = 0;
async function requestArrange() {
  if (!state.jobId) return;
  const version = ++arrangeRequest;
  const job = state.jobId;
  const payload = arrangementParams();
  const down = payload.tile_mode === 'yue2_down';
  const interval = payload.tile_mode === 'interval';
  if (down && payload.style === 'star_tile' && Number(payload.transpose)>0) {
    payload.transpose = 0;
    el('transposeSelect').value = '0';
    showToast('YuE2 降调已切换为自动选调，可指定负半音数。');
  }
  let timer;
  if (payload.style === 'star_tile' && (interval || down || payload.tile_mode === 'yue2')) {
    const start = Date.now();
    el('tileDecision').textContent = interval ? '正在等距移调，检查整句八度位置…' : down ? '正在准备整段降调候选…' : '正在筛选可复核的短音…';
    timer = setInterval(() => {
      if (job === state.jobId && version === arrangeRequest)
        el('tileDecision').textContent = (interval?'正为超出音域的乐句选音':down?'YuE2 正在比较整段降调候选':'正在本机用 YuE2 复核')+' · 已等待 ' + Math.floor((Date.now() - start)/1000) + ' 秒';
    }, 1000);
  }
  try {
    el('applyArrangeBtn').disabled = true;
    el('openTiles').disabled = true;
    const bundle = await api(`/api/jobs/${encodeURIComponent(state.jobId)}/arrange`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    if (job === state.jobId && version === arrangeRequest) applyJobBundle(bundle, false);
  } catch (err) {
    if (job === state.jobId && version === arrangeRequest) {
      state.gait = state.settings.gait;
      el('tileMode').value = state.settings.tile_mode;
      renderContour(state.arranged);
      state.selectedStyle = state.settings.style;
      renderStyleCards();
      showToast(err.message);
    }
  } finally {
    clearInterval(timer);
    if (version === arrangeRequest) {
      el('applyArrangeBtn').disabled = false;
      el('openTiles').disabled = !state.arranged?.notes.length;
    }
  }
}

// --- YuE2 Render Queue & Live Polling ---

const STATUS_ZH = {
  queued: '排队中',
  freeing_vram: '清理显存中',
  running: 'YuE2 渲染中',
  done: '已完成',
  failed: '失败',
};

function renderYuE2List(renders) {
  const wrap = el('yue2RenderList');
  wrap.innerHTML = '';
  if (!renders || !renders.length) {
    const p = document.createElement('p');
    p.className = 'hint';
    p.textContent = '尚无渲染记录。在 Windows RTX 5070 Ti 机器配置好本机 YuE2 后，点击左侧按钮即可生成 48kHz 风格化钢琴音频，并支持一键回扒成新曲谱。';
    wrap.appendChild(p);
    return;
  }

  for (const r of renders) {
    const card = document.createElement('div');
    card.className = 'render-item';

    const head = document.createElement('div');
    head.className = 'render-head';
    const idLbl = document.createElement('strong');
    idLbl.textContent = `#${r.render_id} · cot=${r.cot_mode} · seed=${r.seed}`;
    const stBadge = document.createElement('span');
    stBadge.className = `render-status ${r.status}`;
    stBadge.textContent = `${STATUS_ZH[r.status] || r.status} (${r.elapsed_sec || 0}s)`;
    head.append(idLbl, stBadge);

    const prompt = document.createElement('div');
    prompt.className = 'render-prompt';
    prompt.textContent = r.style_prompt || '';
    card.append(head, prompt);

    if (r.error) {
      const errDiv = document.createElement('div');
      errDiv.className = 'warning-box';
      errDiv.textContent = r.error;
      card.appendChild(errDiv);
    }

    if (r.status === 'done' && r.output_filename) {
      const audioUrl = `/api/jobs/${encodeURIComponent(state.jobId)}/yue2/audio/${encodeURIComponent(r.render_id)}`;
      const audio = document.createElement('audio');
      audio.controls = true;
      audio.src = audioUrl;
      card.appendChild(audio);

      const actRow = document.createElement('div');
      actRow.className = 'btn-row';

      const dlBtn = document.createElement('a');
      dlBtn.className = 'chip-action';
      dlBtn.href = audioUrl;
      dlBtn.download = r.output_filename;
      dlBtn.textContent = '下载音频';

      const reBtn = document.createElement('button');
      reBtn.type = 'button';
      reBtn.className = 'chip-action active';
      reBtn.textContent = '将生成音频回扒为新曲谱';
      reBtn.addEventListener('click', async () => {
        try {
          reBtn.disabled = true;
          reBtn.textContent = '回扒解析中...';
          const bundle = await api(
            `/api/jobs/${encodeURIComponent(state.jobId)}/yue2/retranscribe/${encodeURIComponent(r.render_id)}?style=${encodeURIComponent(state.selectedStyle)}&gait=${state.gait}`,
            { method: 'POST' },
          );
          applyJobBundle(bundle, true);
          showToast('已将 YuE2 风格音频回扒为新曲谱');
        } catch (err) {
          showToast(err.message, 4000);
        } finally {
          reBtn.disabled = false;
          reBtn.textContent = '将生成音频回扒为新曲谱';
        }
      });

      actRow.append(dlBtn, reBtn);
      card.appendChild(actRow);
    }

    wrap.appendChild(card);
  }
}

function startYuE2Polling(renderId) {
  state.activeRenderId = renderId;
  clearInterval(state.yue2PollTimer);
  const poll = async () => {
    if (!state.jobId || !state.activeRenderId) return;
    try {
      const info = await api(`/api/jobs/${encodeURIComponent(state.jobId)}/yue2/status/${encodeURIComponent(state.activeRenderId)}`);
      const logBox = el('yue2LiveLogs');
      if (info.logs?.length) {
        logBox.classList.remove('hidden');
        logBox.textContent = info.logs.join('\n');
        logBox.scrollTop = logBox.scrollHeight;
      }
      const listRes = await api(`/api/jobs/${encodeURIComponent(state.jobId)}/yue2/renders`);
      state.yue2Renders = listRes.renders || [];
      renderYuE2List(state.yue2Renders);

      if (info.status === 'done' || info.status === 'failed') {
        clearInterval(state.yue2PollTimer);
        state.yue2PollTimer = null;
        el('runYue2Btn').disabled = false;
        showToast(info.status === 'done' ? 'YuE2 风格音频渲染完成' : `YuE2 渲染失败：${info.error || '请查看日志'}`, 4000);
      }
    } catch {
      clearInterval(state.yue2PollTimer);
      state.yue2PollTimer = null;
      el('runYue2Btn').disabled = false;
    }
  };
  poll();
  state.yue2PollTimer = setInterval(poll, 1600);
}

// --- Warm Ghibli Parchment Dual-Track Piano Roll ---

function playbackNotes() {
  if (!state.compare) return state.arranged.notes;
  return state.comparisonNotes;
}

function drawPianoRoll(playheadBeat = 0) {
  const canvas = el('rollCanvas');
  const container = el('rollContainer');
  const arr = state.arranged;
  if (!arr) return;

  const pxPerBeat = 44;
  const leftGutter = 48;
  const topHeader = 46;
  const cssHeight = 316;
  const cssWidth = Math.max(container.clientWidth || 760, Math.ceil(leftGutter + arr.total_beats * pxPerBeat + 28));

  const dpr = window.devicePixelRatio || 1;
  canvas.style.width = `${cssWidth}px`;
  canvas.style.height = `${cssHeight}px`;
  canvas.width = Math.round(cssWidth * dpr);
  canvas.height = Math.round(cssHeight * dpr);

  const ctx = canvas.getContext('2d');
  ctx.scale(dpr, dpr);

  ctx.fillStyle = '#fffdf6';
  ctx.fillRect(0, 0, cssWidth, cssHeight);

  const notes = playbackNotes();
  let minMidi = 42;
  let maxMidi = 84;
  if (notes.length) {
    minMidi = Math.max(21, Math.min(...notes.map(n => n.midi)) - 3);
    maxMidi = Math.min(105, Math.max(...notes.map(n => n.midi)) + 3);
    if (maxMidi - minMidi < 18) {
      const mid = Math.round((minMidi + maxMidi) / 2);
      minMidi = Math.max(21, mid - 10);
      maxMidi = Math.min(105, mid + 10);
    }
  }
  const pitchSpan = Math.max(12, maxMidi - minMidi + 1);
  const bodyH = cssHeight - topHeader - 8;
  const rowH = bodyH / pitchSpan;

  // Warm parchment piano lanes
  for (let m = minMidi; m <= maxMidi; m++) {
    const y = topHeader + (maxMidi - m) * rowH;
    const pc = m % 12;
    const isBlack = [1, 3, 6, 8, 10].includes(pc);
    ctx.fillStyle = isBlack ? '#f4ede0' : '#fffdf6';
    ctx.fillRect(leftGutter, y, cssWidth - leftGutter, Math.max(1, rowH - 0.4));
    if (pc === 0) {
      ctx.strokeStyle = 'rgba(154, 141, 112, 0.34)';
      ctx.beginPath();
      ctx.moveTo(leftGutter, y + rowH);
      ctx.lineTo(cssWidth, y + rowH);
      ctx.stroke();

      ctx.fillStyle = '#7d7463';
      ctx.font = '700 11px ui-rounded, Menlo, monospace';
      ctx.fillText(`C${Math.floor(m / 12) - 1}`, 10, y + Math.min(rowH - 1, 11));
    }
  }

  // Header ribbon
  ctx.fillStyle = '#faf5e7';
  ctx.fillRect(0, 0, cssWidth, topHeader);
  ctx.strokeStyle = '#e5dbc3';
  ctx.beginPath();
  ctx.moveTo(0, topHeader);
  ctx.lineTo(cssWidth, topHeader);
  ctx.stroke();

  // Buttercream chord pills
  for (const c of arr.chords || []) {
    const x = leftGutter + c.beat * pxPerBeat;
    const w = Math.max(18, c.duration * pxPerBeat - 3);
    ctx.fillStyle = '#fdf5da';
    ctx.strokeStyle = '#e4cb86';
    ctx.beginPath();
    ctx.roundRect(x + 1, 22, w, 19, 6);
    ctx.fill();
    ctx.stroke();
    ctx.fillStyle = '#6c5119';
    ctx.font = '700 11.5px "PingFang SC", system-ui, sans-serif';
    ctx.fillText(c.symbol, x + 6, 35.5);
  }

  // Measure lines & section headers
  const secStartMap = new Map((arr.sections || []).map(s => [s.start_bar, s.label]));
  for (const b of arr.bars || []) {
    const x = leftGutter + b.start_beat * pxPerBeat;
    ctx.strokeStyle = 'rgba(181, 166, 134, 0.52)';
    ctx.beginPath();
    ctx.moveTo(x, 0);
    ctx.lineTo(x, cssHeight);
    ctx.stroke();

    const dispBar = arr.start_bar + b.bar - 1;
    const secLbl = secStartMap.get(b.bar);
    ctx.fillStyle = secLbl ? '#c9663a' : '#7d7463';
    ctx.font = secLbl ? '800 11.5px "PingFang SC", sans-serif' : '700 11px ui-rounded, monospace';
    ctx.fillText(secLbl ? `${dispBar} · ${secLbl}` : `${dispBar}`, x + 5, 15);

    for (let sb = 1; sb < Math.round(b.end_beat - b.start_beat); sb++) {
      const sx = x + sb * pxPerBeat;
      ctx.strokeStyle = 'rgba(181, 166, 134, 0.17)';
      ctx.beginPath();
      ctx.moveTo(sx, topHeader);
      ctx.lineTo(sx, cssHeight);
      ctx.stroke();
    }
  }

  const showRh = state.compare || el('muteRhCheck').checked;
  const showLh = el('muteLhCheck').checked;

  // Draw LH Clover Green first, then RH Warm Apricot on top
  for (const handOrder of [1, 0]) {
    for (const n of notes) {
      if (n.hand !== handOrder) continue;
      const active = n.hand === 0 ? showRh : showLh;
      const x = leftGutter + n.beat * pxPerBeat;
      const w = Math.max(5, n.duration * pxPerBeat - 2);
      const y = topHeader + (maxMidi - n.midi) * rowH + 0.6;
      const h = Math.max(4.5, rowH - 1.4);

      if (n.hand === 0) {
        ctx.fillStyle = active ? (n.role === 'harmony' ? '#f2a97c' : '#e98253') : 'rgba(233, 130, 83, 0.22)';
        ctx.strokeStyle = active ? '#c9663a' : 'transparent';
      } else {
        ctx.fillStyle = active ? (n.role === 'bass' ? '#3f8d55' : '#55ad6d') : 'rgba(85, 173, 109, 0.22)';
        ctx.strokeStyle = active ? '#327245' : 'transparent';
      }
      ctx.beginPath();
      ctx.roundRect(x, y, w, h, 4);
      ctx.fill();
      if (active) {
        ctx.lineWidth = 0.8;
        ctx.stroke();
      }
    }
  }

  // Soft vermilion playhead
  const pxHead = leftGutter + Math.max(0, Math.min(arr.total_beats, playheadBeat)) * pxPerBeat;
  ctx.strokeStyle = '#d9543c';
  ctx.lineWidth = 2;
  ctx.beginPath();
  ctx.moveTo(pxHead, 0);
  ctx.lineTo(pxHead, cssHeight);
  ctx.stroke();
  ctx.fillStyle = '#d9543c';
  ctx.beginPath();
  ctx.moveTo(pxHead - 5, 0);
  ctx.lineTo(pxHead + 5, 0);
  ctx.lineTo(pxHead, 7);
  ctx.closePath();
  ctx.fill();
  ctx.lineWidth = 1;

  // Left gutter header
  ctx.fillStyle = '#f3ecda';
  ctx.fillRect(0, 0, leftGutter - 1, topHeader - 1);
  ctx.fillStyle = '#7d7463';
  ctx.font = '700 11px "PingFang SC", sans-serif';
  ctx.fillText('小节', 10, 15);
  ctx.fillText('和弦', 10, 35);

  canvas._rollMeta = { leftGutter, pxPerBeat, totalBeats: arr.total_beats };
}

// --- Web Audio Warm Piano / Music-Box Synthesizer ---

function ensureAudioContext() {
  if (!state.audioCtx) {
    const Ctx = window.AudioContext || window.webkitAudioContext;
    state.audioCtx = new Ctx();
  }
  if (state.audioCtx.state === 'suspended') state.audioCtx.resume();
  return state.audioCtx;
}

function triggerPianoVoice(ctx, note, whenSec, durSec, style) {
  const freq = 440 * Math.pow(2, (note.midi - 69) / 12);
  const velNorm = Math.max(0.15, Math.min(1.0, (note.velocity || 80) / 115));
  const isBox = style === 'music_box';

  const master = ctx.createGain();
  const panner = ctx.createStereoPanner ? ctx.createStereoPanner() : null;
  const filter = ctx.createBiquadFilter();
  filter.type = 'lowpass';
  filter.frequency.setValueAtTime(isBox ? 5400 : (1450 + velNorm * 2300), whenSec);
  filter.frequency.exponentialRampToValueAtTime(isBox ? 2800 : 780, whenSec + Math.max(0.25, durSec));

  const osc1 = ctx.createOscillator();
  osc1.type = isBox ? 'sine' : 'triangle';
  osc1.frequency.setValueAtTime(freq, whenSec);

  const osc2 = ctx.createOscillator();
  osc2.type = 'sine';
  osc2.frequency.setValueAtTime(freq * (isBox ? 3.0 : 2.0), whenSec);
  osc2.detune.setValueAtTime(note.hand === 0 ? 2.2 : -2.2, whenSec);

  const g2 = ctx.createGain();
  g2.gain.setValueAtTime(isBox ? 0.11 : 0.17, whenSec);

  const peakGain = velNorm * (note.hand === 0 ? 0.22 : 0.15);
  const release = isBox ? 0.24 : 0.22;
  const stopAt = whenSec + durSec + release;

  master.gain.setValueAtTime(0.0001, whenSec);
  master.gain.linearRampToValueAtTime(peakGain, whenSec + (isBox ? 0.005 : 0.012));
  master.gain.exponentialRampToValueAtTime(Math.max(0.001, peakGain * 0.42), whenSec + Math.min(durSec, 0.35));
  master.gain.exponentialRampToValueAtTime(0.0001, stopAt);

  osc1.connect(filter);
  osc2.connect(g2);
  g2.connect(filter);
  filter.connect(master);

  if (panner) {
    panner.pan.setValueAtTime(note.hand === 0 ? 0.16 : -0.16, whenSec);
    master.connect(panner);
    panner.connect(ctx.destination);
  } else {
    master.connect(ctx.destination);
  }

  osc1.start(whenSec);
  osc2.start(whenSec);
  osc1.stop(stopAt + 0.02);
  osc2.stop(stopAt + 0.02);

  state.scheduledNodes.push(osc1, osc2, master);
}

function currentPlayBeat() {
  if (!state.playing || !state.audioCtx || !state.arranged) return state.playOffsetBeat;
  const elapsedSec = Math.max(0, state.audioCtx.currentTime - state.playStartCtxTime);
  return state.playOffsetBeat + elapsedSec * (state.arranged.bpm / 60);
}

function scheduleLookahead() {
  if (!state.playing || !state.arranged || !state.audioCtx) return;
  const ctx = state.audioCtx;
  const arr = state.arranged;
  const secPerBeat = 60 / arr.bpm;
  const curBeat = currentPlayBeat();
  const horizonBeat = Math.min(arr.total_beats, curBeat + 1.5 / secPerBeat);

  const playRh = state.compare || el('muteRhCheck').checked;
  const playLh = el('muteLhCheck').checked;

  for (const n of playbackNotes()) {
    if (n.beat + 1e-4 < state.scheduledUpToBeat) continue;
    if (n.beat >= horizonBeat) break;
    if ((n.hand === 0 && !playRh) || (n.hand === 1 && !playLh)) continue;

    const whenSec = state.playStartCtxTime + (n.beat - state.playOffsetBeat) * secPerBeat;
    if (whenSec >= ctx.currentTime - 0.03) {
      triggerPianoVoice(ctx, n, Math.max(ctx.currentTime + 0.005, whenSec), Math.max(0.08, n.duration * secPerBeat), arr.style);
    }
  }
  state.scheduledUpToBeat = horizonBeat;
}

function updateTimeReadout(beat) {
  const arr = state.arranged;
  if (!arr) return;
  const secPerBeat = 60 / arr.bpm;
  const curSec = Math.max(0, beat * secPerBeat);
  const totSec = Math.max(0, arr.total_beats * secPerBeat);
  const fmt = s => `${String(Math.floor(s / 60)).padStart(2, '0')}:${String(Math.floor(s % 60)).padStart(2, '0')}`;
  const barIdx = Math.min(arr.total_bars, Math.floor(beat / arr.bar_beats) + 1);
  const realBar = arr.start_bar + barIdx - 1;
  el('timeReadout').textContent = `${fmt(curSec)} / ${fmt(totSec)} · 第 ${realBar} 小节`;
}

function startPlayback(fromBeat = null, compare = null) {
  if (!state.arranged) return;
  const arr = state.arranged;
  const ctx = ensureAudioContext();
  stopPlayback(false);
  if (compare && arr.tile_info) {
    state.compare = compare;
    state.comparisonNotes = arr.notes.filter(n => !n.hand).map((n, i) =>
      compare === 'legacy' ? {...n, midi: arr.tile_info.legacy_lead[i]} :
      ['strict','uniform','baseline'].includes(compare) ? {...n, midi: arr.tile_info.protection[compare][i]} : n);
    document.querySelector('[data-compare="' + compare + '"]').textContent = '■ 停止对比';
  }

  let startBeat = fromBeat !== null ? fromBeat : state.playOffsetBeat;
  if (startBeat >= arr.total_beats - 0.1) startBeat = 0;

  state.playing = true;
  state.playOffsetBeat = startBeat;
  state.playStartCtxTime = ctx.currentTime + 0.04;
  state.scheduledUpToBeat = startBeat;
  el('playBtn').textContent = '⏸ 暂停试听';

  const audioEl = el('origAudioEl');
  if (!state.compare && state.hasAudio && el('playOrigCheck').checked && audioEl.src) {
    const sliceOffsetBeats = (arr.start_bar - 1) * arr.bar_beats;
    const origBpm = state.leadSheet?.bpm || arr.bpm;
    audioEl.playbackRate = Math.max(0.5, Math.min(2.0, arr.bpm / origBpm));
    audioEl.currentTime = Math.max(0, (sliceOffsetBeats + startBeat) * (60 / origBpm));
    audioEl.play().catch(() => {});
  }

  scheduleLookahead();
  state.schedulerTimer = setInterval(scheduleLookahead, 220);

  const tick = () => {
    if (!state.playing) return;
    const b = currentPlayBeat();
    if (b >= arr.total_beats) {
      stopPlayback(true);
      return;
    }
    drawPianoRoll(b);
    updateTimeReadout(b);

    const container = el('rollContainer');
    const meta = el('rollCanvas')._rollMeta;
    if (meta) {
      const px = meta.leftGutter + b * meta.pxPerBeat;
      if (px > container.scrollLeft + container.clientWidth - 80 || px < container.scrollLeft) {
        container.scrollLeft = Math.max(0, px - 120);
      }
    }
    state.rafId = requestAnimationFrame(tick);
  };
  state.rafId = requestAnimationFrame(tick);
}

function stopPlayback(resetToZero = true) {
  const cur = state.playing ? currentPlayBeat() : state.playOffsetBeat;
  state.playing = false;
  if (state.compare) {
    document.querySelector('[data-compare="legacy"]').textContent = '听旧版主旋律';
    document.querySelector('[data-compare="baseline"]').textContent = '听复核前';
    document.querySelector('[data-compare="strict"]').textContent = '听保轮廓版';
    document.querySelector('[data-compare="uniform"]').textContent = '听等距移调';
    document.querySelector('[data-compare="lead"]').textContent = '听新版主旋律';
    state.compare = null;
    state.comparisonNotes = null;
  }
  if (state.schedulerTimer) {
    clearInterval(state.schedulerTimer);
    state.schedulerTimer = null;
  }
  if (state.rafId) {
    cancelAnimationFrame(state.rafId);
    state.rafId = null;
  }
  for (const node of state.scheduledNodes) {
    try {
      if (node.stop) node.stop();
      node.disconnect();
    } catch {}
  }
  state.scheduledNodes = [];

  const audioEl = el('origAudioEl');
  if (!audioEl.paused) audioEl.pause();

  state.playOffsetBeat = resetToZero ? 0 : Math.min(state.arranged?.total_beats || 0, cur);
  if (resetToZero) el('rollContainer').scrollLeft = 0;
  el('playBtn').textContent = '▶ 试听双轨编配';
  if (state.arranged) {
    drawPianoRoll(state.playOffsetBeat);
    updateTimeReadout(state.playOffsetBeat);
  }
}

// --- Event Bindings ---

function bindEvents() {
  // Smooth section nav pills
  document.querySelectorAll('[data-jump]').forEach(btn => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('[data-jump]').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      el(btn.getAttribute('data-jump'))?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    });
  });

  // Config Drawer
  el('engineToggleBtn').addEventListener('click', () => el('engineDrawer').classList.toggle('hidden'));
  el('closeDrawerBtn').addEventListener('click', () => el('engineDrawer').classList.add('hidden'));
  el('openCfgFromYue2Btn').addEventListener('click', () => {
    el('engineDrawer').classList.remove('hidden');
    el('engineDrawer').scrollIntoView({ behavior: 'smooth', block: 'start' });
  });
  el('refreshEngineBtn').addEventListener('click', refreshOrchestrationStatus);

  el('cfgYue2Backend').addEventListener('change', () => {
    if (!state.config) return;
    const mode = el('cfgYue2Backend').value;
    el('cfgYue2CmdOrUrl').value = mode === 'http_api' ? (state.config.yue2_api_url || '') : (state.config.yue2_cmd_template || '');
  });

  el('saveConfigBtn').addEventListener('click', async () => {
    const mode = el('cfgYue2Backend').value;
    const patch = {
      sheetsage2_model_path: el('cfgSs2Path').value.trim(),
      sheetsage2_device: el('cfgSs2Device').value,
      sheetsage2_dtype: el('cfgSs2Dtype').value,
      auto_unload_between_stages: el('cfgAutoUnload').checked,
      yue2_backend: mode,
      yue2_model_path: el('cfgYue2Model').value.trim(),
      yue2_python: el('cfgYue2Python').value.trim(),
      yue2_workdir: el('cfgYue2Workdir').value.trim(),
      yue2_repo_dir: el('cfgYue2Workdir').value.trim(),
    };
    if (mode === 'http_api') patch.yue2_api_url = el('cfgYue2CmdOrUrl').value.trim();
    else patch.yue2_cmd_template = el('cfgYue2CmdOrUrl').value.trim();

    try {
      const res = await api('/api/orchestration/config', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(patch),
      });
      renderOrchestrationStatus(res.sheetsage2, res.yue2, res.config);
      showToast('已保存本机模型编排配置');
    } catch (err) {
      showToast(err.message);
    }
  });

  el('installEngineBtn').addEventListener('click', async () => {
    try {
      const st = await api('/api/engine/setup', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ download_weights: true }),
      });
      renderOrchestrationStatus(st, null);
      showToast('已启动后台安装与模型缓存任务');
    } catch (err) {
      showToast(err.message);
    }
  });

  el('unloadEngineBtn').addEventListener('click', async () => {
    try {
      const st = await api('/api/engine/unload', { method: 'POST' });
      renderOrchestrationStatus(st, null);
      showToast('已释放驻留模型显存与内存');
    } catch (err) {
      showToast(err.message);
    }
  });

  const library = bindLibrary({el, api, showToast, stopPlayback});
  // Upload & Dropzone
  const fileInput = el('fileInput');
  const dropzone = el('dropzone');
  fileInput.addEventListener('change', () => {
    if (fileInput.files?.[0]) el('dropTitle').textContent = `已选：${fileInput.files[0].name}`;
  });
  dropzone.addEventListener('dragover', e => {
    e.preventDefault();
    dropzone.classList.add('dragover');
  });
  dropzone.addEventListener('dragleave', () => dropzone.classList.remove('dragover'));
  dropzone.addEventListener('drop', e => {
    e.preventDefault();
    dropzone.classList.remove('dragover');
    if (e.dataTransfer?.files?.[0]) {
      fileInput.files = e.dataTransfer.files;
      el('dropTitle').textContent = `已选：${e.dataTransfer.files[0].name}`;
    }
  });

  el('uploadForm').addEventListener('submit', async e => {
    e.preventDefault();
    if (el('uploadBtn').disabled) return;
    const material = library.selection();
    const file = fileInput.files?.[0];
    if (!material && !file) {
      showToast('请先选择一个音频、MIDI 或 ABC 文件');
      return;
    }
    stopPlayback();
    const fd = new FormData();
    if (!material) fd.append('file', file);
    fd.append('engine', el('engineSelect').value);
    fd.append('style', state.selectedStyle);
    fd.append('gait', state.gait);
    fd.append('melody_only', el('melodyOnlyCheck').checked ? 'true' : 'false');

    const btn = el('uploadBtn');
    const started = performance.now();
    library.busy(true);
    const tick = () => {
      btn.textContent = '正在扒谱与编配 · ' + Math.floor((performance.now() - started) / 1000) + ' 秒';
    };
    tick();
    const timer = setInterval(tick, 1000);
    el('importStatus').textContent = material?.title || file.name;
    try {
      const bundle = material
        ? await api('/api/materials/' + material.key + '/arrange?' + new URLSearchParams(fd), {method:'POST'})
        : await api('/api/transcribe', { method: 'POST', body: fd });
      renderDemoButtons(null);
      state.selectedStyle = bundle.arranged.style;
      renderStyleCards();
      applyJobBundle(bundle, true, material?.lyrics);
      const link = new URLSearchParams({job: bundle.job_id});
      if (material) {
        link.set('material', material.key);
        link.set('language', material.language);
        link.set('structure', material.structure);
      }
      history.replaceState(null, '', '?' + link);
      el('importStatus').textContent = '已载入 ' + bundle.lead_sheet.title + ' · ' + bundle.lead_sheet.total_bars + ' 小节';
      if (window.innerWidth < 930) el('secArrange').scrollIntoView();
      refreshOrchestrationStatus();
      showToast(`解析完成：${bundle.lead_sheet.title}`);
    } catch (err) {
      el('importStatus').textContent = err.message;
      showToast(err.message, 4200);
    } finally {
      clearInterval(timer);
      library.busy(false);
    }
  });

  el('applyArrangeBtn').addEventListener('click', requestArrange);
  document.querySelectorAll('[data-gait]').forEach(btn => btn.onclick = () => {
    if (state.gait === btn.dataset.gait) return;
    state.gait = btn.dataset.gait;
    requestArrange();
  });
  document.querySelectorAll('[data-compare]').forEach(btn => btn.onclick = () => {
    if (state.compare === btn.dataset.compare) return stopPlayback();
    const first = state.arranged.notes.find(n => !n.hand);
    if (first) startPlayback(Math.max(0, first.beat - .15), btn.dataset.compare);
  });
  for (const id of ['melodySourceSelect', 'transposeSelect', 'tileMode']) {
    el(id).addEventListener('change', requestArrange);
  }

  // YuE2 Generate Button
  el('yue2LyricsBox').addEventListener('input', () => syncSuggestedPrompt());
  el('runYue2Btn').addEventListener('click', async () => {
    if (!state.jobId) {
      showToast('请先载入或扒谱一首曲目');
      return;
    }
    try {
      el('runYue2Btn').disabled = true;
      const render = await api(`/api/jobs/${encodeURIComponent(state.jobId)}/yue2/generate`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          style_prompt: el('yue2PromptBox').value.trim(),
          lyrics: el('yue2LyricsBox').value,
          cot_mode: el('yue2CotSelect').value,
          seed: Number(el('yue2SeedInput').value) || 42,
          output_ext: el('yue2ExtSelect').value,
          use_current_slice: el('yue2SliceCheck').checked,
        }),
      });
      showToast(`已提交 YuE2 渲染任务 #${render.render_id}`);
      startYuE2Polling(render.render_id);
    } catch (err) {
      el('runYue2Btn').disabled = false;
      showToast(err.message, 4200);
    }
  });

  // Playback Controls
  el('playBtn').addEventListener('click', () => {
    if (state.playing) stopPlayback(false);
    else startPlayback(state.playOffsetBeat);
  });
  el('stopBtn').addEventListener('click', () => stopPlayback(true));

  for (const chk of ['muteRhCheck', 'muteLhCheck']) {
    el(chk).addEventListener('change', () => {
      if (state.playing) startPlayback(currentPlayBeat());
      else drawPianoRoll(state.playOffsetBeat);
    });
  }
  el('playOrigCheck').addEventListener('change', () => {
    if (state.playing) startPlayback(currentPlayBeat());
  });

  el('rollCanvas').addEventListener('click', e => {
    const canvas = el('rollCanvas');
    const meta = canvas._rollMeta;
    if (!meta || !state.arranged) return;
    const rect = canvas.getBoundingClientRect();
    const x = e.clientX - rect.left;
    const beat = Math.max(0, Math.min(meta.totalBeats - 0.1, (x - meta.leftGutter) / meta.pxPerBeat));
    if (state.playing) startPlayback(beat, state.compare);
    else {
      state.playOffsetBeat = beat;
      drawPianoRoll(beat);
      updateTimeReadout(beat);
    }
  });

  // Exports
  el('openTiles').onclick = () => {
    if (!state.jobId || !state.arranged) return;
    const query = new URLSearchParams({sheet:state.jobId, ...state.settings});
    const editorPort = 4183;
    window.open('http://127.0.0.1:' + editorPort + '/?' + query, '_blank', 'noopener,noreferrer');
  };
  document.querySelectorAll('[data-export]').forEach(btn => {
    btn.addEventListener('click', () => {
      if (!state.jobId || !state.arranged) {
        showToast('请先载入或扒谱一首曲目');
        return;
      }
      const fmt = btn.getAttribute('data-export');
      const qs = new URLSearchParams(state.settings);
      window.location.href = `/api/jobs/${encodeURIComponent(state.jobId)}/export/${encodeURIComponent(fmt)}?${qs.toString()}`;
    });
  });

  // Tabs
  document.querySelectorAll('.tab').forEach(tab => {
    tab.addEventListener('click', () => {
      document.querySelectorAll('.tab').forEach(t => t.classList.remove('active'));
      document.querySelectorAll('.tab-panel').forEach(p => p.classList.add('hidden'));
      tab.classList.add('active');
      el(tab.getAttribute('data-tab')).classList.remove('hidden');
    });
  });

  // Copy Buttons
  document.querySelectorAll('[data-copy]').forEach(btn => {
    btn.addEventListener('click', async () => {
      const target = el(btn.getAttribute('data-copy'));
      if (!target?.value) {
        showToast('暂无可复制内容');
        return;
      }
      try {
        await navigator.clipboard.writeText(target.value);
        showToast('已复制到剪贴板');
      } catch {
        target.select();
        document.execCommand('copy');
        showToast('已复制到剪贴板');
      }
    });
  });

  // ABC Live Update
  el('applyAbcBtn').addEventListener('click', async () => {
    const abc = el('abcEditorBox').value.trim();
    if (!abc) {
      showToast('ABC 内容不能为空');
      return;
    }
    try {
      el('applyAbcBtn').disabled = true;
      const url = state.jobId ? `/api/jobs/${encodeURIComponent(state.jobId)}/update-abc` : '/api/import-abc';
      const bundle = await api(url, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          abc,
          title: state.leadSheet?.title || '',
          style: state.selectedStyle,
          gait: state.gait,
        }),
      });
      applyJobBundle(bundle, true);
      showToast('已根据新 ABC 重新生成双轨编配');
    } catch (err) {
      showToast(err.message, 4000);
    } finally {
      el('applyAbcBtn').disabled = false;
    }
  });

  window.addEventListener('resize', () => {
    if (state.arranged && !state.playing) drawPianoRoll(state.playOffsetBeat);
  });
  return library;
}

async function init() {
  const library = bindEvents();
  const params = new URLSearchParams(location.search);
  const load = library.refresh(params.get('material'), params);
  try {
    const meta = await api('/api/meta');
    renderOrchestrationStatus(meta.engine, meta.yue2, meta.config);
    state.styles = meta.styles || [];
    state.demos = meta.demos || [];
    renderStyleCards();
    const job = params.get('job');
    if (job && /^[0-9a-f]{12}$/.test(job)) {
      try {
        const bundle = await api('/api/jobs/' + job + '?restore=true&style=' + state.selectedStyle);
        await load;
        const selected = library.selection();
        renderDemoButtons();
        applyJobBundle(bundle, true, selected?.key === params.get('material') ? selected.lyrics : null);
        return;
      } catch {
        showToast('暂时无法恢复上次编配，已打开示例。');
      }
    }
    renderDemoButtons(state.demos[0]?.id);

    if (state.demos.length) {
      const bundle = await api(`/api/demos/${encodeURIComponent(state.demos[0].id)}?style=${encodeURIComponent(state.selectedStyle)}`, {
        method: 'POST',
      });
      applyJobBundle(bundle, true);
    }
  } catch (err) {
    showToast(`初始化失败：${err.message}`);
  }
}

init();
