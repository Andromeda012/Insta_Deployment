// ============================================================================
// GLOBAL KAPAK MOBİLYA — CLERK ORGANIZATION, SEAT LIMIT & NATIVE RBAC YÖNETİMİ
// Admin (org:admin) üzerinden canlı Clerk Backend API işlemlerini yürütür:
// - Koltuk limiti (max_allowed_memberships) görüntüleme & artırma (20 koltuğa kadar)
// - Özel Clerk Organizasyon Rolleri & İzinleri (org:factory, org:sales, org:social_media, org:viewer)
// - Yeni personel hesabı oluşturma veya e-posta ile organizasyona davet etme
// - Mevcut personelin Clerk Org Role + public_metadata.department + Supabase senkronu
// ============================================================================

import {
  authenticateRoles,
  DEPARTMENT_DEFINITIONS,
  GLOBAL_KAPAK_ORG_ID,
  invalidateClerkUserCache,
  normalizeDepartment,
  syncErpUserToSupabase
} from './auth.js';

const CLERK_API_BASE = 'https://api.clerk.com/v1';

export const CLERK_CUSTOM_PERMISSIONS = [
  { key: 'org:website:manage', name: 'Web Sitesi Yönetimi', description: 'Vitrin içerikleri, CMS ayarları ve medya kontrolü (Modül 1)' },
  { key: 'org:social:manage', name: 'Sosyal Medya Botları', description: 'Instagram, Facebook, TikTok ve YouTube otomasyonu (Modül 2)' },
  { key: 'org:crm:manage', name: 'CRM & Satış Teklifleri', description: 'Müşteri adayları, teklif fiyatlama ve sipariş dönüşümü (Modül 3)' },
  { key: 'org:production:manage', name: 'Üretim & Fabrika MRP', description: 'İş emirleri, CNC/imalat akışı ve fabrika planlama (Modül 4)' },
  { key: 'org:operations:manage', name: 'Altyapı & Sistem Sağlığı', description: 'Clerk, R2, Supabase, Sentry ve PostHog izleme (Modül 5)' },
  { key: 'org:analytics:manage', name: 'Analitik & Finans Raporları', description: 'Gelir, gider, trafik ve dönüşüm raporları (Modül 6)' },
  { key: 'org:products:manage', name: 'Ürün, Stok & Katalog', description: 'Ürün ekleme, koleksiyonlar, açılı görseller ve stok (Modül 7)' },
  { key: 'org:studio:manage', name: '3D & Sunum Stüdyosu', description: '3D teknik çizim ve görsel üretim stüdyosu (Modül 8)' },
  { key: 'org:catalog:manage', name: 'Katalog Görsel Fabrikası', description: 'Blender, ComfyUI ve PDF katalog üretim hattı (Modül 9)' }
];

export const CLERK_ROLE_BLUEPRINTS = [
  {
    department: 'admin',
    key: 'org:admin',
    name: 'Sistem & Kurum Yöneticisi',
    description: 'Tüm ERP modülleri, kullanıcı yetkileri ve kurumsal ayarlar üzerinde tam yetki.',
    system: true,
    permissionKeys: [
      'org:website:manage',
      'org:social:manage',
      'org:crm:manage',
      'org:production:manage',
      'org:operations:manage',
      'org:analytics:manage',
      'org:products:manage',
      'org:studio:manage',
      'org:catalog:manage'
    ]
  },
  {
    department: 'factory',
    key: 'org:factory',
    name: 'Fabrika & Üretim (MRP)',
    description: 'Üretim iş emirleri, stok/katalog, 3D çizim ve katalog üretim hattı erişimi.',
    system: false,
    permissionKeys: ['org:production:manage', 'org:products:manage', 'org:studio:manage', 'org:catalog:manage']
  },
  {
    department: 'sales',
    key: 'org:sales',
    name: 'CRM, Satış & Teklif',
    description: 'CRM müşteri talepleri, fiyat teklifi ve ürün kataloğu erişimi.',
    system: false,
    permissionKeys: ['org:crm:manage', 'org:products:manage']
  },
  {
    department: 'social_media',
    key: 'org:social_media',
    name: 'Sosyal Medya & İçerik',
    description: 'Web sitesi içeriği, 4 sosyal medya botu, 3D stüdyo ve katalog görselleri erişimi.',
    system: false,
    permissionKeys: ['org:social:manage', 'org:website:manage', 'org:studio:manage', 'org:catalog:manage']
  },
  {
    department: 'viewer',
    key: 'org:viewer',
    name: 'Salt Okunur Denetçi (Viewer)',
    description: 'Tüm modülleri ve raporları yalnızca salt okunur (GET) görüntüleyebilir.',
    system: false,
    permissionKeys: []
  }
];

function getClerkSecretKey() {
  return String(process.env.CLERK_SECRET_KEY || '').trim();
}

function resolveOrgId() {
  return String(process.env.CLERK_ORG_ID || GLOBAL_KAPAK_ORG_ID || 'org_3MQEn3zykDenqO7WuKDpWfKDInY').trim();
}

async function clerkBapiFetch(path, { method = 'GET', body = undefined } = {}) {
  const secret = getClerkSecretKey();
  if (!secret) {
    return {
      ok: false,
      status: 503,
      data: { errors: [{ message: 'Sunucu CLERK_SECRET_KEY ortam değişkeni tanımlı değil.' }] }
    };
  }
  const res = await fetch(`${CLERK_API_BASE}${path}`, {
    method,
    headers: {
      Authorization: `Bearer ${secret}`,
      ...(body !== undefined ? { 'Content-Type': 'application/json' } : {})
    },
    ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
    signal: AbortSignal.timeout(12000)
  });
  const text = await res.text().catch(() => '');
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = text; }
  return { ok: res.ok, status: res.status, data };
}

function extractClerkError(res, fallback = 'Clerk API işlemi tamamlanamadı.') {
  const d = res?.data;
  if (Array.isArray(d?.errors) && d.errors.length > 0) {
    const first = d.errors[0];
    return String(first.long_message || first.message || first.code || fallback);
  }
  if (typeof d?.error === 'string' && d.error) return d.error;
  return fallback;
}

function pickBlueprintByDepartment(dept) {
  const norm = normalizeDepartment(dept);
  return CLERK_ROLE_BLUEPRINTS.find(r => r.department === norm) || CLERK_ROLE_BLUEPRINTS[4];
}

function pickUserEmail(u) {
  const arr = Array.isArray(u?.email_addresses) ? u.email_addresses : [];
  const primary = arr.find(e => e.id === u?.primary_email_address_id) || arr[0];
  return String(primary?.email_address || '').trim();
}

function pickUserPhone(u) {
  const arr = Array.isArray(u?.phone_numbers) ? u.phone_numbers : [];
  const primary = arr.find(p => p.id === u?.primary_phone_number_id) || arr[0];
  return String(primary?.phone_number || '').trim();
}

async function listPaginated(pathBase) {
  const res = await clerkBapiFetch(pathBase);
  if (!res.ok) return { ok: false, data: [], total_count: 0, error: extractClerkError(res) };
  if (Array.isArray(res.data)) return { ok: true, data: res.data, total_count: res.data.length };
  const list = Array.isArray(res.data?.data) ? res.data.data : [];
  return { ok: true, data: list, total_count: Number(res.data?.total_count ?? list.length) };
}

async function ensureNativeRolesAndSeatCapacity(orgId, targetSeatLimit = 20) {
  const log = [];

  // 1. Organizasyonun koltuk limitini (max_allowed_memberships) güncelle
  const orgGet = await clerkBapiFetch(`/organizations/${encodeURIComponent(orgId)}`);
  if (!orgGet.ok) {
    throw new Error(extractClerkError(orgGet, 'Clerk organizasyonu okunamadı.'));
  }

  let currentOrg = orgGet.data;
  const currentCap = Number(currentOrg.max_allowed_memberships ?? 5);
  const desiredCap = Math.max(5, Math.min(500, Number(targetSeatLimit) || 20));
  if (currentCap < desiredCap) {
    const patchOrg = await clerkBapiFetch(`/organizations/${encodeURIComponent(orgId)}`, {
      method: 'PATCH',
      body: { max_allowed_memberships: desiredCap }
    });
    if (patchOrg.ok) {
      currentOrg = patchOrg.data;
      log.push(`Organizasyon koltuk limiti ${currentCap} → ${desiredCap} olarak yükseltildi.`);
    } else {
      log.push(`Koltuk limiti yükseltilemedi: ${extractClerkError(patchOrg)}`);
    }
  }

  // 2. Özel Clerk izinlerini (organization_permissions) oluştur/eşle
  const existingPermsRes = await listPaginated('/organization_permissions?limit=100');
  const permByKey = new Map();
  for (const p of existingPermsRes.data) {
    if (p?.key && p?.id) permByKey.set(p.key, p);
  }

  for (const spec of CLERK_CUSTOM_PERMISSIONS) {
    if (!permByKey.has(spec.key)) {
      const created = await clerkBapiFetch('/organization_permissions', {
        method: 'POST',
        body: {
          name: spec.name,
          key: spec.key,
          description: spec.description
        }
      });
      if (created.ok && created.data?.id) {
        permByKey.set(spec.key, created.data);
        log.push(`İzin oluşturuldu: ${spec.key}`);
      } else {
        log.push(`İzin atlandı (${spec.key}): ${extractClerkError(created)}`);
      }
    }
  }

  // 3. Özel Clerk organizasyon rollerini oluştur (org:factory, org:sales, org:social_media, org:viewer)
  const existingRolesRes = await listPaginated('/organization_roles?limit=100');
  const roleByKey = new Map();
  for (const r of existingRolesRes.data) {
    if (r?.key) roleByKey.set(r.key, r);
  }

  for (const bp of CLERK_ROLE_BLUEPRINTS) {
    if (bp.system) continue;
    const permIds = bp.permissionKeys.map(k => permByKey.get(k)?.id).filter(Boolean);
    if (!roleByKey.has(bp.key)) {
      const createdRole = await clerkBapiFetch('/organization_roles', {
        method: 'POST',
        body: {
          name: bp.name,
          key: bp.key,
          description: bp.description,
          permissions: permIds,
          include_in_initial_role_set: true
        }
      });
      if (createdRole.ok && createdRole.data?.key) {
        roleByKey.set(bp.key, createdRole.data);
        log.push(`Clerk Rolü oluşturuldu: ${bp.key} (${bp.name})`);
      } else {
        log.push(`Clerk Rolü oluşturulamadı (${bp.key}): ${extractClerkError(createdRole)}`);
      }
    } else {
      // Mevcut rolde eksik özel izin varsa bağla
      const roleObj = roleByKey.get(bp.key);
      const existingPermIds = new Set((roleObj.permissions || []).map(p => p.id || p));
      for (const pid of permIds) {
        if (!existingPermIds.has(pid) && roleObj.id) {
          await clerkBapiFetch(`/organization_roles/${encodeURIComponent(roleObj.id)}/permissions/${encodeURIComponent(pid)}`, {
            method: 'POST'
          }).catch(() => null);
        }
      }
    }
  }

  // 4. Role set içinde yeni rollerin bulunduğundan emin ol (varsa eksik olanları ekle)
  const roleSetsRes = await listPaginated('/role_sets?limit=20');
  const defaultSet = roleSetsRes.data.find(rs => rs.key === 'role_set:default' || rs.type === 'initial') || roleSetsRes.data[0];
  if (defaultSet?.id) {
    const setRoleKeys = new Set((defaultSet.roles || []).map(r => r.key));
    for (const bp of CLERK_ROLE_BLUEPRINTS) {
      if (!bp.system && roleByKey.has(bp.key) && !setRoleKeys.has(bp.key)) {
        const addRes = await clerkBapiFetch(`/role_sets/${encodeURIComponent(defaultSet.id)}/roles`, {
          method: 'POST',
          body: { role_keys: [bp.key] }
        }).catch(() => null);
        if (addRes?.ok) log.push(`${bp.key} role_set:default kümesine eklendi.`);
      }
    }
  }

  // 5. Mevcut organizasyon üyelerini gerçek Clerk Organizasyon Rollerine (ve eşlenik metadata'ya) yükselt
  const memsRes = await listPaginated(`/organizations/${encodeURIComponent(orgId)}/memberships?limit=100`);
  const usersRes = await listPaginated(`/users?organization_id=${encodeURIComponent(orgId)}&limit=100`);
  const userById = new Map((usersRes.data || []).map(u => [u.id, u]));

  let syncedMembers = 0;
  for (const m of memsRes.data) {
    const uid = m?.public_user_data?.user_id;
    if (!uid) continue;
    const u = userById.get(uid) || {};
    const dept =
      normalizeDepartment('', m.role) ||
      normalizeDepartment(m.public_metadata?.department || u.public_metadata?.department, m.role) ||
      normalizeDepartment(m?.public_user_data?.username, m.role) ||
      'viewer';

    const bp = pickBlueprintByDepartment(dept);
    const desiredClerkRole = (bp.system || roleByKey.has(bp.key)) ? bp.key : (dept === 'admin' ? 'org:admin' : 'org:member');

    let membershipPatched = false;
    if (m.role !== desiredClerkRole || m.public_metadata?.department !== dept) {
      const mPatch = await clerkBapiFetch(
        `/organizations/${encodeURIComponent(orgId)}/memberships/${encodeURIComponent(uid)}`,
        {
          method: 'PATCH',
          body: {
            role: desiredClerkRole,
            public_metadata: { ...(m.public_metadata || {}), department: dept }
          }
        }
      );
      if (mPatch.ok) {
        membershipPatched = true;
      } else if (desiredClerkRole !== 'org:admin' && desiredClerkRole !== 'org:member') {
        // Fallback: metadata güncelle
        await clerkBapiFetch(
          `/organizations/${encodeURIComponent(orgId)}/memberships/${encodeURIComponent(uid)}`,
          {
            method: 'PATCH',
            body: {
              role: 'org:member',
              public_metadata: { ...(m.public_metadata || {}), department: dept }
            }
          }
        );
      }
    }

    if (u?.id && (u.public_metadata?.department !== dept || u.public_metadata?.role !== (dept === 'admin' ? 'admin' : 'staff'))) {
      await clerkBapiFetch(`/users/${encodeURIComponent(uid)}`, {
        method: 'PATCH',
        body: {
          public_metadata: {
            ...(u.public_metadata || {}),
            department: dept,
            role: dept === 'admin' ? 'admin' : 'staff'
          }
        }
      });
    }

    invalidateClerkUserCache(uid);
    await syncErpUserToSupabase({
      clerk_user_id: uid,
      email: pickUserEmail(u),
      username: u.username || m?.public_user_data?.username || '',
      full_name: [u.first_name, u.last_name].filter(Boolean).join(' ').trim() || u.username || uid,
      avatar_url: u.image_url || m?.public_user_data?.image_url || '',
      org_id: orgId,
      org_slug: currentOrg.slug,
      org_role: membershipPatched ? desiredClerkRole : m.role,
      department: dept,
      public_metadata: { ...(u.public_metadata || {}), department: dept },
      is_active: true
    }).catch(() => {});

    syncedMembers++;
  }

  return { org: currentOrg, rolesCount: roleByKey.size, permissionsCount: permByKey.size, syncedMembers, log };
}

async function buildOrganizationSnapshot(orgId, { autoHealSeat = true } = {}) {
  let orgRes = await clerkBapiFetch(`/organizations/${encodeURIComponent(orgId)}`);
  if (!orgRes.ok) {
    throw new Error(extractClerkError(orgRes, 'Clerk organizasyon bilgisi alınamadı.'));
  }

  // Instance kotası 20'ye açılmış fakat mevcut organizasyon hala 5'te kaldıysa sessizce 20'ye hizala
  if (autoHealSeat && Number(orgRes.data?.max_allowed_memberships ?? 0) === 5) {
    const heal = await clerkBapiFetch(`/organizations/${encodeURIComponent(orgId)}`, {
      method: 'PATCH',
      body: { max_allowed_memberships: 20 }
    }).catch(() => null);
    if (heal?.ok && heal.data) {
      orgRes = heal;
    }
  }

  const org = orgRes.data;
  const [memsRes, invsRes, usersRes, rolesRes, permsRes] = await Promise.all([
    listPaginated(`/organizations/${encodeURIComponent(orgId)}/memberships?limit=100`),
    listPaginated(`/organizations/${encodeURIComponent(orgId)}/invitations?status=pending&limit=50`),
    listPaginated(`/users?organization_id=${encodeURIComponent(orgId)}&limit=100`),
    listPaginated('/organization_roles?limit=100'),
    listPaginated('/organization_permissions?limit=100')
  ]);

  const userById = new Map((usersRes.data || []).map(u => [u.id, u]));
  const members = (memsRes.data || []).map(m => {
    const uid = m?.public_user_data?.user_id || '';
    const u = userById.get(uid) || {};
    const resolvedDept =
      normalizeDepartment('', m.role) ||
      normalizeDepartment(m.public_metadata?.department || u.public_metadata?.department, m.role) ||
      'viewer';
    const fullName = [u.first_name ?? m?.public_user_data?.first_name, u.last_name ?? m?.public_user_data?.last_name]
      .filter(Boolean)
      .join(' ')
      .trim() || u.username || m?.public_user_data?.username || uid;

    return {
      membership_id: m.id,
      user_id: uid,
      username: u.username || m?.public_user_data?.username || '',
      full_name: fullName,
      first_name: u.first_name || '',
      last_name: u.last_name || '',
      email: pickUserEmail(u) || (String(m?.public_user_data?.identifier || '').includes('@') ? m.public_user_data.identifier : ''),
      phone: pickUserPhone(u),
      avatar_url: u.image_url || m?.public_user_data?.image_url || '',
      org_role: m.role || 'org:member',
      org_role_name: m.role_name || m.role || 'Member',
      permissions: Array.isArray(m.permissions) ? m.permissions : [],
      department: resolvedDept,
      department_label: DEPARTMENT_DEFINITIONS[resolvedDept]?.label || resolvedDept,
      metadata_department: m.public_metadata?.department || u.public_metadata?.department || '',
      last_sign_in_at: u.last_sign_in_at || null,
      last_active_at: u.last_active_at || null,
      created_at: m.created_at || u.created_at || null,
      banned: Boolean(u.banned)
    };
  });

  const existingRoleKeys = new Set((rolesRes.data || []).map(r => r.key));
  const customRolesReady = ['org:factory', 'org:sales', 'org:social_media', 'org:viewer'].every(k => existingRoleKeys.has(k));

  return {
    ok: true,
    organization: {
      id: org.id,
      name: org.name,
      slug: org.slug,
      members_count: Number(org.members_count ?? members.length),
      max_allowed_memberships: Number(org.max_allowed_memberships ?? 5),
      pending_invitations_count: Number(org.pending_invitations_count ?? invsRes.data.length),
      created_at: org.created_at
    },
    rbac: {
      custom_roles_ready: customRolesReady,
      roles: rolesRes.data || [],
      permissions: permsRes.data || []
    },
    members,
    invitations: (invsRes.data || []).map(inv => ({
      id: inv.id,
      email_address: inv.email_address,
      role: inv.role,
      department: normalizeDepartment(inv.public_metadata?.department, inv.role) || 'viewer',
      status: inv.status,
      created_at: inv.created_at,
      expires_at: inv.expires_at
    })),
    departments: DEPARTMENT_DEFINITIONS
  };
}

export async function handleClerkOrgAdmin(req, res) {
  res.setHeader('Access-Control-Allow-Origin', '*');
  res.setHeader('Access-Control-Allow-Headers', 'Content-Type, Authorization, X-Clerk-Org-Id');
  res.setHeader('Access-Control-Allow-Methods', 'GET, POST, PATCH, DELETE, OPTIONS');
  res.setHeader('Cache-Control', 'no-store, max-age=0');
  if (req.method === 'OPTIONS') return res.status(204).end();

  const ctx = await authenticateRoles(req, ['admin']);
  if (ctx.department !== 'admin' && ctx.orgRole !== 'org:admin') {
    return res.status(403).json({
      ok: false,
      code: 'ADMIN_REQUIRED',
      error: 'Organizasyon üyelikleri ve Clerk rolleri yalnızca Sistem Yöneticisi (Admin) tarafından yönetilebilir.'
    });
  }

  if (!getClerkSecretKey()) {
    return res.status(503).json({
      ok: false,
      code: 'CLERK_SECRET_MISSING',
      error: 'Sunucuda CLERK_SECRET_KEY tanımlı değil; Clerk yönetim API çağrısı yapılamıyor.'
    });
  }

  const orgId = resolveOrgId();
  const body = req.body && typeof req.body === 'object' ? req.body : {};
  const op = String(req.query?.op || body.op || '').trim().toLowerCase();

  try {
    if (req.method === 'GET' && (!op || op === 'snapshot')) {
      const snap = await buildOrganizationSnapshot(orgId, { autoHealSeat: true });
      return res.status(200).json(snap);
    }

    if (op === 'bootstrap-rbac') {
      const targetSeat = Number(body.max_allowed_memberships || 20) || 20;
      const syncResult = await ensureNativeRolesAndSeatCapacity(orgId, targetSeat);
      const snap = await buildOrganizationSnapshot(orgId, { autoHealSeat: false });
      return res.status(200).json({ ...snap, sync: syncResult });
    }

    if (op === 'update-seat-limit') {
      const nextLimit = Number(body.max_allowed_memberships ?? body.seat_limit);
      if (!Number.isInteger(nextLimit) || nextLimit < 1 || nextLimit > 500) {
        return res.status(400).json({ ok: false, error: 'Koltuk limiti 1 ile 500 arasında bir tam sayı olmalıdır.' });
      }
      const patchRes = await clerkBapiFetch(`/organizations/${encodeURIComponent(orgId)}`, {
        method: 'PATCH',
        body: { max_allowed_memberships: nextLimit }
      });
      if (!patchRes.ok) {
        const rawErr = extractClerkError(patchRes, 'Koltuk limiti güncellenemedi.');
        const isPlanErr = JSON.stringify(patchRes.data || {}).includes('unsupported_subscription_plan_features');
        return res.status(patchRes.status || 400).json({
          ok: false,
          code: isPlanErr ? 'PLAN_LIMIT_REACHED' : 'CLERK_ERROR',
          error: isPlanErr
            ? `Mevcut Clerk abonelik planı ${nextLimit} üyeyi desteklemiyor (şu anki plan sınırı en fazla 20 koltuktur; üzeri için Clerk Pro gerekir).`
            : rawErr
        });
      }
      const snap = await buildOrganizationSnapshot(orgId, { autoHealSeat: false });
      return res.status(200).json({ ...snap, message: `Koltuk kapasitesi ${nextLimit} olarak güncellendi.` });
    }

    if (op === 'create-member' || op === 'invite-member') {
      const mode = String(body.mode || (op === 'invite-member' ? 'invite' : 'direct')).toLowerCase();
      const dept = normalizeDepartment(body.department || 'viewer') || 'viewer';
      const bp = pickBlueprintByDepartment(dept);

      // Organizasyon koltuk doluluğu ve özel rol hazırlığı kontrolü
      const rolesList = await listPaginated('/organization_roles?limit=100');
      const roleSet = new Set((rolesList.data || []).map(r => r.key));
      const targetClerkRole = (bp.system || roleSet.has(bp.key)) ? bp.key : (dept === 'admin' ? 'org:admin' : 'org:member');

      if (mode === 'invite') {
        const email = String(body.email || body.email_address || '').trim();
        if (!email || !email.includes('@')) {
          return res.status(400).json({ ok: false, error: 'Davet göndermek için geçerli bir e-posta adresi girin.' });
        }
        const invRes = await clerkBapiFetch(`/organizations/${encodeURIComponent(orgId)}/invitations`, {
          method: 'POST',
          body: {
            email_address: email,
            inviter_user_id: ctx.clerk_user_id,
            role: targetClerkRole,
            redirect_url: 'https://erp.globalkapakmobilya.com',
            public_metadata: { department: dept }
          }
        });
        if (!invRes.ok) {
          return res.status(invRes.status || 400).json({ ok: false, error: extractClerkError(invRes, 'Davetiye gönderilemedi.') });
        }
        const snap = await buildOrganizationSnapshot(orgId, { autoHealSeat: false });
        return res.status(201).json({ ...snap, invitation: invRes.data, message: `${email} adresine Clerk organizasyon daveti gönderildi.` });
      }

      // Direct member creation: first create user, then attach to organization
      const firstName = String(body.first_name || '').trim();
      const lastName = String(body.last_name || '').trim();
      const username = String(body.username || '').trim().toLowerCase().replace(/[^a-z0-9._-]/g, '');
      const email = String(body.email || body.email_address || '').trim();
      const phone = String(body.phone || body.phone_number || '').trim();
      const password = String(body.password || '').trim();

      if (!username && !email) {
        return res.status(400).json({ ok: false, error: 'Personel oluşturmak için en az kullanıcı adı veya e-posta girilmelidir.' });
      }
      if (password && password.length < 8) {
        return res.status(400).json({ ok: false, error: 'Şifre en az 8 karakter olmalıdır (boş bırakılırsa şifresiz oluşturulur).' });
      }

      const createPayload = {
        ...(firstName ? { first_name: firstName } : {}),
        ...(lastName ? { last_name: lastName } : {}),
        ...(username ? { username } : {}),
        ...(email ? { email_address: [email] } : {}),
        ...(phone ? { phone_number: [phone] } : {}),
        ...(password ? { password } : { skip_password_requirement: true }),
        skip_user_requirement: true,
        create_organization_enabled: false,
        public_metadata: {
          department: dept,
          role: dept === 'admin' ? 'admin' : 'staff'
        }
      };

      const userCreate = await clerkBapiFetch('/users', { method: 'POST', body: createPayload });
      if (!userCreate.ok || !userCreate.data?.id) {
        return res.status(userCreate.status || 400).json({ ok: false, error: extractClerkError(userCreate, 'Clerk kullanıcısı oluşturulamadı.') });
      }

      const newUser = userCreate.data;
      const addMem = await clerkBapiFetch(`/organizations/${encodeURIComponent(orgId)}/memberships`, {
        method: 'POST',
        body: {
          user_id: newUser.id,
          role: targetClerkRole
        }
      });

      if (!addMem.ok) {
        // Kullanıcı açıldı fakat org koltuğu dolduysa/reddedildiyse temiz hata döndür (ve boş yetim hesabı temizle)
        await clerkBapiFetch(`/users/${encodeURIComponent(newUser.id)}`, { method: 'DELETE' }).catch(() => null);
        return res.status(addMem.status || 400).json({ ok: false, error: extractClerkError(addMem, 'Personel organizasyona eklenemedi (koltuk limiti dolu olabilir).') });
      }

      await clerkBapiFetch(
        `/organizations/${encodeURIComponent(orgId)}/memberships/${encodeURIComponent(newUser.id)}`,
        {
          method: 'PATCH',
          body: {
            role: targetClerkRole,
            public_metadata: { department: dept }
          }
        }
      ).catch(() => null);

      await syncErpUserToSupabase({
        clerk_user_id: newUser.id,
        email: pickUserEmail(newUser) || email,
        username: newUser.username || username,
        full_name: [firstName, lastName].filter(Boolean).join(' ').trim() || username || email,
        avatar_url: newUser.image_url || '',
        org_id: orgId,
        org_role: targetClerkRole,
        department: dept,
        public_metadata: newUser.public_metadata || { department: dept },
        is_active: true
      }).catch(() => {});

      const snap = await buildOrganizationSnapshot(orgId, { autoHealSeat: false });
      return res.status(201).json({
        ...snap,
        message: `${[firstName, lastName].filter(Boolean).join(' ') || username || email} (${targetClerkRole}) organizasyona eklendi.`
      });
    }

    if (op === 'update-member-role') {
      const targetUserId = String(body.user_id || '').trim();
      const dept = normalizeDepartment(body.department || body.role);
      if (!targetUserId || !dept) {
        return res.status(400).json({ ok: false, error: 'user_id ve geçerli bir departman zorunludur.' });
      }

      if (targetUserId === ctx.clerk_user_id && dept !== 'admin') {
        return res.status(400).json({ ok: false, error: 'Kendi aktif Admin yetkinizi bu ekrandan düşüremezsiniz.' });
      }

      // Son admin kontrolü
      const memsRes = await listPaginated(`/organizations/${encodeURIComponent(orgId)}/memberships?limit=100`);
      const adminCount = memsRes.data.filter(m =>
        normalizeDepartment(m.public_metadata?.department, m.role) === 'admin'
      ).length;
      const targetCurrent = memsRes.data.find(m => m?.public_user_data?.user_id === targetUserId);
      if (
        targetCurrent &&
        normalizeDepartment(targetCurrent.public_metadata?.department, targetCurrent.role) === 'admin' &&
        dept !== 'admin' &&
        adminCount <= 1
      ) {
        return res.status(400).json({ ok: false, error: 'Organizasyondaki son Sistem Yöneticisi (Admin) yetkisi düşürülemez.' });
      }

      const [rolesList, userGet] = await Promise.all([
        listPaginated('/organization_roles?limit=100'),
        clerkBapiFetch(`/users/${encodeURIComponent(targetUserId)}`)
      ]);
      if (!userGet.ok) {
        return res.status(404).json({ ok: false, error: 'Kullanıcı Clerk üzerinde bulunamadı.' });
      }

      const roleSet = new Set((rolesList.data || []).map(r => r.key));
      const bp = pickBlueprintByDepartment(dept);
      const targetClerkRole = (bp.system || roleSet.has(bp.key)) ? bp.key : (dept === 'admin' ? 'org:admin' : 'org:member');
      const existingPubMeta = (userGet.data?.public_metadata && typeof userGet.data.public_metadata === 'object')
        ? userGet.data.public_metadata
        : {};
      const existingMemMeta = (targetCurrent?.public_metadata && typeof targetCurrent.public_metadata === 'object')
        ? targetCurrent.public_metadata
        : {};

      const memPatch = await clerkBapiFetch(
        `/organizations/${encodeURIComponent(orgId)}/memberships/${encodeURIComponent(targetUserId)}`,
        {
          method: 'PATCH',
          body: {
            role: targetClerkRole,
            public_metadata: { ...existingMemMeta, department: dept }
          }
        }
      );
      if (!memPatch.ok) {
        return res.status(memPatch.status || 400).json({ ok: false, error: extractClerkError(memPatch, 'Organizasyon rolü güncellenemedi.') });
      }

      await clerkBapiFetch(`/users/${encodeURIComponent(targetUserId)}`, {
        method: 'PATCH',
        body: {
          public_metadata: {
            ...existingPubMeta,
            department: dept,
            role: dept === 'admin' ? 'admin' : 'staff'
          }
        }
      });

      invalidateClerkUserCache(targetUserId);
      const u = userGet.data;
      await syncErpUserToSupabase({
        clerk_user_id: targetUserId,
        email: pickUserEmail(u),
        username: u.username || '',
        full_name: [u.first_name, u.last_name].filter(Boolean).join(' ').trim() || u.username || targetUserId,
        avatar_url: u.image_url || '',
        org_id: orgId,
        org_role: targetClerkRole,
        department: dept,
        public_metadata: { ...existingPubMeta, department: dept },
        is_active: true
      }).catch(() => {});

      const snap = await buildOrganizationSnapshot(orgId, { autoHealSeat: false });
      return res.status(200).json({
        ...snap,
        message: `Yetki güncellendi: ${DEPARTMENT_DEFINITIONS[dept]?.label || dept} (${targetClerkRole})`
      });
    }

    if (op === 'remove-member') {
      const targetUserId = String(body.user_id || req.query?.user_id || '').trim();
      if (!targetUserId) {
        return res.status(400).json({ ok: false, error: 'user_id zorunludur.' });
      }
      if (targetUserId === ctx.clerk_user_id) {
        return res.status(400).json({ ok: false, error: 'Kendi hesabınızı organizasyondan çıkaramazsınız.' });
      }

      const memsRes = await listPaginated(`/organizations/${encodeURIComponent(orgId)}/memberships?limit=100`);
      const targetCurrent = memsRes.data.find(m => m?.public_user_data?.user_id === targetUserId);
      if (!targetCurrent) {
        return res.status(404).json({ ok: false, error: 'Üye organizasyonda bulunamadı.' });
      }
      const adminCount = memsRes.data.filter(m =>
        normalizeDepartment(m.public_metadata?.department, m.role) === 'admin'
      ).length;
      if (normalizeDepartment(targetCurrent.public_metadata?.department, targetCurrent.role) === 'admin' && adminCount <= 1) {
        return res.status(400).json({ ok: false, error: 'Son Sistem Yöneticisi (Admin) organizasyondan çıkarılamaz.' });
      }

      const delRes = await clerkBapiFetch(
        `/organizations/${encodeURIComponent(orgId)}/memberships/${encodeURIComponent(targetUserId)}`,
        { method: 'DELETE' }
      );
      if (!delRes.ok) {
        return res.status(delRes.status || 400).json({ ok: false, error: extractClerkError(delRes, 'Üye organizasyondan çıkarılamadı.') });
      }

      invalidateClerkUserCache(targetUserId);
      await syncErpUserToSupabase({
        clerk_user_id: targetUserId,
        email: '',
        username: targetCurrent?.public_user_data?.username || '',
        full_name: [targetCurrent?.public_user_data?.first_name, targetCurrent?.public_user_data?.last_name].filter(Boolean).join(' ') || targetUserId,
        org_id: orgId,
        org_role: 'removed',
        department: 'viewer',
        is_active: false
      }).catch(() => {});

      const snap = await buildOrganizationSnapshot(orgId, { autoHealSeat: false });
      return res.status(200).json({ ...snap, message: 'Personel organizasyondan çıkarıldı ve ERP erişimi kapatıldı.' });
    }

    if (op === 'revoke-invitation') {
      const invitationId = String(body.invitation_id || req.query?.invitation_id || '').trim();
      if (!invitationId) {
        return res.status(400).json({ ok: false, error: 'invitation_id zorunludur.' });
      }
      const revRes = await clerkBapiFetch(
        `/organizations/${encodeURIComponent(orgId)}/invitations/${encodeURIComponent(invitationId)}/revoke`,
        { method: 'POST', body: { requesting_user_id: ctx.clerk_user_id } }
      );
      if (!revRes.ok) {
        return res.status(revRes.status || 400).json({ ok: false, error: extractClerkError(revRes, 'Davetiye iptal edilemedi.') });
      }
      const snap = await buildOrganizationSnapshot(orgId, { autoHealSeat: false });
      return res.status(200).json({ ...snap, message: 'Davetiye iptal edildi.' });
    }

    return res.status(400).json({ ok: false, error: `Bilinmeyen Clerk organizasyon işlemi: ${op || 'yok'}` });
  } catch (err) {
    return res.status(err.status || 500).json({ ok: false, error: err.message || 'Clerk organizasyon işlemi başarısız.' });
  }
}
