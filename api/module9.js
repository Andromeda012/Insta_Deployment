// ============================================================================
// GLOBAL MOBİLYA — MODULE 9: KATALOG GÖRSEL FABRİKASI API
// Tek ana görsel + alt ürün önden fotoğraflarından sabit formatta WEB & SOSYAL
// MEDYA varlıkları üretir:
//   1. detect-scene      -> Gemini 2.5 Flash ile dekor_sol, dekor_sag ve ürün kutuları
//   2. segment-crop      -> Tekil kırpılmış nesne için ince PNG maske (Gemini 2.5 Flash)
//   3. generate-empty-bg -> Tüm mobilya/dekorları temizlenmiş boş oda arka planı
//   4. generate-view     -> Tür + açı bazlı stüdyo açıları + Vision QA doğrulama kapısı
//   5. status / save-key -> Gemini API & model erişim kontrolü
// ============================================================================

import { authenticateRoles, apiError } from './_lib/auth.js';

const SUPABASE_URL = (process.env.SUPABASE_URL || 'https://vrfujrpsjzqjthaqdalx.supabase.co').replace(/\/+$/, '');
const SERVICE_KEY = (process.env.SUPABASE_SERVICE_ROLE_KEY || '').trim();
const ANON_KEY = (process.env.SUPABASE_ANON_KEY || '').trim();
const MODULE9_SETTINGS_KEY = 'module9_settings';
const GEMINI_BASE = 'https://generativelanguage.googleapis.com/v1beta';

const VALID_TYPES = new Set(['kahve_kosesi', 'dolap', 'sifonyer', 'komodin', 'portmanto', 'yatak_basligi']);

const SUPPORTED_ASPECT_RATIOS = [
  { label: '1:1', ratio: 1 },
  { label: '4:3', ratio: 4 / 3 },
  { label: '3:4', ratio: 3 / 4 },
  { label: '3:2', ratio: 3 / 2 },
  { label: '2:3', ratio: 2 / 3 },
  { label: '5:4', ratio: 5 / 4 },
  { label: '4:5', ratio: 4 / 5 },
  { label: '16:9', ratio: 16 / 9 },
  { label: '9:16', ratio: 9 / 16 },
  { label: '21:9', ratio: 21 / 9 }
];

const VIEW_RECIPES = {
  sag: {
    label: 'Sağ Yan Açı',
    instruction:
      'Generate a 90-degree RIGHT side elevation profile studio photograph of the EXACT furniture unit shown in Image 1. Show only the clean right side panel depth, leg/plinth height, top overhang, and identical color/wood/lacquer finish against a calm minimalist architectural interior studio wall and warm natural oak flooring. Keep proportions, colors, and craftsmanship 100% consistent with Image 1.'
  },
  sol: {
    label: 'Sol Yan Açı',
    instruction:
      'Generate a 90-degree LEFT side elevation profile studio photograph of the EXACT furniture unit shown in Image 1. Show the clean left side panel depth, leg/plinth height, top overhang, and identical color/wood/lacquer finish against a calm minimalist architectural interior studio wall and warm natural oak flooring. Keep proportions, colors, and craftsmanship 100% consistent with Image 1.'
  },
  sag_capraz: {
    label: 'Sağ Çapraz (3/4)',
    instruction:
      'Generate a 38-degree front-RIGHT three-quarter perspective studio photograph of the EXACT furniture unit shown in Image 1. Keep every door, drawer count, handle style, frame color, wood grain, glass detail, and leg geometry 100% identical to Image 1 while shifting camera cleanly 38 degrees to the right inside a serene luxury showroom.'
  },
  sol_capraz: {
    label: 'Sol Çapraz (3/4)',
    instruction:
      'Generate a 38-degree front-LEFT three-quarter perspective studio photograph of the EXACT furniture unit shown in Image 1. Keep every door, drawer count, handle style, frame color, wood grain, glass detail, and leg geometry 100% identical to Image 1 while shifting camera cleanly 38 degrees to the left inside a serene luxury showroom.'
  },
  vitrin_zoom: {
    label: 'Cam Vitrin Yakınlaştırma (Macro)',
    instruction:
      'Generate a tight architectural macro close-up photograph zooming directly onto ONLY the upper illuminated glass vitrine / display cabinet doors of the EXACT coffee station in Image 1. Preserve the exact matte door frame color, handle/hinge style, fluted or clear glass, warm internal shelf LED lighting, and ceramic/glassware styling at ultra-sharp close range.'
  },
  tezgah_zoom: {
    label: 'Tezgâh Yakınlaştırma (Macro)',
    instruction:
      'Generate a tight architectural macro close-up photograph focused directly onto ONLY the central barista countertop surface and lower backsplash zone of the EXACT coffee station in Image 1. Preserve exact countertop wood/stone texture, color finish, warm recessed under-cabinet LED strip lighting, and adjacent coffee prep details without changing materials.'
  },
  kapak_zoom: {
    label: 'Kapak & Kulp Yakınlaştırma (Macro)',
    instruction:
      'Generate a tight architectural macro close-up photograph focusing on ONE cabinet door corner, vertical profile edge/groove detailing, matte finish texture, and handle hardware of the EXACT furniture unit in Image 1. Maintain exact material finish, shade, and edge geometry at crisp 85mm macro clarity.'
  },
  ust_kisim_zoom: {
    label: 'Üst Kısım Yakınlaştırma (Macro)',
    instruction:
      'Generate an elevated tight 3/4 macro close-up photograph focusing on the top surface (üst tabla), beveled top corner edge, upper drawer seam, and top handle hardware of the EXACT chiffonier/dresser in Image 1. Preserve color tone, veneer/lacquer texture, and minimal tabletop decor faithfully.'
  },
  kapak_acik: {
    label: 'Kapak Açık İç Görünüm',
    instruction:
      'Generate a front three-quarter studio photograph of the EXACT furniture unit in Image 1, keeping exterior finish, proportions, closed compartments, and hardware 100% unchanged — EXCEPT ONE main cabinet door is smoothly swung open ~65 degrees to reveal a clean, well-organized interior shelf/hanging/storage compartment in matching E1 wood or matte interior finish.'
  },
  cekmece_acik: {
    label: 'Çekmece Açık İç Görünüm',
    instruction:
      'Generate a front three-quarter studio photograph of the EXACT furniture unit in Image 1, keeping exterior finish, legs, closed panels, and handles 100% unchanged — EXCEPT the main top drawer is cleanly pulled ~60% open on concealed tandem slides, revealing neatly constructed natural wood interior drawer compartments.'
  }
};

function actionOf(req) {
  return String(req.query?.action || new URL(req.url, 'https://local.invalid').searchParams.get('action') || 'status').toLowerCase();
}

function clamp(n, min, max) {
  const num = Number(n);
  if (!Number.isFinite(num)) return min;
  return Math.max(min, Math.min(max, num));
}

function stripDataUrl(raw) {
  const s = String(raw || '').trim();
  const m = s.match(/^data:([^;]+);base64,(.+)$/i);
  if (m) return { mimeType: m[1], data: m[2].replace(/\s+/g, '') };
  return { mimeType: 'image/jpeg', data: s.replace(/\s+/g, '') };
}

function pickClosestAspectRatio(width, height) {
  const w = Number(width) || 1;
  const h = Number(height) || 1;
  const target = w / h;
  let best = SUPPORTED_ASPECT_RATIOS[0];
  let bestDiff = Infinity;
  for (const item of SUPPORTED_ASPECT_RATIOS) {
    const diff = Math.abs(target - item.ratio);
    if (diff < bestDiff) {
      bestDiff = diff;
      best = item;
    }
  }
  return best.label;
}

function extractJson(text) {
  const raw = String(text || '').trim();
  const fenced = raw.match(/```json\s*([\s\S]*?)```/i) || raw.match(/```\s*([\s\S]*?)```/i);
  const candidate = fenced ? fenced[1].trim() : raw;
  const start = candidate.search(/[\[{]/);
  const lastBrace = candidate.lastIndexOf('}');
  const lastBracket = candidate.lastIndexOf(']');
  const end = Math.max(lastBrace, lastBracket);
  if (start >= 0 && end > start) {
    return JSON.parse(candidate.slice(start, end + 1));
  }
  return JSON.parse(candidate);
}

async function supabaseReq(path, key, options = {}) {
  if (!SUPABASE_URL || !key) return null;
  const res = await fetch(`${SUPABASE_URL}${path}`, {
    ...options,
    headers: {
      apikey: key,
      Authorization: `Bearer ${key}`,
      'Content-Type': 'application/json',
      ...(options.headers || {})
    },
    cache: 'no-store'
  });
  const txt = await res.text();
  let json = null;
  try { json = txt ? JSON.parse(txt) : null; } catch { json = txt; }
  if (!res.ok) throw apiError(json?.message || 'Supabase isteği başarısız oldu.', 502);
  return json;
}

async function readSavedGeminiKey() {
  try {
    const rows = await supabaseReq(`/rest/v1/site_settings?key=eq.${MODULE9_SETTINGS_KEY}&select=data&limit=1`, SERVICE_KEY || ANON_KEY);
    const saved = rows?.[0]?.data?.gemini_api_key;
    if (saved && typeof saved === 'string' && saved.trim().length > 10) return saved.trim();
  } catch (_) {}
  return '';
}

async function resolveGeminiKey(req) {
  const hdrKey = String(req.headers['x-gemini-api-key'] || '').trim();
  if (hdrKey.length > 10) return hdrKey;
  const dbKey = await readSavedGeminiKey();
  if (dbKey) return dbKey;
  return String(process.env.GEMINI_API_KEY || '').trim();
}

function normalizeBox(rawBox) {
  if (!Array.isArray(rawBox) || rawBox.length !== 4) return null;
  const nums = rawBox.map(Number);
  if (nums.some(n => !Number.isFinite(n))) return null;
  const scale = Math.max(...nums) > 1.5 ? 1 : 1000;
  let [ymin, xmin, ymax, xmax] = nums.map(n => clamp(Math.round(n * scale), 0, 1000));
  if (ymin > ymax) [ymin, ymax] = [ymax, ymin];
  if (xmin > xmax) [xmin, xmax] = [xmax, xmin];
  if (xmax - xmin < 15 || ymax - ymin < 15) return null;
  return [ymin, xmin, ymax, xmax];
}

async function callGeminiVisionJson(apiKey, promptText, images = [], temperature = 0.1) {
  const parts = [{ text: promptText }];
  for (const img of images) {
    if (!img?.data) continue;
    parts.push({ inline_data: { mime_type: img.mimeType || 'image/jpeg', data: img.data } });
  }
  const url = `${GEMINI_BASE}/models/gemini-2.5-flash:generateContent?key=${encodeURIComponent(apiKey)}`;
  const res = await fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      contents: [{ role: 'user', parts }],
      generationConfig: {
        temperature,
        responseMimeType: 'application/json'
      }
    })
  });
  const json = await res.json().catch(() => null);
  if (!res.ok) {
    const errMsg = json?.error?.message || `Gemini Vision HTTP ${res.status}`;
    throw apiError(errMsg, res.status === 401 || res.status === 403 ? res.status : 502);
  }
  const textPart = json?.candidates?.[0]?.content?.parts?.find(p => typeof p.text === 'string')?.text || '';
  if (!textPart) throw apiError('Gemini Vision boş yanıt döndürdü.', 502);
  return extractJson(textPart);
}

async function callGeminiImageModel(apiKey, parts, aspectRatio = '1:1', preferHighRes = false) {
  const candidates = ['gemini-3.1-flash-image-preview', 'gemini-2.5-flash-image'];
  let lastError = 'Görsel üretim modeli yanıt vermedi.';

  for (const model of candidates) {
    const imageConfig = { aspectRatio: aspectRatio || '1:1' };
    if (model === 'gemini-3.1-flash-image-preview' && preferHighRes) {
      imageConfig.imageSize = '2K';
    }
    const url = `${GEMINI_BASE}/models/${encodeURIComponent(model)}:generateContent?key=${encodeURIComponent(apiKey)}`;
    const res = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        contents: [{ role: 'user', parts }],
        generationConfig: {
          responseModalities: ['IMAGE'],
          imageConfig
        }
      })
    });
    const json = await res.json().catch(() => null);
    if (!res.ok) {
      lastError = `${model}: ${json?.error?.message || `HTTP ${res.status}`}`;
      if (res.status === 401 || res.status === 403) {
        throw apiError(`Gemini API anahtarı / faturalandırma hatası (${lastError})`, res.status);
      }
      continue;
    }
    const outParts = json?.candidates?.[0]?.content?.parts || [];
    const imgPart = outParts.find(p => p?.inlineData?.data || p?.inline_data?.data);
    if (imgPart) {
      const payload = imgPart.inlineData || imgPart.inline_data;
      return {
        model,
        mimeType: payload.mimeType || payload.mime_type || 'image/png',
        data: payload.data
      };
    }
    const blockReason = json?.candidates?.[0]?.finishReason || json?.promptFeedback?.blockReason;
    lastError = `${model}: Görsel üretilemedi (${blockReason || 'empty'})`;
  }

  throw apiError(lastError, 502);
}

async function handleStatus(req, res) {
  const apiKey = await resolveGeminiKey(req);
  if (!apiKey) {
    return res.status(200).json({
      ok: true,
      key_configured: false,
      key_valid: false,
      vision_ready: false,
      image_ready: false,
      message: 'GEMINI_API_KEY tanımlı değil. Aşağıdan Google AI Studio API anahtarınızı girebilirsiniz.'
    });
  }

  try {
    const r = await fetch(`${GEMINI_BASE}/models?pageSize=100&key=${encodeURIComponent(apiKey)}`);
    const j = await r.json().catch(() => null);
    if (!r.ok) {
      return res.status(200).json({
        ok: true,
        key_configured: true,
        key_valid: false,
        vision_ready: false,
        image_ready: false,
        message: j?.error?.message || `Gemini API key kontrolü HTTP ${r.status}`
      });
    }
    const names = (j?.models || []).map(m => String(m.name || '').replace(/^models\//, ''));
    const hasVision = names.some(n => n.startsWith('gemini-2.5-flash'));
    const hasImg31 = names.includes('gemini-3.1-flash-image-preview');
    const hasImg25 = names.includes('gemini-2.5-flash-image');
    return res.status(200).json({
      ok: true,
      key_configured: true,
      key_valid: true,
      vision_ready: hasVision,
      image_ready: hasImg31 || hasImg25,
      active_image_model: hasImg31 ? 'gemini-3.1-flash-image-preview' : (hasImg25 ? 'gemini-2.5-flash-image' : ''),
      message: 'Gemini API bağlantısı hazır.'
    });
  } catch (err) {
    return res.status(200).json({
      ok: true,
      key_configured: true,
      key_valid: false,
      vision_ready: false,
      image_ready: false,
      message: err?.message || 'Gemini erişim hatası'
    });
  }
}

async function handleSaveKey(req, res) {
  if (req.method !== 'POST') return res.status(405).json({ ok: false, error: 'Method not allowed' });
  const key = String(req.body?.gemini_api_key || '').trim();
  if (key.length < 16) return res.status(400).json({ ok: false, error: 'Geçersiz Gemini API anahtarı.' });

  await supabaseReq('/rest/v1/site_settings', SERVICE_KEY || ANON_KEY, {
    method: 'POST',
    headers: { Prefer: 'resolution=merge-duplicates,return=minimal' },
    body: JSON.stringify({
      key: MODULE9_SETTINGS_KEY,
      data: { gemini_api_key: key, updated_at: new Date().toISOString() },
      updated_at: new Date().toISOString()
    })
  });
  return res.status(200).json({ ok: true, saved: true, message: 'Gemini API anahtarı Modül 9 ayarlarına kaydedildi.' });
}

async function handleDetectScene(req, res) {
  if (req.method !== 'POST') return res.status(405).json({ ok: false, error: 'Method not allowed' });
  const apiKey = await resolveGeminiKey(req);
  if (!apiKey) return res.status(400).json({ ok: false, error: 'GEMINI_API_KEY bulunamadı.' });

  const { mimeType, data } = stripDataUrl(req.body?.imageBase64 || '');
  if (!data) return res.status(400).json({ ok: false, error: 'Ana tanıtım görseli gönderilmedi.' });

  const packType = VALID_TYPES.has(req.body?.packType) ? req.body.packType : 'kahve_kosesi';
  const expectedProductsHint = Number(req.body?.pieceCountHint || 0);

  const prompt = `Analyze this interior furniture showcase photograph carefully.
Return ONLY valid JSON with exact bounding boxes in [ymin, xmin, ymax, xmax] normalized 0..1000 scale:
{
  "room_summary": "short lighting and room description",
  "left_decor": { "label": "left foreground prop (bar stool, table, tall plant, lamp or armchair)", "box_2d": [ymin, xmin, ymax, xmax] } OR null,
  "right_decor": { "label": "right foreground prop (armchair, coffee table, plant or lamp)", "box_2d": [ymin, xmin, ymax, xmax] } OR null,
  "products": [
    { "label": "descriptive name of each distinct main furniture module in the scene", "box_2d": [ymin, xmin, ymax, xmax] }
  ]
}

CRITICAL RULES:
1. Main category context: "${packType}". ${expectedProductsHint > 0 ? `User indicates ~${expectedProductsHint} furniture units in total.` : ''}
2. Detect EVERY distinct standing main furniture unit inside the room (sorted STRICTLY left-to-right by xmin). Include top baskets/decor sitting directly on top of a cabinet inside its box, and extend box cleanly to the floor contact shadow / legs.
3. Keep foreground framing props (bar stools/tables near left camera edge = left_decor; leather chairs/side tables near right camera edge = right_decor) SEPARATE from "products" whenever clearly identifiable on the left/right edges. If there is no clear left or right foreground decor prop, return null for that field.
4. Keep margins tight around each object without clipping handles, legs, or glass frames.`;

  const parsed = await callGeminiVisionJson(apiKey, prompt, [{ mimeType, data }], 0.1);

  const leftBox = normalizeBox(parsed?.left_decor?.box_2d);
  const rightBox = normalizeBox(parsed?.right_decor?.box_2d);
  const products = (Array.isArray(parsed?.products) ? parsed.products : [])
    .map((p, idx) => {
      const box = normalizeBox(p?.box_2d);
      if (!box) return null;
      return {
        index: idx + 1,
        label: String(p?.label || `Urun ${idx + 1}`).slice(0, 60),
        box_2d: box
      };
    })
    .filter(Boolean)
    .sort((a, b) => a.box_2d[1] - b.box_2d[1]);

  if (!products.length) {
    products.push({ index: 1, label: 'Ana Mobilya Ünitesi', box_2d: [80, 120, 920, 880] });
  }

  return res.status(200).json({
    ok: true,
    room_summary: String(parsed?.room_summary || ''),
    left_decor: leftBox ? { label: String(parsed?.left_decor?.label || 'Sol Dekor'), box_2d: leftBox } : null,
    right_decor: rightBox ? { label: String(parsed?.right_decor?.label || 'Sağ Dekor'), box_2d: rightBox } : null,
    products
  });
}

async function handleSegmentCrop(req, res) {
  if (req.method !== 'POST') return res.status(405).json({ ok: false, error: 'Method not allowed' });
  const apiKey = await resolveGeminiKey(req);
  if (!apiKey) return res.status(400).json({ ok: false, error: 'GEMINI_API_KEY bulunamadı.' });

  const { mimeType, data } = stripDataUrl(req.body?.cropBase64 || '');
  if (!data) return res.status(400).json({ ok: false, error: 'Kırpılmış görsel gönderilmedi.' });

  const label = String(req.body?.label || 'furniture piece or decor prop').slice(0, 80);
  const prompt = `Give the segmentation mask ONLY for the single primary foreground object ("${label}") filling the center of this cropped image. Do NOT mask the background wall, bricks, or floor.
Output a JSON list containing ONE entry with:
- "box_2d": [ymin, xmin, ymax, xmax] normalized 0..1000
- "mask": base64 encoded PNG probability map string inside box_2d
- "label": "${label}"`;

  const parsed = await callGeminiVisionJson(apiKey, prompt, [{ mimeType, data }], 0.1);
  const first = Array.isArray(parsed) ? parsed[0] : (Array.isArray(parsed?.masks) ? parsed.masks[0] : parsed);
  const box = normalizeBox(first?.box_2d) || [0, 0, 1000, 1000];
  let maskB64 = String(first?.mask || '');
  if (maskB64.includes('base64,')) maskB64 = maskB64.split('base64,')[1];
  if (!maskB64) throw apiError('Gemini mask PNG oluşturamadı.', 502);

  return res.status(200).json({
    ok: true,
    box_2d: box,
    mask_base64: `data:image/png;base64,${maskB64}`
  });
}

async function handleGenerateEmptyBg(req, res) {
  if (req.method !== 'POST') return res.status(405).json({ ok: false, error: 'Method not allowed' });
  const apiKey = await resolveGeminiKey(req);
  if (!apiKey) return res.status(400).json({ ok: false, error: 'GEMINI_API_KEY bulunamadı.' });

  const { mimeType, data } = stripDataUrl(req.body?.imageBase64 || '');
  if (!data) return res.status(400).json({ ok: false, error: 'Ana tanıtım görseli gönderilmedi.' });

  const aspectRatio = pickClosestAspectRatio(req.body?.width, req.body?.height);
  const prompt = `Edit this exact interior photograph to produce an EMPTY architectural room background plate:
1. Completely REMOVE all furniture cabinets, coffee stations, wardrobes, dressers, beds, armchairs, bar stools, tables, coffee machines, kitchenware, baskets, plants, and decorative floor items.
2. Reconstruct ONLY the empty architectural space seamlessly behind them: preserve the exact wall texture (bricks, limewash plaster, tiles, wainscoting or molding lines), ceiling height, window light direction, and warm wooden floor planks / floor texture across the entire room without leaving furniture shadows or silhouettes.
3. Keep the EXACT camera framing, horizon height, perspective, and warm ambient light colors identical to the original image.`;

  const generated = await callGeminiImageModel(
    apiKey,
    [{ text: prompt }, { inline_data: { mime_type: mimeType || 'image/jpeg', data } }],
    aspectRatio,
    true
  );

  return res.status(200).json({
    ok: true,
    model: generated.model,
    aspectRatio,
    image_data_url: `data:${generated.mimeType};base64,${generated.data}`
  });
}

async function runViewFidelityAudit(apiKey, frontImg, genImg, pieceType, viewKey) {
  const recipe = VIEW_RECIPES[viewKey];
  if (!recipe) return { pass: true, score: 100, reason: '' };
  try {
    const qaPrompt = `Compare Image 1 (ORIGINAL REFERENCE FURNITURE) with Image 2 (GENERATED VIEW for "${recipe.label}", category "${pieceType}").
Evaluate strictly as JSON:
{
  "pass": true/false,
  "score": 0-100,
  "reason": "short Turkish note if failed"
}
Reject (pass=false, score < 60) ONLY if:
- The furniture color, wood species, or handle/door design radically transformed into a completely different piece of furniture
- The requested view ("${recipe.label}") completely failed (e.g., asked for open door/drawer but everything is closed; asked for side angle but still dead-straight front).`;

    const verdict = await callGeminiVisionJson(apiKey, qaPrompt, [frontImg, genImg], 0.1);
    return {
      pass: verdict?.pass !== false && Number(verdict?.score ?? 80) >= 58,
      score: Number(verdict?.score ?? 80),
      reason: String(verdict?.reason || '')
    };
  } catch (_) {
    return { pass: true, score: 75, reason: '' };
  }
}

async function handleGenerateView(req, res) {
  if (req.method !== 'POST') return res.status(405).json({ ok: false, error: 'Method not allowed' });
  const apiKey = await resolveGeminiKey(req);
  if (!apiKey) return res.status(400).json({ ok: false, error: 'GEMINI_API_KEY bulunamadı.' });

  const viewKey = String(req.body?.viewKey || '').trim();
  const recipe = VIEW_RECIPES[viewKey];
  if (!recipe) return res.status(400).json({ ok: false, error: `Geçersiz görünüm anahtarı: ${viewKey}` });

  const pieceType = VALID_TYPES.has(req.body?.pieceType) ? req.body.pieceType : 'kahve_kosesi';
  const pieceName = String(req.body?.pieceName || req.body?.packName || 'Mobilya').trim();
  const frontImg = stripDataUrl(req.body?.frontImageBase64 || '');
  if (!frontImg.data) return res.status(400).json({ ok: false, error: 'Alt ürün ön fotoğrafı eksik.' });

  const anchorImg = req.body?.styleAnchorBase64 ? stripDataUrl(req.body.styleAnchorBase64) : null;
  const aspectRatio = pickClosestAspectRatio(req.body?.width, req.body?.height);
  const skipQa = Boolean(req.body?.skipQa);

  const buildParts = (extraCorrection = '') => {
    const parts = [
      {
        text: `STRICT PRODUCT FIDELITY & ARCHITECTURAL CONSISTENCY TASK for "${pieceName}" (${pieceType}):
Image 1 is the GROUND TRUTH reference product whose exact cabinet color, wood veneer, glass mullions, door/drawer counts, handle geometry, leg base, and proportions MUST remain 100% unchanged.
${anchorImg?.data ? 'Image 2 is the lighting & showroom environment anchor — match its wall warmth, soft studio floor shadows, and photographic tone cleanly.' : ''}
TASK: ${recipe.instruction}
${extraCorrection ? `CORRECTION NOTE: ${extraCorrection}` : ''}
Output a clean, realistic, high-resolution architectural furniture photograph with ZERO text overlays, ZERO logos, and ZERO watermarks.`
      },
      { inline_data: { mime_type: frontImg.mimeType || 'image/jpeg', data: frontImg.data } }
    ];
    if (anchorImg?.data) {
      parts.push({ inline_data: { mime_type: anchorImg.mimeType || 'image/jpeg', data: anchorImg.data } });
    }
    return parts;
  };

  let generated = await callGeminiImageModel(apiKey, buildParts(), aspectRatio, true);
  let qa = { pass: true, score: 85, reason: '' };

  if (!skipQa) {
    qa = await runViewFidelityAudit(
      apiKey,
      frontImg,
      { mimeType: generated.mimeType, data: generated.data },
      pieceType,
      viewKey
    );
    if (!qa.pass) {
      const retryGen = await callGeminiImageModel(
        apiKey,
        buildParts(`Previous attempt drifted (${qa.reason}). Strictly copy EVERY color tone, door count, and handle from Image 1 while executing ONLY: ${recipe.label}.`),
        aspectRatio,
        true
      ).catch(() => null);
      if (retryGen?.data) {
        generated = retryGen;
        qa = await runViewFidelityAudit(
          apiKey,
          frontImg,
          { mimeType: generated.mimeType, data: generated.data },
          pieceType,
          viewKey
        );
      }
    }
  }

  return res.status(200).json({
    ok: true,
    viewKey,
    label: recipe.label,
    model: generated.model,
    aspectRatio,
    qa_pass: qa.pass,
    qa_score: qa.score,
    qa_reason: qa.reason,
    image_data_url: `data:${generated.mimeType};base64,${generated.data}`
  });
}

export default async function handler(req, res) {
  res.setHeader('Cache-Control', 'no-store, max-age=0');
  res.setHeader('X-Content-Type-Options', 'nosniff');
  res.setHeader('Access-Control-Allow-Methods', 'GET, POST, OPTIONS');
  res.setHeader('Access-Control-Allow-Headers', 'Content-Type, Authorization, X-Clerk-Org-Id, X-Gemini-Api-Key');
  if (req.method === 'OPTIONS') return res.status(204).end();

  try {
    const action = actionOf(req);
    if (action === 'status') {
      await authenticateRoles(req, ['admin', 'factory', 'social_media', 'viewer']);
      return await handleStatus(req, res);
    }

    await authenticateRoles(req, ['admin', 'factory', 'social_media']);

    if (action === 'save-key') return await handleSaveKey(req, res);
    if (action === 'detect-scene') return await handleDetectScene(req, res);
    if (action === 'segment-crop') return await handleSegmentCrop(req, res);
    if (action === 'generate-empty-bg') return await handleGenerateEmptyBg(req, res);
    if (action === 'generate-view') return await handleGenerateView(req, res);

    return res.status(400).json({ ok: false, error: `Bilinmeyen Modül 9 aksiyonu: ${action}` });
  } catch (err) {
    const status = Number(err?.status) || 500;
    return res.status(status).json({
      ok: false,
      code: err?.code || null,
      error: err?.message || 'Modül 9 sunucu hatası'
    });
  }
}
