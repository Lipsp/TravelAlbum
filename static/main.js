const $ = id => document.getElementById(id);
const selected = new Set();
const thumbnails = new Map();
const nextPage = new IntersectionObserver(entries => {
  if (entries.some(entry => entry.isIntersecting) && !$('loadMore').hidden) $('loadMore').click();
}, {rootMargin: '500px'});
let catalog = [], albums = [], admin = false, active = -1, anchor = -1;
let trashVersion, oldestFirst = false;
let items = [], visible = [], filter = '', selecting = false, current = 0;

async function api(url, body) {
  const response = await fetch(url, body === undefined ? {} : {
    method: 'POST', headers: {'X-Album': '1'}, body
  });
  const result = await response.json().catch(() => ({}));
  if (!response.ok) {
    if (response.status === 401) showLogin();
    throw new Error(result.error || `请求失败 (${response.status})`);
  }
  return result;
}

function showLogin() {
  document.querySelectorAll('dialog[open]').forEach(dialog => dialog.close());
  $('search').value = '';
  $('loading').hidden = true;
  $('home').hidden = true;
  $('gate').hidden = false;
  nextPage.disconnect();
  $('loadMore').onclick = null;
  thumbnails.clear();
  $('gallery').replaceChildren();
  items = visible = catalog = [];
  active = -1;
  admin = false;
  selected.clear();
  selecting = false;
}

async function refresh(initial) {
  const result = initial ?? await api('/items?catalog=1');
  catalog = result.items ?? result;
  const valid = new Set(catalog.map(item => item.id));
  for (const id of thumbnails.keys()) if (!valid.has(id)) thumbnails.delete(id);
  albums = result.albums ?? [];
  admin = Boolean(result.admin);
  $('role').textContent = admin ? '管理员' : '共享成员';
  const folders = [{id:0, name:'未分类'}, ...albums];
  const options = [{id:-1, name:'全部相册'}, ...folders];
  trashVersion = result.trashVersion;
  options.push({id:-2, name:'回收站'});
  if (!options.some(folder => folder.id === active)) active = -1;
  $('album').replaceChildren(...options.map(folder => new Option(folder.name, folder.id)));
  $('library').replaceChildren();
  $('folders').replaceChildren();
  const counts = new Map();
  for (const item of catalog) {
    const key = item.trash ? -2 : item.album;
    counts.set(key, (counts.get(key) || 0) + 1);
  }
  counts.set(-1, catalog.length - (counts.get(-2) || 0));
  for (const folder of options) {
    const button = document.createElement('button');
    const icon = folder.id === -1 ? 'grid' : folder.id === -2 ? 'trash' : folder.id === 0 ? 'folder' : 'album';
    button.innerHTML = `<svg aria-hidden="true"><use href="/static/icons.svg#${icon}"/></svg><span></span><small></small>`;
    button.querySelector('span').textContent = folder.name;
    button.querySelector('small').textContent = counts.get(folder.id) || 0;
    button.dataset.album = folder.id;
    button.title = folder.name;
    button.onclick = () => {
      if ($('album').disabled) return;
      $('album').value = folder.id;
      $('album').dispatchEvent(new Event('change'));
    };
    $(folder.id > 0 ? 'folders' : 'library').append(button);
  }
  if (!albums.length) $('folders').textContent = '还没有创建相册';
  $('move').replaceChildren(new Option('移动到…', ''), ...folders.map(folder => new Option(folder.name, folder.id)));
  $('loading').hidden = true;
  $('gate').hidden = true;
  $('home').hidden = false;
  showAlbum();
}

function showAlbum() {
  anchor = -1;
  $('album').value = String(active);
  const trash = active === -2;
  items = catalog.filter(item => trash ? item.trash : !item.trash && (active === -1 || item.album === active));
  $('title').textContent = $('album').selectedOptions[0].text;
  $('title').title = $('title').textContent;
  for (const button of document.querySelectorAll('nav button')) {
    button.setAttribute('aria-current', Number(button.dataset.album) === active);
  }
  $('create').hidden = !admin;
  $('remove').hidden = active <= 0;
  $('emptyTrash').hidden = !trash || !items.length;
  $('trashHint').hidden = !trash;
  $('uploadHint').hidden = trash;
  $('add').hidden = trash;
  $('export').hidden = trash || !items.length;
  prepareDownload($('export'), items, true);
  $('purge').hidden = !trash;
  $('trash').classList.toggle('danger', !trash);
  $('trash').textContent = trash ? '恢复' : '删除';
  $('move').hidden = !admin || trash;
  selected.clear();
  selecting = false;
  render();
}

$('album').onchange = event => {
  active = Number(event.target.value);
  $('status').textContent = '';
  $('retry').hidden = true;
  resetFilters();
  showAlbum();
  window.scrollTo(0, 0);
};

async function manage(action, fields) {
  try {
    const body = new Blob([JSON.stringify({action, ...fields})], {type:'application/json'});
    const response = await api('/manage', body);
    if (action === 'create') active = response.id;
    if (action === 'remove') active = -1;
    if (action === 'create' || action === 'remove') resetFilters();
    $('status').textContent = '';
    await refresh();
  } catch (error) { alert(error.message); }
}
$('create').onclick = () => {
  const name = prompt('新相册名称（所有持码好友可见）')?.trim();
  if (name) manage('create', {name});
};
$('remove').onclick = () => {
  if (confirm('删除此相册？原件会移至「未分类」，不会删除文件。')) manage('remove', {album:active});
};
$('move').onchange = event => {
  if (event.target.value !== '') manage('move', {ids:[...selected], album:Number(event.target.value)});
  event.target.value = '';
};
$('trash').onclick = () => {
  const restore = active === -2;
  if (confirm(`确认${restore ? '恢复' : '移至回收站'} ${selected.size} 项？实况照片会整组处理。`)) {
    manage(restore ? 'restore' : 'trash', {ids:[...selected]});
  }
};

$('purge').onclick = () => {
  if (active !== -2 || !selected.size) return;
  if (confirm(`永久删除所选 ${selected.size} 项？服务器原件和配套实况片段将一起删除，所有人都无法恢复。`)) {
    manage('purge', {ids:[...selected], confirm:true});
  }
};
$('emptyTrash').onclick = () => {
  if (active !== -2 || !items.length) return;
  if (prompt(`永久删除回收站全部 ${items.length} 项（含其他分类和其他人删除的文件）？此操作无法撤销。请输入“清空”确认：`) === '清空') {
    manage('empty', {version:trashVersion, confirm:true});
  }
};

$('reveal').onclick = () => {
  const reveal = $('code').type === 'password';
  $('code').type = reveal ? 'text' : 'password';
  $('reveal').setAttribute('aria-pressed', reveal);
  $('reveal').setAttribute('aria-label', reveal ? '隐藏访问码' : '显示访问码');
};
$('login').onsubmit = async event => {
  event.preventDefault();
  $('error').textContent = '';
  $('enter').disabled = true;
  try {
    const result = await api('/login?catalog=1', new Blob([JSON.stringify({code: $('code').value.trim()})], {type:'application/json'}));
    $('code').value = '';
    await refresh(result.items ? result : undefined);
  } catch (error) { $('error').textContent = error.message; }
  finally { $('enter').disabled = false; }
};
$('exit').onclick = async () => {
  try { await api('/logout', ''); location.reload(); }
  catch (error) { $('status').textContent = error.message; }
};
$('refresh').onclick = () => refresh().catch(error => $('status').textContent = error.message);

function updateSelection() {
  $('selection').hidden = !selecting;
  $('choose').querySelector('span').textContent = selecting ? '完成' : '选择';
  $('choose').setAttribute('aria-pressed', selecting);
  $('choose').disabled = (!visible.length && !selecting) || !$('progress').hidden;
  const chosen = visible.filter(item => selected.has(item.id));
  $('picked').textContent = chosen.length ? `已选 ${chosen.length} 项 · ${sizeLabel(chosen)}` : '点击缩略图选择';
  $('clear').disabled = !chosen.length;
  $('move').disabled = $('trash').disabled = $('purge').disabled = !selected.size || selected.size > 100 || !$('progress').hidden;
  $('all').disabled = selected.size === visible.length;
  $('savePhone').hidden = !navigator.canShare || !navigator.share;
  $('savePhone').disabled = !selected.size;
  prepareDownload($('download'), chosen);
}

function sizeLabel(group) {
  const size = group.reduce((sum, item) => sum + (item.downloadSize ?? item.size), 0);
  if (size >= 1024 ** 3) return `${(size / 1024 ** 3).toFixed(2)} GiB`;
  return `${(size / 1024 ** 2).toFixed(1)} MiB`;
}

$('closePackages').onclick = () => $('packages').close();
function prepareDownload(link, group, album = false) {
  link.onclick = null;
  link.removeAttribute('href');
  link.textContent = album ? '导出 ZIP' : group.length > 1 || group[0]?.paired ? '下载 ZIP' : '下载原件';
  if (!group.length) return;
  if (!album && group.length === 1 && !group[0].paired) {
    link.href = `/file/${group[0].id}?download=1`;
    return;
  }
  const batches = [[]];
  let size = 0;
  for (const item of group) {
    const bytes = item.downloadSize ?? item.size;
    if (batches.at(-1).length >= 100 || (size && size + bytes > 4 * 1024 ** 3)) {
      batches.push([]);
      size = 0;
    }
    batches.at(-1).push(item);
    size += bytes;
  }
  const zipUrl = batch => '/archive?ids=' + batch.map(item => item.id).join(',');
  if (batches.length === 1) {
    link.href = album ? '/archive?album=' + active : zipUrl(group);
    return;
  }
  link.href = '#packages';
  link.textContent = `分包下载 (${batches.length})`;
  link.onclick = event => {
    event.preventDefault();
    $('parts').replaceChildren(...batches.map((batch, index) => {
      const part = document.createElement('a');
      part.href = `${zipUrl(batch)}&part=${index+1}`;
      part.download = '';
      part.textContent = `第 ${index+1} 包 · ${batch.length} 项 · ${sizeLabel(batch)} ↓`;
      return part;
    }));
    $('packages').showModal();
  }; 
}

$('cancelSave').onclick = () => $('saveDialog').close();
$('savePhone').onclick = async () => {
  const chosen = items.filter(item => selected.has(item.id));
  const dialog = $('saveDialog');
  const message = $('saveMessage');
  const openMenu = $('shareFiles');
  const controller = new AbortController();
  const files = [];
  openMenu.disabled = true;
  dialog.onclose = () => {
    controller.abort();
    openMenu.onclick = null;
  };
  dialog.showModal();
  if (chosen.some(item => item.kind !== 'photo')) {
    message.textContent = '请只选择普通照片。视频和实况请使用「下载原件」或 ZIP，避免遗漏动态片段。';
    return;
  }
  if (chosen.reduce((sum, item) => sum + item.size, 0) > 100 * 1024 ** 2) {
    message.textContent = '本次照片超过 100 MiB，请分批保存，或关闭后下载 ZIP。';
    return;
  }
  const queue = chosen.entries();
  const names = new Set();
  let completed = 0;
  async function downloadNext() {
    for (const [index, item] of queue) {
      const name = names.has(item.name) ? `${item.id.slice(0,8)}_${item.name}` : item.name;
      names.add(name);
      const res = await fetch('/file/' + item.id, {signal:controller.signal});
      if (!res.ok) throw new Error('原件读取失败，请刷新后再试。');
      const blob = await res.blob();
      if (blob.size !== item.size) throw new Error('原件大小不一致，请重新下载。');
      files[index] = new File([blob], name, {type:blob.type});
      message.textContent = `正在准备原图 ${++completed}/${chosen.length}…`;
    }
  }
  try {
    message.textContent = `正在准备原图 0/${chosen.length}…`;
    await Promise.all([downloadNext(), downloadNext()]);
    if (!navigator.canShare({files})) throw new Error('当前设备不支持直接保存这些照片。请关闭后下载原件或 ZIP。');
    message.textContent = `已准备 ${files.length} 张原图。打开系统菜单，选择「存储图像」「保存到文件」或手机提供的保存选项。`;
    openMenu.disabled = false;
    openMenu.onclick = async () => {
      try {
        await navigator.share({files});
        dialog.close();
      } catch (error) {
        if (error.name !== 'AbortError') message.textContent = '系统未能接收照片，请改用下载原件或 ZIP。';
      }
    };
  } catch (error) {
    if (!controller.signal.aborted) message.textContent = error.message;
    controller.abort();
  }
};

function render() {
  const videos = items.filter(item => item.kind === 'video').length;
  const live = items.filter(item => item.kind === 'live').length;
  $('count').textContent = `${items.length - videos - live} 张照片 · ${videos} 个视频 · ${live} 张实况`; 
  const query = $('search').value.trim().toLowerCase();
  visible = items.filter(item => (!filter || item.kind === filter) &&
    (!query || item.name.toLowerCase().includes(query) || item.created.slice(0,10).includes(query)));
  if (oldestFirst) visible.reverse();
  if (query || filter) $('count').textContent = `显示 ${visible.length} 项，共 ${items.length} 项`;
  const gallery = $('gallery');
  gallery.classList.toggle('selecting', selecting);
  nextPage.disconnect();
  for (const image of gallery.querySelectorAll('.tile img')) {
    if (!image.naturalWidth) continue;
    image.remove();
    thumbnails.set(image.dataset.key, image);
    if (thumbnails.size > 96) thumbnails.delete(thumbnails.keys().next().value);
  }
  gallery.replaceChildren();
  $('emptyState').hidden = visible.length > 0;
  if (!visible.length) {
    const filtered = Boolean(query || filter);
    $('emptyTitle').textContent = filtered ? '没有匹配的文件' : active === -2 ? '回收站为空' : '相册里还没有照片';
    $('emptyDescription').textContent = filtered ? '试试其他文件名、日期或分类。' : active === -2 ? '删除的文件会出现在这里。' :
      matchMedia('(pointer:fine)').matches ? '拖放文件到这里，或从电脑选择原件。' : '从手机相册中选择要分享的原件。';
    $('emptyUpload').hidden = active === -2 && !filtered;
    $('emptyUpload').textContent = filtered ? '清除筛选' : '选择照片或视频';
    $('emptyUpload').onclick = filtered ? () => { resetFilters(); render(); } : () => $('add').click();
  }
  let day, grid;
  function appendTile(item, index) {
    const date = item.created.slice(0,10);
    if (date !== day) {
      day = date;
      const title = document.createElement('h2');
      title.textContent = date.replace('-', ' 年 ').replace('-', ' 月 ') + ' 日上传';
      const dayButton = document.createElement('button');
      dayButton.textContent = '选择当天';
      dayButton.onclick = () => {
        for (const entry of visible) if (entry.created.startsWith(date)) selected.add(entry.id);
        syncTiles();
      };
      title.append(dayButton);
      grid = document.createElement('div');
      grid.className = 'grid';
      gallery.append(title, grid);
    }
    const button = document.createElement('button');
    button.className = 'tile ' + item.kind;
    if (selecting) button.setAttribute('aria-pressed', selected.has(item.id));
    const image = thumbnails.get(item.id) || new Image();
    thumbnails.delete(item.id);
    image.alt = item.name;
    image.dataset.key = item.id;
    image.loading = index < 6 ? 'eager' : 'lazy';
    image.decoding = 'async';
    image.draggable = false;
    if (!image.src) image.src = '/grid/' + item.id;
    button.append(image);
    let hold, held = false;
    button.ontouchstart = event => {
      clearTimeout(hold);
      held = false;
      if (event.touches.length !== 1 || selecting) return;
      hold = setTimeout(() => {
        held = selecting = true;
        anchor = index;
        selected.add(item.id);
        syncTiles();
      }, 450);
    };
    button.ontouchcancel = button.ontouchmove = () => clearTimeout(hold);
    button.ontouchend = event => {
      clearTimeout(hold);
      if (held && event.cancelable) event.preventDefault();
      held = false;
    };
    button.oncontextmenu = event => { if (held) event.preventDefault(); };
    button.onclick = event => {
      if (!selecting && !event.ctrlKey && !event.metaKey && !event.shiftKey) return openItem(index);
      const start = event.shiftKey && anchor >= 0 ? anchor : index;
      const remove = selected.has(item.id);
      for (let i = Math.min(start,index); i <= Math.max(start,index); i++) {
        if (remove) selected.delete(visible[i].id);
        else selected.add(visible[i].id);
      }
      anchor = index;
      selecting = true;
      syncTiles();
    };
    grid.append(button);
  }
  let loaded = 0;
  const more = $('loadMore');
  more.onclick = () => {
    nextPage.disconnect();
    const end = Math.min(loaded + 60, visible.length);
    while (loaded < end) {
      appendTile(visible[loaded], loaded);
      loaded++;
    }
    more.hidden = loaded === visible.length;
    if (!more.hidden) nextPage.observe(more);
  };
  more.onclick();
  updateSelection();
}

function syncTiles() {
  $('gallery').classList.toggle('selecting', selecting);
  $('gallery').querySelectorAll('.tile').forEach((tile, i) => {
    if (selecting) tile.setAttribute('aria-pressed', selected.has(visible[i].id));
    else tile.removeAttribute('aria-pressed');
  });
  updateSelection();
}

$('all').onclick = () => {
  for (const item of visible) selected.add(item.id);
  selecting = true;
  syncTiles();
};
document.addEventListener('keydown', event => {
  if ($('home').hidden || document.querySelector('dialog[open]') || event.target.matches('select, input, textarea')) return;
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'a') {
    event.preventDefault();
    $('all').onclick();
  }
  if (event.key === 'Escape' && selecting) $('choose').click();
});

function resetFilters() {
  $('search').value = '';
  filter = '';
  selected.clear();
  anchor = -1;
  for (const tab of document.querySelectorAll('[data-kind]')) tab.setAttribute('aria-pressed', !tab.dataset.kind);
}
$('search').oninput = () => { selected.clear(); anchor = -1; render(); };
$('sort').onclick = () => {
  oldestFirst = !oldestFirst;
  $('sort').setAttribute('aria-pressed', oldestFirst);
  $('sort').querySelector('span').textContent = oldestFirst ? '最早上传' : '最新上传';
  anchor = -1;
  render();
};
for (const tab of document.querySelectorAll('[data-kind]')) {
  tab.onclick = () => {
    if (filter !== tab.dataset.kind) selected.clear();
    anchor = -1;
    filter = tab.dataset.kind;
    for (const other of tab.parentElement.children) other.setAttribute('aria-pressed', other === tab);
    render();
  };
}
$('clear').onclick = () => { selected.clear(); anchor = -1; syncTiles(); };
$('choose').onclick = () => { selecting = !selecting; selected.clear(); anchor = -1; syncTiles(); };

function openItem(index, playMotion = false) {
  current = (index + visible.length) % visible.length;
  const item = visible[current];
  const video = item.kind === 'video' || playMotion;
  $('liveTools').hidden = item.kind !== 'live';
  $('playLive').textContent = playMotion ? '查看静态照片' : '▶ 播放实况';
  $('playLive').onclick = () => openItem(current, !playMotion);
  $('still').hidden = !item.paired;
  $('still').href = `/file/${item.id}?download=1`;
  $('clip').href = `/motion/${item.id}?download=1`;
  const element = document.createElement(video ? 'video' : 'img');
  if (video) {
    element.controls = true;
    element.preload = 'metadata';
    element.playsInline = true;
    element.poster = '/thumb/' + item.id;
  } else element.alt = item.name;
  $('original').hidden = video;
  $('original').href = '/file/' + item.id;
  const gridImage = $('gallery').querySelector(`img[data-key="${item.id}"]`);
  const placeholder = !video && gridImage?.naturalWidth ? document.createElement('canvas') : null;
  if (placeholder) {
    placeholder.width = gridImage.naturalWidth;
    placeholder.height = gridImage.naturalHeight;
    placeholder.getContext('2d').drawImage(gridImage, 0, 0);
  }
  $('media').replaceChildren(placeholder || element);
  element.onerror = () => {
    if (current !== (index + visible.length) % visible.length || !$('viewer').open) return;
    if (video) $('media').textContent = '当前浏览器不支持此视频，请下载原件观看。';
    else if (!placeholder) $('media').textContent = '预览加载失败，请点击查看原图。';
  };
  if (placeholder) element.onload = () => placeholder.replaceWith(element);
  element.src = (playMotion ? '/motion/' : video ? '/file/' : '/thumb/') + item.id;
  if (playMotion) element.play().catch(() => {});
  $('name').textContent = `${item.name} · ${sizeLabel([item])}`;
  $('position').textContent = `${current + 1} / ${visible.length}`;
  $('previous').disabled = $('next').disabled = visible.length < 2;
  $('save').textContent = item.paired ? '下载整组 ZIP' : '下载原件';
  $('save').href = item.paired ? `/archive?ids=${item.id}` : `/file/${item.id}?download=1`;
  if (!$('viewer').open) $('viewer').showModal();
}
$('close').onclick = () => $('viewer').close();
$('viewer').onclose = () => $('media').replaceChildren();
$('previous').onclick = () => openItem(current - 1);
$('next').onclick = () => openItem(current + 1);
$('viewer').onkeydown = event => {
  if (event.target.tagName === 'VIDEO') return;
  if (event.key === 'ArrowLeft') $('previous').click();
  if (event.key === 'ArrowRight') $('next').click();
};

let swipe;
$('media').ontouchstart = event => {
  swipe = event.touches.length === 1 && event.target.tagName !== 'VIDEO' ? event.touches[0] : null;
};
$('media').ontouchend = event => {
  if (!swipe || event.touches.length || window.visualViewport?.scale > 1) return;
  const dx = event.changedTouches[0].clientX - swipe.clientX;
  const dy = event.changedTouches[0].clientY - swipe.clientY;
  swipe = null;
  if (Math.abs(dx) > 55 && Math.abs(dx) > 1.5 * Math.abs(dy)) $(dx < 0 ? 'next' : 'previous').click();
};
function canDrop() {
  return !$('home').hidden && active !== -2 && !$('add').disabled && !document.querySelector('dialog[open]');
}
document.addEventListener('dragover', event => {
  if (!event.dataTransfer.types.includes('Files')) return;
  event.preventDefault();
  $('drop').hidden = !canDrop();
});
document.addEventListener('dragleave', event => { if (!event.relatedTarget) $('drop').hidden = true; });
document.addEventListener('drop', event => {
  event.preventDefault();
  $('drop').hidden = true;
  if (canDrop()) uploadBatch(Array.from(event.dataTransfer.files), Math.max(0, active));
});
$('add').onclick = () => $('picker').click();
$('picker').onchange = async event => {
  const files = Array.from(event.target.files);
  event.target.value = '';
  await uploadBatch(files, Math.max(0, active));
};
if (document.body.hasAttribute('data-guest')) showLogin();
else refresh().catch(error => {
  showLogin();
  if (error.message !== '请输入访问码') $('error').textContent = error.message;
});
