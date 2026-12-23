/**
 * NOVA FURNITURE — VPS UNIFIED AUTONOMOUS SCHEDULER (publisher/scheduler.js)
 * ============================================================================
 * MİMARİ İLKELERİ:
 * 1. Tek Yetkili Zamanlama Kaynağı:
 *    Yönetim paneli tarafından Supabase `site_settings` tablosuna yazılan
 *    `insta_bot_state` ve `fb_bot_state` kayıtlarını düzenli olarak okur.
 * 2. Dinamik Algılama (Sıfır Yeniden Başlatma):
 *    Panelden saat veya aktif/pasif durumu değiştirildiğinde, VPS servisi
 *    yeniden başlatılmadan yeni saatleri otomatik olarak uygular.
 * 3. Europe/Istanbul Saat Dilimi Güvencesi:
 *    Sunucu (VPS veya Docker) saati UTC olsa dahi, tüm slot zamanlamaları
 *    kesin olarak Europe/Istanbul (UTC+3) üzerinden hesaplanır.
 * 4. Mükerrer Görev Engelleme & Deterministik Idempotency:
 *    Her slot ve gün için tekil `idempotency_key` üretilir. Aynı slot için
 *    aynı gün ikinci bir görev oluşturulması veritabanı seviyesinde imkansızdır.
 * 5. Akıllı Ürün Dağıtımı:
 *    Katalogdaki ürünlerin format bazında (POST, STORIES, REELS) yayın geçmişi
 *    takip edilir. Henüz yayınlanmamış ürünlere öncelik verilir.
 * 6. Gemini Banana Güvencesi:
 *    Görsel üretiminde Gemini Banana kullanılır. API anahtarı yoksa veya hata
 *    alınırsa sessizce mock üretilmez; gerçek katalog görseline kontrollü fallback yapılır.
 * ============================================================================
 */

import GeminiBananaEngine from './gemini-banana-engine.js';
import CollectionFormatEngine, {
  NOVA_SOCIAL_WHATSAPP_URL,
  buildCatalogEntities,
  buildCollectionPostCaption,
  buildHashtags,
  prepareFormatPayload
} from './collection-format-engine.js';

const DEFAULT_MEDIA_FALLBACK = 'https://cdn.globalkapakmobilya.com/products/bahar-portmanto-ymz9.png';

export async function fetchWebSettingsRows(supabase) {
  try {
    const { data, error } = await supabase
      .from('product_web_settings')
      .select('product_slug, is_visible');
    if (error) return [];
    return Array.isArray(data) ? data : [];
  } catch (_) {
    return [];
  }
}

/**
 * Europe/Istanbul Saat Dilimi Hesaplayıcısı
 * Sunucunun yerel saati ne olursa olsun kesin UTC+3 Türkiye saatini üretir.
 */
export function getIstanbulTime(date = new Date()) {
  const d = date instanceof Date ? date : new Date(date);
  const formatter = new Intl.DateTimeFormat('en-GB', {
    timeZone: 'Europe/Istanbul',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: false
  });

  const parts = formatter.formatToParts(d);
  const get = type => (parts.find(p => p.type === type) || {}).value;

  const yyyy = get('year');
  const mm = get('month');
  const dd = get('day');
  const hours = get('hour') || '00';
  const minutes = get('minute') || '00';
  const seconds = get('second') || '00';

  const dateStr = `${yyyy}-${mm}-${dd}`;
  const timeStr = `${hours}:${minutes}`;

  return {
    dateStr,
    timeStr,
    hours: parseInt(hours, 10),
    minutes: parseInt(minutes, 10),
    seconds: parseInt(seconds, 10),
    isoIstanbul: `${dateStr}T${timeStr}:${seconds}+03:00`
  };
}

/**
 * Belirli bir tarih ve saat için Istanbul bazlı UTC ISO string üretir
 */
export function getIstanbulSlotIso(dateStr, timeStr) {
  const [h, m] = (timeStr || '12:00').split(':').map(x => String(x).padStart(2, '0'));
  // Istanbul UTC+3 olduğundan:
  const targetIsoStr = `${dateStr}T${h}:${m}:00+03:00`;
  const parsed = new Date(targetIsoStr);
  return parsed.toISOString();
}

/**
 * Supabase'den güncel ürün kataloğunu çeker
 */
export async function fetchProductsCatalog(supabase) {
  try {
    const { data, error } = await supabase
      .from('products')
      .select('*')
      .order('created_at', { ascending: false });

    if (error) {
      console.warn('[Scheduler] Ürün kataloğu sorgu hatası:', error.message);
      return [];
    }
    return Array.isArray(data) ? data : [];
  } catch (err) {
    console.warn('[Scheduler] Ürün kataloğu istisnası:', err.message);
    return [];
  }
}

/**
 * Supabase `site_settings` tablosundan platform ayarlarını okur
 */
export async function fetchSiteSetting(supabase, key) {
  try {
    const { data, error } = await supabase
      .from('site_settings')
      .select('data')
      .eq('key', key)
      .maybeSingle();

    if (error) {
      console.warn(`[Scheduler] site_settings(${key}) okunamadı:`, error.message);
      return null;
    }
    return data && data.data ? data.data : null;
  } catch (err) {
    console.warn(`[Scheduler] site_settings(${key}) istisnası:`, err.message);
    return null;
  }
}

/**
 * NOVA Akıllı Ürün Dağıtım Algoritması
 * - Belirtilen platform ve format için henüz paylaşılmamış en yeni ürünü seçer.
 * - Tüm ürünler bu formatta yayınlandıysa döngüyü korumak için en eski yayınlanan veya rastgele seçer.
 */
export function selectProductForPublish({ catalog = [], tracker = {}, targetFormat = 'POST' }) {
  if (!catalog || catalog.length === 0) return null;

  // 1. Henüz bu formatta yayınlanmamış en yeni ürünü bul
  for (const product of catalog) {
    if (!product || !product.slug) continue;
    const publishedFormats = tracker[product.slug] || [];
    if (!publishedFormats.includes(targetFormat)) {
      return {
        product,
        format: targetFormat,
        isCycleFallback: false
      };
    }
  }

  // 2. Tüm ürünler bu formatta yayınlandıysa:
  // En az toplam yayın yapılmış ürünü veya en eski paylaşımı seç
  let leastPublishedProduct = catalog[0];
  let minCount = Infinity;

  for (const product of catalog) {
    if (!product || !product.slug) continue;
    const count = (tracker[product.slug] || []).length;
    if (count < minCount) {
      minCount = count;
      leastPublishedProduct = product;
    }
  }

  return {
    product: leastPublishedProduct || catalog[0],
    format: targetFormat,
    isCycleFallback: true
  };
}

/**
 * Format türünü platform standartlarına eşler
 */
export function normalizeContentType(platform, slotType) {
  const p = String(platform).toLowerCase();
  const t = String(slotType || 'POST').toUpperCase();

  if (p === 'instagram') {
    if (t.includes('CAROUSEL')) return 'CAROUSEL';
    if (t.includes('REEL')) return 'REELS';
    if (t.includes('STOR')) return 'STORIES';
    return 'POST';
  } else if (p === 'facebook') {
    if (t.includes('REEL')) return 'FB_REELS';
    if (t.includes('STOR')) return 'FB_STORIES';
    if (t.includes('LINK')) return 'LINK_CARD';
    return 'PHOTO_POST';
  } else if (p === 'youtube') {
    if (t.includes('COMMUNITY')) return 'COMMUNITY_POST';
    if (t.includes('GUIDE')) return 'SHORTS_GUIDE';
    if (t.includes('SHOWCASE')) return 'SHORTS_SHOWCASE';
    if (t.includes('CNC')) return 'SHORTS_CNC';
    return 'SHORTS';
  } else if (p === 'tiktok') {
    if (t.includes('PHOTO') || t.includes('CAROUSEL')) return 'TIKTOK_PHOTO_CAROUSEL';
    return 'VIDEO';
  }
  return t;
}

/**
 * Görev için medya URL'i ve açıklama metnini hazırlar
 */
export async function prepareTaskPayload({ platform, slot, product, geminiApiKey = null }) {
  const contentType = normalizeContentType(platform, slot.type);
  const safeSlug = product.slug;
  const imageFallback = product.ana_resim && /^https?:\/\//.test(product.ana_resim)
    ? product.ana_resim
    : DEFAULT_MEDIA_FALLBACK;

  let mediaUrl = imageFallback;
  let caption = GeminiBananaEngine.generateNovaLuxuryCaption
    ? GeminiBananaEngine.generateNovaLuxuryCaption(product, platform)
    : `✨ ${product.title || 'Nova Furniture Özel Tasarım Koleksiyonu'} — Mekanınıza değer katan minimalist çizgiler ve kusursuz işçilik.`;
  let hashtags = GeminiBananaEngine.buildProductHashtags
    ? GeminiBananaEngine.buildProductHashtags(product, platform)
    : '#novafurniture #minimalistmobilya #luxuryfurniture #icmimari #ozelolcumobilya';
  let targetLink = contentType === 'LINK_CARD' ? (slot.target_link || NOVA_SOCIAL_WHATSAPP_URL) : null;
  let prompt = GeminiBananaEngine.buildGeminiBananaPrompt
    ? GeminiBananaEngine.buildGeminiBananaPrompt(product)
    : '';

  // Gemini Ücretsiz Katman & Stüdyo Motoru — Her zaman 1080x1080 ve 1080x1920 görselleri üretir
  try {
    const campaign = await GeminiBananaEngine.buildAndSaveProductCampaign({
      product,
      apiKey: geminiApiKey,
      allowFallback: true
    });

    if (campaign) {
      if (platform === 'facebook') {
        if (campaign.facebook_caption || campaign.caption) caption = campaign.facebook_caption || campaign.caption;
        if (campaign.facebook_hashtags || campaign.hashtags) hashtags = campaign.facebook_hashtags || campaign.hashtags;
      } else if (platform === 'youtube') {
        if (campaign.youtube_caption || campaign.caption) caption = campaign.youtube_caption || campaign.caption;
        if (campaign.youtube_hashtags || campaign.hashtags) hashtags = campaign.youtube_hashtags || campaign.hashtags;
      } else {
        if (campaign.caption) caption = campaign.caption;
        if (campaign.hashtags) hashtags = campaign.hashtags;
      }
      if (campaign.prompt) prompt = campaign.prompt;

      if (platform === 'youtube') {
        mediaUrl = campaign.story_image_url || campaign.reels_video_url || imageFallback;
      } else if (contentType === 'REELS' || contentType === 'FB_REELS') {
        mediaUrl = campaign.reels_video_url || campaign.post_image_url || imageFallback;
      } else if (contentType === 'STORIES' || contentType === 'FB_STORIES') {
        mediaUrl = campaign.story_image_url || campaign.post_image_url || imageFallback;
      } else {
        mediaUrl = campaign.post_image_url || imageFallback;
      }
    }
  } catch (genErr) {
    console.warn(`[Scheduler] Görsel kampanya üretimi fallback'e geçti: ${genErr.message}`);
    mediaUrl = imageFallback;
  }

  // Meta API SVG formatını desteklemez; SVG gelirse daima PNG fallback kullan
  if (/\.svg(\?.*)?$/i.test(mediaUrl)) {
    mediaUrl = imageFallback;
  }

  return {
    contentType,
    mediaUrl,
    caption,
    hashtags,
    targetLink,
    prompt
  };
}

/**
 * Tekil slotun yayın zamanı gelip gelmediğini kontrol eder ve gerekiyorsa kuyruğa ekler
 */
export async function checkAndEnqueueSlot({
  supabase,
  platform,
  slot,
  istanbulNow,
  catalog,
  geminiApiKey = null
}) {
  const isEnabled = slot.enabled !== false && slot.active !== false;
  if (!isEnabled) {
    return { status: 'skipped', reason: 'SLOT_DISABLED' };
  }

  const slotTime = (slot.time || '').trim();
  if (!slotTime || !slotTime.includes(':')) {
    return { status: 'skipped', reason: 'INVALID_SLOT_TIME' };
  }

  const { dateStr, timeStr } = istanbulNow;

  // Saat eşleşme kontrolü: Mevcut dakika slot dakikasıyla (veya 2 dk gecikme toleransıyla) eşleşiyor mu?
  const [sh, sm] = slotTime.split(':').map(Number);
  const [ch, cm] = timeStr.split(':').map(Number);
  const diffMinutes = (ch * 60 + cm) - (sh * 60 + sm);
  const isTimeMatched = (timeStr === slotTime) || (diffMinutes >= 0 && diffMinutes <= 2);
  if (!isTimeMatched) {
    return { status: 'skipped', reason: 'TIME_NOT_MATCHED', expected: slotTime, current: timeStr };
  }

  // Bugün bu platform için zaten planlanmış görev(ler) var mı?
  const slotCode = slotTime.replace(':', '');
  const dayStartIso = getIstanbulSlotIso(dateStr, '00:00');
  const dayEndIso = getIstanbulSlotIso(dateStr, '23:59');

  const { data: existingDayTasks, error: checkError } = await supabase
    .from('social_publish_queue')
    .select('id, idempotency_key, slot_label, status, scheduled_for')
    .eq('platform', platform)
    .gte('scheduled_for', dayStartIso)
    .lte('scheduled_for', dayEndIso);

  if (checkError) {
    console.warn(`[Scheduler] Kuyruk kontrol hatası (${platform} ${slotTime}):`, checkError.message);
    return { status: 'error', error: checkError.message };
  }

  const hasExactSlot = Array.isArray(existingDayTasks) && existingDayTasks.some(t => t.slot_label === slotTime);
  const hasCampaignDayPlan = Array.isArray(existingDayTasks) && existingDayTasks.some(t => /_(IG|FB)_/i.test(t.slot_label || ''));
  if (hasExactSlot || hasCampaignDayPlan) {
    // Bugün zaten bu slot veya günlük 3'lü kampanya planı kuyrukta mevcut, mükerrer oluşturma!
    return {
      status: 'skipped',
      reason: 'ALREADY_QUEUED_TODAY',
      existingId: existingDayTasks[0].id,
      idempotencyKey: existingDayTasks[0].idempotency_key
    };
  }

  // Yayınlanacak ürünü seç
  const trackerKey = `${platform}_published_tracker`;
  const tracker = (await fetchSiteSetting(supabase, trackerKey)) || {};
  const selected = selectProductForPublish({
    catalog,
    tracker,
    targetFormat: normalizeContentType(platform, slot.type)
  });

  if (!selected || !selected.product) {
    return { status: 'error', error: 'Katalogda uygun ürün bulunamadı' };
  }

  const pickedProduct = selected.product;
  const scheduledForIso = getIstanbulSlotIso(dateStr, slotTime);

  // Eğer seçilen öğe bir KOLEKSİYON ise ve platform Instagram ise:
  // Modül 8 ayarlarıyla (seçilen müzik ve tema ile) 3'lü Grid Kampanyasını (1. MO -> 2. GA -> 3. BER) sırayla kuyruğa ekle!
  if (platform === 'instagram' && pickedProduct.kind === 'collection') {
    const baseMs = new Date(scheduledForIso).getTime();
    const hashtags = buildHashtags(pickedProduct, 'instagram');
    const tripletPlan = [
      {
        postKey: 'post03',
        postIndex: 3,
        contentType: 'REELS',
        slotLabel: `${slotTime}_IG_1_MO`,
        offsetMs: 0
      },
      {
        postKey: 'post02',
        postIndex: 2,
        contentType: 'CAROUSEL',
        slotLabel: `${slotTime}_IG_2_GA`,
        offsetMs: 90 * 1000
      },
      {
        postKey: 'post01',
        postIndex: 1,
        contentType: 'REELS',
        slotLabel: `${slotTime}_IG_3_BER`,
        offsetMs: 180 * 1000
      }
    ];

    const records = tripletPlan.map(step => ({
      platform: 'instagram',
      content_type: step.contentType,
      slot_label: step.slotLabel,
      product_slug: pickedProduct.slug,
      media_url: `auto_render_3post:${pickedProduct.slug}:${step.postKey}`,
      caption: buildCollectionPostCaption(pickedProduct, step.postIndex, 'instagram'),
      hashtags,
      target_link: null,
      status: 'pending',
      idempotency_key: `instagram_${pickedProduct.slug}_3grid_${step.postKey}_${dateStr}_${slotCode}`.toLowerCase(),
      scheduled_for: new Date(baseMs + step.offsetMs).toISOString()
    }));

    const { data: insertedRows, error: colInsertErr } = await supabase
      .from('social_publish_queue')
      .insert(records)
      .select('id, idempotency_key, scheduled_for, status');

    if (colInsertErr) {
      if (colInsertErr.code === '23505') {
        console.log(`[Scheduler Idempotency] 3'lü koleksiyon görevi zaten mevcut: ${pickedProduct.slug}`);
        return { status: 'skipped', reason: 'DUPLICATE_IDEMPOTENCY_KEY' };
      }
      console.error(`[Scheduler] 3'lü koleksiyon görevi kuyruğa eklenemedi:`, colInsertErr.message);
      return { status: 'error', error: colInsertErr.message };
    }

    if (!tracker[pickedProduct.slug]) tracker[pickedProduct.slug] = [];
    for (const fmt of ['REELS', 'CAROUSEL', 'POST']) {
      if (!tracker[pickedProduct.slug].includes(fmt)) tracker[pickedProduct.slug].push(fmt);
    }
    try {
      await supabase.from('site_settings').upsert({
        key: trackerKey,
        data: tracker,
        updated_at: new Date().toISOString()
      });
    } catch (_) {}

    console.log(
      `[Scheduler 3'lü Koleksiyon Kuyruğa Eklendi] Koleksiyon: ${pickedProduct.slug} | Müzik: ${pickedProduct.prefs?.music || 'auto'} | Görev Sayısı: ${insertedRows?.length || 3}`
    );

    return {
      status: 'enqueued',
      task: insertedRows?.[0] || null,
      tasks: insertedRows || []
    };
  }

  let taskPayload;
  try {
    taskPayload = await prepareFormatPayload({
      supabase,
      platform,
      slotFormat: slot.type,
      entity: pickedProduct,
      geminiApiKey,
      log: console.log
    });
  } catch (fmtErr) {
    console.warn(`[Format Engine Fallback] ${pickedProduct.slug}: ${fmtErr.message}`);
    taskPayload = await prepareTaskPayload({
      platform,
      slot,
      product: pickedProduct.raw || pickedProduct,
      geminiApiKey
    });
  }

  const idempotencyKey = `${platform}_${pickedProduct.slug}_${taskPayload.contentType}_${dateStr}_${slotCode}`.toLowerCase();

  const queueRecord = {
    platform,
    content_type: taskPayload.contentType,
    slot_label: slotTime,
    product_slug: pickedProduct.slug,
    media_url: taskPayload.mediaUrl,
    caption: taskPayload.caption,
    hashtags: taskPayload.hashtags,
    target_link: taskPayload.targetLink || null,
    status: 'pending',
    idempotency_key: idempotencyKey,
    scheduled_for: scheduledForIso
  };

  const { data: inserted, error: insertError } = await supabase
    .from('social_publish_queue')
    .insert([queueRecord])
    .select('id, idempotency_key, scheduled_for, status')
    .single();

  if (insertError) {
    if (insertError.code === '23505') {
      // Unique constraint ihlali (idempotency engeli): Başka bir döngü tarafından eklenmiş
      console.log(`[Scheduler Idempotency] Mükerrer görev engellendi: ${idempotencyKey}`);
      return { status: 'skipped', reason: 'DUPLICATE_IDEMPOTENCY_KEY', idempotencyKey };
    }
    console.error(`[Scheduler] Görev kuyruğa eklenemedi (${platform}):`, insertError.message);
    return { status: 'error', error: insertError.message };
  }

  // Tracker'ı güncelle
  if (!tracker[pickedProduct.slug]) tracker[pickedProduct.slug] = [];
  if (!tracker[pickedProduct.slug].includes(taskPayload.contentType)) {
    tracker[pickedProduct.slug].push(taskPayload.contentType);
    try {
      await supabase.from('site_settings').upsert({
        key: trackerKey,
        data: tracker,
        updated_at: new Date().toISOString()
      });
    } catch (_) {}
  }

  console.log(
    `[Scheduler Görev Oluşturuldu] Platform: ${platform} | Slot: ${slotTime} | Ürün: ${pickedProduct.slug} | Tür: ${taskPayload.contentType} | Kuyruk ID: ${inserted.id} | Planlanan: ${scheduledForIso}`
  );

  return {
    status: 'enqueued',
    task: inserted
  };
}

/**
 * Instagram için `social_publish_registry` (Yayınlandı / Yayınlanmadı + 6 saatlik auto-pause)
 * tablosunu okuyup güncel katalog ile senkronize eder.
 */
async function syncAndPickInstagramRegistryItem(supabase, activeCatalog) {
  const nowMs = Date.now();
  const nowIso = new Date(nowMs).toISOString();
  const regData = (await fetchSiteSetting(supabase, 'social_publish_registry')) || {};
  const registry = {
    items: (regData.items && typeof regData.items === 'object' && !Array.isArray(regData.items)) ? regData.items : {},
    queue_paused: Boolean(regData.queue_paused),
    pause_reason: regData.pause_reason || null,
    paused_at: regData.paused_at || null,
    last_new_product_check_at: regData.last_new_product_check_at || null,
    auto_resume_interval_hours: Number(regData.auto_resume_interval_hours) || 6,
    next_check_at: regData.next_check_at || null
  };

  if (registry.queue_paused && registry.next_check_at) {
    const nextMs = new Date(registry.next_check_at).getTime();
    if (!Number.isNaN(nextMs) && nowMs < nextMs) {
      return { paused: true, next_check_at: registry.next_check_at, item: null, registry };
    }
  }

  const nextItems = {};
  for (const entity of (activeCatalog || [])) {
    if (!entity?.slug) continue;
    const prev = registry.items[entity.slug];
    nextItems[entity.slug] = {
      slug: entity.slug,
      title: entity.title || entity.slug,
      entity_type: entity.kind === 'collection' ? 'collection' : 'product',
      category: entity.category || (entity.kind === 'collection' ? 'Koleksiyon' : 'Ürün'),
      image_url: entity.heroImage || entity.raw?.ana_resim || '',
      status: prev?.status === 'published' ? 'published' : 'unpublished',
      published_at: prev?.published_at || null,
      published_platforms: Array.isArray(prev?.published_platforms) ? prev.published_platforms : [],
      queue_task_id: prev?.queue_task_id || null
    };
  }

  const allValues = Object.values(nextItems);
  const unpublishedList = allValues.filter(i => i.status === 'unpublished');
  const queuePaused = allValues.length === 0 || unpublishedList.length === 0;
  const intervalMs = (registry.auto_resume_interval_hours || 6) * 60 * 60 * 1000;

  const updatedRegistry = {
    items: nextItems,
    queue_paused: queuePaused,
    pause_reason: allValues.length === 0 ? 'CATALOG_EMPTY' : (unpublishedList.length === 0 ? 'ALL_PRODUCTS_PUBLISHED' : null),
    paused_at: queuePaused ? (registry.paused_at || nowIso) : null,
    last_new_product_check_at: nowIso,
    auto_resume_interval_hours: registry.auto_resume_interval_hours || 6,
    next_check_at: queuePaused ? new Date(nowMs + intervalMs).toISOString() : null,
    updated_at: nowIso
  };

  try {
    await supabase.from('site_settings').upsert({
      key: 'social_publish_registry',
      data: updatedRegistry,
      updated_at: nowIso
    });
  } catch (_) {}

  if (queuePaused || unpublishedList.length === 0) {
    return { paused: true, next_check_at: updatedRegistry.next_check_at, item: null, registry: updatedRegistry };
  }

  // Koleksiyonlara öncelik ver
  const preferred = unpublishedList.find(i => i.entity_type === 'collection') || unpublishedList[0];
  const matchedEntity = activeCatalog.find(e => e.slug === preferred.slug) || null;
  return { paused: false, item: preferred, entity: matchedEntity, registry: updatedRegistry };
}

/**
 * Instagram için kuyruk boşsa bir sonraki 'Yayınlanmamış' koleksiyonu
 * panelde kayıtlı 3 slot saatine (MO Reels, GA Carousel, BER Reels) göre sıraya alır.
 */
async function ensureInstagramRegistryPlan({ supabase, instaSlots, activeCatalog, istanbulNow }) {
  const { data: pendingRows, error: qErr } = await supabase
    .from('social_publish_queue')
    .select('id, product_slug, scheduled_for')
    .eq('platform', 'instagram')
    .eq('status', 'pending')
    .limit(5);

  if (qErr || (Array.isArray(pendingRows) && pendingRows.length > 0)) {
    return { status: 'skipped', reason: 'QUEUE_HAS_PENDING_TASKS' };
  }

  const pick = await syncAndPickInstagramRegistryItem(supabase, activeCatalog);
  if (pick.paused || !pick.entity) {
    return { status: 'paused', reason: pick.registry?.pause_reason || 'ALL_PRODUCTS_PUBLISHED' };
  }

  const enabledSlots = (Array.isArray(instaSlots) ? instaSlots : []).filter(s => s && s.enabled !== false && s.active !== false && s.time);
  const t0 = enabledSlots[0]?.time || '10:00';
  const t1 = enabledSlots[1]?.time || '14:30';
  const t2 = enabledSlots[2]?.time || '20:00';

  const { dateStr, timeStr } = istanbulNow;
  const [h0, m0] = t0.split(':').map(Number);
  const [ch, cm] = timeStr.split(':').map(Number);
  const passedToday = (ch * 60 + cm) > (h0 * 60 + m0 + 15);
  const targetDateStr = passedToday
    ? new Date(new Date(`${dateStr}T12:00:00+03:00`).getTime() + 86400000).toISOString().slice(0, 10)
    : dateStr;

  const pickedProduct = pick.entity;
  const cache = (await fetchSiteSetting(supabase, 'module2_render_cache')) || {};
  const cacheKey = Object.keys(cache)
    .filter(k => k.startsWith(`${pickedProduct.slug}:three_post_v3:`))
    .sort((a, b) => String(cache[b]?.created_at || '').localeCompare(String(cache[a]?.created_at || '')))[0];
  const cachedCampaign = cacheKey ? cache[cacheKey] : null;
  const hasCached = Boolean(cachedCampaign?.post01 && cachedCampaign?.post02 && cachedCampaign?.post03);
  const hashtags = buildHashtags(pickedProduct, 'instagram');

  if (pickedProduct.kind === 'collection' || hasCached) {
    const tripletDefs = [
      { postKey: 'post03', postIndex: 3, contentType: 'REELS', slotLabel: `${t0}_IG_1_MO`, time: t0, post: cachedCampaign?.post03 },
      { postKey: 'post02', postIndex: 2, contentType: 'CAROUSEL', slotLabel: `${t1}_IG_2_GA`, time: t1, post: cachedCampaign?.post02 },
      { postKey: 'post01', postIndex: 1, contentType: 'REELS', slotLabel: `${t2}_IG_3_BER`, time: t2, post: cachedCampaign?.post01 }
    ];

    const records = tripletDefs.map(step => ({
      platform: 'instagram',
      content_type: step.contentType,
      slot_label: step.slotLabel,
      product_slug: pickedProduct.slug,
      media_url: (step.post && (step.post.mediaUrlWithCover || step.post.mediaUrl || step.post.videoUrl)) || `auto_render_3post:${pickedProduct.slug}:${step.postKey}`,
      caption: (step.post && step.post.caption) || buildCollectionPostCaption(pickedProduct, step.postIndex, 'instagram'),
      hashtags: (step.post && step.post.hashtags) || hashtags,
      target_link: null,
      status: 'pending',
      idempotency_key: `instagram_${pickedProduct.slug}_3grid_${step.postKey}_${targetDateStr}`.toLowerCase(),
      scheduled_for: getIstanbulSlotIso(targetDateStr, step.time)
    }));

    const { error: insErr } = await supabase
      .from('social_publish_queue')
      .upsert(records, { onConflict: 'idempotency_key', ignoreDuplicates: true });

    if (insErr) {
      console.warn(`[Scheduler] Instagram 3'lü plan ekleme hatası:`, insErr.message);
      return { status: 'error', error: insErr.message };
    }

    console.log(`[Scheduler] Instagram 3'lü Grid sıraya alındı: ${pickedProduct.slug} (${targetDateStr} | ${t0} / ${t1} / ${t2} | Render: ${hasCached ? 'Hazır' : 'Otomatik Render Bekleniyor'})`);
    return { status: 'enqueued_triplet', slug: pickedProduct.slug, scheduled_date: targetDateStr };
  }

  return { status: 'skipped', reason: 'NO_COLLECTION_MATCH' };
}

/**
 * Tek bir otonom zamanlayıcı döngüsü
 */
export async function runSchedulerCycle(supabase, stateCache = {}, geminiApiKey = null) {
  const istanbulNow = getIstanbulTime();
  const [catalog, extStore, transformSettings, webSettingsRows] = await Promise.all([
    fetchProductsCatalog(supabase),
    fetchSiteSetting(supabase, 'module7_extended_catalog'),
    fetchSiteSetting(supabase, 'product_transform_settings'),
    fetchWebSettingsRows(supabase)
  ]);
  const entities = buildCatalogEntities(catalog, extStore, transformSettings, webSettingsRows);
  // Yalnızca vitrinde görünür ürünler/koleksiyonlar aktif katalogda yer alır (ham DB listesine düşülmez).
  const activeCatalog = Array.isArray(entities) ? entities : [];

  // 1. INSTAGRAM AYARLARI KONTROLÜ (Merkezi Yayın Etiketi + 3'lü Grid Zamanlayıcı)
  const instaState = await fetchSiteSetting(supabase, 'insta_bot_state');
  const instaSlots = (instaState && instaState.config && instaState.config.posting_slots) || [
    { type: 'REELS', time: '10:00', enabled: true },
    { type: 'POST', time: '14:30', enabled: true },
    { type: 'STORIES', time: '20:00', enabled: true }
  ];

  // Ayar değişikliği algılama (Dinamik loglama)
  const currentInstaSlotsSig = JSON.stringify(instaSlots);
  if (stateCache.instaSlotsSig && stateCache.instaSlotsSig !== currentInstaSlotsSig) {
    console.log(`[Scheduler Dinamik Güncelleme] Instagram slot ayarları güncellendi:`, instaSlots);
  }
  stateCache.instaSlotsSig = currentInstaSlotsSig;

  try {
    await ensureInstagramRegistryPlan({ supabase, instaSlots, activeCatalog, istanbulNow });
  } catch (igPlanErr) {
    console.warn(`[Scheduler Instagram Plan Hatası]:`, igPlanErr.message);
  }

  // 2. FACEBOOK AYARLARI KONTROLÜ
  const fbState = await fetchSiteSetting(supabase, 'fb_bot_state');
  const fbAutoEnabled = !fbState?.config || fbState.config.auto_publish_enabled !== false;
  const fbSlots = (fbState && fbState.config && fbState.config.posting_slots) || [
    { type: 'PHOTO_POST', time: '10:00', active: true, label: "6'lı Koleksiyon Carousel" },
    { type: 'FB_REELS', time: '19:30', active: true, label: 'Facebook Reels' }
  ];

  const currentFbSlotsSig = JSON.stringify(fbSlots);
  if (stateCache.fbSlotsSig && stateCache.fbSlotsSig !== currentFbSlotsSig) {
    console.log(`[Scheduler Dinamik Güncelleme] Facebook slot ayarları güncellendi:`, fbSlots);
  }
  stateCache.fbSlotsSig = currentFbSlotsSig;

  if (fbAutoEnabled) {
    for (const slot of fbSlots) {
      try {
        await checkAndEnqueueSlot({
          supabase,
          platform: 'facebook',
          slot: {
            ...slot,
            enabled: slot.active !== false && slot.enabled !== false
          },
          istanbulNow,
          catalog: activeCatalog,
          geminiApiKey
        });
      } catch (err) {
        console.warn(`[Scheduler Facebook Slot Hatası] ${slot.time}:`, err.message);
      }
    }
  }

  // 3. YOUTUBE SHORTS AYARLARI KONTROLÜ (Yalnızca panelde otomatik yayın açıksa ve YouTube token varsa kuyruğa alır)
  const ytState = await fetchSiteSetting(supabase, 'yt_bot_state');
  const ytAutoEnabled = ytState?.config?.auto_publish_enabled === true && Boolean(process.env.YOUTUBE_REFRESH_TOKEN);
  const ytSlots = (ytState && ytState.config && ytState.config.posting_slots) || [
    { type: 'SHORTS_COLLECTION', time: '11:00', active: true, label: 'Koleksiyon Shorts' },
    { type: 'SHORTS_CNC', time: '16:00', active: true, label: 'Parça Detay Shorts' },
    { type: 'SHORTS_SHOWROOM', time: '20:30', active: true, label: 'Akşam Prime Shorts' }
  ];

  const currentYtSlotsSig = JSON.stringify(ytSlots);
  if (stateCache.ytSlotsSig && stateCache.ytSlotsSig !== currentYtSlotsSig) {
    console.log(`[Scheduler Dinamik Güncelleme] YouTube slot ayarları güncellendi:`, ytSlots);
  }
  stateCache.ytSlotsSig = currentYtSlotsSig;

  if (ytAutoEnabled) {
    for (const slot of ytSlots) {
      try {
        await checkAndEnqueueSlot({
          supabase,
          platform: 'youtube',
          slot: {
            ...slot,
            enabled: slot.active !== false && slot.enabled !== false
          },
          istanbulNow,
          catalog: activeCatalog,
          geminiApiKey
        });
      } catch (err) {
        console.warn(`[Scheduler YouTube Slot Hatası] ${slot.time}:`, err.message);
      }
    }
  }

  // 4. TIKTOK AYARLARI KONTROLÜ (Yalnızca TikTok API tokenları ve oto-yayın aktifse kuyruğa alır)
  const ttState = await fetchSiteSetting(supabase, 'tt_bot_state');
  const ttAutoEnabled = ttState?.config?.auto_publish_enabled === true && Boolean(process.env.TIKTOK_ACCESS_TOKEN && process.env.TIKTOK_OPEN_ID);
  const ttSlots = (ttState && ttState.config && ttState.config.posting_slots) || [
    { type: 'TT_COLLECTION', time: '12:00', active: true, label: 'Öğle TikTok Keşfet' },
    { type: 'TT_DETAIL', time: '17:30', active: true, label: 'İkindi Parça Detay' },
    { type: 'TT_PRIME', time: '21:00', active: true, label: 'Akşam Prime Keşfet' }
  ];

  const currentTtSlotsSig = JSON.stringify(ttSlots);
  if (stateCache.ttSlotsSig && stateCache.ttSlotsSig !== currentTtSlotsSig) {
    console.log(`[Scheduler Dinamik Güncelleme] TikTok slot ayarları güncellendi:`, ttSlots);
  }
  stateCache.ttSlotsSig = currentTtSlotsSig;

  if (ttAutoEnabled) {
    for (const slot of ttSlots) {
      try {
        await checkAndEnqueueSlot({
          supabase,
          platform: 'tiktok',
          slot: {
            ...slot,
            enabled: slot.active !== false && slot.enabled !== false
          },
          istanbulNow,
          catalog: activeCatalog,
          geminiApiKey
        });
      } catch (err) {
        console.warn(`[Scheduler TikTok Slot Hatası] ${slot.time}:`, err.message);
      }
    }
  }

  return {
    istanbulNow,
    instaSlotsCount: instaSlots.length,
    fbSlotsCount: fbSlots.length,
    ytSlotsCount: ytSlots.length,
    ttSlotsCount: ttSlots.length
  };
}

/**
 * VPS Scheduler Sürecini Başlatır
 */
export function startAutonomousScheduler(supabase, intervalMs = 30000, geminiApiKey = null) {
  const stateCache = {};
  console.log(`[Nova Scheduler Engine] Başlatıldı. Döngü aralığı: ${intervalMs / 1000} sn. Saat dilimi: Europe/Istanbul (UTC+3)`);

  const runSafeCycle = async () => {
    try {
      await runSchedulerCycle(supabase, stateCache, geminiApiKey);
    } catch (cycleErr) {
      console.error('[Scheduler Döngü Hatası]:', cycleErr.message);
    }
  };

  // İlk döngüyü hemen başlat
  runSafeCycle();
  const intervalHandle = setInterval(runSafeCycle, intervalMs);

  return {
    stop: () => {
      console.log('[Scheduler Engine] Durduruldu.');
      clearInterval(intervalHandle);
    }
  };
}
