// ============================================================================
// GLOBAL KAPAK MOBİLYA — INSTAGRAM GÜNLÜK 2 STORY ROTASYON MOTORU
// ----------------------------------------------------------------------------
// Halihazırda Instagram'da yayınlanmış (status='published', content_type='REELS')
// gönderileri çeker, günde 2 adet Story olarak sıraya alır.
//
// Seçim Kuralları:
//   - Rastgele ama sistemli (Shuffle-Bag / Adil Döngü):
//   - Havuzdaki tüm Reels'ler bir kez Story olarak kullanılmadan aynı Reels
//     tekrar seçilmez (döngü bitince yeni döngü başlar).
//   - Arka arkaya aynı Reels veya (mümkünse) aynı koleksiyondan iki Story
//     ASLA üst üste yayınlanmaz.
// ============================================================================

import crypto from 'node:crypto';
import { fetchShowcaseVisibilityState, resolveInstagramAccountProfile } from './social-publish-registry.js';

const SUPABASE_URL = (process.env.SUPABASE_URL || 'https://vrfujrpsjzqjthaqdalx.supabase.co').replace(/\/+$/, '');
const STORY_ROTATION_KEY = 'instagram_story_rotation_state';
const CDN_PUBLIC_BASE = (process.env.R2_PUBLIC_BASE_URL || 'https://cdn.globalkapakmobilya.com').replace(/\/+$/, '');

export const DEFAULT_STORY_SLOTS = [
  { slot_id: 'story_1', time: '11:30', enabled: true },
  { slot_id: 'story_2', time: '18:30', enabled: true }
];

function getSupabaseKey() {
  return (process.env.SUPABASE_SERVICE_ROLE_KEY || process.env.SUPABASE_KEY || process.env.SUPABASE_ANON_KEY || '').trim();
}

async function sbFetch(path, options = {}) {
  const key = getSupabaseKey();
  if (!SUPABASE_URL || !key) throw new Error('Supabase yapılandırması eksik.');
  const res = await fetch(`${SUPABASE_URL}${path}`, {
    ...options,
    headers: {
      apikey: key,
      Authorization: `Bearer ${key}`,
      'Content-Type': 'application/json',
      ...(options.headers || {})
    }
  });
  const text = await res.text().catch(() => '');
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = text; }
  return { ok: res.ok, status: res.status, data };
}

/**
 * Süresi dolmuş R2 presigned URL'leri kalıcı CDN URL'sine (cdn.globalkapakmobilya.com) çevirir,
 * `#cover=...` parçasını temizler.
 */
export function normalizeStoryVideoUrl(rawUrl) {
  const clean = String(rawUrl || '').split('#cover=')[0].trim();
  if (!clean) return '';
  if (clean.includes('.r2.cloudflarestorage.com/')) {
    const m = clean.match(/\/globalkapak-medya\/([^?]+)/) || clean.match(/\/((?:social-renders|products|instagram|doors)\/[^?]+)/);
    if (m && m[1]) {
      return `${CDN_PUBLIC_BASE}/${m[1].replace(/^\/+/, '')}`;
    }
  }
  return clean;
}

export function getNormalizedStorySlots(config = {}) {
  const raw = Array.isArray(config?.story_slots) && config.story_slots.length > 0
    ? config.story_slots
    : DEFAULT_STORY_SLOTS;

  return raw
    .map((s, idx) => {
      const enabled = s.enabled !== undefined ? Boolean(s.enabled) : (s.active !== undefined ? Boolean(s.active) : true);
      const time = /^\d{2}:\d{2}$/.test(String(s.time || '').trim())
        ? String(s.time).trim()
        : (DEFAULT_STORY_SLOTS[idx]?.time || '11:30');
      return {
        slot_id: s.slot_id || `story_${idx + 1}`,
        time,
        enabled
      };
    })
    .filter(s => s.enabled)
    .slice(0, 2);
}

export async function readStoryRotationState() {
  const res = await sbFetch(`/rest/v1/site_settings?key=eq.${STORY_ROTATION_KEY}&select=data&limit=1`);
  const d = (res.ok && Array.isArray(res.data) && res.data[0]?.data) ? res.data[0].data : {};
  return {
    mobilya: {
      cycle_used_ids: Array.isArray(d?.mobilya?.cycle_used_ids) ? d.mobilya.cycle_used_ids : [],
      last_reel_id: d?.mobilya?.last_reel_id || null,
      last_product_slug: d?.mobilya?.last_product_slug || null,
      history: Array.isArray(d?.mobilya?.history) ? d.mobilya.history : []
    },
    kapak: {
      cycle_used_ids: Array.isArray(d?.kapak?.cycle_used_ids) ? d.kapak.cycle_used_ids : [],
      last_reel_id: d?.kapak?.last_reel_id || null,
      last_product_slug: d?.kapak?.last_product_slug || null,
      history: Array.isArray(d?.kapak?.history) ? d.kapak.history : []
    },
    updated_at: d?.updated_at || null
  };
}

export async function writeStoryRotationState(state) {
  const nowIso = new Date().toISOString();
  const payload = { ...state, updated_at: nowIso };
  await sbFetch('/rest/v1/site_settings', {
    method: 'POST',
    headers: { Prefer: 'resolution=merge-duplicates,return=minimal' },
    body: JSON.stringify({ key: STORY_ROTATION_KEY, data: payload, updated_at: nowIso })
  });
  return payload;
}

/**
 * Instagram'da daha önce başarıyla yayınlanmış Reels gönderilerini havuz olarak çeker.
 */
export async function fetchPublishedReelsPool(accountProfile = 'mobilya') {
  const target = accountProfile === 'kapak' ? 'kapak' : 'mobilya';
  const [res, visibilityState] = await Promise.all([
    sbFetch('/rest/v1/social_publish_queue?platform=eq.instagram&content_type=eq.REELS&status=eq.published&select=id,product_slug,slot_label,media_url,platform_post_id,published_at,idempotency_key&order=published_at.desc&limit=200'),
    fetchShowcaseVisibilityState().catch(() => null)
  ]);
  const rows = res.ok && Array.isArray(res.data) ? res.data : [];
  const hiddenSlugs = visibilityState?.hiddenSlugs || new Set();
  const seenKeys = new Set();
  const pool = [];

  for (const r of rows) {
    if (resolveInstagramAccountProfile(r) !== target) continue;
    if (r.product_slug && hiddenSlugs.has(r.product_slug)) continue;
    const videoUrl = normalizeStoryVideoUrl(r.media_url);
    if (!/^https:\/\//i.test(videoUrl)) continue;
    const key = String(r.platform_post_id || r.id);
    if (seenKeys.has(key)) continue;
    seenKeys.add(key);
    pool.push({
      key,
      queue_id: r.id,
      platform_post_id: r.platform_post_id ? String(r.platform_post_id) : null,
      product_slug: r.product_slug || '',
      slot_label: r.slot_label || '',
      videoUrl,
      published_at: r.published_at || null
    });
  }
  return pool;
}

/**
 * Saf (pure) sistemli rastgele seçim algoritması:
 *  1) Mevcut döngüde henüz kullanılmamış Reels'leri ayır (hepsi bittiyse yeni döngü başlat)
 *  2) Arka arkaya aynı Reels'i ve (mümkünse) aynı koleksiyonu ele
 *  3) Kalan adaylardan crypto.randomInt ile rastgele seç
 */
export function pickNextStoryReel(pool = [], accState = {}, randFn = max => crypto.randomInt(0, max)) {
  if (!Array.isArray(pool) || pool.length === 0) {
    return { chosen: null, nextState: accState, cycleReset: false };
  }

  const poolKeys = new Set(pool.map(p => p.key));
  let cycleUsed = (Array.isArray(accState.cycle_used_ids) ? accState.cycle_used_ids : [])
    .filter(id => poolKeys.has(id));
  let cycleReset = false;

  let unvisited = pool.filter(r => !cycleUsed.includes(r.key));
  if (unvisited.length === 0) {
    cycleUsed = [];
    unvisited = [...pool];
    cycleReset = true;
  }

  const lastId = accState.last_reel_id || null;
  const lastSlug = accState.last_product_slug || null;

  // Önce hem son Reels'i hem son koleksiyonu ele
  let candidates = unvisited.filter(r =>
    r.key !== lastId &&
    (!lastSlug || !r.product_slug || r.product_slug !== lastSlug)
  );
  // Eğer aynı koleksiyonun diğer Reels'i kaldıysa sadece son Reels'i ele
  if (candidates.length === 0) {
    candidates = unvisited.filter(r => r.key !== lastId);
  }
  // Havuzda yalnızca 1 Reels varsa onu kullan
  if (candidates.length === 0) {
    candidates = unvisited;
  }

  const idx = candidates.length === 1 ? 0 : randFn(candidates.length);
  const chosen = candidates[idx];

  const nextUsed = [...cycleUsed, chosen.key];
  const nextHistory = [
    {
      key: chosen.key,
      platform_post_id: chosen.platform_post_id,
      product_slug: chosen.product_slug,
      selected_at: new Date().toISOString()
    },
    ...(Array.isArray(accState.history) ? accState.history : [])
  ].slice(0, 60);

  return {
    chosen,
    cycleReset,
    nextState: {
      cycle_used_ids: nextUsed,
      last_reel_id: chosen.key,
      last_product_slug: chosen.product_slug || null,
      history: nextHistory
    }
  };
}

/**
 * Günlük 2 Story slotunu (11:30 ve 18:30) kontrol eder; henüz kuyruğa alınmamış
 * bugünkü slotlar için yayınlanmış Reels havuzundan sistemli rastgele seçim yapıp
 * social_publish_queue tablosuna `STORIES` görevi olarak ekler.
 */
export async function ensureDailyInstagramStoriesQueued({
  accountProfile = 'mobilya',
  config = {},
  todayStr,
  currentHHMM
} = {}) {
  if (config?.story_auto_enabled === false) {
    return { skipped: true, reason: 'STORY_AUTO_DISABLED', queued: [] };
  }

  const slots = getNormalizedStorySlots(config);
  if (slots.length === 0) {
    return { skipped: true, reason: 'NO_ACTIVE_STORY_SLOTS', queued: [] };
  }

  const [ch, cm] = String(currentHHMM || '00:00').split(':').map(Number);
  const nowMinutes = ch * 60 + cm;

  // Bugünün Story anahtarlarını önceden kontrol et (gereksiz havuz okuması yapmamak için)
  const keysToCheck = slots.map((_, idx) => `instagram_${accountProfile}_story_${todayStr}_slot${idx + 1}`.toLowerCase());
  const existingRes = await sbFetch(
    `/rest/v1/social_publish_queue?idempotency_key=in.(${keysToCheck.join(',')})&select=idempotency_key,status`
  );
  const existingSet = new Set(
    (existingRes.ok && Array.isArray(existingRes.data) ? existingRes.data : []).map(r => r.idempotency_key)
  );

  const slotsToQueue = [];
  for (let i = 0; i < slots.length; i++) {
    const s = slots[i];
    const idem = keysToCheck[i];
    if (existingSet.has(idem)) continue;
    const [sh, sm] = s.time.split(':').map(Number);
    const slotMinutes = sh * 60 + sm;
    // Saati 45 dakikadan fazla geçmiş eski slotu gece yarısı birikmesin diye atla
    if (nowMinutes > slotMinutes + 45) continue;
    slotsToQueue.push({ ...s, idx: i, idempotency_key: idem });
  }

  if (slotsToQueue.length === 0) {
    return { ok: true, queued: [], reason: 'SLOTS_ALREADY_HANDLED_OR_PASSED' };
  }

  const pool = await fetchPublishedReelsPool(accountProfile);
  if (pool.length === 0) {
    return { ok: true, queued: [], reason: 'NO_PUBLISHED_REELS_IN_POOL' };
  }

  const rotState = await readStoryRotationState();
  let accState = rotState[accountProfile] || {};
  const records = [];
  const queuedSummary = [];

  for (const s of slotsToQueue) {
    const picked = pickNextStoryReel(pool, accState);
    if (!picked.chosen) break;
    accState = picked.nextState;

    records.push({
      platform: 'instagram',
      content_type: 'STORIES',
      slot_label: `${s.time}_IG_${accountProfile.toUpperCase()}_STORY_${s.idx + 1}`,
      product_slug: picked.chosen.product_slug || null,
      media_url: picked.chosen.videoUrl,
      caption: null,
      hashtags: null,
      target_link: null,
      status: 'pending',
      idempotency_key: s.idempotency_key,
      scheduled_for: new Date(`${todayStr}T${s.time}:00+03:00`).toISOString()
    });
    queuedSummary.push({
      slot: s.time,
      product_slug: picked.chosen.product_slug,
      source_reel_id: picked.chosen.platform_post_id || picked.chosen.key,
      cycle_reset: picked.cycleReset
    });
  }

  if (records.length > 0) {
    const insRes = await sbFetch('/rest/v1/social_publish_queue?on_conflict=idempotency_key', {
      method: 'POST',
      headers: { Prefer: 'resolution=ignore-duplicates,return=representation' },
      body: JSON.stringify(records)
    });
    if (insRes.ok && Array.isArray(insRes.data) && insRes.data.length > 0) {
      rotState[accountProfile] = accState;
      await writeStoryRotationState(rotState);
    }
  }

  return {
    ok: true,
    pool_size: pool.length,
    queued: queuedSummary
  };
}

export default {
  DEFAULT_STORY_SLOTS,
  normalizeStoryVideoUrl,
  getNormalizedStorySlots,
  readStoryRotationState,
  writeStoryRotationState,
  fetchPublishedReelsPool,
  pickNextStoryReel,
  ensureDailyInstagramStoriesQueued
};
