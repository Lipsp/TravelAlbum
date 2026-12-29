const parallelism = document.getElementById('parallelism');
const parallelLabel = document.getElementById('parallelLabel');
try {
  const saved = localStorage.getItem('uploadParallelism');
  if (Array.from(parallelism.options).some(option => option.value === saved)) parallelism.value = saved;
} catch {}
parallelLabel.textContent = `${parallelism.value} 个文件并发`;
parallelism.onchange = () => {
  parallelLabel.textContent = `${parallelism.value} 个文件并发`;
  try { localStorage.setItem('uploadParallelism', parallelism.value); } catch {}
};

function sendChunk(url, block, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('POST', url);
    xhr.setRequestHeader('X-Album', '1');
    xhr.responseType = 'json';
    xhr.timeout = 120000;
    xhr.upload.onprogress = event => onProgress(event.loaded);
    xhr.onerror = xhr.ontimeout = () => reject(new TypeError('网络中断或超时'));
    xhr.onload = () => {
      if (xhr.status === 401) showLogin();
      if (xhr.status === 200 && xhr.response) return resolve(xhr.response);
      const message = xhr.response?.error || `上传失败 (${xhr.status})`;
      reject([408, 429, 502, 503, 504, 520, 522, 524].includes(xhr.status) ? new TypeError(message) : new Error(message));
    };
    xhr.send(block);
  });
}

function hex(bytes) {
  return Array.from(bytes, n => n.toString(16).padStart(2, '0')).join('');
}

const interrupted = new WeakMap();

async function uploadFile(file, album, maxChunk, update) {
  if (!file.size || file.size > 8 * 1024 ** 3) throw new Error('文件为空或超过 8 GiB');
  const mib = 1024 ** 2;
  const pending = interrupted.get(file);
  const resume = pending?.album === album && Date.now() - pending.time < 55 * 60 * 1000;
  const key = resume ? pending.key : hex(crypto.getRandomValues(new Uint8Array(16)));
  interrupted.delete(file);
  if (crypto.subtle && file.size <= maxChunk && catalog.some(item => item.size === file.size && !item.trash)) {
    const id = hex(new Uint8Array(await crypto.subtle.digest('SHA-256', await file.arrayBuffer())));
    const existing = catalog.find(item => item.id === id && !item.trash);
    if (existing) {
      update(file.size);
      return {id, duplicate:true, album:existing.album};
    }
  }
  let chunk = resume ? pending.chunk : location.hostname === '127.0.0.1' ? maxChunk : mib;
  for (let offset = resume ? pending.offset : 0; offset < file.size;) {
    const end = Math.min(offset + chunk, file.size);
    const block = file.slice(offset, end);
    const last = end === file.size ? 1 : 0;
    const query = new URLSearchParams({name:file.name, offset, last, total:file.size, album});
    if (crypto.subtle) {
      const hash = await crypto.subtle.digest('SHA-256', await block.arrayBuffer());
      query.set('sha256', hex(new Uint8Array(hash)));
    }
    const started = performance.now();
    for (let attempt = 0; ; attempt++) {
      try {
        const result = await sendChunk(`/upload/${key}?${query}`, block, loaded => update(offset + loaded));
        update(end);
        if (last) return result;
        if (result.offset !== end) throw new Error('分块未确认，请重试');
        break;
      } catch (error) {
        if (!(error instanceof TypeError)) throw error;
        if (attempt === 2) {
          interrupted.set(file, {album, key, offset, chunk, time:Date.now()});
          throw error;
        }
        update(offset, `网络波动，重试 ${attempt + 1}/2`);
        await new Promise(resolve => setTimeout(resolve, 1000 * (attempt + 1)));
      }
    }
    const elapsed = performance.now() - started;
    if (elapsed > 12000) chunk = Math.max(mib / 2, chunk / 2);
    if (elapsed < 2500) chunk = Math.min(maxChunk, chunk * 2);
    offset = end;
  }
}

async function uploadBatch(files, album) {
  if (!files.length) return;
  const concurrency = Math.min(files.length, Number(parallelism.value) || 20, 32);
  const maxChunk = Math.min(8, Math.floor(48 / concurrency)) * 1024 ** 2;
  const controls = ['add', 'emptyUpload', 'exit', 'album', 'create', 'remove', 'refresh', 'choose', 'move', 'trash', 'parallelism'];
  for (const id of controls) $(id).disabled = true;
  $('retry').hidden = true;
  $('retry').onclick = null;
  $('progress').hidden = false;
  const errors = [], failed = [];
  const total = files.reduce((n, file) => n + file.size, 0);
  const started = performance.now();
  const queue = files.values();
  let bytes = 0, added = 0, duplicates = 0;
  function report(message = '') {
    const speed = bytes / Math.max(.1, (performance.now() - started) / 1000);
    const ratio = total ? bytes / total : 0;
    const done = added + duplicates + failed.length;
    const label = message || (ratio === 1 ? '正在确认原件' : '上传中，请勿关闭页面');
    const rate = speed < 1048576 ? `${Math.round(speed/1024)} KiB/s` : `${(speed/1048576).toFixed(1)} MiB/s`;
    $('progress').value = ratio;
    $('status').textContent = `${label} · 并发上限 ${concurrency} · 已处理 ${done}/${files.length} · ${Math.floor(100*ratio)}% · ${rate}`;
  }
  async function worker() {
    for (const file of queue) {
      if ($('home').hidden) break;
      let sent = 0;
      try {
        const result = await uploadFile(file, album, maxChunk, (value, message) => {
          bytes += value - sent;
          sent = value;
          report(message);
        });
        if (result.duplicate) {
          duplicates++;
          if (result.album !== album) errors.push(`${file.name} 已在其他相册，未重复保存`);
        } else added++;
      } catch (error) {
        errors.push(`${file.name}：${error.message}`);
        failed.push(file);
      }
    }
  }
  try {
    report();
    await Promise.all(Array.from({length: concurrency}, worker));
    $('status').textContent = [`新增 ${added} 项，跳过 ${duplicates} 项重复，失败 ${failed.length} 项`, ...errors].join('\n');
    if (failed.length) {
      $('retry').hidden = false;
      $('retry').onclick = () => uploadBatch(failed, album);
    }
    if (!$('home').hidden) await refresh();
  } catch (error) {
    $('status').textContent += `\n刷新失败：${error.message}`;
  } finally {
    $('progress').hidden = true;
    for (const id of controls) $(id).disabled = false;
    updateSelection();
  }
}
