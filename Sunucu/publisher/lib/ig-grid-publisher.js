// ============================================================================
// GLOBAL KAPAK MOBİLYA — INSTAGRAM 3'LÜ GRID EŞ ZAMANLI YAYINCI
// ----------------------------------------------------------------------------
// Koleksiyonun 3 gönderisi (POST03 Reels, POST02 Carousel, POST01 Reels) AYNI ANDA
// yayınlanır. Profil ızgarasının soldan sağa [POST01 | POST02 | POST03] görünmesi
// için media_publish sırası kesinlikle POST03 → POST02 → POST01 olmalıdır.
//
// Akış:
//   1) 3 medya konteyneri PARALEL oluşturulur (Reels transcoding paralel ilerler)
//   2) Tüm konteynerler FINISHED olana kadar paralel beklenir
//   3) media_publish birkaç saniye arayla SIRAYLA çağrılır (03 → 02 → 01)
// Bağımlılıksız (yalnızca fetch); hem Vercel cron'u hem VPS worker'ı kullanır.
// ============================================================================

const GRAPH = 'https://graph.facebook.com/v21.0';

/** Instagram profil ızgarasında soldan sağa doğru görünüm için yayın sırası */
export const GRID_PUBLISH_ORDER = ['post03', 'post02', 'post01'];

/** Kuyruk satırından gönderi anahtarını (post01/post02/post03) çıkarır. */
export function resolveGridPostKey(task = {}) {
  const fromMedia = String(task.media_url || '').match(/^auto_render_3post:[^:]+:(post0[123])$/i);
  if (fromMedia) return fromMedia[1].toLowerCase();
  const fromIdem = String(task.idempotency_key || '').match(/_3grid_(post0[123])_/i);
  if (fromIdem) return fromIdem[1].toLowerCase();
  const slot = String(task.slot_label || '').toUpperCase();
  if (/POST03|_IG_1_MO/.test(slot)) return 'post03';
  if (/POST02|_IG_2_GA/.test(slot)) return 'post02';
  if (/POST01|_IG_3_BER/.test(slot)) return 'post01';
  return null;
}

export function isInstagramGridTask(task = {}) {
  return String(task.platform || 'instagram') === 'instagram' &&
    (/_3grid_/i.test(String(task.idempotency_key || '')) || /_IG_GRID_/i.test(String(task.slot_label || '')));
}

async function graphFetch(url, options = {}, timeoutMs = 30000) {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    const res = await fetch(url, { ...options, signal: ctrl.signal });
    const txt = await res.text().catch(() => '');
    let data = null;
    try { data = txt ? JSON.parse(txt) : {}; } catch { data = { _raw: txt }; }
    return { ok: res.ok, status: res.status, data };
  } finally {
    clearTimeout(timer);
  }
}

function errMsg(r, fallback) {
  return r?.data?.error?.message || r?.data?._raw || `${fallback} (HTTP ${r?.status})`;
}

function splitCover(mediaUrl) {
  let url = String(mediaUrl || '').trim();
  let cover = '';
  if (url.includes('#cover=')) {
    const [v, c] = url.split('#cover=');
    url = v;
    try { cover = decodeURIComponent(c || ''); } catch { cover = c || ''; }
  }
  return { url, cover };
}

async function createContainer(post, { igUserId, igAccessToken }) {
  const fullCaption = [post.caption, post.hashtags].filter(Boolean).join('\n\n');
  const type = String(post.contentType || '').toUpperCase();

  if (type === 'CAROUSEL' || String(post.mediaUrl || '').trim().startsWith('[')) {
    let items = [];
    try { items = JSON.parse(post.mediaUrl); } catch { items = String(post.mediaUrl || '').split(',').map(s => s.trim()).filter(Boolean); }
    if (!Array.isArray(items) || items.length < 2) throw new Error('Carousel için en az 2 görsel gerekli.');
    const childIds = await Promise.all(items.slice(0, 10).map(async (imageUrl, i) => {
      const p = new URLSearchParams({ access_token: igAccessToken, is_carousel_item: 'true', image_url: imageUrl });
      const r = await graphFetch(`${GRAPH}/${igUserId}/media`, { method: 'POST', body: p });
      if (!r.ok || !r.data?.id) throw new Error(`Carousel slayt ${i + 1}: ${errMsg(r, 'konteyner hatası')}`);
      return r.data.id;
    }));
    const cp = new URLSearchParams({
      access_token: igAccessToken,
      media_type: 'CAROUSEL',
      children: childIds.join(','),
      caption: fullCaption
    });
    const cr = await graphFetch(`${GRAPH}/${igUserId}/media`, { method: 'POST', body: cp });
    if (!cr.ok || !cr.data?.id) throw new Error(`Carousel ana konteyner: ${errMsg(cr, 'hata')}`);
    return { creationId: cr.data.id, isVideo: false };
  }

  const { url, cover } = splitCover(post.mediaUrl);
  const cp = new URLSearchParams({ access_token: igAccessToken });
  if (type === 'REELS' || /\.(mp4|mov)(\?|$)/i.test(url)) {
    cp.set('media_type', 'REELS');
    cp.set('video_url', url);
    if (cover && /^https:\/\//i.test(cover)) cp.set('cover_url', cover);
    cp.set('share_to_feed', 'true');
  } else {
    cp.set('image_url', url);
  }
  cp.set('caption', fullCaption);
  const cr = await graphFetch(`${GRAPH}/${igUserId}/media`, { method: 'POST', body: cp });
  if (!cr.ok || !cr.data?.id) throw new Error(`${type || 'Medya'} konteyner: ${errMsg(cr, 'hata')}`);
  return { creationId: cr.data.id, isVideo: cp.get('media_type') === 'REELS' };
}

async function waitFinished(creationId, igAccessToken, isVideo, deadlineMs) {
  const interval = isVideo ? 4000 : 2000;
  while (Date.now() < deadlineMs) {
    await new Promise(r => setTimeout(r, interval));
    const st = await graphFetch(`${GRAPH}/${creationId}?fields=status_code,status`, {
      headers: { Authorization: `Bearer ${igAccessToken}` }
    }, 15000).catch(() => null);
    const code = st?.data?.status_code;
    if (code === 'FINISHED') return true;
    if (code === 'ERROR' || code === 'EXPIRED') {
      throw new Error(`Instagram medya işleme hatası (${code}): ${st?.data?.status || ''}`);
    }
  }
  throw new Error('Instagram medya işleme zaman aşımı.');
}

/**
 * posts: [{ key:'post01'|'post02'|'post03', contentType, mediaUrl, caption, hashtags }]
 * Dönüş: { ok, results: { post03: {ok, postId, permalink, error}, ... }, publishedCount }
 */
export async function publishInstagramGridSimultaneously({
  posts = [],
  igUserId,
  igAccessToken,
  log = () => {},
  processingTimeoutMs = 240000,
  publishGapMs = 3000
} = {}) {
  if (!igUserId || !igAccessToken) throw new Error('Instagram kullanıcı ID veya erişim tokenı eksik.');
  const byKey = new Map(posts.map(p => [p.key, p]));
  const ordered = GRID_PUBLISH_ORDER.map(k => byKey.get(k)).filter(Boolean);
  if (ordered.length !== 3) throw new Error(`3'lü grid için 3 gönderi gerekli (bulunan: ${ordered.length}).`);

  const results = {};

  // 1) Konteynerleri paralel oluştur
  log(`[IG Grid] 3 konteyner paralel oluşturuluyor (${GRID_PUBLISH_ORDER.join(' → ')})...`);
  const containers = await Promise.allSettled(ordered.map(p => createContainer(p, { igUserId, igAccessToken })));
  const failedCreate = containers.findIndex(c => c.status === 'rejected');
  if (failedCreate >= 0) {
    const reason = containers[failedCreate].reason?.message || 'Konteyner oluşturulamadı';
    for (const p of ordered) results[p.key] = { ok: false, error: `Grid iptal (yayın yapılmadı): ${ordered[failedCreate].key} → ${reason}` };
    return { ok: false, results, publishedCount: 0 };
  }

  // 2) Hepsinin FINISHED olmasını paralel bekle
  const deadline = Date.now() + processingTimeoutMs;
  const waits = await Promise.allSettled(containers.map(c =>
    waitFinished(c.value.creationId, igAccessToken, c.value.isVideo, deadline)
  ));
  const failedWait = waits.findIndex(w => w.status === 'rejected');
  if (failedWait >= 0) {
    const reason = waits[failedWait].reason?.message || 'Medya işlenemedi';
    for (const p of ordered) results[p.key] = { ok: false, error: `Grid iptal (yayın yapılmadı): ${ordered[failedWait].key} → ${reason}` };
    return { ok: false, results, publishedCount: 0 };
  }
  log('[IG Grid] 3 konteyner hazır (FINISHED). Sıralı yayın başlıyor...');

  // 3) Sıralı media_publish: POST03 → POST02 → POST01
  let publishedCount = 0;
  for (let i = 0; i < ordered.length; i++) {
    const p = ordered[i];
    if (i > 0) await new Promise(r => setTimeout(r, publishGapMs));
    const pp = new URLSearchParams({ creation_id: containers[i].value.creationId, access_token: igAccessToken });
    const pr = await graphFetch(`${GRAPH}/${igUserId}/media_publish`, { method: 'POST', body: pp });
    if (!pr.ok || !pr.data?.id) {
      const error = errMsg(pr, 'media_publish hatası');
      results[p.key] = { ok: false, error };
      for (const rest of ordered.slice(i + 1)) {
        results[rest.key] = { ok: false, error: `Önceki gönderi (${p.key}) yayınlanamadığı için grid sırası korunarak durduruldu.` };
      }
      return { ok: false, results, publishedCount };
    }
    const meta = await graphFetch(`${GRAPH}/${pr.data.id}?fields=permalink,timestamp`, {
      headers: { Authorization: `Bearer ${igAccessToken}` }
    }, 15000).catch(() => null);
    results[p.key] = {
      ok: true,
      postId: String(pr.data.id),
      permalink: meta?.data?.permalink || null,
      publishedAt: meta?.data?.timestamp || new Date().toISOString(),
      raw: pr.data
    };
    publishedCount++;
    log(`[IG Grid] ${p.key} yayınlandı: ${pr.data.id}`);
  }

  return { ok: true, results, publishedCount };
}

export default { GRID_PUBLISH_ORDER, resolveGridPostKey, isInstagramGridTask, publishInstagramGridSimultaneously };
