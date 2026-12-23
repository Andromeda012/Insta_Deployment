// ============================================================================
// GLOBAL KAPAK MOBİLYA — SOSYAL MEDYA YAYIN ETİKETİ (YAYINLANDI / YAYINLANMADI)
// VE OTOMATİK DURAKLATMA / 6 SAATLİK YENİ ÜRÜN KONTROL MOTORU
// ============================================================================

const SUPABASE_URL = (process.env.SUPABASE_URL || 'https://vrfujrpsjzqjthaqdalx.supabase.co').replace(/\/+$/, '');
const REGISTRY_KEY = 'social_publish_registry';
export const AUTO_RESUME_INTERVAL_HOURS = 6;
const AUTO_RESUME_INTERVAL_MS = AUTO_RESUME_INTERVAL_HOURS * 60 * 60 * 1000;

const PIECE_SLUG_RE = /-(?:6-kapili-dolap|5-kapili-dolap|4-kapili-dolap|3-kapili-dolap|komodin|sifonyer|kucuk-kahve-kosesi|orta-kahve-kosesi|buyuk-kahve-kosesi|main-bed|wardrobe|nightstand|dresser|vanity|mirror|bed|dolap|parca|part)-\d+$/i;
const PIECE_SKU_RE = /-(?:P\d+|parca|piece)$/i;

/**
 * Kuyruk görevinin hangi Instagram hesabına ('mobilya' | 'kapak') ait olduğunu belirler.
 * DB platform CHECK constraint ('instagram','facebook','tiktok','youtube') korunur.
 */
export function resolveInstagramAccountProfile(task = {}) {
  const explicit = String(task?.account_profile || '').toLowerCase();
  if (explicit === 'kapak' || explicit === 'mobilya') return explicit;
  const idem = String(task?.idempotency_key || '').toLowerCase();
  const slot = String(task?.slot_label || '').toUpperCase();
  const slug = String(task?.product_slug || '').toLowerCase();
  if (/^(?:ig_kapak_|instagram_kapak_)/.test(idem) || slot.includes('KAPAK') || slug.startsWith('kapak-')) {
    return 'kapak';
  }
  return 'mobilya';
}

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

export async function readSocialPublishRegistry() {
  const res = await sbFetch(`/rest/v1/site_settings?key=eq.${REGISTRY_KEY}&select=data,updated_at&limit=1`);
  const d = (res.ok && Array.isArray(res.data) && res.data[0]?.data) ? res.data[0].data : null;
  return {
    items: (d && typeof d.items === 'object' && !Array.isArray(d.items)) ? d.items : {},
    queue_paused: Boolean(d?.queue_paused),
    pause_reason: d?.pause_reason || null,
    paused_at: d?.paused_at || null,
    last_new_product_check_at: d?.last_new_product_check_at || null,
    auto_resume_interval_hours: Number(d?.auto_resume_interval_hours) || AUTO_RESUME_INTERVAL_HOURS,
    next_check_at: d?.next_check_at || null,
    updated_at: d?.updated_at || null
  };
}

export async function writeSocialPublishRegistry(registry) {
  const now = new Date().toISOString();
  const payload = {
    ...registry,
    auto_resume_interval_hours: registry.auto_resume_interval_hours || AUTO_RESUME_INTERVAL_HOURS,
    updated_at: now
  };
  await sbFetch('/rest/v1/site_settings', {
    method: 'POST',
    headers: { Prefer: 'resolution=merge-duplicates,return=minimal' },
    body: JSON.stringify({ key: REGISTRY_KEY, data: payload, updated_at: now })
  });
  return payload;
}

function isFlagVisible(v) {
  if (v === false) return false;
  if (typeof v === 'string' && v.trim().toLowerCase() === 'false') return false;
  return true;
}

export function isItemVisibleInShowcase({ slug = '', col = null, product = null, meta = null, webSetting = null, hiddenSlugs = null } = {}) {
  if (col && (!isFlagVisible(col.is_visible) || !isFlagVisible(col.web_gorunur))) return false;
  if (product && (!isFlagVisible(product.web_gorunur) || !isFlagVisible(product.is_visible))) return false;
  if (meta && (!isFlagVisible(meta.is_visible) || !isFlagVisible(meta.web_gorunur))) return false;
  if (webSetting && !isFlagVisible(webSetting.is_visible)) return false;
  const resolvedSlug = String(slug || product?.slug || col?.slug || webSetting?.product_slug || '').trim();
  if (resolvedSlug && hiddenSlugs instanceof Set) {
    if (hiddenSlugs.has(resolvedSlug)) return false;
    for (const hiddenSlug of hiddenSlugs) {
      if (hiddenSlug && resolvedSlug.startsWith(`${hiddenSlug}-`)) return false;
    }
  }
  return true;
}

export function computeShowcaseVisibilityMaps({ rawProducts = [], extStore = {}, wsRows = [] } = {}) {
  const collections = Array.isArray(extStore.collections) ? extStore.collections : [];
  const doorModels = Array.isArray(extStore.door_models) ? extStore.door_models : [];
  const productMeta = (extStore.product_meta && typeof extStore.product_meta === 'object') ? extStore.product_meta : {};

  const prodBySlug = new Map(rawProducts.filter(p => p?.slug).map(p => [p.slug, p]));
  const wsMap = new Map(wsRows.filter(w => w?.product_slug).map(w => [w.product_slug, w]));
  const colBySlug = new Map(collections.filter(c => c?.slug).map(c => [c.slug, c]));
  const doorBySlug = new Map(doorModels.filter(d => d?.slug).map(d => [d.slug, d]));

  const visibleSlugs = new Set();
  const hiddenSlugs = new Set();
  const hiddenParentSlugs = new Set();

  for (const col of collections) {
    if (!col?.slug) continue;
    const colVisible = isItemVisibleInShowcase({
      col,
      product: prodBySlug.get(col.slug) || null,
      meta: productMeta[col.slug] || null,
      webSetting: wsMap.get(col.slug) || null
    });
    if (!colVisible) {
      hiddenParentSlugs.add(col.slug);
      hiddenSlugs.add(col.slug);
      for (const piece of Array.isArray(col.pieces) ? col.pieces : []) {
        const pSlug = String(piece?.product_slug || piece?.slug || '').trim();
        if (pSlug) hiddenSlugs.add(pSlug);
      }
    }
  }

  const allSlugs = new Set([
    ...prodBySlug.keys(),
    ...colBySlug.keys(),
    ...doorBySlug.keys(),
    ...Object.keys(productMeta),
    ...wsMap.keys()
  ]);

  for (const slug of allSlugs) {
    const ownedByHiddenCollection = hiddenSlugs.has(slug) ||
      Array.from(hiddenParentSlugs).some((parentSlug) => slug === parentSlug || slug.startsWith(`${parentSlug}-`));
    const visible = !ownedByHiddenCollection && isItemVisibleInShowcase({
      slug,
      col: colBySlug.get(slug) || null,
      product: prodBySlug.get(slug) || null,
      meta: productMeta[slug] || doorBySlug.get(slug) || null,
      webSetting: wsMap.get(slug) || null
    });
    if (visible) visibleSlugs.add(slug);
    else hiddenSlugs.add(slug);
  }

  return {
    rawProducts,
    extStore,
    collections,
    doorModels,
    productMeta,
    prodBySlug,
    wsMap,
    visibleSlugs,
    hiddenSlugs
  };
}

/**
 * Canlı web vitrinindeki ürün/koleksiyon görünürlük kümesini döner.
 * Kuyruktaki veya Story havuzundaki bir öğenin sonradan vitrinden kaldırılıp kaldırılmadığını doğrulamak için kullanılır.
 */
export async function fetchShowcaseVisibilityState() {
  const [prodsRes, extRes, wsRes] = await Promise.all([
    sbFetch('/rest/v1/products?select=slug,title,sku,kategori,ana_resim,web_gorunur,created_at&order=created_at.desc'),
    sbFetch('/rest/v1/site_settings?key=eq.module7_extended_catalog&select=data&limit=1'),
    sbFetch('/rest/v1/product_web_settings?select=product_slug,is_visible')
  ]);

  const rawProducts = Array.isArray(prodsRes.data) ? prodsRes.data : [];
  const extStore = (Array.isArray(extRes.data) && extRes.data[0]?.data) ? extRes.data[0].data : {};
  const wsRows = Array.isArray(wsRes.data) ? wsRes.data : [];

  return computeShowcaseVisibilityMaps({ rawProducts, extStore, wsRows });
}

/**
 * Veritabanındaki tüm koleksiyonları ve bağımsız ürünleri tarar,
 * her birine 'unpublished' veya 'published' etiketi atar.
 * - Sadece vitrinde (is_visible / web_gorunur) olanlar alınır.
 * - Tüm vitrin ürünleri/koleksiyonları 'published' ise kuyruk otomatik DURDURULUR.
 * - Yeni bir 'unpublished' vitrin ürünü/koleksiyonu algılanırsa kuyruk otomatik DEVAM EDER.
 */
export async function syncSocialPublishRegistry({ forceCheck = false } = {}) {
  const nowMs = Date.now();
  const nowIso = new Date(nowMs).toISOString();
  const registry = await readSocialPublishRegistry();

  // Durdurulmuşsa ve 6 saatlik kontrol döngüsü henüz dolmadıysa (ve zorunlu kontrol değilse) DB taramasını atla
  if (registry.queue_paused && !forceCheck && registry.next_check_at) {
    const nextMs = new Date(registry.next_check_at).getTime();
    if (!Number.isNaN(nextMs) && nowMs < nextMs) {
      return {
        registry,
        skippedCheck: true,
        summary: summarizeRegistry(registry)
      };
    }
  }

  const {
    rawProducts,
    collections,
    doorModels,
    productMeta,
    prodBySlug,
    wsMap,
    hiddenSlugs
  } = await fetchShowcaseVisibilityState();

  const catalogEntries = new Map();

  for (const c of collections) {
    if (!c?.slug) continue;
    const baseProd = prodBySlug.get(c.slug) || null;
    const pm = productMeta[c.slug] || null;
    const ws = wsMap.get(c.slug) || null;
    if (!isItemVisibleInShowcase({ slug: c.slug, col: c, product: baseProd, meta: pm, webSetting: ws, hiddenSlugs })) continue;
    const targetSite = String(c.target_site || pm?.target_site || '').toLowerCase();
    const accProfile = (targetSite === 'kapak_web' || String(c.slug).startsWith('kapak-')) ? 'kapak' : 'mobilya';
    catalogEntries.set(c.slug, {
      slug: c.slug,
      title: c.title || c.name || c.slug,
      entity_type: 'collection',
      account_profile: accProfile,
      publish_format: 'three_post_grid',
      category: c.category || 'Koleksiyon',
      image_url: c.hero_image || c.hero_image_url || ''
    });
  }

  for (const p of rawProducts) {
    if (!p?.slug) continue;
    if (catalogEntries.has(p.slug)) continue;
    if (PIECE_SLUG_RE.test(p.slug) || (p.sku && PIECE_SKU_RE.test(p.sku))) continue;
    const pm = productMeta[p.slug] || {};
    const ws = wsMap.get(p.slug) || null;
    if (!isItemVisibleInShowcase({ slug: p.slug, product: p, meta: pm, webSetting: ws, hiddenSlugs })) continue;
    const targetSite = String(pm.target_site || '').toLowerCase();
    const isKapakOnly = targetSite === 'kapak_web' || String(p.slug).startsWith('kapak-');
    catalogEntries.set(p.slug, {
      slug: p.slug,
      title: p.title || p.slug,
      entity_type: isKapakOnly ? 'door_model' : 'product',
      account_profile: isKapakOnly ? 'kapak' : 'mobilya',
      publish_format: 'single_reel',
      category: p.kategori || 'Ürün',
      image_url: p.ana_resim || ''
    });
  }

  // Membran Kapak Modelleri (Ayrı Kapak Instagram Hesabı + Tekli Reels Formatı)
  for (const d of doorModels) {
    if (!d?.slug) continue;
    if (catalogEntries.has(d.slug)) continue;
    const ws = wsMap.get(d.slug) || null;
    if (!isItemVisibleInShowcase({ slug: d.slug, product: prodBySlug.get(d.slug) || null, meta: d, webSetting: ws, hiddenSlugs })) continue;
    const code = d.code || d.title || d.slug;
    catalogEntries.set(d.slug, {
      slug: d.slug,
      title: d.title || `${code} Membran Kapak`,
      code,
      entity_type: 'door_model',
      account_profile: 'kapak',
      publish_format: 'single_reel',
      category: d.series || 'Membran Kapak',
      image_url: d.image_2d_url || d.hero_image || ''
    });
  }

  const nextItems = {};
  for (const [slug, meta] of catalogEntries.entries()) {
    const existing = registry.items[slug];
    nextItems[slug] = {
      slug,
      title: meta.title,
      ...(meta.code ? { code: meta.code } : {}),
      entity_type: meta.entity_type,
      account_profile: meta.account_profile,
      publish_format: meta.publish_format,
      category: meta.category,
      image_url: meta.image_url,
      status: existing?.status === 'published' ? 'published' : 'unpublished',
      published_at: existing?.published_at || null,
      published_platforms: Array.isArray(existing?.published_platforms) ? existing.published_platforms : [],
      queue_task_id: existing?.queue_task_id || null
    };
  }

  const allValues = Object.values(nextItems);
  const unpublishedCount = allValues.filter(i => i.status === 'unpublished').length;
  const publishedCount = allValues.filter(i => i.status === 'published').length;

  let queue_paused = false;
  let pause_reason = null;
  let paused_at = null;
  let next_check_at = null;

  if (allValues.length === 0) {
    queue_paused = true;
    pause_reason = 'CATALOG_EMPTY';
    paused_at = registry.paused_at || nowIso;
    next_check_at = new Date(nowMs + AUTO_RESUME_INTERVAL_MS).toISOString();
  } else if (unpublishedCount === 0) {
    // TÜM ÜRÜNLER VE KOLEKSİYONLAR YAYINLANDI → KUYRUK OTOMATİK DURDURULUR
    queue_paused = true;
    pause_reason = 'ALL_PRODUCTS_PUBLISHED';
    paused_at = registry.paused_at || nowIso;
    next_check_at = new Date(nowMs + AUTO_RESUME_INTERVAL_MS).toISOString();
  } else {
    // YAYINLANMAMIŞ ÜRÜN/KOLEKSİYON VAR → KUYRUK AKTİF (OTOMATİK DEVAM)
    queue_paused = false;
    pause_reason = null;
    paused_at = null;
    next_check_at = null;
  }

  const updated = await writeSocialPublishRegistry({
    items: nextItems,
    queue_paused,
    pause_reason,
    paused_at,
    last_new_product_check_at: nowIso,
    auto_resume_interval_hours: AUTO_RESUME_INTERVAL_HOURS,
    next_check_at
  });

  return {
    registry: updated,
    skippedCheck: false,
    summary: summarizeRegistry(updated)
  };
}

export function summarizeRegistry(registry) {
  const vals = Object.values(registry?.items || {});
  const published = vals.filter(i => i.status === 'published').length;
  const unpublished = vals.filter(i => i.status !== 'published').length;
  const mobilyaVals = vals.filter(i => (i.account_profile || 'mobilya') === 'mobilya');
  const kapakVals = vals.filter(i => i.account_profile === 'kapak');

  return {
    total: vals.length,
    published,
    unpublished,
    queue_paused: Boolean(registry?.queue_paused),
    pause_reason: registry?.pause_reason || null,
    paused_at: registry?.paused_at || null,
    last_new_product_check_at: registry?.last_new_product_check_at || null,
    auto_resume_interval_hours: registry?.auto_resume_interval_hours || AUTO_RESUME_INTERVAL_HOURS,
    next_check_at: registry?.next_check_at || null,
    by_account: {
      mobilya: {
        total: mobilyaVals.length,
        published: mobilyaVals.filter(i => i.status === 'published').length,
        unpublished: mobilyaVals.filter(i => i.status !== 'published').length,
        collections: mobilyaVals.filter(i => i.entity_type === 'collection').length,
        independent: mobilyaVals.filter(i => i.entity_type !== 'collection').length
      },
      kapak: {
        total: kapakVals.length,
        published: kapakVals.filter(i => i.status === 'published').length,
        unpublished: kapakVals.filter(i => i.status !== 'published').length,
        door_models: kapakVals.length
      }
    }
  };
}

/**
 * Yayınlanmamış ('unpublished') koleksiyon, bağımsız ürün veya kapak modellerinden birini seçer.
 * Hesap profili ('mobilya' | 'kapak') ve yayın formatı ('three_post_grid' | 'single_reel')
 * ayrımını kesin olarak korur.
 */
export async function pickNextUnpublishedCatalogItem({
  platform = 'instagram',
  accountProfile = 'mobilya',
  publishFormat = null,
  forceCheck = false
} = {}) {
  const { registry, summary } = await syncSocialPublishRegistry({ forceCheck });
  const targetAccount = accountProfile === 'kapak' ? 'kapak' : 'mobilya';

  const candidates = Object.values(registry.items).filter(item => {
    if (!item || item.status === 'published') return false;
    const itemAcc = item.account_profile || (item.entity_type === 'door_model' ? 'kapak' : 'mobilya');
    if (itemAcc !== targetAccount) return false;
    if (publishFormat) {
      const itemFmt = item.publish_format || (item.entity_type === 'collection' ? 'three_post_grid' : 'single_reel');
      if (itemFmt !== publishFormat) return false;
    }
    return true;
  });

  if (candidates.length === 0) {
    return {
      paused: true,
      account_profile: targetAccount,
      reason: registry.pause_reason || 'ALL_PRODUCTS_PUBLISHED',
      next_check_at: registry.next_check_at,
      auto_resume_interval_hours: registry.auto_resume_interval_hours || AUTO_RESUME_INTERVAL_HOURS,
      summary,
      item: null
    };
  }

  // Öncelik: Koleksiyonlar (3'lü grid), ardından tekil Reels ürünleri / kapaklar
  candidates.sort((a, b) => {
    if (a.entity_type === 'collection' && b.entity_type !== 'collection') return -1;
    if (a.entity_type !== 'collection' && b.entity_type === 'collection') return 1;
    return String(a.slug).localeCompare(String(b.slug));
  });

  const chosen = candidates[0] || null;
  return {
    paused: false,
    platform,
    account_profile: targetAccount,
    item: chosen,
    summary,
    registry
  };
}

/**
 * Bir ürün/koleksiyon kuyruğa alınıp yayınlandığında 'published' etiketi basar.
 * Eğer kalan yayınlanmamış içerik 0'a düşerse kuyruğu otomatik duraklatır.
 */
export async function markCatalogItemPublished(slug, { platform = 'instagram', queueTaskId = null } = {}) {
  if (!slug) return null;
  const { registry } = await syncSocialPublishRegistry({ forceCheck: true });
  const nowIso = new Date().toISOString();
  const prev = registry.items[slug] || { slug, title: slug, entity_type: 'product', published_platforms: [] };
  const platforms = Array.isArray(prev.published_platforms) ? [...prev.published_platforms] : [];
  if (platform && !platforms.includes(platform)) platforms.push(platform);

  registry.items[slug] = {
    ...prev,
    status: 'published',
    published_at: nowIso,
    published_platforms: platforms,
    queue_task_id: queueTaskId || prev.queue_task_id || null
  };

  const vals = Object.values(registry.items);
  const remainingUnpublished = vals.filter(i => i.status !== 'published').length;
  if (remainingUnpublished === 0) {
    registry.queue_paused = true;
    registry.pause_reason = 'ALL_PRODUCTS_PUBLISHED';
    registry.paused_at = nowIso;
    registry.next_check_at = new Date(Date.now() + AUTO_RESUME_INTERVAL_MS).toISOString();
  }

  const saved = await writeSocialPublishRegistry(registry);
  return { registry: saved, summary: summarizeRegistry(saved) };
}

/**
 * Tek bir ürün/koleksiyonun yayın etiketini manuel olarak 'published' veya 'unpublished' yapar.
 */
export async function setCatalogItemPublishTag(slug, status) {
  const normalized = status === 'published' ? 'published' : 'unpublished';
  const { registry } = await syncSocialPublishRegistry({ forceCheck: true });
  if (!registry.items[slug]) {
    throw new Error(`Katalog öğesi bulunamadı: ${slug}`);
  }
  const nowIso = new Date().toISOString();
  registry.items[slug] = {
    ...registry.items[slug],
    status: normalized,
    published_at: normalized === 'published' ? (registry.items[slug].published_at || nowIso) : null
  };

  const vals = Object.values(registry.items);
  const remainingUnpublished = vals.filter(i => i.status !== 'published').length;
  if (remainingUnpublished === 0) {
    registry.queue_paused = true;
    registry.pause_reason = 'ALL_PRODUCTS_PUBLISHED';
    registry.paused_at = nowIso;
    registry.next_check_at = new Date(Date.now() + AUTO_RESUME_INTERVAL_MS).toISOString();
  } else {
    registry.queue_paused = false;
    registry.pause_reason = null;
    registry.paused_at = null;
    registry.next_check_at = null;
  }

  const saved = await writeSocialPublishRegistry(registry);
  return { registry: saved, summary: summarizeRegistry(saved) };
}

/**
 * Module 2 arayüzünden kaydedilen yayın saatlerini (posting_slots) okur ve normalize eder.
 * Hem `enabled` hem `active` bayraklarını destekler.
 */
export function getNormalizedPostingSlots(config = {}, defaultSlots = []) {
  const raw = Array.isArray(config?.posting_slots) && config.posting_slots.length > 0
    ? config.posting_slots
    : defaultSlots;

  return raw
    .map((s, idx) => {
      const isEnabled = s.enabled !== undefined ? Boolean(s.enabled) : (s.active !== undefined ? Boolean(s.active) : true);
      const time = /^\d{2}:\d{2}$/.test(String(s.time || '').trim()) ? String(s.time).trim() : (defaultSlots[idx]?.time || '12:00');
      return {
        ...s,
        name: s.name || s.slot_id || `slot_${idx + 1}`,
        type: String(s.type || defaultSlots[idx]?.type || 'POST').toUpperCase(),
        time,
        enabled: isEnabled,
        active: isEnabled
      };
    })
    .filter(s => s.enabled);
}
