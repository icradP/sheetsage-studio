export function bindLibrary({el, api, showToast, stopPlayback}) {
  const library = el('materialSelect');
  const source = el('materialSource');
  const lyrics = el('materialLyrics');
  const player = el('materialAudio');
  const language = el('lyricLanguage');
  const structure = el('lyricStructure');
  const searchStatus = el('searchStatus');
  const results = el('materialResults');
  const drafts = new Map();
  let songs = [], useLibrary = true, locked = false, loading = false, online = false;
  let revision = 0, draftKey = '', searching = false;

  function update() {
    el('materialPanel').classList.toggle('hidden', !useLibrary);
    el('uploadPanel').classList.toggle('hidden', useLibrary);
    el('libraryMode').setAttribute('aria-pressed', String(useLibrary));
    el('uploadMode').setAttribute('aria-pressed', String(!useLibrary));
    const btn = el('uploadBtn');
    btn.disabled = locked || (useLibrary && (!library.value || loading || searching));
    if (!locked) btn.textContent = useLibrary && lyrics.value.trim() && lyrics.value.trim() !== '[Instrumental]'
      ? '带入歌词并开始扒谱' : '开始扒谱并进入编配';
    el('sendLyrics').disabled = locked || loading || !lyrics.value.trim();
    lyrics.readOnly = locked || loading;
    for (const item of [library, language, structure, el('fetchLyrics'), el('uploadMode'),
      el('libraryMode'), el('refreshMaterials'), el('engineSelect'), el('melodyOnlyCheck')]) {
      item.disabled = locked;
    }
    el('refreshMaterials').disabled = locked || searching || loading;
    el('uploadMode').disabled = locked || searching;
    for (const item of [source, el('searchBtn'), el('materialKeyword'), ...results.querySelectorAll('button')]) {
      item.disabled = locked || searching || !online;
    }
  }

  function mode(local) {
    useLibrary = local;
    if (!local) player.pause();
    update();
  }

  function selection() {
    if (!useLibrary || !library.value) return null;
    return {...songs.find(s => s.key === library.value), lyrics:lyrics.value.trim(),
      language:language.value, structure:structure.value};
  }

  async function readLyrics(fetchMissing = false) {
    const key = library.value;
    const current = ++revision;
    draftKey = [key, language.value, structure.value].join('/');
    const status = el('lyricStatus');
    loading = true;
    lyrics.value = '';
    status.textContent = fetchMissing ? '正在补取歌词…' : '正在整理歌词…';
    el('fetchLyrics').classList.add('hidden');
    update();
    const path = '/api/materials/' + key + '/lyrics';
    try {
      const fetched = fetchMissing ? await api(path, {method: 'POST'}) : null;
      const data = await api(path + '?' + new URLSearchParams({language:language.value, structure:structure.value}));
      if (current !== revision) return;
      const instrumental = data.status === 'instrumental';
      el('lyricsOptions').classList.toggle('hidden', instrumental);
      el('fetchLyrics').classList.toggle('hidden', !online || data.status !== 'missing');
      if (fetchMissing && data.status === 'available' && !drafts.get(draftKey)) drafts.delete(draftKey);
      lyrics.value = drafts.get(draftKey) ?? data.text;
      status.textContent = fetched?.message || (drafts.has(draftKey) ? '已恢复本页编辑。' : data.message);
    } catch (err) {
      if (current === revision) status.textContent = err.message;
    } finally {
      if (current === revision) {
        loading = false;
        update();
      }
    }
  }

  async function selectSong() {
    const song = songs.find(s => s.key === library.value);
    el('selectedMaterial').classList.toggle('hidden', !song);
    el('importStatus').textContent = '';
    player.pause();
    if (!song) {
      revision++;
      loading = false;
      player.removeAttribute('src');
      update();
      return;
    }
    el('materialInfo').textContent = [song.source, song.format, song.duration].filter(Boolean).join(' · ');
    player.src = '/api/materials/' + song.key + '/audio';
    await readLyrics();
  }

  async function refresh(preferred = null, params = null) {
    try {
      const data = await api('/api/materials');
      songs = data.items;
      const provider = source.value;
      source.replaceChildren(...Object.entries(data.sources).map(([id, name]) => new Option(name, id)));
      if (data.sources[provider]) source.value = provider;
      online = source.options.length > 0;
      if (!online) searchStatus.textContent = '在线来源未配置，可用本地素材或上传文件。';
      const key = preferred || library.value;
      el('libraryCount').textContent = '本地素材 · ' + songs.length;
      library.replaceChildren(...songs.map(s => new Option([s.title, s.artist].filter(Boolean).join(' · '), s.key)));
      if (!songs.length) {
        library.add(new Option('暂无素材，请先搜索下载', ''));
        if (!online) mode(false);
      }
      if (songs.some(s => s.key === key)) library.value = key;
      for (const [select, param] of [[language, 'language'], [structure, 'structure']]) {
        const value = params?.get(param);
        if ([...select.options].some(option => option.value === value)) select.value = value;
      }
      await selectSong();
    } catch (err) {
      searchStatus.textContent = err.message;
      mode(false);
    }
  }

  function post(path, data) {
    return api('/api/materials/' + path, {
      method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(data),
    });
  }

  async function runSearch(message, fn) {
    if (locked || searching) return;
    searching = true;
    update();
    const start = Date.now();
    searchStatus.textContent = message;
    const timer = setInterval(() => {
      searchStatus.textContent = message + ' · ' + Math.floor((Date.now() - start) / 1000) + ' 秒';
    }, 1000);
    try {
      const message = await fn();
      searchStatus.textContent = message;
    } catch (err) {
      searchStatus.textContent = err.message;
    } finally {
      clearInterval(timer);
      searching = false;
      update();
    }
  }

  function match(row, catalog) {
    const entry = document.createElement('div');
    entry.className = 'song-match';
    const info = document.createElement('div');
    info.textContent = row.title;
    const by = document.createElement('small');
    by.textContent = [row.artist, row.duration, row.album].filter(Boolean).join(' · ');
    info.append(by);
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'chip-action';
    btn.textContent = '下载';
    btn.setAttribute('aria-label', '下载 ' + row.title + ' ' + row.artist);
    btn.onclick = () => runSearch('正在下载音频和歌词', async () => {
      const item = await post('download', {catalog, id:row.id});
      await refresh(item.key);
      results.replaceChildren();
      return '已加入素材库 · ' + item.title;
    });
    entry.append(info, btn);
    return entry;
  }

  el('searchForm').onsubmit = e => {
    e.preventDefault();
    const keyword = el('materialKeyword').value.trim();
    if (!keyword) return;
    results.replaceChildren();
    runSearch('正在搜索', async () => {
      const data = await post('search', {keyword, source:source.value});
      results.replaceChildren(...data.rows.map(row => match(row, data.catalog)));
      return data.rows.length ? '找到 ' + data.rows.length + ' 首 · 请选择有权使用的素材' : '暂无结果，请换关键词或平台。';
    });
  };
  el('localMusicSearch').onclick = () => {
    if (locked) return;
    mode(true);
    el('secImport').scrollIntoView();
    el('materialKeyword').focus({preventScroll:true});
  };
  el('libraryMode').onclick = () => mode(true);
  el('uploadMode').onclick = () => mode(false);
  el('refreshMaterials').onclick = () => refresh();
  library.onchange = selectSong;
  language.onchange = structure.onchange = () => readLyrics();
  el('fetchLyrics').onclick = () => readLyrics(true);
  lyrics.oninput = () => {
    drafts.set(draftKey, lyrics.value);
    el('lyricStatus').textContent = '编辑仅保留在本页，原始歌词不变。';
    update();
  };
  player.onplay = () => stopPlayback();
  el('playBtn').addEventListener('click', () => player.pause());
  el('sendLyrics').onclick = () => {
    el('yue2LyricsBox').value = lyrics.value.trim();
    el('yue2LyricsBox').dispatchEvent(new Event('input'));
    document.querySelector('[data-tab="tabYue2"]').click();
    el('yue2LyricsBox').scrollIntoView({block:'center'});
    showToast('已填入歌词，当前曲谱未变。');
  };
  return {refresh, selection, busy(value) {
    locked = value;
    if (value) player.pause();
    update();
  }};
}
