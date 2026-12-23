// ============================================================================
// GLOBAL KAPAK MOBİLYA / NOVA FURNITURE (@thenovafurniture)
// Instagram Autonomous Scheduler & Direct Graph API Publisher (Vercel Cron / API)
// Endpoint: https://erp.globalkapakmobilya.com/api/instagram-cron
// ============================================================================
// AKIŞ:
//  1. Zamanı gelmiş (`status = pending` & `scheduled_for <= now`) Instagram görevi
//     varsa `module2_render_cache` + Cloudflare R2 (`cdn.globalkapakmobilya.com`)
//     üzerinden doğrudan Meta Instagram Graph API v21.0'a yayınlar.
//  2. Koleksiyonun 3'lü gridindeki (1. MO Reels -> 2. GA Carousel -> 3. BER Reels)
//     son gönderi tamamlandığında ürünü/koleksiyonu `published` (Yayınlandı)
//     etiketiyle işaretler. Katalogdaki tüm öğeler `published` olduğunda kuyruk
//     otomatik durdurulur ve 6 saatte bir yeni ürün kontrolü yapar.
//  3. Kuyrukta bekleyen başka görev kalmadıysa bir sonraki `unpublished`
//     (Yayınlanmamış) koleksiyonu/ürünü 3'lü grid olarak sıraya alır.
// ============================================================================

import {
  scanAndReplyInstagramComments,
  scanAndReplyInstagramDms,
  ensureInstagramAppSubscribed
} from '../Module 2/Instagram/bot-engine.js';
import GeminiBananaEngine from '../Module 2/gemini-banana-engine.js';
import {
  fetchShowcaseVisibilityState,
  pickNextUnpublishedCatalogItem,
  markCatalogItemPublished,
  getNormalizedPostingSlots,
  syncSocialPublishRegistry,
  resolveInstagramAccountProfile
} from './_lib/social-publish-registry.js';
import {
  isInstagramGridTask,
  resolveGridPostKey,
  publishInstagramGridSimultaneously
} from '../Sunucu/publisher/lib/ig-grid-publisher.js';
import {
  ensureDailyInstagramStoriesQueued
} from './_lib/instagram-story-rotator.js';
import { captureSentryException } from './_lib/observability.js';

const SUPABASE_URL = (process.env.SUPABASE_URL || 'https://vrfujrpsjzqjthaqdalx.supabase.co').replace(/\/+$/, '');
const DEFAULT_MEDIA_FALLBACK = 'https://cdn.globalkapakmobilya.com/products/bahar-portmanto-ymz9.png';

function sanitizeNovaSocialText(str = '') {
  return String(str || '')
    .replace(/https?:\/\/(?:www\.)?(?:globalkapakmobilya\.com|globalmobilyaweb\.vercel\.app)[^\s)>\]]*/gi, '@thenovafurniture')
    .replace(/https?:\/\/wa\.me\/905050151035/gi, 'https://wa.me/905051520594')
    .replace(/(?:\+?90|0)\s*\(?505\)?\s*015\s*10\s*35/g, '0 505 152 05 94')
    .replace(/905050151035/g, '905051520594')
    .replace(/\bglobal\s+kapak(?:\s+ve)?(?:\s+mobilya)?\b/gi, 'NOVA FURNITURE')
    .replace(/#globalkapak[a-zçğıöşü0-9_]*/gi, '')
    .replace(/\s{3,}/g, '  ')
    .trim();
}

function getSupabaseKey() {
  return (process.env.SUPABASE_SERVICE_ROLE_KEY || process.env.SUPABASE_KEY || process.env.SUPABASE_ANON_KEY || '').trim();
}

async function sbRequest(path, options = {}) {
  const key = getSupabaseKey();
  const res = await fetch(`${SUPABASE_URL}${path}`, {
    ...options,
    headers: {
      apikey: key,
      Authorization: `Bearer ${key}`,
      'Content-Type': 'application/json',
      ...(options.headers || {})
    }
  });
  const txt = await res.text().catch(() => '');
  let data = null;
  try { data = txt ? JSON.parse(txt) : null; } catch { data = txt; }
  return { ok: res.ok, status: res.status, data };
}

async function fetchProductsCatalog() {
  const res = await sbRequest('/rest/v1/products?select=*&order=created_at.desc');
  return res.ok && Array.isArray(res.data) ? res.data : [];
}

async function saveInstaState(state, stateKey = 'insta_bot_state') {
  await sbRequest('/rest/v1/site_settings', {
    method: 'POST',
    headers: { Prefer: 'resolution=merge-duplicates,return=minimal' },
    body: JSON.stringify({
      key: stateKey,
      data: state,
      updated_at: new Date().toISOString()
    })
  }).catch(() => {});
}

async function resolveCached3PostMedia(slug, postKey) {
  const res = await sbRequest('/rest/v1/site_settings?key=eq.module2_render_cache&select=data&limit=1');
  const cache = (res.ok && Array.isArray(res.data) && res.data[0]?.data) ? res.data[0].data : {};
  const matchingKey = Object.keys(cache)
    .filter(k => k.startsWith(`${slug}:three_post_v3:`))
    .sort((a, b) => String(cache[b]?.created_at || '').localeCompare(String(cache[a]?.created_at || '')))[0];
  if (!matchingKey) return null;
  const campaign = cache[matchingKey];
  return {
    campaign,
    post: campaign?.[postKey] || null
  };
}

async function enqueueRenderRequest(slug, reason = 'auto_cron_queue') {
  try {
    const reqRes = await sbRequest('/rest/v1/site_settings?key=eq.module2_render_requests&select=data&limit=1');
    const store = (reqRes.ok && Array.isArray(reqRes.data) && reqRes.data[0]?.data) || { pending_slugs: [] };
    const list = Array.isArray(store.pending_slugs) ? store.pending_slugs.filter(x => x && x.slug !== slug) : [];
    list.unshift({ slug, reason, requested_at: new Date().toISOString() });
    await sbRequest('/rest/v1/site_settings', {
      method: 'POST',
      headers: { Prefer: 'resolution=merge-duplicates,return=minimal' },
      body: JSON.stringify({
        key: 'module2_render_requests',
        data: { pending_slugs: list.slice(0, 30), updated_at: new Date().toISOString() },
        updated_at: new Date().toISOString()
      })
    });
  } catch (_) {}
}

async function metaGraphFetch(url, options = {}) {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), 25000);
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

async function waitForIgContainerReady(creationId, igAccessToken, isVideo = false) {
  const maxAttempts = isVideo ? 16 : 6;
  const intervalMs = 2500;
  for (let i = 0; i < maxAttempts; i++) {
    await new Promise(r => setTimeout(r, intervalMs));
    const stRes = await metaGraphFetch(
      `https://graph.facebook.com/v21.0/${creationId}?fields=status_code,status`,
      { headers: { Authorization: `Bearer ${igAccessToken}` } }
    );
    const code = stRes.data?.status_code;
    if (code === 'FINISHED') return true;
    if (code === 'ERROR' || code === 'EXPIRED') {
      throw new Error(`Instagram medya işleme hatası (${code}): ${stRes.data?.status || JSON.stringify(stRes.data)}`);
    }
  }
  throw new Error('Instagram medya işleme zaman aşımı.');
}

async function publishInstagramQueueTask(task, { igUserId, igAccessToken }) {
  let { content_type, media_url, caption, hashtags, product_slug } = task;

  if (typeof media_url === 'string' && media_url.startsWith('auto_render_3post:')) {
    const [, targetSlug, postKey] = media_url.split(':');
    const slugToResolve = targetSlug || product_slug;
    const resolved = await resolveCached3PostMedia(slugToResolve, postKey || 'post02');
    if (!resolved?.post) {
      await enqueueRenderRequest(slugToResolve, 'due_task_waiting_render');
      const err = new Error(`Önbellekte hazır 3'lü kampanya bekleniyor (${slugToResolve}:${postKey}).`);
      err.code = 'RENDER_PENDING';
      throw err;
    }
    media_url = resolved.post.mediaUrlWithCover || resolved.post.mediaUrl || resolved.post.videoUrl;
    caption = resolved.post.caption || caption;
    hashtags = resolved.post.hashtags || hashtags;
  }

  caption = sanitizeNovaSocialText(caption || '');
  hashtags = sanitizeNovaSocialText(hashtags || '').replace(/\s{2,}/g, ' ').trim();
  const fullCaption = [caption, hashtags].filter(Boolean).join('\n\n');
  const isCarousel = String(content_type || '').toUpperCase() === 'CAROUSEL' ||
    (typeof media_url === 'string' && media_url.trim().startsWith('['));

  if (isCarousel) {
    let items = [];
    try {
      items = JSON.parse(media_url);
    } catch (_) {
      items = String(media_url || '').split(',').map(s => s.trim()).filter(Boolean);
    }
    if (!Array.isArray(items) || items.length < 2) {
      throw new Error('Carousel görevi için en az 2 geçerli görsel URL gerekli.');
    }

    const childIds = [];
    for (let i = 0; i < items.length; i++) {
      const p = new URLSearchParams();
      p.set('access_token', igAccessToken);
      p.set('is_carousel_item', 'true');
      p.set('image_url', items[i]);
      const r = await metaGraphFetch(`https://graph.facebook.com/v21.0/${igUserId}/media`, { method: 'POST', body: p });
      if (!r.ok || !r.data?.id) {
        throw new Error(`Meta Carousel öğe hatası (${i + 1}): ${r.data?.error?.message || r.status}`);
      }
      childIds.push(r.data.id);
    }

    const cp = new URLSearchParams();
    cp.set('access_token', igAccessToken);
    cp.set('media_type', 'CAROUSEL');
    cp.set('children', childIds.join(','));
    cp.set('caption', fullCaption);
    const cr = await metaGraphFetch(`https://graph.facebook.com/v21.0/${igUserId}/media`, { method: 'POST', body: cp });
    if (!cr.ok || !cr.data?.id) {
      throw new Error(`Meta Carousel container hatası: ${cr.data?.error?.message || cr.status}`);
    }

    await waitForIgContainerReady(cr.data.id, igAccessToken, false);

    const pp = new URLSearchParams({ creation_id: cr.data.id, access_token: igAccessToken });
    const pr = await metaGraphFetch(`https://graph.facebook.com/v21.0/${igUserId}/media_publish`, { method: 'POST', body: pp });
    if (!pr.ok || !pr.data?.id) {
      throw new Error(`Meta Carousel publish hatası: ${pr.data?.error?.message || pr.status}`);
    }
    return { platformPostId: pr.data.id, rawResponse: pr.data };
  }

  let cleanMediaUrl = String(media_url || '').trim();
  let coverUrl = '';
  if (cleanMediaUrl.includes('#cover=')) {
    const [vPart, cPart] = cleanMediaUrl.split('#cover=');
    cleanMediaUrl = vPart;
    try { coverUrl = decodeURIComponent(cPart || ''); } catch (_) { coverUrl = cPart || ''; }
  }

  const cType = String(content_type || 'POST').toUpperCase();
  const isVideo = cType === 'REELS' || /\.(mp4|mov)(\?.*)?$/i.test(cleanMediaUrl);
  const cp = new URLSearchParams();
  cp.set('access_token', igAccessToken);

  if (cType === 'REELS') {
    cp.set('media_type', 'REELS');
    cp.set('video_url', cleanMediaUrl);
    if (coverUrl && /^https:\/\//i.test(coverUrl)) cp.set('cover_url', coverUrl);
    cp.set('share_to_feed', 'true');
    cp.set('caption', fullCaption);
  } else if (cType === 'STORIES') {
    cp.set('media_type', 'STORIES');
    if (isVideo) cp.set('video_url', cleanMediaUrl);
    else cp.set('image_url', cleanMediaUrl);
  } else {
    cp.set('image_url', cleanMediaUrl);
    cp.set('caption', fullCaption);
  }

  const cr = await metaGraphFetch(`https://graph.facebook.com/v21.0/${igUserId}/media`, { method: 'POST', body: cp });
  if (!cr.ok || !cr.data?.id) {
    throw new Error(`Meta Container hatası (${cType}): ${cr.data?.error?.message || cr.status}`);
  }

  await waitForIgContainerReady(cr.data.id, igAccessToken, isVideo);

  const pp = new URLSearchParams({ creation_id: cr.data.id, access_token: igAccessToken });
  const pr = await metaGraphFetch(`https://graph.facebook.com/v21.0/${igUserId}/media_publish`, { method: 'POST', body: pp });
  if (!pr.ok || !pr.data?.id) {
    throw new Error(`Meta Publish hatası (${cType}): ${pr.data?.error?.message || pr.status}`);
  }
  return { platformPostId: pr.data.id, rawResponse: pr.data };
}

function getIstanbulParts(now = new Date()) {
  const formatter = new Intl.DateTimeFormat('en-GB', {
    timeZone: 'Europe/Istanbul',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false
  });
  const parts = formatter.formatToParts(now);
  const g = t => (parts.find(p => p.type === t) || {}).value || '00';
  const todayStr = `${g('year')}-${g('month')}-${g('day')}`;
  const currentHHMM = `${g('hour')}:${g('minute')}`;
  return { todayStr, currentHHMM };
}

export default async function handler(req, res) {
  res.setHeader('Access-Control-Allow-Origin', '*');
  res.setHeader('Access-Control-Allow-Methods', 'GET, POST, OPTIONS');
  res.setHeader('Access-Control-Allow-Headers', 'Content-Type, Authorization');

  if (req.method === 'OPTIONS') return res.status(200).end();

  try {
    // Çift Instagram hesabı yönlendirmesi: ?account=mobilya (varsayılan) | ?account=kapak
    const accountProfile = String(req.query?.account || 'mobilya').toLowerCase() === 'kapak' ? 'kapak' : 'mobilya';
    const stateKey = accountProfile === 'kapak' ? 'insta_kapak_bot_state' : 'insta_bot_state';

    const stateRes = await sbRequest(`/rest/v1/site_settings?key=eq.${stateKey}&select=data`);
    const state = (stateRes.ok && Array.isArray(stateRes.data) && stateRes.data[0]?.data) || { config: {}, scheduled_posts: [], conversations: [] };
    const config = state.config || {};

    const igUserId = accountProfile === 'kapak'
      ? (config.ig_user_id || process.env.META_IG_KAPAK_USER_ID || '')
      : (config.ig_user_id || process.env.META_IG_USER_ID || process.env.IG_USER_ID || '');
    const igAccessToken = accountProfile === 'kapak'
      ? (process.env.META_IG_KAPAK_ACCESS_TOKEN || config.access_token || config.ig_access_token || '')
      : (process.env.META_IG_ACCESS_TOKEN || process.env.IG_ACCESS_TOKEN || config.access_token || config.ig_access_token || '');

    // Yorum & DM tarama alt işlemi
    if (req.query && (req.query.action === 'scan_comments' || req.query.action === 'scan_dms')) {
      if (!igAccessToken || !igUserId) {
        return res.status(400).json({ ok: false, account_profile: accountProfile, error: `Meta Instagram (${accountProfile}) tokenı veya kullanıcı ID eksik.` });
      }
      const catalog = await fetchProductsCatalog();
      await ensureInstagramAppSubscribed({ igUserId, accessToken: igAccessToken });
      const commentResults = await scanAndReplyInstagramComments({ igUserId, accessToken: igAccessToken, config, productsCatalog: catalog });
      const dmResults = await scanAndReplyInstagramDms({ igUserId, accessToken: igAccessToken, config, productsCatalog: catalog });
      return res.status(200).json({ ok: true, account_profile: accountProfile, commentResults, dmResults });
    }

    const nowIso = new Date().toISOString();
    const { todayStr, currentHHMM } = getIstanbulParts();

    // ── ADIM 0: GÜNLÜK 2 STORY ROTASYONU (YAYINLANMIŞ REELS'LERDEN SİSTEMLİ SEÇİM) ──
    const storySync = await ensureDailyInstagramStoriesQueued({
      accountProfile,
      config,
      todayStr,
      currentHHMM
    }).catch(err => ({ ok: false, error: err.message }));

    // ── ADIM 1: ZAMANI GELMİŞ KUYRUK GÖREVİNİ DOĞRUDAN INSTAGRAM'A YAYINLA ──
    const dueRes = await sbRequest(
      `/rest/v1/social_publish_queue?platform=eq.instagram&status=eq.pending&scheduled_for=lte.${encodeURIComponent(nowIso)}&order=scheduled_for.asc&limit=20`
    );
    const dueCandidates = (dueRes.ok && Array.isArray(dueRes.data) ? dueRes.data : [])
      .filter(t => resolveInstagramAccountProfile(t) === accountProfile);

    if (dueCandidates.length > 0 && (!igUserId || !igAccessToken)) {
      return res.status(200).json({
        ok: true,
        queued_task_waiting: dueCandidates[0].id,
        warning: 'META_IG_USER_ID veya META_IG_ACCESS_TOKEN eksik; görev bekliyor.'
      });
    }

    const visibilityState = dueCandidates.length > 0
      ? await fetchShowcaseVisibilityState().catch(() => null)
      : null;
    const hiddenSlugs = visibilityState?.hiddenSlugs || new Set();
    const seenDeferredGridSlugs = new Set();
    const seenHiddenSlugsCancelled = new Set();
    let deferredRenderInfo = null;

    for (const dueTask of dueCandidates) {
      const targetSlug = (typeof dueTask.media_url === 'string' && dueTask.media_url.startsWith('auto_render_3post:'))
        ? dueTask.media_url.split(':')[1]
        : dueTask.product_slug;

      if (targetSlug && hiddenSlugs.has(targetSlug)) {
        if (!seenHiddenSlugsCancelled.has(targetSlug)) {
          seenHiddenSlugsCancelled.add(targetSlug);
          await sbRequest(`/rest/v1/social_publish_queue?platform=eq.instagram&product_slug=eq.${encodeURIComponent(targetSlug)}&status=eq.pending`, {
            method: 'PATCH',
            headers: { Prefer: 'return=minimal' },
            body: JSON.stringify({
              status: 'cancelled',
              error_message: 'Ürün/koleksiyon vitrinden kaldırıldığı için yayın iptal edildi.',
              updated_at: new Date().toISOString()
            })
          }).catch(() => {});
        }
        continue;
      }

      // ── 3'LÜ GRID KOLEKSİYON: ÜÇ GÖNDERİYİ AYNI ANDA (POST03 → POST02 → POST01) YAYINLA ──
      if (isInstagramGridTask(dueTask) && dueTask.product_slug) {
        if (seenDeferredGridSlugs.has(dueTask.product_slug)) continue;

        const gridRes = await sbRequest(
          `/rest/v1/social_publish_queue?platform=eq.instagram&product_slug=eq.${encodeURIComponent(dueTask.product_slug)}&status=eq.pending&scheduled_for=lte.${encodeURIComponent(nowIso)}&limit=6`
        );
        const gridRows = (gridRes.ok && Array.isArray(gridRes.data) ? gridRes.data : []).filter(isInstagramGridTask);
        const byPostKey = new Map();
        for (const row of gridRows) {
          const pk = resolveGridPostKey(row);
          if (pk && !byPostKey.has(pk)) byPostKey.set(pk, row);
        }

        if (byPostKey.size === 3) {
          const orderedRows = ['post03', 'post02', 'post01'].map(k => byPostKey.get(k));
          const resolvedPosts = [];
          let gridNeedsRender = false;
          for (const r of orderedRows) {
            const pk = resolveGridPostKey(r);
            let mUrl = r.media_url;
            let cap = r.caption;
            let tags = r.hashtags;
            if (typeof mUrl === 'string' && mUrl.startsWith('auto_render_3post:')) {
              const cached = await resolveCached3PostMedia(dueTask.product_slug, pk);
              if (!cached?.post) {
                seenDeferredGridSlugs.add(dueTask.product_slug);
                await enqueueRenderRequest(dueTask.product_slug, 'due_grid_waiting_render');
                if (!deferredRenderInfo) {
                  deferredRenderInfo = {
                    product_slug: dueTask.product_slug,
                    message: `3'lü grid render çıktısı bekleniyor (${dueTask.product_slug}:${pk}).`
                  };
                }
                gridNeedsRender = true;
                break;
              }
              mUrl = cached.post.mediaUrlWithCover || cached.post.mediaUrl || cached.post.videoUrl;
              cap = sanitizeNovaSocialText(cached.post.caption || cap || '');
              tags = sanitizeNovaSocialText(cached.post.hashtags || tags || '').replace(/\s{2,}/g, ' ').trim();
            } else {
              cap = sanitizeNovaSocialText(cap || '');
              tags = sanitizeNovaSocialText(tags || '').replace(/\s{2,}/g, ' ').trim();
            }
            resolvedPosts.push({ key: pk, row: r, contentType: r.content_type, mediaUrl: mUrl, caption: cap, hashtags: tags });
          }

          // Hazır olmayan grid sıradaki Story veya hazır gönderileri bloke etmesin
          if (gridNeedsRender) continue;

          const lockIds = orderedRows.map(r => r.id).join(',');
          const lockAll = await sbRequest(`/rest/v1/social_publish_queue?id=in.(${lockIds})&status=eq.pending`, {
            method: 'PATCH',
            headers: { Prefer: 'return=representation' },
            body: JSON.stringify({ status: 'processing', updated_at: nowIso })
          });
          if (!lockAll.ok || !Array.isArray(lockAll.data) || lockAll.data.length < 3) {
            // Kısmi kilitlendiyse kilidi geri bırak
            await sbRequest(`/rest/v1/social_publish_queue?id=in.(${lockIds})&status=eq.processing`, {
              method: 'PATCH',
              headers: { Prefer: 'return=minimal' },
              body: JSON.stringify({ status: 'pending', updated_at: new Date().toISOString() })
            }).catch(() => {});
            return res.status(200).json({ ok: true, skipped: true, reason: 'GRID_LOCK_CONTENTION', product_slug: dueTask.product_slug });
          }

          const gridOut = await publishInstagramGridSimultaneously({
            posts: resolvedPosts,
            igUserId,
            igAccessToken,
            processingTimeoutMs: 42000,
            publishGapMs: 2500
          });

          const doneIso = new Date().toISOString();
          if (!Array.isArray(state.scheduled_posts)) state.scheduled_posts = [];

          for (const item of resolvedPosts) {
            const rOut = gridOut.results?.[item.key] || {};
            if (rOut.ok) {
              await sbRequest(`/rest/v1/social_publish_queue?id=eq.${item.row.id}`, {
                method: 'PATCH',
                headers: { Prefer: 'return=minimal' },
                body: JSON.stringify({
                  status: 'published',
                  media_url: item.mediaUrl,
                  caption: item.caption || item.row.caption || null,
                  hashtags: item.hashtags || item.row.hashtags || null,
                  platform_post_id: String(rOut.postId),
                  platform_response: rOut.raw || {},
                  published_at: rOut.publishedAt || doneIso,
                  updated_at: doneIso
                })
              });
              state.scheduled_posts.unshift({
                queue_task_id: item.row.id,
                queue_idempotency_key: item.row.idempotency_key,
                media_type: item.contentType,
                slot_type: item.row.slot_label,
                title: item.row.product_slug,
                product_slug: item.row.product_slug,
                caption: item.caption,
                hashtags: item.hashtags,
                media_url: item.mediaUrl,
                scheduled_for: item.row.scheduled_for,
                status: 'published',
                platform_post_id: String(rOut.postId),
                published_at: rOut.publishedAt || doneIso
              });
            } else {
              // Hiçbiri yayınlanmadan işlem zaman aşımına uğradıysa VPS worker'ın tamamlaması için 'pending'e döndür
              const isTimeoutOnly = gridOut.publishedCount === 0 && /zaman aşımı/i.test(String(rOut.error || ''));
              await sbRequest(`/rest/v1/social_publish_queue?id=eq.${item.row.id}`, {
                method: 'PATCH',
                headers: { Prefer: 'return=minimal' },
                body: JSON.stringify({
                  status: isTimeoutOnly ? 'pending' : 'failed',
                  error_message: rOut.error || 'Grid yayın hatası',
                  updated_at: doneIso
                })
              }).catch(() => {});
            }
          }

          if (gridOut.ok) {
            state.scheduled_posts = state.scheduled_posts.slice(0, 80);
            await saveInstaState(state, stateKey);
            const marked = await markCatalogItemPublished(dueTask.product_slug, {
              platform: 'instagram',
              queueTaskId: dueTask.id
            });
            return res.status(200).json({
              ok: true,
              published_grid: true,
              simultaneous: true,
              product_slug: dueTask.product_slug,
              results: gridOut.results,
              registry_summary: marked?.summary || null
            });
          }

          return res.status(gridOut.publishedCount === 0 ? 200 : 500).json({
            ok: gridOut.publishedCount === 0,
            deferred_to_worker: gridOut.publishedCount === 0,
            product_slug: dueTask.product_slug,
            results: gridOut.results
          });
        }
      }

      // Görevi processing durumuna al (mükerrer çalışmayı önle)
      const lockRes = await sbRequest(`/rest/v1/social_publish_queue?id=eq.${dueTask.id}&status=eq.pending`, {
        method: 'PATCH',
        headers: { Prefer: 'return=representation' },
        body: JSON.stringify({ status: 'processing', updated_at: nowIso })
      });
      if (!lockRes.ok || !Array.isArray(lockRes.data) || lockRes.data.length === 0) {
        continue;
      }

      try {
        const pubResult = await publishInstagramQueueTask(dueTask, { igUserId, igAccessToken });
        const doneIso = new Date().toISOString();

        await sbRequest(`/rest/v1/social_publish_queue?id=eq.${dueTask.id}`, {
          method: 'PATCH',
          headers: { Prefer: 'return=minimal' },
          body: JSON.stringify({
            status: 'published',
            platform_post_id: String(pubResult.platformPostId),
            platform_response: pubResult.rawResponse || {},
            published_at: doneIso,
            updated_at: doneIso
          })
        });

        // Admin paneli scheduled_posts listesini güncelle
        if (!Array.isArray(state.scheduled_posts)) state.scheduled_posts = [];
        const panelMatch = state.scheduled_posts.find(p =>
          p.queue_task_id === dueTask.id || p.queue_idempotency_key === dueTask.idempotency_key
        );
        if (panelMatch) {
          panelMatch.status = 'published';
          panelMatch.platform_post_id = String(pubResult.platformPostId);
          panelMatch.published_at = doneIso;
        } else {
          state.scheduled_posts.unshift({
            queue_task_id: dueTask.id,
            queue_idempotency_key: dueTask.idempotency_key,
            media_type: dueTask.content_type,
            slot_type: dueTask.slot_label,
            title: dueTask.product_slug,
            product_slug: dueTask.product_slug,
            caption: dueTask.caption,
            hashtags: dueTask.hashtags,
            media_url: dueTask.media_url,
            scheduled_for: dueTask.scheduled_for,
            status: 'published',
            platform_post_id: String(pubResult.platformPostId),
            published_at: doneIso
          });
        }
        state.scheduled_posts = state.scheduled_posts.slice(0, 80);
        await saveInstaState(state, stateKey);

        // Story görevleri katalog yayın etiketini değiştirmez; yalnızca ana akış gönderileri sonrası kontrol et
        let registrySummary = null;
        if (String(dueTask.content_type || '').toUpperCase() !== 'STORIES' && dueTask.product_slug) {
          const remRes = await sbRequest(
            `/rest/v1/social_publish_queue?platform=eq.instagram&product_slug=eq.${encodeURIComponent(dueTask.product_slug)}&content_type=neq.STORIES&status=in.(pending,processing)&select=id&limit=1`
          );
          const hasRemainingForSlug = remRes.ok && Array.isArray(remRes.data) && remRes.data.length > 0;
          if (!hasRemainingForSlug) {
            const marked = await markCatalogItemPublished(dueTask.product_slug, {
              platform: 'instagram',
              queueTaskId: dueTask.id
            });
            registrySummary = marked?.summary || null;
          }
        }

        return res.status(200).json({
          ok: true,
          published: true,
          task_id: dueTask.id,
          product_slug: dueTask.product_slug,
          content_type: dueTask.content_type,
          slot_label: dueTask.slot_label,
          platform_post_id: pubResult.platformPostId,
          story_sync: storySync,
          registry_summary: registrySummary
        });
      } catch (pubErr) {
        if (pubErr.code === 'RENDER_PENDING') {
          await sbRequest(`/rest/v1/social_publish_queue?id=eq.${dueTask.id}`, {
            method: 'PATCH',
            headers: { Prefer: 'return=minimal' },
            body: JSON.stringify({
              status: 'pending',
              error_message: pubErr.message,
              updated_at: new Date().toISOString()
            })
          }).catch(() => {});
          if (!deferredRenderInfo) {
            deferredRenderInfo = {
              task_id: dueTask.id,
              product_slug: dueTask.product_slug,
              message: pubErr.message
            };
          }
          continue;
        }
        await sbRequest(`/rest/v1/social_publish_queue?id=eq.${dueTask.id}`, {
          method: 'PATCH',
          headers: { Prefer: 'return=minimal' },
          body: JSON.stringify({
            status: 'failed',
            error_message: pubErr.message,
            updated_at: new Date().toISOString()
          })
        }).catch(() => {});
        await captureSentryException(pubErr, { tags: { module: 'instagram-cron', product_slug: dueTask.product_slug } }).catch(() => {});
        return res.status(500).json({ ok: false, error: pubErr.message, task_id: dueTask.id });
      }
    }

    if (deferredRenderInfo) {
      return res.status(200).json({
        ok: true,
        deferred_for_render: true,
        ...deferredRenderInfo
      });
    }

    // ── ADIM 2: GELECEK SAATE PLANLANMIŞ ANA AKIŞ GÖREVİ VARSA YENİ EKLEME (STORY HARİÇ) ───
    const upcomingRes = await sbRequest(
      '/rest/v1/social_publish_queue?platform=eq.instagram&status=eq.pending&content_type=neq.STORIES&order=scheduled_for.asc&limit=15'
    );
    const upcomingTasks = (upcomingRes.ok && Array.isArray(upcomingRes.data) ? upcomingRes.data : [])
      .filter(t => resolveInstagramAccountProfile(t) === accountProfile);
    if (upcomingTasks.length > 0) {
      await syncSocialPublishRegistry({ forceCheck: false }).catch(() => {});
      return res.status(200).json({
        ok: true,
        skipped: true,
        account_profile: accountProfile,
        reason: 'WAITING_FOR_SCHEDULED_TIME',
        next_scheduled_for: upcomingTasks[0].scheduled_for,
        next_product_slug: upcomingTasks[0].product_slug,
        pending_count: upcomingTasks.length,
        story_sync: storySync
      });
    }

    // ── ADIM 3: KUYRUK BOŞSA SONRAKİ YAYINLANMAMIŞ ÖĞEYİ HESABA VE FORMATA GÖRE PLANLA ──
    const forceCheck = req.query && (req.query.force_check === '1' || req.query.force === '1');
    const selection = await pickNextUnpublishedCatalogItem({
      platform: 'instagram',
      accountProfile,
      forceCheck
    });
    if (selection.paused || !selection.item) {
      return res.status(200).json({
        ok: true,
        paused: true,
        account_profile: accountProfile,
        reason: selection.reason || 'ALL_PRODUCTS_PUBLISHED',
        message: `${accountProfile === 'kapak' ? 'Kapak' : 'Mobilya'} hesabı için tüm öğeler "Yayınlandı" etiketine sahip. Kuyruk otomatik durduruldu; yeni ürün kontrolü 6 saatlik döngüde devam ediyor.`,
        next_check_at: selection.next_check_at,
        auto_resume_interval_hours: selection.auto_resume_interval_hours,
        summary: selection.summary
      });
    }

    const defaultSlots = [
      { name: 'slot_mo',  time: '10:00', type: 'REELS',    enabled: true },
      { name: 'slot_ga',  time: '14:30', type: 'CAROUSEL', enabled: true },
      { name: 'slot_ber', time: '20:00', type: 'REELS',    enabled: true }
    ];
    const slots = getNormalizedPostingSlots(config, defaultSlots);
    const pickedSlug = selection.item.slug;
    const publishFormat = selection.item.publish_format || (selection.item.entity_type === 'collection' ? 'three_post_grid' : 'single_reel');
    const t0 = slots[0]?.time || '10:00';

    // Eğer günlük tek yayın saati bugün 15 dakikadan fazla geçtiyse otomatik olarak ertesi günün slotuna planla
    const [h0, m0] = t0.split(':').map(Number);
    const [ch, cm] = currentHHMM.split(':').map(Number);
    const passedToday = (ch * 60 + cm) > (h0 * 60 + m0 + 15);
    const targetDateStr = passedToday
      ? new Date(new Date(`${todayStr}T12:00:00+03:00`).getTime() + 86400000).toISOString().slice(0, 10)
      : todayStr;
    const simultaneousScheduledIso = new Date(`${targetDateStr}T${t0}:00+03:00`).toISOString();

    const cached3 = publishFormat === 'three_post_grid' ? await resolveCached3PostMedia(pickedSlug, 'post03') : null;

    if (accountProfile === 'mobilya' && publishFormat === 'three_post_grid') {
      const c = cached3?.campaign || {};
      const hasCached = Boolean(c.post01 && c.post02 && c.post03);
      const baseTitle = selection.item.title || c.title || pickedSlug;

      // 3 gönderinin tamamı AYNI SAATE planlanır; profil ızgarası için sıra POST03 → POST02 → POST01'dir.
      const tripletDefs = [
        {
          postKey: 'post03',
          contentType: 'REELS',
          slotLabel: `${t0}_IG_GRID_POST03`,
          post: c.post03 || null,
          fallbackCaption: `✨ ${baseTitle} — Tasarım Hikayesi & Mimari Çizgiler.\n\nDetaylı bilgi ve özel ölçü talepleriniz için WhatsApp hattımızdan ulaşabilirsiniz.`
        },
        {
          postKey: 'post02',
          contentType: 'CAROUSEL',
          slotLabel: `${t0}_IG_GRID_POST02`,
          post: c.post02 || null,
          fallbackCaption: `📐 ${baseTitle} — Teknik Modül & Ölçü Dağılımı.\n\nTüm modül detayları için görselleri kaydırın.`
        },
        {
          postKey: 'post01',
          contentType: 'REELS',
          slotLabel: `${t0}_IG_GRID_POST01`,
          post: c.post01 || null,
          fallbackCaption: `🏡 ${baseTitle} — Özel Ölçü & Koleksiyon Sunumu.\n\n📩 WhatsApp: 0 505 152 05 94 | @thenovafurniture`
        }
      ];

      if (!hasCached) {
        await enqueueRenderRequest(pickedSlug, 'auto_cron_queue');
      }

      const records = tripletDefs.map(td => ({
        platform: 'instagram',
        content_type: td.contentType,
        slot_label: td.slotLabel,
        product_slug: pickedSlug,
        media_url: (td.post && (td.post.mediaUrlWithCover || td.post.mediaUrl || td.post.videoUrl)) || `auto_render_3post:${pickedSlug}:${td.postKey}`,
        caption: sanitizeNovaSocialText((td.post && td.post.caption) || td.fallbackCaption),
        hashtags: sanitizeNovaSocialText((td.post && td.post.hashtags) || '#novafurniture #thenovafurniture #minimalistmobilya #icmimari').replace(/\s{2,}/g, ' ').trim(),
        target_link: null,
        status: 'pending',
        idempotency_key: `instagram_${pickedSlug}_3grid_${td.postKey}_${targetDateStr}`.toLowerCase(),
        scheduled_for: simultaneousScheduledIso
      }));

      const insRes = await sbRequest('/rest/v1/social_publish_queue?on_conflict=idempotency_key', {
        method: 'POST',
        headers: { Prefer: 'resolution=ignore-duplicates,return=representation' },
        body: JSON.stringify(records)
      });

      return res.status(200).json({
        ok: true,
        account_profile: accountProfile,
        publish_format: 'three_post_grid',
        simultaneous: true,
        queued_triplet: true,
        render_status: hasCached ? 'cached_ready' : 'auto_render_pending',
        product_slug: pickedSlug,
        inserted_count: Array.isArray(insRes.data) ? insRes.data.length : 0,
        scheduled_for: simultaneousScheduledIso
      });
    }

    // Bağımsız ürünler (mobilya) ve Membran Kapak modelleri (kapak) 3'lü grid'e ASLA sokulmaz;
    // tekli Reels şablonu (single_reel) tamamlanana kadar güvenle ayrıştırılarak bekletilir.
    return res.status(200).json({
      ok: true,
      skipped: true,
      account_profile: accountProfile,
      publish_format: 'single_reel',
      reason: 'SINGLE_REEL_TEMPLATE_PENDING_SPEC',
      product_slug: pickedSlug,
      entity_type: selection.item.entity_type,
      message: `"${selection.item.title || pickedSlug}" (${accountProfile}) tekli Reels (single_reel) formatına ayrıldı; 3'lü koleksiyon gridine sokulmadı.`
    });
  } catch (err) {
    console.error('Instagram Cron Hatası:', err);
    await captureSentryException(err, { tags: { module: 'instagram-cron' } }).catch(() => {});
    return res.status(500).json({ ok: false, error: err.message });
  }
}
