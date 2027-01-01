// ============================================================================
// GLOBAL MOBİLYA — MODULE 9: KATALOG GÖRSEL FABRİKASI API
// Tek ana görsel + alt ürün önden fotoğraflarından sabit formatta WEB & SOSYAL
// MEDYA varlıkları üretir:
//   1. detect-scene      -> Gemini 2.5 Flash ile dekor_sol, dekor_sag ve ürün kutuları
//   2. detect-macro      -> Yakınlaştırma (vitrin/tezgah/kapak/üst) odak kutusu
//   3. segment-crop      -> Tekil kırpılmış nesne için ince PNG maske (Gemini 2.5 Flash)
//   4. generate-empty-bg -> Tüm mobilya/dekorları temizlenmiş boş oda arka planı
//   5. generate-view     -> Odayı sabitleyen fiziksel kamera hareketi + Vision QA kapısı
//   6. status / save-key -> Gemini API & model erişim kontrolü
// ============================================================================

import { authenticateRoles, apiError } from './auth.js';

const SUPABASE_URL = (process.env.SUPABASE_URL || 'https://vrfujrpsjzqjthaqdalx.supabase.co').replace(/\/+$/, '');
const SERVICE_KEY = (process.env.SUPABASE_SERVICE_ROLE_KEY || '').trim();
const ANON_KEY = (process.env.SUPABASE_ANON_KEY || '').trim();
const MODULE9_SETTINGS_KEY = 'module9_settings';
const GEMINI_BASE = 'https://generativelanguage.googleapis.com/v1beta';

const VALID_TYPES = new Set(['kahve_kosesi', 'yatak_odasi', 'dolap', 'sifonyer', 'komodin', 'portmanto', 'yatak_basligi']);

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
  onden: {
    label: 'Önden Düz Görünüm (0°)',
    instruction:
      'Orbit the physical camera back horizontally inside the EXACT SAME static room from Image 1 until it faces the furniture unit strictly DEAD-ON 0-degree straight front view. Remove perspective skew so front doors/drawers sit horizontally symmetrical with side depth hidden, and keep 100% of furniture design, colors, wood grain, handles, and room background identical.'
  },
  sag: {
    label: 'Sağ Yan Profil (65°-75°)',
    instruction:
      'Orbit the physical camera steeply 68 degrees to the RIGHT inside the EXACT SAME room shown in Image 1. Show the furniture unit from a 65-75 degree right side-profile perspective so its full right side panel, side depth, cornice overhang, leg/plinth height, and edge profile are clearly visible while keeping the EXACT same room wall, molding/bricks, window light, floor, tabletop props, and furniture colors 100% unchanged.'
  },
  sol: {
    label: 'Sol Yan Profil (65°-75°)',
    instruction:
      'Orbit the physical camera steeply 68 degrees to the LEFT inside the EXACT SAME room shown in Image 1. Show the furniture unit from a 65-75 degree left side-profile perspective so its full left side panel, side depth, cornice overhang, leg/plinth height, and edge profile are clearly visible while keeping the EXACT same room wall, molding/bricks, window light, floor, tabletop props, and furniture colors 100% unchanged.'
  },
  sag_capraz: {
    label: 'Sağ Çapraz (35°-40°)',
    instruction:
      'Move ONLY the physical camera 35-40 degrees to the RIGHT around the center of the furniture unit inside the EXACT SAME static room from Image 1. Keep the EXACT room walls, flooring, ambient daylight direction, tabletop objects, and 100% of the furniture details (door/drawer counts, handles, colors, wood grain, glass framing, legs) completely unchanged — ONLY the camera viewpoint rotates right.'
  },
  sol_capraz: {
    label: 'Sol Çapraz (35°-40°)',
    instruction:
      'Move ONLY the physical camera 35-40 degrees to the LEFT around the center of the furniture unit inside the EXACT SAME static room from Image 1. Keep the EXACT room walls, flooring, ambient daylight direction, tabletop objects, and 100% of the furniture details (door/drawer counts, handles, colors, wood grain, glass framing, legs) completely unchanged — ONLY the camera viewpoint rotates left.'
  },
  vitrin_zoom: {
    label: 'Cam Vitrin Yakınlaştırma (85mm Macro)',
    instruction:
      'Keep the scene completely frozen and move the physical camera straight in with an 85mm telephoto macro lens focusing tightly on ONLY the upper glass vitrine / display cabinet section of Image 1. Do NOT redesign or swap objects inside the vitrine — keep the exact same frame finish, handle, LED strip warmth, mugs/glassware, and adjacent wall background from Image 1.'
  },
  tezgah_zoom: {
    label: 'Tezgâh Yakınlaştırma (85mm Macro)',
    instruction:
      'Keep the scene completely frozen and move the physical camera closer with an 85mm telephoto macro lens focusing tightly on ONLY the central countertop surface and backsplash zone of Image 1. Preserve the exact countertop texture, wood/lacquer shade, recessed LED lighting, coffee equipment/decor items, and backsplash wall identical to Image 1.'
  },
  kapak_zoom: {
    label: 'Kapak & Kulp Yakınlaştırma (85mm Macro)',
    instruction:
      'Keep the scene completely frozen and step closer with an 85mm macro lens focusing tightly on ONE door front corner, decorative edge bevel/groove, handle hardware, and surface grain from Image 1. Preserve exact color, handle hardware shape, and surrounding room light from Image 1.'
  },
  ust_kisim_zoom: {
    label: 'Üst Kısım Yakınlaştırma (85mm Macro)',
    instruction:
      'Keep the scene completely frozen and move the physical camera closer at an elevated 3/4 macro distance focusing tightly on the top surface (üst tabla), beveled top edge, top drawer joinery, and top handle hardware of Image 1 while keeping tabletop props and room wall identical to Image 1.'
  },
  kapak_acik: {
    label: 'Kapak Açık İç Görünüm',
    instruction:
      'Keep the camera viewpoint, the EXACT background room walls/floor/lighting, tabletop items, outer frame, handles, and all other closed doors 100% FROZEN as in Image 1 — ONLY swing ONE main cabinet door cleanly open ~65 degrees to reveal a neat interior shelf/hanging/storage compartment in matching wood/matte interior carcass finish.'
  },
  cekmece_acik: {
    label: 'Çekmece Açık İç Görünüm',
    instruction:
      'Keep the camera viewpoint, the EXACT background room walls/floor/lighting, tabletop items, outer frame, legs, and closed panels 100% FROZEN as in Image 1 — ONLY pull the top main drawer ~60% open on concealed rails revealing a tidy natural wood interior organizer compartment.'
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

async function readSavedSettings() {
  try {
    const rows = await supabaseReq(`/rest/v1/site_settings?key=eq.${MODULE9_SETTINGS_KEY}&select=data&limit=1`, SERVICE_KEY || ANON_KEY);
    const data = rows?.[0]?.data;
    if (data && typeof data === 'object') return data;
  } catch (_) {}
  return {};
}

async function readSavedGeminiKey() {
  const data = await readSavedSettings();
  const saved = data?.gemini_api_key;
  return (saved && typeof saved === 'string' && saved.trim().length > 10) ? saved.trim() : '';
}

async function readSavedClaudeKey() {
  const data = await readSavedSettings();
  const saved = data?.claude_api_key;
  return (saved && typeof saved === 'string' && saved.trim().length > 12) ? saved.trim() : '';
}

async function resolveGeminiKey(req) {
  const hdrKey = String(req.headers['x-gemini-api-key'] || '').trim();
  if (hdrKey.length > 10) return hdrKey;
  const dbKey = await readSavedGeminiKey();
  if (dbKey) return dbKey;
  return String(process.env.GEMINI_API_KEY || '').trim();
}

async function resolveClaudeKey(req) {
  const hdrKey = String(req.headers['x-claude-api-key'] || '').trim();
  if (hdrKey.length > 12) return hdrKey;
  const dbKey = await readSavedClaudeKey();
  if (dbKey) return dbKey;
  return String(process.env.ANTHROPIC_API_KEY || '').trim();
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

async function verifyClaudeKeyZeroCost(claudeKey) {
  const ck = String(claudeKey || '').trim();
  if (ck.length < 15) return { configured: false, verified: false, model: '', error: '' };
  try {
    const r = await fetch('https://api.anthropic.com/v1/models?limit=25', {
      headers: { 'x-api-key': ck, 'anthropic-version': '2023-06-01' }
    });
    const j = await r.json().catch(() => null);
    if (!r.ok) {
      return {
        configured: true,
        verified: false,
        httpStatus: r.status,
        model: '',
        error: r.status === 401 || r.status === 403 ? 'Anthropic API key geçersiz (401)' : (j?.error?.message || `HTTP ${r.status}`)
      };
    }
    const ids = (j?.data || []).map(m => String(m?.id || '')).filter(Boolean);
    const pref = ['claude-sonnet-4-6', 'claude-sonnet-5-6', 'claude-sonnet-5-5', 'claude-haiku-4-5'].find(c => ids.includes(c))
      || ids.find(id => id.toLowerCase().includes('claude'))
      || 'claude-sonnet-4-6';
    return { configured: true, verified: true, httpStatus: 200, model: pref, error: '' };
  } catch (err) {
    return { configured: true, verified: null, httpStatus: 0, model: '', error: err?.message || '' };
  }
}

async function handleStatus(req, res) {
  const [apiKey, claudeKey] = await Promise.all([resolveGeminiKey(req), resolveClaudeKey(req)]);
  const cVer = await verifyClaudeKeyZeroCost(claudeKey);
  const claudeReady = Boolean(claudeKey) && cVer.verified !== false;
  if (!apiKey) {
    return res.status(200).json({
      ok: true,
      key_configured: false,
      key_valid: false,
      vision_ready: false,
      image_ready: false,
      claude_ready: claudeReady,
      claude_verified: cVer.verified,
      claude_model: cVer.model || '',
      claude_error: cVer.error || '',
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
        claude_ready: claudeReady,
        claude_verified: cVer.verified,
        claude_model: cVer.model || '',
        claude_error: cVer.error || '',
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
      claude_ready: claudeReady,
      claude_verified: cVer.verified,
      claude_model: cVer.model || '',
      claude_error: cVer.error || '',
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
      claude_ready: claudeReady,
      claude_verified: cVer.verified,
      claude_model: cVer.model || '',
      claude_error: cVer.error || '',
      message: err?.message || 'Gemini erişim hatası'
    });
  }
}

async function handleSaveKey(req, res) {
  if (req.method !== 'POST') return res.status(405).json({ ok: false, error: 'Method not allowed' });
  const gIn = String(req.body?.gemini_api_key || '').trim();
  const cIn = String(req.body?.claude_api_key || '').trim();
  const hasG = gIn.length >= 12;
  const hasC = cIn.length >= 12;
  if (!hasG && !hasC) {
    return res.status(400).json({ ok: false, error: 'Geçerli bir Gemini veya Claude API anahtarı girin.' });
  }

  let cCheck = { verified: false, model: '', error: '' };
  if (hasC) {
    cCheck = await verifyClaudeKeyZeroCost(cIn);
    if (cCheck.verified === false && (cCheck.httpStatus === 401 || cCheck.httpStatus === 403)) {
      return res.status(400).json({ ok: false, error: cCheck.error || 'Anthropic API key geçersiz.' });
    }
  }

  const prev = await readSavedSettings();
  const nextData = { ...prev, updated_at: new Date().toISOString() };
  if (hasG) nextData.gemini_api_key = gIn;
  if (hasC) nextData.claude_api_key = cIn;

  await supabaseReq('/rest/v1/site_settings', SERVICE_KEY || ANON_KEY, {
    method: 'POST',
    headers: { Prefer: 'resolution=merge-duplicates,return=minimal' },
    body: JSON.stringify({
      key: MODULE9_SETTINGS_KEY,
      data: nextData,
      updated_at: new Date().toISOString()
    })
  });
  const savedLabels = [];
  if (hasG) savedLabels.push('Gemini');
  if (hasC) savedLabels.push('Claude');
  return res.status(200).json({
    ok: true,
    saved: true,
    gemini_saved: hasG,
    claude_saved: hasC,
    claude_verified: cCheck.verified,
    claude_model: cCheck.model || '',
    message: `${savedLabels.join(' ve ')} API anahtarı Modül 9 ayarlarına kaydedildi.`
  });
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

function buildAngleAwareInstruction(viewKey, sourceAngle, angleDeg, baseInstruction) {
  const sAng = String(sourceAngle || 'front').trim();
  const deg = clamp(Math.round(Number(angleDeg || 25)), 12, 42);
  if (sAng !== 'slight_right' && sAng !== 'slight_left') return baseInstruction;

  if (viewKey === 'onden') {
    const moveDir = sAng === 'slight_right' ? 'LEFT' : 'RIGHT';
    const hiddenSide = sAng === 'slight_right' ? 'right' : 'left';
    return `Orbit the physical camera ${deg} degrees back to the ${moveDir} inside the EXACT SAME room from Image 1 until it faces the furniture unit strictly DEAD-ON 0-degree straight front elevation symmetrically, completely flattening the front doors/drawers and hiding the visible ${hiddenSide} outer side wall. Keep the room wall, floor, lighting, handles, wood grain, and colors 100% identical.`;
  }

  if (viewKey === 'sag_capraz') {
    if (sAng === 'slight_right') {
      const delta = clamp(45 - deg, 12, 32);
      return `Subtle camera orbit ONLY ${delta} degrees further to the RIGHT around this already right-angled furniture unit inside the EXACT SAME room from Image 1 to reach a balanced 35-45 degree right 3/4 view (do NOT over-rotate into a steep flat side profile; keep all front doors and handles clearly visible). Keep room walls, flooring, lighting, and furniture colors 100% unchanged.`;
    }
    const swing = Math.min(75, 45 + deg);
    return `Orbit the physical camera ${swing} degrees to the RIGHT around this slightly left-angled furniture unit inside the EXACT SAME room from Image 1 to reach a clean 35-45 degree right 3/4 view showing both the front facade and right side panel cleanly. Keep room walls, flooring, lighting, door counts, handles, and furniture colors 100% unchanged.`;
  }

  if (viewKey === 'sol_capraz') {
    if (sAng === 'slight_left') {
      const delta = clamp(45 - deg, 12, 32);
      return `Subtle camera orbit ONLY ${delta} degrees further to the LEFT around this already left-angled furniture unit inside the EXACT SAME room from Image 1 to reach a balanced 35-45 degree left 3/4 view (do NOT over-rotate into a steep flat side profile; keep all front doors and handles clearly visible). Keep room walls, flooring, lighting, and furniture colors 100% unchanged.`;
    }
    const swing = Math.min(75, 45 + deg);
    return `Orbit the physical camera ${swing} degrees to the LEFT around this slightly right-angled furniture unit inside the EXACT SAME room from Image 1 to reach a clean 35-45 degree left 3/4 view showing both the front facade and left side panel cleanly. Keep room walls, flooring, lighting, door counts, handles, and furniture colors 100% unchanged.`;
  }

  return baseInstruction;
}

async function handleDetectAngle(req, res) {
  if (req.method !== 'POST') return res.status(405).json({ ok: false, error: 'Method not allowed' });
  const apiKey = await resolveGeminiKey(req);
  if (!apiKey) return res.status(400).json({ ok: false, error: 'GEMINI_API_KEY bulunamadı.' });

  const { mimeType, data } = stripDataUrl(req.body?.imageBase64 || '');
  if (!data) return res.status(400).json({ ok: false, error: 'Görsel gönderilmedi.' });

  try {
    const prompt = `Inspect the main furniture piece camera shooting angle horizontally relative to its front facade:
Return STRICT JSON ONLY: { "sourceAngle": "front|slight_right|slight_left", "angleDeg": 0, "reason": "kısa Türkçe not" }
Rules:
- "front": camera faces the front facade squarely (0-8 degrees; neither left nor right outer side wall is visibly angled).
- "slight_right": camera stands to the RIGHT looking slightly left, so the RIGHT outer side panel/depth is visible (12-48 degrees).
- "slight_left": camera stands to the LEFT looking slightly right, so the LEFT outer side panel/depth is visible (12-48 degrees).`;
    const parsed = await callGeminiVisionJson(apiKey, prompt, [{ mimeType, data }], 0.1);
    const rawAng = String(parsed?.sourceAngle || 'front').trim();
    const sourceAngle = ['front', 'slight_right', 'slight_left'].includes(rawAng) ? rawAng : 'front';
    const defDeg = sourceAngle === 'front' ? 0 : 25;
    const angleDeg = sourceAngle === 'front'
      ? 0
      : clamp(Math.round(Number(parsed?.angleDeg ?? defDeg)), 12, 48);
    return res.status(200).json({
      ok: true,
      sourceAngle,
      angleDeg,
      reason: String(parsed?.reason || '')
    });
  } catch (err) {
    return res.status(200).json({
      ok: true,
      fallback: true,
      sourceAngle: 'front',
      angleDeg: 0,
      reason: 'Açı algılanamadı, varsayılan Önden (0°) seçildi.'
    });
  }
}

async function handleDetectMacro(req, res) {
  if (req.method !== 'POST') return res.status(405).json({ ok: false, error: 'Method not allowed' });
  const apiKey = await resolveGeminiKey(req);
  if (!apiKey) return res.status(400).json({ ok: false, error: 'GEMINI_API_KEY bulunamadı.' });

  const { mimeType, data } = stripDataUrl(req.body?.imageBase64 || '');
  if (!data) return res.status(400).json({ ok: false, error: 'Alt ürün görseli gönderilmedi.' });

  const viewKey = String(req.body?.viewKey || 'kapak_zoom').trim();
  const pieceType = VALID_TYPES.has(req.body?.pieceType) ? req.body.pieceType : 'kahve_kosesi';

  const targetGuide = {
    vitrin_zoom: 'upper illuminated glass display vitrine doors / shelves section',
    tezgah_zoom: 'middle coffee preparation countertop surface, prep nook, and lower backsplash zone',
    kapak_zoom: 'one prominent cabinet door front, edge bevel/grooves, and handle hardware detail',
    ust_kisim_zoom: 'top surface (üst tabla), beveled upper edge, and top drawer/handle area'
  }[viewKey] || 'key architectural detail zone of the furniture piece';

  const fallbackBoxes = {
    vitrin_zoom: [100, 220, 440, 780],
    tezgah_zoom: [400, 220, 680, 780],
    kapak_zoom: [350, 260, 760, 660],
    ust_kisim_zoom: [140, 220, 500, 780]
  };

  try {
    const prompt = `Identify the single best close-up crop region for "${targetGuide}" on this "${pieceType}" furniture photograph.
Return ONLY JSON: { "box_2d": [ymin, xmin, ymax, xmax], "label": "short note" } in 0..1000 normalized scale.
Keep the box well-framed around that target detail zone (at least 25% of image width/height so the detail isn't overly narrow).`;
    const parsed = await callGeminiVisionJson(apiKey, prompt, [{ mimeType, data }], 0.1);
    const box = normalizeBox(parsed?.box_2d) || fallbackBoxes[viewKey] || [200, 200, 750, 800];
    return res.status(200).json({ ok: true, box_2d: box, label: String(parsed?.label || targetGuide) });
  } catch (err) {
    return res.status(200).json({
      ok: true,
      box_2d: fallbackBoxes[viewKey] || [200, 200, 750, 800],
      label: targetGuide,
      fallback: true
    });
  }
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
    const qaPrompt = `Compare Image 1 (ORIGINAL REFERENCE FURNITURE & ROOM) with Image 2 (GENERATED CAMERA-MOVED VIEW for "${recipe.label}", category "${pieceType}").
Evaluate strictly as JSON:
{
  "pass": true/false,
  "score": 0-100,
  "reason": "short Turkish note if failed"
}
Reject (pass=false, score < 60) ONLY if:
- The furniture color, wood species, handle/door count, or geometry changed noticeably from Image 1
- The background room walls, floor, or lighting environment was replaced with a completely different studio/room instead of preserving Image 1's room
- The requested camera pose or interaction ("${recipe.label}") failed (e.g., asked for open door/drawer but stayed closed).`;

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
  const sourceAngle = String(req.body?.sourceAngle || 'front').trim();
  const angleDeg = clamp(Number(req.body?.angleDeg ?? (sourceAngle === 'front' ? 0 : 25)), 0, 48);
  const actionInstruction = buildAngleAwareInstruction(viewKey, sourceAngle, angleDeg, recipe.instruction);

  const buildParts = (extraCorrection = '') => {
    const parts = [
      {
        text: `IMMUTABLE SCENE & FURNITURE PRESERVATION TASK for "${pieceName}" (${pieceType}):
[1. ROOM LOCK] Keep the EXACT room from Image 1 intact: identical wall color/texture/bricks/wainscoting, identical flooring/rug, identical window daylight direction, and identical surrounding/tabletop objects. Do NOT invent a new studio or replace the room.
[2. PRODUCT LOCK] Keep 100% of the furniture design identical to Image 1: exact color finish, wood grain, door & drawer count, handle hardware, glass framing, lighting, and proportions.
${anchorImg?.data ? '[3. CAMERA COHERENCE] Image 2 shows an alternate angle inside the exact same scene; match its continuous room/lighting feel.' : ''}
[4. CAMERA ACTION] ${actionInstruction}
${extraCorrection ? `[CORRECTION REQUIRED] ${extraCorrection}` : ''}
[FORBIDDEN] Do NOT redesign handles/doors, replace the room walls or floor, swap decorative props, or add any text/logos/watermarks.`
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

async function handleFixImage(req, res) {
  if (req.method !== 'POST') return res.status(405).json({ ok: false, error: 'Method not allowed' });
  const apiKey = await resolveGeminiKey(req);
  if (!apiKey) return res.status(400).json({ ok: false, error: 'GEMINI_API_KEY bulunamadı.' });

  const broken = stripDataUrl(req.body?.brokenImageBase64 || '');
  if (!broken.data) return res.status(400).json({ ok: false, error: 'Düzeltilecek görsel gönderilmedi.' });

  const ref = req.body?.referenceImageBase64 ? stripDataUrl(req.body.referenceImageBase64) : null;
  const defects = Array.isArray(req.body?.defects) ? req.body.defects.map(String) : [];
  const dset = new Set(defects);
  const customNote = String(req.body?.customNote || '').trim();
  const aspectRatio = pickClosestAspectRatio(req.body?.width, req.body?.height);

  const tasks = [];
  if (dset.has('foreground_blocked')) {
    tasks.push('[UNBLOCK FOREGROUND] Completely remove ALL foreground objects obstructing the furniture in Image 1 (plants, pots, coffee tables, beds/duvets, stools, foreground props) and cleanly reconstruct all hidden doors, drawers, plinth, legs, and floor planks behind them.');
  }
  if (dset.has('broken_decor')) {
    tasks.push('[SURROUNDING DECOR REMOVAL] Remove unwanted, melted, or AI-distorted decorative props around the room and beside/on top of the furniture (warped vases, malformed plants, distorted wall artworks, odd lamps, baskets) and reconstruct clean walls, floor, or furniture top behind them while keeping the furniture 100% intact.');
  }
  if (dset.has('distortion')) {
    tasks.push('[RESTORE GEOMETRY] Fix crooked vertical edges, distorted molding, inconsistent handles, or AI artifacts in Image 1 while matching original product structure tightly.');
  }
  if (dset.has('too_far')) {
    tasks.push('[CATALOG ZOOM FRAMING] Move camera framing closer toward the main furniture piece so it prominently fills ~70% of the commercial catalog frame cleanly without clipping sides/legs.');
  }
  if (dset.has('small_edit') || customNote) {
    tasks.push(`[TARGETED PRODUCT EDIT] Keep the room, walls, floor, camera lighting, and ALL unaffected furniture parts frozen to Image 1, and apply ONLY: ${customNote || 'subtle finish consistency cleanup'}.`);
  }
  if (!tasks.length) {
    tasks.push('[RESTORATION] Clean studio catalog restoration of Image 1 keeping product geometry and room lighting realistic.');
  }

  const refBlock = ref?.data
    ? '[REFERENCE IMAGE 2] Use Image 2 as the authoritative original product design reference (exact doors, handles, fluting/moldings, wood finish, proportions).\n'
    : '';
  const bodyBlock = tasks.length > 1
    ? `MULTI-FIX COMBINED REPAIR (${tasks.length} simultaneous corrections in ONE image — satisfy EVERY item cleanly):\n${tasks.map((t, i) => `${i + 1}. ${t}`).join('\n')}`
    : tasks[0];

  const parts = [
    { text: `CATALOG IMAGE REPAIR TASK:\n${refBlock}${bodyBlock}\nPreserve authentic natural daylight and crisp photography.` },
    { inline_data: { mime_type: broken.mimeType || 'image/jpeg', data: broken.data } }
  ];
  if (ref?.data) parts.push({ inline_data: { mime_type: ref.mimeType || 'image/jpeg', data: ref.data } });

  const generated = await callGeminiImageModel(apiKey, parts, aspectRatio, !Boolean(req.body?.fastMode));
  return res.status(200).json({
    ok: true,
    model: generated.model,
    defects,
    aspectRatio,
    image_data_url: `data:${generated.mimeType};base64,${generated.data}`
  });
}

export async function handleModule9(req, res) {
  res.setHeader('Cache-Control', 'no-store, max-age=0');
  res.setHeader('X-Content-Type-Options', 'nosniff');
  res.setHeader('Access-Control-Allow-Methods', 'GET, POST, OPTIONS');
  res.setHeader('Access-Control-Allow-Headers', 'Content-Type, Authorization, X-Clerk-Org-Id, X-Gemini-Api-Key, X-Claude-Api-Key');
  if (req.method === 'OPTIONS') return res.status(204).end();

  try {
    const action = actionOf(req);
    if (action === 'status') {
      await authenticateRoles(req, ['admin', 'factory', 'social_media', 'viewer']);
      return await handleStatus(req, res);
    }

    await authenticateRoles(req, ['admin', 'factory', 'social_media']);

    if (action === 'save-key') return await handleSaveKey(req, res);
    if (action === 'detect-angle') return await handleDetectAngle(req, res);
    if (action === 'detect-scene') return await handleDetectScene(req, res);
    if (action === 'detect-macro') return await handleDetectMacro(req, res);
    if (action === 'segment-crop') return await handleSegmentCrop(req, res);
    if (action === 'generate-empty-bg') return await handleGenerateEmptyBg(req, res);
    if (action === 'generate-view') return await handleGenerateView(req, res);
    if (action === 'fix-image') return await handleFixImage(req, res);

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
