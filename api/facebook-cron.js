// ============================================================================
// Nova Furniture (@thenovafurniture) — Facebook Autonomous Scheduler
// Endpoint: https://insta-deployment-rho.vercel.app/api/facebook-cron
// ============================================================================
// YAYINLAMA MİMARİSİ:
// 1. Cron doğrudan Meta Facebook Graph API'ye yayın YAPMAZ!
// 2. Ürün seçimi, içerik üretimi ve Gemini Banana mimari görsel hazırlığı yapar.
// 3. Görevleri 'social_publish_queue' SQL tablosuna deterministik idempotency_key
//    ve gerçek planlanan yayın saati (scheduled_for) ile ekler.
// 4. Görevler 'pending' olarak bırakılır; Meta yayınını VPS worker gerçekleştirir.
// ============================================================================
import GeminiBananaEngine from '../Module 2/gemini-banana-engine.js';
import {
  fetchShowcaseVisibilityState,
  pickNextUnpublishedCatalogItem,
  markCatalogItemPublished,
  getNormalizedPostingSlots
} from './_lib/social-publish-registry.js';

const SUPABASE_URL = process.env.SUPABASE_URL || 'https://vrfujrpsjzqjthaqdalx.supabase.co';
const SUPABASE_KEY = process.env.SUPABASE_SERVICE_ROLE_KEY || process.env.SUPABASE_KEY || 'eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJzdXBhYmFzZSIsInJlZiI6InZyZnVqcnBzanpxanRoYXFkYWx4Iiwicm9sZSI6ImFub24iLCJpYXQiOjE3OTMwOTcxMzQsImV4cCI6MjEwODY3MzEzNH0.P427jKJ8YX7wGvhK1mBwD2-vuOluvSm8QfVWpwAgQl4';
const DEFAULT_MEDIA_FALLBACK = 'https://cdn.globalkapakmobilya.com/products/bahar-portmanto-ymz9.png';

async function fetchProductsCatalog() {
  try {
    const res = await fetch(`${SUPABASE_URL}/rest/v1/products?web_gorunur=neq.false&select=*&order=created_at.desc`, {
      headers: { 'apikey': SUPABASE_KEY, 'Authorization': `Bearer ${SUPABASE_KEY}` }
    });
    if (res.ok) {
      const data = await res.json();
      if (Array.isArray(data) && data.length > 0) return data;
    }
  } catch (_) {}
  return [];
}

async function saveFbState(state) {
  try {
    await fetch(`${SUPABASE_URL}/rest/v1/site_settings`, {
      method: 'POST',
      headers: {
        'apikey': SUPABASE_KEY,
        'Authorization': `Bearer ${SUPABASE_KEY}`,
        'Content-Type': 'application/json',
        'Prefer': 'resolution=merge-duplicates'
      },
      body: JSON.stringify({
        key: 'fb_bot_state',
        data: state,
        updated_at: new Date().toISOString()
      })
    });
  } catch (_) {}
}

export default async function handler(req, res) {
  res.setHeader('Access-Control-Allow-Origin', '*');
  res.setHeader('Access-Control-Allow-Methods', 'GET, POST, OPTIONS');
  res.setHeader('Access-Control-Allow-Headers', 'Content-Type, Authorization');

  if (req.method === 'OPTIONS') return res.status(200).end();

  try {
    const stateRes = await fetch(`${SUPABASE_URL}/rest/v1/site_settings?key=eq.fb_bot_state&select=data`, {
      headers: { 'apikey': SUPABASE_KEY, 'Authorization': `Bearer ${SUPABASE_KEY}` }
    });
    const rows = stateRes.ok ? await stateRes.json() : [];
    const state = (rows && rows[0] && rows[0].data) || { config: {}, scheduled_posts: [], conversations: [] };

    // ── OTONOM PLANLAMA VE SOCIAL_PUBLISH_QUEUE KUYRUĞUNA EKLEME ─────────────
    const forceCheck = req.query && (req.query.force_check === '1' || req.query.force === '1');
    const selection = await pickNextUnpublishedCatalogItem({ platform: 'facebook', forceCheck });
    if (selection.paused || !selection.item) {
      return res.status(200).json({
        ok: true,
        paused: true,
        reason: selection.reason || 'ALL_PRODUCTS_PUBLISHED',
        message: 'Veritabanındaki tüm ürün ve koleksiyonlar "Yayınlandı" etiketine sahip. Facebook kuyruğu otomatik durduruldu; yeni ürün kontrolü 6 saatlik döngüde devam ediyor.',
        next_check_at: selection.next_check_at,
        auto_resume_interval_hours: selection.auto_resume_interval_hours,
        summary: selection.summary
      });
    }

    const catalog = await fetchProductsCatalog();
    const vis = await fetchShowcaseVisibilityState().catch(() => null);
    const visibleCatalog = vis
      ? catalog.filter(p => p?.slug && !vis.hiddenSlugs.has(p.slug))
      : catalog;
    if (!visibleCatalog || visibleCatalog.length === 0) {
      return res.status(200).json({ ok: true, message: 'Vitrinde yayınlanacak ürün bulunamadı.' });
    }

    const now = new Date();
    // Türkiye Yerel Saati (UTC+3)
    const trOffset = 3 * 60;
    const localNow = new Date(now.getTime() + (trOffset + now.getTimezoneOffset()) * 60000);
    const todayStr = localNow.toISOString().slice(0, 10);
    const currentHHMM = `${String(localNow.getHours()).padStart(2, '0')}:${String(localNow.getMinutes()).padStart(2, '0')}`;

    const defaultSlots = [
      { name: 'fb_slot_1', time: '10:00', type: 'PHOTO_POST', enabled: true },
      { name: 'fb_slot_2', time: '19:30', type: 'FB_REELS',   enabled: true }
    ];
    const slots = getNormalizedPostingSlots(state.config || {}, defaultSlots);
    if (slots.length === 0) {
      return res.status(200).json({ ok: true, skipped: true, reason: 'ALL_SLOTS_DISABLED', message: 'Module 2 üzerinde tüm Facebook yayın saatleri pasif durumda.' });
    }

    const forceType = req.query && req.query.type ? String(req.query.type).toUpperCase() : null;
    let activeSlot = null;

    if (forceType) {
      activeSlot = slots.find(s => s.type === forceType) || { name: 'forced_slot', time: currentHHMM, type: forceType };
    } else {
      for (const s of slots) {
        if (s.last_run_date !== todayStr) {
          activeSlot = s;
          break;
        }
      }
      if (!activeSlot) activeSlot = slots[0];
    }

    const chosenType = activeSlot.type || 'PHOTO_POST';

    const pickedProduct = visibleCatalog.find(p => p.slug === selection.item.slug) || {
      slug: selection.item.slug,
      title: selection.item.title,
      kategori: selection.item.category,
      ana_resim: selection.item.image_url || DEFAULT_MEDIA_FALLBACK
    };

    if (!pickedProduct || !pickedProduct.slug) {
      return res.status(400).json({ ok: false, error: 'Yayınlanmamış ürün seçilemedi veya ürün slug eksik.' });
    }
    await markCatalogItemPublished(pickedProduct.slug, { platform: 'facebook' });

    // Gemini Banana Mimari Üretim Pipeline'ından Varlığı Çek
    let campaign = await GeminiBananaEngine.fetchActiveCampaignFromSupabase('facebook');
    const hasInvalidMedia = c => !c
      || /\.svg(\?.*)?$/i.test(c.post_image_url || '')
      || !c.post_image_url;

    if (!campaign || campaign.product_slug !== pickedProduct.slug || hasInvalidMedia(campaign)) {
      try {
        campaign = await GeminiBananaEngine.buildAndSaveProductCampaign({
          product: pickedProduct,
          apiKey: process.env.GEMINI_API_KEY,
          allowFallback: true
        });
      } catch (genErr) {
        console.error('[Facebook Cron] Gemini Banana görsel üretimi başarısız:', genErr.message);
        return res.status(500).json({
          ok: false,
          error: `Görsel üretimi başarısız: ${genErr.message}`,
          product_slug: pickedProduct.slug
        });
      }
    }

    const isVideo = chosenType === 'VIDEO_REELS' || chosenType === 'REELS' || chosenType === 'FB_REELS';
    const isStory = chosenType === 'FB_STORIES' || chosenType === 'STORIES';
    const isLink = chosenType === 'LINK_CARD';
    const finalType = isVideo ? 'VIDEO_REELS' : (isStory ? 'FB_STORIES' : (isLink ? 'LINK_CARD' : 'PHOTO_POST'));
    const targetMediaUrl = isVideo
      ? (campaign.reels_video_url || campaign.banana_hero_vertical_url || campaign.post_image_url)
      : (isStory ? (campaign.story_image_url || campaign.post_image_url) : campaign.post_image_url);
    const fbCaption = campaign.facebook_caption || campaign.caption;
    const fbHashtags = campaign.facebook_hashtags || campaign.hashtags || '#novafurniture #minimalistmobilya';

    // ── GERÇEK PLANLANAN YAYIN SAATİ HESAPLAMASI ────────────────────────────
    const targetDate = new Date();
    const [slotH, slotM] = (activeSlot.time || '12:00').split(':').map(Number);
    targetDate.setHours(slotH || 12, slotM || 0, 0, 0);
    const scheduledForIso = targetDate.toISOString();

    // ── DETERMINİSTİK IDEMPOTENCY KEY OLUŞTURMA ─────────────────────────────
    const slotCode = (activeSlot.time || '1200').replace(':', '');
    const idempotencyKey = `facebook_${pickedProduct.slug}_${finalType}_${todayStr}_${slotCode}`.toLowerCase();

    // ── SOCIAL_PUBLISH_QUEUE KONTROLÜ VE EKLEME ─────────────────────────────
    const checkRes = await fetch(`${SUPABASE_URL}/rest/v1/social_publish_queue?idempotency_key=eq.${encodeURIComponent(idempotencyKey)}&select=id,status,scheduled_for`, {
      headers: {
        'apikey': SUPABASE_KEY,
        'Authorization': `Bearer ${SUPABASE_KEY}`
      }
    });

    const existingRows = checkRes.ok ? await checkRes.json() : [];
    if (Array.isArray(existingRows) && existingRows.length > 0) {
      console.log(`[Facebook Cron] Idempotency: Görev zaten kuyrukta (${idempotencyKey}), mükerrer eklenmedi.`);
      return res.status(200).json({
        ok: true,
        duplicate_prevented: true,
        idempotency_key: idempotencyKey,
        existing_status: existingRows[0].status,
        scheduled_for: existingRows[0].scheduled_for,
        message: 'Mükerrer görev engellendi; kuyrukta zaten kayıtlı.'
      });
    }

    const queuePayload = {
      platform: 'facebook',
      content_type: finalType,
      slot_label: activeSlot.time || '12:00',
      product_slug: pickedProduct.slug,
      media_url: targetMediaUrl,
      caption: fbCaption,
      hashtags: fbHashtags,
      target_link: 'https://wa.me/905051520594',
      status: 'pending',
      idempotency_key: idempotencyKey,
      scheduled_for: scheduledForIso
    };

    const insertRes = await fetch(`${SUPABASE_URL}/rest/v1/social_publish_queue`, {
      method: 'POST',
      headers: {
        'apikey': SUPABASE_KEY,
        'Authorization': `Bearer ${SUPABASE_KEY}`,
        'Content-Type': 'application/json',
        'Prefer': 'return=representation'
      },
      body: JSON.stringify(queuePayload)
    });

    if (!insertRes.ok) {
      const errTxt = await insertRes.text().catch(() => '');
      console.error('[Facebook Cron] Kuyruğa yazma hatası:', errTxt);
      return res.status(500).json({ ok: false, error: `social_publish_queue ekleme hatası: ${errTxt}` });
    }

    const insertedRows = await insertRes.json().catch(() => []);
    const queueTaskId = insertedRows && insertedRows[0] && insertedRows[0].id;

    // ── ADMİN PANELİ DURUM SENKRONİZASYONU ─────────────────────────────────
    activeSlot.last_run_date = todayStr;
    activeSlot.last_run_time = currentHHMM;

    const panelPostRecord = {
      id: campaign.id,
      queue_task_id: queueTaskId,
      queue_idempotency_key: idempotencyKey,
      media_type: finalType,
      slot_type: chosenType,
      title: campaign.product_title || pickedProduct.title,
      target_link: 'https://wa.me/905051520594',
      caption: fbCaption,
      hashtags: fbHashtags,
      media_url: targetMediaUrl,
      auto_designed: true,
      product_slug: pickedProduct.slug,
      scheduled_for: scheduledForIso,
      status: 'pending', // Admin panelinde 'bekliyor' (pending) görünür
      banana_campaign_id: campaign.id
    };

    if (!Array.isArray(state.scheduled_posts)) state.scheduled_posts = [];
    state.scheduled_posts.unshift(panelPostRecord);
    state.scheduled_posts = state.scheduled_posts.slice(0, 60);
    await saveFbState(state);

    return res.status(200).json({
      ok: true,
      queued: true,
      platform: 'facebook',
      queue_task_id: queueTaskId,
      product_slug: pickedProduct.slug,
      content_type: finalType,
      idempotency_key: idempotencyKey,
      scheduled_for: scheduledForIso,
      status: 'pending',
      media_url: targetMediaUrl
    });
  } catch (err) {
    console.error('Facebook Cron Hatası:', err);
    return res.status(500).json({ ok: false, error: err.message });
  }
}
