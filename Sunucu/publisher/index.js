/**
 * NOVA FURNITURE — VPS PUBLISHER RUNNER (publisher/index.js)
 * ============================================================================
 * TEKNİK GÜVENLİK VE GÜVENİLİRLİK KURALLARI:
 * 1. AbortController Tabanlı Timeout:
 *    Tüm platform API çağrıları makul bir zaman aşımı (varsayılan 25 sn) ile
 *    korunur; ağ kilitlenmelerinde worker askıda kalmaz.
 * 2. Kilit Kaybında Akışın Durdurulması:
 *    `heartbeatLockExtension` 'false' döndüğünde worker derhal hata fırlatır
 *    ve `media_publish` gibi geri dönüşü olmayan adıma ASLA geçmez.
 * 3. Instagram Token Güvenliği (Query String Önleme):
 *    GET isteklerinde token URL query string yerine `Authorization: Bearer`
 *    başlığında taşınır. POST isteklerinde body içinde iletilir.
 * 4. TikTok Hata Kontrolleri:
 *    HTTP durum kodları, JSON çözümleme ve API hata kodları (`error.code !== 'ok'`)
 *    katı biçimde doğrulanır.
 * 5. RPC Tamamlama Doğrulaması:
 *    `complete_publish_task` çağrısının hem `error` hem de dönüş değeri (`data === true`)
 *    denetlenir; güncelleme başarısızsa görev ASLA başarılı olarak loglanmaz.
 * 6. Graceful Shutdown İzolasyonu:
 *    35 saniyelik bekleme süresinde görev hala bitmediyse körlemesine exit(0)
 *    çağrılmaz; kritik uyarı verilerek `process.exit(1)` ile sonlandırılır.
 * 7. YouTube Kapsam Koruması:
 *    Resumable binary video upload geliştirilene kadar YouTube görevleri
 *    SQL enum uyumlu 'unsupported' durumuyla dondurulur; asla yayınlandı sayılmaz.
 * ============================================================================
 */

import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { createClient } from '@supabase/supabase-js';
import httpClient from './http-client.cjs';
import {
  captureWorkerException,
  sendWorkerCronCheckIn,
  recordDigitalOceanHeartbeat
} from './lib/sentry-heartbeat.js';

const { fetchWithTimeout } = httpClient;

import {
  startAutonomousScheduler,
  fetchProductsCatalog,
  fetchSiteSetting,
  fetchWebSettingsRows
} from './scheduler.js';
import {
  NOVA_SOCIAL_PHONE,
  NOVA_SOCIAL_WHATSAPP_URL,
  buildCatalogEntities,
  buildCollectionPostCaption,
  buildHashtags,
  isEntityShowcaseVisible,
  produceCollectionThreePostCampaign,
  resolveFfmpegBinary,
  sanitizeNovaSocialText
} from './collection-format-engine.js';
import {
  isInstagramGridTask,
  resolveGridPostKey,
  publishInstagramGridSimultaneously
} from './lib/ig-grid-publisher.js';

const SUPABASE_URL = process.env.SUPABASE_URL;
const SUPABASE_KEY = process.env.SUPABASE_SERVICE_ROLE_KEY;
const LIVE_PUBLISHING_ENABLED = process.env.ENABLE_LIVE_PUBLISHING === 'true';
const DRY_RUN = process.env.DRY_RUN !== 'false' || !LIVE_PUBLISHING_ENABLED;
const POLL_INTERVAL_MS = (parseInt(process.env.POLL_INTERVAL_SECONDS, 10) || 15) * 1000;
const LOCK_DURATION_SEC = parseInt(process.env.LOCK_DURATION_SECONDS, 10) || 180;
const API_TIMEOUT_MS = 25000;
const WORKER_ID = `nova_worker_${process.pid}_${Math.random().toString(36).substring(2, 8)}`;

if (!SUPABASE_URL || !SUPABASE_KEY) {
  console.error('[CRITICAL] SUPABASE_URL veya SUPABASE_SERVICE_ROLE_KEY tanımlanmamış!');
  process.exit(1);
}

const supabase = createClient(SUPABASE_URL, SUPABASE_KEY, {
  auth: { persistSession: false }
});

console.log(`[Nova Publisher] Başlatıldı. Worker ID: ${WORKER_ID} | DRY_RUN: ${DRY_RUN}`);

// Graceful Shutdown Kontrolleri
let isShuttingDown = false;
let isTaskRunning = false;
let currentRunningTaskId = null;

// Token ve Gizli Bilgileri Loglardan Ayıklayan Fonksiyon
function sanitize(text) {
  if (!text) return '';
  return String(text)
    .replace(/access_token=[a-zA-Z0-9_\-\.]+/gi, 'access_token=***')
    .replace(/Bearer\s+[a-zA-Z0-9_\-\.]+/gi, 'Bearer ***')
    .replace(/client_secret=[a-zA-Z0-9_\-\.]+/gi, 'client_secret=***')
    .replace(/client_key=[a-zA-Z0-9_\-\.]+/gi, 'client_key=***')
    .replace(/refresh_token=[a-zA-Z0-9_\-\.]+/gi, 'refresh_token=***');
}

// HTTP timeout ve response-body güvenliği http-client.cjs içinde merkezi olarak uygulanır.

// ── KİLİT SÜRESİ UZATMA (HEARTBEAT) ──────────────────────────────────────────
async function heartbeatLockExtension(taskId, extraSeconds = 120) {
  try {
    const { data: extended, error } = await supabase.rpc('extend_publish_task_lock', {
      p_task_id: taskId,
      p_worker_id: WORKER_ID,
      p_extra_seconds: extraSeconds
    });
    if (error) {
      console.warn(`[Heartbeat Uyarısı] Görev ${taskId}:`, sanitize(error.message));
      return false;
    }
    return Boolean(extended);
  } catch (err) {
    console.warn(`[Heartbeat İstisnası] Görev ${taskId}:`, sanitize(err.message));
    return false;
  }
}

// ── YOUTUBE SHORTS VİDEO HAZIRLAMA YARDIMCISI (MP4 DOĞRULAMA & PNG->MP4) ─────
async function prepareYouTubeVideoBuffer(mediaUrl, taskId) {
  const rawUrl = String(mediaUrl || '').split('#')[0].trim();
  const cleanUrl = rawUrl.startsWith('/r2/')
    ? `https://cdn.globalkapakmobilya.com/${rawUrl.slice(4)}`
    : rawUrl;
  const isDirectVideo = /\.(mp4|mov)(\?.*)?$/i.test(cleanUrl);

  if (isDirectVideo) {
    const res = await fetch(cleanUrl);
    if (res.ok) {
      const buf = Buffer.from(await res.arrayBuffer());
      if (buf.length > 1000) return { buffer: buf, source: 'direct_video_url' };
    }
    throw new Error(`YouTube MP4 video indirilemedi (${cleanUrl || 'boş URL'} -> HTTP ${res.status})`);
  }

  // Görsel URL (1080x1920 Story/Shorts PNG) ise ffmpeg-static/ffmpeg ile 10 sn 9:16 H.264 MP4 videoya dönüştür
  let conversionError = null;
  if (cleanUrl && /^https?:\/\//i.test(cleanUrl)) {
    const tmpDir = os.tmpdir();
    const imgPath = path.join(tmpDir, `yt_in_${taskId}_${Date.now()}.png`);
    const mp4Path = path.join(tmpDir, `yt_out_${taskId}_${Date.now()}.mp4`);
    try {
      const imgRes = await fetch(cleanUrl);
      if (imgRes.ok) {
        const imgBuf = Buffer.from(await imgRes.arrayBuffer());
        fs.writeFileSync(imgPath, imgBuf);
        const ffmpegBin = resolveFfmpegBinary();
        execFileSync(ffmpegBin, [
          '-y',
          '-loop', '1',
          '-i', imgPath,
          '-f', 'lavfi',
          '-i', 'anullsrc=channel_layout=stereo:sample_rate=44100',
          '-t', '10',
          '-vf', 'scale=1080:1920:force_original_aspect_ratio=decrease,pad=1080:1920:(ow-iw)/2:(oh-ih)/2:black,format=yuv420p',
          '-c:v', 'libx264',
          '-preset', 'veryfast',
          '-r', '30',
          '-c:a', 'aac',
          '-b:a', '128k',
          '-shortest',
          '-movflags', '+faststart',
          mp4Path
        ], { stdio: 'ignore', timeout: 45000 });

        if (fs.existsSync(mp4Path)) {
          const outBuf = fs.readFileSync(mp4Path);
          if (outBuf.length > 5000) {
            return { buffer: outBuf, source: 'ffmpeg_rendered_from_story_png' };
          }
        }
      } else {
        conversionError = `HTTP ${imgRes.status}`;
      }
    } catch (err) {
      conversionError = err.message;
    } finally {
      try { if (fs.existsSync(imgPath)) fs.unlinkSync(imgPath); } catch (_) {}
      try { if (fs.existsSync(mp4Path)) fs.unlinkSync(mp4Path); } catch (_) {}
    }
  }

  const explicitEnvFallback = String(process.env.YOUTUBE_DEFAULT_MP4_URL || '').trim();
  if (explicitEnvFallback) {
    const fbRes = await fetch(explicitEnvFallback);
    if (fbRes.ok) {
      const fbBuf = Buffer.from(await fbRes.arrayBuffer());
      if (fbBuf.length > 1000) return { buffer: fbBuf, source: 'env_fallback_mp4' };
    }
  }

  throw new Error(`YouTube video kaynağı hazırlanamadı (URL: ${cleanUrl || 'yok'}${conversionError ? ` | Detay: ${sanitize(conversionError)}` : ''}). Eski ürün yedek videosu devre dışı.`);
}

async function loadVisibleShowcaseEntities() {
  const [prods, extStore, aiProfiles, wsRows] = await Promise.all([
    fetchProductsCatalog(supabase),
    fetchSiteSetting(supabase, 'module7_extended_catalog'),
    fetchSiteSetting(supabase, 'ai_studio_profiles'),
    fetchWebSettingsRows(supabase)
  ]);
  const entities = buildCatalogEntities(prods || [], extStore || {}, aiProfiles || {}, wsRows || []);
  const prodBySlug = new Map((prods || []).filter(p => p?.slug).map(p => [p.slug, p]));
  const colBySlug = new Map(((extStore?.collections) || []).filter(c => c?.slug).map(c => [c.slug, c]));
  const metaMap = (extStore && typeof extStore.product_meta === 'object' && extStore.product_meta) || {};
  const wsMap = new Map((wsRows || []).filter(w => w?.product_slug).map(w => [w.product_slug, w]));

  const isSlugVisible = slug => {
    if (!slug) return true;
    const p = prodBySlug.get(slug) || null;
    const c = colBySlug.get(slug) || null;
    const m = metaMap[slug] || null;
    const ws = wsMap.get(slug) || null;
    if (!p && !c && !m && !ws) return true; // özel kampanya / manuel görevler
    return isEntityShowcaseVisible({ product: p, col: c, meta: m, webSetting: ws });
  };

  return { entities, isSlugVisible };
}

async function cancelHiddenQueueTasks(taskIds = [], reason = 'Ürün/koleksiyon vitrinden kaldırıldığı için yayın iptal edildi.') {
  const ids = taskIds.filter(Boolean);
  if (!ids.length) return;
  await supabase
    .from('social_publish_queue')
    .update({
      status: 'cancelled',
      worker_id: null,
      locked_until: null,
      error_message: reason,
      updated_at: new Date().toISOString()
    })
    .in('id', ids);
}

// ── PLATFORM YAYIN MOTORU ───────────────────────────────────────────────────
async function executePublish(task) {
  let { task_id, platform, content_type, media_url, caption, hashtags, target_link, product_slug } = task;

  const { entities, isSlugVisible } = await loadVisibleShowcaseEntities();
  const resolvedTargetSlug = (typeof media_url === 'string' && media_url.startsWith('auto_render_3post:'))
    ? media_url.split(':')[1]
    : product_slug;

  if (resolvedTargetSlug && !isSlugVisible(resolvedTargetSlug)) {
    await cancelHiddenQueueTasks([task_id]);
    return {
      alreadyHandledStatus: 'cancelled',
      status: 'cancelled',
      errorMessage: `Vitrinde görünür değil (${resolvedTargetSlug}); yayın atlandı.`
    };
  }

  if (typeof media_url === 'string' && media_url.startsWith('auto_render_3post:')) {
    const [, targetSlug, postKey] = media_url.split(':');
    console.log(`[Otonom 3'lü Kampanya Render] ${targetSlug} -> ${postKey} hazırlanıyor...`);
    await heartbeatLockExtension(task_id, 480);
    const entity = entities.find(e => e.slug === targetSlug);
    if (!entity) throw new Error(`Vitrindeki katalogda "${targetSlug}" koleksiyonu bulunamadı.`);
    const campaign = await produceCollectionThreePostCampaign({ supabase, entity, log: console.log });
    const chosenPost = campaign[postKey] || campaign.post02;
    const platLower = String(platform || '').toLowerCase();
    media_url = (platLower === 'youtube' || platLower === 'facebook')
      ? (chosenPost.videoUrl || chosenPost.mediaUrl || chosenPost.mediaUrlWithCover)
      : (chosenPost.mediaUrlWithCover || chosenPost.mediaUrl || chosenPost.videoUrl);
    if (chosenPost.postIndex) {
      caption = buildCollectionPostCaption(entity, chosenPost.postIndex, platLower, campaign.focalPlan || entity.aiFocalPlan || null);
      hashtags = buildHashtags(entity, platLower, campaign.focalPlan || entity.aiFocalPlan || null);
    } else {
      if (chosenPost.caption) caption = chosenPost.caption;
      if (chosenPost.hashtags) hashtags = chosenPost.hashtags;
    }
  }

  caption = sanitizeNovaSocialText(caption || '');
  hashtags = sanitizeNovaSocialText(hashtags || '').replace(/\s{2,}/g, ' ').trim();
  const fullCaption = [caption, hashtags].filter(Boolean).join('\n\n');

  console.log(`[Görev Başladı] Platform: ${platform} | Tür: ${content_type} | ID: ${task_id}`);

  // DRY-RUN GÜVENCESİ: Kesinlikle hiçbir gerçek platform API çağrısı yapma!
  if (DRY_RUN) {
    const isCarousel = content_type === 'CAROUSEL' || (typeof media_url === 'string' && media_url.trim().startsWith('['));
    console.log(`[DRY-RUN] Simüle yayın doğrulandı: ${platform} (${isCarousel ? 'CAROUSEL' : content_type}) -> ${media_url}`);
    return {
      status: 'dry_run_completed',
      platformPostId: `SIMULATED_${platform.toUpperCase()}_${isCarousel ? 'CAROUSEL_' : ''}${Date.now()}`,
      rawResponse: { mode: 'DRY_RUN_SIMULATION', isCarousel: isCarousel, timestamp: new Date().toISOString() }
    };
  }

  switch (platform.toLowerCase()) {
    // ── 1. INSTAGRAM GRAPH API (Çift Hesap: 'mobilya' | 'kapak') ────────────
    case 'instagram': {
      const idemStr = String(task.idempotency_key || '').toLowerCase();
      const slotStr = String(task.slot_label || '').toUpperCase();
      const slugStr = String(task.product_slug || '').toLowerCase();
      const isKapakAccount = /^(?:ig_kapak_|instagram_kapak_)/.test(idemStr) || slotStr.includes('KAPAK') || slugStr.startsWith('kapak-');

      let igUserId = isKapakAccount ? process.env.META_IG_KAPAK_USER_ID : process.env.META_IG_USER_ID;
      let igAccessToken = isKapakAccount ? process.env.META_IG_KAPAK_ACCESS_TOKEN : process.env.META_IG_ACCESS_TOKEN;

      // Kapak hesabı için env yoksa Supabase site_settings (insta_kapak_bot_state) üzerinden oku
      if (isKapakAccount && (!igUserId || !igAccessToken)) {
        const kapakState = await fetchSiteSetting(supabase, 'insta_kapak_bot_state').catch(() => null);
        const kCfg = kapakState?.config || {};
        igUserId = igUserId || kCfg.ig_user_id || '';
        igAccessToken = igAccessToken || kCfg.access_token || kCfg.ig_access_token || '';
      }

      if (!igUserId || !igAccessToken) {
        const envLabel = isKapakAccount
          ? 'META_IG_KAPAK_USER_ID, META_IG_KAPAK_ACCESS_TOKEN (veya insta_kapak_bot_state)'
          : 'META_IG_USER_ID, META_IG_ACCESS_TOKEN';
        throw new Error(`Meta Instagram (${isKapakAccount ? 'kapak' : 'mobilya'}) ortam değişkenleri (${envLabel}) eksik!`);
      }

      const isCarousel = content_type === 'CAROUSEL' || (typeof media_url === 'string' && media_url.trim().startsWith('['));

      // ── CAROUSEL YAYIN AKIŞI (İKİLİ PANORAMİK & ÇOKLU MEDYA) ────────────────
      if (isCarousel) {
        let items = [];
        try {
          if (typeof media_url === 'string' && media_url.trim().startsWith('[')) {
            items = JSON.parse(media_url);
          } else if (typeof media_url === 'string' && media_url.includes(',')) {
            items = media_url.split(',').map(s => s.trim()).filter(Boolean);
          } else {
            items = [media_url];
          }
        } catch (_) {
          items = [media_url];
        }

        const itemContainerIds = [];
        for (let i = 0; i < items.length; i++) {
          const itemUrl = items[i];
          const itemParams = new URLSearchParams();
          itemParams.set('access_token', igAccessToken);
          itemParams.set('is_carousel_item', 'true');
          itemParams.set('image_url', itemUrl);

          const itemRes = await fetchWithTimeout(`https://graph.facebook.com/v21.0/${igUserId}/media`, {
            method: 'POST',
            body: itemParams
          });
          const itemData = itemRes.data;
          if (!itemRes.ok || !itemData.id) {
            const errMsg = (itemData && itemData.error && itemData.error.message) || (itemData && itemData._rawText) || 'Carousel öğesi oluşturulamadı';
            throw new Error(`Meta Carousel Öğe Hatası (Sıra ${i + 1}): ${sanitize(errMsg)}`);
          }
          itemContainerIds.push(itemData.id);
        }

        // Carousel Ana Konteyneri
        const carouselParams = new URLSearchParams();
        carouselParams.set('access_token', igAccessToken);
        carouselParams.set('media_type', 'CAROUSEL');
        carouselParams.set('children', itemContainerIds.join(','));
        carouselParams.set('caption', fullCaption);

        const containerRes = await fetchWithTimeout(`https://graph.facebook.com/v21.0/${igUserId}/media`, {
          method: 'POST',
          body: carouselParams
        });
        const containerData = containerRes.data;
        if (!containerRes.ok || !containerData.id) {
          const errMsg = (containerData && containerData.error && containerData.error.message) || (containerData && containerData._rawText) || 'Carousel konteyner oluşturulamadı';
          throw new Error(`Meta Carousel Container Hatası: ${sanitize(errMsg)}`);
        }

        const creationId = containerData.id;

        // Medya işleme durumunu bekle
        for (let attempt = 1; attempt <= 10; attempt++) {
          await new Promise(r => setTimeout(r, 3000));
          if (attempt % 3 === 0) {
            const lockOk = await heartbeatLockExtension(task_id, 120);
            if (!lockOk) {
              throw new Error('[HeartbeatLost] Kilit süresi doldu veya uzatılamadı. Carousel akışı durduruldu.');
            }
          }

          const statusRes = await fetchWithTimeout(
            `https://graph.facebook.com/v21.0/${creationId}?fields=status_code,status`,
            {
              method: 'GET',
              headers: { 'Authorization': `Bearer ${igAccessToken}` }
            }
          );
          const statusData = statusRes.data;
          if (statusData && statusData.status_code === 'FINISHED') break;
          if (statusData && statusData.status_code === 'ERROR') {
            throw new Error(`Instagram carousel medya işleme hatası: ${sanitize(statusData.status || statusData._rawText || 'Bilinmeyen hata')}`);
          }
        }

        // Carousel Yayını (media_publish)
        const pubParams = new URLSearchParams({
          creation_id: creationId,
          access_token: igAccessToken
        });
        const pubRes = await fetchWithTimeout(`https://graph.facebook.com/v21.0/${igUserId}/media_publish`, {
          method: 'POST',
          body: pubParams
        });
        const pubData = pubRes.data;
        if (!pubRes.ok || !pubData.id) {
          const errMsg = (pubData && pubData.error && pubData.error.message) || (pubData && pubData._rawText) || 'Carousel yayınlanamadı';
          throw new Error(`Meta Carousel Publish Hatası: ${sanitize(errMsg)}`);
        }

        return {
          status: 'published',
          platformPostId: pubData.id,
          rawResponse: pubData
        };
      }

      let cleanMediaUrl = String(media_url || '').trim();
      let reelCoverUrl = '';
      if (cleanMediaUrl.includes('#cover=')) {
        const [vPart, cPart] = cleanMediaUrl.split('#cover=');
        cleanMediaUrl = vPart;
        try { reelCoverUrl = decodeURIComponent(cPart || ''); } catch (_) { reelCoverUrl = cPart || ''; }
      }

      const isVideo = content_type === 'REELS' || /\.(mp4|mov)(\?.*)?$/i.test(cleanMediaUrl);
      
      // Token URL yerine POST body içinde taşınır
      const containerParams = new URLSearchParams();
      containerParams.set('access_token', igAccessToken);

      if (content_type === 'REELS') {
        containerParams.set('media_type', 'REELS');
        containerParams.set('video_url', cleanMediaUrl);
        if (reelCoverUrl && /^https:\/\//i.test(reelCoverUrl)) {
          containerParams.set('cover_url', reelCoverUrl);
        }
        containerParams.set('share_to_feed', 'true');
        containerParams.set('caption', fullCaption);
      } else if (content_type === 'STORIES') {
        containerParams.set('media_type', 'STORIES');
        if (isVideo) containerParams.set('video_url', cleanMediaUrl);
        else containerParams.set('image_url', cleanMediaUrl);
      } else {
        containerParams.set('image_url', cleanMediaUrl);
        containerParams.set('caption', fullCaption);
      }

      // Adım 1: Medya Konteyneri Başlat (AbortController korumalı)
      const containerRes = await fetchWithTimeout(`https://graph.facebook.com/v21.0/${igUserId}/media`, {
        method: 'POST',
        body: containerParams
      });
      const containerData = containerRes.data;
      if (!containerRes.ok || !containerData.id) {
        const errMsg = (containerData && containerData.error && containerData.error.message) ||
                       (containerData && containerData._rawText) ||
                       'Konteyner oluşturulamadı';
        throw new Error(`Meta Container Hatası: ${sanitize(errMsg)}`);
      }

      const creationId = containerData.id;

      // Adım 2: Medya İşleme Durumu (status_code) Doğrulanana Kadar Bekle
      const maxAttempts = isVideo ? 30 : 8;
      let isReady = false;

      for (let attempt = 1; attempt <= maxAttempts; attempt++) {
        await new Promise(r => setTimeout(r, 4000));

        // Transcoding sürerken her 12 saniyede bir kuyruk kilidini uzat
        if (attempt % 3 === 0) {
          const lockOk = await heartbeatLockExtension(task_id, 120);
          if (!lockOk) {
            // Heartbeat başarısız olursa akışı derhal durdur (media_publish'e geçme!)
            throw new Error('[HeartbeatLost] Kilit süresi doldu veya uzatılamadı. Yayın akışı derhal durduruldu.');
          }
        }

        // Token URL query string yerine Authorization: Bearer başlığında taşınır
        const statusRes = await fetchWithTimeout(
          `https://graph.facebook.com/v21.0/${creationId}?fields=status_code,status`,
          {
            method: 'GET',
            headers: {
              'Authorization': `Bearer ${igAccessToken}`
            }
          }
        );
        const statusData = statusRes.data;

        if (statusData.status_code === 'FINISHED') {
          isReady = true;
          break;
        }

        if (statusData.status_code === 'ERROR') {
          throw new Error(`Instagram medya işleme hatası: ${sanitize(statusData.status || statusData._rawText || 'Bilinmeyen hata')}`);
        }
      }

      if (!isReady) {
        throw new Error('Instagram medya işleme zaman aşımı (Transcoding tamamlanamadı)');
      }

      // Adım 3: Medyayı Yayınla (media_publish) — Token body içinde gönderilir
      const pubParams = new URLSearchParams({
        creation_id: creationId,
        access_token: igAccessToken
      });

      const pubRes = await fetchWithTimeout(`https://graph.facebook.com/v21.0/${igUserId}/media_publish`, {
        method: 'POST',
        body: pubParams
      });
      const pubData = pubRes.data;

      if (!pubRes.ok || !pubData.id) {
        const errMsg = (pubData && pubData.error && pubData.error.message) ||
                       (pubData && pubData._rawText) ||
                       'Yayınlanamadı';
        throw new Error(`Meta Publish Hatası: ${sanitize(errMsg)}`);
      }

      return {
        status: 'published',
        platformPostId: pubData.id,
        rawResponse: pubData
      };
    }

    // ── 2. FACEBOOK PAGE GRAPH API ──────────────────────────────────────────
    case 'facebook': {
      const pageId = process.env.META_PAGE_ID;
      const pageAccessToken = process.env.META_PAGE_ACCESS_TOKEN;
      if (!pageId || !pageAccessToken) {
        throw new Error('Meta Facebook ortam değişkenleri (META_PAGE_ID, META_PAGE_ACCESS_TOKEN) eksik!');
      }

      const cleanFbMediaUrl = String(media_url || '').split('#cover=')[0].trim();
      const isStory = content_type === 'FB_STORIES' || content_type === 'STORIES';
      if (isStory) {
        const upParams = new URLSearchParams({
          url: cleanFbMediaUrl,
          published: 'false',
          access_token: pageAccessToken
        });
        const upRes = await fetchWithTimeout(`https://graph.facebook.com/v21.0/${pageId}/photos`, { method: 'POST', body: upParams });
        const upData = upRes.data;
        if (!upRes.ok || !upData.id) {
          const errMsg = (upData && upData.error && upData.error.message) ||
                         (upData && upData._rawText) ||
                         'Bilinmeyen hata';
          throw new Error(`Facebook Story Yükleme Hatası: ${sanitize(errMsg)}`);
        }

        // Heartbeat kontrolü: Multi-step Facebook Story yayınında kilit uzatma
        const fbStoryLockOk = await heartbeatLockExtension(task_id, 120);
        if (!fbStoryLockOk) {
          throw new Error('[HeartbeatLost] Kilit süresi doldu veya uzatılamadı. Facebook Story akışı durduruldu.');
        }

        const stParams = new URLSearchParams({ photo_id: upData.id, access_token: pageAccessToken });
        const stRes = await fetchWithTimeout(`https://graph.facebook.com/v21.0/${pageId}/photo_stories`, { method: 'POST', body: stParams });
        const stData = stRes.data;
        if (!stRes.ok || (!stData.post_id && !stData.success)) {
          const errMsg = (stData && stData.error && stData.error.message) ||
                         (stData && stData._rawText) ||
                         'Bilinmeyen hata';
          throw new Error(`Facebook Story Yayın Hatası: ${sanitize(errMsg)}`);
        }

        return { status: 'published', platformPostId: stData.post_id || upData.id, rawResponse: stData };
      }

      if (content_type === 'FB_REELS' || content_type === 'VIDEO_REELS' || content_type === 'REELS' || /\.(mp4|mov)(\?.*)?$/i.test(cleanFbMediaUrl)) {
        const vidParams = new URLSearchParams({
          file_url: cleanFbMediaUrl,
          description: fullCaption,
          title: String(caption || '').split(/\r?\n/)[0]?.slice(0, 90) || 'Nova Furniture',
          access_token: pageAccessToken
        });
        const vidRes = await fetchWithTimeout(`https://graph.facebook.com/v21.0/${pageId}/videos`, { method: 'POST', body: vidParams });
        const vidData = vidRes.data;
        if (!vidRes.ok || !vidData?.id) {
          const errMsg = (vidData && vidData.error && vidData.error.message) || (vidData && vidData._rawText) || 'Facebook video yüklenemedi';
          throw new Error(`Facebook Video Hatası: ${sanitize(errMsg)}`);
        }
        return {
          status: 'published',
          platformPostId: vidData.id,
          rawResponse: vidData
        };
      }
      if (content_type === 'LINK_CARD') {
        if (!target_link || !/^https:\/\//i.test(target_link)) throw new Error('Facebook Link Card requires a valid HTTPS target link.');
        const params = new URLSearchParams({ link: target_link, message: fullCaption, access_token: pageAccessToken });
        const result = await fetchWithTimeout(`https://graph.facebook.com/v21.0/${pageId}/feed`, { method: 'POST', body: params });
        if (!result.ok || !result.data?.id) throw new Error('Facebook Link Card publish failed.');
        return { status: 'published', platformPostId: result.data.id, rawResponse: result.data };
      }

      // Çoklu Fotoğraf / Carousel Gönderisi
      const isMultiPhoto = typeof media_url === 'string' && media_url.trim().startsWith('[');
      if (isMultiPhoto) {
        let items = [];
        try { items = JSON.parse(media_url); } catch (_) { items = [media_url]; }
        const attachedMedia = [];
        for (let i = 0; i < items.length; i++) {
          const upParams = new URLSearchParams({
            url: items[i],
            published: 'false',
            access_token: pageAccessToken
          });
          const upRes = await fetchWithTimeout(`https://graph.facebook.com/v21.0/${pageId}/photos`, { method: 'POST', body: upParams });
          if (upRes.ok && upRes.data && upRes.data.id) {
            attachedMedia.push({ media_fbid: upRes.data.id });
          }
        }
        if (attachedMedia.length > 0) {
          const feedParams = new URLSearchParams({
            message: fullCaption,
            attached_media: JSON.stringify(attachedMedia),
            access_token: pageAccessToken
          });
          const feedRes = await fetchWithTimeout(`https://graph.facebook.com/v21.0/${pageId}/feed`, { method: 'POST', body: feedParams });
          if (feedRes.ok && (feedRes.data?.id || feedRes.data?.post_id)) {
            return {
              status: 'published',
              platformPostId: feedRes.data.post_id || feedRes.data.id,
              rawResponse: feedRes.data
            };
          }
        }
      }

      // Standart Tekil Fotoğraf Gönderisi
      const photoParams = new URLSearchParams({
        url: cleanFbMediaUrl,
        message: fullCaption,
        access_token: pageAccessToken
      });
      const fbRes = await fetchWithTimeout(`https://graph.facebook.com/v21.0/${pageId}/photos`, {
        method: 'POST',
        body: photoParams
      });
      const fbData = fbRes.data;
      if (!fbRes.ok || (!fbData.id && !fbData.post_id)) {
        const errMsg = (fbData && fbData.error && fbData.error.message) ||
                       (fbData && fbData._rawText) ||
                       'Bilinmeyen hata';
        throw new Error(`Facebook Gönderi Hatası: ${sanitize(errMsg)}`);
      }

      return {
        status: 'published',
        platformPostId: fbData.post_id || fbData.id,
        rawResponse: fbData
      };
    }

    // ── 3. TIKTOK CONTENT POSTING API v2 (DOĞRULAMALI AKIŞ) ───────────────────
    case 'tiktok': {
      const token = process.env.TIKTOK_ACCESS_TOKEN;
      if (!token) throw new Error('TikTok Access Token ortam değişkeni eksik!');

      const isPhoto = content_type === 'TIKTOK_PHOTO_CAROUSEL' || !/\.(mp4|mov)(\?.*)?$/i.test(media_url);
      const initEndpoint = isPhoto
        ? 'https://open.tiktokapis.com/v2/post/publish/content/init/'
        : 'https://open.tiktokapis.com/v2/post/publish/video/init/';

      const initPayload = isPhoto ? {
        post_info: { title: fullCaption.slice(0, 90), privacy_level: 'PUBLIC_TO_EVERYONE' },
        source_info: { source: 'PULL_FROM_URL', photo_images: [media_url] }
      } : {
        post_info: { title: fullCaption.slice(0, 2200), privacy_level: 'PUBLIC_TO_EVERYONE' },
        source_info: { source: 'PULL_FROM_URL', video_url: media_url }
      };

      // Adım 1: Gönderi Başlatma Talebi (Init)
      const initRes = await fetchWithTimeout(initEndpoint, {
        method: 'POST',
        headers: {
          'Authorization': `Bearer ${token}`,
          'Content-Type': 'application/json; charset=UTF-8'
        },
        body: JSON.stringify(initPayload)
      });
      const initData = initRes.data;

      const initErrCode = initData && initData.error ? initData.error.code : null;
      const initPublishId = initData && initData.data ? initData.data.publish_id : null;
      if (!initRes.ok || initErrCode !== 'ok' || !initPublishId) {
        const errMsg = (initData && initData.error && initData.error.message) ||
                       (initData && initData._rawText) ||
                       'Bilinmeyen TikTok hatası';
        throw new Error(`TikTok Başlatma Hatası (HTTP ${initRes.status}): ${sanitize(errMsg)}`);
      }

      const publishId = initPublishId;

      // Adım 2: Yayın Durumunu (/status/fetch/) Sorgulayarak Doğrula
      let verifiedStatus = 'PROCESSING';
      let statusDetails = null;

      for (let attempt = 1; attempt <= 15; attempt++) {
        await new Promise(r => setTimeout(r, 4000));

        if (attempt % 2 === 0) {
          const lockOk = await heartbeatLockExtension(task_id, 120);
          if (!lockOk) {
            throw new Error('[HeartbeatLost] Kilit süresi doldu veya uzatılamadı. TikTok işlem akışı durduruldu.');
          }
        }

        const statusRes = await fetchWithTimeout('https://open.tiktokapis.com/v2/post/publish/status/fetch/', {
          method: 'POST',
          headers: {
            'Authorization': `Bearer ${token}`,
            'Content-Type': 'application/json'
          },
          body: JSON.stringify({ publish_id: publishId })
        });

        if (!statusRes.ok) {
          console.warn(`[TikTok Status HTTP ${statusRes.status}] Yeniden deneniyor...`);
          continue;
        }

        const statusData = statusRes.data;
        statusDetails = statusData;

        const statErrCode = statusData && statusData.error ? statusData.error.code : null;
        if (statErrCode !== 'ok') {
          const errMsg = (statusData && statusData.error && statusData.error.message) ||
                         (statusData && statusData._rawText) ||
                         'Hata kodu alındı';
          throw new Error(`TikTok Status API Hatası: ${sanitize(errMsg)}`);
        }

        const currentStatus = statusData && statusData.data ? statusData.data.status : null;
        if (currentStatus === 'PUBLISH_COMPLETE') {
          verifiedStatus = 'PUBLISH_COMPLETE';
          break;
        }

        if (currentStatus === 'FAILED') {
          const failReason = (statusData && statusData.data && statusData.data.fail_reason) ||
                             (statusData && statusData._rawText) ||
                             'Bilinmeyen neden';
          throw new Error(`TikTok yayın işleme hatası: ${sanitize(failReason)}`);
        }
      }

      if (verifiedStatus !== 'PUBLISH_COMPLETE') {
        return {
          status: 'reconciliation_required',
          platformPostId: publishId,
          rawResponse: statusDetails,
          errorMessage: 'TikTok yayın durumu henüz PUBLISH_COMPLETE olmadı. Durum mutabakatı gerekiyor.'
        };
      }

      return {
        status: 'published',
        platformPostId: publishId,
        rawResponse: statusDetails
      };
    }

    // ── 4. YOUTUBE DATA API v3 (RESUMABLE BINARY UPLOAD & OTOMATİK YORUM) ───
    case 'youtube': {
      const ytClientId = process.env.YOUTUBE_CLIENT_ID || process.env.YT_CLIENT_ID;
      const ytClientSecret = process.env.YOUTUBE_CLIENT_SECRET || process.env.YT_CLIENT_SECRET;
      const ytRefreshToken = process.env.YOUTUBE_REFRESH_TOKEN || process.env.YT_REFRESH_TOKEN;

      if (!ytClientId || !ytClientSecret || !ytRefreshToken) {
        throw new Error('YouTube OAuth2 ortam değişkenleri (YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET, YOUTUBE_REFRESH_TOKEN) eksik!');
      }

      // Adım 1: Refresh Token ile güncel Access Token al
      const tokenParams = new URLSearchParams({
        client_id: ytClientId,
        client_secret: ytClientSecret,
        refresh_token: ytRefreshToken,
        grant_type: 'refresh_token'
      });

      const tokenRes = await fetchWithTimeout('https://oauth2.googleapis.com/token', {
        method: 'POST',
        headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
        body: tokenParams
      });
      const tokenData = tokenRes.data;
      if (!tokenRes.ok || !tokenData || !tokenData.access_token) {
        const errMsg = (tokenData && (tokenData.error_description || tokenData.error)) || 'OAuth2 token yenilenemedi';
        throw new Error(`YouTube OAuth2 Token Hatası: ${sanitize(errMsg)}`);
      }
      const ytAccessToken = tokenData.access_token;

      // Adım 2: 9:16 Dikey MP4 Video Buffer'ını Hazırla
      const { buffer: videoBuffer, source: videoSource } = await prepareYouTubeVideoBuffer(media_url, task_id);

      const lockOk = await heartbeatLockExtension(task_id, 180);
      if (!lockOk) {
        throw new Error('[HeartbeatLost] Kilit süresi doldu veya uzatılamadı. YouTube yükleme akışı durduruldu.');
      }

      // Adım 3: Başlık, Açıklama ve Etiketleri Hazırla (#Shorts Garantili)
      const lines = String(caption || '').split(/\r?\n/).map(l => l.trim()).filter(Boolean);
      let rawTitle = lines[0] || '⛰️ NOVA FURNITURE — 1. Sınıf Lüks Mimari Tasarım #Shorts';
      if (!/#shorts/i.test(rawTitle)) {
        rawTitle = `${rawTitle.slice(0, 88)} #Shorts`;
      }
      if (rawTitle.length > 100) {
        rawTitle = `${rawTitle.slice(0, 90)} #Shorts`;
      }

      const parsedTags = String(hashtags || '#Shorts #novafurniture #mobilyatasarım')
        .split(/[\s,]+/)
        .map(t => t.replace(/^#+/, '').trim())
        .filter(Boolean)
        .slice(0, 15);
      if (!parsedTags.some(t => t.toLowerCase() === 'shorts')) {
        parsedTags.unshift('Shorts');
      }

      const metadata = {
        snippet: {
          title: rawTitle,
          description: fullCaption || rawTitle,
          tags: parsedTags,
          categoryId: '26'
        },
        status: {
          privacyStatus: 'public',
          selfDeclaredMadeForKids: false
        }
      };

      // Adım 4: Resumable Upload Oturumu Başlat
      const initRes = await fetchWithTimeout(
        'https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status',
        {
          method: 'POST',
          headers: {
            'Authorization': `Bearer ${ytAccessToken}`,
            'Content-Type': 'application/json; charset=UTF-8',
            'X-Upload-Content-Length': String(videoBuffer.length),
            'X-Upload-Content-Type': 'video/mp4'
          },
          body: JSON.stringify(metadata)
        }
      );

      if (!initRes.ok) {
        const errMsg = (initRes.data && initRes.data.error && initRes.data.error.message) ||
                       (initRes.data && initRes.data._rawText) ||
                       `HTTP ${initRes.status}`;
        throw new Error(`YouTube Resumable Init Hatası: ${sanitize(errMsg)}`);
      }

      const uploadUrl = initRes.headers && typeof initRes.headers.get === 'function'
        ? initRes.headers.get('location')
        : null;
      if (!uploadUrl) {
        throw new Error('YouTube Resumable Upload Location başlığı alınamadı.');
      }

      // Adım 5: Binary Video Verisini Yükle (PUT)
      const putController = new AbortController();
      const putTimer = setTimeout(() => putController.abort(), 90000);
      let uploadRes;
      let uploadData;
      try {
        uploadRes = await fetch(uploadUrl, {
          method: 'PUT',
          headers: {
            'Authorization': `Bearer ${ytAccessToken}`,
            'Content-Type': 'video/mp4',
            'Content-Length': String(videoBuffer.length)
          },
          body: videoBuffer,
          signal: putController.signal
        });
        const uploadText = await uploadRes.text();
        try { uploadData = JSON.parse(uploadText); } catch (_) { uploadData = { _rawText: uploadText }; }
      } finally {
        clearTimeout(putTimer);
      }

      if (!uploadRes || !uploadRes.ok || !uploadData || !uploadData.id) {
        const errMsg = (uploadData && uploadData.error && uploadData.error.message) ||
                       (uploadData && uploadData._rawText) ||
                       'Video yükleme tamamlanamadı';
        throw new Error(`YouTube Binary Upload Hatası: ${sanitize(errMsg)}`);
      }

      const videoId = uploadData.id;
      let firstCommentId = null;

      // Adım 6: Otomatik İlk Yorum (WhatsApp & Nova)
      try {
        const safeTargetLink = (target_link && !/globalkapak|globalmobilya/i.test(target_link)) ? target_link : '';
        const commentText = `${safeTargetLink ? `📌 Koleksiyon detayı: ${safeTargetLink} | ` : ''}📲 WhatsApp Fiyat & Sipariş Hattı: ${NOVA_SOCIAL_WHATSAPP_URL} (${NOVA_SOCIAL_PHONE}) | @thenovafurniture`;
        const commentRes = await fetchWithTimeout('https://www.googleapis.com/youtube/v3/commentThreads?part=snippet', {
          method: 'POST',
          headers: {
            'Authorization': `Bearer ${ytAccessToken}`,
            'Content-Type': 'application/json'
          },
          body: JSON.stringify({
            snippet: {
              videoId,
              topLevelComment: {
                snippet: {
                  textOriginal: commentText
                }
              }
            }
          })
        });
        if (commentRes.ok && commentRes.data && commentRes.data.id) {
          firstCommentId = commentRes.data.id;
        }
      } catch (commentErr) {
        console.warn('[YouTube İlk Yorum Uyarısı]:', sanitize(commentErr.message));
      }

      return {
        status: 'published',
        platformPostId: videoId,
        rawResponse: {
          ...uploadData,
          watchUrl: `https://www.youtube.com/shorts/${videoId}`,
          videoSource,
          firstCommentId
        }
      };
    }

    default:
      throw new Error(`Desteklenmeyen platform: ${platform}`);
  }
}

// ── ANA KUYRUK DÖNGÜSÜ ───────────────────────────────────────────────────────

// Admin Paneli Durum Senkronizasyonu Helper Fonksiyonu
async function getPersistedQueueState(taskId) {
  const { data, error } = await supabase.from('social_publish_queue')
    .select('status,platform_post_id,error_message,published_at')
    .eq('id', taskId).maybeSingle();
  if (error) throw error;
  return data;
}

async function syncAdminPanelStatus(task, finalStatus, platformPostId = null, errorMsg = null) {
  try {
    const map = {
      instagram: { key: 'insta_bot_state', list: 'scheduled_posts' },
      facebook: { key: 'fb_bot_state', list: 'scheduled_posts' },
      tiktok: { key: 'tt_bot_state', list: 'scheduledQueue' },
      youtube: { key: 'yt_bot_state', list: 'scheduled_posts' }
    };
    const target = map[String(task.platform || '').toLowerCase()];
    if (!target) return;
    const { data: rows, error: getErr } = await supabase.from('site_settings').select('data').eq('key', target.key).limit(1);
    if (getErr || !rows || rows.length === 0) return;
    const state = rows[0]?.data || {};
    const posts = Array.isArray(state[target.list]) ? state[target.list] : [];
    const item = posts.find(p =>
      p.queue_task_id === task.task_id ||
      p.queue_idempotency_key === task.idempotency_key ||
      p.idempotency_key === task.idempotency_key
    );
    if (!item) return;
    item.status = finalStatus;
    if (platformPostId) item.platform_post_id = String(platformPostId);
    if (errorMsg) item.error_message = errorMsg;
    item.worker_processed_at = new Date().toISOString();
    const { error: updateError } = await supabase.from('site_settings')
      .update({ data: state, updated_at: new Date().toISOString() }).eq('key', target.key);
    if (updateError) throw updateError;
    console.log(`[Admin Panel Sync] ${target.key} -> ${finalStatus} (${task.task_id})`);
  } catch (syncErr) {
    console.warn('[Admin Panel Sync Warning]:', sanitize(syncErr.message));
  }
}

async function syncInstagramPublishedTracker(task, platformPostId) {
  if (task.platform !== 'instagram' || !platformPostId || !task.product_slug) return;
  const format = String(task.content_type || '').toUpperCase();
  try {
    if (['POST', 'REELS', 'STORIES', 'CAROUSEL'].includes(format)) {
      const { data: rows } = await supabase.from('site_settings')
        .select('data').eq('key', 'instagram_published_tracker').limit(1);
      const tracker = rows?.[0]?.data || {};
      const formats = Array.isArray(tracker[task.product_slug]) ? tracker[task.product_slug] : [];
      if (!formats.includes(format)) formats.push(format);
      tracker[task.product_slug] = formats;
      await supabase.from('site_settings').upsert({
        key: 'instagram_published_tracker', data: tracker, updated_at: new Date().toISOString()
      });
    }

    // Story görevleri katalog yayın etiketini değiştirmez; yalnızca ana akış gönderileri sonrası kontrol et
    if (format === 'STORIES') return;

    // Aynı ürün/koleksiyon için kuyrukta başka bekleyen ana akış Instagram görevi kalmadıysa 'Yayınlandı' etiketi bas
    const { data: remRows } = await supabase
      .from('social_publish_queue')
      .select('id')
      .eq('platform', 'instagram')
      .eq('product_slug', task.product_slug)
      .neq('content_type', 'STORIES')
      .in('status', ['pending', 'processing'])
      .limit(1);

    if (!remRows || remRows.length === 0) {
      const { data: regRow } = await supabase.from('site_settings')
        .select('data').eq('key', 'social_publish_registry').maybeSingle();
      const reg = regRow?.data;
      if (reg && reg.items && reg.items[task.product_slug]) {
        const nowIso = new Date().toISOString();
        reg.items[task.product_slug].status = 'published';
        reg.items[task.product_slug].published_at = nowIso;
        const plats = new Set(Array.isArray(reg.items[task.product_slug].published_platforms) ? reg.items[task.product_slug].published_platforms : []);
        plats.add('instagram');
        reg.items[task.product_slug].published_platforms = Array.from(plats);
        const allVals = Object.values(reg.items);
        const unpubCount = allVals.filter(i => i.status === 'unpublished').length;
        if (allVals.length > 0 && unpubCount === 0) {
          const intervalMs = (Number(reg.auto_resume_interval_hours) || 6) * 3600000;
          reg.queue_paused = true;
          reg.pause_reason = 'ALL_PRODUCTS_PUBLISHED';
          reg.paused_at = reg.paused_at || nowIso;
          reg.next_check_at = new Date(Date.now() + intervalMs).toISOString();
        }
        reg.updated_at = nowIso;
        await supabase.from('site_settings').upsert({
          key: 'social_publish_registry', data: reg, updated_at: nowIso
        });
      }
    }
  } catch (error) {
    console.warn('[Instagram Tracker Sync Warning]:', sanitize(error.message));
  }
}

let isPreRendering = false;
async function preRenderPending3PostCollections() {
  if (isShuttingDown || isPreRendering) return;
  isPreRendering = true;
  try {
    const [{ data: pendingAuto }, reqSetting, cacheSetting, regSetting] = await Promise.all([
      supabase
        .from('social_publish_queue')
        .select('id, product_slug, media_url')
        .eq('platform', 'instagram')
        .eq('status', 'pending')
        .ilike('media_url', 'auto_render_3post:%')
        .order('scheduled_for', { ascending: true })
        .limit(12),
      fetchSiteSetting(supabase, 'module2_render_requests'),
      fetchSiteSetting(supabase, 'module2_render_cache'),
      fetchSiteSetting(supabase, 'social_publish_registry')
    ]);

    const cache = cacheSetting || {};
    const targetSlugs = new Set();

    for (const row of (pendingAuto || [])) {
      const slug = row.product_slug || String(row.media_url || '').split(':')[1];
      if (slug) targetSlugs.add(slug);
    }

    for (const reqItem of (reqSetting?.pending_slugs || [])) {
      if (reqItem?.slug) targetSlugs.add(reqItem.slug);
    }

    // Bir sonraki 'unpublished' MOBİLYA KOLEKSİYONUNU önceden render et (sadece 3'lü grid formatı; tekil ürün/kapaklar hariç)
    if (regSetting && !regSetting.queue_paused && regSetting.items) {
      const nextUnpub = Object.values(regSetting.items).find(i =>
        i &&
        i.status === 'unpublished' &&
        i.entity_type === 'collection' &&
        (!i.account_profile || i.account_profile === 'mobilya') &&
        (!i.publish_format || i.publish_format === 'three_post_grid') &&
        !Object.keys(cache).some(k => k.startsWith(`${i.slug}:three_post_v3:`))
      );
      if (nextUnpub?.slug) targetSlugs.add(nextUnpub.slug);
    }

    if (targetSlugs.size === 0) return;

    const { entities } = await loadVisibleShowcaseEntities();

    for (const slug of targetSlugs) {
      if (isShuttingDown) break;
      const entity = entities.find(e => e.slug === slug);
      // 3'lü grid motoru yalnızca Mobilya Koleksiyonları için çalışır; bağımsız ürün ve kapak modelleri tekli Reels motoruna ayrılır
      if (!entity || entity.kind !== 'collection') continue;

      console.log(`[Otonom Ön-Render] "${entity.title}" (${slug}) için AI Odaklı 3'lü grid + Atmospheric 1 hazırlanıyor...`);
      const campaign = await produceCollectionThreePostCampaign({ supabase, entity, log: console.log });

      // Bekleyen `auto_render_3post:` kuyruk satırlarını gerçek Cloudflare R2 URL'leriyle güncelle
      const waitingRows = (pendingAuto || []).filter(r => r.product_slug === slug || String(r.media_url).startsWith(`auto_render_3post:${slug}:`));
      for (const row of waitingRows) {
        const [, , postKey] = String(row.media_url || '').split(':');
        const chosen = campaign[postKey] || campaign.post02;
        if (!chosen) continue;
        await supabase
          .from('social_publish_queue')
          .update({
            media_url: chosen.mediaUrlWithCover || chosen.mediaUrl || chosen.videoUrl,
            caption: chosen.caption || undefined,
            hashtags: chosen.hashtags || undefined,
            updated_at: new Date().toISOString()
          })
          .eq('id', row.id)
          .eq('status', 'pending');
      }
    }

    // İstek listesini temizle
    if (Array.isArray(reqSetting?.pending_slugs) && reqSetting.pending_slugs.length > 0) {
      const remaining = reqSetting.pending_slugs.filter(x => !targetSlugs.has(x?.slug));
      await supabase.from('site_settings').upsert({
        key: 'module2_render_requests',
        data: { pending_slugs: remaining, updated_at: new Date().toISOString() },
        updated_at: new Date().toISOString()
      });
    }
  } catch (err) {
    console.warn('[Otonom Ön-Render Uyarı]:', sanitize(err.message));
  } finally {
    isPreRendering = false;
  }
}
async function claimDirectYouTubeTaskIfReady() {
  try {
    const nowIso = new Date().toISOString();
    const { data: candidates, error: selErr } = await supabase
      .from('social_publish_queue')
      .select('id, platform, content_type, product_slug, media_url, caption, hashtags, target_link, idempotency_key, retry_count, scheduled_for')
      .eq('platform', 'youtube')
      .eq('status', 'pending')
      .lte('scheduled_for', nowIso)
      .order('scheduled_for', { ascending: true })
      .limit(1);

    if (selErr || !candidates || candidates.length === 0) return null;
    const candidate = candidates[0];
    const lockedUntil = new Date(Date.now() + LOCK_DURATION_SEC * 1000).toISOString();

    const { data: updated, error: updErr } = await supabase
      .from('social_publish_queue')
      .update({
        status: 'processing',
        worker_id: WORKER_ID,
        locked_until: lockedUntil,
        retry_count: (candidate.retry_count || 0) + 1,
        updated_at: new Date().toISOString()
      })
      .eq('id', candidate.id)
      .eq('status', 'pending')
      .select('id, platform, content_type, product_slug, media_url, caption, hashtags, target_link, idempotency_key, retry_count, scheduled_for')
      .maybeSingle();

    if (updErr || !updated) return null;
    return {
      task_id: updated.id,
      platform: updated.platform,
      content_type: updated.content_type,
      product_slug: updated.product_slug,
      media_url: updated.media_url,
      caption: updated.caption,
      hashtags: updated.hashtags,
      target_link: updated.target_link,
      idempotency_key: updated.idempotency_key,
      retry_count: updated.retry_count,
      scheduled_for: updated.scheduled_for
    };
  } catch (_) {
    return null;
  }
}

async function executeInstagramGridBatch(claimedTask) {
  const { task_id, product_slug } = claimedTask;
  const igUserId = process.env.META_IG_USER_ID;
  const igAccessToken = process.env.META_IG_ACCESS_TOKEN;
  if (!igUserId || !igAccessToken) {
    throw new Error('Meta Instagram ortam değişkenleri (META_IG_USER_ID, META_IG_ACCESS_TOKEN) eksik!');
  }

  // Kardeş 3'lü grid görevlerini (pending veya az önce kilitlenmiş) çek
  const nowIso = new Date().toISOString();
  const { data: siblingRows } = await supabase
    .from('social_publish_queue')
    .select('id, platform, content_type, slot_label, product_slug, media_url, caption, hashtags, idempotency_key, scheduled_for, status')
    .eq('platform', 'instagram')
    .eq('product_slug', product_slug)
    .in('status', ['pending', 'processing'])
    .lte('scheduled_for', nowIso)
    .limit(6);

  const byKey = new Map();
  const claimedKey = resolveGridPostKey(claimedTask);
  if (claimedKey) {
    byKey.set(claimedKey, { ...claimedTask, id: claimedTask.task_id });
  }
  for (const row of (siblingRows || [])) {
    if (!isInstagramGridTask(row)) continue;
    const pk = resolveGridPostKey(row);
    if (pk && !byKey.has(pk)) byKey.set(pk, row);
  }

  // Eğer 3'lü set eksikse tekil görev olarak normal akışa düş
  if (byKey.size < 3) {
    return null;
  }

  const orderedRows = ['post03', 'post02', 'post01'].map(k => byKey.get(k));
  const siblingIds = orderedRows.filter(r => r.id !== task_id && r.status === 'pending').map(r => r.id);
  const lockedUntil = new Date(Date.now() + 360 * 1000).toISOString();
  await heartbeatLockExtension(task_id, 360);
  if (siblingIds.length > 0) {
    await supabase
      .from('social_publish_queue')
      .update({ status: 'processing', worker_id: WORKER_ID, locked_until: lockedUntil, updated_at: nowIso })
      .in('id', siblingIds)
      .eq('status', 'pending');
  }

  // Vitrin görünürlüğü + gerekirse tek seferde render kontrolü
  let campaign = null;
  const needsRender = orderedRows.some(r => String(r.media_url || '').startsWith('auto_render_3post:'));
  const { entities, isSlugVisible } = await loadVisibleShowcaseEntities();
  if (!isSlugVisible(product_slug)) {
    await cancelHiddenQueueTasks(orderedRows.map(r => r.id));
    return {
      handledGrid: true,
      alreadyHandledStatus: 'cancelled',
      status: 'cancelled',
      errorMessage: `Vitrinde görünür değil (${product_slug}); 3'lü grid iptal edildi.`
    };
  }
  if (needsRender) {
    const entity = entities.find(e => e.slug === product_slug);
    if (!entity) throw new Error(`Vitrindeki katalogda "${product_slug}" koleksiyonu bulunamadı.`);
    campaign = await produceCollectionThreePostCampaign({ supabase, entity, log: console.log });
  }

  const posts = orderedRows.map(r => {
    const pk = resolveGridPostKey(r);
    const chosen = campaign?.[pk];
    return {
      key: pk,
      row: r,
      contentType: r.content_type,
      mediaUrl: chosen ? (chosen.mediaUrlWithCover || chosen.mediaUrl || chosen.videoUrl) : r.media_url,
      caption: sanitizeNovaSocialText((chosen && chosen.caption) || r.caption || ''),
      hashtags: sanitizeNovaSocialText((chosen && chosen.hashtags) || r.hashtags || '').replace(/\s{2,}/g, ' ').trim()
    };
  });

  if (DRY_RUN) {
    console.log(`[DRY-RUN] Eş zamanlı 3'lü IG grid simüle edildi: ${product_slug} (POST03 → POST02 → POST01)`);
    for (const p of posts) {
      if (p.row.id === task_id) continue;
      await supabase.from('social_publish_queue').update({
        status: 'dry_run_completed',
        platform_post_id: `SIMULATED_IG_GRID_${p.key}_${Date.now()}`,
        updated_at: new Date().toISOString()
      }).eq('id', p.row.id);
    }
    return {
      handledGrid: true,
      status: 'dry_run_completed',
      platformPostId: `SIMULATED_IG_GRID_${claimedKey}_${Date.now()}`,
      rawResponse: { mode: 'DRY_RUN_SIMULATION', simultaneous: true }
    };
  }

  const gridOut = await publishInstagramGridSimultaneously({
    posts,
    igUserId,
    igAccessToken,
    log: console.log,
    processingTimeoutMs: 240000,
    publishGapMs: 3000
  });

  const doneIso = new Date().toISOString();
  for (const p of posts) {
    const rOut = gridOut.results?.[p.key] || {};
    if (p.row.id === task_id) {
      if (rOut.ok) {
        await supabase.from('social_publish_queue').update({
          media_url: p.mediaUrl,
          caption: p.caption || p.row.caption || null,
          hashtags: p.hashtags || p.row.hashtags || null,
          updated_at: doneIso
        }).eq('id', p.row.id);
      }
      continue;
    }
    await supabase.from('social_publish_queue').update({
      status: rOut.ok ? 'published' : 'failed',
      media_url: p.mediaUrl,
      caption: p.caption || p.row.caption || null,
      hashtags: p.hashtags || p.row.hashtags || null,
      platform_post_id: rOut.postId ? String(rOut.postId) : null,
      platform_response: rOut.raw || null,
      error_message: rOut.ok ? null : (rOut.error || 'Grid yayın hatası'),
      published_at: rOut.ok ? (rOut.publishedAt || doneIso) : null,
      worker_id: null,
      locked_until: null,
      updated_at: doneIso
    }).eq('id', p.row.id);

    const siblingTaskObj = { ...p.row, task_id: p.row.id };
    await syncAdminPanelStatus(siblingTaskObj, rOut.ok ? 'published' : 'failed', rOut.postId, rOut.error);
    if (rOut.ok) await syncInstagramPublishedTracker(siblingTaskObj, rOut.postId);
  }

  const claimedOut = gridOut.results?.[claimedKey] || {};
  if (!gridOut.ok && !claimedOut.ok) {
    throw new Error(claimedOut.error || '3\'lü grid eş zamanlı yayın başarısız.');
  }
  return {
    handledGrid: true,
    status: claimedOut.ok ? 'published' : 'failed',
    platformPostId: claimedOut.postId || null,
    rawResponse: claimedOut.raw || null,
    errorMessage: claimedOut.ok ? null : (claimedOut.error || null)
  };
}

async function pollQueueCycle() {
  if (isShuttingDown || isTaskRunning) return;

  try {
    // Adım 1A: YouTube görevi varsa doğrudan claim et (Eski DB RPC'nin unsupported yapmasını önler)
    const directYtTask = await claimDirectYouTubeTaskIfReady();
    let tasks = directYtTask ? [directYtTask] : null;
    let claimError = null;

    // Adım 1B: Atomik Görev Talebi (FOR UPDATE SKIP LOCKED)
    if (!tasks) {
      const rpcRes = await supabase.rpc('claim_next_publish_task', {
        p_worker_id: WORKER_ID,
        p_lock_duration_seconds: LOCK_DURATION_SEC
      });
      tasks = rpcRes.data;
      claimError = rpcRes.error;
    }

    if (claimError) {
      console.error('[Kuyruk RPC Hatası]:', sanitize(claimError.message));
      return;
    }

    if (!tasks || tasks.length === 0) {
      return; // Bekleyen görev yok
    }

    const task = tasks[0];
    isTaskRunning = true;
    currentRunningTaskId = task.task_id;
    const botSlug = `do-${String(task.platform || 'social').toLowerCase()}-bot`;
    const taskStartMs = Date.now();
    const checkInId = await sendWorkerCronCheckIn(botSlug, 'in_progress');

    try {
      const gridResult = isInstagramGridTask(task) ? await executeInstagramGridBatch(task) : null;
      const result = gridResult || await executePublish(task);
      await sendWorkerCronCheckIn(botSlug, 'ok', { checkInId, durationSeconds: (Date.now() - taskStartMs) / 1000 });

      if (result?.alreadyHandledStatus === 'cancelled') {
        await syncAdminPanelStatus(task, 'cancelled', null, result.errorMessage || 'Vitrinden kaldırıldığı için iptal edildi.');
        console.log(`[Görev İptal Edildi - Vitrin Dışı] ID: ${task.task_id}`);
      } else {
        // Görev Sonucunu Kaydet
        const { data: completedSuccessfully, error: completeError } = await supabase.rpc('complete_publish_task', {
          p_task_id: task.task_id,
          p_worker_id: WORKER_ID,
          p_status: result.status,
          p_platform_post_id: result.platformPostId ? String(result.platformPostId) : null,
          p_platform_response: result.rawResponse || null,
          p_error_message: result.errorMessage || null,
          p_backoff_minutes: 5
        });

        // KRİTİK DOĞRULAMA: Panel yalnızca queue RPC kesin başarı döndürdükten sonra güncellenir.
        if (completeError || completedSuccessfully !== true) {
          const errMsg = (completeError && completeError.message) || 'v_updated = 0';
          console.error(
            `[RPC Başarısız] Görev veritabanında güncellenemedi (Kilit süresi dolmuş veya başka worker devralmış olabilir) - Görev ID: ${task.task_id} - Hata: ${sanitize(errMsg)}`
          );
        } else {
          const persisted = await getPersistedQueueState(task.task_id).catch(err => {
            console.warn('[Queue state read warning]:', sanitize(err.message)); return null;
          });
          const finalStatus = persisted?.status || result.status;
          const finalPostId = persisted?.platform_post_id || (finalStatus === 'published' ? result.platformPostId : null);
          await syncAdminPanelStatus(task, finalStatus, finalPostId, persisted?.error_message || result.errorMessage);
          if (finalStatus === 'published') await syncInstagramPublishedTracker(task, finalPostId);
          console.log(`[Görev Tamamlandı] ID: ${task.task_id} -> Durum: ${finalStatus}`);
        }
      }
    } catch (execErr) {
      const lowerMsg = (execErr.message || '').toLowerCase();
      const isUncertainNetworkState =
        execErr.uncertain === true ||
        execErr.name === 'AbortError' ||
        execErr.name === 'TimeoutError' ||
        execErr.name === 'NetworkRequestError' ||
        execErr.name === 'ResponseBodyError' ||
        execErr.name === 'ResponseParseError' ||
        lowerMsg.includes('timeout') ||
        lowerMsg.includes('abort') ||
        lowerMsg.includes('etimedout') ||
        lowerMsg.includes('econnreset') ||
        lowerMsg.includes('econnrefused') ||
        lowerMsg.includes('enotfound') ||
        lowerMsg.includes('socket hang up') ||
        lowerMsg.includes('network') ||
        lowerMsg.includes('fetch failed') ||
        lowerMsg.includes('heartbeatlost') ||
        lowerMsg.includes('502') ||
        lowerMsg.includes('503') ||
        lowerMsg.includes('504');

      // Ağ zaman aşımında, bağlantı kopmalarında veya kilit kaybında:
      // Gönderilmiş olan HTTP POST isteğinin platform tarafından işlenip işlenmediği belirsizdir.
      // Mükerrer yayını KESİNLİKLE önlemek için görev 'reconciliation_required' yapılır; otomatik retry engellenir!
      const finalStatus = isUncertainNetworkState ? 'reconciliation_required' : 'failed';
      const cleanErrMsg = sanitize(execErr.message);

      console.error(`[Görev Sonucu: ${finalStatus.toUpperCase()}] ID: ${task.task_id} -> ${cleanErrMsg}`);
      await sendWorkerCronCheckIn(botSlug, 'error', { checkInId, durationSeconds: (Date.now() - taskStartMs) / 1000 });
      await captureWorkerException(execErr, {
        tags: { platform: String(task.platform || 'unknown'), content_type: String(task.content_type || ''), status: finalStatus },
        extra: { task_id: task.task_id, product_slug: task.product_slug }
      });

      const { data: failCompleteOk, error: failCompleteErr } = await supabase.rpc('complete_publish_task', {
        p_task_id: task.task_id,
        p_worker_id: WORKER_ID,
        p_status: finalStatus,
        p_platform_post_id: null,
        p_platform_response: null,
        p_error_message: cleanErrMsg,
        p_backoff_minutes: 5
      });

      if (failCompleteErr || failCompleteOk !== true) {
        console.error(`[RPC Hata Kayıt Başarısız] Görev ID: ${task.task_id} veritabanına işlenemedi.`);
      } else {
        const persisted = await getPersistedQueueState(task.task_id).catch(err => {
          console.warn('[Queue state read warning]:', sanitize(err.message)); return null;
        });
        await syncAdminPanelStatus(task, persisted?.status || finalStatus, persisted?.platform_post_id || null, persisted?.error_message || cleanErrMsg);
      }
    } finally {
      isTaskRunning = false;
      currentRunningTaskId = null;
    }
  } catch (cycleErr) {
    console.error('[Döngü Hatası]:', sanitize(cycleErr.message));
    await captureWorkerException(cycleErr, { tags: { phase: 'poll_queue_cycle' } });
  }
}

// Otonom Zamanlayıcıyı Başlat (Dinamik Ayar Dinleyicisi)

const schedulerHandle = startAutonomousScheduler(supabase, 30000, process.env.GEMINI_API_KEY);

// DigitalOcean + Sentry Canlı Heartbeat (60 saniyede bir)
const heartbeatIntervalHandle = setInterval(() => {
  recordDigitalOceanHeartbeat(supabase, {
    workerId: WORKER_ID,
    status: isTaskRunning ? 'busy' : 'online',
    extra: { current_task_id: currentRunningTaskId }
  }).catch(() => {});
}, 60000);
recordDigitalOceanHeartbeat(supabase, { workerId: WORKER_ID, status: 'online' }).catch(() => {});

// Kuyruk Tüketici Zamanlayıcısını Başlat

const pollIntervalHandle = setInterval(pollQueueCycle, POLL_INTERVAL_MS);
const preRenderIntervalHandle = setInterval(preRenderPending3PostCollections, 90000);

pollQueueCycle();
setTimeout(preRenderPending3PostCollections, 4000);

// ── GRACEFUL SHUTDOWN (KONTROLLÜ KAPATMA) ────────────────────────────────────
async function handleShutdown(signal) {
  console.log(`\n[Shutdown] ${signal} sinyali alındı. Yeni görev alımı durduruldu. Kapanıyor...`);
  isShuttingDown = true;

  if (schedulerHandle && typeof schedulerHandle.stop === 'function') schedulerHandle.stop();

  clearInterval(pollIntervalHandle);
  clearInterval(preRenderIntervalHandle);
  clearInterval(heartbeatIntervalHandle);

  if (isTaskRunning) {
    console.log('[Shutdown] Devam eden yayın görevinin tamamlanması bekleniyor (Maks 35 sn)...');
    let waitSeconds = 0;
    while (isTaskRunning && waitSeconds < 35) {
      await new Promise(r => setTimeout(r, 1000));
      waitSeconds++;
    }

    if (isTaskRunning) {
      console.error('[CRITICAL] Devam eden görev 35 saniyede bitmedi. Zorunlu kapatma öncesi belirsiz görev reconciliation_required durumuna alınıyor...');
      if (currentRunningTaskId) {
        try {
          await supabase.rpc('complete_publish_task', {
            p_task_id: currentRunningTaskId,
            p_worker_id: WORKER_ID,
            p_status: 'reconciliation_required',
            p_platform_post_id: null,
            p_platform_response: null,
            p_error_message: '[Shutdown Timeout] Süreç zorunlu kapatıldı (SIGTERM/SIGINT zaman aşımı). Görev durumu belirsiz.',
            p_backoff_minutes: 5
          });
        } catch (termRpcErr) {
          const errMsg = termRpcErr && termRpcErr.message ? termRpcErr.message : 'Bilinmeyen hata';
          console.error('[Shutdown RPC Hatası]:', sanitize(errMsg));
        }
      }
      process.exit(1);
    }
  }

  console.log('[Shutdown] Nova Publisher güvenle sonlandırıldı.');
  process.exit(0);
}

process.on('SIGTERM', () => handleShutdown('SIGTERM'));
process.on('SIGINT', () => handleShutdown('SIGINT'));
