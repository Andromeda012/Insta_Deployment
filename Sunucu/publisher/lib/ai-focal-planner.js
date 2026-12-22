// ============================================================================
// GLOBAL KAPAK MOBİLYA — AI VISION KAMERA ODAK & KOMPOZİSYON PLANLAYICI
// ----------------------------------------------------------------------------
// 1'li, 2'li, 3'lü veya çoklu mobilya koleksiyon görsellerini Gemini Vision
// ile analiz ederek mobilya ünitelerinin sınır kutularını, aradaki boşlukları
// (duvar/kemer) ve kamera odak noktasını otomatik belirler:
//   - 3'lü düzen (örn. Bergamo): Ortadaki ürüne odaklanır
//   - 2'li düzen (örn. Marsilya): Ortadaki boşluğa ASLA düşmez, SOLDAN 1. ürüne odaklanır
//   - 1'li düzen (örn. Palermo): Tek ana ürüne odaklanır ve pan geçişlerini ürüne hizalar
//   - 4+ düzen: Merkeze en yakın gerçek mobilya ünitesine odaklanır (asla boşluğa değil)
// ============================================================================

import crypto from 'node:crypto';

export const AI_FOCAL_VERSION = 'ai_focal_v2';
export const AI_FOCAL_CACHE_KEY = 'module2_ai_focal_cache';

const MASTER_W = 3840;
const MASTER_H = 2144;
const BASE_9X16_W = 1206; // 2144 * 9 / 16 = 1206
const PAN_VW_NORM = 1194 / MASTER_W; // zFixed=1.01 viewport normalized width (~0.3109)
const PAN_HALF_W = PAN_VW_NORM / 2;
const PAN_TRACK = 1 - PAN_VW_NORM;

export const PIECE_ROLE_CANONICAL_LABELS = {
  kucuk_kahve_kosesi: 'Küçük Boy Modül',
  orta_kahve_kosesi: 'Orta Boy Modül',
  buyuk_kahve_kosesi: 'Büyük Boy Modül',
  '6_kapili_dolap': '6 Kapılı Dolap',
  '5_kapili_dolap': '5 Kapılı Dolap',
  '4_kapili_dolap': '4 Kapılı Dolap',
  '3_kapili_dolap': '3 Kapılı Dolap',
  moduler_dolap: 'Modüler Dolap',
  yatak_basligi: 'Yatak Başlığı',
  karyola: 'Karyola / Baza',
  komodin: 'Komodin',
  sifonyer: 'Şifonyer',
  makyaj_masasi: 'Makyaj Masası',
  tv_unitesi: 'TV Ünitesi',
  portmanto: 'Portmanto',
  parca: 'Koleksiyon Parçası'
};

export function resolveCanonicalPieceTitle(piece = {}, collectionTitle = '') {
  const rawTitle = String(piece?.title || piece?.name || '').replace(/\s+/g, ' ').trim();
  const colClean = String(collectionTitle || '').replace(/\s+/g, ' ').trim().toLowerCase();
  const role = String(piece?.piece_role || piece?.role_in_collection || '').trim().toLowerCase();
  const slug = String(piece?.slug || '').toLowerCase();

  // Kullanıcı ürüne koleksiyon adından farklı, açık bir parça adı girdiyse (örn. "Orta Boy Modül", "Barcelona 6 Kapılı Gardırop") birebir koru
  if (rawTitle && rawTitle.toLowerCase() !== colClean) {
    return rawTitle.slice(0, 80);
  }
  if (PIECE_ROLE_CANONICAL_LABELS[role]) {
    return PIECE_ROLE_CANONICAL_LABELS[role];
  }
  if (slug.includes('kucuk-kahve-kosesi')) return 'Küçük Boy Modül';
  if (slug.includes('orta-kahve-kosesi')) return 'Orta Boy Modül';
  if (slug.includes('buyuk-kahve-kosesi')) return 'Büyük Boy Modül';
  const doorMatch = slug.match(/(\d+)-kapili-dolap/);
  if (doorMatch) return `${doorMatch[1]} Kapılı Dolap Modülü`;
  return rawTitle || PIECE_ROLE_CANONICAL_LABELS[role] || 'Koleksiyon Modülü';
}

function clamp(v, min, max) {
  const n = Number(v);
  if (!Number.isFinite(n)) return min;
  return Math.max(min, Math.min(max, n));
}

function round3(v) {
  return Math.round(Number(v) * 1000) / 1000;
}

function xToAx(centerXNorm) {
  return clamp((centerXNorm - PAN_HALF_W) / PAN_TRACK, 0, 1);
}

/**
 * Gemini Vision 0..1000 [ymin, xmin, ymax, xmax] veya 0..1 koordinatını normalize eder.
 */
function normalizeRawUnit(raw, idx = 0) {
  if (!raw || typeof raw !== 'object') return null;
  if (raw.present_in_hero === false) return null;
  let y1, x1, y2, x2;
  if (Array.isArray(raw.box_2d) && raw.box_2d.length === 4) {
    const nums = raw.box_2d.map(Number);
    if (nums.some(n => !Number.isFinite(n))) return null;
    const scale = Math.max(...nums) > 1.5 ? 1000 : 1;
    [y1, x1, y2, x2] = nums.map(n => clamp(n / scale, 0, 1));
  } else {
    const rawVals = [raw.x1, raw.y1, raw.x2, raw.y2].map(Number);
    if (rawVals.some(n => !Number.isFinite(n))) return null;
    const scale = Math.max(...rawVals) > 1.5 ? 1000 : 1;
    x1 = clamp(rawVals[0] / scale, 0, 1);
    y1 = clamp(rawVals[1] / scale, 0, 1);
    x2 = clamp(rawVals[2] / scale, 0, 1);
    y2 = clamp(rawVals[3] / scale, 0, 1);
  }
  if (x2 < x1) [x1, x2] = [x2, x1];
  if (y2 < y1) [y1, y2] = [y2, y1];

  const width = x2 - x1;
  const height = y2 - y1;
  // Çok ince yan dekorları veya mikro objeleri ele (duvar dolabı / alçak konsol / komodin korunsun)
  if (width < 0.045 || height < 0.12) return null;
  // Tamamen üst tavan şeridi veya alt zemin çizgisi ise ele
  if (y2 < 0.30 || y1 > 0.85) return null;

  const pIdxNum = raw.piece_index !== null && raw.piece_index !== undefined && raw.piece_index !== ''
    ? Number(raw.piece_index)
    : NaN;

  return {
    index: idx,
    label: String(raw.label || `Modül ${idx + 1}`).trim().slice(0, 80),
    x1: round3(x1),
    y1: round3(y1),
    x2: round3(x2),
    y2: round3(y2),
    cx: round3((x1 + x2) / 2),
    cy: round3((y1 + y2) / 2),
    width: round3(width),
    height: round3(height),
    piece_index: Number.isInteger(pIdxNum) && pIdxNum >= 0 ? pIdxNum : null,
    piece_slug: raw.piece_slug ? String(raw.piece_slug).trim().slice(0, 180) : '',
    piece_role: raw.piece_role ? String(raw.piece_role).trim().slice(0, 64) : '',
    custom_label: Boolean(raw.custom_label),
    present_in_hero: raw.present_in_hero !== false
  };
}

/**
 * Birbirine fiziksel olarak bitişik (arada açık duvar/kemer boşluğu olmayan) üniteleri
 * tek bir birleşik modül olarak birleştirir (örn. Palermo vitrinli tek bütün konsol).
 * Aralarında >= 1.4% net boşluk olan veya farklı explicit parçalara bağlı üniteleri ayrı tutar.
 */
function sanitizeAndMergeUnits(rawUnits = []) {
  const cleaned = [];
  for (let i = 0; i < rawUnits.length; i++) {
    const u = normalizeRawUnit(rawUnits[i], i);
    if (u) cleaned.push(u);
  }
  if (!cleaned.length) return [];

  cleaned.sort((a, b) => a.x1 - b.x1);

  const merged = [];
  for (const u of cleaned) {
    const prev = merged[merged.length - 1];
    if (!prev) {
      merged.push({ ...u });
      continue;
    }
    const distinctBoundPieces =
      (prev.piece_index !== null && u.piece_index !== null && prev.piece_index !== u.piece_index) ||
      (prev.piece_slug && u.piece_slug && prev.piece_slug !== u.piece_slug);
    const horizGap = u.x1 - prev.x2;
    const vertOverlap = Math.min(prev.y2, u.y2) - Math.max(prev.y1, u.y1);
    const minH = Math.min(prev.height, u.height);
    // Aynı dikey bantta, farklı explícit alt ürünlere atanmamış ve yatay boşluk < %1.4 ise bitişik bütün mobilyadır
    if (!distinctBoundPieces && horizGap < 0.014 && vertOverlap > minH * 0.45) {
      const nx1 = Math.min(prev.x1, u.x1);
      const ny1 = Math.min(prev.y1, u.y1);
      const nx2 = Math.max(prev.x2, u.x2);
      const ny2 = Math.max(prev.y2, u.y2);
      prev.x1 = round3(nx1);
      prev.y1 = round3(ny1);
      prev.x2 = round3(nx2);
      prev.y2 = round3(ny2);
      prev.cx = round3((nx1 + nx2) / 2);
      prev.cy = round3((ny1 + ny2) / 2);
      prev.width = round3(nx2 - nx1);
      prev.height = round3(ny2 - ny1);
      if (prev.piece_index === null && u.piece_index !== null) prev.piece_index = u.piece_index;
      if (!prev.piece_slug && u.piece_slug) prev.piece_slug = u.piece_slug;
      if (!prev.piece_role && u.piece_role) prev.piece_role = u.piece_role;
      if (/^mod[üu]l\s*\d+$/i.test(prev.label) && u.label) prev.label = u.label;
    } else {
      merged.push({ ...u });
    }
  }

  return merged
    .sort((a, b) => a.cx - b.cx)
    .map((u, idx) => ({ ...u, index: idx }));
}

function normalizeDetailPoints(rawPoints) {
  if (!Array.isArray(rawPoints)) return [];
  const out = [];
  for (const pt of rawPoints) {
    if (!pt) continue;
    let x, y;
    if (Array.isArray(pt) && pt.length >= 2) {
      // [y, x] Gemini formatı
      const [a, b] = pt.map(Number);
      if (!Number.isFinite(a) || !Number.isFinite(b)) continue;
      const scale = Math.max(a, b) > 1.5 ? 1000 : 1;
      y = clamp(a / scale, 0, 1);
      x = clamp(b / scale, 0, 1);
    } else if (typeof pt === 'object') {
      const rx = Number(pt.x ?? pt.xNorm);
      const ry = Number(pt.y ?? pt.yNorm);
      if (!Number.isFinite(rx) || !Number.isFinite(ry)) continue;
      const scale = Math.max(rx, ry) > 1.5 ? 1000 : 1;
      x = clamp(rx / scale, 0, 1);
      y = clamp(ry / scale, 0, 1);
    } else {
      continue;
    }
    out.push({ x: round3(x), y: round3(y) });
  }
  return out;
}

function sanitizeDetailsList(rawDetails) {
  if (!Array.isArray(rawDetails)) return [];
  const seen = new Set();
  const out = [];
  for (const item of rawDetails) {
    const cleaned = String(item || '')
      .replace(/^[\s•✦▫️\-–—*\d.)]+/, '')
      .replace(/\s+/g, ' ')
      .trim();
    if (cleaned.length < 10 || cleaned.length > 165) continue;
    // Görselden uydurulmuş fiyat, indirim, ölçü (cm/mm) veya link içeren maddeleri ele
    if (/(?:₺|\bTL\b|fiyat|indirim|kampanya|garanti|https?:|#|\b\d+\s*(?:cm|mm|mt)\b)/i.test(cleaned)) continue;
    const key = cleaned.toLocaleLowerCase('tr-TR');
    if (seen.has(key)) continue;
    seen.add(key);
    out.push(cleaned);
    if (out.length >= 5) break;
  }
  return out;
}

function sanitizeVideoCallouts(rawCallouts) {
  if (!Array.isArray(rawCallouts) || rawCallouts.length < 3) return [];
  const out = [];
  for (let i = 0; i < 3; i++) {
    const c = rawCallouts[i];
    if (!c || typeof c !== 'object') return [];
    const title = String(c.title || '').replace(/\s+/g, ' ').trim().toLocaleUpperCase('tr-TR').slice(0, 26);
    const detail = String(c.detail || '').replace(/\s+/g, ' ').trim().slice(0, 40);
    if (title.length < 4 || detail.length < 6) return [];
    if (/(?:₺|\bTL\b|fiyat|indirim|https?:|#|\b\d+\s*(?:cm|mm)\b)/i.test(`${title} ${detail}`)) return [];
    out.push({ title, detail });
  }
  return out;
}

function sanitizeHashtagsList(rawTags) {
  if (!Array.isArray(rawTags)) return [];
  const seen = new Set();
  const out = [];
  for (const raw of rawTags) {
    const base = String(raw || '')
      .trim()
      .replace(/^#+/, '')
      .replace(/[^a-zA-Z0-9çğıöşüÇĞİÖŞÜ]+/g, '')
      .toLocaleLowerCase('tr-TR');
    if (base.length < 3 || base.length > 34) continue;
    const tag = `#${base}`;
    if (seen.has(tag)) continue;
    seen.add(tag);
    out.push(tag);
    if (out.length >= 12) break;
  }
  return out;
}

function sanitizePromoText(rawText) {
  const cleaned = String(rawText || '')
    .replace(/\s+/g, ' ')
    .replace(/#[^\s#]+/g, '')
    .replace(/https?:\/\/\S+/gi, '')
    .trim();
  if (cleaned.length < 30) return '';
  if (/(?:₺|\bTL\b|indirim|kampanya|\b\d+\s*(?:cm|mm|mt)\b)/i.test(cleaned)) {
    return cleaned.replace(/\b\d+\s*(?:cm|mm|mt)\b/gi, '').replace(/\s+/g, ' ').trim().slice(0, 650);
  }
  return cleaned.slice(0, 650);
}

/**
 * Doğrulanmış ünite listesi + isteğe bağlı AI detay noktaları, 3-4 cümlelik tanıtım metni,
 * 4-5 görsel özellik maddesi, video callout etiketleri ve hashtaglerden eksiksiz plan üretir.
 */
export function buildGeometricFocalPlan({
  units: rawUnits = [],
  pieces = [],
  collectionTitle = '',
  detailPoints: rawDetailPoints = [],
  promoText: rawPromoText = '',
  details: rawDetails = [],
  videoCallouts: rawVideoCallouts = [],
  hashtags: rawHashtags = [],
  source = 'fallback_heuristic',
  model = null,
  notes = '',
  pieceCountHint = 0
} = {}) {
  const normalizedPieces = Array.isArray(pieces)
    ? pieces.map((p, idx) => ({
        index: Number.isInteger(Number(p?.index)) ? Number(p.index) : idx,
        slug: String(p?.slug || '').trim(),
        piece_role: String(p?.piece_role || p?.role_in_collection || '').trim(),
        title: resolveCanonicalPieceTitle(p, collectionTitle)
      }))
    : [];

  let units = sanitizeAndMergeUnits(rawUnits);

  // Eğer tespit edilen üniteler varsa eşleşen Modül 7 alt ürünlerini tekil olarak bağla ve kesin resmi parça adıyla etiketle
  if (units.length && normalizedPieces.length) {
    const usedPieceIdx = new Set();
    const normStr = (s) => String(s || '')
      .toLocaleLowerCase('tr-TR')
      .replace(/ı/g, 'i').replace(/ğ/g, 'g').replace(/ü/g, 'u')
      .replace(/ş/g, 's').replace(/ö/g, 'o').replace(/ç/g, 'c')
      .replace(/[^a-z0-9\s]+/g, ' ')
      .replace(/\s+/g, ' ')
      .trim();
    const GENERIC_TOKENS = new Set(['modul', 'unite', 'parca', 'kapak', 'dolap', 'mobilya', 'koleksiyon', 'koleksiyonu', 'sol', 'sag', 'orta', 'ana']);

    units = units.map(u => {
      let matched = null;
      if (u.piece_slug) {
        const bySlug = normalizedPieces.find(pc => pc.slug && pc.slug === u.piece_slug && !usedPieceIdx.has(pc.index));
        if (bySlug) matched = bySlug;
      }
      if (!matched && u.piece_index !== null && normalizedPieces[u.piece_index] && !usedPieceIdx.has(normalizedPieces[u.piece_index].index)) {
        matched = normalizedPieces[u.piece_index];
      }
      if (!matched && u.piece_role) {
        matched = normalizedPieces.find(pc => pc.piece_role === u.piece_role && !usedPieceIdx.has(pc.index)) || null;
      }
      if (!matched) {
        const lblN = normStr(u.label);
        if (lblN) {
          // Önce tam eşleşme, ardından anlamlı (jenerik olmayan) belirleyici kelime eşleşmesi
          matched = normalizedPieces.find(pc => !usedPieceIdx.has(pc.index) && normStr(pc.title) === lblN) || null;
          if (!matched) {
            const lblTokens = lblN.split(' ').filter(t => t.length >= 3 && !GENERIC_TOKENS.has(t));
            if (lblTokens.length) {
              let bestScore = 0;
              for (const pc of normalizedPieces) {
                if (usedPieceIdx.has(pc.index)) continue;
                const pcTokens = normStr(pc.title).split(' ').filter(t => t.length >= 3 && !GENERIC_TOKENS.has(t));
                const overlap = lblTokens.filter(t => pcTokens.includes(t)).length;
                if (overlap > bestScore) {
                  bestScore = overlap;
                  matched = pc;
                }
              }
            }
          }
        }
      }
      if (matched) {
        usedPieceIdx.add(matched.index);
        return {
          ...u,
          piece_index: matched.index,
          piece_slug: matched.slug || u.piece_slug || '',
          piece_role: matched.piece_role || u.piece_role || '',
          label: u.custom_label ? u.label : matched.title,
          present_in_hero: true
        };
      }
      return {
        ...u,
        piece_index: null,
        present_in_hero: true
      };
    });
  }

  // Eğer hiç ünite tespit edilemediyse yalnızca kamera/video odaklı fallback üret (is_fallback: true -> web hotspot olarak sahte kutu basılmaz)
  if (!units.length) {
    const hint = Number(pieceCountHint) || 0;
    if (hint === 1) {
      units = [
        {
          index: 0,
          label: normalizedPieces[0]?.title || 'Ana Ünite',
          piece_index: normalizedPieces[0] ? 0 : null,
          piece_slug: normalizedPieces[0]?.slug || '',
          piece_role: normalizedPieces[0]?.piece_role || '',
          present_in_hero: true,
          is_fallback: true,
          x1: 0.33, y1: 0.24, x2: 0.67, y2: 0.90, cx: 0.50, cy: 0.57, width: 0.34, height: 0.66
        }
      ];
    } else if (hint === 2) {
      units = [
        {
          index: 0,
          label: normalizedPieces[0]?.title || 'Sol Ünite',
          piece_index: normalizedPieces[0] ? 0 : null,
          piece_slug: normalizedPieces[0]?.slug || '',
          piece_role: normalizedPieces[0]?.piece_role || '',
          present_in_hero: true,
          is_fallback: true,
          x1: 0.26, y1: 0.25, x2: 0.46, y2: 0.90, cx: 0.36, cy: 0.575, width: 0.20, height: 0.65
        },
        {
          index: 1,
          label: normalizedPieces[1]?.title || 'Sağ Ünite',
          piece_index: normalizedPieces[1] ? 1 : null,
          piece_slug: normalizedPieces[1]?.slug || '',
          piece_role: normalizedPieces[1]?.piece_role || '',
          present_in_hero: true,
          is_fallback: true,
          x1: 0.54, y1: 0.25, x2: 0.80, y2: 0.90, cx: 0.67, cy: 0.575, width: 0.26, height: 0.65
        }
      ];
    } else {
      units = [
        {
          index: 0,
          label: normalizedPieces[0]?.title || 'Sol Ünite',
          piece_index: normalizedPieces[0] ? 0 : null,
          piece_slug: normalizedPieces[0]?.slug || '',
          piece_role: normalizedPieces[0]?.piece_role || '',
          present_in_hero: true,
          is_fallback: true,
          x1: 0.17, y1: 0.23, x2: 0.38, y2: 0.87, cx: 0.275, cy: 0.55, width: 0.21, height: 0.64
        },
        {
          index: 1,
          label: normalizedPieces[1]?.title || 'Orta Ünite',
          piece_index: normalizedPieces[1] ? 1 : null,
          piece_slug: normalizedPieces[1]?.slug || '',
          piece_role: normalizedPieces[1]?.piece_role || '',
          present_in_hero: true,
          is_fallback: true,
          x1: 0.41, y1: 0.23, x2: 0.59, y2: 0.87, cx: 0.50, cy: 0.55, width: 0.18, height: 0.64
        },
        {
          index: 2,
          label: normalizedPieces[2]?.title || 'Sağ Ünite',
          piece_index: normalizedPieces[2] ? 2 : null,
          piece_slug: normalizedPieces[2]?.slug || '',
          piece_role: normalizedPieces[2]?.piece_role || '',
          present_in_hero: true,
          is_fallback: true,
          x1: 0.62, y1: 0.23, x2: 0.94, y2: 0.87, cx: 0.78, cy: 0.55, width: 0.32, height: 0.64
        }
      ];
    }
  }

  // Üniteler arası boşluk bölgelerini hesapla
  const gapZones = [];
  for (let i = 0; i < units.length - 1; i++) {
    if (units[i + 1].x1 > units[i].x2 + 0.01) {
      gapZones.push({ x1: units[i].x2, x2: units[i + 1].x1 });
    }
  }

  // ── ODAK SEÇİM KURALI (KULLANICI STANDARTI) ────────────────────────────────
  // 1 ünite  -> Tek ana ünite (index 0)
  // 2 ünite  -> SOLDAN 1. ünite (index 0) — ortadaki boşluğa ASLA odaklanmaz!
  // 3 ünite  -> ORTADAKİ ünite (index 1)
  // 4+ ünite -> Merkeze en yakın sol-orta gerçek ünite (asla boşluğa değil)
  let layoutType = 'triple';
  let focusedUnitIndex = 0;
  let focusRule = 'single_hero_unit';

  if (units.length === 1) {
    layoutType = 'single';
    focusedUnitIndex = 0;
    focusRule = 'single_hero_unit';
  } else if (units.length === 2) {
    layoutType = 'double';
    focusedUnitIndex = 0;
    focusRule = 'double_left_unit';
  } else if (units.length === 3) {
    layoutType = 'triple';
    focusedUnitIndex = 1;
    focusRule = 'triple_center_unit';
  } else {
    layoutType = 'multi';
    focusedUnitIndex = Math.floor((units.length - 1) / 2);
    focusRule = 'multi_nearest_center_unit';
  }

  const focusedUnit = units[focusedUnitIndex];
  const focusXNorm = round3(clamp(focusedUnit.cx, 0.16, 0.84));
  const focusYNorm = round3(clamp(focusedUnit.cy, 0.36, 0.66));
  const centerY = round3(clamp(focusedUnit.cy - 0.05, 0.38, 0.56));

  // 3840x2144 master odadan 1206x2144 (9:16) odak dilimi kırpma konumu
  const leftCropPx = Math.round(clamp(focusXNorm * MASTER_W - BASE_9X16_W / 2, 0, MASTER_W - BASE_9X16_W));
  const cropX1Norm = leftCropPx / MASTER_W;
  const cropWidthNorm = BASE_9X16_W / MASTER_W;
  const cropX2Norm = cropX1Norm + cropWidthNorm;

  // ── PAN SINIRLARI (S1 Soldan→Sağa, S2 Sağdan→Sola, S5 Yavaş Soldan→Sağa) ──
  const spanMinX = units[0].x1;
  const spanMaxX = units[units.length - 1].x2;
  const spanW = spanMaxX - spanMinX;
  const leftUnitAx = xToAx(units[0].cx);
  const rightUnitAx = xToAx(units[units.length - 1].cx);

  let pan;
  if (units.length >= 3 && spanW >= 0.62) {
    // 3'lü geniş koleksiyon (Bergamo standardı birebir korunur)
    pan = {
      s1: { ax0: 0.00, ax1: 0.18 },
      s2: { ax0: 1.00, ax1: 0.80 },
      s5: { ax0: 0.14, ax1: 0.72 },
      post01Opening: { ax0: 0.00, ax1: 1.00 }
    };
  } else if (units.length === 2 || (units.length >= 2 && spanW >= 0.42)) {
    // 2'li koleksiyon (Marsilya vb.): S1 sol ürüne, S2 sağ ürüne, S5 soldan sağa tüm üniteler üzerinde
    const s1End = round3(clamp(leftUnitAx - 0.03, 0.18, 0.38));
    const s1Start = round3(clamp(s1End - 0.18, 0.00, 0.20));
    const s2End = round3(clamp(rightUnitAx + 0.01, 0.58, 0.82));
    const s2Start = round3(clamp(s2End + 0.20, 0.78, 1.00));
    const s5Start = round3(clamp(leftUnitAx - 0.12, 0.08, 0.30));
    const s5End = round3(clamp(Math.max(s5Start + 0.50, rightUnitAx + 0.06), 0.64, 0.88));
    pan = {
      s1: { ax0: s1Start, ax1: s1End },
      s2: { ax0: s2Start, ax1: s2End },
      s5: { ax0: s5Start, ax1: s5End },
      post01Opening: { ax0: round3(clamp(s1Start, 0.00, 0.10)), ax1: round3(clamp(s2Start, 0.90, 1.00)) }
    };
  } else {
    // Tekil / kompakt koleksiyon (Palermo vb.): Kamera boş duvarlarda kaybolmadan ürünün iki ucundan merkeze akar
    const uAx = xToAx(focusedUnit.cx);
    const s1End = round3(clamp(uAx - 0.05, 0.22, 0.62));
    const s1Start = round3(clamp(s1End - 0.18, 0.04, 0.48));
    const s2End = round3(clamp(uAx + 0.05, 0.38, 0.78));
    const s2Start = round3(clamp(s2End + 0.20, 0.52, 0.96));
    const s5Start = round3(clamp(uAx - 0.24, 0.08, 0.40));
    const s5End = round3(clamp(uAx + 0.24, 0.60, 0.92));
    pan = {
      s1: { ax0: s1Start, ax1: s1End },
      s2: { ax0: s2Start, ax1: s2End },
      s5: { ax0: s5Start, ax1: s5End },
      post01Opening: { ax0: round3(clamp(uAx - 0.30, 0.04, 0.32)), ax1: round3(clamp(uAx + 0.30, 0.68, 0.96)) }
    };
  }

  // ── SAHNE 4 CALLOUT KOORDİNATLARI (1080x1920 ODAK KARESİ İÇİNDE) ───────────
  const uLeftPx = clamp(((focusedUnit.x1 - cropX1Norm) / cropWidthNorm) * 1080, 110, 420);
  const uRightPx = clamp(((focusedUnit.x2 - cropX1Norm) / cropWidthNorm) * 1080, 660, 970);
  const uTopPx = clamp(focusedUnit.y1 * 1920, 360, 740);
  const uBotPx = clamp(focusedUnit.y2 * 1920, 1340, 1740);
  const uW = Math.max(240, uRightPx - uLeftPx);
  const uH = Math.max(600, uBotPx - uTopPx);

  // AI detay noktaları varsa ve odak ünitesi içindeyse ince ayar yap, yoksa ünite kutusundan güvenli hesapla
  const aiPts = normalizeDetailPoints(rawDetailPoints)
    .map(p => ({
      px: ((p.x - cropX1Norm) / cropWidthNorm) * 1080,
      py: p.y * 1920
    }))
    .filter(p => p.px >= uLeftPx + 20 && p.px <= uRightPx - 20 && p.py >= uTopPx + 30 && p.py <= uBotPx - 30)
    .sort((a, b) => a.py - b.py);

  const pickPoint = (idx, fallbackX, fallbackY, xMin, xMax, yMin, yMax) => {
    const pt = aiPts[idx];
    if (pt && pt.px >= xMin && pt.px <= xMax && pt.py >= yMin && pt.py <= yMax) {
      return { x: Math.round(pt.px), y: Math.round(pt.py) };
    }
    return {
      x: Math.round(clamp(fallbackX, xMin, xMax)),
      y: Math.round(clamp(fallbackY, yMin, yMax))
    };
  };

  // Nokta 0: Üst sağ bölge → sola açılan çizgi ve kutu (box sağ kenarı ~606px)
  const p0 = pickPoint(0, uLeftPx + uW * 0.72, uTopPx + uH * 0.17, 630, 840, 520, 740);
  // Nokta 1: Orta sol bölge → sağa açılan çizgi ve kutu (box sol kenarı 434px)
  const p1 = pickPoint(1, uLeftPx + uW * 0.25, uTopPx + uH * 0.50, 230, 405, 930, 1180);
  // Nokta 2: Alt sağ bölge → sola açılan çizgi ve kutu (box sağ kenarı ~623px)
  const p2 = pickPoint(2, uLeftPx + uW * 0.72, uTopPx + uH * 0.79, 640, 840, 1310, 1560);

  const c0LineY = Math.max(465, p0.y - 72);
  const c1LineY = Math.max(880, p1.y - 65);
  const c2LineY = Math.min(1510, p2.y - 68);

  const callouts = [
    {
      dotX: p0.x, dotY: p0.y,
      elbowX: p0.x - 55, lineY: c0LineY, endX: 78,
      boxX: 58, boxY: c0LineY - 53, boxW: 548, boxH: 104,
      textX: 84, titleY: c0LineY - 15, detailY: c0LineY + 32,
      tDot: 0.45, tLine: 0.70, lineDur: 0.55, tText: 1.05
    },
    {
      dotX: p1.x, dotY: p1.y,
      elbowX: p1.x + 60, lineY: c1LineY, endX: 1002,
      boxX: 434, boxY: c1LineY - 52, boxW: 588, boxH: 104,
      textX: 458, titleY: c1LineY - 14, detailY: c1LineY + 33,
      tDot: 3.05, tLine: 3.30, lineDur: 0.55, tText: 3.65
    },
    {
      dotX: p2.x, dotY: p2.y,
      elbowX: p2.x - 55, lineY: c2LineY, endX: 78,
      boxX: 58, boxY: c2LineY - 52, boxW: 565, boxH: 104,
      textX: 84, titleY: c2LineY - 14, detailY: c2LineY + 33,
      tDot: 5.65, tLine: 5.90, lineDur: 0.55, tText: 6.25
    }
  ];

  const defaultReason = layoutType === 'double'
    ? `2 bağımsız ünite tespit edildi (ortada boşluk). Kamera sol üniteye (x=${focusXNorm}) kilitlendi.`
    : layoutType === 'single'
      ? `Tek bütün ana mobilya ünitesi tespit edildi. Kamera ve pan hareketleri üniteye (x=${focusXNorm}) hizalandı.`
      : layoutType === 'triple'
        ? `3 bağımsız ünite tespit edildi. Kamera merkezdeki 2. üniteye (x=${focusXNorm}) kilitlendi.`
        : `${units.length} ünite tespit edildi. Kamera merkeze en yakın #${focusedUnitIndex + 1} üniteye (x=${focusXNorm}) kilitlendi.`;

  const promoText = sanitizePromoText(rawPromoText);
  const details = sanitizeDetailsList(rawDetails);
  const videoCallouts = sanitizeVideoCallouts(rawVideoCallouts);
  const hashtags = sanitizeHashtagsList(rawHashtags);

  const presentPieceIndices = [...new Set(units.map(u => u.piece_index).filter(i => Number.isInteger(i) && i >= 0))];
  const presentPieceSlugs = [...new Set(units.map(u => u.piece_slug).filter(Boolean))];
  const missingPieceIndices = normalizedPieces
    .filter(pc => !presentPieceIndices.includes(pc.index) && (!pc.slug || !presentPieceSlugs.includes(pc.slug)))
    .map(pc => pc.index);

  return {
    version: AI_FOCAL_VERSION,
    source,
    model,
    layoutType,
    unitCount: units.length,
    units,
    presentPieceIndices,
    presentPieceSlugs,
    missingPieceIndices,
    gapZones,
    focusedUnitIndex,
    focusedUnit,
    focusRule,
    focusXNorm,
    focusYNorm,
    centerY,
    leftCropPx,
    cropNormRange: { x1: round3(cropX1Norm), x2: round3(cropX2Norm) },
    pan,
    callouts,
    promoText,
    details,
    videoCallouts,
    hashtags,
    reason: notes ? `${defaultReason} (${String(notes).slice(0, 160)})` : defaultReason
  };
}

let cachedLiveModels = { fetchedAt: 0, models: [] };

/**
 * Kullanıcının GEMINI_API_KEY hesabında o an aktif olan en güncel Gemini Flash
 * modellerini otomatik keşfeder (model emekli edildiğinde asla 404'e takılmaz).
 */
export async function discoverActiveGeminiFlashModels(apiKey, timeoutMs = 8000) {
  if (cachedLiveModels.models.length && (Date.now() - cachedLiveModels.fetchedAt) < 3600_000) {
    return cachedLiveModels.models;
  }
  try {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), timeoutMs);
    const res = await fetch('https://generativelanguage.googleapis.com/v1beta/models?pageSize=100', {
      method: 'GET',
      headers: { 'x-goog-api-key': apiKey },
      signal: ctrl.signal
    }).finally(() => clearTimeout(timer));
    if (!res.ok) return [];
    const data = await res.json().catch(() => ({}));
    const raw = Array.isArray(data?.models) ? data.models : [];
    const candidates = raw
      .filter(m =>
        Array.isArray(m.supportedGenerationMethods) &&
        m.supportedGenerationMethods.includes('generateContent') &&
        /^models\/gemini-/i.test(String(m.name || '')) &&
        /flash/i.test(String(m.name || '')) &&
        !/(?:tts|audio|image|embedding|live|robotics|computer-use|exp-image|thinking)/i.test(String(m.name || ''))
      )
      .map(m => String(m.name).replace(/^models\//, ''));

    // Yüksek 2D konumlandırma (box_2d) doğruluğu için tam Flash modellerini Lite modellerin önüne al
    const score = name => {
      if (name === 'gemini-2.5-flash') return 1400;
      if (name === 'gemini-flash-latest') return 1320;
      if (name === 'gemini-2.5-flash-lite') return 1180;
      if (name === 'gemini-flash-lite-latest') return 1120;
      const verMatch = name.match(/gemini-(\d+(?:\.\d+)?)/i);
      const ver = verMatch ? parseFloat(verMatch[1]) * 100 : 0;
      const isPreview = /preview|exp/i.test(name) ? -60 : 40;
      const isLite = /lite/i.test(name) ? -25 : 40;
      return ver + isPreview + isLite;
    };
    const sorted = [...new Set(candidates)].sort((a, b) => score(b) - score(a));
    if (sorted.length) {
      cachedLiveModels = { fetchedAt: Date.now(), models: sorted };
    }
    return sorted;
  } catch (_) {
    return [];
  }
}

/**
 * Gemini Vision API ile koleksiyon fotoğrafındaki ana mobilya ünitelerini ve odak noktasını tespit eder.
 */
export async function analyzeHeroWithGeminiVision({
  imageBase64,
  mimeType = 'image/jpeg',
  title = '',
  category = '',
  pieceCountHint = 0,
  pieces = [],
  apiKey = process.env.GEMINI_API_KEY || '',
  model = process.env.GEMINI_VISION_MODEL || '',
  timeoutMs = 22000
} = {}) {
  const key = String(apiKey || '').trim();
  if (!key) throw new Error('GEMINI_API_KEY eksik.');
  if (!imageBase64) throw new Error('imageBase64 zorunludur.');

  const piecesContextLines = Array.isArray(pieces) && pieces.length
    ? pieces.map((p, idx) => {
        const idxNum = Number.isInteger(Number(p?.index)) ? Number(p.index) : idx;
        const cTitle = resolveCanonicalPieceTitle(p, title);
        const roleTxt = PIECE_ROLE_CANONICAL_LABELS[p?.piece_role] || p?.piece_role_label || p?.piece_role || '';
        return `  [${idxNum}] exact_name="${cTitle}" | role="${roleTxt}"${p?.dimensions ? ` | dims="${p.dimensions}"` : ''}`;
      })
    : [];

  const piecesPromptBlock = piecesContextLines.length
    ? [
        'KNOWN SUB-PRODUCTS ENTERED BY THE USER FOR THIS COLLECTION:',
        ...piecesContextLines,
        '- CRITICAL SUB-PRODUCT PRESENCE RULE: NOT ALL sub-products listed above necessarily appear inside THIS main hero photo! For example, a bedroom photo may show ONLY the Wardrobe while the Nightstand/Komodin or Dresser/Şifonyer is NOT in the photo, OR a coffee bar photo may show only 1 or 2 of the modules.',
        '- Detect ONLY the furniture units that are ACTUALLY, CLEARLY VISIBLE inside THIS photo. NEVER invent or hallucinate bounding boxes for sub-products that are NOT visible in this photo.',
        '- STRICT NAMING FIDELITY RULE: When a visible furniture unit corresponds to one of the KNOWN SUB-PRODUCTS above, you MUST return "piece_index": <integer index> AND set "label" to that sub-product\'s EXACT "exact_name" verbatim (e.g. if it says "Orta Boy Modül", write "Orta Boy Modül"; NEVER rename it to something else or lowercase typos like "gardrop").',
        '- If a visible unit does not match any listed sub-product, set "piece_index": null and give it a clean properly-capitalized Turkish furniture name.'
      ]
    : [];

  const prompt = [
    'You are an architectural interior-photography computer-vision & luxury furniture copy analyzer for a Turkish furniture brand.',
    `Collection title: "${title || 'Furniture Collection'}", category: "${category || 'Furniture'}".`,
    'Perform TWO jobs in ONE single JSON output based STRICTLY on what is visibly shown in THIS specific photo:',
    '',
    'JOB 1 — FURNITURE UNIT DETECTION & CAMERA ZOOM POINTS:',
    '- Detect ONLY the main showcased furniture cabinet/wardrobe/coffee-bar/dresser/console UNITS visibly present in this photo.',
    '- STRICT EXCLUSIONS: Do NOT include cafe tables, dining chairs, bar stools, armchairs, sofas, rugs, windows, plants, framed wall art, pendant lamps, or background stone archways.',
    ...piecesPromptBlock,
    '- UNIT COUNTING RULE:',
    '  * Count as SEPARATE units ONLY when there is a visible open physical gap (empty wall, archway, doorway, or open floor space) separating freestanding modules (e.g., 3 freestanding cabinets = 3 units; 2 freestanding cabinets separated by an archway or wall = 2 units).',
    '  * If side vitrine towers and a central counter/cabinet are physically joined flush together with NO gap between them (one continuous connected furniture piece), return ONE single bounding box covering the whole connected unit (layout_type = "single").',
    '- COORDINATE FORMAT: Integer coordinates 0..1000 as [ymin, xmin, ymax, xmax] (0=top/left, 1000=bottom/right). Sort units strictly LEFT to RIGHT by xmin.',
    '- Identify 3 visual zoom/detail points [y, x] (0..1000) strictly INSIDE the TARGET unit (2 units -> LEFT unit index 0; 3 units -> CENTER unit index 1; 1 unit -> single unit index 0): (1) upper detail, (2) middle detail, (3) lower detail.',
    '',
    'JOB 2 — SOULFUL PROMO INTRO, VISUAL FEATURE BULLETS, CALLOUT LABELS & HASHTAGS (TURKISH):',
    '- "promo_text": Write a warm, evocative, lifestyle-focused Turkish introduction (STRICTLY 2 flowing sentences, ~150-290 characters total, NO emojis, NO hashtags, NO dry technical specification listing). Capture the SOUL, emotion, and living atmosphere rather than listing shelves/hinges/measurements. Match the poetic rhythm and warmth of this reference example (adapting naturally to THIS specific collection category & photo — NEVER copy "kahve/Bergamo" unless the product is actually that coffee corner): "Yaşam alanınızda kahve keyfinin en asil halini deneyimlemeye hazır mısınız? Modern çizgileri sıcak aydınlatma detaylarıyla harmanlayan Bergamo Kahve Köşesi Koleksiyonu, titiz işçiliğiyle evinizin en sevilen köşesi olmaya aday." Sentence 1 = inviting lifestyle feeling/question suited to the category; Sentence 2 = blending the visual aura of THIS photo with the exact collection/product title and fine craftsmanship.',
    '- "details": Write 4 or 5 concise, crystal-clear Turkish bullet points describing the distinct visible features unique to THIS exact photo (each 30-115 chars, crisp studio-catalog phrasing such as door grooves/arches, glass vitrine, warm integrated lighting, handle finish, natural wood grain, color harmony). Start each item with a bullet point "• " or clean phrase so they read cleanly as itemized features.',
    '- STRICT HONESTY RULE: NEVER invent numeric dimensions (cm/mm), prices, discounts, warranty, or invisible hardware specs.',
    '- "video_callouts": Write 3 ultra-short Turkish callout pairs matching the 3 detail_points (upper, middle, lower) on the target unit: each {"title":"MAX 24 CHARS UPPERCASE","detail":"max 38 chars concise description"}.',
    '- "hashtags": Generate 8 to 11 relevant Turkish social media hashtags (starting with #, lowercase, no spaces) tailored specifically to THIS furniture design, style, color, and category (do not repeat brand names; brand tags are merged in code).',
    '',
    'Respond ONLY with strict JSON matching this exact schema:',
    '{"layout_type":"single|double|triple|multi","units":[{"piece_index":0,"label":"EXACT sub-product name","box_2d":[ymin,xmin,ymax,xmax]}],"detail_points":[[y1,x1],[y2,x2],[y3,x3]],"promo_text":"2 soulful evocative Turkish sentences","details":["• feature 1","• feature 2","• feature 3","• feature 4","• feature 5"],"video_callouts":[{"title":"UPPER TITLE","detail":"short detail"},{"title":"MIDDLE TITLE","detail":"short detail"},{"title":"LOWER TITLE","detail":"short detail"}],"hashtags":["#tag1","#tag2"],"notes":"1 short Turkish sentence"}'
  ].join('\n');

  const discovered = await discoverActiveGeminiFlashModels(key);
  const candidateModels = [...new Set([
    ...(model ? [model] : []),
    'gemini-2.5-flash',
    'gemini-flash-latest',
    ...discovered,
    'gemini-2.5-flash-lite',
    'gemini-flash-lite-latest'
  ])].slice(0, 5);

  const attemptLogs = [];
  let lastErr = null;
  for (let mIdx = 0; mIdx < candidateModels.length; mIdx++) {
    const activeModel = candidateModels[mIdx];
    // 503/429 geçici yoğunluklarda ilk iki model için 1 kez kısa bekleme ile yeniden dene
    const maxRetries = mIdx < 2 ? 2 : 1;
    for (let attempt = 0; attempt < maxRetries; attempt++) {
      if (attempt > 0) {
        await new Promise(r => setTimeout(r, 1500 * attempt));
      }
      const tStart = Date.now();
      const ctrl = new AbortController();
      const timer = setTimeout(() => ctrl.abort(), timeoutMs);
      try {
        const generationConfig = {
          temperature: 0.25,
          maxOutputTokens: 3000,
          responseMimeType: 'application/json'
        };

        const res = await fetch(`https://generativelanguage.googleapis.com/v1beta/models/${encodeURIComponent(activeModel)}:generateContent`, {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'x-goog-api-key': key
          },
          body: JSON.stringify({
            contents: [{
              parts: [
                { inline_data: { mime_type: mimeType, data: imageBase64 } },
                { text: prompt }
              ]
            }],
            generationConfig
          }),
          signal: ctrl.signal
        });

        if (!res.ok) {
          const errText = await res.text().catch(() => '');
          const msg = `${activeModel} HTTP ${res.status} (${Date.now() - tStart}ms): ${errText.slice(0, 140)}`;
          attemptLogs.push(msg);
          lastErr = new Error(attemptLogs.join(' | '));
          if (res.status === 503 || res.status === 429) continue; // kısa bekleme + yeniden dene
          break; // 404/400 → sonraki modele geç
        }

        const data = await res.json();
        const rawText = (data?.candidates?.[0]?.content?.parts || [])
          .filter(p => !p.thought)
          .map(p => p.text || '')
          .join('\n')
          .trim();

        if (!rawText) {
          const msg = `${activeModel} boş yanıt (${Date.now() - tStart}ms)`;
          attemptLogs.push(msg);
          lastErr = new Error(attemptLogs.join(' | '));
          break;
        }

        const cleanedJson = rawText.replace(/^```(?:json)?\s*/i, '').replace(/\s*```$/i, '').trim();
        const parsed = JSON.parse(cleanedJson);

        return buildGeometricFocalPlan({
          units: Array.isArray(parsed.units) ? parsed.units : [],
          pieces,
          collectionTitle: title,
          detailPoints: Array.isArray(parsed.detail_points) ? parsed.detail_points : [],
          promoText: parsed.promo_text || '',
          details: Array.isArray(parsed.details) ? parsed.details : [],
          videoCallouts: Array.isArray(parsed.video_callouts) ? parsed.video_callouts : [],
          hashtags: Array.isArray(parsed.hashtags) ? parsed.hashtags : [],
          source: 'gemini_vision',
          model: activeModel,
          notes: parsed.notes || '',
          pieceCountHint
        });
      } catch (err) {
        const msg = `${activeModel} err (${Date.now() - tStart}ms): ${err.message}`;
        attemptLogs.push(msg);
        lastErr = new Error(attemptLogs.join(' | '));
      } finally {
        clearTimeout(timer);
      }
    }
  }

  throw lastErr || new Error(`Aktif Gemini Vision modeli bulunamadı (${attemptLogs.join(' | ')})`);
}

/**
 * Hero görselinden kısa kararlı önbellek anahtarı (SHA-256) üretir.
 */
export function computeHeroFocalHash(bufferOrUrl) {
  const input = Buffer.isBuffer(bufferOrUrl) ? bufferOrUrl : String(bufferOrUrl || '');
  return crypto.createHash('sha256').update(AI_FOCAL_VERSION).update(':').update(input).digest('hex').slice(0, 20);
}

/**
 * ERP Vercel Vision Köprüsü (/api/module2?action=ai-focal-plan) üzerinden analiz ister.
 * DigitalOcean veya yerel worker'da GEMINI_API_KEY tanımlı değilse otomatik devreye girer.
 */
export async function analyzeHeroViaVercelBridge({
  imageBase64,
  imageUrl = '',
  mimeType = 'image/jpeg',
  title = '',
  category = '',
  pieceCountHint = 0,
  pieces = [],
  bridgeUrl = process.env.ERP_AI_FOCAL_BRIDGE_URL || 'https://erp.globalkapakmobilya.com/api/module2?action=ai-focal-plan',
  cronSecret = process.env.CRON_SECRET || process.env.RENDER_WORKER_KEY || '',
  timeoutMs = 45000
} = {}) {
  const secret = String(cronSecret || '').trim();
  if (!secret) throw new Error('CRON_SECRET/RENDER_WORKER_KEY eksik; Vercel Vision köprüsü çağrılamadı.');

  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    const res = await fetch(bridgeUrl, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'x-cron-secret': secret,
        Authorization: `Bearer ${secret}`
      },
      body: JSON.stringify({
        image_base64: imageBase64 || undefined,
        image_url: imageUrl || undefined,
        mime_type: mimeType,
        title,
        category,
        piece_count_hint: pieceCountHint,
        pieces: Array.isArray(pieces) ? pieces : []
      }),
      signal: ctrl.signal
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || !data?.ok || !data?.focal_plan) {
      throw new Error(data?.error || `Vercel Vision Köprüsü HTTP ${res.status}`);
    }
    return { ...data.focal_plan, source: data.focal_plan.source === 'gemini_vision' ? 'vercel_bridge' : data.focal_plan.source };
  } finally {
    clearTimeout(timer);
  }
}

export default {
  AI_FOCAL_VERSION,
  AI_FOCAL_CACHE_KEY,
  PIECE_ROLE_CANONICAL_LABELS,
  resolveCanonicalPieceTitle,
  buildGeometricFocalPlan,
  analyzeHeroWithGeminiVision,
  analyzeHeroViaVercelBridge,
  computeHeroFocalHash
};
