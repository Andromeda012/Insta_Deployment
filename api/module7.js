import {
  authenticateRoles,
  apiError,
  CLERK_PUBLISHABLE_KEY,
  DEPARTMENT_DEFINITIONS,
  handleClerkWebhookRequest,
  requireAuthenticatedUser,
  resolveClerkAuthContext,
  syncErpUserToSupabase,
  upsertCrmCustomerToSupabase
} from './_lib/auth.js';
import {
  claimCustomerAccount,
  convertApprovedLeadToWorkOrder,
  customerRespondToLead,
  findLeadByReferenceCode,
  listCrmLeadsAndCustomers,
  listCustomerLeads,
  submitLazyQuote,
  updateCrmLead
} from './_lib/crm.js';
import { createR2PresignedUrl, extractR2KeyFromUrl, getR2PublicUrl, uploadBufferToR2 } from './_lib/r2-storage.js';
import { fetchInfraHealthSnapshot, fetchPostHogAnalyticsSummary } from './_lib/observability.js';
import { handleClerkOrgAdmin } from './_lib/clerk-admin.js';
import {
  analyzeHeroWithGeminiVision,
  buildGeometricFocalPlan,
  synthesizeVideoCalloutsFromDetails
} from '../Sunucu/publisher/lib/ai-focal-planner.js';

const SUPABASE_URL = (process.env.SUPABASE_URL || '').replace(/\/+$/, '');
const ANON_KEY = process.env.SUPABASE_ANON_KEY || '';
const SERVICE_KEY = process.env.SUPABASE_SERVICE_ROLE_KEY || '';

// Mevcut products tablosunun çekirdek sütunları (%100 geriye dönük uyumluluk)
const CORE_PRODUCT_FIELDS = new Set([
  'slug', 'title', 'sku', 'kategori', 'kisa_aciklama', 'body', 'ana_resim',
  'populer', 'yeni', 'renkler', 'ozellikler', 'created_at', 'updated_at'
]);

// Genişletilmiş Modül 7 alanları (koleksiyon parçası, tasarım hikayesi, malzeme, 3D, hedef site, teknik bilgi vb.)
const EXTENDED_PRODUCT_FIELDS = new Set([
  ...CORE_PRODUCT_FIELDS,
  'product_type', 'piece_role', 'design_story', 'promo_quote', 'intro_story_text', 'materials',
  'dimensions_json', 'olculer', 'technical_specs', 'marketing_preferences',
  'collection_ids', 'collection_id', 'marketing_profile', 'version',
  'collection_pieces', 'photo_presentations',
  'target_site', 'model_3d_url', 'model_usdz_url', 'angle_images',
  'default_color', 'default_color_hex', 'social_auto_publish', 'web_gorunur',
  'price', 'gallery_images', 'galeri', 'ai_details', 'social_hashtags', 'ai_focal_plan'
]);

function normalizePriceValue(raw) {
  if (raw === null || raw === undefined || raw === '') return null;
  if (typeof raw === 'number') return Number.isFinite(raw) && raw >= 0 ? raw : null;
  const s = String(raw).trim();
  if (!s) return null;
  const cleanedNum = s.replace(/[₺\s]/gi, '').replace(/\.(?=\d{3}(?:\D|$))/g, '').replace(',', '.');
  if (/^\d+(?:\.\d+)?$/.test(cleanedNum)) {
    const num = Number(cleanedNum);
    return Number.isFinite(num) && num >= 0 ? num : null;
  }
  return s.slice(0, 48);
}

function normalizeGalleryList(list, primaryUrl = '') {
  const out = [];
  const push = (u) => {
    const s = String(u || '').trim();
    if (s && !out.includes(s)) out.push(s);
  };
  if (primaryUrl) push(primaryUrl);
  if (Array.isArray(list)) {
    list.forEach(push);
  } else if (typeof list === 'string') {
    list.split(/[\n,]/).forEach(push);
  }
  return out;
}

function normalizeHashtagList(input) {
  const rawArr = Array.isArray(input)
    ? input
    : String(input || '').split(/[\s,;\n]+/);
  const seen = new Set();
  const out = [];
  for (const item of rawArr) {
    const cleanWord = String(item || '')
      .trim()
      .replace(/^#+/, '')
      .replace(/[^a-zA-Z0-9çğıöşüÇĞİÖŞÜ_-]+/g, '')
      .toLocaleLowerCase('tr-TR');
    if (cleanWord.length < 2 || cleanWord.length > 40) continue;
    const tag = `#${cleanWord}`;
    if (!seen.has(tag)) {
      seen.add(tag);
      out.push(tag);
    }
  }
  return out.slice(0, 25);
}

const VALID_MEDIA_TYPES = new Set([
  'hero', 'lifestyle', 'detail', 'isolated', 'texture',
  'color', 'carousel', 'video', 'technical'
]);

const VALID_SOURCE_TYPES = new Set([
  'real', 'original', 'ai_generated', 'ai_banana', 'cad_render'
]);

const VALID_TARGET_SITES = new Set(['mobilya_web', 'kapak_web', 'both']);

const DOOR_SERIES_LABELS = {
  modern: 'Modern & Düz',
  klasik: 'Klasik & Çerçeveli',
  country: 'Country & Camlı',
  derzli: 'Derzli & Panel'
};

const DEFAULT_FOIL_SWATCHES = [
  { code: 'GK-M01', name: 'Saf İpek Beyaz', series: 'Mat / Soft-Touch', finish: 'Mat PET', hex_color: '#F4F1EA', roughness: 0.78, texture_map_url: '', fsd_foil_code: '' },
  { code: 'GK-M04', name: 'Sıcak Kaşmir', series: 'Mat / Soft-Touch', finish: 'Mat PET', hex_color: '#D3C9BD', roughness: 0.78, texture_map_url: '', fsd_foil_code: '' },
  { code: 'GK-M09', name: 'Adaçayı Yeşili', series: 'Botanik Mat', finish: 'Mat PVC', hex_color: '#8A9A86', roughness: 0.75, texture_map_url: '', fsd_foil_code: '' },
  { code: 'GK-M14', name: 'Vizon Taş', series: 'Mat / Soft-Touch', finish: 'Mat PET', hex_color: '#9D9287', roughness: 0.76, texture_map_url: '', fsd_foil_code: '' },
  { code: 'GK-M22', name: 'Antrasit Füme', series: 'Anti-Fingerprint', finish: 'Süper Mat', hex_color: '#323639', roughness: 0.82, texture_map_url: '', fsd_foil_code: '' },
  { code: 'GK-A03', name: 'Doğal İtalyan Meşe', series: 'Ahşap Dokulu', finish: 'Senkron Doku', hex_color: '#A57C52', roughness: 0.68, texture_map_url: '', fsd_foil_code: '' },
  { code: 'GK-A07', name: 'Sıcak Amerikan Ceviz', series: 'Ahşap Dokulu', finish: 'Mat Doku', hex_color: '#5E402D', roughness: 0.66, texture_map_url: '', fsd_foil_code: '' },
  { code: 'GK-G02', name: 'Parlak Kırık Beyaz', series: 'High Gloss', finish: 'Yüksek Parlak', hex_color: '#FAF8F3', roughness: 0.16, texture_map_url: '', fsd_foil_code: '' }
];

const MAX_BODY_BYTES = 25 * 1024 * 1024;
const MAX_IMAGE_BYTES = 50 * 1024 * 1024;
const MAX_MODEL_3D_BYTES = 100 * 1024 * 1024;
const SETTINGS_KEY = 'product_transform_settings';
const AI_STUDIO_KEY = 'ai_studio_profiles';
const EXTENDED_CATALOG_KEY = 'module7_extended_catalog';

function error(message, status) { const e = new Error(message); e.status = status; return e; }
function validSlug(value) { return typeof value === 'string' && /^[a-z0-9][a-z0-9-]{0,179}$/i.test(value); }
function validProduct(body) {
  if (!body || typeof body !== 'object' || Array.isArray(body)) return false;
  if (Buffer.byteLength(JSON.stringify(body), 'utf8') > MAX_BODY_BYTES) return false;
  return Object.keys(body).every(key => EXTENDED_PRODUCT_FIELDS.has(key));
}
function actionOf(req) {
  return String(req.query?.action || new URL(req.url, 'https://local.invalid').searchParams.get('action') || 'products').toLowerCase();
}

async function supabase(path, key, options = {}) {
  if (!SUPABASE_URL || !key) throw error('Supabase configuration is incomplete.', 503);
  const response = await fetch(`${SUPABASE_URL}${path}`, {
    ...options,
    headers: { apikey: key, Authorization: `Bearer ${key}`, 'Content-Type': 'application/json', ...(options.headers || {}) },
    cache: 'no-store'
  });
  const raw = await response.text();
  let data = null;
  try { data = raw ? JSON.parse(raw) : null; } catch { data = raw; }
  if (!response.ok) throw error(data?.message || data?.hint || 'Supabase request failed.', response.status >= 500 ? 502 : 400);
  return data;
}

// Yardımcı: Genişletilmiş katalog üstverisini (site_settings) oku/yaz
async function readExtendedCatalogStore({ strict = false } = {}) {
  try {
    const rows = await supabase(`/rest/v1/site_settings?key=eq.${EXTENDED_CATALOG_KEY}&select=data&limit=1`, SERVICE_KEY || ANON_KEY);
    const d = rows?.[0]?.data;
    return {
      product_meta: (d && typeof d.product_meta === 'object' && !Array.isArray(d.product_meta)) ? d.product_meta : {},
      collections: Array.isArray(d?.collections) ? d.collections : [],
      collection_products: Array.isArray(d?.collection_products) ? d.collection_products : [],
      door_models: Array.isArray(d?.door_models) ? d.door_models : [],
      foil_swatches: Array.isArray(d?.foil_swatches) ? d.foil_swatches : [],
      media: Array.isArray(d?.media) ? d.media : [],
      marketing_profiles: (d && typeof d.marketing_profiles === 'object' && !Array.isArray(d.marketing_profiles)) ? d.marketing_profiles : {}
    };
  } catch (err) {
    if (strict) throw err;
    return { product_meta: {}, collections: [], collection_products: [], door_models: [], foil_swatches: [], media: [], marketing_profiles: {} };
  }
}

async function writeExtendedCatalogStore(store) {
  const payloadStr = JSON.stringify({
    key: EXTENDED_CATALOG_KEY,
    data: store,
    updated_at: new Date().toISOString()
  });
  let lastErr = null;
  for (let attempt = 0; attempt < 2; attempt++) {
    try {
      await supabase('/rest/v1/site_settings', SERVICE_KEY, {
        method: 'POST',
        headers: { Prefer: 'resolution=merge-duplicates,return=minimal' },
        body: payloadStr
      });
      return;
    } catch (err) {
      lastErr = err;
      if (attempt === 0) await new Promise(r => setTimeout(r, 350));
    }
  }
  throw lastErr;
}

// ── 1. ÜRÜN CRUD (MEVCUT SÖZLEŞME %100 KORUNDU + 3 ÜRÜN TÜRÜ DESTEĞİ) ─────────
const PIECE_SLUG_REGEX = /-(?:6-kapili-dolap|5-kapili-dolap|4-kapili-dolap|3-kapili-dolap|moduler-dolap|yatak-basligi|karyola|komodin|sifonyer|makyaj-masasi|tv-unitesi|portmanto|kucuk-kahve-kosesi|orta-kahve-kosesi|buyuk-kahve-kosesi|main-bed|wardrobe|nightstand|dresser|vanity|mirror|bed|dolap|parca|part)-\d+(?:-\d+)?$/i;
const PIECE_SKU_REGEX = /-(?:P\d+|parca|piece)$/i;

async function products(req, res) {
  if (req.method === 'GET') {
    const [rows, extStore] = await Promise.all([
      supabase('/rest/v1/products?select=*&order=created_at.desc', ANON_KEY),
      readExtendedCatalogStore()
    ]);
    const rawRows = rows || [];
    const pieceSlugs = new Set();
    const parentSlugs = new Set();
    for (const p of rawRows) {
      if (!p || !p.slug) continue;
      if (PIECE_SLUG_REGEX.test(p.slug) || (p.sku && PIECE_SKU_REGEX.test(p.sku))) {
        pieceSlugs.add(p.slug);
        const parent = p.slug.replace(PIECE_SLUG_REGEX, '');
        parentSlugs.add(parent);
      }
    }

    const list = rawRows.map(p => {
      const meta = extStore.product_meta?.[p.slug] || {};
      const linkedCols = (extStore.collection_products || [])
        .filter(cp => cp.product_slug === p.slug)
        .map(cp => cp.collection_id);

      const isPiece = pieceSlugs.has(p.slug) || meta.product_type === 'collection_piece' || linkedCols.length > 0;
      const isCollection = !isPiece && (parentSlugs.has(p.slug) || meta.product_type === 'collection' || (extStore.collections || []).some(c => c.slug === p.slug));
      const resolvedType = isPiece ? 'collection_piece' : (isCollection ? 'collection' : (p.product_type || meta.product_type || 'independent'));

      const prodGallery = normalizeGalleryList(
        Array.isArray(meta.gallery_images) ? meta.gallery_images : (Array.isArray(p.galeri) ? p.galeri : []),
        p.ana_resim || ''
      );
      const aiDetails = Array.isArray(meta.ai_details) && meta.ai_details.length
        ? meta.ai_details
        : (Array.isArray(p.ozellikler) ? p.ozellikler : []);
      const socialHashtags = normalizeHashtagList(meta.social_hashtags || []);

      return {
        ...p,
        product_type: resolvedType,
        is_piece: isPiece,
        piece_role: p.piece_role || meta.piece_role || 'part',
        price: normalizePriceValue(meta.price ?? p.price),
        gallery_images: prodGallery,
        galeri: prodGallery,
        design_story: p.design_story ?? meta.design_story ?? '',
        promo_quote: p.promo_quote ?? meta.promo_quote ?? meta.design_story ?? '',
        intro_story_text: p.intro_story_text ?? meta.intro_story_text ?? meta.promo_quote ?? meta.design_story ?? '',
        ai_details: aiDetails,
        social_hashtags: socialHashtags,
        ai_focal_plan: (meta.ai_focal_plan && typeof meta.ai_focal_plan === 'object') ? meta.ai_focal_plan : null,
        materials: Array.isArray(p.materials) ? p.materials : (Array.isArray(meta.materials) ? meta.materials : []),
        dimensions_json: p.dimensions_json || meta.dimensions_json || {},
        technical_specs: p.technical_specs || meta.technical_specs || {},
        marketing_preferences: p.marketing_preferences || meta.marketing_preferences || {},
        photo_presentations: Array.isArray(meta.photo_presentations) ? meta.photo_presentations : [],
        collection_pieces: Array.isArray(meta.collection_pieces) ? meta.collection_pieces : [],
        collection_ids: linkedCols,
        target_site: VALID_TARGET_SITES.has(meta.target_site) ? meta.target_site : 'mobilya_web',
        model_3d_url: meta.model_3d_url || '',
        model_usdz_url: meta.model_usdz_url || '',
        angle_images: (meta.angle_images && typeof meta.angle_images === 'object') ? meta.angle_images : {},
        default_color: meta.default_color || '',
        default_color_hex: meta.default_color_hex || '',
        social_auto_publish: meta.social_auto_publish !== false,
        version: Number(p.version || meta.version || 1)
      };
    });
    return res.status(200).json({ ok: true, products: list });
  }

  if (!['POST', 'DELETE'].includes(req.method)) {
    res.setHeader('Allow', 'GET, POST, DELETE');
    return res.status(405).json({ ok: false, error: 'Method not allowed.' });
  }

  await authenticateRoles(req, ['admin', 'product_manager', 'content_manager']);
  const body = req.body || {};

  if (req.method === 'DELETE') {
    const slug = String(body.slug || '').trim();
    if (!validSlug(slug)) return res.status(400).json({ ok: false, error: 'Geçersiz ürün kodu.' });
    await supabase(`/rest/v1/products?slug=eq.${encodeURIComponent(slug)}`, SERVICE_KEY, { method: 'DELETE' });
    try {
      await supabase(`/rest/v1/products?slug=like.${encodeURIComponent(slug)}-%`, SERVICE_KEY, { method: 'DELETE' });
    } catch (_) {}
    const extStore = await readExtendedCatalogStore({ strict: true });
    delete extStore.product_meta[slug];
    for (const k of Object.keys(extStore.product_meta || {})) {
      if (k.startsWith(slug + '-')) delete extStore.product_meta[k];
    }
    extStore.collections = (extStore.collections || []).filter(c => c.slug !== slug);
    extStore.collection_products = (extStore.collection_products || []).filter(cp => cp.product_slug !== slug && cp.collection_id !== slug && !cp.product_slug.startsWith(slug + '-'));
    await writeExtendedCatalogStore(extStore);
    return res.status(200).json({ ok: true, deleted: true, slug });
  }

  if (!validProduct(body) || !validSlug(body.slug) || typeof body.title !== 'string' || !body.title.trim() || body.title.length > 240) {
    return res.status(400).json({ ok: false, error: 'Ürün verisi geçersiz veya desteklenmeyen alan içeriyor.' });
  }
  if (!body.sku || typeof body.sku !== 'string' || !body.sku.trim() || body.sku.length > 100) {
    return res.status(400).json({ ok: false, error: 'Katalog Kodu (SKU) alanı zorunludur.' });
  }
  if (!body.kategori || typeof body.kategori !== 'string' || !body.kategori.trim()) {
    return res.status(400).json({ ok: false, error: 'Ana Kategori seçimi zorunludur.' });
  }
  if (!body.ana_resim || typeof body.ana_resim !== 'string' || !body.ana_resim.trim()) {
    return res.status(400).json({ ok: false, error: 'Ana tanıtım fotoğrafı zorunludur.' });
  }
  for (const field of ['renkler', 'ozellikler']) {
    if (body[field] != null && !Array.isArray(body[field])) return res.status(400).json({ ok: false, error: `${field} bir dizi olmalıdır.` });
  }
  const cleanFeatureText = x => String(x || '').replace(/^[\s•✦▫️*\-–—]+/, '').replace(/\s+/g, ' ').trim();
  const explicitDetails = Array.isArray(body.ai_details)
    ? body.ai_details.map(cleanFeatureText).filter(Boolean)
    : [];
  let cleanedFeatures = Array.isArray(body.ozellikler)
    ? body.ozellikler.map(cleanFeatureText).filter(Boolean)
    : [];
  if (cleanedFeatures.length === 0 && explicitDetails.length > 0) {
    cleanedFeatures = explicitDetails;
  }
  if (cleanedFeatures.length === 0) {
    cleanedFeatures = getCategoryFallbackFeatures(body.kategori);
  }
  body.ozellikler = cleanedFeatures;

  // Koleksiyon ise alt ürünlerin (collection_pieces) adı, ölçüsü ve görseli zorunludur
  if (body.product_type === 'collection') {
    const pieces = Array.isArray(body.collection_pieces) ? body.collection_pieces : [];
    if (pieces.length === 0) {
      return res.status(400).json({ ok: false, error: 'Koleksiyon kaydı için en az 1 alt ürün eklenmesi zorunludur.' });
    }
    for (let idx = 0; idx < pieces.length; idx++) {
      const p = pieces[idx] || {};
      const rowNum = idx + 1;
      if (!p.title || !String(p.title).trim()) {
        return res.status(400).json({ ok: false, error: `Alt Ürün #${rowNum} için ürün adı zorunludur.` });
      }
      if (!p.dimensions || !String(p.dimensions).trim()) {
        return res.status(400).json({ ok: false, error: `Alt Ürün #${rowNum} ("${p.title}") için doğrulanmış ölçü bilgisi zorunludur.` });
      }
      if (!p.ana_resim || !String(p.ana_resim).trim()) {
        return res.status(400).json({ ok: false, error: `Alt Ürün #${rowNum} ("${p.title}") için alt ürün fotoğrafı yüklenmesi zorunludur.` });
      }
    }
  }

  const now = new Date().toISOString();
  const corePayload = {};
  for (const k of Object.keys(body)) {
    if (CORE_PRODUCT_FIELDS.has(k)) corePayload[k] = body[k];
  }
  corePayload.title = body.title.trim();
  corePayload.updated_at = now;
  if (!corePayload.created_at) corePayload.created_at = now;

  const saved = await supabase('/rest/v1/products?on_conflict=slug', SERVICE_KEY, {
    method: 'POST',
    headers: { Prefer: 'resolution=merge-duplicates,return=representation' },
    body: JSON.stringify(corePayload)
  });

  // Genişletilmiş alanları ve varsa koleksiyon bağlantısını kaydet
  let mergedProduct = saved?.[0] || corePayload;
  const extStore = await readExtendedCatalogStore({ strict: true });
  const prevMeta = extStore.product_meta[body.slug] || {};
  const nextVersion = Number(prevMeta.version || 0) + 1;
  const resolvedGalleryImages = normalizeGalleryList(
    body.gallery_images !== undefined ? body.gallery_images : (body.galeri !== undefined ? body.galeri : prevMeta.gallery_images),
    corePayload.ana_resim || prevMeta.ana_resim || ''
  );
  const resolvedAiDetails = (body.ai_details !== undefined)
    ? (Array.isArray(body.ai_details) ? body.ai_details.map(cleanFeatureText).filter(Boolean) : [])
    : (Array.isArray(prevMeta.ai_details) && prevMeta.ai_details.length ? prevMeta.ai_details.map(cleanFeatureText).filter(Boolean) : cleanedFeatures);
    const resolvedSocialHashtags = (body.social_hashtags !== undefined)
      ? normalizeHashtagList(body.social_hashtags)
      : normalizeHashtagList(prevMeta.social_hashtags || []);
    const resolvedPrice = (body.price !== undefined)
      ? normalizePriceValue(body.price)
      : normalizePriceValue(prevMeta.price);
    const resolvedFocalPlan = (body.ai_focal_plan && typeof body.ai_focal_plan === 'object')
      ? {
          ...body.ai_focal_plan,
          details: resolvedAiDetails.length ? resolvedAiDetails : (body.ai_focal_plan.details || []),
          hashtags: resolvedSocialHashtags.length ? resolvedSocialHashtags : (body.ai_focal_plan.hashtags || [])
        }
      : (prevMeta.ai_focal_plan || null);

    const extMeta = {
      product_type: ['collection', 'collection_piece', 'independent'].includes(body.product_type)
        ? body.product_type
        : (prevMeta.product_type || 'independent'),
      piece_role: body.piece_role ? String(body.piece_role).trim() : (prevMeta.piece_role || 'part'),
      price: resolvedPrice,
      gallery_images: resolvedGalleryImages,
      design_story: body.design_story !== undefined ? String(body.design_story || '').trim() : (prevMeta.design_story || ''),
      promo_quote: body.promo_quote !== undefined ? String(body.promo_quote || '').trim() : (body.design_story || prevMeta.promo_quote || ''),
      intro_story_text: body.intro_story_text !== undefined ? String(body.intro_story_text || '').trim() : (body.promo_quote || body.design_story || prevMeta.intro_story_text || ''),
      ai_details: resolvedAiDetails,
      social_hashtags: resolvedSocialHashtags,
      ai_focal_plan: resolvedFocalPlan,
      materials: Array.isArray(body.materials) ? body.materials : (prevMeta.materials || []),
      dimensions_json: (body.dimensions_json && typeof body.dimensions_json === 'object') ? body.dimensions_json : (prevMeta.dimensions_json || {}),
      technical_specs: (body.technical_specs && typeof body.technical_specs === 'object') ? body.technical_specs : (prevMeta.technical_specs || {}),
      marketing_preferences: (body.marketing_preferences && typeof body.marketing_preferences === 'object') ? body.marketing_preferences : (prevMeta.marketing_preferences || {}),
      photo_presentations: Array.isArray(body.photo_presentations) ? body.photo_presentations : (prevMeta.photo_presentations || []),
      collection_pieces: Array.isArray(body.collection_pieces) ? body.collection_pieces : (prevMeta.collection_pieces || []),
      target_site: VALID_TARGET_SITES.has(body.target_site) ? body.target_site : (prevMeta.target_site || 'mobilya_web'),
      model_3d_url: body.model_3d_url !== undefined ? String(body.model_3d_url || '').trim() : (prevMeta.model_3d_url || ''),
      model_usdz_url: body.model_usdz_url !== undefined ? String(body.model_usdz_url || '').trim() : (prevMeta.model_usdz_url || ''),
      angle_images: (body.angle_images && typeof body.angle_images === 'object' && !Array.isArray(body.angle_images)) ? body.angle_images : (prevMeta.angle_images || {}),
      default_color: body.default_color !== undefined ? String(body.default_color || '').trim() : (prevMeta.default_color || ''),
      default_color_hex: body.default_color_hex !== undefined ? String(body.default_color_hex || '').trim() : (prevMeta.default_color_hex || ''),
      social_auto_publish: body.social_auto_publish !== undefined ? Boolean(body.social_auto_publish) : (prevMeta.social_auto_publish !== false),
      version: nextVersion,
      updated_at: now
    };
    extStore.product_meta[body.slug] = extMeta;

    // Eğer kaydedilen kayıt bir Koleksiyon ise ve beraberinde collection_pieces gönderildiyse:
    // Koleksiyon kaydını ve tüm parçalarını tek seferde atomik olarak senkronize et
    if (extMeta.product_type === 'collection') {
      const existingColIdx = (extStore.collections || []).findIndex(c => c.slug === body.slug);
      const prevCol = existingColIdx >= 0 ? extStore.collections[existingColIdx] : {};
      const colRecord = {
        ...prevCol,
        id: prevCol.id || body.slug,
        slug: body.slug,
        title: corePayload.title,
        code: body.sku || body.slug.toUpperCase(),
        category: corePayload.kategori || 'Yatak Odası',
        price: extMeta.price,
        short_description: corePayload.kisa_aciklama || '',
        description: corePayload.body || '',
        design_story: extMeta.design_story || '',
        promo_quote: extMeta.promo_quote || extMeta.design_story || '',
        intro_story_text: extMeta.intro_story_text || extMeta.promo_quote || extMeta.design_story || '',
        hero_image: corePayload.ana_resim || '',
        gallery_images: resolvedGalleryImages,
        color_palette: Array.isArray(corePayload.renkler) ? corePayload.renkler : [],
        features: Array.isArray(corePayload.ozellikler) ? corePayload.ozellikler : [],
        ai_details: resolvedAiDetails,
        social_hashtags: resolvedSocialHashtags,
        ai_focal_plan: resolvedFocalPlan,
        materials: extMeta.materials || [],
        dimensions: extMeta.dimensions_json || {},
        technical_specs: extMeta.technical_specs || {},
        marketing_preferences: extMeta.marketing_preferences || {},
        photo_presentations: extMeta.photo_presentations || [],
        target_site: extMeta.target_site || 'mobilya_web',
        model_3d_url: extMeta.model_3d_url || prevCol.model_3d_url || '',
        model_usdz_url: extMeta.model_usdz_url || prevCol.model_usdz_url || '',
        angle_images: extMeta.angle_images || prevCol.angle_images || {},
        social_auto_publish: extMeta.social_auto_publish !== false,
        is_visible: prevCol.is_visible !== false,
        version: nextVersion,
        updated_at: now
      };
      if (existingColIdx >= 0) extStore.collections[existingColIdx] = colRecord;
      else extStore.collections.push(colRecord);

      const colUpsertPromise = supabase('/rest/v1/collections?on_conflict=slug', SERVICE_KEY, {
        method: 'POST',
        headers: { Prefer: 'resolution=merge-duplicates,return=minimal' },
        body: JSON.stringify({
          slug: colRecord.slug,
          title: colRecord.title,
          category: colRecord.category,
          short_description: colRecord.short_description,
          design_story: colRecord.design_story,
          hero_image: colRecord.hero_image,
          color_palette: colRecord.color_palette,
          is_visible: true,
          updated_at: now
        })
      }).catch(() => {});

      const prevPieceSlugs = new Set([
        ...(extStore.collection_products || [])
          .filter(cp => cp && cp.collection_id === body.slug && cp.product_slug)
          .map(cp => cp.product_slug),
        ...(Array.isArray(prevMeta.collection_pieces)
          ? prevMeta.collection_pieces.map(x => x?.slug).filter(Boolean)
          : [])
      ]);

      const normalizedPiecesList = [];
      const pieceCoresToUpsert = [];
      const usedPieceSlugs = new Set([body.slug]);
      const usedPieceSkus = new Set();

      if (Array.isArray(body.collection_pieces)) {
        extStore.collection_products = (extStore.collection_products || []).filter(cp => cp.collection_id !== body.slug);
        for (let idx = 0; idx < body.collection_pieces.length; idx++) {
          const piece = body.collection_pieces[idx];
          if (!piece || typeof piece !== 'object') continue;
          const pTitle = String(piece.title || '').trim();
          const pieceGallery = normalizeGalleryList(
            Array.isArray(piece.gallery_images) ? piece.gallery_images : [],
            piece.ana_resim || piece.image_url || corePayload.ana_resim || ''
          );
          const pImage = pieceGallery[0] || String(piece.ana_resim || piece.image_url || corePayload.ana_resim || '').trim();
          if (!pTitle && !pImage) continue;
          const pRole = String(piece.piece_role || 'part').trim();
          const roleSlug = pRole.toLowerCase().replace(/[^a-z0-9-]+/g, '-').replace(/^-+|-+$/g, '') || 'parca';
          const basePrefix = body.slug.slice(0, 120).replace(/-+$/, '');
          let candidateSlug = String(piece.slug || `${basePrefix}-${roleSlug}-${idx + 1}`)
            .toLowerCase()
            .replace(/[^a-z0-9-]+/g, '-')
            .replace(/^-+|-+$/g, '')
            .slice(0, 165)
            .replace(/-+$/, '');
          if (!validSlug(candidateSlug)) {
            candidateSlug = `${basePrefix}-parca-${idx + 1}`.slice(0, 165);
          }
          let pSlug = candidateSlug;
          let dupCounter = 2;
          while (usedPieceSlugs.has(pSlug)) {
            pSlug = `${candidateSlug.slice(0, 155)}-${dupCounter++}`;
          }
          usedPieceSlugs.add(pSlug);

          const baseSku = String(piece.sku || `${body.sku || body.slug.toUpperCase()}-P${idx + 1}`).trim();
          let pSku = baseSku;
          let skuCounter = 2;
          while (usedPieceSkus.has(pSku.toUpperCase())) {
            pSku = `${baseSku}-${skuCounter++}`;
          }
          usedPieceSkus.add(pSku.toUpperCase());

          const pPrice = normalizePriceValue(piece.price);
          const pieceCore = {
            slug: pSlug,
            title: pTitle || `${corePayload.title} - Parça ${idx + 1}`,
            sku: pSku,
            kategori: corePayload.kategori || 'Mobilya',
            kisa_aciklama: piece.dimensions ? `${pTitle} (${piece.dimensions})` : `${corePayload.title} koleksiyon parçası`,
            body: String(piece.dimensions || piece.notes || ''),
            ana_resim: pImage || corePayload.ana_resim,
            renkler: Array.isArray(corePayload.renkler) ? corePayload.renkler : [],
            ozellikler: Array.isArray(corePayload.ozellikler) ? corePayload.ozellikler : [],
            populer: false,
            yeni: true,
            updated_at: now,
            created_at: now
          };
          pieceCoresToUpsert.push(pieceCore);

          const prevPieceMeta = extStore.product_meta[pSlug] || {};
          extStore.product_meta[pSlug] = {
            ...prevPieceMeta,
            product_type: 'collection_piece',
            piece_role: pRole,
            price: pPrice,
            gallery_images: pieceGallery,
            design_story: extMeta.design_story,
            ai_details: resolvedAiDetails,
            materials: extMeta.materials,
            dimensions_json: { raw: String(piece.dimensions || '') },
            technical_specs: extMeta.technical_specs,
            marketing_preferences: {
              ...extMeta.marketing_preferences,
              piece_presentation_mode: String(piece.presentation_mode || 'carousel_and_video')
            },
            photo_presentations: pieceGallery.map((gUrl, gIdx) => ({
              url: gUrl,
              role: pRole,
              is_primary: gIdx === 0,
              presentation_mode: String(piece.presentation_mode || 'carousel_and_video'),
              caption: pTitle
            })),
            version: nextVersion,
            updated_at: now
          };

          normalizedPiecesList.push({
            slug: pSlug,
            sku: pSku,
            piece_role: pRole,
            title: pTitle || `${corePayload.title} - Parça ${idx + 1}`,
            dimensions: String(piece.dimensions || ''),
            price: pPrice,
            ana_resim: pImage || corePayload.ana_resim,
            gallery_images: pieceGallery,
            presentation_mode: String(piece.presentation_mode || 'carousel_and_video')
          });

          extStore.collection_products.push({
            id: `cp_${body.slug}_${pSlug}`,
            collection_id: body.slug,
            product_slug: pSlug,
            role_in_collection: pRole,
            presentation_mode: String(piece.presentation_mode || 'carousel_and_video'),
            dimensions: String(piece.dimensions || ''),
            price: pPrice,
            image_url: pImage || corePayload.ana_resim,
            gallery_images: pieceGallery,
            sort_order: idx + 1,
            created_at: now
          });
        }
        extMeta.collection_pieces = normalizedPiecesList;
        extStore.product_meta[body.slug] = extMeta;

        const removedSlugs = [...prevPieceSlugs].filter(oldSlug => oldSlug && oldSlug !== body.slug && !usedPieceSlugs.has(oldSlug));
        for (const remSlug of removedSlugs) {
          delete extStore.product_meta[remSlug];
        }
        const batchPiecePromise = pieceCoresToUpsert.length
          ? supabase('/rest/v1/products?on_conflict=slug', SERVICE_KEY, {
              method: 'POST',
              headers: { Prefer: 'resolution=merge-duplicates,return=minimal' },
              body: JSON.stringify(pieceCoresToUpsert)
            }).catch(() => {})
          : Promise.resolve();
        const cleanupRemovedPromise = removedSlugs.length
          ? Promise.all(removedSlugs.map(rs =>
              supabase(`/rest/v1/products?slug=eq.${encodeURIComponent(rs)}`, SERVICE_KEY, { method: 'DELETE' }).catch(() => {})
            ))
          : Promise.resolve();
        await Promise.all([colUpsertPromise, batchPiecePromise, cleanupRemovedPromise]);
      } else {
        await colUpsertPromise;
      }
    }

    // Koleksiyon parçası ise koleksiyon bağlantılarını güncelle (ürünü kopyalamadan bağlar)
    const colIds = Array.isArray(body.collection_ids)
      ? body.collection_ids.map(String).filter(Boolean)
      : (body.collection_id ? [String(body.collection_id).trim()] : null);

    if (colIds) {
      extStore.collection_products = extStore.collection_products.filter(cp => cp.product_slug !== body.slug);
      for (const cid of colIds) {
        extStore.collection_products.push({
          id: `cp_${cid}_${body.slug}`,
          collection_id: cid,
          product_slug: body.slug,
          role_in_collection: extMeta.piece_role || 'part',
          sort_order: 0,
          created_at: now
        });
        try {
          await supabase('/rest/v1/collection_products?on_conflict=collection_id,product_slug', SERVICE_KEY, {
            method: 'POST',
            headers: { Prefer: 'resolution=merge-duplicates,return=minimal' },
            body: JSON.stringify({
              collection_id: cid,
              product_slug: body.slug,
              role_in_collection: ['main_bed', 'wardrobe', 'nightstand', 'dresser', 'vanity', 'accent', 'part'].includes(extMeta.piece_role) ? extMeta.piece_role : 'part',
              sort_order: 0
            })
          });
        } catch (_) {}
      }
    }

    if (body.marketing_profile && typeof body.marketing_profile === 'object') {
      extStore.marketing_profiles[body.slug] = {
        ...body.marketing_profile,
        product_slug: body.slug,
        updated_at: now
      };
    }

    await writeExtendedCatalogStore(extStore);
    mergedProduct = { ...mergedProduct, ...extMeta, collection_ids: colIds || [] };

  return res.status(200).json({ ok: true, product: mergedProduct });
}

// ── 2. DÖNÜŞTÜRME AYARLARI ──────────────────────────────────────────────────
async function settings(req, res) {
  if (req.method === 'GET') {
    const rows = await supabase(`/rest/v1/site_settings?key=eq.${SETTINGS_KEY}&select=data&limit=1`, ANON_KEY);
    return res.status(200).json({ ok: true, settings: rows?.[0]?.data || {} });
  }
  if (req.method !== 'PUT') {
    res.setHeader('Allow', 'GET, PUT');
    return res.status(405).json({ ok: false, error: 'Method not allowed.' });
  }
  await authenticateRoles(req, ['admin', 'product_manager', 'content_manager']);
  const value = req.body?.settings;
  if (!value || typeof value !== 'object' || Array.isArray(value) || Object.keys(value).length > 1000) {
    return res.status(400).json({ ok: false, error: 'Dönüştürme ayarları geçersiz.' });
  }
  for (const [slug, enabled] of Object.entries(value)) {
    if (!validSlug(slug) || typeof enabled !== 'boolean') return res.status(400).json({ ok: false, error: 'Ayar anahtarı veya değeri geçersiz.' });
  }
  await supabase('/rest/v1/site_settings', SERVICE_KEY, {
    method: 'POST',
    headers: { Prefer: 'resolution=merge-duplicates,return=minimal' },
    body: JSON.stringify({ key: SETTINGS_KEY, data: value, updated_at: new Date().toISOString() })
  });
  return res.status(200).json({ ok: true, settings: value });
}

// ── 3. AI STUDIO VE PAZARLAMA PROFİLLERİ (BÖLÜM 5) ──────────────────────────
async function aiProfiles(req, res) {
  if (req.method === 'GET') {
    const [rows, extStore] = await Promise.all([
      supabase(`/rest/v1/site_settings?key=eq.${AI_STUDIO_KEY}&select=data&limit=1`, ANON_KEY),
      readExtendedCatalogStore()
    ]);
    const base = rows?.[0]?.data || { categories: {}, products: {}, collections: {} };
    const mergedProducts = { ...(base.products || {}), ...(extStore.marketing_profiles || {}) };
    return res.status(200).json({
      ok: true,
      profiles: {
        categories: base.categories || {},
        products: mergedProducts,
        collections: base.collections || {}
      }
    });
  }
  if (!['PUT', 'POST'].includes(req.method)) {
    res.setHeader('Allow', 'GET, PUT, POST');
    return res.status(405).json({ ok: false, error: 'Method not allowed.' });
  }
  await authenticateRoles(req, ['admin', 'product_manager', 'content_manager']);

  // Tekil ürün veya koleksiyon pazarlama profili kaydetme desteği (POST)
  if (req.method === 'POST') {
    const body = req.body || {};
    const targetSlug = String(body.product_slug || body.collection_slug || body.slug || '').trim();
    const profileData = body.profile || body;
    if (!validSlug(targetSlug) || !profileData || typeof profileData !== 'object') {
      return res.status(400).json({ ok: false, error: 'Geçerli ürün/koleksiyon kodu ve profil verisi gerekli.' });
    }
    const rows = await supabase(`/rest/v1/site_settings?key=eq.${AI_STUDIO_KEY}&select=data&limit=1`, SERVICE_KEY);
    const current = rows?.[0]?.data || { categories: {}, products: {}, collections: {} };
    if (!current.products) current.products = {};
    if (!current.collections) current.collections = {};

    const cleanProfile = {
      atmosphere: String(profileData.atmosphere || 'Modern').slice(0, 120),
      lighting: String(profileData.lighting || 'Soft daylight').slice(0, 160),
      color_palette: String(profileData.color_palette || '').slice(0, 300),
      color_palette_config: (profileData.color_palette_config && typeof profileData.color_palette_config === 'object') ? profileData.color_palette_config : {},
      camera_config: (profileData.camera_config && typeof profileData.camera_config === 'object') ? profileData.camera_config : {},
      camera: String(profileData.camera || profileData.camera_config?.angle || '').slice(0, 200),
      music_preference: String(profileData.music_preference || profileData.music || 'Ambient').slice(0, 80),
      music: String(profileData.music || profileData.music_preference || 'Ambient').slice(0, 80),
      marketing_tone: String(profileData.marketing_tone || 'Premium').slice(0, 80),
      decor: String(profileData.decor || profileData.interior_style || '').slice(0, 200),
      notes: String(profileData.notes || '').slice(0, 1000),
      updated_at: new Date().toISOString()
    };

    if (body.collection_slug || body.target_type === 'collection') {
      current.collections[targetSlug] = cleanProfile;
    }
    current.products[targetSlug] = cleanProfile;

    await supabase('/rest/v1/site_settings', SERVICE_KEY, {
      method: 'POST',
      headers: { Prefer: 'resolution=merge-duplicates,return=minimal' },
      body: JSON.stringify({ key: AI_STUDIO_KEY, data: current, updated_at: new Date().toISOString() })
    });

    return res.status(200).json({ ok: true, slug: targetSlug, profile: cleanProfile, saved: true });
  }

  const profiles = req.body?.profiles;
  if (!profiles || typeof profiles !== 'object' || Array.isArray(profiles) ||
      !profiles.categories || typeof profiles.categories !== 'object' ||
      !profiles.products || typeof profiles.products !== 'object' ||
      Object.keys(profiles.categories).length > 100 || Object.keys(profiles.products).length > 1000 ||
      Buffer.byteLength(JSON.stringify(profiles), 'utf8') > 200000) {
    return res.status(400).json({ ok: false, error: 'AI Studio profil verisi geçersiz.' });
  }
  const clean = { categories: {}, products: {}, collections: profiles.collections || {} };
  for (const [key, value] of Object.entries(profiles.categories)) {
    if (!key.trim() || !value || typeof value !== 'object' || Array.isArray(value)) return res.status(400).json({ ok: false, error: 'Kategori profili geçersiz.' });
    clean.categories[key.slice(0, 120)] = value;
  }
  for (const [slug, value] of Object.entries(profiles.products)) {
    if (!validSlug(slug) || !value || typeof value !== 'object' || Array.isArray(value)) return res.status(400).json({ ok: false, error: 'Ürün profili geçersiz.' });
    clean.products[slug] = value;
  }
  await supabase('/rest/v1/site_settings', SERVICE_KEY, {
    method: 'POST',
    headers: { Prefer: 'resolution=merge-duplicates,return=minimal' },
    body: JSON.stringify({ key: AI_STUDIO_KEY, data: clean, updated_at: new Date().toISOString() })
  });
  return res.status(200).json({ ok: true, profiles: clean, saved: true });
}

// ── 4. RESİM & 3D MODEL (.GLB / .GLTF / .USDZ) YÜKLEME ──────────────────────
function sanitizeMediaFolder(rawFolder) {
  const segs = String(rawFolder || 'products')
    .toLowerCase()
    .split('/')
    .map(s => s.replace(/[^a-z0-9_-]/g, ''))
    .filter(Boolean)
    .slice(0, 4);
  return segs.length ? segs.join('/') : 'products';
}

function detectMediaExtAndMime({ mimeType = '', fileName = '', fileExt = '' }) {
  const rawName = String(fileName || '').toLowerCase().trim();
  const rawExt = String(fileExt || (rawName.includes('.') ? rawName.split('.').pop() : '')).toLowerCase().replace(/[^a-z0-9]/g, '');
  const rawMime = String(mimeType || '').toLowerCase().trim();

  if (rawExt === 'glb' || rawMime.includes('gltf-binary')) {
    return { ext: 'glb', contentType: 'model/gltf-binary', is3d: true };
  }
  if (rawExt === 'gltf' || rawMime.includes('gltf+json')) {
    return { ext: 'gltf', contentType: 'model/gltf+json', is3d: true };
  }
  if (rawExt === 'usdz' || rawMime.includes('usdz')) {
    return { ext: 'usdz', contentType: 'model/vnd.usdz+zip', is3d: true };
  }
  if (rawExt === 'webp' || rawMime.includes('webp')) {
    return { ext: 'webp', contentType: 'image/webp', is3d: false };
  }
  if (rawExt === 'png' || rawMime.includes('png')) {
    return { ext: 'png', contentType: 'image/png', is3d: false };
  }
  if (rawExt === 'avif' || rawMime.includes('avif')) {
    return { ext: 'avif', contentType: 'image/avif', is3d: false };
  }
  if (rawExt === 'pdf' || rawMime === 'application/pdf' || rawMime.includes('pdf')) {
    return { ext: 'pdf', contentType: 'application/pdf', is3d: false, isPdf: true, isVideo: false };
  }
  if (rawExt === 'mp4' || rawMime === 'video/mp4') {
    return { ext: 'mp4', contentType: 'video/mp4', is3d: false, isPdf: false, isVideo: true };
  }
  if (rawExt === 'webm' || rawMime === 'video/webm') {
    return { ext: 'webm', contentType: 'video/webm', is3d: false, isPdf: false, isVideo: true };
  }
  if (rawExt === 'svg' || rawMime.includes('svg')) {
    return { ext: 'svg', contentType: 'image/svg+xml', is3d: false, isPdf: false, isVideo: false };
  }
  return { ext: 'jpg', contentType: 'image/jpeg', is3d: false, isPdf: false, isVideo: false };
}

async function media(req, res) {
  if (req.method !== 'POST') {
    res.setHeader('Allow', 'POST');
    return res.status(405).json({ ok: false, error: 'Method not allowed.' });
  }
  await authenticateRoles(req, ['admin', 'product_manager', 'content_manager', 'social_media']);
  const { slug: rawSlug, data_url, mode, mime_type, file_size, folder, file_name, file_ext } = req.body || {};
  const normalizedSlug = String(rawSlug || '')
    .toLowerCase()
    .replace(/[^a-z0-9-]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 140)
    .replace(/-+$/g, '');
  const slug = validSlug(rawSlug) ? String(rawSlug) : (validSlug(normalizedSlug) ? normalizedSlug : '');
  if (!slug) return res.status(400).json({ ok: false, error: 'Geçersiz ürün/medya kodu.' });
  if (!SUPABASE_URL || !SERVICE_KEY) throw error('Storage server configuration is incomplete.', 503);

  const safeFolder = sanitizeMediaFolder(folder);
  const detected = detectMediaExtAndMime({ mimeType: mime_type, fileName: file_name, fileExt: file_ext });

  // Yüksek boyutlu görseller (50 MB), PDF ve video/3D dosyalar (100 MB) için doğrudan Cloudflare R2 imzalı yükleme URL'si üretimi
  if (mode === 'sign') {
    const sizeNum = Number(file_size || 0);
    const maxAllowed = (detected.is3d || detected.isVideo) ? MAX_MODEL_3D_BYTES : MAX_IMAGE_BYTES;
    if (sizeNum > maxAllowed) {
      return res.status(413).json({
        ok: false,
        error: detected.is3d ? '3D model dosyası en fazla 100 MB olabilir.' : (detected.isVideo ? 'Video dosyası en fazla 100 MB olabilir.' : 'Dosya en fazla 50 MB olabilir.')
      });
    }
    const path = `${safeFolder}/${slug}-${Date.now()}-${Math.random().toString(36).slice(2, 6)}.${detected.ext}`;
    const signedUploadUrl = createR2PresignedUrl(path, 'PUT', 3600);
    const publicUrl = getR2PublicUrl(path);
    return res.status(200).json({
      ok: true,
      storage_provider: 'cloudflare_r2',
      path,
      content_type: detected.contentType,
      is_3d: detected.is3d,
      is_pdf: Boolean(detected.isPdf),
      is_video: Boolean(detected.isVideo),
      signed_upload_url: signedUploadUrl,
      public_url: publicUrl
    });
  }

  if (typeof data_url !== 'string') return res.status(400).json({ ok: false, error: 'Medya verisi eksik.' });

  const pdfMatch = data_url.match(/^data:application\/pdf(?:;[^;]+)*;base64,([A-Za-z0-9+/=\s]+)$/i);
  if (pdfMatch) {
    const bytes = Buffer.from(pdfMatch[1], 'base64');
    if (!bytes.length || bytes.length > MAX_IMAGE_BYTES) return res.status(413).json({ ok: false, error: 'PDF en fazla 50 MB olabilir.' });
    const path = `${safeFolder}/${slug}-${Date.now()}-${Math.random().toString(36).slice(2, 6)}.pdf`;
    const up = await uploadBufferToR2(path, bytes, 'application/pdf');
    return res.status(201).json({
      ok: true,
      storage_provider: 'cloudflare_r2',
      is_pdf: true,
      path: up.key,
      public_url: up.publicUrl
    });
  }

  const imgMatch = data_url.match(/^data:(image\/(?:png|jpeg|jpg|webp|avif))(?:;[^;]+)*;base64,([A-Za-z0-9+/=\s]+)$/i);
  if (imgMatch) {
    const rawMime = imgMatch[1].toLowerCase();
    const mime = rawMime === 'image/jpg' ? 'image/jpeg' : rawMime;
    const bytes = Buffer.from(imgMatch[2], 'base64');
    if (!bytes.length || bytes.length > MAX_IMAGE_BYTES) return res.status(413).json({ ok: false, error: 'Görsel en fazla 50 MB olabilir.' });
    const ext = mime === 'image/jpeg' ? 'jpg' : mime === 'image/webp' ? 'webp' : mime === 'image/avif' ? 'avif' : 'png';
    const path = `${safeFolder}/${slug}-${Date.now()}-${Math.random().toString(36).slice(2, 6)}.${ext}`;
    const up = await uploadBufferToR2(path, bytes, mime);
    return res.status(201).json({
      ok: true,
      storage_provider: 'cloudflare_r2',
      path: up.key,
      public_url: up.publicUrl
    });
  }

  // Küçük 3D dosyaları (.glb/.gltf/.usdz <= 4 MB) için sunucu taraflı base64 fallback desteği
  const modelMatch = data_url.match(/^data:(?:model\/gltf-binary|model\/gltf\+json|model\/vnd\.usdz\+zip|application\/octet-stream|);base64,([A-Za-z0-9+/=\s]+)$/);
  if (modelMatch && detected.is3d) {
    const bytes = Buffer.from(modelMatch[1], 'base64');
    if (!bytes.length || bytes.length > MAX_MODEL_3D_BYTES) {
      return res.status(413).json({ ok: false, error: '3D model dosyası geçersiz veya limit aşımı.' });
    }
    const path = `${safeFolder}/${slug}-${Date.now()}.${detected.ext}`;
    const up = await uploadBufferToR2(path, bytes, detected.contentType);
    return res.status(201).json({
      ok: true,
      storage_provider: 'cloudflare_r2',
      is_3d: true,
      path: up.key,
      public_url: up.publicUrl
    });
  }

  return res.status(400).json({ ok: false, error: 'Yalnızca PNG, JPEG, WebP, AVIF görselleri veya GLB, GLTF, USDZ 3D modelleri kabul edilir.' });
}

// ── 4B. MEMBRAN KAPAK MODELLERİ CRUD (2D / 3D + FSD HAZIRLIKLI) ──────────────
function makeDoorSlug(rawCodeOrTitle) {
  const trMap = { ç: 'c', ğ: 'g', ı: 'i', ö: 'o', ş: 's', ü: 'u', Ç: 'c', Ğ: 'g', İ: 'i', Ö: 'o', Ş: 's', Ü: 'u' };
  const clean = String(rawCodeOrTitle || '')
    .replace(/[çğıöşüÇĞİÖŞÜ]/g, m => trMap[m] || m)
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 72);
  return clean ? `kapak-${clean}` : `kapak-${Date.now()}`;
}

async function doors(req, res) {
  if (req.method === 'GET') {
    const extStore = await readExtendedCatalogStore();
    const list = (extStore.door_models || [])
      .map(d => ({
        ...d,
        image_2d_url: normalizePublicR2Url(d.image_2d_url || ''),
        cad_section_url: d.cad_section_url ? normalizePublicR2Url(d.cad_section_url) : '',
        model_3d_url: d.model_3d_url ? normalizePublicR2Url(d.model_3d_url) : '',
        model_usdz_url: d.model_usdz_url ? normalizePublicR2Url(d.model_usdz_url) : ''
      }))
      .sort((a, b) => Number(a.sort_order || 0) - Number(b.sort_order || 0));
    const foilsList = (extStore.foil_swatches || []).length ? extStore.foil_swatches : DEFAULT_FOIL_SWATCHES;
    return res.status(200).json({ ok: true, doors: list, foils: foilsList });
  }

  if (!['POST', 'DELETE'].includes(req.method)) {
    res.setHeader('Allow', 'GET, POST, DELETE');
    return res.status(405).json({ ok: false, error: 'Method not allowed.' });
  }

  await authenticateRoles(req, ['admin', 'product_manager', 'content_manager']);
  const body = req.body || {};

  if (req.method === 'DELETE') {
    const targetSlug = String(body.slug || '').trim();
    const targetCode = String(body.code || '').trim().toUpperCase();
    if (!targetSlug && !targetCode) {
      return res.status(400).json({ ok: false, error: 'Silinecek kapak kodu veya slug gerekli.' });
    }
    const extStore = await readExtendedCatalogStore({ strict: true });
    extStore.door_models = (extStore.door_models || []).filter(d => {
      if (targetSlug && d.slug === targetSlug) return false;
      if (targetCode && String(d.code || '').toUpperCase() === targetCode) return false;
      return true;
    });
    await writeExtendedCatalogStore(extStore);
    return res.status(200).json({ ok: true, deleted: true, slug: targetSlug || targetCode });
  }

  // 4 ZORUNLU ALAN DOĞRULAMASI: Katalog Kodu, Ana Görsel, Varsayılan Renk, 3D Model
  const code = String(body.code || body.sku || '').trim().toUpperCase();
  const image2d = String(body.image_2d_url || body.ana_resim || '').trim();
  const defaultColor = String(body.default_color || '').trim();
  const model3d = String(body.model_3d_url || '').trim();

  if (!code || code.length > 80) {
    return res.status(400).json({ ok: false, error: 'Kapak Katalog Kodu (SKU) zorunludur.' });
  }
  if (!image2d) {
    return res.status(400).json({ ok: false, error: 'Kapak ana görseli (2D) zorunludur.' });
  }
  if (!defaultColor) {
    return res.status(400).json({ ok: false, error: 'Varsayılan kapak rengi zorunludur.' });
  }
  if (!model3d) {
    return res.status(400).json({ ok: false, error: '3D kapak modeli (.glb / .gltf) zorunludur.' });
  }

  const extStore = await readExtendedCatalogStore({ strict: true });
  const existingIdx = (extStore.door_models || []).findIndex(d =>
    (body.slug && d.slug === String(body.slug).trim()) ||
    String(d.code || '').toUpperCase() === code
  );
  const prev = existingIdx >= 0 ? extStore.door_models[existingIdx] : {};
  const slug = (body.slug && validSlug(String(body.slug).trim()))
    ? String(body.slug).trim()
    : (prev.slug || makeDoorSlug(code));

  const seriesKey = Object.prototype.hasOwnProperty.call(DOOR_SERIES_LABELS, String(body.series || '').toLowerCase())
    ? String(body.series).toLowerCase()
    : (prev.series || 'modern');
  const rawPrice = body.base_m2_price;
  const parsedPrice = (rawPrice !== '' && rawPrice !== null && rawPrice !== undefined && Number.isFinite(Number(rawPrice)))
    ? Number(rawPrice)
    : null;
  const now = new Date().toISOString();

  const record = {
    id: prev.id || slug,
    slug,
    entity_type: 'door_model',
    code,
    sku: code,
    title: String(body.title || '').trim() || prev.title || code,
    series: seriesKey,
    series_label: String(body.series_label || '').trim() || DOOR_SERIES_LABELS[seriesKey] || 'Modern & Düz',
    image_2d_url: image2d,
    cad_section_url: body.cad_section_url !== undefined ? String(body.cad_section_url || '').trim() : (prev.cad_section_url || ''),
    model_3d_url: model3d,
    model_usdz_url: body.model_usdz_url !== undefined ? String(body.model_usdz_url || '').trim() : (prev.model_usdz_url || ''),
    default_color: defaultColor,
    default_color_code: body.default_color_code !== undefined ? String(body.default_color_code || '').trim() : (prev.default_color_code || ''),
    default_color_hex: /^#[0-9a-f]{3,8}$/i.test(String(body.default_color_hex || '').trim())
      ? String(body.default_color_hex).trim()
      : (prev.default_color_hex || '#F4F1EA'),
    supported_colors: Array.isArray(body.supported_colors)
      ? body.supported_colors.map(x => String(x || '').trim()).filter(Boolean)
      : (Array.isArray(prev.supported_colors) ? prev.supported_colors : []),
    fsd_model_code: body.fsd_model_code !== undefined ? String(body.fsd_model_code || '').trim() : (prev.fsd_model_code || ''),
    fsd_foil_code: body.fsd_foil_code !== undefined ? String(body.fsd_foil_code || '').trim() : (prev.fsd_foil_code || ''),
    thickness_mm: body.thickness_mm !== undefined ? String(body.thickness_mm || '').trim() : (prev.thickness_mm || ''),
    foil_spec: body.foil_spec !== undefined ? String(body.foil_spec || '').trim() : (prev.foil_spec || ''),
    min_max_mm: body.min_max_mm !== undefined ? String(body.min_max_mm || '').trim() : (prev.min_max_mm || ''),
    base_m2_price: parsedPrice,
    description: body.description !== undefined ? String(body.description || '').trim() : (prev.description || ''),
    promo_quote: body.promo_quote !== undefined ? String(body.promo_quote || '').trim() : (prev.promo_quote || ''),
    features: Array.isArray(body.features)
      ? body.features.map(x => String(x || '').trim()).filter(Boolean)
      : (Array.isArray(prev.features) ? prev.features : []),
    target_site: VALID_TARGET_SITES.has(body.target_site) ? body.target_site : (prev.target_site || 'kapak_web'),
    is_visible: body.is_visible !== undefined ? Boolean(body.is_visible) : (prev.is_visible !== false),
    sort_order: Number.isFinite(Number(body.sort_order)) ? Number(body.sort_order) : Number(prev.sort_order || 0),
    marketing_preferences: (body.marketing_preferences && typeof body.marketing_preferences === 'object')
      ? body.marketing_preferences
      : (prev.marketing_preferences || { camera_style: 'macro_detail', music_style: 'Atmospheric 1', social_auto_publish: true }),
    social_auto_publish: body.social_auto_publish !== undefined ? Boolean(body.social_auto_publish) : (prev.social_auto_publish !== false),
    version: Number(prev.version || 0) + 1,
    created_at: prev.created_at || now,
    updated_at: now
  };

  if (existingIdx >= 0) extStore.door_models[existingIdx] = record;
  else extStore.door_models.unshift(record);

  await writeExtendedCatalogStore(extStore);
  return res.status(200).json({ ok: true, door: record });
}

// ── 4C. FOLYO RENK KARTELASI CRUD ────────────────────────────────────────────
async function foils(req, res) {
  if (req.method === 'GET') {
    const extStore = await readExtendedCatalogStore();
    const list = (extStore.foil_swatches || []).length ? extStore.foil_swatches : DEFAULT_FOIL_SWATCHES;
    return res.status(200).json({ ok: true, foils: list });
  }
  if (!['POST', 'DELETE'].includes(req.method)) {
    res.setHeader('Allow', 'GET, POST, DELETE');
    return res.status(405).json({ ok: false, error: 'Method not allowed.' });
  }
  await authenticateRoles(req, ['admin', 'product_manager', 'content_manager']);
  const extStore = await readExtendedCatalogStore({ strict: true });
  const body = req.body || {};
  const baseList = (extStore.foil_swatches || []).length ? [...extStore.foil_swatches] : [...DEFAULT_FOIL_SWATCHES];

  if (req.method === 'DELETE') {
    const code = String(body.code || '').trim().toUpperCase();
    if (!code) return res.status(400).json({ ok: false, error: 'Folyo kodu gerekli.' });
    extStore.foil_swatches = baseList.filter(f => String(f.code || '').toUpperCase() !== code);
    await writeExtendedCatalogStore(extStore);
    return res.status(200).json({ ok: true, deleted: true, code });
  }

  const code = String(body.code || '').trim().toUpperCase();
  const name = String(body.name || '').trim();
  if (!code || !name) return res.status(400).json({ ok: false, error: 'Folyo kodu ve renk adı zorunludur.' });

  const swatch = {
    code,
    name,
    series: String(body.series || 'Mat / Soft-Touch').trim(),
    finish: String(body.finish || 'Mat PET').trim(),
    hex_color: /^#[0-9a-f]{3,8}$/i.test(String(body.hex_color || '').trim()) ? String(body.hex_color).trim() : '#D3C9BD',
    roughness: Number.isFinite(Number(body.roughness)) ? Math.max(0.05, Math.min(1, Number(body.roughness))) : 0.75,
    texture_map_url: String(body.texture_map_url || '').trim(),
    fsd_foil_code: String(body.fsd_foil_code || '').trim()
  };

  const idx = baseList.findIndex(f => String(f.code || '').toUpperCase() === code);
  if (idx >= 0) baseList[idx] = { ...baseList[idx], ...swatch };
  else baseList.push(swatch);

  extStore.foil_swatches = baseList;
  await writeExtendedCatalogStore(extStore);
  return res.status(200).json({ ok: true, foil: swatch, foils: baseList });
}

// ── 5. KOLEKSİYONLAR CRUD (BÖLÜM 4.1 MERKEZİ KOLEKSİYON YÖNETİMİ) ───────────
async function collections(req, res) {
  if (req.method === 'GET') {
    const slug = req.query?.slug ? String(req.query.slug).trim() : '';
    const extStore = await readExtendedCatalogStore();
    let dbCols = [];
    let dbParts = [];
    let allProducts = [];

    try {
      dbCols = await supabase('/rest/v1/collections?select=*&order=sort_order.asc,created_at.asc', ANON_KEY);
    } catch (_) {
      dbCols = [];
    }
    try {
      allProducts = await supabase('/rest/v1/products?select=*', ANON_KEY);
    } catch (_) {
      allProducts = [];
    }
    try {
      dbParts = await supabase('/rest/v1/collection_products?select=*&order=sort_order.asc', ANON_KEY);
    } catch (_) {
      dbParts = [];
    }

    // DB ve site_settings koleksiyonlarını birleştir
    const colMap = new Map();
    for (const c of (Array.isArray(dbCols) ? dbCols : [])) {
      colMap.set(c.slug, c);
    }
    for (const c of (extStore.collections || [])) {
      const existing = colMap.get(c.slug) || {};
      colMap.set(c.slug, { ...existing, ...c, id: existing.id || c.id || c.slug });
    }

    // Parça ilişkilerini birleştir (extStore kayıtları güncel galeri/ölçü/fiyat verisini içerir)
    const combinedPartsMap = new Map();
    for (const dp of (Array.isArray(dbParts) ? dbParts : [])) {
      if (dp?.collection_id && dp?.product_slug) {
        combinedPartsMap.set(`${dp.collection_id}::${dp.product_slug}`, { ...dp });
      }
    }
    for (const cp of (extStore.collection_products || [])) {
      if (cp?.collection_id && cp?.product_slug) {
        const k = `${cp.collection_id}::${cp.product_slug}`;
        const prev = combinedPartsMap.get(k) || {};
        combinedPartsMap.set(k, { ...prev, ...cp });
      }
    }
    const combinedParts = Array.from(combinedPartsMap.values());

    // Otomatik Koleksiyon ve Parça Keşfi (Modül 7'de collection_pieces açıkça yönetilenlerde silinmiş parçaları geri getirme)
    const explicitManagedCols = new Set(
      Object.entries(extStore.product_meta || {})
        .filter(([, meta]) => meta?.product_type === 'collection' && Array.isArray(meta?.collection_pieces) && meta.collection_pieces.length > 0)
        .map(([colSlug]) => colSlug)
    );
    for (const p of (allProducts || [])) {
      if (!p || !p.slug) continue;
      if (PIECE_SLUG_REGEX.test(p.slug)) {
        const parentSlug = p.slug.replace(PIECE_SLUG_REGEX, '');
        if (explicitManagedCols.has(parentSlug)) continue;
        if (!colMap.has(parentSlug)) {
          const parentProd = (allProducts || []).find(x => x.slug === parentSlug);
          if (parentProd) {
            const rawTitle = parentProd.title || parentSlug.split('-').map(s => s.charAt(0).toUpperCase() + s.slice(1)).join(' ');
            const colTitle = rawTitle.toLowerCase().includes('koleksiyon') ? rawTitle : `${rawTitle} Koleksiyonu`;
            colMap.set(parentSlug, {
              slug: parentSlug,
              id: parentSlug,
              title: colTitle,
              name: colTitle,
              kategori: parentProd?.kategori || 'Yatak Odası',
              hero_image: parentProd?.ana_resim || '',
              hero_image_url: parentProd?.ana_resim || '',
              promo_quote: parentProd?.kisa_aciklama || parentProd?.body || ''
            });
          } else {
            // Ana koleksiyonu silinmiş öksüz parça: Hayalet koleksiyon üretilmesini engelle.
            if (SERVICE_KEY) {
              supabase(`/rest/v1/products?slug=eq.${encodeURIComponent(p.slug)}`, SERVICE_KEY, { method: 'DELETE' }).catch(() => {});
            }
            continue;
          }
        }
        if (!combinedParts.some(x => x.collection_id === parentSlug && x.product_slug === p.slug)) {
          combinedParts.push({
            collection_id: parentSlug,
            product_slug: p.slug
          });
        }
      }
    }

    const enrichedList = Array.from(colMap.values()).map(col => {
      const colMeta = extStore.product_meta?.[col.slug] || {};
      const colParts = combinedParts
        .filter(cp => cp.collection_id === col.id || cp.collection_id === col.slug)
        .map(cp => {
          const prod = allProducts.find(p => p.slug === cp.product_slug) || null;
          const prodMeta = extStore.product_meta?.[cp.product_slug] || {};
          const pieceGallery = normalizeGalleryList(
            Array.isArray(cp.gallery_images) && cp.gallery_images.length ? cp.gallery_images : prodMeta.gallery_images,
            prod?.ana_resim || cp.image_url || ''
          );
          return {
            ...cp,
            title: prod?.title || cp.product_slug,
            sku: prod?.sku || null,
            price: normalizePriceValue(cp.price ?? prodMeta.price ?? prod?.price),
            ana_resim: pieceGallery[0] || prod?.ana_resim || '',
            gallery_images: pieceGallery,
            ozellikler: prod?.ozellikler || [],
            renkler: prod?.renkler || [],
            olculer: prod?.body || null,
            products: prod
          };
        });

      const resolvedColAiDetails = Array.isArray(col.ai_details) && col.ai_details.length
        ? col.ai_details
        : (Array.isArray(colMeta.ai_details) ? colMeta.ai_details : []);
      const resolvedColHashtags = normalizeHashtagList(
        (Array.isArray(col.social_hashtags) && col.social_hashtags.length) ? col.social_hashtags : (colMeta.social_hashtags || [])
      );

      return {
        ...col,
        name: col.title || col.name,
        code: col.code || col.slug,
        price: normalizePriceValue(col.price ?? colMeta.price),
        hero_image_url: col.hero_image || col.hero_image_url || '',
        ai_details: resolvedColAiDetails,
        social_hashtags: resolvedColHashtags,
        ai_focal_plan: col.ai_focal_plan || colMeta.ai_focal_plan || null,
        status: col.is_visible === false ? 'draft' : 'active',
        sort_order: typeof col.sort_order === 'number' ? col.sort_order : 0,
        parts: colParts
      };
    }).sort((a, b) => Number(a.sort_order || 0) - Number(b.sort_order || 0));

    if (slug) {
      if (!validSlug(slug)) return res.status(400).json({ ok: false, error: 'Geçersiz koleksiyon slug.' });
      const found = enrichedList.find(c => c.slug === slug || c.id === slug);
      if (!found) return res.status(404).json({ ok: false, error: 'Koleksiyon bulunamadı.' });
      return res.status(200).json({ ok: true, collection: found, parts: found.parts || [] });
    }

    return res.status(200).json({ ok: true, collections: enrichedList, data: enrichedList });
  }

  if (!['POST', 'DELETE'].includes(req.method)) {
    res.setHeader('Allow', 'GET, POST, DELETE');
    return res.status(405).json({ ok: false, error: 'Method not allowed.' });
  }

  await authenticateRoles(req, ['admin', 'product_manager', 'content_manager']);
  const body = req.body || {};

  if (req.method === 'DELETE') {
    const slug = String(body.slug || '').trim();
    if (!validSlug(slug)) return res.status(400).json({ ok: false, error: 'Geçersiz koleksiyon kodu.' });
    try {
      await supabase(`/rest/v1/collections?slug=eq.${encodeURIComponent(slug)}`, SERVICE_KEY, { method: 'DELETE' });
    } catch (_) {}
    try {
      await supabase(`/rest/v1/products?slug=eq.${encodeURIComponent(slug)}`, SERVICE_KEY, { method: 'DELETE' });
      await supabase(`/rest/v1/products?slug=like.${encodeURIComponent(slug)}-%`, SERVICE_KEY, { method: 'DELETE' });
    } catch (_) {}
    const extStore = await readExtendedCatalogStore({ strict: true });
    extStore.collections = (extStore.collections || []).filter(c => c.slug !== slug);
    extStore.collection_products = (extStore.collection_products || []).filter(cp => cp.collection_id !== slug && !cp.product_slug.startsWith(slug + '-'));
    delete extStore.product_meta[slug];
    for (const k of Object.keys(extStore.product_meta || {})) {
      if (k.startsWith(slug + '-')) delete extStore.product_meta[k];
    }
    await writeExtendedCatalogStore(extStore);
    return res.status(200).json({ ok: true, deleted: true, slug });
  }

  const slug = String(body.slug || '').trim();
  const title = String(body.title || body.name || '').trim();
  const hero_image = String(body.hero_image || body.hero_image_url || '').trim();
  if (!validSlug(slug) || !title || !hero_image) {
    return res.status(400).json({ ok: false, error: 'Koleksiyon kodu (slug), adı ve ana tanıtım görseli zorunludur.' });
  }

  const now = new Date().toISOString();
  const dbPayload = {
    slug,
    title,
    category: String(body.category || 'Yatak Odası').trim(),
    short_description: body.short_description ? String(body.short_description).trim() : '',
    design_story: body.design_story ? String(body.design_story).trim() : '',
    hero_image,
    color_palette: Array.isArray(body.color_palette) ? body.color_palette : [],
    is_visible: body.is_visible !== false,
    sort_order: typeof body.sort_order === 'number' ? body.sort_order : 0,
    updated_at: now
  };

  let savedCol = null;
  try {
    const saved = await supabase('/rest/v1/collections?on_conflict=slug', SERVICE_KEY, {
      method: 'POST',
      headers: { Prefer: 'resolution=merge-duplicates,return=representation' },
      body: JSON.stringify(dbPayload)
    });
    savedCol = saved?.[0] || null;
  } catch (_) {}

  const extStore = await readExtendedCatalogStore({ strict: true });
  const existingIdx = (extStore.collections || []).findIndex(c => c.slug === slug);
  const prevRec = existingIdx >= 0 ? extStore.collections[existingIdx] : {};
  const prevVersion = Number(prevRec.version || 0);

  const fullColRecord = {
    ...prevRec,
    id: savedCol?.id || (prevRec.id || slug),
    ...dbPayload,
    code: body.code ? String(body.code).trim() : (prevRec.code || slug.toUpperCase()),
    description: body.description ? String(body.description).trim() : (dbPayload.short_description || prevRec.description || ''),
    city: body.city !== undefined ? String(body.city || '').trim() : (prevRec.city || ''),
    country: body.country !== undefined ? String(body.country || '').trim() : (prevRec.country || ''),
    coords: body.coords !== undefined ? String(body.coords || '').trim() : (prevRec.coords || ''),
    aurora: (body.aurora && typeof body.aurora === 'object') ? body.aurora : (prevRec.aurora || null),
    scene_config: (body.scene_config !== undefined) ? body.scene_config : (prevRec.scene_config || null),
    ai_focal_plan: (body.ai_focal_plan !== undefined) ? body.ai_focal_plan : (prevRec.ai_focal_plan || null),
    ambient_image_url: body.ambient_image_url !== undefined ? String(body.ambient_image_url || '').trim() : (prevRec.ambient_image_url || ''),
    features: Array.isArray(body.features) ? body.features : (prevRec.features || []),
    materials: Array.isArray(body.materials) ? body.materials : (prevRec.materials || []),
    dimensions: (body.dimensions && typeof body.dimensions === 'object') ? body.dimensions : (prevRec.dimensions || {}),
    technical_specs: (body.technical_specs && typeof body.technical_specs === 'object') ? body.technical_specs : (prevRec.technical_specs || {}),
    video_urls: Array.isArray(body.video_urls) ? body.video_urls : (prevRec.video_urls || []),
    marketing_preferences: (body.marketing_preferences && typeof body.marketing_preferences === 'object') ? body.marketing_preferences : (prevRec.marketing_preferences || {}),
    version: prevVersion + 1
  };

  if (existingIdx >= 0) extStore.collections[existingIdx] = fullColRecord;
  else extStore.collections.push(fullColRecord);

  // Eğer koleksiyon kaydedilirken bağlı ürün listesi (product_slugs) gönderildiyse eşleştir
  if (Array.isArray(body.product_slugs)) {
    const colId = fullColRecord.id;
    extStore.collection_products = (extStore.collection_products || []).filter(
      cp => cp.collection_id !== colId && cp.collection_id !== slug
    );
    body.product_slugs.forEach((pItem, idx) => {
      const pSlug = typeof pItem === 'string' ? pItem : pItem?.product_slug;
      const pRole = typeof pItem === 'object' && pItem?.role_in_collection ? pItem.role_in_collection : 'part';
      if (validSlug(pSlug)) {
        extStore.collection_products.push({
          id: `cp_${colId}_${pSlug}`,
          collection_id: colId,
          product_slug: pSlug,
          role_in_collection: pRole,
          sort_order: idx + 1,
          created_at: now
        });
      }
    });
  }

  await writeExtendedCatalogStore(extStore);
  return res.status(200).json({ ok: true, collection: fullColRecord });
}

// ── 6. KOLEKSİYON PARÇA İLİŞKİLERİ (ÜRÜN KOPYALAMADAN ÇOKLU BAĞLAMA) ────────
async function collectionProducts(req, res) {
  if (req.method === 'GET') {
    const colId = String(req.query?.collection_id || '').trim();
    const prodSlug = String(req.query?.product_slug || '').trim();
    const extStore = await readExtendedCatalogStore();
    let dbRows = [];
    try {
      let q = '/rest/v1/collection_products?select=*,products(*)&order=sort_order.asc';
      if (colId) q += `&collection_id=eq.${encodeURIComponent(colId)}`;
      if (prodSlug) q += `&product_slug=eq.${encodeURIComponent(prodSlug)}`;
      dbRows = await supabase(q, ANON_KEY);
    } catch (_) {
      dbRows = [];
    }

    const combined = [...(Array.isArray(dbRows) ? dbRows : [])];
    for (const cp of (extStore.collection_products || [])) {
      const matchesCol = !colId || cp.collection_id === colId;
      const matchesProd = !prodSlug || cp.product_slug === prodSlug;
      if (matchesCol && matchesProd && !combined.some(x => x.collection_id === cp.collection_id && x.product_slug === cp.product_slug)) {
        combined.push(cp);
      }
    }
    return res.status(200).json({ ok: true, items: combined });
  }

  await authenticateRoles(req, ['admin', 'product_manager', 'content_manager']);
  const body = req.body || {};

  if (req.method === 'DELETE') {
    const colId = String(body.collection_id || '').trim();
    const prodSlug = String(body.product_slug || '').trim();
    if (!colId || !prodSlug) return res.status(400).json({ ok: false, error: 'collection_id ve product_slug zorunlu.' });
    try {
      await supabase(`/rest/v1/collection_products?collection_id=eq.${encodeURIComponent(colId)}&product_slug=eq.${encodeURIComponent(prodSlug)}`, SERVICE_KEY, { method: 'DELETE' });
    } catch (_) {}
    const extStore = await readExtendedCatalogStore({ strict: true });
    extStore.collection_products = (extStore.collection_products || []).filter(
      cp => !(cp.collection_id === colId && cp.product_slug === prodSlug)
    );
    await writeExtendedCatalogStore(extStore);
    return res.status(200).json({ ok: true, removed: true });
  }

  if (req.method === 'POST') {
    const colId = String(body.collection_id || '').trim();
    const prodSlug = String(body.product_slug || '').trim();
    if (!colId || !validSlug(prodSlug)) return res.status(400).json({ ok: false, error: 'collection_id ve geçerli product_slug zorunlu.' });

    const role = String(body.role_in_collection || 'part').toLowerCase();
    const dbSafeRole = ['main_bed', 'wardrobe', 'nightstand', 'dresser', 'vanity', 'accent', 'part'].includes(role) ? role : 'part';
    const payload = {
      collection_id: colId,
      product_slug: prodSlug,
      role_in_collection: dbSafeRole,
      sort_order: typeof body.sort_order === 'number' ? body.sort_order : 0
    };

    let savedItem = null;
    try {
      const saved = await supabase('/rest/v1/collection_products?on_conflict=collection_id,product_slug', SERVICE_KEY, {
        method: 'POST',
        headers: { Prefer: 'resolution=merge-duplicates,return=representation' },
        body: JSON.stringify(payload)
      });
      savedItem = saved?.[0] || null;
    } catch (_) {}

    const extStore = await readExtendedCatalogStore({ strict: true });
    extStore.collection_products = (extStore.collection_products || []).filter(
      cp => !(cp.collection_id === colId && cp.product_slug === prodSlug)
    );
    const record = {
      id: savedItem?.id || `cp_${colId}_${prodSlug}`,
      collection_id: colId,
      product_slug: prodSlug,
      role_in_collection: role,
      sort_order: payload.sort_order,
      created_at: new Date().toISOString()
    };
    extStore.collection_products.push(record);
    await writeExtendedCatalogStore(extStore);

    return res.status(200).json({ ok: true, item: record });
  }

  res.setHeader('Allow', 'GET, POST, DELETE');
  return res.status(405).json({ ok: false, error: 'Method not allowed.' });
}

// ── 7. 9 KATEGORİLİ MEDYA KÜTÜPHANESİ VE GERÇEK/AI AYRIMI (BÖLÜM 4.5 & 4.6) ─
async function productMedia(req, res) {
  if (req.method === 'GET') {
    const slug = req.query?.product_slug ? String(req.query.product_slug).trim() : '';
    const colId = req.query?.collection_id ? String(req.query.collection_id).trim() : '';
    const sourceFilter = req.query?.source_type ? String(req.query.source_type).trim().toLowerCase() : '';
    const categoryFilter = req.query?.media_type ? String(req.query.media_type).trim().toLowerCase() : '';

    const extStore = await readExtendedCatalogStore();
    let dbRows = [];
    try {
      let query = '/rest/v1/product_media?select=*&order=sort_order.asc,created_at.desc';
      if (slug) query += `&product_slug=eq.${encodeURIComponent(slug)}`;
      if (colId) query += `&collection_id=eq.${encodeURIComponent(colId)}`;
      dbRows = await supabase(query, ANON_KEY);
    } catch (_) {
      dbRows = [];
    }

    const mediaMap = new Map();
    for (const m of (Array.isArray(dbRows) ? dbRows : [])) {
      mediaMap.set(m.id || m.media_url, m);
    }
    for (const m of (extStore.media || [])) {
      const matchesSlug = !slug || m.product_slug === slug;
      const matchesCol = !colId || m.collection_id === colId;
      if (matchesSlug && matchesCol) {
        const existing = mediaMap.get(m.id || m.media_url) || {};
        mediaMap.set(m.id || m.media_url, { ...existing, ...m });
      }
    }

    let list = Array.from(mediaMap.values()).map(m => ({
      ...m,
      tags: Array.isArray(m.tags) && m.tags.length ? m.tags : [m.media_type || 'hero'],
      is_real_photo: ['real', 'original'].includes(String(m.source_type || 'real').toLowerCase()),
      is_ai_generated: ['ai_generated', 'ai_banana', 'cad_render'].includes(String(m.source_type || '').toLowerCase())
    }));

    if (sourceFilter) {
      if (sourceFilter === 'real') list = list.filter(m => m.is_real_photo);
      else if (sourceFilter === 'ai_generated') list = list.filter(m => m.is_ai_generated);
    }
    if (categoryFilter) {
      list = list.filter(m =>
        String(m.media_type || '').toLowerCase() === categoryFilter ||
        (Array.isArray(m.tags) && m.tags.map(t => String(t).toLowerCase()).includes(categoryFilter))
      );
    }

    return res.status(200).json({ ok: true, media: list });
  }

  await authenticateRoles(req, ['admin', 'product_manager', 'content_manager']);
  const body = req.body || {};

  if (req.method === 'DELETE') {
    const id = String(body.id || '').trim();
    if (!id) return res.status(400).json({ ok: false, error: 'Medya ID gerekli.' });
    try {
      await supabase(`/rest/v1/product_media?id=eq.${encodeURIComponent(id)}`, SERVICE_KEY, { method: 'DELETE' });
    } catch (_) {}
    const extStore = await readExtendedCatalogStore({ strict: true });
    extStore.media = (extStore.media || []).filter(m => m.id !== id);
    await writeExtendedCatalogStore(extStore);
    return res.status(200).json({ ok: true, deleted: true, id });
  }

  if (req.method === 'POST') {
    const media_url = String(body.media_url || '').trim();
    if (!media_url) return res.status(400).json({ ok: false, error: 'media_url zorunludur.' });

    const requestedType = String(body.media_type || 'hero').toLowerCase();
    const media_type = VALID_MEDIA_TYPES.has(requestedType) ? requestedType : 'hero';
    // Eski DB kısıtlamasıyla uyumlu tip
    const dbSafeType = ['hero', 'detail', 'isolated', 'texture', 'carousel', 'video', 'technical'].includes(media_type)
      ? media_type
      : 'hero';

    const requestedSource = String(body.source_type || 'real').toLowerCase();
    const source_type = VALID_SOURCE_TYPES.has(requestedSource) ? requestedSource : 'real';
    const dbSafeSource = source_type === 'real' ? 'original' : source_type;

    const tags = Array.isArray(body.tags) && body.tags.length
      ? body.tags.map(t => String(t).toLowerCase()).filter(t => VALID_MEDIA_TYPES.has(t))
      : [media_type];

    const dbPayload = {
      product_slug: body.product_slug ? String(body.product_slug).trim() : null,
      collection_id: (body.collection_id && /^[0-9a-f-]{36}$/i.test(String(body.collection_id))) ? String(body.collection_id).trim() : null,
      media_url,
      media_type: dbSafeType,
      source_type: dbSafeSource,
      approval_status: String(body.approval_status || 'approved').toLowerCase(),
      aspect_ratio: String(body.aspect_ratio || '1:1'),
      sort_order: typeof body.sort_order === 'number' ? body.sort_order : 0,
      caption: body.caption ? String(body.caption).trim() : null
    };

    let savedRow = null;
    try {
      const saved = await supabase('/rest/v1/product_media', SERVICE_KEY, {
        method: 'POST',
        headers: { Prefer: 'return=representation' },
        body: JSON.stringify(dbPayload)
      });
      savedRow = saved?.[0] || null;
    } catch (_) {}

    const extStore = await readExtendedCatalogStore({ strict: true });
    const fullMedia = {
      id: savedRow?.id || `media_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`,
      ...dbPayload,
      collection_id: body.collection_id ? String(body.collection_id).trim() : null,
      media_type,
      source_type,
      tags,
      fidelity_verified: body.fidelity_verified !== false,
      created_at: savedRow?.created_at || new Date().toISOString()
    };
    extStore.media = [fullMedia, ...(extStore.media || []).filter(m => m.id !== fullMedia.id)];
    await writeExtendedCatalogStore(extStore);

    return res.status(201).json({ ok: true, media: fullMedia });
  }

  res.setHeader('Allow', 'GET, POST, DELETE');
  return res.status(405).json({ ok: false, error: 'Method not allowed.' });
}

// ── 8. TEKLİF TALEPLERİ & CRM BAĞLANTISI ────────────────────────────────────
async function quotes(req, res) {
  if (req.method === 'POST') {
    const body = req.body || {};
    const name = String(body.customer_name || '').trim();
    const phone = String(body.customer_phone || '').trim();
    if (!name || !phone || phone.length < 7) {
      return res.status(400).json({ ok: false, error: 'Ad soyad ve geçerli telefon numarası zorunludur.' });
    }

    const quoteNumber = `GM-${Date.now().toString(36).toUpperCase()}-${Math.floor(100 + Math.random() * 900)}`;
    const payload = {
      quote_number: quoteNumber,
      product_slug: body.product_slug ? String(body.product_slug).trim() : null,
      collection_slug: body.collection_slug ? String(body.collection_slug).trim() : null,
      variant_id: body.variant_id ? String(body.variant_id).trim() : null,
      customer_name: name,
      customer_phone: phone,
      customer_email: body.customer_email ? String(body.customer_email).trim() : null,
      customer_city: body.customer_city ? String(body.customer_city).trim() : null,
      request_type: String(body.request_type || 'catalog_price'),
      custom_notes: body.custom_notes ? String(body.custom_notes).slice(0, 2000) : null,
      status: 'new',
      source_channel: String(body.source_channel || 'web_showroom'),
      created_at: new Date().toISOString()
    };

    const saved = await supabase('/rest/v1/quote_requests', SERVICE_KEY, {
      method: 'POST',
      headers: { Prefer: 'return=representation' },
      body: JSON.stringify(payload)
    });

    return res.status(201).json({
      ok: true,
      quote_number: quoteNumber,
      message: 'Teklif talebiniz başarıyla alındı. Fabrika satış temsilcimiz en kısa sürede sizinle iletişime geçecektir.',
      quote: saved?.[0] || null
    });
  }

  await authenticateRoles(req, ['admin', 'product_manager', 'content_manager']);

  if (req.method === 'GET') {
    const rows = await supabase('/rest/v1/quote_requests?select=*&order=created_at.desc&limit=100', SERVICE_KEY).catch(() => []);
    return res.status(200).json({ ok: true, quotes: rows || [], data: rows || [] });
  }

  if (req.method === 'PATCH' || req.method === 'PUT') {
    const id = String(req.body?.id || '').trim();
    const status = String(req.body?.status || '').trim();
    if (!id || !status) return res.status(400).json({ ok: false, error: 'Talep ID ve yeni durum zorunludur.' });

    const updated = await supabase(`/rest/v1/quote_requests?id=eq.${encodeURIComponent(id)}`, SERVICE_KEY, {
      method: 'PATCH',
      headers: { Prefer: 'return=representation' },
      body: JSON.stringify({ status, updated_at: new Date().toISOString() })
    });
    return res.status(200).json({ ok: true, quote: updated?.[0] || null });
  }

  res.setHeader('Allow', 'GET, POST, PATCH');
  return res.status(405).json({ ok: false, error: 'Method not allowed.' });
}

// ── 9. DİJİTAL SHOWROOM ENTEGRE ÇEKME ────────────────────────────────────────
async function showroom(req, res) {
  if (req.method !== 'GET') {
    res.setHeader('Allow', 'GET');
    return res.status(405).json({ ok: false, error: 'Method not allowed.' });
  }

  try {
    const [colsRes, prodsRes, colProdsRes, mediaRes, extStore] = await Promise.all([
      supabase('/rest/v1/collections?is_visible=eq.true&order=sort_order.asc,created_at.asc', ANON_KEY).catch(() => []),
      supabase('/rest/v1/products?order=created_at.desc', ANON_KEY).catch(() => []),
      supabase('/rest/v1/collection_products?select=*&order=sort_order.asc', ANON_KEY).catch(() => []),
      supabase('/rest/v1/product_media?approval_status=eq.approved&order=sort_order.asc', ANON_KEY).catch(() => []),
      readExtendedCatalogStore()
    ]);

    const colMap = new Map();
    for (const c of (Array.isArray(colsRes) ? colsRes : [])) colMap.set(c.slug, c);
    for (const c of (extStore.collections || [])) {
      if (c.is_visible !== false) colMap.set(c.slug, { ...(colMap.get(c.slug) || {}), ...c });
    }

    return res.status(200).json({
      ok: true,
      showroom: {
        brand: {
          name: 'Global Mobilya',
          title: 'Premium Dijital Showroom & Mimari Koleksiyonlar',
          phone: '0 (505) 015 1035',
          whatsapp: 'https://wa.me/905050151035'
        },
        collections: Array.from(colMap.values()),
        products: Array.isArray(prodsRes) ? prodsRes : [],
        collection_products: [...(Array.isArray(colProdsRes) ? colProdsRes : []), ...(extStore.collection_products || [])],
        media: [...(Array.isArray(mediaRes) ? mediaRes : []), ...(extStore.media || [])]
      }
    });
  } catch (err) {
    return res.status(500).json({ ok: false, error: 'Showroom verileri yüklenemedi: ' + err.message });
  }
}

// ── GEMINI VISION AI İLE ANA TANITIM GÖRSELİNDEN GENEL ÖZELLİK ÜRETİMİ ───────
async function extractInlineImagePart(imageInput) {
  const raw = String(imageInput || '').trim();
  if (!raw) return null;
  try {
    const dataMatch = raw.match(/^data:(image\/[a-zA-Z0-9.+-]+);base64,(.+)$/);
    if (dataMatch) {
      return {
        inline_data: {
          mime_type: dataMatch[1],
          data: dataMatch[2]
        }
      };
    }
    const candidateUrls = [];
    const cdnBase = String(process.env.R2_PUBLIC_URL || 'https://cdn.globalkapakmobilya.com').replace(/\/+$/, '');
    if (raw.startsWith('http://') || raw.startsWith('https://')) {
      const r2ProxyMatch = raw.match(/^https?:\/\/[^/]+\/r2\/(.+)$/i);
      if (r2ProxyMatch) {
        candidateUrls.push(`${cdnBase}/${r2ProxyMatch[1].replace(/^\/+/, '')}`);
      }
      candidateUrls.push(raw);
    } else if (raw.startsWith('/r2/')) {
      const keyPath = raw.replace(/^\/r2\/+/, '');
      candidateUrls.push(`${cdnBase}/${keyPath}`);
      candidateUrls.push(`https://erp.globalkapakmobilya.com${raw}`);
    } else {
      const cleanRel = raw.startsWith('/') ? raw : `/${raw}`;
      candidateUrls.push(`https://globalkapakmobilya.com${cleanRel}`);
      candidateUrls.push(`https://erp.globalkapakmobilya.com${cleanRel}`);
    }

    for (const resolvedUrl of candidateUrls) {
      try {
        const ctrl = new AbortController();
        const timer = setTimeout(() => ctrl.abort(), 9000);
        const imgResp = await fetch(resolvedUrl, { signal: ctrl.signal });
        clearTimeout(timer);
        if (!imgResp.ok) continue;
        const contentType = (imgResp.headers.get('content-type') || 'image/jpeg').split(';')[0].trim();
        const ab = await imgResp.arrayBuffer();
        const base64Data = Buffer.from(ab).toString('base64');
        if (!base64Data) continue;
        return {
          inline_data: {
            mime_type: contentType.startsWith('image/') ? contentType : 'image/jpeg',
            data: base64Data
          }
        };
      } catch (_) {}
    }
    return null;
  } catch (_) {
    return null;
  }
}

function getCategoryFallbackFeatures(kategori = '') {
  const fallbacks = {
    'Yatak Odası': [
      '1. Sınıf E1 Sertifikalı Doğal Ahşap Gövde Yapısı',
      'Frenli Sessiz Menteşe ve Tam Açılır Ray Sistemi',
      'Geniş Hacimli Fonksiyonel Depolama Alanı',
      'Yüksek Ayaklı Kolay Temizlenebilir Mimari Tasarım'
    ],
    'Genç Odası': [
      '1. Sınıf E1 Kalite Sağlığa Zararsız Ahşap Gövde',
      'Çizilmeye Dayanıklı İpek Mat Yüzey Teknolojisi',
      'Ergonomik Çalışma ve Depolama Çözümleri',
      'Sessiz Frenli Ray ve Menteşe Donanımı'
    ],
    'Dolap Koleksiyonları': [
      'Zeminden Tavana Uyumlu 1. Sınıf Modüler Gövde',
      'Geniş Askılık ve Fonksiyonel İç Raf Düzeni',
      'Sessiz Kapanan Frenli Menteşe ve Ray Sistemi',
      'Uzun Ömürlü Çizilmeye Dayanıklı Yüzey Teknolojisi'
    ],
    'Kahve Köşesi Koleksiyonları': [
      'Ergonomik Barista Tezgâhı ve Üst Vitrin Depolaması',
      'Sıcak Ortam Aydınlatmasına Uygun Cam Vitrin Detayları',
      'Fonksiyonel Çekmece ve Saklama Bölmeleri',
      'Modern Mimari Çizgiler ve Dayanıklı Doğal Yüzey'
    ],
    'Şifonyer': [
      '1. Sınıf Ahşap Gövde ve İnce Kenar İşçiliği',
      'Tam Açılır Frenli Teleskopik Ray Sistemi',
      'Geniş İç Hacimli Çoklu Çekmece Düzeni',
      'Ergonomik Yüksek Ayak Tasarımı'
    ],
    'Portmanto': [
      '1. Sınıf E1 Ahşap Gövde ve Uzun Ömürlü Donanım',
      'Geniş ve Düzenleyici Ayakkabılık & Askılık Bölmeleri',
      'Sessiz Frenli Menteşe ve Ray Donanımı',
      'Robot Süpürgeye Uygun Ergonomik Yüksek Ayak Tasarımı'
    ],
    'Kahve Köşesi': [
      'Ergonomik Barista Tezgâhı ve Üst Raf/Vitrin Yapısı',
      'Kahve Ekipmanları İçin Dengeli Hazırlama Alanı',
      'Sessiz Frenli Kapak ve Çekmece Donanımı',
      'Neme ve Isıya Dayanıklı Yüzey İşçiliği'
    ]
  };
  return fallbacks[kategori] || fallbacks['Kahve Köşesi Koleksiyonları'];
}

function buildCategoryFallbackPromo(title, kategori) {
  const safeTitle = String(title || 'Global Mobilya Tasarımı').trim();
  const lowerCat = String(kategori || '').toLocaleLowerCase('tr-TR');
  if (lowerCat.includes('kahve')) {
    return `Yaşam alanınızda kahve keyfinin en asil halini deneyimlemeye hazır mısınız? Modern çizgileri sıcak atmosfer detaylarıyla harmanlayan ${safeTitle}, titiz işçiliğiyle evinizin en sevilen köşesi olmaya aday.`;
  }
  if (lowerCat.includes('yatak')) {
    return `Güne dingin bir huzurla uyanacağınız zamansız bir yaşam alanı hayal edin. Doğal doku uyumunu ince detaylarla buluşturan ${safeTitle}, estetik duruşuyla yatak odanızın en özel köşesi olmaya aday.`;
  }
  if (lowerCat.includes('dolap')) {
    return `Yaşam alanınızda düzenin ve sade şıklığın en kusursuz uyumunu yaşamaya hazır mısınız? Ferah mimari hatlarını zarif dokularla harmanlayan ${safeTitle}, titiz işçiliğiyle evinize kalıcı bir zarafet katmaya aday.`;
  }
  if (lowerCat.includes('genç') || lowerCat.includes('genc')) {
    return `Enerjisi yüksek, ilham veren ve her anınıza eşlik eden bir oda tasarlamaya hazır mısınız? Özgün çizgileri modern konforla buluşturan ${safeTitle}, zamansız tarzıyla yaşam alanınızın vazgeçilmezi olmaya aday.`;
  }
  if (lowerCat.includes('portmanto')) {
    return `Evinize adım attığınız ilk anda sizi karşılayan asil bir şıklığa hazır mısınız? Sade hatları sıcak detaylarla bütünleyen ${safeTitle}, özenli işçiliğiyle antrelerinize davetkâr bir imza bırakmaya aday.`;
  }
  if (lowerCat.includes('şifonyer') || lowerCat.includes('sifonyer')) {
    return `Zarif dokunuşlarla mekânınıza sakin bir denge katmaya hazır mısınız? İnce işçiliği zamansız formlarla buluşturan ${safeTitle}, seçkin görünümüyle evinizin en özel tamamlayıcısı olmaya aday.`;
  }
  return `Yaşam alanınızda estetik ve sıcaklığın en özel uyumunu keşfetmeye hazır mısınız? Zamansız çizgileri özenli detaylarla harmanlayan ${safeTitle}, titiz işçiliğiyle evinizin en sevilen parçası olmaya aday.`;
}

function buildCategoryFallbackHashtags(title = '', kategori = '') {
  const slugTag = (s) => '#' + String(s || '').toLocaleLowerCase('tr-TR').replace(/[^a-zçğıöşü0-9]+/g, '');
  const tags = [
    slugTag(title),
    '#globalmobilya',
    '#özelölçümobilya',
    '#mimaritasarım',
    '#içmimari',
    '#evdekorasyonu',
    '#mobilyatasarım',
    '#yaşamalanı'
  ];
  const low = `${title} ${kategori}`.toLocaleLowerCase('tr-TR');
  if (low.includes('kahve')) tags.push('#kahveköşesi', '#kahvekosesi', '#coffeebar');
  if (low.includes('dolap')) tags.push('#gardırop', '#modülerdolap', '#depolamaçözümleri');
  if (low.includes('portmanto')) tags.push('#portmanto', '#antredekorasyon');
  if (low.includes('şifonyer') || low.includes('sifonyer')) tags.push('#şifonyer', '#yatakodası');
  return [...new Set(tags.filter(t => t.length > 2))].slice(0, 12);
}

async function attachPieceReferenceImages(pieces = [], maxRefs = 10) {
  if (!Array.isArray(pieces) || !pieces.length) return [];
  // 10'dan fazla alt ürün varsa önce farklı rollere öncelik ver, sonra kalanları ekle
  const prioritized = [];
  const seenRole = new Set();
  const deferred = [];
  for (let i = 0; i < pieces.length; i++) {
    const p = pieces[i];
    const roleKey = String(p?.piece_role || p?.role_in_collection || '').toLowerCase();
    if (roleKey && !seenRole.has(roleKey)) {
      seenRole.add(roleKey);
      prioritized.push(i);
    } else {
      deferred.push(i);
    }
  }
  const fetchIndices = [...prioritized, ...deferred].slice(0, maxRefs);
  const fetchSet = new Set(fetchIndices);

  const enriched = await Promise.all(
    pieces.map(async (p, idx) => {
      if (!p || typeof p !== 'object') return p;
      if (p.inline_data?.data) return p;
      if (!fetchSet.has(idx)) return p;
      const src = String(p.image_data || p.image_url || p.ana_resim || '').trim();
      if (!src) return p;
      const part = await extractInlineImagePart(src).catch(() => null);
      // Çok büyük raw görselleri (base64 > ~2.6MB) atlayarak Gemini istek limitini koru
      if (part?.inline_data?.data && part.inline_data.data.length <= 2_600_000) {
        return { ...p, inline_data: part.inline_data };
      }
      return p;
    })
  );
  return enriched;
}

async function analyzeMainImageAndGenerateBundle({ imageInput, title, kategori, pieceCountHint = 0, pieces = [] }) {
  const geminiKey = process.env.GEMINI_API_KEY || '';
  const [inlineImagePart, piecesWithRefs] = await Promise.all([
    extractInlineImagePart(imageInput),
    attachPieceReferenceImages(pieces, 10)
  ]);
  const refImagesUsed = piecesWithRefs.filter(p => Boolean(p?.inline_data?.data)).length;
  let geminiError = '';

  if (geminiKey && inlineImagePart?.inline_data?.data) {
    try {
      const plan = await analyzeHeroWithGeminiVision({
        imageBase64: inlineImagePart.inline_data.data,
        mimeType: inlineImagePart.inline_data.mime_type || 'image/jpeg',
        title,
        category: kategori,
        pieceCountHint,
        pieces: piecesWithRefs,
        apiKey: geminiKey
      });
      const details = (Array.isArray(plan.details) && plan.details.length >= 2)
        ? plan.details.slice(0, 5)
        : getCategoryFallbackFeatures(kategori);
      const promoText = plan.promoText && plan.promoText.length >= 30
        ? plan.promoText
        : buildCategoryFallbackPromo(title, kategori);
      const hashtags = (Array.isArray(plan.hashtags) && plan.hashtags.length >= 3)
        ? plan.hashtags
        : buildCategoryFallbackHashtags(title, kategori);
      const detailsBulleted = details.map(d => `• ${String(d || '').replace(/^[\s•✦▫️*\-–—]+/, '').trim()}`).filter(x => x.length > 2);

      return {
        ok: true,
        source: plan.source || 'gemini_vision',
        model: plan.model || null,
        ref_images_used: refImagesUsed,
        fallback: false,
        promo_text: promoText,
        details,
        details_bulleted: detailsBulleted,
        details_text: detailsBulleted.join('\n'),
        features: details,
        hashtags,
        video_callouts: plan.videoCallouts || [],
        focal_plan: plan
      };
    } catch (err) {
      geminiError = err?.message || 'Gemini Vision geçici hatası';
    }
  } else if (!geminiKey) {
    geminiError = 'GEMINI_API_KEY tanımlı değil';
  } else {
    geminiError = 'Ana görsel okunamadı';
  }

  const fbDetails = getCategoryFallbackFeatures(kategori);
  const fbDetailsBulleted = fbDetails.map(d => `• ${String(d || '').replace(/^[\s•✦▫️*\-–—]+/, '').trim()}`);
  const fbPromo = buildCategoryFallbackPromo(title, kategori);
  const fbHashtags = buildCategoryFallbackHashtags(title, kategori);
  const fbPlan = buildGeometricFocalPlan({
    pieceCountHint,
    pieces,
    collectionTitle: title,
    promoText: fbPromo,
    details: fbDetails,
    hashtags: fbHashtags,
    source: 'fallback_heuristic',
    notes: geminiError || 'Kategori tabanlı güvenli yedek üretildi.'
  });

  return {
    ok: true,
    source: 'fallback_heuristic',
    model: null,
    fallback: true,
    warning: geminiError,
    promo_text: fbPromo,
    details: fbDetails,
    details_bulleted: fbDetailsBulleted,
    details_text: fbDetailsBulleted.join('\n'),
    features: fbDetails,
    hashtags: fbHashtags,
    video_callouts: fbPlan.videoCallouts || [],
    focal_plan: fbPlan
  };
}

async function generateFeatures(req, res) {
  if (req.method !== 'POST') return res.status(405).json({ ok: false, error: 'Method Not Allowed' });
  await authenticateRoles(req, ['admin', 'product_manager', 'content_manager']);
  const body = req.body || {};
  const title = String(body.title || '').trim();
  const kategori = String(body.kategori || '').trim();
  const pieceCountHint = Number(body.piece_count_hint || 0) || 0;
  const pieces = Array.isArray(body.pieces) ? body.pieces : [];
  const imageInput = String(body.image_data || body.image_url || body.ana_resim || '').trim();

  const bundle = await analyzeMainImageAndGenerateBundle({
    imageInput,
    title,
    kategori,
    pieceCountHint,
    pieces
  });
  return res.status(200).json(bundle);
}

/**
 * Kayıtlı bir koleksiyonun ana görselini tüm alt ürün referans fotoğraflarıyla birlikte
 * Gemini Multi-Image Vision ile yeniden analiz eder ve ai_focal_plan'ı günceller.
 * Mevcut onaylı tanıtım metni, özellikler ve hashtagleri bozmaz.
 */
async function reanalyzeCollectionFocal(req, res) {
  if (req.method !== 'POST') return res.status(405).json({ ok: false, error: 'Method Not Allowed' });
  await authenticateRoles(req, ['admin', 'product_manager', 'content_manager']);
  const body = req.body || {};
  const slug = String(body.slug || '').trim();
  const force = Boolean(body.force);
  if (!validSlug(slug)) return res.status(400).json({ ok: false, error: 'Geçerli bir koleksiyon slug değeri gerekli.' });

  const extStore = await readExtendedCatalogStore({ strict: true });
  const colIdx = (extStore.collections || []).findIndex(c => c.slug === slug);
  if (colIdx < 0) return res.status(404).json({ ok: false, error: 'Koleksiyon bulunamadı: ' + slug });

  const col = extStore.collections[colIdx];
  const colName = String(col.title || col.name || slug).trim();
  if (col.ai_focal_plan?.manual_verified && !force) {
    return res.status(200).json({
      ok: true,
      skipped: true,
      slug,
      name: colName,
      reason: 'Manuel kilitli (atlandı)'
    });
  }

  const colLinks = (extStore.collection_products || [])
    .filter(cp => cp && (cp.collection_id === col.id || cp.collection_id === slug || String(cp.product_slug || '').startsWith(slug + '-')))
    .sort((a, b) => Number(a.sort_order || 0) - Number(b.sort_order || 0));

  const prodRows = await supabase(
    `/rest/v1/products?select=slug,title,body,ana_resim,galeri,kategori&or=(slug.eq.${encodeURIComponent(slug)},slug.like.${encodeURIComponent(slug)}-%25)`,
    SERVICE_KEY
  ).catch(() => []);
  const prodBySlug = new Map((Array.isArray(prodRows) ? prodRows : []).map(r => [r.slug, r]));
  const rootProd = prodBySlug.get(slug) || null;
  const heroInput = String(col.hero_image || col.hero_image_url || rootProd?.ana_resim || '').trim();
  if (!heroInput) {
    return res.status(400).json({ ok: false, error: 'Koleksiyonun ana tanıtım görseli eksik: ' + colName });
  }

  const piecesPayload = colLinks.map((cp, idx) => {
    const pr = prodBySlug.get(cp.product_slug) || {};
    const meta = extStore.product_meta?.[cp.product_slug] || {};
    return {
      index: idx,
      slug: cp.product_slug,
      piece_role: cp.role_in_collection || meta.piece_role || '',
      title: pr.title || meta.title || cp.product_slug,
      dimensions: (pr.body && pr.body !== '1' && pr.body.length <= 42)
        ? pr.body
        : ((meta.dimensions && String(meta.dimensions).trim() !== '1') ? meta.dimensions : ''),
      image_url: pr.ana_resim || meta.ana_resim || ''
    };
  });

  const bundle = await analyzeMainImageAndGenerateBundle({
    imageInput: heroInput,
    title: colName,
    kategori: col.category || rootProd?.kategori || 'Kahve Köşesi Koleksiyonları',
    pieceCountHint: piecesPayload.length,
    pieces: piecesPayload
  });

  const realUnits = (bundle.focal_plan?.units || []).filter(u => u && u.is_fallback !== true);
  if (bundle.fallback || !bundle.focal_plan || !realUnits.length) {
    return res.status(200).json({
      ok: false,
      slug,
      name: colName,
      error: bundle.warning || 'Gemini görsel eşleştirme gerçek ünite döndüremedi (eski veri korundu; Gemini API kota/billing kontrol edin).'
    });
  }

  const prevPlan = (col.ai_focal_plan && typeof col.ai_focal_plan === 'object') ? col.ai_focal_plan : {};
  let colDetails = [];
  if (Array.isArray(col.ai_details)) colDetails = col.ai_details;
  else if (typeof col.ai_details === 'string' && col.ai_details.trim().startsWith('[')) {
    try { colDetails = JSON.parse(col.ai_details); } catch { colDetails = []; }
  }
  const colHashtags = Array.isArray(col.social_hashtags)
    ? col.social_hashtags
    : (typeof col.social_hashtags === 'string' ? col.social_hashtags.split(/[\s,]+/).filter(Boolean) : []);
  const mergedDetails = (Array.isArray(prevPlan.details) && prevPlan.details.length)
    ? prevPlan.details
    : (colDetails.length ? colDetails : (bundle.focal_plan.details || []));
  const mergedVideoCallouts = (Array.isArray(prevPlan.videoCallouts) && prevPlan.videoCallouts.length)
    ? prevPlan.videoCallouts
    : ((Array.isArray(bundle.focal_plan.videoCallouts) && bundle.focal_plan.videoCallouts.length)
      ? bundle.focal_plan.videoCallouts
      : synthesizeVideoCalloutsFromDetails(mergedDetails, 3));
  const mergedPlan = {
    ...bundle.focal_plan,
    promoText: prevPlan.promoText || col.promo_quote || bundle.focal_plan.promoText || '',
    details: mergedDetails,
    hashtags: (Array.isArray(prevPlan.hashtags) && prevPlan.hashtags.length)
      ? prevPlan.hashtags
      : (colHashtags.length ? colHashtags : (bundle.focal_plan.hashtags || [])),
    videoCallouts: mergedVideoCallouts,
    manual_verified: false,
    reanalyzed_at: new Date().toISOString()
  };

  extStore.collections[colIdx] = {
    ...col,
    ai_focal_plan: mergedPlan,
    updated_at: new Date().toISOString()
  };
  if (extStore.product_meta?.[slug]) {
    extStore.product_meta[slug] = {
      ...extStore.product_meta[slug],
      ai_focal_plan: mergedPlan
    };
  }
  await writeExtendedCatalogStore(extStore);

  return res.status(200).json({
    ok: true,
    skipped: false,
    slug,
    name: colName,
    model: bundle.model || null,
    ref_images_used: bundle.ref_images_used || 0,
    units_count: (mergedPlan.units || []).length,
    matched_labels: (mergedPlan.units || []).map(u => ({
      label: u.label,
      piece_slug: u.piece_slug || '',
      confidence: u.match_confidence || '',
      reason: u.match_reason || ''
    })),
    focal_plan: mergedPlan
  });
}

// ── 10. CLERK SESSION DOĞRULAMA, B2C LAZY REGISTRATION & CRM MÜŞTERİLER ──────
async function handleClerkSession(req, res) {
  res.setHeader('Access-Control-Allow-Origin', '*');
  res.setHeader('Access-Control-Allow-Headers', 'Content-Type, Authorization, X-Clerk-Org-Id');
  res.setHeader('Access-Control-Allow-Methods', 'GET, POST, OPTIONS');
  if (req.method === 'OPTIONS') return res.status(204).end();

  try {
    const ctx = await resolveClerkAuthContext(req);
    if (ctx.isOrganizationMember) {
      await syncErpUserToSupabase({
        clerk_user_id: ctx.clerk_user_id,
        email: ctx.email,
        username: ctx.username,
        full_name: ctx.fullName,
        avatar_url: ctx.avatarUrl,
        org_id: ctx.orgId,
        org_role: ctx.orgRole,
        department: ctx.department
      }).catch(() => {});
    }
    return res.status(200).json({
      ok: true,
      authenticated: true,
      publishableKey: CLERK_PUBLISHABLE_KEY,
      user: ctx,
      departments: DEPARTMENT_DEFINITIONS
    });
  } catch (err) {
    return res.status(err.status || 401).json({
      ok: false,
      authenticated: false,
      code: err.code || 'UNAUTHENTICATED',
      publishableKey: CLERK_PUBLISHABLE_KEY,
      error: err.message
    });
  }
}

async function verifyTurnstileToken(req, body = {}) {
  const secret = (process.env.TURNSTILE_SECRET_KEY || '').trim();
  if (!secret) return { ok: true, enforced: false };
  const token = String(body?.turnstile_token || body?.['cf-turnstile-response'] || '').trim();
  if (!token) {
    return { ok: false, status: 400, code: 'turnstile_required', error: 'Güvenlik doğrulaması (Ben robot değilim) tamamlanmalıdır.' };
  }
  const fwd = String(req.headers?.['x-forwarded-for'] || '').split(',')[0].trim();
  const remoteIp = fwd || req.socket?.remoteAddress || '';
  const form = new URLSearchParams();
  form.set('secret', secret);
  form.set('response', token);
  if (remoteIp) form.set('remoteip', remoteIp);
  try {
    const resp = await fetch('https://challenges.cloudflare.com/turnstile/v0/siteverify', {
      method: 'POST',
      headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
      body: form.toString(),
      signal: AbortSignal.timeout(6500)
    });
    const data = await resp.json().catch(() => null);
    if (data && data.success) return { ok: true, enforced: true };
    return { ok: false, status: 403, code: 'turnstile_failed', error: 'Güvenlik doğrulaması başarısız oldu. Lütfen kutucuğu yeniden işaretleyin.' };
  } catch (_) {
    return { ok: false, status: 502, code: 'turnstile_unreachable', error: 'Güvenlik doğrulama servisine ulaşılamadı. Lütfen tekrar deneyin.' };
  }
}

async function handleB2CLazyQuote(req, res) {
  res.setHeader('Access-Control-Allow-Origin', '*');
  res.setHeader('Access-Control-Allow-Headers', 'Content-Type, Authorization');
  res.setHeader('Access-Control-Allow-Methods', 'POST, OPTIONS');
  res.setHeader('Cache-Control', 'no-store');
  if (req.method === 'OPTIONS') return res.status(204).end();
  if (req.method !== 'POST') return res.status(405).json({ ok: false, error: 'Method not allowed' });

  const b = req.body || {};
  const turnstileCheck = await verifyTurnstileToken(req, b);
  if (!turnstileCheck.ok) {
    return res.status(turnstileCheck.status || 400).json({
      ok: false,
      code: turnstileCheck.code || 'turnstile_failed',
      error: turnstileCheck.error
    });
  }

  let clerkCtx = null;
  try {
    if (req.headers?.authorization) {
      clerkCtx = await resolveClerkAuthContext(req);
    }
  } catch (_) {}

  // Güvenlik: clerk_user_id yalnızca doğrulanmış Clerk oturumu varsa eklenir; misafir teklifleri her zaman null ile kaydedilir.
  const verifiedClerkUserId = clerkCtx?.clerk_user_id || null;
  const rawDetails = b.product_details && typeof b.product_details === 'object' ? b.product_details : {};
  const mergedDetails = {
    ...rawDetails,
    ...(b.modules ? { modules: Array.isArray(b.modules) ? b.modules : [b.modules] } : {}),
    ...(b.dimensions || b.custom_dimensions_note ? { dimensions: b.dimensions || b.custom_dimensions_note } : {}),
    ...(b.finish_color || b.color ? { finish_color: b.finish_color || b.color } : {}),
    ...(b.quote_purpose || rawDetails.quote_purpose ? { quote_purpose: String(b.quote_purpose || rawDetails.quote_purpose).trim().slice(0, 120) } : {}),
    ...(b.notes || b.custom_notes ? { notes: b.notes || b.custom_notes } : {}),
    ...(b.page_url ? { page_url: b.page_url } : {}),
  };

  const result = await submitLazyQuote(
    {
      full_name: b.full_name || b.name || b.customer_name || clerkCtx?.fullName || '',
      phone: b.phone || b.customer_phone || clerkCtx?.phone || '',
      email: clerkCtx?.email || b.email || b.customer_email || null,
      city: b.city || b.customer_city || null,
      instagram_handle: b.instagram_handle || null,
      source: b.source || 'web',
      collection_name: b.collection_name || b.collection_id || b.model || b.interested_model || '',
      product_details: mergedDetails,
    },
    { verifiedClerkUserId }
  );

  if (!result.ok) {
    return res.status(result.status || 400).json(result);
  }

  // Eğer iş/sipariş talebiyle bir workOrder payload'ı geldiyse factory_work_orders'a da ekle
  if (b.work_order && typeof b.work_order === 'object') {
    try {
      const woRows = await supabase('/rest/v1/site_settings?key=eq.factory_work_orders&select=data&limit=1', SERVICE_KEY).catch(() => []);
      const woStore = Array.isArray(woRows) && woRows[0]?.data ? woRows[0].data : { orders: [], images: {} };
      const ordersList = Array.isArray(woStore.orders) ? woStore.orders : [];
      ordersList.unshift(b.work_order);
      await supabase('/rest/v1/site_settings', SERVICE_KEY, {
        method: 'POST',
        headers: { Prefer: 'resolution=merge-duplicates,return=minimal' },
        body: JSON.stringify({
          key: 'factory_work_orders',
          data: { ...woStore, orders: ordersList.slice(0, 500), updated_at: new Date().toISOString() },
          updated_at: new Date().toISOString()
        })
      });
    } catch (_) {}
  }

  return res.status(201).json(result);
}

async function handleB2CClaimLeads(req, res) {
  res.setHeader('Access-Control-Allow-Origin', '*');
  res.setHeader('Access-Control-Allow-Headers', 'Content-Type, Authorization');
  res.setHeader('Access-Control-Allow-Methods', 'GET, POST, OPTIONS');
  res.setHeader('Cache-Control', 'no-store');
  if (req.method === 'OPTIONS') return res.status(204).end();
  if (!['GET', 'POST'].includes(req.method)) {
    return res.status(405).json({ ok: false, error: 'Method not allowed' });
  }

  const ctx = await requireAuthenticatedUser(req);
  const b = req.body || {};
  const result = await claimCustomerAccount({
    clerkUserId: ctx.clerk_user_id,
    phone: b.phone || req.query?.phone || ctx.phone || null,
    email: ctx.email || b.email || null,
    fullName: ctx.fullName || b.full_name || null,
    referenceCode: b.reference_code || b.ref || req.query?.ref || null,
  });

  if (!result.ok) {
    return res.status(result.status || 400).json(result);
  }
  return res.status(200).json({ ...result, role: ctx.role });
}

async function handleB2CMyLeads(req, res) {
  res.setHeader('Access-Control-Allow-Origin', '*');
  res.setHeader('Access-Control-Allow-Headers', 'Content-Type, Authorization');
  res.setHeader('Access-Control-Allow-Methods', 'GET, PATCH, POST, OPTIONS');
  res.setHeader('Cache-Control', 'no-store');
  if (req.method === 'OPTIONS') return res.status(204).end();

  const ctx = await requireAuthenticatedUser(req);

  if (req.method === 'GET') {
    const result = await listCustomerLeads({
      clerkUserId: ctx.clerk_user_id,
      phone: req.query?.phone || ctx.phone || null,
      email: ctx.email || null,
      fullName: ctx.fullName || null,
      referenceCode: req.query?.ref || null,
    });
    if (!result.ok) {
      return res.status(result.status || 400).json(result);
    }
    return res.status(200).json({ ...result, role: ctx.role });
  }

  if (req.method === 'PATCH' || req.method === 'POST') {
    const b = req.body || {};
    const result = await customerRespondToLead({
      clerkUserId: ctx.clerk_user_id,
      leadId: b.lead_id || b.id,
      decision: b.decision || b.status,
    });
    if (!result.ok) {
      return res.status(result.status || 400).json(result);
    }
    return res.status(200).json(result);
  }

  return res.status(405).json({ ok: false, error: 'Method not allowed' });
}

async function handleCrmCustomers(req, res) {
  res.setHeader('Access-Control-Allow-Origin', '*');
  res.setHeader('Access-Control-Allow-Headers', 'Content-Type, Authorization, X-Clerk-Org-Id');
  res.setHeader('Access-Control-Allow-Methods', 'GET, POST, PATCH, OPTIONS');
  res.setHeader('Cache-Control', 'no-store');
  if (req.method === 'OPTIONS') return res.status(204).end();

  if (req.method === 'GET') {
    await authenticateRoles(req, ['admin', 'sales', 'social_media', 'factory', 'viewer']);
    const result = await listCrmLeadsAndCustomers({
      source: req.query?.source || 'all',
      status: req.query?.status || 'all',
      search: req.query?.search || '',
      limit: req.query?.limit || 250,
    });
    if (!result.ok) {
      return res.status(result.status || 500).json(result);
    }
    return res.status(200).json({
      ...result,
      quotes: result.leads,
    });
  }

  if (req.method === 'POST' || req.method === 'PATCH') {
    const ctx = await authenticateRoles(req, ['admin', 'sales', 'social_media']);
    const b = req.body || {};

    if (req.method === 'POST' && !b.lead_id && !b.id) {
      const created = await submitLazyQuote(b, { verifiedClerkUserId: null });
      return res.status(created.ok ? 201 : (created.status || 400)).json(created);
    }

    const updated = await updateCrmLead({
      leadId: b.lead_id || b.id,
      status: b.status,
      quotedPrice: b.quoted_price,
      staffNote: b.staff_note,
      aiSummary: b.ai_summary,
      assignedStaffId: b.assigned_staff_id !== undefined ? b.assigned_staff_id : ctx.clerk_user_id,
    });
    return res.status(updated.ok ? 200 : (updated.status || 400)).json(updated);
  }

  return res.status(405).json({ ok: false, error: 'Method not allowed' });
}

async function handleCrmConvertToOrder(req, res) {
  res.setHeader('Access-Control-Allow-Origin', '*');
  res.setHeader('Access-Control-Allow-Headers', 'Content-Type, Authorization, X-Clerk-Org-Id');
  res.setHeader('Access-Control-Allow-Methods', 'POST, OPTIONS');
  res.setHeader('Cache-Control', 'no-store');
  if (req.method === 'OPTIONS') return res.status(204).end();
  if (req.method !== 'POST') return res.status(405).json({ ok: false, error: 'Method not allowed' });

  const ctx = await authenticateRoles(req, ['admin', 'sales', 'factory']);
  const b = req.body || {};
  const result = await convertApprovedLeadToWorkOrder({
    leadId: b.lead_id || b.id,
    staffUserId: ctx.clerk_user_id,
    staffName: ctx.fullName || ctx.email || 'CRM Satış Ekibi',
  });

  if (!result.ok) {
    return res.status(result.status || 400).json(result);
  }
  return res.status(200).json(result);
}

async function handleTelemetryHealth(req, res) {
  await authenticateRoles(req, ['admin', 'viewer']);
  const snapshot = await fetchInfraHealthSnapshot();
  return res.status(200).json(snapshot);
}

async function handleProductAnalytics(req, res) {
  await authenticateRoles(req, ['admin', 'viewer', 'sales', 'social_media']);
  const [posthog, crmUnified, extStore, prodsRes, threeDRows, queueRows] = await Promise.all([
    fetchPostHogAnalyticsSummary(),
    listCrmLeadsAndCustomers({ limit: 50 }).catch(() => ({ ok: false, leads: [], customers: [] })),
    readExtendedCatalogStore(),
    supabase('/rest/v1/products?select=slug,kategori', SERVICE_KEY || ANON_KEY).catch(() => []),
    supabase('/rest/v1/three_d_assets?select=id', SERVICE_KEY || ANON_KEY).catch(() => []),
    supabase('/rest/v1/social_publish_queue?select=status,platform,created_at&order=created_at.desc&limit=200', SERVICE_KEY || ANON_KEY).catch(() => [])
  ]);

  const crmLeads = Array.isArray(crmUnified?.leads) ? crmUnified.leads : [];
  const crmCustomers = Array.isArray(crmUnified?.customers) ? crmUnified.customers : [];
  const qRows = Array.isArray(queueRows) ? queueRows : [];
  const socialByStatus = { published: 0, pending: 0, processing: 0, failed: 0 };
  const socialByPlatform = { instagram: 0, facebook: 0, tiktok: 0, youtube: 0 };
  for (const r of qRows) {
    const st = String(r.status || '').toLowerCase();
    if (socialByStatus[st] !== undefined) socialByStatus[st]++;
    const pl = String(r.platform || '').toLowerCase();
    if (socialByPlatform[pl] !== undefined) socialByPlatform[pl]++;
  }

  return res.status(200).json({
    ok: true,
    checkedAt: new Date().toISOString(),
    posthog,
    crmSummary: {
      totalB2CCustomers: crmUnified?.stats?.totalCustomers ?? crmCustomers.length,
      totalQuotes: crmUnified?.stats?.totalLeads ?? crmLeads.length,
      latestQuotes: crmLeads.slice(0, 8).map(l => ({
        reference_code: l.reference_code,
        customer_name: l.customer?.full_name || 'B2C Müşteri',
        customer_email: l.customer?.email || null,
        customer_phone: l.customer?.phone || null,
        collection_id: l.collection_name || 'Özel Ölçü Mobilya',
        status: l.status || 'yeni_talep',
        quoted_price: l.quoted_price ?? null
      })),
      latestCustomers: crmCustomers.slice(0, 8)
    },
    catalogSummary: {
      totalCollections: Array.isArray(extStore?.collections) ? extStore.collections.length : 0,
      totalProducts: Array.isArray(prodsRes) ? prodsRes.length : 0,
      total3DModels: Array.isArray(threeDRows) ? threeDRows.length : 0
    },
    socialSummary: {
      totalSampled: qRows.length,
      byStatus: socialByStatus,
      byPlatform: socialByPlatform
    }
  });
}

// ── 11. FAZ 6: B2C KURUMSAL VİTRİN & 3D SHOWROOM KÖPRÜSÜ (/api/b2c-public) ──
function normalizePublicR2Url(rawUrl) {
  const s = String(rawUrl || '').trim();
  if (!s) return '';
  const r2Key = extractR2KeyFromUrl(s);
  if (r2Key) return getR2PublicUrl(r2Key);
  return s;
}

async function handleWorkOrders(req, res) {
  await authenticateRoles(req, ['admin', 'factory', 'sales']);

  const readStore = async () => {
    const rows = await supabase('/rest/v1/site_settings?key=eq.factory_work_orders&select=data&limit=1', SERVICE_KEY).catch(() => []);
    const d = Array.isArray(rows) && rows[0]?.data ? rows[0].data : { orders: [], images: {} };
    return {
      orders: Array.isArray(d.orders) ? d.orders : [],
      images: (d.images && typeof d.images === 'object') ? d.images : {}
    };
  };

  const writeStore = async (store) => {
    await supabase('/rest/v1/site_settings', SERVICE_KEY, {
      method: 'POST',
      headers: { Prefer: 'resolution=merge-duplicates,return=minimal' },
      body: JSON.stringify({
        key: 'factory_work_orders',
        data: { ...store, updated_at: new Date().toISOString() },
        updated_at: new Date().toISOString()
      })
    });
  };

  if (req.method === 'GET') {
    const orderId = String(req.query?.image_order_id || '').trim();
    const store = await readStore();
    if (orderId) {
      return res.status(200).json({ ok: true, image: store.images[orderId] || null });
    }
    return res.status(200).json({ ok: true, orders: store.orders });
  }

  if (req.method === 'POST' || req.method === 'PATCH') {
    const b = req.body || {};
    const store = await readStore();
    if (b.image_order_id) {
      if (b.image === null) delete store.images[b.image_order_id];
      else if (b.image) store.images[b.image_order_id] = String(b.image);
    } else if (Array.isArray(b.orders)) {
      store.orders = b.orders.slice(0, 500);
    } else if (b.order && b.order.id) {
      const idx = store.orders.findIndex(o => o && o.id === b.order.id);
      if (idx >= 0) store.orders[idx] = { ...store.orders[idx], ...b.order, id: b.order.id };
      else store.orders.unshift(b.order);
    }
    await writeStore(store);
    return res.status(200).json({ ok: true, count: store.orders.length });
  }

  if (req.method === 'DELETE') {
    const id = String(req.query?.id || req.body?.id || '').trim();
    if (!id) return res.status(400).json({ ok: false, error: 'id gerekli' });
    const store = await readStore();
    store.orders = store.orders.filter(o => o && o.id !== id);
    delete store.images[id];
    await writeStore(store);
    return res.status(200).json({ ok: true, count: store.orders.length });
  }

  return res.status(405).json({ ok: false, error: 'Method not allowed' });
}

async function handleB2CPublicCatalog(req, res) {
  res.setHeader('Access-Control-Allow-Origin', '*');
  res.setHeader('Access-Control-Allow-Methods', 'GET, OPTIONS');
  if (req.method === 'OPTIONS') return res.status(204).end();
  if (req.method !== 'GET') return res.status(405).json({ ok: false, error: 'Method not allowed' });

  // Tekil sipariş / teklif kodu sorgusu (takip.html için Firebase yerine Supabase)
  const trackCode = String(req.query?.track || '').trim().toUpperCase();
  if (trackCode) {
    res.setHeader('Cache-Control', 'no-store');
    const [woRows, crmRows, qrRows] = await Promise.all([
      supabase('/rest/v1/site_settings?key=eq.factory_work_orders&select=data&limit=1', SERVICE_KEY).catch(() => []),
      supabase('/rest/v1/site_settings?key=eq.crm_customers_store&select=data&limit=1', SERVICE_KEY).catch(() => []),
      supabase(`/rest/v1/quote_requests?reference_code=eq.${encodeURIComponent(trackCode)}&select=reference_code,customer_name,collection_id,custom_dimensions_note,status,created_at&limit=1`, SERVICE_KEY || ANON_KEY).catch(() => [])
    ]);

    const workOrders = Array.isArray(woRows) && Array.isArray(woRows[0]?.data?.orders) ? woRows[0].data.orders : [];
    const foundWo = workOrders.find(o => o && String(o.trackingCode || o.orderNumber || '').toUpperCase() === trackCode);
    if (foundWo) {
      return res.status(200).json({
        ok: true,
        order: {
          trackingCode: foundWo.trackingCode || foundWo.orderNumber || trackCode,
          customerName: foundWo.customerName || 'Müşteri',
          productTitle: foundWo.productTitle || 'Özel Üretim',
          currentStage: foundWo.currentStage || 'cizim',
          membraneColor: foundWo.membraneColor || '-',
          modelPattern: foundWo.modelPattern || '-',
          partCount: foundWo.partCount || '-',
          totalAreaM2: foundWo.totalAreaM2 || null,
          estimatedDelivery: foundWo.estimatedDelivery || 'Planlanıyor',
          stageHistory: Array.isArray(foundWo.stageHistory) ? foundWo.stageHistory : []
        }
      });
    }

    const unifiedLead = await findLeadByReferenceCode(trackCode).catch(() => null);
    if (unifiedLead) {
      const stageMap = {
        yeni_talep: 'Talep Alındı',
        inceleniyor: 'Teklif İnceleniyor',
        fiyat_verildi: 'Fiyat Teklifi Hazır',
        onaylandi: 'Onaylandı / Üretime Aktarıldı',
        iptal: 'İptal Edildi',
      };
      return res.status(200).json({
        ok: true,
        order: {
          trackingCode: unifiedLead.reference_code || trackCode,
          customerName: unifiedLead.customer?.full_name || 'Müşteri',
          productTitle: unifiedLead.collection_name || 'Özel Üretim Talebi',
          currentStage: unifiedLead.erp_order_id ? 'cizim' : 'cizim',
          leadStatus: unifiedLead.status,
          quotedPrice: unifiedLead.quoted_price,
          staffNote: unifiedLead.staff_note || '',
          membraneColor: unifiedLead.product_details?.finish_color || '-',
          modelPattern: Array.isArray(unifiedLead.product_details?.modules)
            ? unifiedLead.product_details.modules.join(', ')
            : (unifiedLead.collection_name || '-'),
          partCount: '-',
          totalAreaM2: null,
          estimatedDelivery: unifiedLead.quoted_price ? `Teklif: ₺${Number(unifiedLead.quoted_price).toLocaleString('tr-TR')}` : 'Değerlendirme Aşamasında',
          stageHistory: [
            {
              stageName: stageMap[unifiedLead.status] || 'Talep Alındı',
              timestamp: unifiedLead.updated_at || unifiedLead.created_at || new Date().toISOString(),
              note: unifiedLead.staff_note || unifiedLead.product_details?.notes || 'B2C vitrin üzerinden iletildi.'
            }
          ]
        }
      });
    }

    const crmStore = Array.isArray(crmRows) && crmRows[0]?.data ? crmRows[0].data : {};
    const crmQuotes = Array.isArray(crmStore.quotes) ? crmStore.quotes : [];
    const foundQuote = crmQuotes.find(q => q && String(q.reference_code || '').toUpperCase() === trackCode)
      || (Array.isArray(qrRows) ? qrRows[0] : null);

    if (foundQuote) {
      return res.status(200).json({
        ok: true,
        order: {
          trackingCode: foundQuote.reference_code || trackCode,
          customerName: foundQuote.customer_name || 'Müşteri',
          productTitle: foundQuote.collection_id || 'Teklif / Özel Üretim Talebi',
          currentStage: 'cizim',
          membraneColor: '-',
          modelPattern: foundQuote.collection_id || '-',
          partCount: '-',
          totalAreaM2: null,
          estimatedDelivery: 'Planlama Aşamasında',
          stageHistory: [
            {
              stageName: 'Talep Alındı',
              timestamp: foundQuote.created_at || new Date().toISOString(),
              note: foundQuote.notes || foundQuote.custom_dimensions_note || 'B2C vitrin üzerinden iletildi.'
            }
          ]
        }
      });
    }

    return res.status(404).json({ ok: false, error: 'Kayıt bulunamadı.' });
  }

  // Hay Mobilya bayi portalı için salt imalat özeti
  if (String(req.query?.scope || '') === 'hay_mobilya') {
    res.setHeader('Cache-Control', 'no-store');
    const woRows = await supabase('/rest/v1/site_settings?key=eq.factory_work_orders&select=data&limit=1', SERVICE_KEY).catch(() => []);
    const allOrders = Array.isArray(woRows) && Array.isArray(woRows[0]?.data?.orders) ? woRows[0].data.orders : [];
    const hayOrders = allOrders.filter(o => {
      const cust = String(o?.customerName || '').toLowerCase();
      const title = String(o?.productTitle || '').toLowerCase();
      return cust.includes('hay mob') || cust.includes('haymob') || title.includes('hay mob');
    });
    return res.status(200).json({ ok: true, orders: hayOrders });
  }

  const isFresh = String(req.query?.fresh || '') === '1';
  res.setHeader(
    'Cache-Control',
    isFresh ? 'no-store, max-age=0' : 'public, max-age=0, s-maxage=5, must-revalidate'
  );

  const [prodsRes, extStore, studioRows, threeDRows, cmsRows] = await Promise.all([
    supabase('/rest/v1/products?select=*&order=created_at.desc', SERVICE_KEY || ANON_KEY).catch(() => []),
    readExtendedCatalogStore(),
    supabase('/rest/v1/site_settings?key=eq.module8_studio_store&select=data&limit=1', SERVICE_KEY || ANON_KEY).catch(() => []),
    supabase('/rest/v1/three_d_assets?select=*&order=created_at.desc', SERVICE_KEY || ANON_KEY).catch(() => []),
    supabase('/rest/v1/site_settings?key=in.(anasayfa_v2,koleksiyon_sayfasi,galeri_sayfasi,iletisim_sayfasi,hakkimizda,genel)&select=key,data', SERVICE_KEY || ANON_KEY).catch(() => [])
  ]);

  const cmsMap = {};
  for (const row of (Array.isArray(cmsRows) ? cmsRows : [])) {
    if (row && row.key && row.data && typeof row.data === 'object') {
      cmsMap[row.key] = row.data;
    }
  }

  const rawProducts = Array.isArray(prodsRes) ? prodsRes : [];
  const studioStore = Array.isArray(studioRows) && studioRows[0]?.data ? studioRows[0].data : {};
  const all3DModels = [
    ...(Array.isArray(threeDRows) ? threeDRows : []),
    ...(Array.isArray(studioStore.three_d_assets) ? studioStore.three_d_assets : [])
  ];

  // Ürün/koleksiyon slug'ına göre Modül 8'deki .glb/.gltf 3D model eşleştirme haritası
  const model3dBySlug = new Map();
  for (const m of all3DModels) {
    const url = normalizePublicR2Url(m.public_url || m.glb_url || m.storage_path || '');
    if (!url || !/\.(glb|gltf|usdz)(\?|$)/i.test(url)) continue;
    const keys = [m.product_slug, m.collection_id, m.collection_slug].filter(Boolean);
    for (const k of keys) {
      if (!model3dBySlug.has(k)) model3dBySlug.set(k, url);
    }
  }

  const PIECE_SLUG_RE = /-(?:6-kapili-dolap|5-kapili-dolap|4-kapili-dolap|3-kapili-dolap|moduler-dolap|yatak-basligi|karyola|komodin|sifonyer|makyaj-masasi|tv-unitesi|portmanto|kucuk-kahve-kosesi|orta-kahve-kosesi|buyuk-kahve-kosesi|main-bed|wardrobe|nightstand|dresser|vanity|mirror|bed|dolap|parca|part)-\d+(?:-\d+)?$/i;
  const PIECE_SKU_RE = /-(?:P\d+|parca|piece)$/i;
  const prodBySlug = new Map(rawProducts.map(p => [p.slug, p]));

  const siteFilter = String(req.query?.site || 'all').toLowerCase().trim();
  const matchesSite = (itemTargetSite, defaultSite) => {
    const t = VALID_TARGET_SITES.has(itemTargetSite) ? itemTargetSite : defaultSite;
    if (siteFilter === 'mobilya' || siteFilter === 'mobilya_web') return t === 'mobilya_web' || t === 'both';
    if (siteFilter === 'kapak' || siteFilter === 'kapak_web') return t === 'kapak_web' || t === 'both';
    return true;
  };

  const stripPublicHashtags = (raw) => String(raw || '')
    .replace(/(^|\s)#[\p{L}\p{N}_-]+/gu, ' ')
    .replace(/\s{2,}/g, ' ')
    .trim();

  const parsePublicFeatureList = (raw) => {
    let items = [];
    if (Array.isArray(raw)) {
      items = raw;
    } else if (typeof raw === 'string') {
      const t = raw.trim();
      if (t.startsWith('[') && t.endsWith(']')) {
        try {
          const parsed = JSON.parse(t);
          if (Array.isArray(parsed)) items = parsed;
        } catch (_) {
          // Python tek tırnaklı liste dizgesini güvenli ayrıştır
          const inner = t.slice(1, -1).trim();
          const matches = Array.from(inner.matchAll(/'((?:\\'|[^'])*)'|"((?:\\"|[^"])*)"/g));
          items = matches.length ? matches.map(m => (m[1] ?? m[2] ?? '').replace(/\\(['"])/g, '$1')) : t.split(/\r?\n+/);
        }
      } else {
        items = t.split(/\r?\n+/);
      }
    }
    return items
      .map(s => stripPublicHashtags(String(s || '').replace(/^[\s•✦\-\*]+/, '')))
      .filter(s => s && s.length > 2 && !/^#/.test(s));
  };

  const pickRichProseText = (candidates = [], titleHint = '') => {
    const cleanTitle = String(titleHint || '').trim().toLowerCase();
    const isJustTitleOrDims = (txt) => {
      const s = stripPublicHashtags(txt);
      if (!s) return true;
      if (/\(\s*[\d\s/x×cm.-]+\s*\)$/i.test(s) && s.length < 75) return true;
      if (cleanTitle && s.toLowerCase().startsWith(cleanTitle) && s.length <= cleanTitle.length + 28) return true;
      return s.length < 32 && !/[.!?…]/.test(s);
    };
    const cleaned = candidates.map(c => stripPublicHashtags(c)).filter(Boolean);
    return cleaned.find(c => !isJustTitleOrDims(c)) || cleaned[0] || '';
  };

  const sanitizeFocalPlanForPublic = (fp) => {
    if (!fp || typeof fp !== 'object') return null;
    const isVerified = Boolean(fp.manual_verified);
    // Tahmini fallback (Bergamo varsayılanı) kutularını gerçek ürün hotspot'u gibi web sitesine gönderme
    if (fp.source === 'fallback_heuristic' && !isVerified) return null;
    const rawUnits = Array.isArray(fp.units) ? fp.units : [];
    const units = rawUnits
      .filter(u =>
        u &&
        typeof u === 'object' &&
        u.present_in_hero !== false &&
        (!u.is_fallback || isVerified) &&
        Number.isFinite(Number(u.x1)) &&
        Number.isFinite(Number(u.x2))
      )
      .map((u, idx) => ({
        index: Number.isFinite(Number(u.index)) ? Number(u.index) : idx,
        label: stripPublicHashtags(u.label || `Modül ${idx + 1}`),
        piece_index: (u.piece_index !== null && u.piece_index !== undefined && Number.isInteger(Number(u.piece_index))) ? Number(u.piece_index) : null,
        piece_slug: u.piece_slug ? String(u.piece_slug).trim() : '',
        piece_role: u.piece_role ? String(u.piece_role).trim() : '',
        custom_label: Boolean(u.custom_label),
        present_in_hero: true,
        x1: Number(u.x1),
        x2: Number(u.x2),
        y1: Number.isFinite(Number(u.y1)) ? Number(u.y1) : 0.15,
        y2: Number.isFinite(Number(u.y2)) ? Number(u.y2) : 0.90,
        cx: Number.isFinite(Number(u.cx)) ? Number(u.cx) : (Number(u.x1) + Number(u.x2)) * 0.5,
        cy: Number.isFinite(Number(u.cy)) ? Number(u.cy) : 0.54,
        width: Number.isFinite(Number(u.width)) ? Number(u.width) : Math.max(0.05, Number(u.x2) - Number(u.x1)),
        height: Number.isFinite(Number(u.height)) ? Number(u.height) : 0.65
      }));
    if (!units.length) return null;
    return {
      layoutType: fp.layoutType || (units.length > 1 ? 'multi' : 'single'),
      centerY: Number.isFinite(Number(fp.centerY)) ? Number(fp.centerY) : 0.5,
      manual_verified: isVerified,
      source: String(fp.source || ''),
      presentPieceSlugs: Array.isArray(fp.presentPieceSlugs) ? fp.presentPieceSlugs : [],
      units
    };
  };

  // Koleksiyonları birleştir
  const colMap = new Map();
  for (const c of (extStore.collections || [])) {
    if (!c?.slug || c.is_visible === false) continue;
    const meta = extStore.product_meta?.[c.slug] || {};
    const targetSite = VALID_TARGET_SITES.has(c.target_site) ? c.target_site : (VALID_TARGET_SITES.has(meta.target_site) ? meta.target_site : 'mobilya_web');
    if (!matchesSite(targetSite, 'mobilya_web')) continue;

    const baseProd = prodBySlug.get(c.slug) || {};
    const colTitle = c.title || c.name || baseProd.title || c.slug;
    const colStory = pickRichProseText([
      c.promo_quote,
      c.intro_story_text,
      c.design_story,
      c.description,
      meta.promo_quote,
      meta.intro_story_text,
      baseProd.kisa_aciklama,
      baseProd.body
    ], colTitle);
    const colFeatures = parsePublicFeatureList(
      (Array.isArray(c.ai_details) && c.ai_details.length)
        ? c.ai_details
        : ((Array.isArray(c.features) && c.features.length)
            ? c.features
            : (c.ai_focal_plan?.details?.length ? c.ai_focal_plan.details : baseProd.ozellikler))
    );

    const linkedPieces = (extStore.collection_products || [])
      .filter(cp => cp.collection_id === c.slug || cp.collection_id === c.id)
      .map(cp => {
        const pcProd = prodBySlug.get(cp.product_slug) || {};
        const pcMeta = extStore.product_meta?.[cp.product_slug] || {};
        const pcTitle = pcProd.title || cp.title || cp.product_slug;
        const rawPieceImgs = normalizeGalleryList(
          Array.isArray(cp.gallery_images) && cp.gallery_images.length ? cp.gallery_images : pcMeta.gallery_images,
          pcProd.ana_resim || cp.image_url || baseProd.ana_resim || ''
        ).map(u => normalizePublicR2Url(u)).filter(Boolean);
        const pieceFeatures = parsePublicFeatureList(
          (Array.isArray(pcMeta.ai_details) && pcMeta.ai_details.length)
            ? pcMeta.ai_details
            : ((pcProd.ozellikler && parsePublicFeatureList(pcProd.ozellikler).length)
                ? pcProd.ozellikler
                : colFeatures)
        );
        const pieceDesc = pickRichProseText([
          pcMeta.promo_quote,
          pcMeta.intro_story_text,
          pcMeta.description,
          pcProd.kisa_aciklama,
          colStory,
          c.promo_quote,
          c.design_story
        ], pcTitle);
        return {
          slug: cp.product_slug,
          sku: pcProd.sku || cp.sku || '',
          name: pcTitle,
          role_in_collection: cp.role_in_collection || pcMeta.role_in_collection || '',
          dimensions: cp.dimensions || pcProd.body || 'Özel Mimari Ölçü',
          material: '1. Sınıf E1 Ahşap Gövde & Mimari İşçilik',
          description: pieceDesc,
          features: pieceFeatures,
          image_url: rawPieceImgs[0] || normalizePublicR2Url(pcProd.ana_resim || cp.image_url || baseProd.ana_resim || ''),
          gallery_images: rawPieceImgs,
          model_3d_url: normalizePublicR2Url(pcMeta.model_3d_url || model3dBySlug.get(cp.product_slug) || '') || null
        };
      });

    const resolvedCol3d = normalizePublicR2Url(c.model_3d_url || meta.model_3d_url || model3dBySlug.get(c.slug) || '') || null;
    colMap.set(c.slug, {
      id: c.slug,
      slug: c.slug,
      name: colTitle,
      category: c.category || baseProd.kategori || 'Koleksiyon',
      design_story: colStory,
      architecture_style: c.category ? `${c.category} Koleksiyonu` : 'Modern Mimari & Zanaat',
      color_palette: Array.isArray(c.color_palette) && c.color_palette.length ? c.color_palette : (baseProd.renkler || ['Kaşmir', 'Doğal Meşe', 'Antrasit']),
      features: colFeatures,
      ai_focal_plan: sanitizeFocalPlanForPublic(c.ai_focal_plan || meta.ai_focal_plan),
      city: c.city || '',
      country: c.country || '',
      coords: c.coords || '',
      aurora: (c.aurora && typeof c.aurora === 'object') ? c.aurora : null,
      scene_config: (c.scene_config && typeof c.scene_config === 'object') ? c.scene_config : null,
      ambient_image_url: c.ambient_image_url ? normalizePublicR2Url(c.ambient_image_url) : '',
      sort_order: typeof c.sort_order === 'number' ? c.sort_order : 0,
      hero_image_url: normalizePublicR2Url(c.hero_image || c.hero_image_url || baseProd.ana_resim || ''),
      target_site: targetSite,
      model_3d_url: resolvedCol3d,
      model_usdz_url: normalizePublicR2Url(c.model_usdz_url || meta.model_usdz_url || '') || null,
      angle_images: (c.angle_images && typeof c.angle_images === 'object') ? c.angle_images : (meta.angle_images || {}),
      marketing_preferences: c.marketing_preferences || meta.marketing_preferences || {},
      pieces: linkedPieces
    });
  }

  // Bağımsız ürünler (koleksiyon kökleri ve koleksiyon alt parçaları hariç)
  const independentProducts = rawProducts
    .filter(p => {
      if (!p?.slug || p.web_gorunur === false) return false;
      if (colMap.has(p.slug)) return false;
      if (PIECE_SLUG_RE.test(p.slug) || (p.sku && PIECE_SKU_RE.test(p.sku))) return false;
      const meta = extStore.product_meta?.[p.slug] || {};
      if (meta.product_type === 'door_model') return false;
      return matchesSite(meta.target_site, 'mobilya_web');
    })
    .map(p => {
      const meta = extStore.product_meta?.[p.slug] || {};
      const indGallery = normalizeGalleryList(meta.gallery_images || p.galeri, p.ana_resim)
        .map(u => normalizePublicR2Url(u))
        .filter(Boolean);
      const indFeatures = parsePublicFeatureList(
        (Array.isArray(meta.ai_details) && meta.ai_details.length)
          ? meta.ai_details
          : p.ozellikler
      );
      const indDesc = pickRichProseText([
        meta.promo_quote,
        meta.intro_story_text,
        meta.description,
        p.kisa_aciklama
      ], p.title || p.baslik || p.slug);
      // Web vitrininde fiyat etiketi gösterilmez (Modül 7 DB fiyatı sosyal medya için korunur)
      const { price: _p1, fiyat: _p2, base_price: _p3, sale_price: _p4, quoted_price: _p5, ...safeProd } = p;
      return {
        ...safeProd,
        id: p.slug,
        title: p.title || p.baslik || p.slug,
        kisa_aciklama: indDesc,
        ana_resim: indGallery[0] || normalizePublicR2Url(p.ana_resim),
        galeri: indGallery,
        gallery_images: indGallery,
        ozellikler: indFeatures,
        features: indFeatures,
        target_site: VALID_TARGET_SITES.has(meta.target_site) ? meta.target_site : 'mobilya_web',
        model_3d_url: normalizePublicR2Url(meta.model_3d_url || model3dBySlug.get(p.slug) || '') || null,
        model_usdz_url: normalizePublicR2Url(meta.model_usdz_url || '') || null,
        angle_images: (meta.angle_images && typeof meta.angle_images === 'object') ? meta.angle_images : {},
        marketing_preferences: meta.marketing_preferences || {}
      };
    });

  // Membran Kapak Modelleri (2D / 3D + FSD Hazırlıklı — web'de fiyat bilgisi sıyrılır)
  const publicDoors = (extStore.door_models || [])
    .filter(d => d && d.is_visible !== false && matchesSite(d.target_site, 'kapak_web'))
    .map(d => {
      const { base_m2_price: _dp1, price: _dp2, fiyat: _dp3, ...safeDoor } = d;
      return {
        ...safeDoor,
        id: d.slug,
        image_2d_url: normalizePublicR2Url(d.image_2d_url || ''),
        cad_section_url: d.cad_section_url ? normalizePublicR2Url(d.cad_section_url) : '',
        model_3d_url: d.model_3d_url ? normalizePublicR2Url(d.model_3d_url) : '',
        model_usdz_url: d.model_usdz_url ? normalizePublicR2Url(d.model_usdz_url) : ''
      };
    })
    .sort((a, b) => Number(a.sort_order || 0) - Number(b.sort_order || 0));

  const publicFoils = (extStore.foil_swatches || []).length ? extStore.foil_swatches : DEFAULT_FOIL_SWATCHES;

  const sortedCollections = Array.from(colMap.values()).sort(
    (a, b) => Number(a.sort_order || 0) - Number(b.sort_order || 0)
  );

  const total3dCount = model3dBySlug.size
    + publicDoors.filter(d => d.model_3d_url).length
    + sortedCollections.filter(c => c.model_3d_url && !model3dBySlug.has(c.slug)).length
    + independentProducts.filter(p => p.model_3d_url && !model3dBySlug.has(p.slug)).length;

  const turnstileSiteKey = String(cmsMap.genel?.guvenlik?.turnstile_site_key || process.env.TURNSTILE_SITE_KEY || '').trim();
  const marketingCfg = {
    ga_measurement_id: String(cmsMap.genel?.pazarlama?.ga_measurement_id || process.env.GA_MEASUREMENT_ID || '').trim(),
    meta_pixel_id: String(cmsMap.genel?.pazarlama?.meta_pixel_id || process.env.META_PIXEL_ID || '').trim(),
    pinterest_tag_id: String(cmsMap.genel?.pazarlama?.pinterest_tag_id || process.env.PINTEREST_TAG_ID || '').trim(),
    pinterest_domain_verify: String(cmsMap.genel?.pazarlama?.pinterest_domain_verify || process.env.PINTEREST_DOMAIN_VERIFY || '').trim()
  };

  return res.status(200).json({
    ok: true,
    site: siteFilter,
    generated_at: new Date().toISOString(),
    storage_provider: 'cloudflare_r2',
    brand: {
      name: cmsMap.genel?.firma?.ad || 'Global Mobilya',
      whatsapp: cmsMap.genel?.iletisim?.whatsapp || '0505 015 1035',
      website: siteFilter === 'kapak' ? 'kapak.globalkapakmobilya.com' : 'beta.globalkapakmobilya.com',
      turnstile_site_key: turnstileSiteKey
    },
    security: {
      turnstile_enabled: Boolean(turnstileSiteKey),
      turnstile_site_key: turnstileSiteKey
    },
    marketing: marketingCfg,
    cms: cmsMap,
    collections: sortedCollections,
    products: independentProducts,
    doors: publicDoors,
    foils: publicFoils,
    total_3d_models: total3dCount
  });
}

// ── ANA YÖNLENDİRİCİ ────────────────────────────────────────────────────────
export default async function handler(req, res) {
  res.setHeader('Cache-Control', 'no-store, max-age=0');
  res.setHeader('X-Content-Type-Options', 'nosniff');
  try {
    const action = actionOf(req);
    if (action === 'clerk-webhook') return await handleClerkWebhookRequest(req, res);
    if (action === 'clerk-session') return await handleClerkSession(req, res);
    if (action === 'clerk-org') return await handleClerkOrgAdmin(req, res);
    if (action === 'b2c-lazy-quote') return await handleB2CLazyQuote(req, res);
    if (action === 'b2c-claim-leads') return await handleB2CClaimLeads(req, res);
    if (action === 'b2c-my-leads') return await handleB2CMyLeads(req, res);
    if (action === 'crm-customers') return await handleCrmCustomers(req, res);
    if (action === 'crm-convert-to-order') return await handleCrmConvertToOrder(req, res);
    if (action === 'telemetry-health') return await handleTelemetryHealth(req, res);
    if (action === 'product-analytics') return await handleProductAnalytics(req, res);
    if (action === 'b2c-public') return await handleB2CPublicCatalog(req, res);
    if (action === 'work-orders') return await handleWorkOrders(req, res);
    if (action === 'products') return await products(req, res);
    if (action === 'doors' || action === 'door-models') return await doors(req, res);
    if (action === 'foils' || action === 'foil-swatches') return await foils(req, res);
    if (action === 'settings') return await settings(req, res);
    if (action === 'ai-profiles' || action === 'marketing-profiles') return await aiProfiles(req, res);
    if (action === 'media') return await media(req, res);
    if (action === 'collections') return await collections(req, res);
    if (action === 'collection-products') return await collectionProducts(req, res);
    if (action === 'product-media') return await productMedia(req, res);
    if (action === 'quote' || action === 'quotes') return await quotes(req, res);
    if (action === 'showroom') return await showroom(req, res);
    if (action === 'generate-features') return await generateFeatures(req, res);
    if (action === 'reanalyze-collection-focal') return await reanalyzeCollectionFocal(req, res);
    return res.status(400).json({ ok: false, error: 'Bilinmeyen Modül 7 işlemi: ' + action });
  } catch (err) {
    return apiError(res, err, 'Module 7');
  }
}
